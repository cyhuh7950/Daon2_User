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
# 라이브러리가 lxml 트리로 모두 해석하는 XML 항목의 압축 해제 합계. 그림 등 매체는 세지 않는다.
OFFICE_MAX_XML_UNCOMPRESSED = 48 * 1024 * 1024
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
# 저장만 하고 따라가지 않는 외부 관계(어느 관계 파일에 있어도 됨): 하이퍼링크, Word 서식 파일(attachedTemplate).
_RECORDED_EXTERNAL_TYPES = _HYPERLINK_TYPES | frozenset((
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/attachedTemplate",
))
# 차트 파트의 c:externalData가 가리키는 연결 통합 문서. PowerPoint·Word는 연결 차트를 oleObject Type으로 저장한다.
# 차트 파트(콘텐츠 형식으로 판정)의 관계 파일에서만 허용한다. 슬라이드·본문의 OLE 개체 연결은 계속 거부한다.
_CHART_EXTERNAL_DATA_TYPES = frozenset((
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/oleObject",
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/package",
    "http://purl.oclc.org/ooxml/officeDocument/relationships/package",
))
_CHART_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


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


def _check_relationships(data: bytes, *, chart: bool = False) -> None:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        raise SourceRejected("CORRUPTED_SOURCE") from None
    for rel in root.iter(f"{{{_REL_NS}}}Relationship"):
        if (rel.get("TargetMode") or "").lower() != "external":
            continue
        # 하이퍼링크·서식 파일·차트 연결 통합 문서는 저장만 하고 따라가지 않으므로 허용한다(Type 정확 비교).
        # 외부 그림·OLE 개체·프레임 등 그 밖의 외부 대상은 거부한다.
        rel_type = rel.get("Type")
        if rel_type in _RECORDED_EXTERNAL_TYPES or (chart and rel_type in _CHART_EXTERNAL_DATA_TYPES):
            continue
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


def _check_content_types(archive: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, str]]:
    """[Content_Types].xml의 중복 Override·Default(대소문자 무시)를 거부하고 (Default, Override) 표를 돌려준다.

    표의 키는 소문자 확장자·선행 슬래시 없는 소문자 파트 이름, 값은 콘텐츠 형식이다.
    DOCTYPE 검사 대상은 여기서 정하지 않는다(항목 이름으로 판정).
    """
    defaults: dict[str, str] = {}
    overrides: dict[str, str] = {}
    try:
        info = archive.getinfo(_CONTENT_TYPES)
    except KeyError:
        return defaults, overrides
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
        (defaults if key[0] == "default" else overrides)[key[1]] = (element.get("ContentType") or "").strip().lower()
    return defaults, overrides


def _content_type_of(name: str, defaults: dict[str, str], overrides: dict[str, str]) -> str:
    lower = name.lower()
    if lower in overrides:
        return overrides[lower]
    return defaults.get(lower.rsplit(".", 1)[1], "") if "." in lower.rsplit("/", 1)[-1] else ""


def _xml_parsed(name: str, content_type: str) -> bool:
    """라이브러리가 XML로 해석할 수 있는 항목: 이름이 .xml·.rels·[Content_Types].xml이거나 XML 콘텐츠 형식(그림 제외)."""
    if _doctype_scanned(name):
        return True
    if content_type.startswith("image/"):
        return False
    return content_type.endswith("+xml") or content_type in {"application/xml", "text/xml"}


def _rels_name(part: str) -> str:
    folder, _, base = part.rpartition("/")
    return f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"


def _doctype_scanned(name: str) -> bool:
    """라이브러리가 경로로 XML 구조 해석하는 항목만 DOCTYPE을 검사한다(.bin·매체 등은 제외)."""
    lower = name.lower()
    return name == _CONTENT_TYPES or lower.endswith(".rels") or lower.endswith(".xml")


def _root_parser() -> etree.XMLPullParser:
    # 엔티티를 풀지 않고 외부 DTD·네트워크를 읽지 않는 파서로 첫 요소만 확인한다.
    return etree.XMLPullParser(events=("start",), resolve_entities=False, no_network=True,
                               load_dtd=False, huge_tree=False)


