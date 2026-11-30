"""PPTX 글자 뽑기(python-pptx 기반). 그리기·모델 해석은 하지 않는다.

zip 수준 안전 검사(`check_office_package`)를 먼저 하고 python-pptx로 연다.
기존 엄격 해석기(pptx-structure-v1)가 받던 파일은 같은 블록 번호·글자·순서를 낸다.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import re

from lxml import etree
from pptx import Presentation

from .office_package import check_office_package
from .source_ingest import SourceRejected

_P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
_A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
_R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_C = 'http://schemas.openxmlformats.org/drawingml/2006/chart'
_MC = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
_TABLE_URI = 'http://schemas.openxmlformats.org/drawingml/2006/table'
_CHART_URI = 'http://schemas.openxmlformats.org/drawingml/2006/chart'
_DGM = 'http://schemas.openxmlformats.org/drawingml/2006/diagram'
_VERSION = 'pptx-structure-v2'
_MAX_VIEW_JSON = 32 * 1024
_MAX_SLIDES = 300
_MAX_PARAGRAPHS = 10000
_MAX_ROWS = 1000
_MAX_COLUMNS = 1000
_MAX_PARAGRAPH_CHARS = 20000
_MAX_TOTAL_CHARS = 2_000_000
_MAX_OBJECT_ID = 4294967295
_MAX_OCCURRENCE = 1_000_000
_N = '[1-9][0-9]*'
# 같은 장에서 같은 개체 번호가 두 번째부터 나오면 `:d:M`(M ≥ 2)을 붙인다.
_ID = re.compile(rf's:(?P<slide>{_N}):(?:'
                 rf'(?P<space>sp|nt|dg):(?P<ident>{_N})(?::d:(?P<dup>{_N}))?:p:(?P<para>{_N})'
                 rf'|tb:(?P<table>{_N})(?::d:(?P<table_dup>{_N}))?:r:(?P<row>{_N}):c:(?P<col>{_N}):p:(?P<table_para>{_N}))\Z')
_BLOCK_TYPES = {'shape': 'shape_paragraph', 'table': 'table_cell_paragraph', 'notes': 'notes_paragraph',
                'chart_title': 'chart_title_paragraph', 'smartart': 'shape_paragraph'}
# 노트 페이지에서 글자를 뽑지 않는 개체 틀(그림 자리·머리말·날짜·번호).
_NOTES_SKIPPED_PLACEHOLDERS = frozenset(('sldImg', 'hdr', 'ftr', 'dt', 'sldNum'))


def _q(namespace, tag):
    return f'{{{namespace}}}{tag}'


class _FrozenDict(dict):
    def _readonly(self, *args, **kwargs):
        raise TypeError('immutable document')
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _readonly


def _freeze(value):
    if isinstance(value, dict): return _FrozenDict({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (tuple, list)): return tuple(_freeze(v) for v in value)
    return value


@dataclass(frozen=True)
class PptxDocument:
    source_sha256: str
    blocks: tuple[dict[str, object], ...]
    native_json: str

    def __post_init__(self):
        object.__setattr__(self, 'blocks', _freeze(self.blocks))


def _reject(code='CORRUPTED_SOURCE'):
    raise SourceRejected(code)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _paragraph_text(paragraph):
    """v1과 같은 규칙: 글자 묶음의 a:t, 줄바꿈은 \\n, a:tab은 \\t. 필드 글자도 넣는다."""
    pieces = []
    for child in paragraph:
        tag = child.tag
        if tag == _q(_A, 'r') or tag == _q(_A, 'fld'):
            pieces.extend(t.text or '' for t in child.iterchildren(_q(_A, 't')))
        elif tag == _q(_A, 'br'):
            pieces.append('\n')
        elif tag == _q(_A, 'tab'):
            pieces.append('\t')
    text = ''.join(pieces)
    if len(text) > _MAX_PARAGRAPH_CHARS: _reject('LIMIT_EXCEEDED')
    return text


def _paragraphs(body):
    if body is None: return []
    found = list(body.iterchildren(_q(_A, 'p')))
    if len(found) > _MAX_PARAGRAPHS: _reject('LIMIT_EXCEEDED')
    return [_paragraph_text(p) for p in found]


def _object_id(element, wrapper):
    props = element.find(f'{_q(_P, wrapper)}/{_q(_P, "cNvPr")}')
    if props is None: _reject()
    raw = props.get('id', '')
    if not re.fullmatch('[1-9][0-9]{0,9}', raw) or int(raw) > _MAX_OBJECT_ID: _reject()
    return int(raw), props.get('hidden') in {'1', 'true'}


def _placeholder_type(element):
    ph = element.find(f'{_q(_P, "nvSpPr")}/{_q(_P, "nvPr")}/{_q(_P, "ph")}')
    if ph is None: return None
    return ph.get('type', 'body')


def _shape_children(container):
    """도형 트리의 개체를 문서 순서로 낸다. 호환 묶음(mc:AlternateContent)은 대체 내용을 쓴다."""
    for child in container:
        if child.tag == _q(_MC, 'AlternateContent'):
            fallback = child.find(_q(_MC, 'Fallback'))
            if fallback is not None:
                yield from _shape_children(fallback)
        elif isinstance(child.tag, str):
            yield child


class _Collector:
    def __init__(self):
        self.blocks = []
        self.ids = set()
        self.total = 0

    def add(self, kind, block_id, slide_no, object_id, text, table=None):
        if block_id in self.ids: _reject()  # 같은 장에 같은 개체 번호가 둘
        self.ids.add(block_id)
        self.total += len(text)
        if self.total > _MAX_TOTAL_CHARS: _reject('LIMIT_EXCEEDED')
        self.blocks.append({'block_id': block_id, 'ordinal': len(self.blocks) + 1, 'slide': slide_no,
                            'object_id': object_id, 'block_type': _BLOCK_TYPES[kind], 'text': text,
                            'table': table, 'kind': kind})


def _object_key(ident, occurrence):
    if occurrence > _MAX_OCCURRENCE: _reject('LIMIT_EXCEEDED')
    return f'{ident}' if occurrence == 1 else f'{ident}:d:{occurrence}'


def _occurrence(seen, ident):
    seen[ident] = seen.get(ident, 0) + 1
    return _object_key(ident, seen[ident])


def _table_blocks(collector, table, slide_no, ident, key):
    rows = list(table.iterchildren(_q(_A, 'tr')))
    if len(rows) > _MAX_ROWS: _reject('LIMIT_EXCEEDED')
    for row_no, row in enumerate(rows, 1):
        cells = list(row.iterchildren(_q(_A, 'tc')))
        if len(cells) > _MAX_COLUMNS: _reject('LIMIT_EXCEEDED')
        for col_no, cell in enumerate(cells, 1):
            # 병합으로 이어진 칸은 건너뛰고 시작 칸 글자만 낸다.
            if cell.get('hMerge') in {'1', 'true'} or cell.get('vMerge') in {'1', 'true'}: continue
            for para_no, text in enumerate(_paragraphs(cell.find(_q(_A, 'txBody'))), 1):
                collector.add('table', f's:{slide_no}:tb:{key}:r:{row_no}:c:{col_no}:p:{para_no}', slide_no, ident,
                              text, {'row': row_no, 'column': col_no, 'paragraph': para_no})


def _chart_title_paragraphs(part, data):
    key = None
    for child in data:
        if child.tag == _q(_C, 'chart'):
            key = child.get(_q(_R, 'id'))
    if not key: return []
    chart = part.related_part(key)
    title = chart._element.find(f'{_q(_C, "chart")}/{_q(_C, "title")}/{_q(_C, "tx")}/{_q(_C, "rich")}')
    return _paragraphs(title)


_SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _smartart_paragraphs(part, data):
    """SmartArt 데이터 파트의 점(dgm:pt) 글자를 문서 순서로. 파트가 없거나 깨졌으면 빈 목록."""
    try:
        ids = data.find(_q(_DGM, 'relIds'))
        key = ids.get(_q(_R, 'dm')) if ids is not None else None
        if not key: return []
        root = etree.fromstring(part.related_part(key).blob, _SAFE_PARSER)
        if root.tag != _q(_DGM, 'dataModel'): return []
        points = root.find(_q(_DGM, 'ptLst'))
        bodies = [pt.find(_q(_DGM, 't')) for pt in (points.iterchildren(_q(_DGM, 'pt')) if points is not None else ())]
    except SourceRejected:
        raise
    except Exception:
        return []
    texts = [text for body in bodies if body is not None for text in _paragraphs(body) if text]
    if len(texts) > _MAX_PARAGRAPHS: _reject('LIMIT_EXCEEDED')
    return texts


def _slide_blocks(collector, part, root, slide_no):
    tree = root.find(f'{_q(_P, "cSld")}/{_q(_P, "spTree")}')
    if tree is None: _reject()
    stack = [iter(list(_shape_children(tree)))]
    seen = {}
    while stack:
        element = next(stack[-1], None)
        if element is None:
            stack.pop(); continue
        tag = element.tag
        if tag == _q(_P, 'grpSp'):
            # 묶음 번호는 블록 번호에 쓰지 않으므로 숨김 여부만 본다.
            props = element.find(f'{_q(_P, "nvGrpSpPr")}/{_q(_P, "cNvPr")}')
            hidden = props is not None and props.get('hidden') in {'1', 'true'}
            if not hidden: stack.append(iter(list(_shape_children(element))))
        elif tag == _q(_P, 'sp'):
            ident, hidden = _object_id(element, 'nvSpPr')
            if hidden: continue
            key = _occurrence(seen, ident)
            for n, text in enumerate(_paragraphs(element.find(_q(_P, 'txBody'))), 1):
                collector.add('shape', f's:{slide_no}:sp:{key}:p:{n}', slide_no, ident, text)
        elif tag == _q(_P, 'graphicFrame'):
            ident, hidden = _object_id(element, 'nvGraphicFramePr')
            if hidden: continue
            key = _occurrence(seen, ident)
            data = element.find(f'{_q(_A, "graphic")}/{_q(_A, "graphicData")}')
            if data is None: continue
            if data.get('uri') == _TABLE_URI:
                table = data.find(_q(_A, 'tbl'))
                if table is not None: _table_blocks(collector, table, slide_no, ident, key)
            elif data.get('uri') == _CHART_URI:
                for n, text in enumerate(_chart_title_paragraphs(part, data), 1):
                    collector.add('chart_title', f's:{slide_no}:sp:{key}:p:{n}', slide_no, ident, text)
            elif data.get('uri') == _DGM:
                for n, text in enumerate(_smartart_paragraphs(part, data), 1):
                    collector.add('smartart', f's:{slide_no}:dg:{key}:p:{n}', slide_no, ident, text)
            # OLE 개체는 해석하지 않는다.
        # 그림·연결선·잉크 등은 글자가 없으므로 건너뛴다.


def _notes_blocks(collector, root, slide_no):
    if root.tag != _q(_P, 'notes'): _reject()
    tree = root.find(f'{_q(_P, "cSld")}/{_q(_P, "spTree")}')
    if tree is None: return
    seen = {}
    for element in _shape_children(tree):
        if element.tag != _q(_P, 'sp'): continue
        if _placeholder_type(element) in _NOTES_SKIPPED_PLACEHOLDERS: continue
        ident, hidden = _object_id(element, 'nvSpPr')
        if hidden: continue
        texts = _paragraphs(element.find(_q(_P, 'txBody')))
        if not any(texts): continue  # 빈 노트 칸은 근거가 아니다(v1도 블록을 내지 않음).
        key = _occurrence(seen, ident)
        for n, text in enumerate(texts, 1):
            collector.add('notes', f's:{slide_no}:nt:{key}:p:{n}', slide_no, ident, text)


def _extract(content):
    check_office_package(content, 'pptx').close()
    deck = Presentation(io.BytesIO(content))
    presentation = deck.part._element
    if presentation.tag != _q(_P, 'presentation'): _reject()
    listing = presentation.find(_q(_P, 'sldIdLst'))
    entries = list(listing.iterchildren(_q(_P, 'sldId'))) if listing is not None else []
    if len(entries) > _MAX_SLIDES: _reject('LIMIT_EXCEEDED')
    collector = _Collector()
    # 장 번호는 숨김 장을 포함한 프레젠테이션 순서(PowerPoint 번호와 같다).
    for slide_no, entry in enumerate(entries, 1):
        key = entry.get(_q(_R, 'id'))
        if not key: _reject()
        part = deck.part.related_part(key)
        root = part._element
        if root.tag != _q(_P, 'sld'): _reject()
        if root.get('show') in {'0', 'false'}: continue
        _slide_blocks(collector, part, root, slide_no)
        # 노트 파트가 없으면 만들지 않도록 관계를 직접 찾는다.
        for rel in part.rels.values():
            if not rel.is_external and rel.reltype == _R + '/notesSlide':
                _notes_blocks(collector, rel.target_part._element, slide_no)
                break
    return collector.blocks


def read_pptx(content: bytes) -> PptxDocument:
    if not isinstance(content, bytes) or not content: _reject()
    try:
        blocks = _extract(content)
    except SourceRejected:
        raise
    except Exception:
        # python-pptx·lxml의 어떤 예외도 밖으로 내보내지 않는다.
        raise SourceRejected('CORRUPTED_SOURCE') from None
    digest = hashlib.sha256(content).hexdigest()
    native = _dump({'serialization_version': _VERSION, 'source_sha256': digest, 'blocks': blocks})
    return PptxDocument(digest, tuple(blocks), native)


def pptx_slide_blocks(document: PptxDocument, slide: int) -> list[dict[str, object]]:
    return [block for block in document.blocks if block['slide'] == slide]


def _locator(block_id, start, end):
    if not isinstance(block_id, str) or len(block_id) > 100: _reject()
    match = _ID.fullmatch(block_id)
    if match is None: _reject()
    parts = match.groupdict()
    ident = int(parts['ident'] or parts['table'])
    paragraph = int(parts['para'] or parts['table_para'])
    duplicate = parts['dup'] or parts['table_dup']
    if int(parts['slide']) > _MAX_SLIDES or ident > _MAX_OBJECT_ID or paragraph > _MAX_PARAGRAPHS: _reject()
    if duplicate is not None and not 2 <= int(duplicate) <= _MAX_OCCURRENCE: _reject()
    if parts['row'] and (int(parts['row']) > _MAX_ROWS or int(parts['col']) > _MAX_COLUMNS): _reject()
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= _MAX_PARAGRAPH_CHARS: _reject()


def encode_pptx_block(block_id: str, start: int, end: int) -> str:
    _locator(block_id, start, end)
    value = _dump({'block': block_id, 'start': start, 'end': end})
    if len(value.encode('utf-8')) > 256: _reject()
    return value


def decode_pptx_block(value: str) -> tuple[str, int, int]:
    try:
        if not isinstance(value, str) or len(value.encode('utf-8')) > 256: _reject()
        def unique(pairs):
            result = {}
            for key, item in pairs:
                if key in result: _reject()
                result[key] = item
            return result
        parsed = json.loads(value, object_pairs_hook=unique)
        if not isinstance(parsed, dict) or set(parsed) != {'block', 'start', 'end'}: _reject()
        result = parsed['block'], parsed['start'], parsed['end']
        if encode_pptx_block(*result) != value: _reject()
        return result
    except SourceRejected: raise
    except (ValueError, TypeError, UnicodeError): _reject()


def read_pptx_block_view(document: PptxDocument, locator_value: str) -> dict[str, object]:
    block, start, end = decode_pptx_block(locator_value)
    matches = [(i, item) for i, item in enumerate(document.blocks) if item['block_id'] == block]
    if len(matches) != 1: _reject()
    index, selected = matches[0]
    if end > len(selected['text']): _reject()
    nearby = [item for item in document.blocks[max(0, index - 1):index + 2] if item['slide'] == selected['slide']]
    for blocks in (nearby, [selected]):
        # 앞뒤 블록까지 담으면 너무 크면 고른 블록만 담는다.
        result = {'source_sha256': document.source_sha256, 'serialization_version': _VERSION,
                  'selected_block_id': block, 'selected_start': start, 'selected_end': end, 'blocks': blocks}
        if len(_dump(result).encode('utf-8')) <= _MAX_VIEW_JSON: return result
    _reject()
