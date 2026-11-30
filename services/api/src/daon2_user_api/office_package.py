"""PPTX·DOCX 올리기 전 zip 수준 안전 검사. 본문 해석은 하지 않는다."""
from __future__ import annotations

import io
import zipfile
import zlib
from collections.abc import Callable

from lxml import etree

from .source_ingest import SourceRejected

OFFICE_MAX_BYTES = 25 * 1024 * 1024
OFFICE_MAX_UNCOMPRESSED = 256 * 1024 * 1024
OFFICE_MAX_MEMBERS = 4000
OFFICE_MAX_RATIO = 100

_MAIN_PARTS = {"pptx": "ppt/presentation.xml", "docx": "word/document.xml"}
_CHUNK = 64 * 1024
_CARRY = 32
_COLLECT_MAX = 8 * 1024 * 1024
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_ERRORS = (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, OSError,
               ValueError, RuntimeError, NotImplementedError, zlib.error)
_CONTENT_TYPES = "[Content_Types].xml"
_HYPERLINK_TYPES = frozenset((
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink",
))
_REL_NS ="http://schemas.openxmlformats.org/package/2006/relationships"


def preflight_zip_members(content: bytes, members: list[zipfile.ZipInfo], *,
                          encrypted_code: str, ratio_code: str) -> None:
    """모든 항목의 암호화 표시와 압축률을 하나도 풀기 전에 확인한다."""
    for member in members:
        local_flags = int.from_bytes(
            content[member.header_offset + 6:member.header_offset + 8], "little",
        )
        if (member.flag_bits | local_flags) & 0x41:
            raise SourceRejected(encrypted_code)
    for member in members:
        if member.file_size > OFFICE_MAX_RATIO * member.compress_size:
            raise SourceRejected(ratio_code)


def scan_zip_members(archive: zipfile.ZipFile, on_chunk: Callable[[zipfile.ZipInfo, bytes], None] | None = None) -> None:
    """항목을 끝까지 읽어 CRC를 확인한다. 저장하지 않고 조각마다 on_chunk에 넘긴다."""
    for member in archive.infolist():
        with archive.open(member) as stream:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                if on_chunk is not None:
                    on_chunk(member, chunk)


def _is_xml_part(name: str) -> bool:
    lowered = name.lower()
    return lowered.endswith(".xml") or lowered.endswith(".rels")


def _has_doctype(data: bytes) -> bool:
    # UTF-16 등 널 바이트가 섞인 문서도 같이 잡는다.
    return b"<!doctype" in data.lower() or b"<!doctype" in data.replace(b"\x00", b"").lower()


def _check_relationships(data: bytes) -> None:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        raise SourceRejected("CORRUPTED_SOURCE") from None
    for rel in root.iter(f"{{{_REL_NS}}}Relationship"):
        if (rel.get("TargetMode") or "").lower() != "external":
            continue
        # 하이퍼링크는 저장만 하고 따라가지 않으므로 허용한다. 그 밖의 외부 대상은 거부한다.
        if rel.get("Type") not in _HYPERLINK_TYPES:
            raise SourceRejected("EXTERNAL_LINK_NOT_ALLOWED")


def check_office_package(content: bytes, kind: str) -> zipfile.ZipFile:
    """안전하면 열린 ZipFile을 돌려주고, 아니면 SourceRejected를 던진다."""
    main_part = _MAIN_PARTS.get(kind)
    if main_part is None:
        raise SourceRejected("UNSUPPORTED_FORMAT")
    if len(content) > OFFICE_MAX_BYTES:
        raise SourceRejected("LIMIT_EXCEEDED")
    if content.startswith(_OLE_MAGIC):
        # 암호를 건 오피스 문서는 zip이 아니라 OLE 컨테이너로 저장된다.
        raise SourceRejected("SOURCE_ENCRYPTED")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except _ZIP_ERRORS:
        raise SourceRejected("CORRUPTED_SOURCE") from None
    try:
        _check_open_package(archive, content, main_part)
    except SourceRejected:
        archive.close()
        raise
    except _ZIP_ERRORS:
        archive.close()
        raise SourceRejected("CORRUPTED_SOURCE") from None
    return archive


_BINARY_PREFIXES = ("image/", "audio/", "video/", "font/", "application/x-font")
_OLE_TYPE = "application/vnd.openxmlformats-officedocument.oleobject"
_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"


