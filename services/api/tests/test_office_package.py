from __future__ import annotations

import io
import math
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from lxml import etree

from daon2_user_api import office_package
from daon2_user_api.office_package import (
    OFFICE_MAX_BYTES,
    OFFICE_MAX_MEMBERS,
    OFFICE_MAX_RATIO,
    OFFICE_MAX_UNCOMPRESSED,
    check_office_package,
)
from daon2_user_api.source_ingest import SourceRejected

MAIN = {"pptx": "ppt/presentation.xml", "docx": "word/document.xml"}
HYPERLINK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="xml" ContentType="application/xml"/></Types>'
)


def make_zip(kind: str = "pptx", extra: dict[str, bytes | str] | None = None, *,
             compression: int = zipfile.ZIP_STORED, content_types: str = CONTENT_TYPES,
             main: bytes | str | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr(MAIN[kind], main if main is not None else "<root/>")
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def rels(target_mode: str | None, rel_type: str) -> str:
    mode = f' TargetMode="{target_mode}"' if target_mode else ""
    return (
        '<?xml version="1.0"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{rel_type}" Target="https://example.com/x"{mode}/>'
        "</Relationships>"
    )


def code_of(call) -> str:
    with unittest.TestCase().assertRaises(SourceRejected) as ctx:
        call()
    return str(ctx.exception)


def info_of(content: bytes, name: str) -> zipfile.ZipInfo:
    return next(i for i in zipfile.ZipFile(io.BytesIO(content)).infolist() if i.filename == name)


ATTACHED_TEMPLATE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate"
ATTACHED_TEMPLATE_STRICT = "http://purl.oclc.org/ooxml/officeDocument/relationships/attachedTemplate"
OLE_OBJECT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject"
OLE_OBJECT_STRICT = "http://purl.oclc.org/ooxml/officeDocument/relationships/oleObject"
PACKAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/package"
PACKAGE_STRICT = "http://purl.oclc.org/ooxml/officeDocument/relationships/package"


def bulky_package(sizes: dict[str, int], *, xml: tuple[str, ...] | None = None,
                  content_types: str = CONTENT_TYPES) -> bytes:
    """0을 주로 두고 1을 1/64 확률로 섞은 큰 항목(압축률 약 17배)을 넣은 PPTX 꼴 zip.

    xml에 든 이름(기본: .xml로 끝나는 이름)은 `<a>…</a>`로 감싸 내용이 XML로 보이게 한다.
    """
    import os
    table = bytes(48 + (1 if i % 64 == 0 else 0) for i in range(256))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr(MAIN["pptx"], "<root/>")
        for name, size in sizes.items():
            body = os.urandom(size).translate(table)
            if (name in xml) if xml is not None else name.endswith(".xml"):
                body = b"<a>" + body[7:] + b"</a>"
            archive.writestr(name, body)
    return buffer.getvalue()


def tiny_elements(count: int) -> bytes:
    """`<` 바이트가 모두 count개인 XML(`<a/>`·`<b/>`를 무작위로 섞어 압축률을 100배 이하로 둔다)."""
    import os
    picks = os.urandom(count - 2)
    body = b"".join(b"<a/>" if byte & 1 else b"<b/>" for byte in picks)
    return b"<r>" + body + b"</r>"


def lt_count(content: bytes) -> int:
    archive = zipfile.ZipFile(io.BytesIO(content))
    return sum(archive.read(info).count(b"<") for info in archive.infolist())


SLIDE_CT = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CHART_CT = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"


def rel_xml(rel_id: str, rel_type: str, target: str) -> str:
    return f'<Relationship Id="{rel_id}" Type="{rel_type}" Target="{target}" TargetMode="External"/>'


def replace_member(content: bytes, name: str, data: bytes | str | None, *, drop: tuple[str, ...] = ()) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(content))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for info in source.infolist():
            if info.filename == name or info.filename in drop:
                continue
            archive.writestr(info.filename, source.read(info))
        if data is not None:
            archive.writestr(name, data)
    return buffer.getvalue()


def docx_with_settings_rels(relationship: str) -> bytes:
    from docx import Document
    document = Document()
    document.add_paragraph("본문 문단")
    out = io.BytesIO()
    document.save(out)
    body = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{relationship}</Relationships>")
    return replace_member(out.getvalue(), "word/_rels/settings.xml.rels", body)


