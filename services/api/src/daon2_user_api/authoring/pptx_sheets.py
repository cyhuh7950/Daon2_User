"""제안서 템플릿의 장표와 칸 읽기(설계 2026-12-14 제안서 템플릿 장표 §4.1).

8유형 패턴(`pptx_patterns`)과 달리 장을 버리거나 유형으로 나누지 않는다. 원본 PPTX의 장마다 글 칸·되풀이 묶음·표·그림 자리를
읽어 `Sheet`로 돌려주고, `pptx_sheet_fill`이 복제한 장에 칸 번호로 글을 넣는다.

- 칸 번호 `c<n>`은 슬라이드 XML에서 `txBody`가 나오는 순서, 도형 번호는 `slide.shapes` 순서다. `clone_slide` 뒤에도 같다.
- 공통 틀: 본문 장 절반 이상에서 같은 자리에 되풀이되는 위·아래 글 상자. 본문 장이 하나면 위 12%·아래 8% 띠로 찾는다.
- 묶음: 같은 폭·같은 간격으로 줄지어 선 도형들. 축·개수·간격이 같고 맞닿은 줄은 한 묶음이다. 묶음 사이 빈 간격이 묶음 길이의
  60%를 넘으면(떨어진 소제목 등) 묶음으로 보지 않는다. 묶음 안에 세 개 이상 줄지어 선 도형은 중첩 묶음이다.
- 안내용 양식(guide)은 장 절반 이상에 「…입력하세요」 같은 안내 문구가 있는 파일이다. 아니면 실제 제안서로 보고 원래 글을
  칸 설명으로 내보내지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from lxml import etree

from .pptx_geometry import Frame, resolve_frame
from .pptx_patterns import _leaves, _Leaf
from .text_fit import measure_height

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_EMU_PT = 12700
_FONT = "Malgun Gothic"
_LINE = 1.32
_CHAR = 0.93  # 한글 글자 폭(글자 크기 대비, 띄어쓰기를 섞은 평균)
_HEADROOM = 0.9
_HEAD = 0.25  # 공통 틀을 찾는 위쪽 범위
_TOP_BAND = 0.08  # 장 번호·장 제목 띠
_FOOT = 0.92
_GAP_MAX = 0.6
_WIDE = 0.5
GUIDE = re.compile(r"입력하세요|입력\]|작성하세요|기재하세요|배치하세요|삽입\s*영역|[OＯ○]{2,}|예\s*:|로고\s*[/\]]")
_FORM = re.compile(r"입력하세요|입력\]|작성하세요|기재하세요|삽입\s*영역")  # 파일이 안내용 양식인지 가르는 말(「로고」·「OO」는 실제 제안서에도 나온다)
_PICTURE = re.compile(r"(이미지|캡처|화면|그래픽|도식|비주얼|사진)[\s\S]*(삽입|영역)")
_PAGE = re.compile(r"^\s*(?:[IVXⅠ-Ⅹ\d]+\s*-\s*)?\d+\s*$")
_PERIOD = re.compile(r"^\s*(?:M(?:\s*\+\s*\d+)?|\d+\s*(?:월|개월|주|주차)|W\d+)\s*$")
# 실제 제안서에서 그대로 남겨도 되는 일반 낱말. 여기에 없는 말이 섞인 이름표는 옛 사업의 글일 수 있어 남기지 않는다.
_COMMON_WORDS = frozenset("""문제 문제점 현황 현안 이슈 원인 개선 개선안 방안 방향 해결 해결책 전략 추진 수행 목표 목적 과제 효과 기대 기대효과 솔루션 핵심 핵심성과
주요 중점 메시지 key message kpi step phase point issue no as is to be asis tobe 단계 원칙 내용 세부 상세 개요 정의 특징 장점 강점 차별화 적용 대응 계획 일정 기간
결과 성과 지표 산출물 활동 업무 절차 방법 기법 도구 역할 담당 담당자 인력 비고 구분 항목 번호 명칭 요구사항 요구 제안 제안내용 해당 페이지 쪽 기준 표준 관리 품질
보안 성능 기능 데이터 시험 테스트 분석 설계 구현 개발 구축 이행 운영 유지보수 안정화 착수 준비 종료 완료 검토 승인 점검 보고 교육 지원 조직 체계 구성 구성도 흐름
입력 처리 출력 수집 저장 활용 연계 위험 리스크 조치 예방 전 후 및 의 별 등""".split())
_BULLET = re.compile(r"^\s*[•·▪■\-–○●①-⑩]")


@dataclass
class Cell:
    id: str
    role: str
    body: int
    shapes: tuple[int, ...]  # 글 상자와 그 글만 담은 상자
    size_pt: float
    limit: int
    lines: int
    bullets: bool
    hint: str
    text: str = ""
    x: float = 0
    y: float = 0
    w: float = 0
    h: float = 0


@dataclass
class Item:
    shapes: list[int]
    cells: list[Cell] = field(default_factory=list)
    blocks: list["Block"] = field(default_factory=list)
    tables: list[str] = field(default_factory=list)


@dataclass
class Block:
    id: str
    axis: str  # x·y
    items: list[Item]


@dataclass
class SheetTable:
    id: str
    shape: int
    columns: list[str]
    limits: list[int]
    rows: int  # 머리 행을 뺀 행 수
    max_rows: int
    period: list[int]  # 일정 막대 열
    merged: bool
    period_names: list[str] = field(default_factory=list)  # 일정 열의 원래 머리 글
    hidden: frozenset[tuple[int, int]] = frozenset()  # 다른 칸에 합쳐져 보이지 않는 칸(머리 행 0부터의 행, 열)


@dataclass
class PictureSlot:
    shapes: list[int]


@dataclass
class Section:
    """소제목과 그 아래 묶음·표·칸·그림 자리. 아래가 모두 없어지면 소제목도 지운다."""
    heading: str
    shapes: list[int]
    covers: list[int]  # 도형 번호


@dataclass
class Sheet:
    index: int
    kind: str  # cover·section·matrix·body·other
    cells: list[Cell]  # 묶음 밖의 칸(공통 틀 포함)
    blocks: list[Block] = field(default_factory=list)
    tables: list[SheetTable] = field(default_factory=list)
    pictures: list[PictureSlot] = field(default_factory=list)
    sections: list[Section] = field(default_factory=list)
    frame_shapes: list[int] = field(default_factory=list)
    guide: bool = True

    def all_cells(self) -> list[Cell]:
        out = list(self.cells)

        def walk(blocks: Iterable[Block]) -> None:
            for block in blocks:
                for item in block.items:
                    out.extend(item.cells)
                    walk(item.blocks)
        walk(self.blocks)
        return out

    def by_role(self, role: str) -> Cell | None:
        return next((cell for cell in self.cells if cell.role == role), None)


class _Box:
    """맨 위 도형 하나."""
    __slots__ = ("index", "shape", "x", "y", "w", "h", "tag")

    def __init__(self, index: int, shape: Any, frame: Any) -> None:
        self.index, self.shape = index, shape
        self.x, self.y, self.w, self.h = frame.x, frame.y, frame.w, frame.h
        self.tag = etree.QName(shape._element.tag).localname

    def holds(self, x: float, y: float) -> bool:
        return self.x <= x <= self.x + self.w and self.y <= y <= self.y + self.h


def bodies_of(slide: Any) -> list[Any]:
    """슬라이드의 txBody를 문서 순서로(표 칸·그룹 안 포함). 칸 번호의 기준이다."""
    return [node for node in slide._element.iter() if isinstance(node.tag, str) and etree.QName(node.tag).localname == "txBody"]


def slide_size(slide: Any) -> tuple[int, int]:
    prs = slide.part.package.presentation_part.presentation
    return int(prs.slide_width or 9144000), int(prs.slide_height or 6858000)


def body_text(body: Any) -> str:
    """문단은 줄바꿈으로, 문단 안 줄바꿈(a:br)도 줄바꿈으로 이은 글."""
    out = []
    for paragraph in body.findall(f"{{{_A}}}p"):
        parts = []
        for node in paragraph.iter():
            if node.tag == f"{{{_A}}}t":
                parts.append(node.text or "")
            elif node.tag == f"{{{_A}}}br":
                parts.append("\n")
        out.append("".join(parts))
    return "\n".join(out).strip()


def spacing_of(body: Any, size_pt: float) -> tuple[float, float]:
    """첫 문단의 (줄 간격 배수, 문단 사이 pt)."""
    props = body.find(f"{{{_A}}}p/{{{_A}}}pPr")
    if props is None:
        return 1.0, 0.0

    def read(name: str) -> tuple[float | None, float | None]:
        node = props.find(f"{{{_A}}}{name}")
        if node is None or not len(node):
            return None, None
        raw = str(node[0].get("val") or "0")
        value = float(raw.rstrip("%") or 0) * (1000 if raw.endswith("%") else 1)
        return (value / 100000, None) if node[0].tag.endswith("}spcPct") else (None, value / 100)
    ratio, points = read("lnSpc")
    line = ratio if ratio else points / (size_pt * _LINE) if points else 1.0
    between = 0.0
    for name in ("spcBef", "spcAft"):
        share, fixed = read(name)
        between += fixed or (share or 0) * size_pt
    return line, between


def text_height(text: str, body: Any, size_pt: float, width: float) -> float:
    """body의 줄 간격·문단 간격으로 text를 width(EMU)에 넣었을 때의 높이(EMU)."""
    line, between = spacing_of(body, size_pt)
    return measure_height(text, font_name=_FONT, size_pt=size_pt, width_emu=max(round(width), 1), ea_font_name=_FONT) * line \
        + text.count("\n") * between * _EMU_PT


def frame_of(shape: Any) -> Frame | None:
    """도형 위치(표·그림·그룹처럼 `resolve_frame`이 모르는 것은 python-pptx 값)."""
    frame = resolve_frame(shape)
    if frame is None and getattr(shape, "left", None) is not None and getattr(shape, "width", None) is not None:
        frame = Frame(int(shape.left), int(shape.top), int(shape.width), int(shape.height), 0, 0, 0, 0)
    return frame


def _boxes(slide: Any) -> list[_Box]:
    found = ((index, shape, frame_of(shape)) for index, shape in enumerate(slide.shapes))
    return [_Box(index, shape, frame) for index, shape, frame in found if frame is not None]


class _Page:
    """한 장의 도형·글 상자(읽는 동안만 쓴다)."""

    def __init__(self, slide: Any, index: int) -> None:
        self.slide, self.index = slide, index
        self.width, self.height = slide_size(slide)
        self.boxes = _boxes(slide)
        self.leaves = [leaf for leaf in _leaves(slide) if leaf.text]
        bodies = bodies_of(slide)
        order = {id(body): number for number, body in enumerate(bodies)}
        tops = {id(box.shape._element): box.index for box in self.boxes}
        self.body: dict[int, int] = {}
        self.top: dict[int, int] = {}
        self.texts: dict[int, str] = {}
        for leaf in self.leaves:
            body = next(node for node in leaf.shape._element if etree.QName(node.tag).localname == "txBody")
            self.body[id(leaf)] = order[id(body)]
            self.texts[id(leaf)] = body_text(body)
            node = leaf.shape._element
            while id(node) not in tops and node.getparent() is not None:
                node = node.getparent()
            self.top[id(leaf)] = tops.get(id(node), -1)
        self._keep = bodies  # lxml 요소의 id()가 읽는 동안 바뀌지 않게 잡아 둔다
        self.tables = [box for box in self.boxes if getattr(box.shape, "has_table", False) and box.shape.has_table]

    def same_place(self, a: _Leaf, b: _Leaf) -> bool:
        tx, ty = self.width * 0.012, self.height * 0.012
        return abs(a.frame.x - b.frame.x) <= tx and abs(a.frame.y - b.frame.y) <= ty and abs(a.frame.w - b.frame.w) <= tx * 2


# ---------------------------------------------------------------- 읽기

def read_sheets(prs: Any) -> list[Sheet]:
    pages = [_Page(slide, index) for index, slide in enumerate(prs.slides)]
    if not pages:
        return []
    bodies = [page for page in pages if len(page.leaves) > 12 or page.tables]
    if not bodies:
        bodies = [page for page in pages[1:] if len(page.leaves) > 4] or ([] if len(pages) > 1 else pages)
    guided = sum(any(_FORM.search(text) for text in page.texts.values()) for page in pages)
    guide = guided * 2 >= len(pages)
    need = max(2, (len(bodies) + 1) // 2)
    sheets: list[Sheet] = []
    has_section = False
    for page in pages:
        if page in bodies:
            sheets.append(_read_body(page, bodies, need, guide))
        elif page.index == 0:
            sheets.append(_read_front(page, "cover", guide))
        else:
            sheet = _read_front(page, "section", guide)
            if sheet.by_role("chapter_no") is None or has_section:
                sheet.kind = "other"
            has_section = has_section or sheet.kind == "section"
            sheets.append(sheet)
    return sheets


def _cell(page: _Page, leaf: _Leaf, role: str, guide: bool) -> Cell:
    frame, size = leaf.frame, max(leaf.font_pt, 1)
    text = page.texts[id(leaf)]
    inset_w, inset_h = _insets(leaf)
    line, between = spacing_of(leaf.shape.text_frame._txBody, size)
    lines = max(1, int((frame.h - inset_h) / ((size * _LINE * line + between / 2) * _EMU_PT)))
    per_line = max(1, int((frame.w - inset_w) / (size * _CHAR * _EMU_PT)))
    rows = [row for row in text.split("\n") if row.strip()]
    bullets = any(_BULLET.match(row) for row in rows)
    number = page.body[id(leaf)]
    return Cell(f"c{number}", role, number, _own_shapes(page, leaf), size, max(2, int(lines * per_line * _HEADROOM)), lines,
                bullets, " / ".join(rows)[:60] if guide else "", text, frame.x, frame.y, frame.w, frame.h)


def _insets(leaf: _Leaf) -> tuple[int, int]:
    frame = resolve_frame(leaf.shape)
    return (frame.inset_l + frame.inset_r, frame.inset_t + frame.inset_b) if frame is not None else (0, 0)


def _own_shapes(page: _Page, leaf: _Leaf) -> tuple[int, ...]:
    """글 상자의 맨 위 도형과, 이 글만 담은 상자. 다른 글과 한 그룹이면 빈 튜플(따로 지울 수 없다)."""
    top = page.top[id(leaf)]
    if any(other is not leaf and page.top[id(other)] == top for other in page.leaves):
        return ()
    own = [top]
    for box in page.boxes:
        if box.index == top or box.tag != "sp" or not box.holds(leaf.cx, leaf.cy):
            continue
        if box.w * box.h > 0.3 * page.width * page.height:
            continue
        if not any(other is not leaf and box.holds(other.cx, other.cy) for other in page.leaves):
            own.append(box.index)
    return tuple(own)


def _read_front(page: _Page, kind: str, guide: bool) -> Sheet:
    """표지·장 구분: 글자 크기와 자리로 칸을 찾는다."""
    pictures, used = _picture_slots(page)
    leaves = [leaf for leaf in page.leaves if page.top[id(leaf)] not in used]
    wide = [leaf for leaf in leaves if leaf.frame.w >= 0.4 * page.width]
    title = max(wide or leaves, key=lambda leaf: leaf.font_pt, default=None)
    below = sorted((leaf for leaf in leaves if title is not None and leaf.frame.y > title.frame.y and leaf is not title),
                   key=lambda leaf: leaf.frame.y)
    cells = []
    for leaf in leaves:
        text = page.texts[id(leaf)]
        if leaf is title:
            role = "title"
        elif kind == "section":
            narrow = title is not None and leaf.frame.w < 0.2 * page.width and leaf.font_pt >= title.font_pt
            role = "chapter_no" if narrow else "list" if leaf in below else "other"
        elif re.search(r"제안사|컨소시엄", text):
            role = "proposer"
        elif re.search(r"발주|기관", text):
            role = "agency"
        elif re.search(r"\d{4}\s*[.년]", text):
            role = "date"
        elif below and leaf is below[0]:
            role = "subtitle"
        else:
            role = "other"
        cells.append(_cell(page, leaf, role, guide))
    return Sheet(page.index, kind, cells, pictures=pictures, guide=guide)


def _read_body(page: _Page, bodies: list[_Page], need: int, guide: bool) -> Sheet:
    roles = _frame_roles(page, bodies, need, guide)
    pictures, used = _picture_slots(page)
    tables = [_table(box, guide) for box in page.tables]
    frame_cells = [_cell(page, leaf, roles[id(leaf)], guide) for leaf in page.leaves if id(leaf) in roles]
    edge = max((cell.y + cell.h for cell in frame_cells if cell.y < _HEAD * page.height), default=0)
    foot = min((cell.y for cell in frame_cells if cell.y > 0.8 * page.height), default=_FOOT * page.height)
    frame_tops = {index for cell in frame_cells for index in cell.shapes}
    frame_shapes = [box.index for box in page.boxes if box.index in frame_tops
                    or box.y + box.h <= edge + 0.015 * page.height
                    or box.y + box.h / 2 >= foot - 0.01 * page.height]
    free = [box for box in page.boxes if box.index not in used and box.index not in frame_shapes
            and box.w * box.h < 0.85 * page.width * page.height]
    leaves = [leaf for leaf in page.leaves if id(leaf) not in roles and page.top[id(leaf)] not in used]
    blocks = _blocks(page, free, leaves, tables, guide, 2, "b")
    inside = {index for block in blocks for item in block.items for index in item.shapes}
    rest = [leaf for leaf in leaves if page.top[id(leaf)] not in inside]
    cells = frame_cells + [_cell(page, leaf, _plain_role(page, leaf), guide) for leaf in rest]
    sheet = Sheet(page.index, "body", cells, blocks, tables, pictures, frame_shapes=frame_shapes, guide=guide)
    sheet.sections = _sections(page, sheet, free, pictures)
    heads = [[cell.text.strip() for cell in box.shape.table.rows[0].cells] for box in page.tables]
    if heads and all(any("번호" in name for name in head) and any("페이지" in name or "쪽" in name for name in head) for head in heads):
        sheet.kind = "matrix"
    return sheet


def _plain_role(page: _Page, leaf: _Leaf) -> str:
    single = leaf.frame.h <= leaf.font_pt * _LINE * 1.9 * _EMU_PT and "\n" not in page.texts[id(leaf)]
    return "heading" if single and leaf.frame.w >= _WIDE * page.width else "text"


# ---------------------------------------------------------------- 공통 틀

def common_label(text: str) -> bool:
    """이름·연도가 들어 있지 않은 짧은 일반 이름표인가(「문제점」, 「KPI 1」)."""
    words = re.findall(r"[가-힣]+|[A-Za-z]+|\d+", text)
    return len(text) <= 20 and bool(words) and all(len(word) <= 2 if word.isdigit() else word.lower() in _COMMON_WORDS for word in words)


def _frame_roles(page: _Page, bodies: list[_Page], need: int, guide: bool) -> dict[int, str]:
    w, h = page.width, page.height
    roles: dict[int, str] = {}
    top: list[_Leaf] = []
    middle: list[_Leaf] = []
    foot: list[_Leaf] = []
    for leaf in page.leaves:
        bottom = leaf.frame.y + leaf.frame.h
        if len(bodies) == 1:
            if bottom <= 0.12 * h:
                (top if bottom <= _TOP_BAND * h else middle).append(leaf)
            elif leaf.frame.y >= _FOOT * h:
                foot.append(leaf)
            continue
        if bottom > _HEAD * h and leaf.frame.y < _FOOT * h:
            continue
        twins = [(number, other.texts[id(match)]) for number, other in enumerate(bodies) for match in other.leaves
                 if page.same_place(leaf, match)]
        if len({number for number, _ in twins}) < need:
            continue
        same = sum(text == page.texts[id(leaf)] for _, text in twins) >= need
        if leaf.frame.y >= _FOOT * h:
            foot.append(leaf)
        elif bottom <= _TOP_BAND * h:
            top.append(leaf)
        elif same and leaf.frame.w < _WIDE * w and leaf.cx < 0.6 * w:
            roles[id(leaf)] = "fixed"
        else:
            middle.append(leaf)
    _top_roles(top, w, roles)
    _middle_roles(page, middle, roles)
    _foot_roles(page, foot, roles)
    if not guide:  # 쪽마다 되풀이되는 옛 사업 이름 등: 값이 없는 칸(old)이라 채울 때 지워진다
        for leaf in page.leaves:
            if roles.get(id(leaf)) == "fixed" and not common_label(page.texts[id(leaf)]):
                roles[id(leaf)] = "old"
    return roles


def _top_roles(leaves: list[_Leaf], width: int, roles: dict[int, str]) -> None:
    number = min((leaf for leaf in leaves if leaf.frame.w < 0.15 * width), key=lambda leaf: leaf.frame.x, default=None)
    title = max((leaf for leaf in leaves if leaf is not number), key=lambda leaf: leaf.font_pt, default=None)
    for leaf in leaves:
        roles[id(leaf)] = "chapter_no" if leaf is number else "chapter_title" if leaf is title else "agency"


def _middle_roles(page: _Page, leaves: list[_Leaf], roles: dict[int, str]) -> None:
    wide = sorted((leaf for leaf in leaves if leaf.frame.w >= _WIDE * page.width), key=lambda leaf: leaf.frame.y)
    message = next((leaf for leaf in wide if leaf.frame.h >= leaf.font_pt * _LINE * 1.9 * _EMU_PT), None)
    plain = [leaf for leaf in wide if leaf is not message]
    for leaf in leaves:
        if leaf is message:
            role = "key_message"
        elif leaf in plain:
            first = leaf is plain[0] and (message is None or leaf.frame.y < message.frame.y)
            role = "section_title" if first else "headline"
        else:
            role = "requirement" if leaf.cx > 0.6 * page.width else "fixed" if plain else "section_title"
        roles[id(leaf)] = role


def _foot_roles(page: _Page, leaves: list[_Leaf], roles: dict[int, str]) -> None:
    number = next((leaf for leaf in leaves if _PAGE.match(page.texts[id(leaf)])), None)
    if number is None and len(leaves) == 3:
        number = sorted(leaves, key=lambda leaf: leaf.cx)[1]
    for leaf in leaves:
        if leaf is number:
            role = "page_no"
        elif re.search(r"제안사|컨소시엄", page.texts[id(leaf)]) or leaf.cx > 0.6 * page.width:
            role = "proposer"
        else:
            role = "agency"
        roles[id(leaf)] = role


# ---------------------------------------------------------------- 그림 자리

def _picture_slots(page: _Page) -> tuple[list[PictureSlot], set[int]]:
    slots: list[PictureSlot] = []
    used: set[int] = set()
    area = page.width * page.height
    for leaf in page.leaves:
        if not _PICTURE.search(page.texts[id(leaf)]):
            continue
        holders = [box for box in page.boxes if box.tag == "sp" and box.index != page.top[id(leaf)] and box.holds(leaf.cx, leaf.cy)
                   and 0.04 * area <= box.w * box.h <= 0.3 * area]
        shapes = {page.top[id(leaf)]}
        if holders:
            box = min(holders, key=lambda item: item.w * item.h)
            shapes |= {other.index for other in page.boxes if box.holds(other.x + other.w / 2, other.y + other.h / 2)
                       and other.w * other.h <= box.w * box.h}
            for label in page.leaves:  # 그림 바로 위의 같은 폭 이름표
                frame = label.frame
                if abs(frame.x - box.x) <= 0.03 * page.width and abs(frame.w - box.w) <= 0.05 * page.width \
                        and -0.005 * page.height <= box.y - (frame.y + frame.h) <= 0.03 * page.height:
                    shapes.add(page.top[id(label)])
        slots.append(PictureSlot(sorted(shapes)))
        used |= shapes
    return slots, used


# ---------------------------------------------------------------- 묶음

@dataclass
class _Run:
    boxes: list[_Box]
    axis: str
    pitch: float


def _start(box: _Box, axis: str) -> float:
    return box.x if axis == "x" else box.y


def _runs(page: _Page, boxes: list[_Box], least: int) -> list[_Run]:
    tx, ty = 0.006 * page.width, 0.006 * page.height
    out = []
    for axis in "xy":
        pool = list(boxes)
        while pool:
            seed = pool.pop(0)
            line = [seed]
            for box in list(pool):
                across = abs(box.y - seed.y) <= ty if axis == "x" else abs(box.x - seed.x) <= tx
                if across and abs(box.w - seed.w) <= tx * 2 and box.tag == seed.tag and 0.5 <= (box.h + 1) / (seed.h + 1) <= 2:
                    line.append(box)
                    pool.remove(box)
            for members in _layers(line, axis):
                if len(members) < least:
                    continue
                steps = [_start(b, axis) - _start(a, axis) for a, b in zip(members, members[1:])]
                if max(steps) - min(steps) <= 0.04 * max(steps):
                    out.append(_Run(members, axis, sum(steps) / len(steps)))
    return out


def _layers(line: list[_Box], axis: str) -> list[list[_Box]]:
    """같은 자리에 겹친 도형(밑판과 글 상자)을 겹마다 한 줄로 나눈다."""
    layers: list[list[_Box]] = []
    for box in sorted(line, key=lambda item: (round(_start(item, axis) / 12700), item.index)):
        for layer in layers:
            last = layer[-1]
            size = min(last.w, box.w) if axis == "x" else min(last.h, box.h)
            if _start(box, axis) - _start(last, axis) > 0.5 * size:
                layer.append(box)
                break
        else:
            layers.append([box])
    return layers


def _span(boxes: Iterable[_Box], axis: str) -> tuple[float, float]:
    boxes = list(boxes)
    if axis == "x":
        return min(box.x for box in boxes), max(box.x + box.w for box in boxes)
    return min(box.y for box in boxes), max(box.y + box.h for box in boxes)


def _candidates(page: _Page, boxes: list[_Box], least: int) -> list[tuple[float, str, list[list[_Box]]]]:
    """(앞장선 줄의 넓이, 축, 묶음마다 도형들) 큰 것부터."""
    runs = _runs(page, boxes, least)
    out = []
    while runs:
        lead = max(runs, key=lambda run: sum(box.w * box.h for box in run.boxes))
        runs.remove(lead)
        group = [lead]
        other = "y" if lead.axis == "x" else "x"
        reach = 0.05 * (page.height if lead.axis == "x" else page.width)
        grown = True
        while grown:
            grown = False
            lo, hi = _span([box for run in group for box in run.boxes], other)
            for run in list(runs):
                if run.axis != lead.axis or len(run.boxes) != len(lead.boxes) or abs(run.pitch - lead.pitch) > 0.04 * lead.pitch:
                    continue
                a, b = _span(run.boxes, other)
                offset = abs(_start(run.boxes[0], lead.axis) - _start(lead.boxes[0], lead.axis))
                if a <= hi + reach and b >= lo - reach and offset < lead.pitch:
                    group.append(run)
                    runs.remove(run)
                    grown = True
        items = [[run.boxes[number] for run in group] for number in range(len(lead.boxes))]
        spans = [_span(item, lead.axis) for item in items]
        size = max(b - a for a, b in spans)
        gaps = [b[0] - a[1] for a, b in zip(spans, spans[1:])]
        if max(gaps) > _GAP_MAX * size or min(gaps) < -0.1 * size:
            continue
        out.append((sum(box.w * box.h for box in lead.boxes), lead.axis, items))
    return sorted(out, key=lambda row: -row[0])


def _blocks(page: _Page, boxes: list[_Box], leaves: list[_Leaf], tables: list[SheetTable], guide: bool, least: int,
            prefix: str) -> list[Block]:
    taken: set[int] = set()
    blocks: list[Block] = []
    holding = {page.top[id(leaf)] for leaf in leaves} | {table.shape for table in tables}
    for _, axis, items in _candidates(page, boxes, least):
        if any(box.index in taken for item in items for box in item):
            continue
        groups = [{box.index for box in item} for item in items]
        for box in boxes:  # 묶음 안에 든 나머지 도형(개수가 다른 장식 등)
            if box.index in taken or any(box.index in group for group in groups):
                continue
            for group, item in zip(groups, items):
                if any(lead.holds(box.x + box.w / 2, box.y + box.h / 2) and box.w * box.h <= lead.w * lead.h for lead in item):
                    group.add(box.index)
                    break
        if not all(group & holding for group in groups):
            continue  # 글 없는 장식 줄
        name = f"{prefix}{len(blocks) + 1}"
        members = []
        for number, group in enumerate(groups, 1):
            own = [leaf for leaf in leaves if page.top[id(leaf)] in group]
            inner: list[Block] = []
            if least == 2:
                outer = max((box for box in boxes if box.index in group), key=lambda box: box.w * box.h)
                inner = _blocks(page, [box for box in boxes if box.index in group and box is not outer], own, [], guide, 3,
                                f"{name}.{number}.")
            nested = {index for block in inner for item in block.items for index in item.shapes}
            cells = [_cell(page, leaf, "text", guide) for leaf in own if page.top[id(leaf)] not in nested]
            members.append(Item(sorted(group), cells, inner, [table.id for table in tables if table.shape in group]))
        _mark_fixed(members, guide)
        taken |= set().union(*groups)
        blocks.append(Block(name, axis, members))
    return blocks


def _mark_fixed(items: list[Item], guide: bool) -> None:
    """모든 묶음에 똑같이(숫자만 다르게) 들어 있는 짧은 이름표(「문제점」, 「KPI 1」)는 고정 낱말이다."""
    if len({len(item.cells) for item in items}) != 1:
        return
    for row in zip(*(item.cells for item in items)):
        texts = {re.sub(r"\d+", "#", cell.text) for cell in row}
        text = next(iter(texts))
        if len(texts) == 1 and len(text) <= 12 and not GUIDE.search(text) and re.search(r"[가-힣A-Za-z]{2}", text) \
                and (guide or all(common_label(cell.text) for cell in row)):
            for cell in row:
                cell.role = "fixed"


# ---------------------------------------------------------------- 표·소제목

def fill_of(tc: Any) -> str | None:
    """표 칸의 바탕색(테두리 색이 아닌 tcPr 바로 아래 solidFill)."""
    node = tc.find(f"{{{_A}}}tcPr/{{{_A}}}solidFill")
    return node[0].get("val") if node is not None and len(node) else None


def _table(box: _Box, guide: bool) -> SheetTable:
    table = box.shape.table
    rows = list(table.rows)
    size = next((int(node.get("sz")) / 100 for node in box.shape._element.iter(f"{{{_A}}}rPr") if node.get("sz")), 10.0)
    merged = any(tc.get(name) not in (None, "0", "1", "false") or (name.endswith("Merge") and tc.get(name) in ("1", "true"))
                 for tc in box.shape._element.iter(f"{{{_A}}}tc") for name in ("gridSpan", "rowSpan", "hMerge", "vMerge"))
    columns = [cell.text.strip() for cell in rows[0].cells]
    grid = [list(row.cells) for row in rows[1:]]
    period = [index for index, name in enumerate(columns)
              if _PERIOD.match(name) and all(not row[index].text.strip() for row in grid)]
    height = sum(int(row.height) for row in rows) or box.h
    line = spacing_of(rows[-1].cells[0]._tc.txBody, size)[0]
    lines = max(1, int((height / len(rows) - 60000) / (size * _LINE * line * _EMU_PT)))
    limits = [0 if index in period else max(2, int(lines * (int(column.width) - 90000) / (size * _CHAR * _EMU_PT) * _HEADROOM))
              for index, column in enumerate(table.columns)]
    most = max(len(grid), int(height / (size * _LINE * line * _EMU_PT * 2 + 60000)) - 1)
    return SheetTable(f"t{box.index}", box.index, columns if guide else [""] * len(columns), limits, len(grid),
                      len(grid) if merged else most, period if len(period) >= 3 else [], merged,
                      [columns[index] for index in period] if len(period) >= 3 else [],
                      frozenset((at, index) for at, tr in enumerate(table._tbl.tr_lst) for index, tc in enumerate(tr.tc_lst)
                                if tc.get("hMerge") in ("1", "true") or tc.get("vMerge") in ("1", "true")))


def _sections(page: _Page, sheet: Sheet, free: list[_Box], pictures: list[PictureSlot]) -> list[Section]:
    slot = {index for picture in pictures for index in picture.shapes}
    free_ids = {box.index for box in free}
    content = [box for box in page.boxes if box.index in free_ids or box.index in slot]
    heads = sorted((cell for cell in sheet.cells if cell.role == "heading" and cell.shapes), key=lambda cell: cell.y)
    out = []
    for number, cell in enumerate(heads):
        row = [box.index for box in free if cell.y <= box.y + box.h / 2 <= cell.y + cell.h and box.h <= 2 * cell.h]
        until = heads[number + 1].y if number + 1 < len(heads) else page.height
        covers = [box.index for box in content if box.index not in row and cell.y + cell.h / 2 < box.y + box.h / 2 < until]
        out.append(Section(cell.id, sorted(set(row) | set(cell.shapes)), covers))
    return out