def _is_binary_media(content_type: str | None) -> bool:
    if content_type is None:
        return False
    lowered = content_type.lower().strip()
    return lowered.startswith(_BINARY_PREFIXES) or lowered == _OLE_TYPE


def _content_type_resolver(archive: zipfile.ZipFile) -> Callable[[str], str | None]:
    """[Content_Types].xml로 항목 이름의 콘텐츠 형식을 찾는다(Override 우선, 없으면 Default)."""
    try:
        info = archive.getinfo(_CONTENT_TYPES)
    except KeyError:
        return lambda name: None
    if info.file_size > _COLLECT_MAX:
        raise SourceRejected("LIMIT_EXCEEDED")
    raw = archive.read(info)
    if _has_doctype(raw):
        raise SourceRejected("UNSUPPORTED_FORMAT")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(raw, parser)
    except etree.XMLSyntaxError:
        raise SourceRejected("CORRUPTED_SOURCE") from None
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    for element in root:
        if element.tag == f"{{{_TYPES_NS}}}Default" and element.get("Extension") and element.get("ContentType"):
            key = element.get("Extension").lower()
            if key in defaults:
                # 라이브러리는 대소문자를 구분하지 않고 마지막 항목을 쓰므로 중복은 거부한다.
                raise SourceRejected("UNSUPPORTED_FORMAT")
            defaults[key] = element.get("ContentType")
        elif element.tag == f"{{{_TYPES_NS}}}Override" and element.get("PartName") and element.get("ContentType"):
            key = element.get("PartName").lstrip("/").lower()
            if key in overrides:
                raise SourceRejected("UNSUPPORTED_FORMAT")
            overrides[key] = element.get("ContentType")

    def resolve(name: str) -> str | None:
        name = name.lower()
        if name in overrides:
            return overrides[name]
        extension = name.rsplit(".", 1)[1].lower() if "." in name.rsplit("/", 1)[-1] else ""
        return defaults.get(extension)

    return resolve


def _check_open_package(archive: zipfile.ZipFile, content: bytes, main_part: str) -> None:
    members = archive.infolist()
    if len(members) > OFFICE_MAX_MEMBERS:
        raise SourceRejected("LIMIT_EXCEEDED")
    names = [member.filename for member in members]
    if len(set(names)) != len(names):
        raise SourceRejected("CORRUPTED_SOURCE")
    preflight_zip_members(content, members, encrypted_code="SOURCE_ENCRYPTED", ratio_code="LIMIT_EXCEEDED")
    if sum(member.file_size for member in members) > OFFICE_MAX_UNCOMPRESSED:
        raise SourceRejected("LIMIT_EXCEEDED")
    if any("vbaproject" in name.lower() for name in names):
        raise SourceRejected("MACRO_NOT_ALLOWED")
    if main_part not in names:
        raise SourceRejected("UNSUPPORTED_FORMAT")

    collected: dict[str, bytearray] = {}
    carry: dict[str, bytes] = {}
    resolve_type = _content_type_resolver(archive)

    def inspect(member: zipfile.ZipInfo, chunk: bytes) -> None:
        name = member.filename
        # 라이브러리는 확장자가 아니라 콘텐츠 형식으로 XML을 해석하므로 이진 매체 형식이
        # 아닌 항목(형식 미등록 포함)은 모두 DOCTYPE을 검사한다. .rels·콘텐츠 형식 목록은 항상 검사한다.
        always = name == _CONTENT_TYPES or name.lower().endswith(".rels")
        if not always and _is_binary_media(resolve_type(name)):
            return
        window = carry.get(name, b"") + chunk
        carry[name] = window[-_CARRY:]
        if _has_doctype(window):
            raise SourceRejected("UNSUPPORTED_FORMAT")
        if _is_xml_part(name) and (name == _CONTENT_TYPES or name.lower().endswith(".rels")):
            buffer = collected.setdefault(name, bytearray())
            buffer.extend(chunk)
            if len(buffer) > _COLLECT_MAX:
                raise SourceRejected("LIMIT_EXCEEDED")

    scan_zip_members(archive, inspect)
    types = collected.get(_CONTENT_TYPES, b"")
    if b"macroenabled" in bytes(types).lower() or b"macroenabled" in bytes(types).replace(b"\x00", b"").lower():
        raise SourceRejected("MACRO_NOT_ALLOWED")
    for name, data in collected.items():
        if name != _CONTENT_TYPES:
            _check_relationships(bytes(data))