def pptx_with_linked_chart(link_type: str, *, extra_rel: str = "") -> bytes:
    """python-pptx로 차트를 만든 뒤 들어 있는 통합 문서를 빼고 외부 통합 문서 연결로 바꾼다(PowerPoint 연결 차트 모양)."""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    chart_data = CategoryChartData()
    chart_data.categories = ["가", "나"]
    chart_data.add_series("계열", (1, 2))
    chart = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(4), Inches(3), chart_data).chart
    chart.has_title = True
    chart.chart_title.text_frame.text = "연결 차트 제목"
    out = io.BytesIO()
    deck.save(out)
    content = out.getvalue()
    archive = zipfile.ZipFile(io.BytesIO(content))
    rels_name = next(n for n in archive.namelist() if n.startswith("ppt/charts/_rels/"))
    root = etree.fromstring(archive.read(rels_name))
    embedded = [rel for rel in root if rel.get("Type") == PACKAGE]
    assert len(embedded) == 1
    rel_id = embedded[0].get("Id")
    workbook = "ppt/" + embedded[0].get("Target").replace("../", "")
    assert workbook in archive.namelist()
    others = "".join(etree.tostring(rel, encoding="unicode") for rel in root if rel.get("Type") != PACKAGE)
    body = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{others}{rel_xml(rel_id, link_type, 'file:///C:/data/sales.xlsx')}{extra_rel}</Relationships>")
    return replace_member(content, rels_name, body, drop=(workbook,))


