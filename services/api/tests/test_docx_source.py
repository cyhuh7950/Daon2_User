"""DOCX 글자 뽑기 시험. 문서는 모두 시험 안에서 코드로 만든다(모델 근거 아님)."""
from __future__ import annotations

import hashlib
import io
import json
import struct
import unittest
import warnings
import zipfile
from html import escape
from unittest.mock import patch

from daon2_user_api import office_package
from daon2_user_api.docx_source import (
    DocxDocument, read_docx, encode_docx_block, decode_docx_block, read_docx_block_view, docx_parts,
)
from daon2_user_api.source_ingest import SourceRejected
import legacy_docx_source_v1 as legacy


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
OR = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
COMPARED = ('block_id', 'ordinal', 'block_type', 'text', 'style_id', 'outline_level', 'table')


def paragraph(text="", *, properties=""):
    return f'<w:p>{properties}<w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'


def table(rows):
    return '<w:tbl>' + ''.join('<w:tr>' + ''.join('<w:tc>' + cell + '</w:tc>' for cell in row) + '</w:tr>' for row in rows) + '</w:tbl>'


def docx_bytes(body=None, *, styles=None, extras=(), document=None, compression=zipfile.ZIP_STORED, rels=None, types=''):
    parts = [
        ('[Content_Types].xml', f'<Types xmlns="{CT}"><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="{MAIN}"/>{types}</Types>'),
        ('_rels/.rels', f'<Relationships xmlns="{R}"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'),
        ('word/document.xml', document if document is not None else f'<w:document xmlns:w="{W}" xmlns:r="{OR}"><w:body>{body if body is not None else paragraph("Hello")}</w:body></w:document>'),
    ]
    if styles is not None:
        parts.append(('word/styles.xml', f'<w:styles xmlns:w="{W}">{styles}</w:styles>'))
    if rels is not None:
        parts.append(('word/_rels/document.xml.rels', f'<Relationships xmlns="{R}">{rels}</Relationships>'))
    parts.extend(extras)
    output = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(output, 'w', compression=compression) as archive:
            for name, value in parts:
                archive.writestr(name, value.encode() if isinstance(value, str) else value)
    return output.getvalue()


def v1_fixtures():
    """기존 엄격 해석기가 받던 문서 표본(예전 시험의 통과 사례)."""
    styles = '<w:style w:type="paragraph" w:styleId="Base"><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style><w:style w:type="paragraph" w:styleId="Title"><w:basedOn w:val="Base"/></w:style>'
    structure = paragraph('') + '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t xml:space="preserve"> 가😀</w:t></w:r><w:r><w:t>나</w:t><w:tab/><w:t>x</w:t><w:br/><w:t>끝 </w:t></w:r></w:p>' + table([[paragraph('57000'), paragraph('KRW')], [paragraph('A'), paragraph('B')]])
    defaults = (
        '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:after="0"/><w:outlineLvl w:val="8"/></w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:pPr/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Heading"><w:basedOn w:val="Normal"/><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>'
        '<w:style w:type="character" w:default="1" w:styleId="Default"><w:rPr><w:b/></w:rPr></w:style>'
        '<w:style w:type="numbering" w:default="1" w:styleId="NoList"><w:name w:val="No List"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="UnusedList"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style>'
        '<w:style w:type="table" w:styleId="Grid"><w:tblPr><w:tblBorders/></w:tblPr></w:style>'
    )
    styled_body = (paragraph('heading', properties='<w:pPr><w:pStyle w:val="Heading"/></w:pPr>') + paragraph('normal')
                   + paragraph('direct', properties='<w:pPr><w:pStyle w:val="Heading"/><w:outlineLvl w:val="3"/></w:pPr>')
                   + '<w:tbl><w:tblPr><w:tblStyle w:val="Grid"/></w:tblPr><w:tblGrid><w:gridCol/></w:tblGrid><w:tr><w:trPr/><w:tc><w:tcPr/>' + paragraph('cell') + paragraph('second') + '</w:tc></w:tr></w:tbl>'
                   + '<w:sectPr><w:pgSz/></w:sectPr>')
    texts = ['A' * 1800] * 16 + ['B' * 300]
    return {
        'structure': docx_bytes(structure, styles=styles),
        'defaults_and_unused_numbering': docx_bytes(styled_body, styles=defaults),
        'empty_header_part': docx_bytes(extras=[('word/header1.xml', f'<w:hdr xmlns:w="{W}">{paragraph("")}</w:hdr>')]),
        'paragraph_count_boundary': docx_bytes(paragraph('') * 64),
        'text_paragraph_boundary': docx_bytes(paragraph('A') * 32),
        'long_paragraph_boundary': docx_bytes(paragraph('가' * 2000)),
        'table_boundary': docx_bytes(table([[paragraph('') * 2] * 8] * 8)),
        'wide_table': docx_bytes(table([[paragraph(f'{r}{c}') for c in range(8)] for r in range(4)])),
        'near_32k_json': docx_bytes(''.join(paragraph(t) for t in texts)),
        'codepoints': docx_bytes(paragraph('before') + paragraph('가😀나') + paragraph('after') + paragraph('last')),
        'padded_members': docx_bytes(paragraph('pad'), extras=[(f'docProps/p{i}.xml', '<meta/>') for i in range(125)]),
    }


def png_bytes():
    from PIL import Image
    output = io.BytesIO()
    Image.new('RGB', (8, 8), (200, 30, 30)).save(output, format='PNG')
    return output.getvalue()


