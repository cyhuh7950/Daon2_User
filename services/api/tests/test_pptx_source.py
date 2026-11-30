"""PPTX 글자 뽑기 시험. 덱은 모두 시험 안에서 코드로 만든다(모델 근거 아님)."""
from __future__ import annotations

import hashlib
import io
import json
import struct
import zlib
import unittest
import warnings
import zipfile
from unittest.mock import patch
from xml.sax.saxutils import escape

from daon2_user_api import office_package
from daon2_user_api.source_ingest import SourceRejected
from daon2_user_api.pptx_source import (
    PptxDocument, read_pptx, encode_pptx_block, decode_pptx_block,
    read_pptx_block_view, pptx_slide_blocks,
)
import legacy_pptx_source_v1 as legacy

P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'
MC = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
NS = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"'
COMPARED = ('block_id', 'ordinal', 'slide', 'object_id', 'block_type', 'text', 'table')


def paragraph(text='value', *, raw=None):
    return '<a:p>' + (raw if raw is not None else f'<a:r><a:t>{escape(text)}</a:t></a:r>') + '</a:p>'


def shape(object_id=2, paras=None, *, placeholder='', extra=''):
    paras = [paragraph()] if paras is None else paras
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{object_id}" name="text"/>'
            f'<p:cNvSpPr/><p:nvPr>{placeholder}</p:nvPr></p:nvSpPr>'
            f'<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/>{"".join(paras)}</p:txBody>{extra}</p:sp>')


def table(object_id=3, rows=(('amount', '57000'), ('currency', 'KRW'))):
    width = len(rows[0])
    cells = ''.join('<a:tr h="1">' + ''.join(
        '<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>' + paragraph(v) +
        '</a:txBody><a:tcPr/></a:tc>' for v in row) + '</a:tr>' for row in rows)
    return (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{object_id}" name="table"/>'
            '<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm/>'
            f'<a:graphic><a:graphicData uri="{A.replace("/main", "/table")}"><a:tbl><a:tblPr/>'
            '<a:tblGrid>' + '<a:gridCol w="1"/>' * width + '</a:tblGrid>' + cells +
            '</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')


def slide(objects=None, *, attributes='', extra=''):
    return (f'<p:sld {NS} {attributes}><p:cSld><p:spTree><p:nvGrpSpPr>'
            '<p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr/>' + (shape() if objects is None else objects) +
            '</p:spTree></p:cSld>' + extra + '</p:sld>')


def relationships(items):
    return f'<Relationships xmlns="{REL}">' + ''.join(
        f'<Relationship Id="{key}" Type="{R}/{kind}" Target="{target}"/>'
        for key, kind, target in items) + '</Relationships>'


def pptx_parts(slides=None, *, order=None, layout_objects='', master_objects=''):
    slides = [slide()] if slides is None else slides
    order = list(range(1, len(slides) + 1)) if order is None else order
    parts = {
        '_rels/.rels': relationships([('main', 'officeDocument', 'ppt/presentation.xml')]),
        'ppt/presentation.xml': f'<p:presentation {NS}><p:sldIdLst>' + ''.join(
            f'<p:sldId id="{255 + n}" r:id="s{n}"/>' for n in order) + '</p:sldIdLst></p:presentation>',
        'ppt/_rels/presentation.xml.rels': relationships(
            [(f's{n}', 'slide', f'slides/slide{n}.xml') for n in range(1, len(slides) + 1)]),
        'ppt/slideLayouts/slideLayout1.xml': slide(layout_objects).replace('p:sld', 'p:sldLayout'),
        'ppt/slideLayouts/_rels/slideLayout1.xml.rels': relationships([('master', 'slideMaster', '../slideMasters/slideMaster1.xml')]),
        'ppt/slideMasters/slideMaster1.xml': slide(master_objects).replace('p:sld', 'p:sldMaster'),
        'ppt/slideMasters/_rels/slideMaster1.xml.rels': relationships([('theme', 'theme', '../theme/theme1.xml')]),
        'ppt/theme/theme1.xml': f'<a:theme xmlns:a="{A}" name="plain"><a:themeElements/></a:theme>',
    }
    for n, xml in enumerate(slides, 1):
        parts[f'ppt/slides/slide{n}.xml'] = xml
        parts[f'ppt/slides/_rels/slide{n}.xml.rels'] = relationships([('layout', 'slideLayout', '../slideLayouts/slideLayout1.xml')])
    overrides = [('ppt/presentation.xml', 'presentation.main')]
    overrides += [(f'ppt/slides/slide{n}.xml', 'slide') for n in range(1, len(slides) + 1)]
    overrides += [('ppt/slideLayouts/slideLayout1.xml', 'slideLayout'), ('ppt/slideMasters/slideMaster1.xml', 'slideMaster')]
    parts['[Content_Types].xml'] = f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>' + ''.join(
        f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.{kind}+xml"/>' for name, kind in overrides) + f'<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>'
    return parts


def zip_bytes(parts=None, *, duplicate=None, compression=zipfile.ZIP_STORED):
    output = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        with zipfile.ZipFile(output, 'w', compression=compression) as archive:
            for name, data in (pptx_parts() if parts is None else parts).items():
                archive.writestr(name, data)
            if duplicate: archive.writestr(duplicate, '<duplicate/>')
    return output.getvalue()


def pptx_bytes():
    return zip_bytes()