class OfficePackageTests(unittest.TestCase):
    def test_limit_constants(self) -> None:
        self.assertEqual(OFFICE_MAX_BYTES, 25 * 1024 * 1024)
        self.assertEqual(OFFICE_MAX_UNCOMPRESSED, 256 * 1024 * 1024)
        self.assertEqual(OFFICE_MAX_MEMBERS, 4000)
        self.assertEqual(OFFICE_MAX_RATIO, 100)

    def test_accepts_minimal_pptx_and_docx(self) -> None:
        for kind in ("pptx", "docx"):
            with self.subTest(kind=kind):
                archive = check_office_package(make_zip(kind), kind)
                self.assertIsInstance(archive, zipfile.ZipFile)
                self.assertIn(MAIN[kind], archive.namelist())
                archive.close()

    def test_unknown_kind_and_oversize_rejected(self) -> None:
        self.assertEqual(code_of(lambda: check_office_package(make_zip(), "xlsx")), "UNSUPPORTED_FORMAT")
        with patch.object(office_package, "OFFICE_MAX_BYTES", 10):
            self.assertEqual(code_of(lambda: check_office_package(make_zip(), "pptx")), "LIMIT_EXCEEDED")

    def test_member_count_limit_inclusive(self) -> None:
        # [Content_Types].xml + 본 파트 + 추가 항목 = 전체 항목 수
        ok = make_zip("pptx", {f"ppt/media/m{i}.bin": b"" for i in range(OFFICE_MAX_MEMBERS - 2)})
        check_office_package(ok, "pptx").close()
        over = make_zip("pptx", {f"ppt/media/m{i}.bin": b"" for i in range(OFFICE_MAX_MEMBERS - 1)})
        self.assertEqual(code_of(lambda: check_office_package(over, "pptx")), "LIMIT_EXCEEDED")

    def test_uncompressed_total_and_ratio_limits(self) -> None:
        self.assertEqual(OFFICE_MAX_UNCOMPRESSED, 256 * 1024 * 1024)
        # 총량 경계: 한도를 실제 총량으로 낮춰 포함 경계를 시험한다.
        base = make_zip("pptx")
        total = sum(info.file_size for info in zipfile.ZipFile(io.BytesIO(base)).infolist())
        with patch.object(office_package, "OFFICE_MAX_UNCOMPRESSED", total):
            check_office_package(base, "pptx").close()
        with patch.object(office_package, "OFFICE_MAX_UNCOMPRESSED", total - 1):
            self.assertEqual(code_of(lambda: check_office_package(base, "pptx")), "LIMIT_EXCEEDED")
        # 실제 256MiB 초과 선언은 읽기 전에 거부한다(중앙 디렉터리 크기만 바꿈).
        forged = bytearray(base)
        central = bytes(forged).rindex(b"PK\x01\x02")
        struct.pack_into("<I", forged, central + 24, OFFICE_MAX_UNCOMPRESSED + 1)
        self.assertEqual(code_of(lambda: check_office_package(bytes(forged), "pptx")), "LIMIT_EXCEEDED")
        # 압축률: 실제 100배 초과(0 반복)는 거부.
        bomb = make_zip("pptx", {"ppt/media/z.bin": b"\0" * 1_000_000}, compression=zipfile.ZIP_DEFLATED)
        self.assertEqual(code_of(lambda: check_office_package(bomb, "pptx")), "LIMIT_EXCEEDED")
        # 압축률 경계: 같은 항목의 실제 비율에 맞춘 정수 한도로 통과·거부를 가른다.
        info = info_of(bomb, "ppt/media/z.bin")
        self.assertGreater(info.file_size / info.compress_size, 100)
        ratio = math.ceil(info.file_size / info.compress_size)
        with patch.object(office_package, "OFFICE_MAX_RATIO", ratio):
            check_office_package(bomb, "pptx").close()
        with patch.object(office_package, "OFFICE_MAX_RATIO", ratio - 1):
            self.assertEqual(code_of(lambda: check_office_package(bomb, "pptx")), "LIMIT_EXCEEDED")

    def test_ratio_at_most_100_passes(self) -> None:
        data = make_zip("pptx", {"ppt/media/a.bin": b"abcdefgh" * 40}, compression=zipfile.ZIP_DEFLATED)
        info = info_of(data, "ppt/media/a.bin")
        self.assertLessEqual(info.file_size, 100 * info.compress_size)
        check_office_package(data, "pptx").close()

    def test_macro_part_rejected(self) -> None:
        cases = [
            ("pptx", make_zip("pptx", {"ppt/vbaProject.bin": b"x"})),
            ("docx", make_zip("docx", {"word/vbaProject.bin": b"x"})),
            ("pptx", make_zip("pptx", content_types=CONTENT_TYPES.replace(
                "application/xml", "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml"))),
            ("docx", make_zip("docx", content_types=CONTENT_TYPES.replace(
                "application/xml", "application/vnd.ms-word.document.macroEnabled.main+xml"))),
        ]
        for kind, content in cases:
            with self.subTest(kind=kind):
                self.assertEqual(code_of(lambda: check_office_package(content, kind)), "MACRO_NOT_ALLOWED")

    def test_external_hyperlink_allowed_other_external_rejected(self) -> None:
        link = make_zip("pptx", {"ppt/slides/_rels/slide1.xml.rels": rels("External", HYPERLINK)})
        check_office_package(link, "pptx").close()
        internal = make_zip("docx", {"word/_rels/document.xml.rels": rels(None, IMAGE)})
        check_office_package(internal, "docx").close()
        for kind, name in (("pptx", "ppt/slides/_rels/slide1.xml.rels"), ("docx", "word/_rels/document.xml.rels")):
            with self.subTest(kind=kind):
                bad = make_zip(kind, {name: rels("External", IMAGE)})
                self.assertEqual(code_of(lambda: check_office_package(bad, kind)), "EXTERNAL_LINK_NOT_ALLOWED")

    def test_xml_parts_total_limit_rejects_before_library_parse(self) -> None:
        self.assertEqual(office_package.OFFICE_MAX_XML_UNCOMPRESSED, 48 * 1024 * 1024)
        # 0·1만 섞은 XML은 압축률이 약 17배라 크기·총량·비율 한도 안에서 XML 합계만 48MiB를 넘긴다.
        over = office_package.OFFICE_MAX_XML_UNCOMPRESSED + 1024 * 1024
        data = bulky_package({"ppt/slides/slide1.xml": over})
        members = zipfile.ZipFile(io.BytesIO(data)).infolist()
        self.assertLessEqual(len(data), OFFICE_MAX_BYTES)
        self.assertLessEqual(sum(m.file_size for m in members), OFFICE_MAX_UNCOMPRESSED)
        self.assertTrue(all(m.file_size <= OFFICE_MAX_RATIO * m.compress_size for m in members))
        self.assertEqual(code_of(lambda: check_office_package(data, "pptx")), "LIMIT_EXCEEDED")
        from daon2_user_api import pptx_source
        with patch.object(pptx_source, "Presentation") as opened:
            self.assertEqual(code_of(lambda: pptx_source.read_pptx(data)), "LIMIT_EXCEEDED")
        opened.assert_not_called()

    def test_large_media_with_small_xml_still_accepted(self) -> None:
        data = bulky_package({"ppt/media/image1.png": 120 * 1024 * 1024})
        self.assertLessEqual(len(data), OFFICE_MAX_BYTES)
        check_office_package(data, "pptx").close()

    def test_extensionless_slide_part_over_xml_bytes_limit_rejected(self) -> None:
        # 재검토 F1: 확장자 없는 슬라이드 + Default Extension="" 도 내용(<)으로 XML을 판정해 센다.
        types = CONTENT_TYPES.replace("</Types>", f'<Default Extension="" ContentType="{SLIDE_CT}"/></Types>')
        over = office_package.OFFICE_MAX_XML_UNCOMPRESSED + 1024 * 1024
        data = bulky_package({"ppt/slides/slide1": over}, xml=("ppt/slides/slide1",), content_types=types)
        self.assertLessEqual(len(data), OFFICE_MAX_BYTES)
        self.assertEqual(code_of(lambda: check_office_package(data, "pptx")), "LIMIT_EXCEEDED")

    def test_xml_detected_by_content_not_name_or_content_type(self) -> None:
        cases = {
            # 내용이 <로 시작(공백·BOM·UTF-16 포함)하면 이름·콘텐츠 형식과 상관없이 센다.
            "ppt/custom/item.dat": b"<a>" + b"x" * 5000 + b"</a>",
            "ppt/slides/slide9": b"\xef\xbb\xbf \r\n<a>" + b"x" * 5000 + b"</a>",
            "ppt/other/u16.bin": "<a>{}</a>".format("x" * 2500).encode("utf-16"),
            # 이름·매체 서명 모양과 상관없이 <로 시작하면 XML이다(재검토 G1·G2).
            "ppt/fonts/f.odttf": b"<a>" + b"x" * 5000 + b"</a>",
            "ppt/media/m.mp4": b"<aaaftyp>" + b"x" * 5000 + b"</aaaftyp>",
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                data = make_zip("pptx", {name: body})
                total = sum(m.file_size for m in zipfile.ZipFile(io.BytesIO(data)).infolist())
                with patch.object(office_package, "OFFICE_MAX_XML_UNCOMPRESSED", total - 1):
                    self.assertEqual(code_of(lambda: check_office_package(data, "pptx")), "LIMIT_EXCEEDED")
                with patch.object(office_package, "OFFICE_MAX_XML_UNCOMPRESSED", total):
                    check_office_package(data, "pptx").close()
        # <로 시작하지 않는 매체·글꼴·바이너리는 세지 않는다(안에 <가 많아도).
        for name, body in {"ppt/media/a.png": b"\x89PNG\r\n\x1a\n" + b"<a/>" * 2000,
                           "ppt/fonts/f.odttf": b"\x9a\x13" + b"<a/>" * 2000,
                           "ppt/embeddings/o.bin": b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"<a/>" * 2000,
                           "ppt/media/m.mp4": b"\0\0\0\x18ftypmp42" + b"<a/>" * 2000,
                           "ppt/other/raw.bin": b"Z" + b"<a/>" * 2000}.items():
            with self.subTest(name=name):
                data = make_zip("pptx", {name: body})
                xml_total = sum(m.file_size for m in zipfile.ZipFile(io.BytesIO(data)).infolist() if m.filename != name)
                with patch.object(office_package, "OFFICE_MAX_XML_UNCOMPRESSED", xml_total), \
                        patch.object(office_package, "OFFICE_MAX_XML_ELEMENTS", lt_count(data) - 2000):
                    check_office_package(data, "pptx").close()

    def test_xml_element_count_limit(self) -> None:
        self.assertEqual(office_package.OFFICE_MAX_XML_ELEMENTS, 2_000_000)
        base = lt_count(make_zip("pptx"))
        types = CONTENT_TYPES.replace("</Types>", f'<Default Extension="" ContentType="{SLIDE_CT}"/></Types>')
        under = tiny_elements(office_package.OFFICE_MAX_XML_ELEMENTS - base - types.count("<") + CONTENT_TYPES.count("<"))
        for name, extra, code in (("ppt/slides/slide1.xml", 0, None), ("ppt/slides/slide1", 0, None),
                                  ("ppt/slides/slide1", 1, "LIMIT_EXCEEDED")):
            with self.subTest(name=name, extra=extra):
                body = under if not extra else under[:-4] + b"<a/></r>"
                data = make_zip("pptx", {name: body}, compression=zipfile.ZIP_DEFLATED, content_types=types)
                members = zipfile.ZipFile(io.BytesIO(data)).infolist()
                self.assertTrue(all(m.file_size <= OFFICE_MAX_RATIO * m.compress_size for m in members))
                self.assertLess(sum(m.file_size for m in members), office_package.OFFICE_MAX_XML_UNCOMPRESSED)
                self.assertEqual(lt_count(data), office_package.OFFICE_MAX_XML_ELEMENTS + extra)
                if code is None:
                    check_office_package(data, "pptx").close()
                else:
                    self.assertEqual(code_of(lambda: check_office_package(data, "pptx")), code)
                    from daon2_user_api import pptx_source
                    with patch.object(pptx_source, "Presentation") as opened:
                        self.assertEqual(code_of(lambda: pptx_source.read_pptx(data)), code)
                    opened.assert_not_called()

    def test_media_lookalike_xml_parts_over_element_limit_rejected(self) -> None:
        # 재검토 G1: 4~8바이트째가 ftyp인 루트, G2: 슬라이드 형식을 붙인 .odttf 이름. 둘 다 XML로 센다.
        over = office_package.OFFICE_MAX_XML_ELEMENTS + 1000
        g1 = tiny_elements(over).replace(b"<r>", b"<aaaftyp>", 1).replace(b"</r>", b"</aaaftyp>")
        self.assertEqual(g1[4:8], b"ftyp")
        types = CONTENT_TYPES.replace("</Types>", f'<Override PartName="/ppt/slides/slide1.odttf" ContentType="{SLIDE_CT}"/></Types>')
        for name, body, content_types in (("ppt/slides/slide1.xml", g1, CONTENT_TYPES),
                                          ("ppt/slides/slide1.odttf", tiny_elements(over), types)):
            with self.subTest(name=name):
                data = make_zip("pptx", {name: body}, compression=zipfile.ZIP_DEFLATED, content_types=content_types)
                self.assertTrue(all(m.file_size <= OFFICE_MAX_RATIO * m.compress_size
                                    for m in zipfile.ZipFile(io.BytesIO(data)).infolist()))
                self.assertEqual(code_of(lambda: check_office_package(data, "pptx")), "LIMIT_EXCEEDED")

    def test_real_media_and_fonts_still_accepted(self) -> None:
        # PNG·JPEG·MP4·난독화 글꼴이 든 실제 모양의 덱·문서는 계속 받는다.
        import os
        media = {"ppt/media/image1.png": b"\x89PNG\r\n\x1a\n" + os.urandom(200_000),
                 "ppt/media/image2.jpeg": b"\xff\xd8\xff\xe0" + os.urandom(200_000),
                 "ppt/media/media1.mp4": b"\0\0\0\x18ftypmp42" + os.urandom(200_000),
                 "ppt/fonts/font1.fntdata": os.urandom(100_000),
                 "ppt/fonts/font2.odttf": b"\x9a" + os.urandom(100_000)}
        for kind, extra in (("pptx", media), ("docx", {k.replace("ppt/", "word/"): v for k, v in media.items()})):
            with self.subTest(kind=kind):
                check_office_package(make_zip(kind, extra, compression=zipfile.ZIP_DEFLATED), kind).close()

    def test_doctype_checked_on_xml_detected_by_content(self) -> None:
        # 이름이 .xml이 아니어도 내용이 XML이면 DOCTYPE을 검사한다. svg 루트 예외는 그대로다.
        doctype = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "a">]><x>&e;</x>'
        for name in ("ppt/slides/slide1", "ppt/custom/item.dat"):
            with self.subTest(name=name):
                content = make_zip("pptx", {name: doctype})
                self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")
        svg = '<?xml version="1.0"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x.dtd"><svg/>'
        check_office_package(make_zip("pptx", {"ppt/media/image1.svg": svg}), "pptx").close()
        # Mac 프린터 설정 plist 예외는 이름이 .xml·.rels가 아닌 항목에만 있다.
        plist = '<?xml version="1.0"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "x.dtd"><plist/>'
        check_office_package(make_zip("pptx", {"ppt/printerSettings/printerSettings1.bin": plist}), "pptx").close()
        named = make_zip("pptx", {"ppt/slides/slide1.xml": plist})
        self.assertEqual(code_of(lambda: check_office_package(named, "pptx")), "UNSUPPORTED_FORMAT")

    def test_chart_rels_decided_like_library_unslashed_override_rejected(self) -> None:
        # 재검토 F3: 슬래시 없는 Override는 라이브러리에서 어떤 파트에도 맞지 않는다. 슬라이드를 차트로 속일 수 없다.
        from pptx import Presentation
        deck = Presentation()
        deck.slides.add_slide(deck.slide_layouts[6])
        out = io.BytesIO()
        deck.save(out)
        archive = zipfile.ZipFile(io.BytesIO(out.getvalue()))
        types = archive.read("[Content_Types].xml").decode()
        slide_override = f'<Override PartName="/ppt/slides/slide1.xml" ContentType="{SLIDE_CT}"/>'
        self.assertIn(slide_override, types)
        types = types.replace(slide_override, f'<Override PartName="ppt/slides/slide1.xml" ContentType="{CHART_CT}"/>')
        types = types.replace('Extension="xml" ContentType="application/xml"', f'Extension="xml" ContentType="{SLIDE_CT}"')
        rels_name = "ppt/slides/_rels/slide1.xml.rels"
        rels_body = archive.read(rels_name).decode().replace(
            "</Relationships>", rel_xml("rId99", OLE_OBJECT, "file:///C:/data/x.xlsx") + "</Relationships>")
        disguised = replace_member(replace_member(out.getvalue(), "[Content_Types].xml", types), rels_name, rels_body)
        self.assertEqual(code_of(lambda: check_office_package(disguised, "pptx")), "EXTERNAL_LINK_NOT_ALLOWED")
        # 진짜 연결 차트는 계속 받는다.
        check_office_package(pptx_with_linked_chart(OLE_OBJECT), "pptx").close()

    def test_recorded_only_external_relationships_accepted(self) -> None:
        for template_type in (ATTACHED_TEMPLATE, ATTACHED_TEMPLATE_STRICT):
            with self.subTest(template_type=template_type):
                data = docx_with_settings_rels(rel_xml("rId1", template_type, "file:///C:/templates/report.dotx"))
                check_office_package(data, "docx").close()
                from daon2_user_api.docx_source import read_docx
                self.assertTrue(any("본문" in block["text"] for block in read_docx(data).blocks))
        for link_type in (OLE_OBJECT, OLE_OBJECT_STRICT, PACKAGE, PACKAGE_STRICT):
            with self.subTest(link_type=link_type):
                data = pptx_with_linked_chart(link_type)
                check_office_package(data, "pptx").close()
                from daon2_user_api.pptx_source import read_pptx
                self.assertTrue(any(block["text"] == "연결 차트 제목" for block in read_pptx(data).blocks))

    def test_other_external_relationships_still_rejected(self) -> None:
        cases = [
            # 외부 그림
            ("pptx", "ppt/slides/_rels/slide1.xml.rels", IMAGE),
            # 슬라이드·본문의 OLE 개체 연결
            ("pptx", "ppt/slides/_rels/slide1.xml.rels", OLE_OBJECT),
            ("docx", "word/_rels/document.xml.rels", OLE_OBJECT),
            # 프레임, 설정 관계 파일의 다른 외부 종류
            ("docx", "word/_rels/document.xml.rels", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/frame"),
            ("docx", "word/_rels/settings.xml.rels", OLE_OBJECT),
            # 비슷하게 생긴 Type
            ("docx", "word/_rels/settings.xml.rels", ATTACHED_TEMPLATE + "x"),
        ]
        for kind, name, rel_type in cases:
            with self.subTest(name=name, rel_type=rel_type):
                bad = make_zip(kind, {name: rels("External", rel_type)})
                self.assertEqual(code_of(lambda: check_office_package(bad, kind)), "EXTERNAL_LINK_NOT_ALLOWED")
        # 차트 경로에 두었어도 콘텐츠 형식이 차트가 아니면 OLE 연결은 거부한다.
        fake = make_zip("pptx", {"ppt/charts/_rels/chart1.xml.rels": rels("External", OLE_OBJECT),
                                 "ppt/charts/chart1.xml": "<root/>"})
        self.assertEqual(code_of(lambda: check_office_package(fake, "pptx")), "EXTERNAL_LINK_NOT_ALLOWED")
        # 진짜 연결 차트의 관계 파일에 외부 그림을 더하면 거부한다.
        mixed = pptx_with_linked_chart(OLE_OBJECT, extra_rel=rel_xml("rId9", IMAGE, "https://example.com/a.png"))
        self.assertEqual(code_of(lambda: check_office_package(mixed, "pptx")), "EXTERNAL_LINK_NOT_ALLOWED")

    def test_doctype_rejected(self) -> None:
        doctype = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
        for name in ("ppt/slides/slide1.xml", "ppt/slides/_rels/slide1.xml.rels"):
            with self.subTest(name=name):
                content = make_zip("pptx", {name: doctype})
                self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")
        utf16 = make_zip("docx", {"word/styles.xml": doctype.encode("utf-16")})
        self.assertEqual(code_of(lambda: check_office_package(utf16, "docx")), "UNSUPPORTED_FORMAT")
        lower = make_zip("docx", {"word/styles.xml": "<?xml version='1.0'?><!doctype x><x/>"})
        self.assertEqual(code_of(lambda: check_office_package(lower, "docx")), "UNSUPPORTED_FORMAT")

    def test_svg_image_with_doctype_is_allowed(self) -> None:
        svg = '<?xml version="1.0"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x.dtd"><svg/>'
        types = CONTENT_TYPES.replace("</Types>", '<Default Extension="svg" ContentType="image/svg+xml"/></Types>')
        content = make_zip("pptx", {"ppt/media/image1.svg": svg}, content_types=types)
        check_office_package(content, "pptx").close()
        override = CONTENT_TYPES.replace(
            "</Types>", '<Override PartName="/ppt/media/a.dat" ContentType="image/svg+xml"/></Types>')
        check_office_package(make_zip("pptx", {"ppt/media/a.dat": svg}, content_types=override), "pptx").close()

    def test_duplicate_override_differing_in_case_rejected(self) -> None:
        types = CONTENT_TYPES.replace(
            "</Types>",
            '<Override PartName="/ppt/slides/slide1.xml" ContentType="image/png"/>'
            '<Override PartName="/PPT/SLIDES/SLIDE1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/></Types>')
        content = make_zip("pptx", {"ppt/slides/slide1.xml": "<!DOCTYPE x><x/>"}, content_types=types)
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_duplicate_default_extension_differing_in_case_rejected(self) -> None:
        types = CONTENT_TYPES.replace(
            "</Types>", '<Default Extension="svg" ContentType="image/svg+xml"/>'
            '<Default Extension="SVG" ContentType="application/xml"/></Types>')
        content = make_zip("pptx", {"ppt/media/a.svg": "<x/>"}, content_types=types)
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_xml_slide_declared_as_image_with_doctype_rejected(self) -> None:
        types = CONTENT_TYPES.replace(
            "</Types>", '<Override PartName="/ppt/slides/slide1.xml" ContentType="image/png"/></Types>')
        content = make_zip("pptx", {"ppt/slides/slide1.xml": "<!DOCTYPE x><p:sld xmlns:p=\"urn:x\"/>"},
                           content_types=types)
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_non_svg_root_with_doctype_rejected_even_if_named_svg(self) -> None:
        for body in ('<?xml version="1.0"?><!DOCTYPE svg><sld/>', '<!DOCTYPE svg><!-- <svg> --><p:sld xmlns:p="urn:x"/>',
                     "<!DOCTYPE svg><svgx/>"):
            content = make_zip("pptx", {"ppt/media/image1.svg.xml": body})
            with self.subTest(body=body):
                self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_xml_member_with_svg_root_and_doctype_accepted(self) -> None:
        bodies = [
            "<!DOCTYPE svg><svg/>",
            '<?xml version="1.0"?>\n<!-- c --><!DOCTYPE svg:svg [<!ENTITY ns "a]>b"><!-- ] -->]>'
            '\n<svg:svg xmlns:svg="http://www.w3.org/2000/svg"/>',
        ]
        payloads = [body.encode("utf-8") for body in bodies]
        payloads.append(b"\xef\xbb\xbf" + bodies[1].encode("utf-8"))
        payloads.append(bodies[1].encode("utf-16"))
        for name in ("ppt/media/a.xml", "ppt/media/B.XML"):
            for payload in payloads:
                content = make_zip("pptx", {name: payload})
                with self.subTest(name=name, payload=payload[:20]):
                    check_office_package(content, "pptx").close()
        utf16_slide = "<!DOCTYPE svg><sld/>".encode("utf-16")
        content = make_zip("pptx", {"ppt/media/a.xml": utf16_slide})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_pi_quote_trick_on_xml_slide_rejected(self) -> None:
        # 재검토 3: DOCTYPE 내부 처리 지시 속 따옴표로 손 판정기를 속이던 사례. lxml 루트는 sld다.
        slide = ("<!DOCTYPE x [<!ENTITY e \"INJ\"><?pi ' ?>]>"
                 '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
                 "<!-- ' ]> <svg -->")
        content = make_zip("pptx", {"ppt/slides/slide1.xml": slide})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_mac_printer_settings_plist_accepted(self) -> None:
        plist = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                 '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict/></plist>')
        content = make_zip("pptx", {"ppt/printerSettings/printerSettings1.bin": plist})
        check_office_package(content, "pptx").close()

    def test_library_default_documents_accepted(self) -> None:
        import docx
        import pptx
        for kind, document in (("pptx", pptx.Presentation()), ("docx", docx.Document())):
            buffer = io.BytesIO()
            document.save(buffer)
            with self.subTest(kind=kind):
                check_office_package(buffer.getvalue(), kind).close()

    def test_rels_with_svg_root_still_checked(self) -> None:
        content = make_zip("pptx", {"ppt/_rels/a.xml.rels": "<!DOCTYPE svg><svg/>"})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_lookalike_hyperlink_type_rejected_strict_allowed(self) -> None:
        bad = make_zip("pptx", {"ppt/slides/_rels/slide1.xml.rels": rels("External", "http://evil.example/x/hyperlink")})
        self.assertEqual(code_of(lambda: check_office_package(bad, "pptx")), "EXTERNAL_LINK_NOT_ALLOWED")
        strict = make_zip("pptx", {"ppt/slides/_rels/slide1.xml.rels": rels(
            "External", "http://purl.oclc.org/ooxml/officeDocument/relationships/hyperlink")})
        check_office_package(strict, "pptx").close()

    def test_doctype_across_read_chunk_boundary_rejected(self) -> None:
        filler = " " * (64 * 1024 - 4)
        content = make_zip("pptx", {"ppt/x.xml": f"<a>{filler}<!DOCTYPE x><x/></a>"})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_encrypted_and_corrupt_rejected(self) -> None:
        encrypted = bytearray(make_zip("pptx"))
        struct.pack_into("<H", encrypted, 6, 1)
        central = bytes(encrypted).index(b"PK\x01\x02")
        struct.pack_into("<H", encrypted, central + 8, 1)
        self.assertEqual(code_of(lambda: check_office_package(bytes(encrypted), "pptx")), "SOURCE_ENCRYPTED")
        ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 512
        self.assertEqual(code_of(lambda: check_office_package(ole, "docx")), "SOURCE_ENCRYPTED")
        good = make_zip("pptx", {"ppt/a.xml": "A" * 200000})
        self.assertEqual(code_of(lambda: check_office_package(good[:-22], "pptx")), "CORRUPTED_SOURCE")
        self.assertEqual(code_of(lambda: check_office_package(b"not a zip", "pptx")), "CORRUPTED_SOURCE")
        crc = bytearray(good)
        crc[crc.index(b"A" * 100) + 150000] ^= 0xFF
        self.assertEqual(code_of(lambda: check_office_package(bytes(crc), "pptx")), "CORRUPTED_SOURCE")

    def test_unsafe_member_names_rejected(self) -> None:
        for kind in ("pptx", "docx"):
            for name in ("../escape.xml", "/absolute.xml", "ppt/../escape.xml", "ppt/./x.xml", "ppt//x.xml",
                         "C:/drive.xml", "ppt/a:b.xml"):
                with self.subTest(kind=kind, name=name):
                    content = make_zip(kind, {name: "<part/>"})
                    self.assertEqual(code_of(lambda: check_office_package(content, kind)), "CORRUPTED_SOURCE")
            # 역슬래시(Windows zipfile은 \를 /로 바꿈)와 NUL(zipfile이 쓸 때 잘라냄)은 이름 바이트를 직접 고친다.
            for raw in (b"ppt\\escape.xml", b"ppt/nul\0ab.xml"):
                content = make_zip(kind, {"pptXescape.xml": "<part/>"}).replace(b"pptXescape.xml", raw)
                with self.subTest(kind=kind, name=raw):
                    self.assertEqual(code_of(lambda: check_office_package(content, kind)), "CORRUPTED_SOURCE")
            # 폴더 항목(끝이 /)은 실제 도구가 흔히 넣으므로 받는다.
            check_office_package(make_zip(kind, {"ppt/": b"", "word/": b""}), kind).close()

    def test_missing_main_part_rejected(self) -> None:
        for kind, other in (("pptx", "docx"), ("docx", "pptx")):
            with self.subTest(kind=kind):
                content = make_zip(other)
                self.assertEqual(code_of(lambda: check_office_package(content, kind)), "UNSUPPORTED_FORMAT")

    def test_python_pptx_and_docx_do_not_resolve_entities(self) -> None:
        import docx.oxml
        import pptx.oxml
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "secret.txt"
            secret.write_text("TOP-SECRET", encoding="utf-8")
            xml = (
                f'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY e SYSTEM "{secret.as_uri()}">]>'
                "<r>&e;</r>"
            )
            for module in (pptx.oxml, docx.oxml):
                with self.subTest(module=module.__name__):
                    try:
                        root = module.parse_xml(xml)
                    except Exception:
                        continue  # 거부해도 안전하다.
                    self.assertNotIn("TOP-SECRET", "".join(root.itertext()))


    def test_library_readers_safe_on_disguised_parts(self) -> None:
        # 비 .xml 이름의 XML 부품: 검사기는 내용으로 XML을 판정해 DOCTYPE을 거부하고, 라이브러리 읽기도 따로 안전한지 확인한다.
        import docx
        import pptx
        laughs = '<!ENTITY a "lol">' + "".join(
            f'<!ENTITY {chr(98 + i)} "{("&" + chr(97 + i) + ";") * 10}">' for i in range(9))
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "secret.txt"
            secret.write_text("TOP-SECRET", encoding="utf-8")
            doctype = f'<!DOCTYPE r [{laughs}<!ENTITY x SYSTEM "{secret.as_uri()}">]>'
            presentation = pptx.Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[5])
            slide.shapes.title.text = "MARKER"
            document = docx.Document()
            document.add_paragraph("MARKER")
            cases = []
            for kind, saved, old, new in (("pptx", presentation, "ppt/slides/slide1.xml", "ppt/slides/slide1.dat"),
                                          ("docx", document, "word/document.xml", "word/document.dat")):
                buffer = io.BytesIO()
                saved.save(buffer)
                # 외부 엔티티만, 내부 증폭만, 둘 다 참조하는 경우를 각각 만든다.
                for payload in ("&x;", "&j;", "&x;&j;"):
                    # docx는 본 파트 이름 확인이 있으므로 원래 document.xml을 참조 없이 남기고 관계만 .dat로 돌린다.
                    cases.append((kind, payload, disguise(buffer.getvalue(), old, new, doctype, payload,
                                                          keep_old=kind == "docx")))
            for kind, payload, content in cases:
                with self.subTest(kind=kind, payload=payload):
                    self.assertEqual(code_of(lambda: check_office_package(content, kind)), "UNSUPPORTED_FORMAT")
                    opener = pptx.Presentation if kind == "pptx" else docx.Document
                    started = time.monotonic()
                    try:
                        loaded = opener(io.BytesIO(content))
                    except Exception:
                        loaded = None  # 빠르게 실패하면 안전하다.
                    self.assertLess(time.monotonic() - started, 5)
                    if loaded is None:
                        continue
                    if kind == "pptx":
                        elements = [slide.element for slide in loaded.slides]
                        self.assertEqual(len(elements), 1)  # 위장 부품이 실제로 읽혔는지 확인
                    else:
                        elements = [loaded.element]
                    text = "".join(etree.tostring(element, encoding="unicode") for element in elements)
                    self.assertNotIn("MARKER", text)
                    self.assertNotIn("TOP-SECRET", text)
                    self.assertNotIn("lollollol", text)


