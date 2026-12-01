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
# 라이브러리가 lxml 트리로 해석할 수 있는 XML 항목(이름·매체 모양과 상관없이 내용이 <로 시작)의 압축 해제 합계와 `<` 바이트 수(요소 수 상한).
# lxml 메모리는 요소 수에 비례하므로 두 한도를 함께 둔다. 그림 등 매체는 세지 않는다.
OFFICE_MAX_XML_UNCOMPRESSED = 48 * 1024 * 1024
OFFICE_MAX_XML_ELEMENTS = 2_000_000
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
# XML 판정 전에 건너뛰는 앞 바이트: 공백, BOM(UTF-8·UTF-16·UTF-32), UTF-16·32의 NUL.
_XML_LEAD = b" \t\r\n\x00\xef\xbb\xbf\xfe\xff"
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


def _library_content_types(raw: bytes, kind: str):  # type: ignore[no-untyped-def]
    """[Content_Types].xml을 실제로 열 라이브러리의 표·판정 그대로 읽는다(우리 판정이 라이브러리와 어긋나지 않게)."""
    if kind == "pptx":
        from pptx.opc.package import _ContentTypeMap
        from pptx.opc.packuri import PackURI
        table = _ContentTypeMap.from_xml(raw)
    else:
        from docx.opc.packuri import PackURI
        from docx.opc.pkgreader import _ContentTypeMap
        table = _ContentTypeMap.from_xml(raw)

    def content_type(name: str) -> str | None:
        try:
            return table[PackURI("/" + name)]
        except KeyError:
            return None
    return content_type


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
        _check_open_package(archive, content, main_part, kind)
    except SourceRejected:
        archive.close()
        raise
    except _ZIP_ERRORS:
        archive.close()
        raise SourceRejected("CORRUPTED_SOURCE") from None
    return archive



# WO-N11 ③-0: 템플릿 파일(.potx·.dotx)의 본 파트 콘텐츠 형식(계획 Global Constraints 고정 규칙).
TEMPLATE_MAIN_CONTENT_TYPES = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml",
}
# 이름만 .potx·.dotx로 바꾼 일반 문서의 본 파트 형식. 확장자와 내용이 맞지 않으므로 MIME_MISMATCH로 거부한다.
_DOCUMENT_MAIN_CONTENT_TYPES = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
}


def check_template_package(content: bytes, kind: str) -> None:
    """템플릿 파일 올리기 검사: 안전 검사(check_office_package)를 지나고 본 파트가 템플릿 형식이어야 한다."""
    archive = check_office_package(content, kind)
    try:
        try:
            raw = archive.read(_CONTENT_TYPES)
        except KeyError:
            raise SourceRejected("UNSUPPORTED_FORMAT") from None
        try:
            content_type = _library_content_types(raw, kind)(_MAIN_PARTS[kind])
        except (ValueError, KeyError, TypeError, AttributeError, etree.XMLSyntaxError):
            raise SourceRejected("CORRUPTED_SOURCE") from None
        if content_type == _DOCUMENT_MAIN_CONTENT_TYPES[kind]:
            raise SourceRejected("MIME_MISMATCH")
        if content_type != TEMPLATE_MAIN_CONTENT_TYPES[kind]:
            raise SourceRejected("UNSUPPORTED_FORMAT")
    except SourceRejected:
        raise
    except _ZIP_ERRORS:
        raise SourceRejected("CORRUPTED_SOURCE") from None
    finally:
        archive.close()


_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_WHITESPACE = " \t\r\n"


def _check_content_types(archive: zipfile.ZipFile) -> bytes | None:
    """[Content_Types].xml의 중복 Override·Default(대소문자·선행 슬래시 무시, 라이브러리보다 엄격)를 거부하고 원문을 돌려준다.

    DOCTYPE 검사 대상은 여기서 정하지 않는다(항목 내용·이름으로 판정).
    """
    try:
        info = archive.getinfo(_CONTENT_TYPES)
    except KeyError:
        return None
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
    return raw


def _rels_name(part: str) -> str:
    folder, _, base = part.rpartition("/")
    return f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"


def _doctype_scanned(name: str) -> bool:
    """라이브러리가 경로로 XML 구조 해석하는 항목만 DOCTYPE을 검사한다(.bin·매체 등은 제외)."""
    lower = name.lower()
    return name == _CONTENT_TYPES or lower.endswith(".rels") or lower.endswith(".xml")