def padded_deflate_zip(parts, *, ratio=100):
    """압축 뒤 빈 바이트를 덧대어 선언 압축률을 정확히 맞춘 올바른 deflate zip."""
    output, central = bytearray(), bytearray()
    for name, data in parts.items():
        payload = data.encode() if isinstance(data, str) else data
        compressor = zlib.compressobj(wbits=-15)
        compressed = compressor.compress(payload) + compressor.flush()
        target = max(len(compressed), (len(payload) + ratio - 1) // ratio)
        compressed += b'\0' * (target - len(compressed))
        encoded = name.encode(); crc = zlib.crc32(payload); offset = len(output)
        output += struct.pack('<IHHHHHIIIHH', 0x04034b50, 20, 0, 8, 0, 0, crc, len(compressed), len(payload), len(encoded), 0) + encoded + compressed
        central += struct.pack('<IHHHHHHIIIHHHHHII', 0x02014b50, 20, 20, 0, 8, 0, 0, crc, len(compressed), len(payload), len(encoded), 0, 0, 0, 0, 0, offset) + encoded
    offset = len(output); output += central
    output += struct.pack('<IHHHHIIH', 0x06054b50, 0, 0, len(parts), len(parts), len(central), offset, 0)
    return bytes(output)


def with_notes(parts, notes_xml, slide_no=1):
    """슬라이드에 노트 파트를 붙인다."""
    name = f'ppt/notesSlides/notesSlide{slide_no}.xml'
    parts[name] = notes_xml
    parts['[Content_Types].xml'] = parts['[Content_Types].xml'].replace('</Types>', f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/></Types>')
    parts[f'ppt/slides/_rels/slide{slide_no}.xml.rels'] = relationships([('layout', 'slideLayout', '../slideLayouts/slideLayout1.xml'), ('notes', 'notesSlide', f'../notesSlides/notesSlide{slide_no}.xml')])
    return parts


def mark_cells(xml, attributes):
    """표의 n번째 칸(0부터)에 병합 속성을 붙인다."""
    pieces = xml.split('<a:tc>')
    return pieces[0] + ''.join(('<a:tc %s>' % attributes[n] if n in attributes else '<a:tc>') + piece for n, piece in enumerate(pieces[1:]))


DGM = 'http://schemas.openxmlformats.org/drawingml/2006/diagram'


def smartart_frame(object_id=7, key='rIdDm'):
    return (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{object_id}" name="diagram"/>'
            '<p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr><p:xfrm/>'
            f'<a:graphic><a:graphicData uri="{DGM}"><dgm:relIds xmlns:dgm="{DGM}" r:dm="{key}"/>'
            '</a:graphicData></a:graphic></p:graphicFrame>')


def smartart_point(model, text_paragraphs=None, kind=None):
    body = '' if text_paragraphs is None else '<dgm:t><a:bodyPr/><a:lstStyle/>' + ''.join(paragraph(t) for t in text_paragraphs) + '</dgm:t>'
    return f'<dgm:pt modelId="{model}"' + (f' type="{kind}"' if kind else '') + f'>{body}</dgm:pt>'


SMARTART_DATA = (f'<dgm:dataModel xmlns:dgm="{DGM}" xmlns:a="{A}"><dgm:ptLst>'
                 + smartart_point(0, [''], 'doc') + smartart_point(1, ['대표']) + smartart_point(2, kind='pres')
                 + smartart_point(3, ['']) + smartart_point(4, ['팀장', '', '부팀장']) + smartart_point(5, kind='parTrans')
                 + '</dgm:ptLst><dgm:cxnLst/></dgm:dataModel>')


def with_smartart(parts, data=SMARTART_DATA, slide_no=1):
    """슬라이드에 SmartArt 데이터 파트를 붙인다(python-pptx로는 만들 수 없어 손으로 만든다)."""
    name = 'ppt/diagrams/data1.xml'
    parts[name] = data
    parts['[Content_Types].xml'] = parts['[Content_Types].xml'].replace('</Types>', f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-officedocument.drawingml.diagramData+xml"/></Types>')
    parts[f'ppt/slides/_rels/slide{slide_no}.xml.rels'] = relationships([('layout', 'slideLayout', '../slideLayouts/slideLayout1.xml'), ('rIdDm', 'diagramData', '../diagrams/data1.xml')])
    return parts


def notes(objects):
    return slide(objects).replace('p:sld', 'p:notes')


def v1_fixtures():
    """기존 엄격 해석기가 받던 덱(예전 시험이 만들던 통과 덱 전부)."""
    guide = shape(2, [paragraph('Template instruction')], placeholder='<p:ph type="title"/>')
    fixtures = {
        'order_and_runs': pptx_parts([slide(table()), slide(shape(2, [paragraph('', raw='<a:r><a:t> 가</a:t></a:r><a:r><a:t>😀나 </a:t></a:r><a:br/><a:r><a:t>tail</a:t></a:r><a:tab/>'), paragraph('')]))], order=[2, 1]),
        'template_guides': pptx_parts(layout_objects=guide, master_objects=guide),
        'inactive_dt_guide': pptx_parts(layout_objects=shape(3, [paragraph('inactive guide')], placeholder='<p:ph type="dt"/>')),
        'geometry': pptx_parts([slide(shape().replace('<p:spPr/>', '<p:spPr><a:xfrm><a:off x="1" y="2"/><a:ext cx="3" cy="4"/></a:xfrm></p:spPr>'))]),
        'codepoints': pptx_parts([slide(shape(2, [paragraph('before'), paragraph('가😀나'), paragraph('after')])), slide(shape(2, [paragraph('other slide')]))]),
        'empty_16_slides': pptx_parts([slide('') for _ in range(16)]),
        'shapes_64': pptx_parts([slide(''.join(shape(n + 2, []) for n in range(64)))]),
        'paragraphs_128': pptx_parts([slide(shape(2, [paragraph('') for _ in range(128)]))]),
        'nonempty_32': pptx_parts([slide(shape(2, [paragraph(f'v{n}') for n in range(32)]))]),
        'table_64_columns': pptx_parts([slide(table(rows=(tuple('' for _ in range(64)),)))]),
        'emoji_2000': pptx_parts([slide(shape(2, [paragraph('😀' * 2000)]))]),
        'mixed_objects': pptx_parts([slide(shape(5, [paragraph('제목')]) + table(9, rows=(('a', 'b'), ('c', 'd'), ('e', 'f'))) + shape(7, [paragraph('끝'), paragraph('')])), slide(shape(2, [paragraph('Code: REF-DELTA-17 가😀나'), paragraph('Date: 2026-12-08')]))]),
    }
    parts = pptx_parts()
    parts['ppt/theme/theme1.xml'] = f'<a:theme xmlns:a="{A}"><a:themeElements/><a:objectDefaults><a:spDef><a:spPr/><a:bodyPr/><a:lstStyle/><a:style><a:lnRef idx="0"/></a:style></a:spDef></a:objectDefaults></a:theme>'
    fixtures['theme_defaults'] = parts
    fixtures['empty_notes'] = with_notes(pptx_parts(), notes(shape(2, [paragraph('')], placeholder='<p:ph type="body"/>')))
    parts = pptx_parts()
    for n in range(256 - len(parts)):
        parts[f'ppt/theme/theme{n + 2}.xml'] = f'<a:theme xmlns:a="{A}"><a:themeElements/></a:theme>'
        parts['[Content_Types].xml'] = parts['[Content_Types].xml'].replace('</Types>', f'<Override PartName="/ppt/theme/theme{n + 2}.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>')
    fixtures['members_256'] = parts
    return {name: zip_bytes(parts) for name, parts in fixtures.items()}


def png_bytes():
    from PIL import Image
    output = io.BytesIO()
    Image.new('RGB', (4, 4), (200, 30, 30)).save(output, format='PNG')
    return output.getvalue()


def deck_bytes(presentation):
    output = io.BytesIO()
    presentation.save(output)
    return output.getvalue()


def textbox(shapes, text):
    from pptx.util import Inches
    box = shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    box.text_frame.text = text
    return box


def real_like_deck():
    """실제 덱과 비슷한 30장 덱과 기대 블록 번호를 돌려준다."""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches
    deck = Presentation()
    blank, content_layout = deck.slide_layouts[6], deck.slide_layouts[1]
    expected = {}
    first = deck.slides.add_slide(blank)
    expected['cover'] = textbox(first.shapes, '표지 제목').shape_id
    # 2: 글머리표·번호가 있는 본문 개체 틀
    second = deck.slides.add_slide(content_layout)
    second.shapes.title.text = '목차'
    body = second.placeholders[1].text_frame
    body.text = '첫째'
    sub = body.add_paragraph(); sub.text = '둘째'; sub.level = 1
    numbered = body.add_paragraph(); numbered.text = '셋째'
    props = numbered._p.get_or_add_pPr()
    props.append(props.makeelement(f'{{{A}}}buAutoNum', {'type': 'arabicPeriod'}))
    expected['title'] = second.shapes.title.shape_id
    expected['body'] = second.placeholders[1].shape_id
    # 3: 그림과 설명
    third = deck.slides.add_slide(blank)
    third.shapes.add_picture(io.BytesIO(png_bytes()), Inches(1), Inches(2))
    expected['caption'] = textbox(third.shapes, '그림 설명').shape_id
    # 4: 묶음 도형(안쪽 묶음 포함)
    fourth = deck.slides.add_slide(blank)
    group = fourth.shapes.add_group_shape()
    expected['grouped'] = textbox(group.shapes, '묶음 안 글자').shape_id
    inner = group.shapes.add_group_shape()
    expected['nested'] = textbox(inner.shapes, '안쪽 묶음').shape_id
    expected['after_group'] = textbox(fourth.shapes, '묶음 뒤').shape_id
    # 5: 병합 셀 표
    fifth = deck.slides.add_slide(blank)
    frame = fifth.shapes.add_table(3, 3, Inches(1), Inches(1), Inches(6), Inches(2))
    grid = frame.table
    for r in range(3):
        for c in range(3):
            grid.cell(r, c).text = f'칸{r + 1}{c + 1}'
    grid.cell(0, 1).text = '숨은 칸'
    grid.cell(0, 0).merge(grid.cell(0, 1))
    grid.cell(0, 0).text = '병합 머리'
    grid.cell(1, 0).merge(grid.cell(2, 0))
    grid.cell(1, 0).text = '세로 병합'
    expected['table'] = frame.shape_id
    # 6: 슬라이드 노트
    sixth = deck.slides.add_slide(blank)
    textbox(sixth.shapes, '노트 있는 장')
    sixth.notes_slide.notes_text_frame.text = '발표자 메모'
    expected['notes'] = sixth.notes_slide.notes_placeholder.shape_id
    # 7: 차트 제목
    seventh = deck.slides.add_slide(blank)
    data = CategoryChartData(); data.categories = ['1분기', '2분기']; data.add_series('매출', (1.0, 2.0))
    chart_frame = seventh.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(5), Inches(3), data)
    chart_frame.chart.has_title = True
    chart_frame.chart.chart_title.text_frame.text = '매출 추이'
    expected['chart'] = chart_frame.shape_id
    # 8: 외부 하이퍼링크
    eighth = deck.slides.add_slide(blank)
    link = textbox(eighth.shapes, '')
    run = link.text_frame.paragraphs[0].add_run(); run.text = '누리집'
    run.hyperlink.address = 'https://example.com/'
    expected['link'] = link.shape_id
    for n in range(9, 31):
        textbox(deck.slides.add_slide(blank).shapes, f'슬라이드 {n}')
    return deck_bytes(deck), expected


class PptxSourceTests(unittest.TestCase):
    def reject(self, parts, code=None):
        with self.assertRaisesRegex(SourceRejected, code or '^(CORRUPTED_SOURCE|UNSUPPORTED_FORMAT)$'):
            read_pptx(zip_bytes(parts))

    def texts(self, parts):
        return [b['text'] for b in read_pptx(zip_bytes(parts)).blocks]

    # --- 기존 해석기와 같은 결과 ---

    def test_new_reader_matches_v1_on_v1_fixtures(self):
        for name, content in v1_fixtures().items():
            with self.subTest(name=name):
                old = legacy.read_pptx(content)  # 대조 덱이 실제로 v1 통과 덱인지 먼저 확인
                new = read_pptx(content)
                self.assertEqual(new.source_sha256, old.source_sha256)
                self.assertEqual([tuple(b[k] for k in COMPARED) for b in new.blocks],
                                 [tuple(b[k] for k in COMPARED) for b in old.blocks])
                self.assertTrue(all(b['kind'] in {'shape', 'table'} for b in new.blocks))

    def test_old_locators_still_decode_and_view(self):
        for name, content in v1_fixtures().items():
            old = legacy.read_pptx(content); new = read_pptx(content)
            for block in old.blocks:
                if not block['text']: continue
                with self.subTest(name=name, block=block['block_id']):
                    locator = legacy.encode_pptx_block(block['block_id'], 0, len(block['text']))
                    self.assertEqual(decode_pptx_block(locator), legacy.decode_pptx_block(locator))
                    self.assertEqual(encode_pptx_block(block['block_id'], 0, len(block['text'])), locator)
                    view = read_pptx_block_view(new, locator)
                    selected = next(b for b in view['blocks'] if b['block_id'] == view['selected_block_id'])
                    self.assertEqual(selected['text'], block['text'])
        stored = '{"block":"s:1:sp:2:p:2","start":1,"end":2}'
        view = read_pptx_block_view(read_pptx(v1_fixtures()['codepoints']), stored)
        self.assertEqual([b['text'] for b in view['blocks']], ['before', '가😀나', 'after'])
        self.assertEqual(view['blocks'][1]['text'][view['selected_start']:view['selected_end']], '😀')

    def test_slide_list_order_not_filename_order(self):
        content = v1_fixtures()['order_and_runs']
        result = read_pptx(content)
        self.assertIsInstance(result, PptxDocument)
        self.assertEqual(result.source_sha256, hashlib.sha256(content).hexdigest())
        self.assertEqual([b['block_id'] for b in result.blocks], ['s:1:sp:2:p:1', 's:1:sp:2:p:2', 's:2:tb:3:r:1:c:1:p:1', 's:2:tb:3:r:1:c:2:p:1', 's:2:tb:3:r:2:c:1:p:1', 's:2:tb:3:r:2:c:2:p:1'])
        self.assertEqual([b['text'] for b in result.blocks], [' 가😀나 \ntail\t', '', 'amount', '57000', 'currency', 'KRW'])
        self.assertEqual([b['ordinal'] for b in result.blocks], [1, 2, 3, 4, 5, 6])
        native = json.loads(result.native_json)
        self.assertEqual(set(native), {'serialization_version', 'source_sha256', 'blocks'})
        self.assertEqual(native['serialization_version'], 'pptx-structure-v2')
        self.assertEqual(native['blocks'][2]['kind'], 'table')
        with self.assertRaises(TypeError): result.blocks[0]['text'] = 'changed'
        with self.assertRaises(TypeError): result.blocks[2]['table']['row'] = 9

    # --- 실제 덱 받기 ---

    def test_accepts_real_like_deck(self):
        content, ids = real_like_deck()
        result = read_pptx(content)
        blocks = {b['block_id']: b for b in result.blocks}
        self.assertEqual(len(blocks), len(result.blocks))
        self.assertEqual(sorted({b['slide'] for b in result.blocks}), list(range(1, 31)))
        self.assertEqual(blocks[f's:1:sp:{ids["cover"]}:p:1']['text'], '표지 제목')
        self.assertEqual([blocks[f's:2:sp:{ids["body"]}:p:{n}']['text'] for n in (1, 2, 3)], ['첫째', '둘째', '셋째'])
        self.assertEqual(blocks[f's:2:sp:{ids["title"]}:p:1']['text'], '목차')
        self.assertEqual([b['text'] for b in pptx_slide_blocks(result, 3)], ['그림 설명'])
        self.assertEqual([b['block_id'] for b in pptx_slide_blocks(result, 4)],
                         [f's:4:sp:{ids["grouped"]}:p:1', f's:4:sp:{ids["nested"]}:p:1', f's:4:sp:{ids["after_group"]}:p:1'])
        self.assertEqual([b['text'] for b in pptx_slide_blocks(result, 4)], ['묶음 안 글자', '안쪽 묶음', '묶음 뒤'])
        cells = [(b['table']['row'], b['table']['column'], b['text']) for b in pptx_slide_blocks(result, 5)]
        self.assertEqual(cells, [(1, 1, '병합 머리'), (1, 3, '칸13'), (2, 1, '세로 병합'), (2, 2, '칸22'), (2, 3, '칸23'), (3, 2, '칸32'), (3, 3, '칸33')])
        self.assertTrue(all(b['kind'] == 'table' and b['block_type'] == 'table_cell_paragraph' for b in pptx_slide_blocks(result, 5)))
        self.assertNotIn('숨은 칸', [b['text'] for b in result.blocks])
        note = blocks[f's:6:nt:{ids["notes"]}:p:1']
        self.assertEqual((note['text'], note['kind'], note['slide'], note['table']), ('발표자 메모', 'notes', 6, None))
        self.assertEqual(pptx_slide_blocks(result, 6)[-1]['kind'], 'notes')
        chart = blocks[f's:7:sp:{ids["chart"]}:p:1']
        self.assertEqual((chart['text'], chart['kind']), ('매출 추이', 'chart_title'))
        self.assertEqual(blocks[f's:8:sp:{ids["link"]}:p:1']['text'], '누리집')
        self.assertEqual(blocks[f's:30:sp:{pptx_slide_blocks(result, 30)[0]["object_id"]}:p:1']['text'], '슬라이드 30')
        self.assertEqual([b['ordinal'] for b in result.blocks], list(range(1, len(result.blocks) + 1)))
        # 노트 근거도 번호로 다시 열린다.
        view = read_pptx_block_view(result, encode_pptx_block(note['block_id'], 0, 2))
        self.assertEqual(view['selected_block_id'], note['block_id'])
        self.assertEqual(view['serialization_version'], 'pptx-structure-v2')

    def test_hidden_slide_keeps_numbering(self):
        from pptx import Presentation
        deck = Presentation()
        for n in (1, 2, 3):
            textbox(deck.slides.add_slide(deck.slide_layouts[6]).shapes, f'장 {n}')
        deck.slides[1]._element.set('show', '0')
        result = read_pptx(deck_bytes(deck))
        self.assertEqual([(b['slide'], b['text']) for b in result.blocks], [(1, '장 1'), (3, '장 3')])
        self.assertTrue(result.blocks[1]['block_id'].startswith('s:3:'))
        self.assertEqual(pptx_slide_blocks(result, 2), [])
        # XML로 만든 덱도 같다(숨김 장의 노트도 건너뜀).
        parts = with_notes(pptx_parts([slide(shape(2, [paragraph('a')])), slide(shape(2, [paragraph('b')]), attributes='show="false"'), slide(shape(2, [paragraph('c')]))]), notes(shape(3, [paragraph('메모')], placeholder='<p:ph type="body"/>')), 2)
        self.assertEqual([(b['slide'], b['text']) for b in read_pptx(zip_bytes(parts)).blocks], [(1, 'a'), (3, 'c')])

    def test_now_supported_content_is_accepted(self):
        bullet = paragraph(raw='<a:pPr><a:buChar char="*"/></a:pPr><a:r><a:t>value</a:t></a:r>')
        cases = {
            'bullet': (pptx_parts([slide(shape(paras=[bullet]))]), ['value']),
            'field': (pptx_parts([slide(shape(paras=[paragraph(raw='<a:r><a:t>쪽 </a:t></a:r><a:fld id="{1}" type="slidenum"><a:t>3</a:t></a:fld>')]))]), ['쪽 3']),
            'hyperlink_run': (pptx_parts([slide(shape(paras=[paragraph(raw='<a:r><a:rPr><a:hlinkClick r:id=""/></a:rPr><a:t>링크</a:t></a:r>')]))]), ['링크']),
            'picture_connector_empty_group': (pptx_parts([slide('<p:pic/><p:grpSp/><p:cxnSp/>' + shape())]), ['value']),
            'unknown_extension': (pptx_parts([slide(shape(extra='<p:extLst><p:ext uri="urn:unknown"><a:t>hidden</a:t></p:ext></p:extLst>'))]), ['value']),
            'text_outside_body': (pptx_parts([slide(shape().replace('<p:spPr/>', '<p:spPr><a:p><a:r><a:t>hidden meaning</a:t></a:r></a:p></p:spPr>'))]), ['value']),
            'hidden_shape': (pptx_parts([slide(shape(2, [paragraph('숨김')]).replace('name="text"', 'name="text" hidden="1"') + shape(3))]), ['value']),
            'foreign_run': (pptx_parts([slide(shape().replace('<a:r>', '<x:r xmlns:x="urn:foreign">').replace('</a:r>', '</x:r>'))]), ['']),
            'transition_timing': (pptx_parts([slide(extra='<p:transition/><p:timing/>')]), ['value']),
            'more_than_16_slides': (pptx_parts([slide(shape(2, [paragraph(str(n))])) for n in range(1, 18)]), [str(n) for n in range(1, 18)]),
            'layout_decoration': (pptx_parts(layout_objects=shape(2, [paragraph('visible inherited content')]) + '<p:pic/>'), ['value']),
            'active_footer': (pptx_parts(layout_objects=shape(3, [paragraph('guide')], placeholder='<p:ph type="dt"/>')), ['value']),
            'unreferenced_slide': (None, ['value']),
            'grid_span': (pptx_parts([slide(mark_cells(table(rows=(('머리', '숨김'), ('a', 'b'))), {0: 'gridSpan="2"', 1: 'hMerge="1"'}))]), ['머리', 'a', 'b']),
            'row_span': (pptx_parts([slide(mark_cells(table(rows=(('위', 'x'), ('숨김', 'y'))), {0: 'rowSpan="2"', 2: 'vMerge="true"'}))]), ['위', 'x', 'y']),
        }
        unreferenced = pptx_parts([slide(), slide(shape(2, [paragraph('not listed')]))])
        unreferenced['ppt/presentation.xml'] = unreferenced['ppt/presentation.xml'].replace('<p:sldId id="257" r:id="s2"/>', '')
        cases['unreferenced_slide'] = (unreferenced, ['value'])
        for name, (parts, expected) in cases.items():
            with self.subTest(name=name): self.assertEqual(self.texts(parts), expected)
        merged = read_pptx(zip_bytes(cases['grid_span'][0]))
        self.assertEqual([b['block_id'] for b in merged.blocks], ['s:1:tb:3:r:1:c:1:p:1', 's:1:tb:3:r:2:c:1:p:1', 's:1:tb:3:r:2:c:2:p:1'])

    def test_notes_and_template_parts(self):
        guide = shape(2, [paragraph('Template instruction')], placeholder='<p:ph type="title"/>')
        self.assertEqual(self.texts(pptx_parts(layout_objects=guide, master_objects=guide)), ['value'])
        parts = with_notes(pptx_parts(), notes(
            '<p:sp><p:nvSpPr><p:cNvPr id="2" name="img"/><p:cNvSpPr/><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
            + shape(3, [paragraph('첫 메모'), paragraph('둘째 메모')], placeholder='<p:ph type="body" idx="1"/>')
            + shape(4, [paragraph('5')], placeholder='<p:ph type="sldNum" idx="5"/>')))
        result = read_pptx(zip_bytes(parts))
        self.assertEqual([(b['block_id'], b['kind'], b['block_type'], b['text']) for b in result.blocks],
                         [('s:1:sp:2:p:1', 'shape', 'shape_paragraph', 'value'),
                          ('s:1:nt:3:p:1', 'notes', 'notes_paragraph', '첫 메모'),
                          ('s:1:nt:3:p:2', 'notes', 'notes_paragraph', '둘째 메모')])

    def test_smartart_text_is_extracted(self):
        parts = with_smartart(pptx_parts([slide(shape() + smartart_frame(7) + shape(9, [paragraph('뒤')]))]))
        result = read_pptx(zip_bytes(parts))
        self.assertEqual([(b['block_id'], b['kind'], b['block_type'], b['object_id'], b['text']) for b in result.blocks],
                         [('s:1:sp:2:p:1', 'shape', 'shape_paragraph', 2, 'value'),
                          ('s:1:dg:7:p:1', 'smartart', 'shape_paragraph', 7, '대표'),
                          ('s:1:dg:7:p:2', 'smartart', 'shape_paragraph', 7, '팀장'),
                          ('s:1:dg:7:p:3', 'smartart', 'shape_paragraph', 7, '부팀장'),
                          ('s:1:sp:9:p:1', 'shape', 'shape_paragraph', 9, '뒤')])
        view = read_pptx_block_view(result, encode_pptx_block('s:1:dg:7:p:2', 0, 2))
        self.assertEqual(view['selected_block_id'], 's:1:dg:7:p:2')
        # 데이터 파트가 없거나 깨졌으면 그 SmartArt만 건너뛴다.
        broken = {
            'missing_relationship': with_smartart(pptx_parts([slide(shape() + smartart_frame(7, key='rIdNone'))])),
            'broken_xml': with_smartart(pptx_parts([slide(shape() + smartart_frame(7))]), data='<dgm:dataModel'),
            'wrong_root': with_smartart(pptx_parts([slide(shape() + smartart_frame(7))]), data=f'<a:theme xmlns:a="{A}"/>'),
            'no_relationship_ids': pptx_parts([slide(shape() + smartart_frame(7).replace(f'<dgm:relIds xmlns:dgm="{DGM}" r:dm="rIdDm"/>', ''))]),
        }
        for name, parts in broken.items():
            with self.subTest(name=name): self.assertEqual(self.texts(parts), ['value'])
        too_long = SMARTART_DATA.replace('대표', '가' * 20001)
        self.reject(with_smartart(pptx_parts([slide(smartart_frame(7))]), data=too_long), '^LIMIT_EXCEEDED$')

    def test_duplicate_object_ids_get_occurrence_numbers(self):
        parts = pptx_parts([slide(shape(2, [paragraph('첫째')]) + shape(2, [paragraph('둘째'), paragraph('')]) + table(2, rows=(('칸',),)) + shape(3))])
        parts = with_notes(parts, notes(shape(4, [paragraph('메모1')], placeholder='<p:ph type="body"/>') + shape(4, [paragraph('메모2')])))
        result = read_pptx(zip_bytes(parts))
        self.assertEqual([(b['block_id'], b['object_id'], b['text']) for b in result.blocks],
                         [('s:1:sp:2:p:1', 2, '첫째'), ('s:1:sp:2:d:2:p:1', 2, '둘째'), ('s:1:sp:2:d:2:p:2', 2, ''),
                          ('s:1:tb:2:d:3:r:1:c:1:p:1', 2, '칸'), ('s:1:sp:3:p:1', 3, 'value'),
                          ('s:1:nt:4:p:1', 4, '메모1'), ('s:1:nt:4:d:2:p:1', 4, '메모2')])
        for block in result.blocks:
            if not block['text']: continue
            with self.subTest(block=block['block_id']):
                view = read_pptx_block_view(result, encode_pptx_block(block['block_id'], 0, len(block['text'])))
                self.assertEqual(view['selected_block_id'], block['block_id'])
        # 옛 형식 번호도 그대로 풀린다.
        self.assertEqual(decode_pptx_block('{"block":"s:1:sp:2:p:1","start":0,"end":2}'), ('s:1:sp:2:p:1', 0, 2))

    def test_alternate_content_uses_fallback(self):
        alternate = (f'<mc:AlternateContent xmlns:mc="{MC}"><mc:Choice Requires="p14">{shape(4, [paragraph("choice")])}</mc:Choice>'
                     f'<mc:Fallback>{shape(5, [paragraph("fallback")])}</mc:Fallback></mc:AlternateContent>')
        result = read_pptx(zip_bytes(pptx_parts([slide(shape() + alternate)])))
        self.assertEqual([(b['block_id'], b['text']) for b in result.blocks], [('s:1:sp:2:p:1', 'value'), ('s:1:sp:5:p:1', 'fallback')])

    # --- 거부 ---

    def test_malformed_parts_raise_source_rejected_not_library_errors(self):
        cases = {}
        parts = pptx_parts(); parts['ppt/slides/slide1.xml'] = '<svg xmlns="http://www.w3.org/2000/svg"><text>x</text></svg>'
        cases['svg_slide_root'] = parts
        parts = pptx_parts(); parts['ppt/slides/slide1.xml'] = '<p:sld ' + NS + '><p:cSld>'
        cases['broken_xml'] = parts
        parts = pptx_parts([slide(), slide()]); del parts['ppt/slides/slide1.xml']
        cases['missing_slide_part'] = parts
        parts = pptx_parts(); parts['ppt/presentation.xml'] = parts['ppt/presentation.xml'].replace('r:id="s1"', 'r:id="nothing"')
        cases['unknown_slide_relationship'] = parts
        parts = pptx_parts(); parts['ppt/presentation.xml'] = parts['ppt/presentation.xml'].replace('<p:sldId id="256" r:id="s1"/>', '<p:sldId id="256"/>')
        cases['slide_without_relationship'] = parts
        parts = pptx_parts(); parts['ppt/slides/slide1.xml'] = f'<p:sld {NS}><p:cSld/></p:sld>'
        cases['slide_without_shape_tree'] = parts
        parts = pptx_parts(); parts['ppt/presentation.xml'] = f'<p:notPresentation {NS}/>'
        cases['wrong_presentation_root'] = parts
        cases['invalid_object_id'] = pptx_parts([slide(shape().replace('id="2"', 'id="abc"'))])
        cases['zero_object_id'] = pptx_parts([slide(shape().replace('id="2"', 'id="0"'))])
        for name, parts in cases.items():
            with self.subTest(name=name): self.reject(parts)
        with patch('daon2_user_api.pptx_source.Presentation', side_effect=KeyError('boom')):
            with self.assertRaisesRegex(SourceRejected, '^CORRUPTED_SOURCE$'): read_pptx(pptx_bytes())
        with self.assertRaises(SourceRejected): read_pptx(b'not a zip')
        with self.assertRaises(SourceRejected): read_pptx('text')

    def test_slide_and_text_limits(self):
        from pptx import Presentation
        for count in (300, 301):
            deck = Presentation()
            for _ in range(count): deck.slides.add_slide(deck.slide_layouts[6])
            textbox(deck.slides[count - 1].shapes, '마지막')
            if count == 300:
                result = read_pptx(deck_bytes(deck))
                self.assertEqual([(b['slide'], b['text']) for b in result.blocks], [(300, '마지막')])
            else:
                with self.assertRaisesRegex(SourceRejected, '^LIMIT_EXCEEDED$'): read_pptx(deck_bytes(deck))
        # 숨김 장도 장 수에 든다.
        self.reject(pptx_parts([slide('', attributes='show="0"') for _ in range(301)]), '^LIMIT_EXCEEDED$')
        full = [paragraph('가' * 20000) for _ in range(100)]
        self.assertEqual(sum(len(t) for t in self.texts(pptx_parts([slide(shape(2, full))]))), 2_000_000)
        self.reject(pptx_parts([slide(shape(2, full) + shape(3, [paragraph('x')]))]), '^LIMIT_EXCEEDED$')
        self.reject(pptx_parts([slide(shape(2, full)), slide(table(rows=(('x',),)))]), '^LIMIT_EXCEEDED$')
        with_notes_parts = with_notes(pptx_parts([slide(shape(2, full))]), notes(shape(3, [paragraph('x')], placeholder='<p:ph type="body"/>')))
        self.reject(with_notes_parts, '^LIMIT_EXCEEDED$')

    def test_structural_limits_are_inclusive(self):
        self.assertEqual(len(self.texts(pptx_parts([slide(shape(2, [paragraph('') for _ in range(10000)]))]))), 10000)
        self.reject(pptx_parts([slide(shape(2, [paragraph('') for _ in range(10001)]))]), '^LIMIT_EXCEEDED$')
        self.assertEqual(len(self.texts(pptx_parts([slide(shape(2, [paragraph('😀' * 20000)]))]))[0]), 20000)
        self.reject(pptx_parts([slide(shape(2, [paragraph('😀' * 20001)]))]), '^LIMIT_EXCEEDED$')
        self.assertEqual(len(self.texts(pptx_parts([slide(table(rows=(tuple('' for _ in range(1000)),)))]))), 1000)
        self.reject(pptx_parts([slide(table(rows=(tuple('' for _ in range(1001)),)))]), '^LIMIT_EXCEEDED$')
        self.assertEqual(len(self.texts(pptx_parts([slide(table(rows=tuple(('',) for _ in range(1000))))]))), 1000)
        self.reject(pptx_parts([slide(table(rows=tuple(('',) for _ in range(1001))))]), '^LIMIT_EXCEEDED$')

    def test_native_json_has_no_size_cap(self):
        result = read_pptx(zip_bytes(pptx_parts([slide(shape(2, [paragraph('x' * 1900) for _ in range(40)]))])))
        self.assertGreater(len(result.native_json.encode()), 32 * 1024)
        self.assertEqual(json.loads(result.native_json)['blocks'], [dict(b, table=None) for b in result.blocks])

    def test_codepoint_locator_and_same_slide_view(self):
        result = read_pptx(v1_fixtures()['codepoints'])
        locator = encode_pptx_block('s:1:sp:2:p:2', 1, 2)
        self.assertEqual(locator, '{"block":"s:1:sp:2:p:2","start":1,"end":2}')
        self.assertEqual(decode_pptx_block(locator), ('s:1:sp:2:p:2', 1, 2))
        view = read_pptx_block_view(result, locator)
        self.assertEqual([b['text'] for b in view['blocks']], ['before', '가😀나', 'after'])
        self.assertNotIn('source_version_id', view)
        view = read_pptx_block_view(result, encode_pptx_block('s:2:sp:2:p:1', 0, 1))
        self.assertEqual([b['text'] for b in view['blocks']], ['other slide'])
        for block, start, end in [('s:0:sp:2:p:1', 0, 1), ('s:301:sp:2:p:1', 0, 1), ('s:1:sp:4294967296:p:1', 0, 1), ('s:1:sp:0:p:1', 0, 1),
                                  ('s:01:sp:2:p:1', 0, 1), ('s:1:tb:3:r:1001:c:1:p:1', 0, 1), ('s:1:tb:3:r:1:c:1001:p:1', 0, 1),
                                  ('s:1:sp:2:p:10001', 0, 1), ('s:1:nt:2:p:10001', 0, 1), ('s:1:nt:2:r:1:c:1:p:1', 0, 1), ('s:1:xx:2:p:1', 0, 1),
                                  ('s:1:sp:2:p:1', True, 2), ('s:1:sp:2:p:1', 0, 20001), ('s:1:sp:2:p:1', 1, 1), ('s:1:sp:2:p:1', -1, 1),
                                  ('s:1:sp:2:d:1:p:1', 0, 1), ('s:1:sp:2:d:0:p:1', 0, 1), ('s:1:sp:2:d:02:p:1', 0, 1),
                                  ('s:1:dg:7:p:10001', 0, 1), ('s:1:dg:7:r:1:c:1:p:1', 0, 1), ('s:1:tb:2:r:1:c:1:d:2:p:1', 0, 1)]:
            with self.subTest(block=block, start=start, end=end):
                with self.assertRaises(SourceRejected): encode_pptx_block(block, start, end)
        for value in ('{"block":"s:1:sp:2:p:1","start":0,"end":1,"extra":0}', '{"block":"s:1:sp:2:p:1","start":0,"start":1,"end":2}', '{"block":"s:1:sp:2:p:1","start":"0","end":1}', '{"end":1,"start":0,"block":"s:1:sp:2:p:1"}', 'null', '[]'):
            with self.subTest(value=value):
                with self.assertRaises(SourceRejected): decode_pptx_block(value)
        for locator in (encode_pptx_block('s:1:sp:99:p:1', 0, 1), encode_pptx_block('s:1:sp:2:p:2', 0, 4)):
            with self.assertRaises(SourceRejected): read_pptx_block_view(result, locator)
        self.assertEqual(decode_pptx_block('{"block":"s:300:tb:4294967295:r:1000:c:1000:p:10000","start":0,"end":20000}'), ('s:300:tb:4294967295:r:1000:c:1000:p:10000', 0, 20000))
        self.assertEqual(decode_pptx_block('{"block":"s:300:nt:4294967295:p:10000","start":19999,"end":20000}'), ('s:300:nt:4294967295:p:10000', 19999, 20000))
        for block in ('s:1:sp:2:d:2:p:1', 's:300:tb:4294967295:d:1000000:r:1000:c:1000:p:10000', 's:1:nt:4:d:3:p:1', 's:1:dg:7:p:3', 's:1:dg:7:d:2:p:1'):
            with self.subTest(block=block):
                self.assertEqual(decode_pptx_block(encode_pptx_block(block, 0, 1)), (block, 0, 1))
        with self.assertRaises(SourceRejected): encode_pptx_block('s:1:sp:2:d:1000001:p:1', 0, 1)

    def test_view_of_long_paragraphs_keeps_selected_block(self):
        result = read_pptx(zip_bytes(pptx_parts([slide(shape(2, [paragraph('a' * 15000), paragraph('b' * 15000), paragraph('c' * 15000)]))])))
        view = read_pptx_block_view(result, encode_pptx_block('s:1:sp:2:p:2', 0, 3))
        self.assertEqual([b['block_id'] for b in view['blocks']], ['s:1:sp:2:p:2'])
        self.assertLessEqual(len(json.dumps(view, ensure_ascii=False, separators=(',', ':')).encode()), 32 * 1024)

    # --- 보안 경계(작업 1 한도) ---

    def test_upload_byte_cap_is_inclusive(self):
        for limit in (25 * 1024 * 1024, 25 * 1024 * 1024 + 1):
            parts = pptx_parts()
            name = 'ppt/printerSettings/printerSettings1.bin'
            parts[name] = b''
            parts['[Content_Types].xml'] = parts['[Content_Types].xml'].replace('</Types>', f'<Override PartName="/{name}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.printerSettings"/></Types>')
            parts['ppt/_rels/presentation.xml.rels'] = relationships([('s1', 'slide', 'slides/slide1.xml'), ('printer', 'printerSettings', 'printerSettings/printerSettings1.bin')])
            parts[name] = b'\0' * (limit - len(zip_bytes(parts)))
            content = zip_bytes(parts)
            self.assertEqual(len(content), limit)
            if limit == 25 * 1024 * 1024: self.assertEqual(read_pptx(content).blocks[0]['text'], 'value')
            else:
                with self.assertRaisesRegex(SourceRejected, '^LIMIT_EXCEEDED$'): read_pptx(content)

    def test_zip_member_and_name_safety(self):
        for count in (4000, 4001):
            parts = pptx_parts()
            for n in range(count - len(parts)):
                parts[f'ppt/media/pad{n}.bin'] = b''
            if count == 4000: self.assertEqual(self.texts(parts), ['value'])
            else: self.reject(parts, '^LIMIT_EXCEEDED$')
        for name in ('../escape.xml', '/absolute.xml', 'ppt/../escape.xml','ppt/./x.xml', 'ppt//x.xml'):
            parts = pptx_parts(); parts[name] = '<part/>'
            with self.subTest(name=name): self.reject(parts, '^CORRUPTED_SOURCE$')
        parts = pptx_parts(); parts['ppt/'] = b''
        self.assertEqual(self.texts(parts), ['value'])
        parts = pptx_parts(); parts['ppt/vbaProject.bin'] = b'macro'
        self.reject(parts, '^MACRO_NOT_ALLOWED$')
        with self.assertRaisesRegex(SourceRejected, '^CORRUPTED_SOURCE$'): read_pptx(zip_bytes(duplicate='ppt/slides/slide1.xml'))
        for encoding in ('utf-8', 'utf-16', 'utf-32'):
            parts = pptx_parts(); parts['ppt/slides/slide1.xml'] = ('<?xml version="1.0"?><!DOCTYPE p:sld [<!ENTITY x "value">]>' + slide().replace('value', '&x;')).encode(encoding)
            with self.subTest(encoding=encoding): self.reject(parts, '^UNSUPPORTED_FORMAT$')
        parts = pptx_parts(); parts['ppt/slides/_rels/slide1.xml.rels'] = parts['ppt/slides/_rels/slide1.xml.rels'].replace('Target="', 'TargetMode="External" Target="')
        self.reject(parts, '^EXTERNAL_LINK_NOT_ALLOWED$')
        corrupted = bytearray(pptx_bytes())
        at = corrupted.index(b'value'); corrupted[at] ^= 1
        with self.assertRaisesRegex(SourceRejected, '^CORRUPTED_SOURCE$'): read_pptx(bytes(corrupted))
        encrypted = bytearray(pptx_bytes()); struct.pack_into('<H', encrypted, 6, 1)
        with self.assertRaisesRegex(SourceRejected, '^SOURCE_ENCRYPTED$'): read_pptx(bytes(encrypted))

    def test_uncompressed_and_ratio_limits(self):
        parts = pptx_parts(); parts['docProps/core.xml'] = b'A' * 200000
        with self.assertRaisesRegex(SourceRejected, '^LIMIT_EXCEEDED$'): read_pptx(zip_bytes(parts, compression=zipfile.ZIP_DEFLATED))
        content = zip_bytes()
        total = sum(info.file_size for info in zipfile.ZipFile(io.BytesIO(content)).infolist())
        with patch.object(office_package, 'OFFICE_MAX_UNCOMPRESSED', total):
            self.assertEqual(read_pptx(content).blocks[0]['text'], 'value')
        with patch.object(office_package, 'OFFICE_MAX_UNCOMPRESSED', total - 1):
            with self.assertRaisesRegex(SourceRejected, '^LIMIT_EXCEEDED$'): read_pptx(content)
        forged = bytearray(content)
        central = bytes(forged).rindex(b'PK\x01\x02')
        struct.pack_into('<I', forged, central + 24, office_package.OFFICE_MAX_UNCOMPRESSED + 1)
        with self.assertRaisesRegex(SourceRejected, '^LIMIT_EXCEEDED$'): read_pptx(bytes(forged))
        parts = pptx_parts()
        opening = f'<a:theme xmlns:a="{A}"><a:themeElements/>'
        parts['ppt/theme/theme1.xml'] = opening + ' ' * (100000 - len(opening.encode()) - len('</a:theme>')) + '</a:theme>'
        content = padded_deflate_zip(parts)
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            info = archive.getinfo('ppt/theme/theme1.xml')
            self.assertEqual(info.file_size / info.compress_size, 100)
        self.assertEqual(read_pptx(content).blocks[0]['text'], 'value')
        with self.assertRaisesRegex(SourceRejected, '^LIMIT_EXCEEDED$'):
            read_pptx(padded_deflate_zip(parts, ratio=101))

    def test_deep_xml_is_rejected_without_crash(self):
        deep = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="9" name="g"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>' * 3000 + '</p:grpSp>' * 3000
        self.reject(pptx_parts([slide(deep)]), '^CORRUPTED_SOURCE$')


if __name__ == '__main__': unittest.main()