def disguise(content: bytes, old: str, new: str, doctype: str, payload: str, *, keep_old: bool = False) -> bytes:
    """old 부품을 new 이름으로 옮겨 DOCTYPE·엔티티 참조를 넣고, 콘텐츠 형식·관계도 새 이름을 가리키게 한다."""
    old_base, new_base = old.rsplit("/", 1)[1], new.rsplit("/", 1)[1]
    old_rels = f"{old.rsplit('/', 1)[0]}/_rels/{old_base}.rels"
    new_rels = f"{new.rsplit('/', 1)[0]}/_rels/{new_base}.rels"
    source = zipfile.ZipFile(io.BytesIO(content))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info in source.infolist():
            name, data = info.filename, source.read(info)
            if name == old:
                assert data.count(b"MARKER") == 1
                if keep_old:
                    archive.writestr(name, data)
                declaration_end = data.index(b"?>") + 2
                data = data[:declaration_end] + doctype.encode() + data[declaration_end:]
                data = data.replace(b"MARKER", payload.encode())
                name = new
            elif name == old_rels:
                name = new_rels
            elif name == "[Content_Types].xml" or name.endswith(".rels"):
                assert name != "[Content_Types].xml" or old_base.encode() in data
                data = data.replace(old_base.encode(), new_base.encode())
            archive.writestr(name, data)
    return buffer.getvalue()


if __name__ == "__main__":
    unittest.main()
