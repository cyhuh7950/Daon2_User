from __future__ import annotations

import io
import math
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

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

    def test_doctype_in_xml_part_with_non_xml_name_rejected(self) -> None:
        content = make_zip("pptx", {"ppt/slides/slide1.dat": '<?xml version="1.0"?><!DOCTYPE x><x/>'})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_svg_image_with_doctype_is_allowed(self) -> None:
        svg = '<?xml version="1.0"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x.dtd"><svg/>'
        types = CONTENT_TYPES.replace("</Types>", '<Default Extension="svg" ContentType="image/svg+xml"/></Types>')
        content = make_zip("pptx", {"ppt/media/image1.svg": svg}, content_types=types)
        check_office_package(content, "pptx").close()
        override = CONTENT_TYPES.replace(
            "</Types>", '<Override PartName="/ppt/media/a.dat" ContentType="image/svg+xml"/></Types>')
        check_office_package(make_zip("pptx", {"ppt/media/a.dat": svg}, content_types=override), "pptx").close()

    def test_doctype_in_member_with_unlisted_content_type_rejected(self) -> None:
        content = make_zip("pptx", {"ppt/media/unknown.zzz": '<!DOCTYPE x><x/>'})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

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

    def test_leading_slash_override_disguise_rejected(self) -> None:
        # 라이브러리는 PartName을 "/"로 시작하는 그대로 비교하므로 이 Override는 무시되고 Default(slide)로 해석된다.
        slide = "<!DOCTYPE x><p:sld xmlns:p=\"urn:x\"/>"
        for part_name in ("ppt/s.dat", "//ppt/s.dat"):
            types = CONTENT_TYPES.replace(
                "</Types>",
                f'<Override PartName="{part_name}" ContentType="image/png"/>'
                '<Default Extension="dat" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/></Types>')
            content = make_zip("pptx", {"ppt/s.dat": slide}, content_types=types)
            with self.subTest(part_name=part_name):
                self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_xml_slide_declared_as_image_with_doctype_rejected(self) -> None:
        types = CONTENT_TYPES.replace(
            "</Types>", '<Override PartName="/ppt/slides/slide1.xml" ContentType="image/png"/></Types>')
        content = make_zip("pptx", {"ppt/slides/slide1.xml": "<!DOCTYPE x><p:sld xmlns:p=\"urn:x\"/>"},
                           content_types=types)
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_non_svg_root_with_doctype_rejected_even_if_named_svg(self) -> None:
        types = CONTENT_TYPES.replace("</Types>", '<Default Extension="svg" ContentType="image/svg+xml"/></Types>')
        for body in ('<?xml version="1.0"?><!DOCTYPE svg><sld/>', "<!DOCTYPE svg><!-- <svg> --><p:sld/>",
                     "<!DOCTYPE svg><svgx/>"):
            content = make_zip("pptx", {"ppt/media/x.svg": body}, content_types=types)
            with self.subTest(body=body):
                self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

    def test_svg_sniffed_regardless_of_content_type(self) -> None:
        bodies = [
            "<!DOCTYPE svg><svg/>",
            '<?xml version="1.0"?>\n<!-- c --><!DOCTYPE svg:svg [<!ENTITY ns "a]>b"><!-- ] -->]>'
            '\n<svg:svg xmlns:svg="http://www.w3.org/2000/svg"/>',
        ]
        payloads = [body.encode("utf-8") for body in bodies]
        payloads.append(b"\xef\xbb\xbf" + bodies[1].encode("utf-8"))
        payloads.append(bodies[1].encode("utf-16"))
        payloads.append(bodies[0].encode("utf-16-be"))
        for payload in payloads:
            content = make_zip("pptx", {"ppt/media/a.dat": payload})
            with self.subTest(payload=payload[:20]):
                check_office_package(content, "pptx").close()
        utf16_slide = "<!DOCTYPE svg><sld/>".encode("utf-16")
        content = make_zip("pptx", {"ppt/media/a.dat": utf16_slide})
        self.assertEqual(code_of(lambda: check_office_package(content, "pptx")), "UNSUPPORTED_FORMAT")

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


if __name__ == "__main__":
    unittest.main()
