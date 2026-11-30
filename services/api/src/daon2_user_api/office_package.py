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


_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_WHITESPACE = " \t\r\n"


def _check_content_types(archive: zipfile.ZipFile) -> None:
    """[Content_Types].xml의 중복 Override·Default(대소문자 무시)를 거부한다.

    DOCTYPE 검사 제외 여부는 여기서 정하지 않는다(항목 자체 내용으로 판정).
    """
    try:
        info = archive.getinfo(_CONTENT_TYPES)
    except KeyError:
        return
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
    seen: set[tuple[str, str]] = set()
    for element in root:
        if element.tag == f"{{{_TYPES_NS}}}Default":
            key = ("default", (element.get("Extension") or "").lower())
        elif element.tag == f"{{{_TYPES_NS}}}Override":
            key = ("override", (element.get("PartName") or "").lstrip("/").lower())
        else:
            continue
        if key in seen:
            # 라이브러리는 대소문자를 구분하지 않고 마지막 항목을 쓰므로 중복은 거부한다.
            raise SourceRejected("UNSUPPORTED_FORMAT")
        seen.add(key)


def _decode_head(data: bytes) -> str:
    """항목 앞부분을 표식 해석용 문자열로 바꾼다. UTF-16은 정식 해독, 그 밖은 ASCII 호환으로 본다."""
    if data.startswith(b"\xff\xfe"):
        encoding, data = "utf-16-le", data[2:]
    elif data.startswith(b"\xfe\xff"):
        encoding, data = "utf-16-be", data[2:]
    elif data.startswith(b"<\x00"):
        encoding = "utf-16-le"
    elif data.startswith(b"\x00<"):
        encoding = "utf-16-be"
    else:
        if data.startswith(b"\xef\xbb\xbf"):
            data = data[3:]
        return data.decode("latin-1")
    text = data[:len(data) - len(data) % 2].decode(encoding, errors="replace")
    return text[1:] if text.startswith("\ufeff") else text


def _skip_doctype(text: str, start: int) -> int:
    """<!DOCTYPE 다음 위치에서 시작해 DOCTYPE을 닫는 '>' 다음 위치를 돌려준다. 못 찾으면 -1."""
    index, depth, quote = start, 0, None
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == quote:
                quote = None
        elif depth and text.startswith("<!--", index):
            end = text.find("-->", index + 4)
            if end < 0:
                return -1
            index = end + 3
            continue
        elif char in "\"'":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
        elif char == ">" and depth == 0:
            return index + 1
        index += 1
    return -1


def _is_svg_document(head: bytes) -> bool:
    """BOM·XML 선언·공백·주석·처리 지시·DOCTYPE 뒤 첫 요소의 지역 이름이 svg인지 본다."""
    text = _decode_head(head)
    index, seen_doctype = 0, False
    while True:
        while index < len(text) and text[index] in _WHITESPACE:
            index += 1
        if text.startswith("<!--", index):
            end = text.find("-->", index + 4)
            if end < 0:
                return False
            index = end + 3
        elif text.startswith("<?", index):
            end = text.find("?>", index + 2)
            if end < 0:
                return False
            index = end + 2
        elif text.startswith("<!DOCTYPE", index) and not seen_doctype:
            index = _skip_doctype(text, index + len("<!DOCTYPE"))
            if index < 0:
                return False
            seen_doctype = True
        elif text.startswith("<", index):
            end = index + 1
            while end < len(text) and text[end] not in _WHITESPACE + "/>":
                end += 1
            if end >= len(text):
                return False
            return text[index + 1:end].rsplit(":", 1)[-1] == "svg"
        else:
            return False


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
    svg_members: set[str] = set()
    _check_content_types(archive)

    def inspect(member: zipfile.ZipInfo, chunk: bytes) -> None:
        name = member.filename
        # 콘텐츠 형식 목록이 아니라 항목 자체 내용으로 판정한다. 첫 조각(최대 64KiB)이 SVG 문서로
        # 확인된 항목만 DOCTYPE 검사에서 뺀다. .rels·콘텐츠 형식 목록은 항상 검사한다.
        always = name == _CONTENT_TYPES or name.lower().endswith(".rels")
        if name in svg_members:
            return
        if name not in carry and not always and _is_svg_document(chunk):
            svg_members.add(name)
            return
        window = carry.get(name, b"") + chunk
        carry[name] = window[-_CARRY:]
        if _has_doctype(window):
            raise SourceRejected("UNSUPPORTED_FORMAT")
        if always:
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
