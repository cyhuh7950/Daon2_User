"""DOCX 글자 뽑기(python-docx 기반). 그리기·모델 해석은 하지 않는다.

zip 수준 안전 검사(`check_office_package`)를 먼저 하고 python-docx로 연다.
기존 엄격 해석기(docx-structure-v1)가 받던 파일은 같은 블록 번호·글자·순서를 낸다.
새로 받는 구조: 머리말 `hd:S:p:N`, 꼬리말 `ft:S:p:N`(S = 절 번호), 각주 `fn:N:p:K`(N = 본문 참조 순서),
본문(표 칸 포함) 글상자 `tx:N:p:K`(N = 본문 순서의 글상자 번호, 고정한 문단 블록 바로 뒤).
숨김 글자(w:vanish)·지운 글자·필드 코드·그림·포함 개체(OLE)는 뽑지 않는다. 머리말·꼬리말·각주 안 글상자는 읽지 않는다. 자동 번호의 번호 글자는 붙이지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import re

from docx import Document
from lxml import etree

from .office_package import check_office_package
from .source_ingest import SourceRejected

_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
_M = 'http://schemas.openxmlformats.org/officeDocument/2006/math'
_MC = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
_RT_STYLES = _R + '/styles'
_RT_FOOTNOTES = _R + '/footnotes'
_VERSION = 'docx-structure-v2'
_MAX_VIEW_JSON = 32 * 1024
_MAX_BLOCKS = 20000
_MAX_INDEX = 20000
_MAX_PARAGRAPH_CHARS = 20000
_MAX_TOTAL_CHARS = 2_000_000
_PART_CHARS = 3000
_PART_MAX_CHARS = 6000
_N = '[1-9][0-9]*'
_ID = re.compile(rf'(?:p:{_N}|t:{_N}:r:{_N}:c:{_N}:p:{_N}|(?:hd|ft|fn|tx):{_N}:p:{_N})\Z')
_BLOCK_TYPES = {'body': 'paragraph', 'table': 'table_cell_paragraph', 'header': 'header_paragraph',
                'footer': 'footer_paragraph', 'footnote': 'footnote_paragraph', 'textbox': 'textbox_paragraph'}
_BODY_KINDS = frozenset(('body', 'table'))
# 본문 순서에 들어가는 종류(글상자는 고정한 문단 바로 뒤).
_MAIN_KINDS = frozenset(('body', 'table', 'textbox'))
_OFF = frozenset(('0', 'false', 'off'))
_OUTLINE_VALUES = frozenset(str(i) for i in range(10))
_REFERENCE_ORDER = {'default': 0, 'first': 1, 'even': 2}
_SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)


def _w(tag):
    return f'{{{_W}}}{tag}'


# 문단 안에서 안쪽 글자를 그대로 읽는 감싸개(하이퍼링크·고친 글자 넣기·필드 결과 등).
_INLINE_CONTAINERS = frozenset(_w(t) for t in ('hyperlink', 'ins', 'smartTag', 'fldSimple', 'customXml', 'moveTo', 'dir', 'bdo'))
_MATH = frozenset((f'{{{_M}}}oMath', f'{{{_M}}}oMathPara'))


class _FrozenDict(dict):
    def _readonly(self, *args, **kwargs):
        raise TypeError('immutable document')
    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _readonly


def _freeze(value):
    if isinstance(value, dict): return _FrozenDict({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)): return tuple(_freeze(v) for v in value)
    return value


@dataclass(frozen=True)
class DocxDocument:
    source_sha256: str
    blocks: tuple[dict[str, object], ...]
    native_json: str

    def __post_init__(self):
        object.__setattr__(self, 'blocks', _freeze(self.blocks))


def _reject(code='CORRUPTED_SOURCE'):
    raise SourceRejected(code)


def _dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _val(element):
    return None if element is None else element.get(_w('val'))


def _under_change(element, top):
    """고치기 전 서식(pPrChange 등) 안의 값은 지금 서식이 아니다."""
    for ancestor in element.iterancestors():
        if ancestor is top: return False
        if isinstance(ancestor.tag, str) and ancestor.tag.endswith('Change'): return True
    return False


def _outline(node):
    """v1과 같은 규칙: 노드 아래 마지막 outlineLvl 값."""
    if node is None: return None
    value = None
    for element in node.iter(_w('outlineLvl')):
        if _under_change(element, node): continue
        raw = _val(element)
        if raw in _OUTLINE_VALUES: value = int(raw)
    return value


def _vanish(rpr):
    if rpr is None: return None
    element = rpr.find(_w('vanish'))
    if element is None: return None
    return _val(element) not in _OFF


def _number(element, default):
    raw = _val(element)
    return int(raw) if raw is not None and raw.isdigit() else default


def _part_root(part):
    element = getattr(part, '_element', None)
    return element if element is not None else etree.fromstring(part.blob, _SAFE_PARSER)


def _containers(node):
    """블록 수준 내용(w:p·w:tbl)을 문서 순서로. 내용 컨트롤·사용자 XML은 안으로 들어간다."""
    for child in node:
        tag = child.tag
        if tag == _w('p') or tag == _w('tbl'):
            yield child
        elif tag == _w('sdt'):
            content = child.find(_w('sdtContent'))
            if content is not None: yield from _containers(content)
        elif tag == _w('customXml'):
            yield from _containers(child)


def _children(node, tag):
    """표의 행·칸. 내용 컨트롤·사용자 XML로 감싼 행·칸도 같은 순서로 낸다."""
    for child in node:
        if child.tag == tag:
            yield child
        elif child.tag == _w('sdt'):
            content = child.find(_w('sdtContent'))
            if content is not None: yield from _children(content, tag)
        elif child.tag == _w('customXml'):
            yield from _children(child, tag)


def _limit(number):
    if number > _MAX_INDEX: _reject('LIMIT_EXCEEDED')
    return number


def _table_cells(table):
    """(행 번호, 시작 격자 칸 번호, 칸). 병합으로 이어진 칸(세로 병합 계속)은 내지 않는다."""
    for row_no, row in enumerate(_children(table, _w('tr')), 1):
        _limit(row_no)
        properties = row.find(_w('trPr'))
        column = _number(properties.find(_w('gridBefore')) if properties is not None else None, 0) + 1
        for cell in _children(row, _w('tc')):
            properties = cell.find(_w('tcPr'))
            span = max(1, _number(properties.find(_w('gridSpan')) if properties is not None else None, 1))
            merge = properties.find(_w('vMerge')) if properties is not None else None
            if merge is None or merge.get(_w('val')) == 'restart':
                yield row_no, _limit(column), cell
            column += span


def _story_paragraphs(node):
    """칸·머리말·각주 안의 문단을 문서 순서로. 안쪽 표는 행·칸 순서로 펼친다."""
    for item in _containers(node):
        if item.tag == _w('p'):
            yield item
        else:
            for _row, _column, cell in _table_cells(item):
                yield from _story_paragraphs(cell)


class _Styles:
    def __init__(self, root):
        self.styles, self.default_ids = {}, {}
        self.default_outline = self.default_vanish = None
        self._outline, self._vanish = {}, {}
        if root is None or root.tag != _w('styles'): return
        for child in root:
            if child.tag == _w('docDefaults'):
                self.default_outline = _outline(child)
                self.default_vanish = _vanish(child.find(f'{_w("rPrDefault")}/{_w("rPr")}'))
            elif child.tag == _w('style'):
                key = child.get(_w('styleId'))
                if not key or key in self.styles: continue
                self.styles[key] = child
                if child.get(_w('default')) in {'1', 'true', 'on'}:
                    self.default_ids.setdefault(child.get(_w('type')), key)

    def chain(self, style_id):
        """파생 스타일부터 바탕 스타일 순서. 없는 바탕·순환은 거기서 멈춘다."""
        seen, chain = set(), []
        while style_id and style_id in self.styles and style_id not in seen:
            seen.add(style_id)
            node = self.styles[style_id]
            chain.append(node)
            style_id = _val(node.find(_w('basedOn')))
        return chain

    def outline(self, style_id):
        if style_id not in self._outline:
            outline = self.default_outline
            for node in reversed(self.chain(style_id)):
                value = _outline(node)
                if value is not None: outline = value
            self._outline[style_id] = outline
        return self._outline[style_id]

    def vanish(self, style_id):
        if style_id not in self._vanish:
            found = None
            for node in self.chain(style_id):
                found = _vanish(node.find(_w('rPr')))
                if found is not None: break
            self._vanish[style_id] = found
        return self._vanish[style_id]


def _top_textboxes(node):
    """노드 아래 가장 바깥 글상자 내용(w:txbxContent). 안쪽 글상자는 그 문단을 읽을 때 따로 찾는다."""
    found = []
    stack = list(node)[::-1]
    while stack:
        element = stack.pop()
        if element.tag == _w('txbxContent'):
            found.append(element)
        elif element.tag == f'{{{_MC}}}AlternateContent':
            found.extend(_alternate_textboxes(element))
        elif isinstance(element.tag, str):
            stack.extend(list(element)[::-1])
    return found


def _alternate_textboxes(element):
    """호환 묶음은 한 갈래만 읽어 글자가 두 번 나오지 않게 한다.

    글상자가 있는 mc:Choice(wps:txbx)를 먼저, 없으면 mc:Fallback(VML v:textbox).
    """
    for choice in element.iterchildren(f'{{{_MC}}}Choice'):
        boxes = _top_textboxes(choice)
        if boxes: return boxes
    fallback = element.find(f'{{{_MC}}}Fallback')
    return _top_textboxes(fallback) if fallback is not None else []


class _Reader:
    def __init__(self, styles):
        self.styles = styles
        self.blocks = []
        self.total = 0
        self.footnote_refs = None  # 본문을 읽는 동안만 각주 참조를 모은다
        self.textboxes = None  # 본문을 읽는 동안만 글상자 번호를 센다

    def hidden(self, run, paragraph_style):
        properties = run.find(_w('rPr'))
        value = _vanish(properties)
        if value is not None: return value
        reference = properties.find(_w('rStyle')) if properties is not None else None
        character_style = _val(reference) if reference is not None else self.styles.default_ids.get('character')
        for value in (self.styles.vanish(character_style), self.styles.vanish(paragraph_style)):
            if value is not None: return value
        return bool(self.styles.default_vanish)

    def run(self, run, paragraph_style, pieces, boxes):
        if self.hidden(run, paragraph_style): return
        for item in run:
            tag = item.tag
            if tag == _w('t'): pieces.append(item.text or '')
            elif tag == _w('tab') or tag == _w('ptab'): pieces.append('\t')
            elif tag == _w('br') or tag == _w('cr'): pieces.append('\n')
            elif tag == _w('noBreakHyphen'): pieces.append('-')
            elif tag == _w('footnoteReference') and self.footnote_refs is not None:
                ident = item.get(_w('id'))
                if ident is not None and ident not in self.footnote_refs: self.footnote_refs.append(ident)
            elif tag == f'{{{_MC}}}AlternateContent':
                if self.textboxes is not None: boxes.extend(_alternate_textboxes(item))
            elif tag == _w('drawing') or tag == _w('pict'):
                if self.textboxes is not None: boxes.extend(_top_textboxes(item))
            # 지운 글자·필드 코드·그림·포함 개체·기호 글꼴은 뽑지 않는다.

    def inline(self, node, paragraph_style, pieces, boxes):
        for child in node:
            tag = child.tag
            if tag == _w('r'): self.run(child, paragraph_style, pieces, boxes)
            elif tag == _w('sdt'):
                content = child.find(_w('sdtContent'))
                if content is not None: self.inline(content, paragraph_style, pieces, boxes)
            elif tag in _INLINE_CONTAINERS: self.inline(child, paragraph_style, pieces, boxes)
            elif tag in _MATH: pieces.extend(t.text or '' for t in child.iter(f'{{{_M}}}t'))
            # 문단 속성·지운 글자(w:del·w:moveFrom)·책갈피·주석 범위는 글자가 아니다.

    def paragraph(self, kind, block_id, node, table=None):
        properties = node.find(_w('pPr'))
        style_id = _val(properties.find(_w('pStyle'))) if properties is not None else None
        paragraph_style = style_id or self.styles.default_ids.get('paragraph')
        outline = self.styles.outline(paragraph_style)
        direct = _outline(properties)
        if direct is not None: outline = direct
        pieces, boxes = [], []
        self.inline(node, paragraph_style, pieces, boxes)
        text = ''.join(pieces)
        if len(text) > _MAX_PARAGRAPH_CHARS: _reject('LIMIT_EXCEEDED')
        self.total += len(text)
        if self.total > _MAX_TOTAL_CHARS or len(self.blocks) >= _MAX_BLOCKS: _reject('LIMIT_EXCEEDED')
        self.blocks.append({'block_id': block_id, 'ordinal': len(self.blocks) + 1, 'block_type': _BLOCK_TYPES[kind],
                            'text': text, 'style_id': style_id, 'outline_level': outline, 'table': table, 'kind': kind})
        # 이 문단에 고정된 글상자는 문단 블록 바로 뒤에 `tx:N:p:K`로 낸다(N = 본문 순서의 글상자 번호).
        for box in boxes:
            self.textboxes = _limit(self.textboxes + 1)
            self.story('textbox', f'tx:{self.textboxes}', box)

    def body(self, body):
        self.footnote_refs, self.textboxes = [], 0
        for body_index, item in enumerate(_containers(body), 1):
            _limit(body_index)
            if item.tag == _w('p'):
                self.paragraph('body', f'p:{body_index}', item)
                continue
            for row, column, cell in _table_cells(item):
                for para_index, node in enumerate(_story_paragraphs(cell), 1):
                    _limit(para_index)
                    self.paragraph('table', f't:{body_index}:r:{row}:c:{column}:p:{para_index}', node,
                                   {'body_index': body_index, 'row': row, 'column': column, 'paragraph': para_index})
        refs, self.footnote_refs, self.textboxes = self.footnote_refs, None, None
        return refs

    def story(self, kind, prefix, root):
        for n, node in enumerate(_story_paragraphs(root), 1):
            _limit(n)
            self.paragraph(kind, f'{prefix}:p:{n}', node)


def _styles_root(document, archive):
    for rel in document.part.rels.values():
        if not rel.is_external and rel.reltype == _RT_STYLES:
            return _part_root(rel.target_part)
    # 관계 없이 들어 있는 스타일 파트도 v1처럼 읽는다(v1 호환).
    try:
        data = archive.read('word/styles.xml')
    except KeyError:
        return None
    return etree.fromstring(data, _SAFE_PARSER)


def _headers_and_footers(reader, document):
    sections = document.sections
    for section_no, section in enumerate(sections, 1):
        _limit(section_no)
        properties = section._sectPr
        for kind, prefix, tag, root_tag in (('header', 'hd', 'headerReference', 'hdr'), ('footer', 'ft', 'footerReference', 'ftr')):
            references = sorted(properties.iterchildren(_w(tag)),
                                key=lambda ref: _REFERENCE_ORDER.get(ref.get(_w('type'), 'default'), 3))
            roots, seen = [], set()
            for reference in references:
                part = document.part.related_parts[reference.get(f'{{{_R}}}id')]
                if id(part) in seen: continue
                seen.add(id(part))
                root = _part_root(part)
                if root.tag != _w(root_tag): _reject()
                roots.append(root)
            # 한 절의 머리말(기본·첫 쪽·짝수 쪽)은 이어서 번호를 매긴다.
            n = 0
            for root in roots:
                for node in _story_paragraphs(root):
                    n += 1
                    _limit(n)
                    reader.paragraph(kind, f'{prefix}:{section_no}:p:{n}', node)


def _footnotes(reader, document, refs):
    if not refs: return
    root = None
    for rel in document.part.rels.values():
        if not rel.is_external and rel.reltype == _RT_FOOTNOTES:
            root = _part_root(rel.target_part)
            break
    if root is None: return
    if root.tag != _w('footnotes'): _reject()
    notes = {}
    for note in root.iterchildren(_w('footnote')):
        if note.get(_w('type'), 'normal') != 'normal': continue  # 구분선
        notes.setdefault(note.get(_w('id')), note)
    # 각주 번호는 본문 참조 순서(Word 표시 번호와 같다).
    for number, ident in enumerate(refs, 1):
        _limit(number)
        note = notes.get(ident)
        if note is not None: reader.story('footnote', f'fn:{number}', note)


def _extract(content):
    archive = check_office_package(content, 'docx')
    try:
        document = Document(io.BytesIO(content))
        root = document.element
        if root.tag != _w('document'): _reject()
        body = root.find(_w('body'))
        if body is None: _reject()
        reader = _Reader(_Styles(_styles_root(document, archive)))
        refs = reader.body(body)
        _headers_and_footers(reader, document)
        _footnotes(reader, document, refs)
        return reader.blocks
    finally:
        archive.close()


def read_docx(content: bytes) -> DocxDocument:
    if not isinstance(content, bytes) or not content: _reject()
    try:
        blocks = _extract(content)
    except SourceRejected:
        raise
    except Exception:
        # python-docx·lxml의 어떤 예외도 밖으로 내보내지 않는다.
        raise SourceRejected('CORRUPTED_SOURCE') from None
    digest = hashlib.sha256(content).hexdigest()
    native = _dump({'serialization_version': _VERSION, 'source_sha256': digest, 'blocks': blocks})
    return DocxDocument(digest, tuple(blocks), native)


def _capped(units):
    """6,000자를 넘는 부분을 단위(문단·표) 경계에서 더 나눈다.

    6,000자 넘는 단위는 그 안의 문단 경계에서 나누고, 6,000자 넘는 문단 하나는 혼자 둔다.
    """
    pieces, current, size = [], [], 0
    for unit in units:
        length = sum(len(b['text']) for b in unit)
        for sub in ([unit] if length <= _PART_MAX_CHARS else [[b] for b in unit]):
            sub_length = sum(len(b['text']) for b in sub)
            if current and size + sub_length > _PART_MAX_CHARS:
                pieces.append(current)
                current, size = [], 0
            current.extend(sub)
            size += sub_length
    if current: pieces.append(current)
    return pieces


def docx_parts(document: DocxDocument) -> list[tuple[int, list[dict[str, object]]]]:
    """본문을 제목 1(outline_level 0) 문단에서 끊는다. 제목 1이 없으면 3,000자 근처 문단 경계에서 끊는다.

    표와, 문단에 고정된 글상자는 그 문단과 함께 둔다. 그 뒤 6,000자를 넘는 부분은 문단 경계에서 더 나눈다.
    머리말·꼬리말·각주는 마지막 부분 뒤 별도 부분(같은 6,000자 상한). 부분 번호는 1부터.
    """
    units = []  # 본문 수준 단위: 문단 하나 또는 표 전체(고정된 글상자 포함)
    for block in document.blocks:
        if block['kind'] not in _MAIN_KINDS: continue
        if block['kind'] == 'textbox' and units:
            units[-1][1].append(block)
            continue
        key = block['table']['body_index'] if block['kind'] == 'table' else block['block_id']
        if units and units[-1][0] == key: units[-1][1].append(block)
        else: units.append((key, [block]))
    headed = any(blocks[0]['kind'] == 'body' and blocks[0]['outline_level'] == 0 for _, blocks in units)
    groups, current, size = [], [], 0
    for _key, blocks in units:
        length = sum(len(b['text']) for b in blocks)
        if headed: split = blocks[0]['kind'] == 'body' and blocks[0]['outline_level'] == 0
        else: split = size > 0 and size + length > _PART_CHARS
        if split and current:
            groups.append(current)
            current, size = [], 0
        current.append(blocks)
        size += length
    if current: groups.append(current)
    extra = [[b] for b in document.blocks if b['kind'] not in _MAIN_KINDS]
    if extra: groups.append(extra)
    parts = [piece for group in groups for piece in _capped(group)]
    return [(number, blocks) for number, blocks in enumerate(parts, 1)]


def _locator(block_id, start, end):
    if not isinstance(block_id, str) or len(block_id) > 100 or not _ID.fullmatch(block_id): _reject()
    if any(int(n) > _MAX_INDEX for n in re.findall('[0-9]+', block_id)): _reject()
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= _MAX_PARAGRAPH_CHARS: _reject()


def encode_docx_block(block_id: str, start: int, end: int) -> str:
    _locator(block_id, start, end)
    value = _dump({'block': block_id, 'start': start, 'end': end})
    if len(value.encode('utf-8')) > 256: _reject()
    return value


def decode_docx_block(value: str) -> tuple[str, int, int]:
    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result: _reject()
            result[key] = item
        return result
    try:
        if not isinstance(value, str) or len(value.encode()) > 256: _reject()
        item = json.loads(value, object_pairs_hook=unique)
        if not isinstance(item, dict) or list(item) != ['block', 'start', 'end']: _reject()
        if encode_docx_block(item['block'], item['start'], item['end']) != value: _reject()
        return item['block'], item['start'], item['end']
    except SourceRejected: raise
    except (ValueError, TypeError, UnicodeError): _reject()


def _area(block):
    """본문·표는 한 영역(v1과 같은 앞뒤 블록), 머리말·꼬리말·각주는 그 절·각주 안에서만."""
    return 'body' if block['kind'] in _BODY_KINDS else block['block_id'].rsplit(':p:', 1)[0]


def read_docx_block_view(document: DocxDocument, locator_value: str) -> dict[str, object]:
    block_id, start, end = decode_docx_block(locator_value)
    matches = [i for i, b in enumerate(document.blocks) if b['block_id'] == block_id]
    if len(matches) != 1: _reject()
    index = matches[0]
    selected = document.blocks[index]
    if end > len(selected['text']): _reject()
    nearby = [b for b in document.blocks[max(0, index - 1):index + 2] if _area(b) == _area(selected)]
    for blocks in (nearby, [selected]):
        # 앞뒤 블록까지 담으면 너무 크면 고른 블록만 담는다.
        view = {'source_sha256': document.source_sha256, 'serialization_version': _VERSION,
                'selected_block_id': block_id, 'selected_start': start, 'selected_end': end, 'blocks': list(blocks)}
        if len(_dump(view).encode()) <= _MAX_VIEW_JSON: return view
    _reject()