def _doctype_root_allowed(name: str, root: object) -> bool:
    """DOCTYPE을 허용하는 루트: svg(그림). 이름이 .xml·.rels가 아닌 항목은 Mac PowerPoint의 프린터 설정 plist도.

    plist는 printerSettings*.bin으로 저장되며 라이브러리는 XML로 해석하지 않는다(이전부터 받던 실제 파일).
    """
    return root == "svg" or (root == "plist" and not _doctype_scanned(name))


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


def _check_open_package(archive: zipfile.ZipFile, content: bytes, main_part: str, kind: str) -> None:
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
    types_raw = _check_content_types(archive)
    chart_rels: set[str] = set()
    if types_raw is not None:
        try:
            content_type = _library_content_types(types_raw, kind)
        except (ValueError, KeyError, TypeError, AttributeError, etree.XMLSyntaxError):
            # 라이브러리가 표를 읽지 못하면 문서도 열지 못한다.
            raise SourceRejected("CORRUPTED_SOURCE") from None
        # 라이브러리가 차트 파트로 보는 파트의 관계 파일만(이름 대소문자 그대로) 차트 연결을 허용한다.
        chart_rels = {_rels_name(name) for name in names
                      if not name.endswith("/") and content_type(name) == _CHART_CONTENT_TYPE}
    # 라이브러리 해석 전에 XML 항목(이름·매체 서명과 상관없이 앞 공백·BOM 뒤 첫 바이트가 <)의 합계 바이트와 < 수를 센다.
    # 판정 대기 중인 항목: 앞 공백·BOM만 읽은 바이트 수. True/False: 판정 끝.
    xml_state: dict[str, bool | int] = {}
    xml_totals = [0, 0]

    def account(member: zipfile.ZipInfo, chunk: bytes) -> None:
        name = member.filename
        state = xml_state.get(name, 0)
        if state is False:
            return
        if state is not True:
            rest = chunk.lstrip(_XML_LEAD)
            if not rest:
                xml_state[name] = state + len(chunk)
                return
            if rest[:1] != b"<":
                xml_state[name] = False
                return
            xml_state[name] = True
            xml_totals[0] += state
        xml_totals[0] += len(chunk)
        xml_totals[1] += chunk.count(b"<")
        if xml_totals[0] > OFFICE_MAX_XML_UNCOMPRESSED or xml_totals[1] > OFFICE_MAX_XML_ELEMENTS:
            raise SourceRejected("LIMIT_EXCEEDED")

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
        account(member, chunk)
        name = member.filename
        # DOCTYPE 검사 대상: 이름(.xml·.rels·[Content_Types].xml)이거나 내용으로 XML로 판정한 항목.
        if not (_doctype_scanned(name) or xml_state.get(name) is True):
            return
        always = name == _CONTENT_TYPES or name.lower().endswith(".rels")
        window = carry.get(name, b"") + chunk
        carry[name] = window[-_CARRY:]
        if _has_doctype(window):
            if always:
                raise SourceRejected("UNSUPPORTED_FORMAT")
            doctype_members.add(name)
        if not always:
            # 루트가 svg인 항목만 DOCTYPE을 허용한다(내용으로만 XML인 항목은 Mac 프린터 설정 plist도). 루트는 lxml로 판정한다.
            root = root_of(name, chunk)
            if name in doctype_members and root is not None and not _doctype_root_allowed(name, root):
                raise SourceRejected("UNSUPPORTED_FORMAT")
        else:
            buffer = collected.setdefault(name, bytearray())
            buffer.extend(chunk)
            if len(buffer) > _COLLECT_MAX:
                raise SourceRejected("LIMIT_EXCEEDED")

    scan_zip_members(archive, inspect)
    for name in doctype_members:
        if not _doctype_root_allowed(name, roots.get(name)):
            # 끝까지 읽어도 루트를 확인하지 못했으면 거부한다.
            raise SourceRejected("UNSUPPORTED_FORMAT")
    types = collected.get(_CONTENT_TYPES, b"")
    if b"macroenabled" in bytes(types).lower() or b"macroenabled" in bytes(types).replace(b"\x00", b"").lower():
        raise SourceRejected("MACRO_NOT_ALLOWED")
    for name, data in collected.items():
        if name != _CONTENT_TYPES:
            _check_relationships(bytes(data), chart=name in chart_rels)
