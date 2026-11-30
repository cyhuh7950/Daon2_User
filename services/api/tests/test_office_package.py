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
        # 비 .xml 이름의 XML 부품은 검사기가 보지 않으므로 실제 라이브러리 읽기가 안전한지 확인한다.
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
                    check_office_package(content, kind).close()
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