def _add_footnotes(document, notes):
    """python-docx에는 각주 API가 없어 각주 파트를 직접 붙인다."""
    from docx.opc.constants import CONTENT_TYPE, RELATIONSHIP_TYPE
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    body = ''.join(
        f'<w:footnote w:id="{ident}">' + ''.join(
            f'<w:p><w:r><w:footnoteRef/></w:r><w:r><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>' for text in texts
        ) + '</w:footnote>' for ident, texts in notes)
    xml = (f'<w:footnotes xmlns:w="{W}"><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
           f'<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>{body}</w:footnotes>')
    part = Part(PackURI('/word/footnotes.xml'), CONTENT_TYPE.WML_FOOTNOTES, xml.encode(), document.part.package)
    document.part.relate_to(part, RELATIONSHIP_TYPE.FOOTNOTES)


def _footnote_reference(paragraph_obj, ident):
    from docx.oxml import parse_xml
    paragraph_obj._p.append(parse_xml(f'<w:r xmlns:w="{W}"><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteReference w:id="{ident}"/></w:r>'))


def _save(document):
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def real_like_docx():
    """Word에서 흔히 만드는 모양: 그림·자동 번호·머리말 로고·각주·숨김 글자·병합 표·하이퍼링크·절."""
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import parse_xml
    document = Document()
    picture = png_bytes()
    section = document.sections[0]
    header = section.header.paragraphs[0]
    header.add_run().add_picture(io.BytesIO(picture))
    header.add_run('회사 머리말')
    section.footer.paragraphs[0].text = '쪽 꼬리말'
    document.add_heading('보고서 제목', 1)                                  # p:1
    intro = document.add_paragraph('그림 앞 ')                             # p:2
    intro.add_run().add_picture(io.BytesIO(picture))
    intro.add_run('그림 뒤')
    document.add_paragraph('첫째 항목', style='List Number')                # p:3
    document.add_paragraph('둘째 항목', style='List Number')                # p:4
    document.add_paragraph('글머리 항목', style='List Bullet')              # p:5
    hidden = document.add_paragraph('보이는 ')                             # p:6
    run = hidden.add_run('숨긴 글자'); run.font.hidden = True
    hidden.add_run('끝')
    note = document.add_paragraph('각주가 붙은 문장')                       # p:7
    _footnote_reference(note, 1)
    grid = document.add_table(rows=3, cols=3)                              # t:8
    for r in range(3):
        for c in range(3):
            grid.cell(r, c).text = f'칸{r + 1}{c + 1}'
    grid.cell(0, 0).merge(grid.cell(0, 1))                                 # 가로 병합
    grid.cell(1, 2).merge(grid.cell(2, 2))                                 # 세로 병합
    link = document.add_paragraph('누리집: ')                               # p:9
    rel = document.part.relate_to('https://example.com/', RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link._p.append(parse_xml(f'<w:hyperlink xmlns:w="{W}" xmlns:r="{OR}" r:id="{rel}"><w:r><w:t>example.com</w:t></w:r></w:hyperlink>'))
    second = document.add_section()
    second.header.is_linked_to_previous = False
    second.header.paragraphs[0].text = '둘째 절 머리말'
    document.add_paragraph('둘째 절 본문')                                  # p:11 (p:10은 절 나눔 문단)
    _add_footnotes(document, [(1, ['각주 첫 문단', '각주 둘째 문단'])])
    return _save(document)


MC_NS = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
WP_NS = 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'
A_NS = 'http://schemas.openxmlformats.org/drawingml/2006/main'
WPS_NS = 'http://schemas.microsoft.com/office/word/2010/wordprocessingShape'
V_NS = 'urn:schemas-microsoft-com:vml'


def box_content(*texts, inner=''):
    return '<w:txbxContent>' + ''.join(paragraph(t) for t in texts) + inner + '</w:txbxContent>'


def drawing_box(*texts, inner=''):
    """Word 2010 글상자(wps:txbx). 시험용 최소 모양."""
    return (f'<w:drawing><wp:anchor xmlns:wp="{WP_NS}"><a:graphic xmlns:a="{A_NS}"><a:graphicData uri="{WPS_NS}">'
            f'<wps:wsp xmlns:wps="{WPS_NS}"><wps:txbx>{box_content(*texts, inner=inner)}</wps:txbx></wps:wsp>'
            '</a:graphicData></a:graphic></wp:anchor></w:drawing>')


def vml_box(*texts):
    """예전 VML 글상자(v:textbox)."""
    return f'<w:pict><v:shape xmlns:v="{V_NS}"><v:textbox>{box_content(*texts)}</v:textbox></v:shape></w:pict>'


def alternate(choice, fallback):
    return (f'<mc:AlternateContent xmlns:mc="{MC_NS}"><mc:Choice Requires="wps">{choice}</mc:Choice>'
            f'<mc:Fallback>{fallback}</mc:Fallback></mc:AlternateContent>')


class DocxSourceTests(unittest.TestCase):
    def reject(self, content, code=None):
        with self.assertRaisesRegex(SourceRejected, code or '^(CORRUPTED_SOURCE|UNSUPPORTED_FORMAT)$'):
            read_docx(content)

    def rows(self, content):
        return [(b['block_id'], b['kind'], b['text']) for b in read_docx(content).blocks]

    # --- 기존 해석기와 같은 결과 ---

    def test_new_reader_matches_v1_on_v1_fixtures(self):
        for name, content in v1_fixtures().items():
            with self.subTest(name=name):
                old = legacy.read_docx(content)  # 대조 문서가 실제로 v1 통과 문서인지 먼저 확인
                new = read_docx(content)
                self.assertEqual(new.source_sha256, old.source_sha256)
                self.assertEqual([tuple(b[k] for k in COMPARED) for b in new.blocks],
                                 [tuple(b[k] for k in COMPARED) for b in old.blocks])
                self.assertTrue(all(b['kind'] == ('body' if b['table'] is None else 'table') for b in new.blocks))

    def test_old_locators_still_decode_and_view(self):
        for name, content in v1_fixtures().items():
            old = legacy.read_docx(content); new = read_docx(content)
            for block in old.blocks:
                if not block['text']: continue
                with self.subTest(name=name, block=block['block_id']):
                    locator = legacy.encode_docx_block(block['block_id'], 0, len(block['text']))
                    self.assertEqual(decode_docx_block(locator), legacy.decode_docx_block(locator))
                    self.assertEqual(encode_docx_block(block['block_id'], 0, len(block['text'])), locator)
                    view = read_docx_block_view(new, locator)
                    old_view = legacy.read_docx_block_view(old, locator)
                    self.assertEqual([b['block_id'] for b in view['blocks']], [b['block_id'] for b in old_view['blocks']])
                    selected = next(b for b in view['blocks'] if b['block_id'] == view['selected_block_id'])
                    self.assertEqual(selected['text'], block['text'])
        stored = '{"block":"p:2","start":1,"end":2}'
        view = read_docx_block_view(read_docx(v1_fixtures()['codepoints']), stored)
        self.assertEqual([b['text'] for b in view['blocks']], ['before', '가😀나', 'after'])
        self.assertEqual(view['blocks'][1]['text'][view['selected_start']:view['selected_end']], '😀')

    # --- 실제 문서 받기 ---

    def test_accepts_real_like_docx(self):
        content = real_like_docx()
        document = read_docx(content)
        self.assertIsInstance(document, DocxDocument)
        self.assertEqual(document.source_sha256, hashlib.sha256(content).hexdigest())
        rows = [(b['block_id'], b['kind'], b['text']) for b in document.blocks]
        self.assertEqual(rows, [
            ('p:1', 'body', '보고서 제목'),
            ('p:2', 'body', '그림 앞 그림 뒤'),
            ('p:3', 'body', '첫째 항목'),
            ('p:4', 'body', '둘째 항목'),
            ('p:5', 'body', '글머리 항목'),
            ('p:6', 'body', '보이는 끝'),
            ('p:7', 'body', '각주가 붙은 문장'),
            ('t:8:r:1:c:1:p:1', 'table', '칸11'),
            ('t:8:r:1:c:1:p:2', 'table', '칸12'),
            ('t:8:r:1:c:3:p:1', 'table', '칸13'),
            ('t:8:r:2:c:1:p:1', 'table', '칸21'),
            ('t:8:r:2:c:2:p:1', 'table', '칸22'),
            ('t:8:r:2:c:3:p:1', 'table', '칸23'),
            ('t:8:r:2:c:3:p:2', 'table', '칸33'),
            ('t:8:r:3:c:1:p:1', 'table', '칸31'),
            ('t:8:r:3:c:2:p:1', 'table', '칸32'),
            ('p:9', 'body', '누리집: example.com'),
            ('p:10', 'body', ''),
            ('p:11', 'body', '둘째 절 본문'),
            ('hd:1:p:1', 'header', '회사 머리말'),
            ('ft:1:p:1', 'footer', '쪽 꼬리말'),
            ('hd:2:p:1', 'header', '둘째 절 머리말'),
            ('fn:1:p:1', 'footnote', '각주 첫 문단'),
            ('fn:1:p:2', 'footnote', '각주 둘째 문단'),
        ])
        self.assertEqual([b['ordinal'] for b in document.blocks], list(range(1, len(rows) + 1)))
        heading = document.blocks[0]
        self.assertEqual((heading['style_id'], heading['outline_level'], heading['block_type']), ('Heading1', 0, 'paragraph'))
        self.assertEqual(document.blocks[7]['table'], {'body_index': 8, 'row': 1, 'column': 1, 'paragraph': 1})
        self.assertEqual({b['block_type'] for b in document.blocks if b['kind'] != 'body'},
                         {'table_cell_paragraph', 'header_paragraph', 'footer_paragraph', 'footnote_paragraph'})
        self.assertEqual(json.loads(document.native_json),
                         {'serialization_version': 'docx-structure-v2', 'source_sha256': document.source_sha256,
                          'blocks': json.loads(json.dumps(list(document.blocks)))})
        with self.assertRaises(TypeError): document.blocks[0]['text'] = 'changed'
        for block in document.blocks:
            if block['text']:
                locator = encode_docx_block(block['block_id'], 0, len(block['text']))
                view = read_docx_block_view(document, locator)
                selected = next(b for b in view['blocks'] if b['block_id'] == block['block_id'])
                self.assertEqual(selected['text'], block['text'])
        view = read_docx_block_view(document, encode_docx_block('hd:1:p:1', 0, 2))
        self.assertEqual([b['block_id'] for b in view['blocks']], ['hd:1:p:1'])  # 다른 영역 블록은 섞지 않는다
        view = read_docx_block_view(document, encode_docx_block('fn:1:p:1', 0, 2))
        self.assertEqual([b['block_id'] for b in view['blocks']], ['fn:1:p:1', 'fn:1:p:2'])

    def test_hidden_deleted_and_field_code_text_is_not_extracted(self):
        styles = ('<w:style w:type="character" w:styleId="Secret"><w:rPr><w:vanish/></w:rPr></w:style>'
                  '<w:style w:type="paragraph" w:styleId="HiddenPara"><w:rPr><w:vanish/></w:rPr></w:style>')
        body = (
            '<w:p><w:r><w:t>a</w:t></w:r><w:r><w:rPr><w:vanish/></w:rPr><w:t>X</w:t></w:r>'
            '<w:r><w:rPr><w:vanish w:val="0"/></w:rPr><w:t>b</w:t></w:r>'
            '<w:r><w:rPr><w:rStyle w:val="Secret"/></w:rPr><w:t>Y</w:t></w:r></w:p>'
            '<w:p><w:pPr><w:pStyle w:val="HiddenPara"/></w:pPr><w:r><w:t>Z</w:t></w:r><w:r><w:rPr><w:vanish w:val="false"/></w:rPr><w:t>c</w:t></w:r></w:p>'
            '<w:p><w:ins w:id="1" w:author="x"><w:r><w:t>new</w:t></w:r></w:ins><w:del w:id="2" w:author="x"><w:r><w:delText>old</w:delText></w:r></w:del></w:p>'
            '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> PAGE </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>7</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r>'
            '<w:fldSimple w:instr="DATE"><w:r><w:t>2026</w:t></w:r></w:fldSimple></w:p>'
            '<w:sdt><w:sdtPr/><w:sdtContent>' + paragraph('in sdt') + table([[paragraph('sdt cell')]]) + '</w:sdtContent></w:sdt>'
            + paragraph('after') +
            '<w:p><w:r><w:object/><w:t>ole</w:t><w:drawing/><w:sym w:char="F04A"/></w:r><w:smartTag><w:r><w:t>tag</w:t></w:r></w:smartTag></w:p>'
        )
        self.assertEqual(self.rows(docx_bytes(body, styles=styles)), [
            ('p:1', 'body', 'ab'), ('p:2', 'body', 'c'), ('p:3', 'body', 'new'), ('p:4', 'body', '72026'),
            ('p:5', 'body', 'in sdt'), ('t:6:r:1:c:1:p:1', 'table', 'sdt cell'), ('p:7', 'body', 'after'),
            ('p:8', 'body', 'oletag'),
        ])

    def test_tables_merged_nested_and_ragged(self):
        merged = ('<w:tbl><w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>' + paragraph('wide') + '</w:tc><w:tc>' + paragraph('c3') + '</w:tc></w:tr>'
                  '<w:tr><w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr>' + paragraph('tall') + '</w:tc><w:tc>' + paragraph('b') + '</w:tc><w:tc>' + paragraph('c') + '</w:tc></w:tr>'
                  '<w:tr><w:trPr><w:gridBefore w:val="1"/></w:trPr><w:tc>' + paragraph('shifted') + '</w:tc></w:tr>'
                  '<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr>' + paragraph('continued') + '</w:tc><w:tc>' + paragraph('') + '</w:tc></w:tr></w:tbl>')
        nested = table([[paragraph('outer') + table([[paragraph('n1'), paragraph('n2')]]) + paragraph('tail'), '']])
        self.assertEqual(self.rows(docx_bytes(merged + nested)), [
            ('t:1:r:1:c:1:p:1', 'table', 'wide'), ('t:1:r:1:c:3:p:1', 'table', 'c3'),
            ('t:1:r:2:c:1:p:1', 'table', 'tall'), ('t:1:r:2:c:2:p:1', 'table', 'b'), ('t:1:r:2:c:3:p:1', 'table', 'c'),
            ('t:1:r:3:c:2:p:1', 'table', 'shifted'), ('t:1:r:4:c:2:p:1', 'table', ''),
            ('t:2:r:1:c:1:p:1', 'table', 'outer'), ('t:2:r:1:c:1:p:2', 'table', 'n1'),
            ('t:2:r:1:c:1:p:3', 'table', 'n2'), ('t:2:r:1:c:1:p:4', 'table', 'tail'),
        ])

    def test_now_supported_content_is_accepted(self):
        # 예전에는 거부하던 모양. 보안 거부(작업 1)는 아래 시험이 그대로 지킨다.
        bodies = [
            '<w:p><w:r><w:drawing/></w:r></w:p>', '<w:p><w:fldSimple w:instr="field"/></w:p>',
            '<w:p><w:ins><w:r><w:t>changed</w:t></w:r></w:ins></w:p>', '<w:sdt/>', '<w:altChunk/>',
            '<w:p><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>numbered</w:t></w:r></w:p>',
            '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>hidden</w:t></w:r></w:p>',
            table([['<w:tcPr><w:gridSpan w:val="2"/></w:tcPr>' + paragraph('A')]]),
            table([[table([[paragraph('nested')]])]]), table([[paragraph('A'), paragraph('B')], [paragraph('C')]]),
            table([['']]), '<w:p><w:r><w:sym w:char="42"/></w:r></w:p>', 'RAW' + paragraph('visible'),
            '<w:bookmarkStart w:id="0" w:name="x"/>' + paragraph('bookmarked') + '<w:bookmarkEnd w:id="0"/>',
        ]
        for index, body in enumerate(bodies):
            with self.subTest(case=index):
                self.assertIsInstance(read_docx(docx_bytes(body)), DocxDocument)
        numbered = read_docx(docx_bytes(bodies[5]))
        self.assertEqual(numbered.blocks[0]['text'], 'numbered')  # 번호 글자는 붙이지 않는다
        for name, xml in (('word/header1.xml', f'<w:hdr xmlns:w="{W}">{paragraph("unreferenced")}</w:hdr>'),
                          ('word/comments.xml', f'<w:comments xmlns:w="{W}"/>'),
                          ('word/media/image1.png', png_bytes())):
            with self.subTest(part=name):
                self.assertEqual(self.rows(docx_bytes(extras=[(name, xml)])), [('p:1', 'body', 'Hello')])
        styles = '<w:style w:type="paragraph" w:styleId="Base"><w:pPr><w:numPr><w:numId w:val="1"/></w:numPr></w:pPr></w:style><w:style w:type="paragraph" w:styleId="Child"><w:basedOn w:val="Base"/></w:style>'
        self.assertEqual(self.rows(docx_bytes(paragraph('text', properties='<w:pPr><w:pStyle w:val="Child"/></w:pPr>'), styles=styles)), [('p:1', 'body', 'text')])
        broken_styles = ('<w:style w:type="paragraph" w:styleId="Loop"><w:basedOn w:val="Loop"/></w:style>'
                         '<w:style w:type="paragraph" w:styleId="Orphan"><w:basedOn w:val="Missing"/><w:pPr><w:outlineLvl w:val="2"/></w:pPr></w:style>')
        result = read_docx(docx_bytes(paragraph('a', properties='<w:pPr><w:pStyle w:val="Loop"/></w:pPr>')
                                      + paragraph('b', properties='<w:pPr><w:pStyle w:val="Orphan"/></w:pPr>'), styles=broken_styles))
        self.assertEqual([(b['text'], b['outline_level']) for b in result.blocks], [('a', None), ('b', 2)])

    def test_docx_parts_split_by_heading_then_size(self):
        styles = '<w:style w:type="paragraph" w:styleId="H1"><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style><w:style w:type="paragraph" w:styleId="H2"><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>'
        h1 = lambda text: paragraph(text, properties='<w:pPr><w:pStyle w:val="H1"/></w:pPr>')
        h2 = paragraph('sub', properties='<w:pPr><w:pStyle w:val="H2"/></w:pPr>')
        document = read_docx(docx_bytes(paragraph('intro') + h1('A') + paragraph('a1') + h2 + table([[paragraph('x')]]) + h1('B') + paragraph('b1'), styles=styles))
        parts = docx_parts(document)
        self.assertEqual([(n, [b['block_id'] for b in blocks]) for n, blocks in parts],
                         [(1, ['p:1']), (2, ['p:2', 'p:3', 'p:4', 't:5:r:1:c:1:p:1']), (3, ['p:6', 'p:7'])])
        # 제목이 맨 앞이면 빈 앞부분을 만들지 않는다.
        self.assertEqual([n for n, _ in docx_parts(read_docx(docx_bytes(h1('A') + paragraph('a'), styles=styles)))], [1])
        # 제목 1이 없으면 3,000자 근처 문단 경계에서 끊고, 표는 나누지 않는다.
        sized = read_docx(docx_bytes(paragraph('a' * 1000) * 3 + paragraph('b' * 1000) + table([[paragraph('c' * 1500), paragraph('d' * 1500)]]) + paragraph('e' * 4000) + paragraph('f')))
        self.assertEqual([(n, [b['block_id'] for b in blocks]) for n, blocks in docx_parts(sized)],
                         [(1, ['p:1', 'p:2', 'p:3']), (2, ['p:4']), (3, ['t:5:r:1:c:1:p:1', 't:5:r:1:c:2:p:1']), (4, ['p:6']), (5, ['p:7'])])
        # 머리말·꼬리말·각주는 마지막 부분 뒤 별도 부분.
        real = read_docx(real_like_docx())
        parts = docx_parts(real)
        self.assertEqual([n for n, _ in parts], [1, 2])
        self.assertEqual(parts[0][1][0]['block_id'], 'p:1')
        self.assertEqual({b['kind'] for b in parts[0][1]}, {'body', 'table'})
        self.assertEqual([b['block_id'] for b in parts[1][1]], ['hd:1:p:1', 'ft:1:p:1', 'hd:2:p:1', 'fn:1:p:1', 'fn:1:p:2'])
        self.assertEqual(docx_parts(read_docx(docx_bytes(''))), [])
        self.assertEqual([b for _, blocks in docx_parts(real) for b in blocks], list(real.blocks))

    def test_text_boxes_follow_their_anchor_paragraph(self):
        body = (
            paragraph('앞 문단')
            + '<w:p><w:r><w:t>anchor</w:t></w:r><w:r>' + alternate(drawing_box('box A1', 'box A2'), vml_box('box A1', 'box A2')) + '</w:r>'
            + '<w:r>' + vml_box('box B') + '</w:r></w:p>'
            + '<w:p><w:r><w:t>vis</w:t></w:r><w:r><w:rPr><w:vanish/></w:rPr>' + drawing_box('hidden box') + '</w:r></w:p>'
            + table([['<w:p><w:r><w:t>cell</w:t></w:r><w:r>' + drawing_box('cell box') + '</w:r></w:p>']])
            + '<w:p><w:r>' + alternate('<w:drawing/>', vml_box('fallback box')) + '</w:r></w:p>'
            + '<w:p><w:r>' + drawing_box('outer', inner='<w:p><w:r>' + drawing_box('inner') + '</w:r></w:p>') + '</w:r></w:p>'
            + paragraph('끝')
        )
        content = docx_bytes(body)
        document = read_docx(content)
        self.assertEqual([(b['block_id'], b['kind'], b['text']) for b in document.blocks], [
            ('p:1', 'body', '앞 문단'),
            ('p:2', 'body', 'anchor'),
            ('tx:1:p:1', 'textbox', 'box A1'), ('tx:1:p:2', 'textbox', 'box A2'),  # 두 갈래 중 한 번만
            ('tx:2:p:1', 'textbox', 'box B'),
            ('p:3', 'body', 'vis'),  # 숨김 런의 글상자는 뽑지 않는다
            ('t:4:r:1:c:1:p:1', 'table', 'cell'), ('tx:3:p:1', 'textbox', 'cell box'),
            ('p:5', 'body', ''), ('tx:4:p:1', 'textbox', 'fallback box'),
            ('p:6', 'body', ''), ('tx:5:p:1', 'textbox', 'outer'), ('tx:5:p:2', 'textbox', ''), ('tx:6:p:1', 'textbox', 'inner'),
            ('p:7', 'body', '끝'),
        ])
        self.assertEqual({b['block_type'] for b in document.blocks if b['kind'] == 'textbox'}, {'textbox_paragraph'})
        self.assertEqual([b['ordinal'] for b in document.blocks], list(range(1, 16)))
        view = read_docx_block_view(document, encode_docx_block('tx:1:p:1', 0, 3))
        self.assertEqual([b['block_id'] for b in view['blocks']], ['tx:1:p:1', 'tx:1:p:2'])
        self.assertEqual(decode_docx_block(encode_docx_block('tx:20000:p:20000', 0, 1)), ('tx:20000:p:20000', 0, 1))
        for block in ('tx:0:p:1', 'tx:20001:p:1', 'tx:1:r:1:c:1:p:1'):
            with self.subTest(block=block):
                with self.assertRaises(SourceRejected): encode_docx_block(block, 0, 1)
        parts = docx_parts(document)
        self.assertEqual([[b['block_id'] for b in blocks] for _, blocks in parts], [[b['block_id'] for b in document.blocks]])
        # 머리말 안 글상자는 읽지 않는다(본문·표 칸만).
        from docx import Document
        from docx.oxml import parse_xml
        source = Document()
        source.add_paragraph('x')
        header = source.sections[0].header.paragraphs[0]
        header.text = '머리말'
        header._p.append(parse_xml(f'<w:r xmlns:w="{W}">{drawing_box("hd box")}</w:r>'))
        self.assertEqual(self.rows(_save(source)), [('p:1', 'body', 'x'), ('hd:1:p:1', 'header', '머리말')])

    def test_docx_parts_cap_long_parts_at_paragraph_boundaries(self):
        styles = '<w:style w:type="paragraph" w:styleId="H1"><w:pPr><w:outlineLvl w:val="0"/></w:pPr></w:style>'
        h1 = lambda text: paragraph(text, properties='<w:pPr><w:pStyle w:val="H1"/></w:pPr>')
        content = docx_bytes(h1('A') + paragraph('a' * 2500) * 5 + h1('B') + paragraph('b')
                             + h1('C') + paragraph('c' * 7000) + paragraph('z') + paragraph('end'), styles=styles)
        document = read_docx(content)
        parts = docx_parts(document)
        self.assertEqual([(n, [b['block_id'] for b in blocks]) for n, blocks in parts], [
            (1, ['p:1', 'p:2', 'p:3']), (2, ['p:4', 'p:5']), (3, ['p:6']),
            (4, ['p:7', 'p:8']), (5, ['p:9']), (6, ['p:10']), (7, ['p:11', 'p:12'])])
        self.assertTrue(all(sum(len(b['text']) for b in blocks) <= 6000 for _, blocks in parts if len(blocks) > 1))
        self.assertEqual(parts, docx_parts(read_docx(content)))  # 다시 읽어도 같은 번호
        # 제목 1이 없으면 3,000자 규칙 뒤에도 6,000자 넘는 표는 문단 경계에서 나눈다.
        wide = read_docx(docx_bytes(table([[paragraph('x' * 4000), paragraph('y' * 4000)]]) + paragraph('w')))
        self.assertEqual([[b['block_id'] for b in blocks] for _, blocks in docx_parts(wide)],
                         [['t:1:r:1:c:1:p:1'], ['t:1:r:1:c:2:p:1'], ['p:2']])
        # 머리말·꼬리말·각주 부분도 같은 상한.
        from docx import Document
        source = Document()
        source.add_paragraph('본문')
        header = source.sections[0].header
        header.paragraphs[0].text = 'h' * 4000
        header.add_paragraph('i' * 4000)
        source.sections[0].footer.paragraphs[0].text = 'f' * 100
        tail = docx_parts(read_docx(_save(source)))
        self.assertEqual([[b['block_id'] for b in blocks] for _, blocks in tail],
                         [['p:1'], ['hd:1:p:1'], ['hd:1:p:2', 'ft:1:p:1']])

    def test_text_limit(self):
        full = paragraph('A' * 20000) * 100
        self.assertEqual(sum(len(b['text']) for b in read_docx(docx_bytes(full)).blocks), 2_000_000)
        self.reject(docx_bytes(full + paragraph('x')), '^LIMIT_EXCEEDED$')
        self.reject(docx_bytes(paragraph('A' * 20000) * 99 + table([[paragraph('A' * 19999) + paragraph('xy')]])), '^LIMIT_EXCEEDED$')
        self.assertEqual(len(read_docx(docx_bytes(paragraph('😀' * 20000))).blocks[0]['text']), 20000)
        self.reject(docx_bytes(paragraph('😀' * 20001)), '^LIMIT_EXCEEDED$')
        self.assertEqual(len(read_docx(docx_bytes(paragraph('') * 20000)).blocks), 20000)
        self.reject(docx_bytes(paragraph('') * 20001), '^LIMIT_EXCEEDED$')
        # 머리말·각주 글자도 합계에 든다.
        from docx import Document
        document = Document()
        for _ in range(100): document.add_paragraph('A' * 20000)
        document.sections[0].header.paragraphs[0].text = 'x'
        self.reject(_save(document), '^LIMIT_EXCEEDED$')

    def test_native_json_has_no_size_cap(self):
        result = read_docx(docx_bytes(paragraph('x' * 1900) * 40))
        self.assertGreater(len(result.native_json.encode()), 32 * 1024)
        self.assertEqual(json.loads(result.native_json)['blocks'], [dict(b) for b in result.blocks])

    def test_view_of_long_paragraphs_keeps_selected_block(self):
        result = read_docx(docx_bytes(paragraph('a' * 15000) + paragraph('b' * 15000) + paragraph('c' * 15000)))
        view = read_docx_block_view(result, encode_docx_block('p:2', 0, 3))
        self.assertEqual([b['block_id'] for b in view['blocks']], ['p:2'])
        self.assertLessEqual(len(json.dumps(view, ensure_ascii=False, separators=(',', ':')).encode()), 32 * 1024)

    def test_locator_formats_and_bounds(self):
        document = read_docx(v1_fixtures()['codepoints'])
        self.assertEqual(encode_docx_block('p:2', 1, 2), '{"block":"p:2","start":1,"end":2}')
        for block in ('p:20000', 't:20000:r:20000:c:20000:p:20000', 'hd:1:p:1', 'ft:20000:p:20000', 'fn:20000:p:20000'):
            with self.subTest(block=block):
                self.assertEqual(decode_docx_block(encode_docx_block(block, 0, 20000)), (block, 0, 20000))
        for block, start, end in (('p:0', 0, 1), ('p:01', 0, 1), ('p:20001', 0, 1), ('t:1:r:20001:c:1:p:1', 0, 1),
                                  ('hd:0:p:1', 0, 1), ('hd:1:r:1:c:1:p:1', 0, 1), ('fn:1:p:20001', 0, 1), ('ft:1', 0, 1),
                                  ('xx:1:p:1', 0, 1), ('p:1', 0, 20001), ('p:1', 1, 1), ('p:1', -1, 1), ('p:1', True, 2), (1, 0, 1)):
            with self.subTest(block=block, start=start, end=end):
                with self.assertRaises(SourceRejected): encode_docx_block(block, start, end)
        bad = ['{"block":"p:2","start":true,"end":2}', '{"block":"p:2","start":1,"end":1}',
               '{"block":"p:2","start":2,"end":1}', '{"block":"p:02","start":0,"end":1}',
               '{"block":"p:2","start":"1","end":2}', '{"block":"p:2","start":0,"end":2,"extra":0}',
               '{"block":"p:2","start":0,"start":1,"end":2}', '{"block":"p:2","start":-1,"end":2}',
               '{"end":2,"start":0,"block":"p:2"}', 'null', '[]']
        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(SourceRejected): decode_docx_block(value)
        for block, start, end in (('p:2', 0, 4), ('p:9', 0, 1), ('hd:1:p:1', 0, 1)):
            with self.subTest(block=block, start=start, end=end):
                with self.assertRaises(SourceRejected): read_docx_block_view(document, encode_docx_block(block, start, end))
        self.assertEqual(len(read_docx_block_view(document, encode_docx_block('p:4', 0, 1))['blocks']), 2)

    # --- 보안 경계(작업 1 한도) ---

    def test_malformed_parts_raise_source_rejected_not_library_errors(self):
        cases = {
            'foreign_root': docx_bytes(document='<document><body><p><r><t>fake</t></r></p></body></document>'),
            'no_body': docx_bytes(document=f'<w:document xmlns:w="{W}"/>'),
            'broken_xml': docx_bytes(document=f'<w:document xmlns:w="{W}"><w:body>'),
            'foreign_types': docx_bytes(extras=[('[Content_Types].xml', f'<Types xmlns="urn:foreign"/>')]),
            'missing_header_part': docx_bytes(paragraph('x') + '<w:sectPr><w:headerReference w:type="default" r:id="h1"/></w:sectPr>'),
        }
        for name, content in cases.items():
            with self.subTest(name=name): self.reject(content)
        with patch('daon2_user_api.docx_source.Document', side_effect=KeyError('boom')):
            with self.assertRaisesRegex(SourceRejected, '^CORRUPTED_SOURCE$'): read_docx(docx_bytes())
        with self.assertRaises(SourceRejected): read_docx(b'not a zip')
        with self.assertRaises(SourceRejected): read_docx('text')
        with self.assertRaises(SourceRejected): read_docx(b'')

    def test_package_requires_declared_office_document_relationship(self):
        valid = docx_bytes()
        for missing in (True, False):
            with self.subTest(missing=missing):
                output = io.BytesIO()
                with zipfile.ZipFile(io.BytesIO(valid)) as source, zipfile.ZipFile(output, 'w') as target:
                    for name in source.namelist():
                        if name == '_rels/.rels':
                            if missing: continue
                            target.writestr(name, f'<Relationships xmlns="{R}"><Relationship Id="r1" Type="unknown" Target="word/document.xml"/></Relationships>')
                        else: target.writestr(name, source.read(name))
                with self.assertRaises(SourceRejected): read_docx(output.getvalue())

    def test_unsafe_zip_xml_and_relationships_are_rejected(self):
        normal = docx_bytes()
        encrypted = bytearray(normal)
        struct.pack_into('<H', encrypted, 6, 1)
        central = encrypted.index(b'PK\x01\x02')
        struct.pack_into('<H', encrypted, central + 8, 1)
        self.reject(bytes(encrypted), '^SOURCE_ENCRYPTED$')
        corrupted = bytearray(normal)
        corrupted[corrupted.index(b'Hello')] ^= 1
        self.reject(bytes(corrupted), '^CORRUPTED_SOURCE$')
        self.reject(normal[:-22], '^CORRUPTED_SOURCE$')
        for name in ('../escape.xml', '/absolute.xml', 'word/../x.xml', 'word//x.xml'):
            with self.subTest(name=name): self.reject(docx_bytes(extras=[(name, '<meta/>')]), '^CORRUPTED_SOURCE$')
        self.reject(docx_bytes(extras=[('word/document.xml', '<duplicate/>')]), '^CORRUPTED_SOURCE$')
        for encoding in ('utf-8', 'utf-16'):
            with self.subTest(encoding=encoding):
                xml = '<!DOCTYPE meta [<!ENTITY x "value">]><meta>&x;</meta>'.encode(encoding)
                self.reject(docx_bytes(extras=[('docProps/custom.xml', xml)]), '^UNSUPPORTED_FORMAT$')
        document = f'<!DOCTYPE w:document [<!ENTITY x "secret">]><w:document xmlns:w="{W}"><w:body>{paragraph("&x;").replace("&amp;", "&")}</w:body></w:document>'
        self.reject(docx_bytes(document=document), '^UNSUPPORTED_FORMAT$')
        hyperlink = f'<Relationship Id="x" Type="{OR}/hyperlink" TargetMode="External" Target="https://example.com"/>'
        self.assertEqual(self.rows(docx_bytes(rels=hyperlink)), [('p:1', 'body', 'Hello')])
        image = f'<Relationship Id="x" Type="{OR}/image" TargetMode="External" Target="https://example.com/a.png"/>'
        self.reject(docx_bytes(rels=image), '^EXTERNAL_LINK_NOT_ALLOWED$')
        self.reject(docx_bytes(extras=[('word/vbaProject.bin', b'macro')]), '^MACRO_NOT_ALLOWED$')
        macro_type = '<Override PartName="/word/x.xml" ContentType="application/vnd.ms-word.document.macroEnabled.main+xml"/>'
        self.reject(docx_bytes(types=macro_type), '^MACRO_NOT_ALLOWED$')
        for index in range(3):
            with self.subTest(network=index), patch('urllib.request.urlopen', side_effect=AssertionError('no network')), patch('subprocess.run', side_effect=AssertionError('no execution')):
                self.assertEqual(read_docx(real_like_docx()).blocks[0]['text'], '보고서 제목')

    def test_zip_member_limit_and_upload_byte_cap(self):
        for count in (4000, 4001):
            extras = [(f'docProps/p{i}.xml', '<meta/>') for i in range(count - 3)]
            content = docx_bytes(extras=extras)
            if count == 4000: self.assertEqual(self.rows(content), [('p:1', 'body', 'Hello')])
            else: self.reject(content, '^LIMIT_EXCEEDED$')
        baseline = docx_bytes(extras=[('docProps/custom.xml', '<meta><!-- --></meta>')])
        padding = 'A' * (25 * 1024 * 1024 - len(baseline))
        content = docx_bytes(extras=[('docProps/custom.xml', '<meta><!-- ' + padding + '--></meta>')])
        self.assertEqual(len(content), 25 * 1024 * 1024)
        self.assertEqual(self.rows(content), [('p:1', 'body', 'Hello')])
        self.reject(content + b'A', '^LIMIT_EXCEEDED$')

    def test_uncompressed_and_ratio_limits(self):
        self.reject(docx_bytes(extras=[('docProps/core.xml', b'A' * 200000)], compression=zipfile.ZIP_DEFLATED), '^LIMIT_EXCEEDED$')
        content = docx_bytes()
        total = sum(info.file_size for info in zipfile.ZipFile(io.BytesIO(content)).infolist())
        with patch.object(office_package, 'OFFICE_MAX_UNCOMPRESSED', total):
            self.assertEqual(self.rows(content), [('p:1', 'body', 'Hello')])
        with patch.object(office_package, 'OFFICE_MAX_UNCOMPRESSED', total - 1):
            self.reject(content, '^LIMIT_EXCEEDED$')

    def test_deep_xml_is_rejected_without_crash(self):
        deep = '<w:sdt><w:sdtContent>' * 3000 + paragraph('deep') + '</w:sdtContent></w:sdt>' * 3000
        self.reject(docx_bytes(deep), '^CORRUPTED_SOURCE$')


if __name__ == '__main__': unittest.main()