def _safe_member_name(name: str) -> bool:
    """디스크에 풀지 않더라도 경로를 벗어나는 이름은 받지 않는다.

    원래 이름(orig_filename)을 본다. Windows의 zipfile은 읽을 때 \\를 /로 바꾸기 때문이다.
    끝이 /인 폴더 항목은 실제 도구가 흔히 넣으므로 허용한다.
    """
    if not name or name.startswith("/") or any(c in name for c in "\\:\0"):
        return False
    segments = name.split("/")
    if name.endswith("/"):
        segments = segments[:-1]
    return not any(segment in {"", ".", ".."} for segment in segments)


def _check_open_package(archive: zipfile.ZipFile, content: bytes, main_part: str) -> None:
    members = archive.infolist()
    if len(members) > OFFICE_MAX_MEMBERS:
        raise SourceRejected("LIMIT_EXCEEDED")
    for member in members:
        if not _safe_member_name(member.orig_filename):
            raise SourceRejected("CORRUPTED_SOURCE")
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
    # .xml 항목의 루트 판정: 판정 중이면 파서, 끝나면 루트 지역 이름(판정 실패는 "").
    roots: dict[str, etree.XMLPullParser | str] = {}
    doctype_members: set[str] = set()
    defaults, overrides = _check_content_types(archive)
    # 라이브러리 해석 전에 XML 항목 합계를 막는다(작은 요소 수천만 개로 lxml 메모리가 폭주하는 것을 막음).
    xml_total = sum(member.file_size for member in members
                    if _xml_parsed(member.filename, _content_type_of(member.filename, defaults, overrides)))
    if xml_total > OFFICE_MAX_XML_UNCOMPRESSED:
        raise SourceRejected("LIMIT_EXCEEDED")
    chart_rels = {_rels_name(part) for part, content_type in overrides.items() if content_type == _CHART_CONTENT_TYPE}

    def root_of(name: str, chunk: bytes) -> str | None:
        state = roots.get(name)
        if isinstance(state, str):
            return state
        parser = state if state is not None else _root_parser()
        roots[name] = parser
        try:
            parser.feed(chunk)
            for _event, element in parser.read_events():
                roots[name] = etree.QName(element).localname
                return roots[name]
        except (etree.XMLSyntaxError, ValueError):
            roots[name] = ""
            return ""
        return None

    def inspect(member: zipfile.ZipInfo, chunk: bytes) -> None:
        name = member.filename
        if not _doctype_scanned(name):
            return
        always = name == _CONTENT_TYPES or name.lower().endswith(".rels")
        window = carry.get(name, b"") + chunk
        carry[name] = window[-_CARRY:]
        if _has_doctype(window):
            if always:
                raise SourceRejected("UNSUPPORTED_FORMAT")
            doctype_members.add(name)
        if not always:
            # 루트가 svg인 .xml 항목만 DOCTYPE을 허용한다. 루트는 lxml로 판정한다.
            root = root_of(name, chunk)
            if name in doctype_members and root is not None and root != "svg":
                raise SourceRejected("UNSUPPORTED_FORMAT")
        else:
            buffer = collected.setdefault(name, bytearray())
            buffer.extend(chunk)
            if len(buffer) > _COLLECT_MAX:
                raise SourceRejected("LIMIT_EXCEEDED")

    scan_zip_members(archive, inspect)
    for name in doctype_members:
        if roots.get(name) != "svg":
            # 끝까지 읽어도 루트를 확인하지 못했으면 거부한다.
            raise SourceRejected("UNSUPPORTED_FORMAT")
    types = collected.get(_CONTENT_TYPES, b"")
    if b"macroenabled" in bytes(types).lower() or b"macroenabled" in bytes(types).replace(b"\x00", b"").lower():
        raise SourceRejected("MACRO_NOT_ALLOWED")
    for name, data in collected.items():
        if name != _CONTENT_TYPES:
            _check_relationships(bytes(data), chart=name.lower() in chart_rels)
