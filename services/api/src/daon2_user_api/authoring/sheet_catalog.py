"""제안서 템플릿에서 모델이 고를 장표 목록(설계 2026-12-14 제안서 템플릿 장표 §4.2·4.3).

`read_book`이 원본 PPTX에서 본문 장표를 읽고, 그림 자리를 지우면 크게 비는 장표를 뺀다. `menu`는 장표 기획에, `spec`은 장표 쓰기에
넣는 설명이고 `probe`는 글을 실제로 넣어 넘치는지 본다. 화면·문단·점검은 `view_of`가 만든 지금 장표 모양을 그대로 쓴다.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping

from pptx import Presentation

from .pptx_clone import clone_slide
from .pptx_render import _delete_slide
from .pptx_sheet_fill import FillResult, can_refit, fill_sheet
from .pptx_sheets import GUIDE, Block, Cell, Sheet, SheetTable, read_sheets
from .slide_plan import slide_shape
from .template_maker import clean_sheets

BLANK_MAX = 0.25
LEAST_CHOICES = 3
NARROW = 10  # 표의 좁은 열에 남길 글자 수(요구 번호와 이름)
HINT_LEAD = 14
SERVER_ROLES = frozenset({"headline", "chapter_no", "chapter_title", "section_title", "requirement", "page_no", "agency", "proposer", "fixed", "old"})
_COMPANY = re.compile(r"일반\s*현황|연혁|(?:회사|제안사)\s*(?:소개|개요|현황)|재무\s*현황|(?:수행|유사|주요)\s*실적")
_COMPANY_TOPIC = re.compile(_COMPANY.pattern + r"|제안사|회사|업체|기업|사업자")
# 사람과 역할을 설명하는 항목. 「조직문화 진단」 같은 업무 이름은 아니다
_PEOPLE_TOPIC = re.compile(r"(?:수행|추진|사업|투입|전담|운영)\s*조직|조직\s*(?:도|구성도?|체계도?|및|과)(?![가-힣])|(?:업무|역할)\s*분[장담]|추진\s*체계\s*(?:및|와)\s*역할"
                           r"|(?:투입|참여|수행)\s*인력|인력\s*(?:구성|투입|현황|계획)|조직\s*$")
_NOT_PEOPLE = re.compile(r"시스템|기능|개발|구축|플랫폼|솔루션|서비스|교육|훈련|변화\s*관리")  # 조직·인력을 다루는 시스템이나 교육
_MEASURE_LABEL = re.compile(r"KPI|지표|문제점|목표")
_SCHEDULE_TOPIC = re.compile(r"일정|기간|로드맵|마일스톤|WBS|단계별|착수|(?:추진|수행|이행|전환|투입)\s*(?:계획|단계|절차)")
_ROLE = {"key_message": "핵심 메시지(문장)", "heading": "구역 제목"}


def about_people(title: str) -> bool:
    """사람과 역할을 설명하는 항목 이름인가."""
    people = list(_PEOPLE_TOPIC.finditer(title))
    return bool(people) and not _NOT_PEOPLE.search(title, people[-1].end())  # 「구축 조직」은 사람, 「조직 관리 시스템」은 시스템


@dataclass
class SheetBook:
    content: bytes
    sha256: str
    sheets: list[Sheet]
    choices: list[int]  # 모델이 고를 수 있는 장 번호(0부터)
    guide: bool
    matrix: Sheet | None = None
    removed: list[str] = field(default_factory=list)  # 바탕에서 지운 글
    removed_pictures: int = 0
    _prs: Any = field(default=None, repr=False)
    varied: bool = False  # 주제로 거르기 전에는 장표가 여럿이었다(둘만 남아도 번갈아 쓴다)
    _limits: dict[tuple[int, str, int], list[int]] = field(default_factory=dict, repr=False)

    def close(self) -> None:
        """글을 넣어 보려고 연 파일을 놓는다(큰 템플릿은 수십 MB). 다시 쓰면 다시 연다."""
        self._prs = None

    def for_topic(self, texts: Iterable[str], *, company_known: bool = True) -> SheetBook:
        """항목에 맞는 장표만 남긴 목록: 제안사 소개 장표(연혁·일반 현황·실적)는 제안사를, 일정표 장표는 일정을 설명하는 항목에서만 고른다.
        제안사 정보를 받지 못했으면(company_known=False) 연도별 연혁 장표는 고르지 않는다(모델이 연혁을 지어낸다)."""
        texts = list(texts)
        titles = " / ".join(map(str, texts))
        company, schedule = bool(_COMPANY_TOPIC.search(titles)), bool(_SCHEDULE_TOPIC.search(titles))
        people = any(about_people(str(text)) for text in texts)
        left = [index for index in self.choices if (company or not self.company(index)) and (company_known or not (self.company(index) and self.history(index)))
                and (schedule or not any(table.period for table in self.sheets[index].tables))]
        left = [index for index in left if not (people and self.measures(index))] or left
        return replace(self, choices=left, varied=len(left) > 1 and (self.varied or len(self.choices) >= LEAST_CHOICES)) \
            if left and len(left) < len(self.choices) else self

    def measures(self, index: int) -> bool:
        """「KPI 1」·「문제점」처럼 지표를 쓰라는 이름표가 찍힌 장표. 조직 항목에 쓰면 사람 대신 시스템 목표를 쓰게 된다."""
        return any(cell.role == "fixed" and _MEASURE_LABEL.search(cell.text) for cell in self.sheets[index].all_cells())

    def company(self, index: int) -> bool:
        return any(_COMPANY.search(cell.text) for cell in self.sheets[index].cells if cell.role in ("headline", "section_title"))

    def history(self, index: int) -> bool:
        """연도 이름표가 셋 이상인 장표."""
        return sum(bool(re.fullmatch(r"(?:19|20)\d{2}\s*년?", cell.text.strip())) for cell in self.cells(index)) >= 3

    def themed(self, index: int, topic: str) -> bool:
        """장표의 예시가 topic(항목 이름)과 같은 주제인가. 아니면 예시를 보이지 않는다(모델이 예시의 내용을 따라 쓴다)."""
        own = " ".join(cell.text for cell in self.sheets[index].cells if cell.role in ("headline", "heading"))
        return self.company(index) or bool(_topic_words(own) & _topic_words(topic))  # 제안사 소개 장표는 제안사 항목에서만 고른다

    def menu(self, topic: str | None = None) -> str:
        """고를 장표의 설명. topic을 주면 주제가 다른 장표는 예시 없이 모양만 보인다."""
        return "\n".join(f"- 장표 {index}: {_summary(self.sheets[index], plain=topic is not None and not self.themed(index, topic))}"
                         for index in self.choices)

    def spec(self, index: int, months: int | None = None, *, plain: bool = False) -> str:
        return _spec(self.sheets[index], months, plain)

    def room(self, index: int) -> int:
        """표가 없는 장표가 번호를 적어 답할 수 있는 요구 수: 설명을 쓸 만큼 큰 칸이 있는 묶음의 수."""
        sheet = self.sheets[index]
        if sheet.tables or self.company(index):
            return 0
        return sum(any(cell.role == "text" and cell.limit >= ANSWER_LEAST for cell in item.cells) for block in sheet.blocks for item in block.items)

    def row_limits(self, index: int, table: SheetTable, count: int) -> list[int]:
        """행이 count개일 때 표가 한 쪽에 들어가도록 칸마다 쓸 글자 수. 실제로 넣어 보고 정한다."""
        count = max(1, min(count, table.max_rows))
        key = (index, table.id, count)
        if key not in self._limits:
            cells = {cell.id: "가" * max(1, int(cell.limit * SHOWN)) for cell in self.cells(index)}

            def sizes(share: float) -> list[int]:
                return [max(min(limit, NARROW), int(limit * share)) if limit else 0 for limit in table.limits]  # 좁은 열은 요구 번호가 들어갈 만큼 둔다

            def put(rows: list[list[str]]) -> FillResult:
                return self.probe(index, {"cells": cells, "tables": {table.id: {"columns": [], "rows": rows, "full": True}}})
            fixed = len(table.limits) if table.merged or table.period else 0
            base = 0 if fixed else len(put([["가"] * len(table.limits)] * count).dropped)  # 이 표와 상관없이 빠지는 글
            share = ROW_SHARES[-1]
            for share in () if table.merged or table.period else ROW_SHARES:
                found = put([[(_FILL * (size // len(_FILL) + 1))[:max(1, size)].strip() for size in sizes(share)]] * count)
                if table.id not in found.shown and table.id not in found.overflow and len(found.dropped) <= base:
                    break
            else:
                share = 1.0 if table.merged or table.period else ROW_SHARES[-1]
            self._limits[key] = [min(shown_limit(limit), max(min(limit, NARROW), int(limit * share * ROW_MARGIN))) if limit else 0 for limit in table.limits]
        return self._limits[key]

    def kind(self, index: int) -> str:
        return "table" if self.sheets[index].tables else "cards"

    def answers(self, index: int) -> bool:
        """요구마다 번호를 적어 답할 표가 있는 장표(제안사 정보 표는 빼고)."""
        return bool(self.sheets[index].tables) and not self.company(index)

    def cells(self, index: int) -> list[Cell]:
        return writable(self.sheets[index])

    def probe(self, index: int, values: Mapping[str, Any]) -> FillResult:
        """장을 하나 복제해 글을 넣어 보고 지운다."""
        if self._prs is None:
            self._prs = Presentation(io.BytesIO(self.content))
        slide = clone_slide(self._prs, self._prs.slides[index])
        try:
            return fill_sheet(slide, self.sheets[index], values, spill=True)  # 넘친 행은 다음 장으로 이어진다
        finally:
            _delete_slide(self._prs, slide)


def read_book(original: bytes) -> SheetBook | None:
    """본문 장표가 하나도 없거나 읽을 수 없으면 None(지금 방식으로 그린다). `content`는 옛 사진·바탕 글을 지운 파일이고
    `sha256`은 원본 값이다(저장한 장표가 같은 템플릿의 것인지 볼 때 쓴다)."""
    try:
        content, digest, guide, removed, pictures = _cleaned(original)
        sheets = read_sheets(Presentation(io.BytesIO(content)))
        bodies = [sheet.index for sheet in sheets if sheet.kind == "body" and (writable(sheet) or sheet.tables)]
        if not bodies:
            return None
        matrix = next((sheet for sheet in sheets if sheet.kind == "matrix"), None)
        book = SheetBook(content, digest, sheets, bodies, guide, matrix, removed, pictures)
        full = [index for index in bodies if book.probe(index, _sample(sheets[index])).blank_ratio <= BLANK_MAX]
    except Exception:  # noqa: BLE001 — 읽지 못하는 파일은 장표로 쓰지 않는다
        return None
    book.close()
    if len(full) >= LEAST_CHOICES or len(full) == len(bodies):
        book.choices = full
    return book


def clean_original(original: bytes) -> tuple[bytes, str]:
    """(옛 사진·바탕 글을 지운 장표 파일, 원본 sha256)."""
    return _cleaned(original)[:2]


def _cleaned(original: bytes) -> tuple[bytes, str, bool, list[str], int]:
    guide = any(sheet.guide for sheet in read_sheets(Presentation(io.BytesIO(original))))
    content, removed, pictures = clean_sheets(original, pictures=guide)
    return content, hashlib.sha256(original).hexdigest(), guide, removed, pictures


def writable(sheet: Sheet) -> list[Cell]:
    return [cell for cell in sheet.all_cells() if cell.role not in SERVER_ROLES]


def _sample(sheet: Sheet) -> dict[str, Any]:
    frame = {cell.id: "가" for cell in sheet.cells if cell.role in SERVER_ROLES and cell.role != "fixed"}
    return {"cells": {**frame, **{cell.id: "가" * max(1, int(cell.limit * 0.7)) for cell in writable(sheet)}},
            "tables": {table.id: {"rows": [["가"] * len(table.limits)] * table.rows} for table in sheet.tables}}


# ---------------------------------------------------------------- 모델에 주는 설명

def _inside(blocks: Iterable[Block]) -> set[str]:
    return {name for block in blocks for item in block.items for name in [*item.tables, *_inside(item.blocks)]}


_SAMPLE_NUMBER = re.compile(r"\d[\d,.]*(?=\s*(?:%|퍼센트|초|시간|건|배|명|원|억|TB|GB|점|개월|분(?![가-힣])))")


def shown_sample(part: str) -> str:
    """모델에 보이는 예시 한 줄. 긴 문장은 낱말 사이에서 자르고, 예시 목표치는 근거 없이 옮겨 쓰지 않게 가린다."""
    if not GUIDE.search(part) and len(part) > HINT_LEAD + 2:
        cut = part[:HINT_LEAD]
        space = cut.rfind(" ") if part[HINT_LEAD] != " " else -1
        part = (cut[:space] if space >= 4 else cut).rstrip() + "…"
    return _SAMPLE_NUMBER.sub("○○", part)


ANSWER_LEAST = 40  # 요구에 답하는 글을 쓸 만한 칸의 글자 수
ROW_SHARES = (1.0, 0.85, 0.7, 0.55, 0.4)
ROW_MARGIN = 0.85  # 낱말 길이에 따라 줄이 더 늘 수 있어 여유를 둔다
_FILL = "기록 관리와 권한 점검을 적용하고 산출물로 결과를 확인 "
_TOPIC_WORD = re.compile(r"[가-힣]{2,}|[A-Za-z]{2,}")
# 어느 항목에나 나와서 주제를 가르지 못하는 말
_ANY_TOPIC = frozenset("방안 대응 상세 핵심 제안 사업 계획 관리 요구사항 요구 구축 구성 체계 수립 수행 적용 전략 목표 달성 항목 항목별 기준 원칙 특화 주요 시스템 데이터 "
                       "입력하세요 입력 제안사 내용 추진 운영 세부 표준 준수".split())
_WORD_TAIL = re.compile(r"(?<=[가-힣]{2})(?:으로|에서|를|을|의|와|과|는|은)$")


def _topic_words(text: str) -> set[str]:
    return {_WORD_TAIL.sub("", word) for word in _TOPIC_WORD.findall(text)} - _ANY_TOPIC


_INSTRUCTION = re.compile(r"(?:입력|기재|작성|서술)(?:하세요|하십시오|해\s*주세요)")


def _plain_hint(cell: Cell) -> str:
    """주제가 다른 장표의 칸 설명: 안내 문구는 「(예: …)」를 빼고 보이고, 예시 글은 보이지 않는다."""
    if cell.role == "key_message" or not _INSTRUCTION.search(cell.hint or ""):
        return ""
    text = re.sub(r"\s*\((?:예|ex)\s*[:：.][^()]*(?:\([^()]*\)[^()]*)*\)", "", cell.hint)
    return f" 「{text}」" if _INSTRUCTION.search(text) else ""


def _hint(cell: Cell) -> str:
    """칸에 무엇을 쓰는지 알려 주는 예시. 안내 문구가 아닌 긴 예시 문장은 앞부분만 보인다(그대로 베끼는 모델이 있다)."""
    if not cell.hint or (cell.role == "key_message" and not GUIDE.search(cell.hint)):
        return ""
    return f" 「{' / '.join(map(shown_sample, cell.hint.split(' / ')))}」"


def _block_summary(block: Block, plain: bool = False) -> str:
    item = block.items[0]
    parts = [f"글 칸 {len([cell for cell in item.cells if cell.role != 'fixed'])}개"] if item.cells else []
    labels = [cell.text.replace("\n", " ") for cell in item.cells if cell.role == "fixed"]
    if labels:
        parts.append("이름표 " + "·".join(labels))
    parts += [f"안쪽 {_block_summary(inner, plain)}" for inner in item.blocks]
    name = "" if plain else next((cell.hint for cell in item.cells if cell.hint), "")
    return f"{'가로' if block.axis == 'x' else '세로'} {len(block.items)}묶음({', '.join(parts)}{', 예: ' + name if name else ''})"


def _summary(sheet: Sheet, plain: bool = False) -> str:
    names = [] if plain else [cell.hint for cell in sheet.cells if cell.role in ("headline", "heading") and cell.hint]
    parts = [_block_summary(block, plain) for block in sheet.blocks]
    for table in sheet.tables:
        plain = [name for index, name in enumerate(table.columns) if index not in table.period and name]
        parts.append(f"표 {len(table.limits)}열×{table.max_rows}행까지" + (f"({', '.join(plain)})" if plain else "")
                     + (" + 일정 막대" if table.period else ""))
    total = sum(cell.limit for cell in writable(sheet)) + sum(sum(table.limits) * table.rows for table in sheet.tables)
    return " / ".join([*dict.fromkeys(names), *parts, f"모두 {total}자쯤"])


SHOWN = 0.7  # 모델은 알려 준 글자 수를 다 채우거나 조금 넘긴다. 칸에 여백이 남게 줄여 알린다


def shown_limit(limit: int) -> int:
    return limit if limit <= 12 else max(12, int(limit * SHOWN))


def _line(cell: Cell, plain: bool = False) -> str:
    role = _ROLE.get(cell.role, "짧은 이름" if plain and cell.limit <= 20 else "글")
    return (f"{cell.id}: {role}, {shown_limit(cell.limit)}자·{cell.lines}줄 이하"
            + (", 글머리표 줄" if cell.bullets else "") + (_plain_hint(cell) if plain else _hint(cell)))


def _block_spec(block: Block, depth: int, plain: bool = False) -> list[str]:
    pad = "  " * depth
    out = [f"{pad}- {'가로' if block.axis == 'x' else '세로'} 묶음 {len(block.items)}개(내용이 적으면 뒤쪽 묶음을 비운다)"]
    for number, item in enumerate(block.items, 1):
        cells = [f"[{cell.text.replace(chr(10), ' ')}]" if cell.role == "fixed" else _line(cell, plain) for cell in item.cells]
        out.append(f"{pad}  {number}) " + " | ".join(cells))
        for inner in item.blocks:
            out += _block_spec(inner, depth + 2, plain)
    return out


PERIODS_MAX = 12  # 이보다 긴 사업은 한 열에 여러 달을 묶는다


def period_labels(table: SheetTable, months: int | None) -> list[str]:
    """일정 열 머리 글: 사업 기간(개월)을 알고 템플릿이 달로 나눈 표면 그 달 수만큼, 아니면 템플릿 그대로."""
    names = table.period_names
    if not months or not can_refit(table) or not all(re.fullmatch(r"M(?:\s*\+\s*\d+)?|\d+\s*개월", name) for name in names):
        return names
    step = -(-months // PERIODS_MAX)
    spans = [(at, min(at + step, months) - 1) for at in range(0, months, step)]
    if names[0].startswith("M"):
        return [("M" if not a else f"M+{a}") + ("" if a == b else f"~{b}" if a else f"~+{b}") for a, b in spans]
    return [f"{a + 1}개월" if a == b else f"{a + 1}~{b + 1}개월" for a, b in spans]


_NAME_LABEL = re.compile(r"회사|상호|업체|기관|대표|성명|사업명|주소|설립")


def value_places(table: SheetTable) -> list[int]:
    """이름과 값이 번갈아 놓인 표에서 값이 들어갈 머리 글 자리(일정 열을 뺀 순서). 그런 표가 아니면 빈 목록."""
    text = [index for index in range(len(table.limits)) if index not in table.period]
    guides = [at for at, index in enumerate(text) if GUIDE.search(table.columns[index])]
    named = any(_NAME_LABEL.search(table.columns[index]) for index in text[::2])  # 「구분 | 내용 | 담당 | 예: 산출물」은 보통 표
    return list(range(1, len(text), 2)) if guides and named and len(text) % 2 == 0 and all(at % 2 for at in guides) else []


def _spec(sheet: Sheet, months: int | None = None, plain: bool = False) -> str:
    out = ["- " + _line(cell, plain) for cell in sheet.cells if cell.role not in SERVER_ROLES]
    if plain and sheet.blocks:
        out.insert(0, "(이 장표의 예시는 다른 주제여서 보이지 않습니다. 묶음을 이 장의 내용을 나누는 단위로 씁니다. 조직이면 총괄·관리·수행·지원 같은 "
                      "역할, 절차면 단계, 교육이면 과정)")
    for block in sheet.blocks:
        out += _block_spec(block, 0, plain)
    for table in sheet.tables:
        text = [index for index in range(len(table.limits)) if index not in table.period]
        form = [text[at] for at in value_places(table)] or [index for index in text if GUIDE.search(table.columns[index])]
        names = ", ".join(json.dumps("(값)" if index in form else " ".join(table.columns[index].split()) or f"열 {index + 1}", ensure_ascii=False)
                          for index in text)
        limits = "·".join(str(shown_limit(table.limits[index])) for index in text)
        rows = f"행은 꼭 {table.rows}개" if table.merged else f"행 {min(3, table.max_rows)}~{table.max_rows}개"
        out.append(f"- 표 {table.id}: 열 {len(text)}개, 칸 글자 수 {limits}자 이하, {rows}"
                   + (f"({table.rows}개보다 많이 쓰면 칸 글을 그만큼 더 짧게)" if not table.merged and table.max_rows > table.rows else ""))
        out.append(f"  머리 글(columns): [{names}]")
        if table.hidden:
            spots = [f"{at}행 {text.index(index) + 1}열" for at, index in sorted(table.hidden) if at and index in text]
            out.append("  위나 왼쪽 칸에 합쳐져 보이지 않는 칸(빈 글로 둡니다): " + ", ".join(spots[:30]))
        if form:
            out.append("  이름과 값이 번갈아 놓인 표입니다. columns의 (값) 자리에도 실제 값을 쓰고, rows에는 그다음 줄부터 씁니다")
        if table.period:
            names = period_labels(table, months)
            out.append(f"  일정 열 {len(names)}개({', '.join(name or str(number) for number, name in enumerate(names, 1))}): "
                       f"행마다 bars에 [시작, 끝](0~{len(names) - 1}). 기간 칸에는 bars 값이 아니라 「{names[0]} ~ {names[1]}」처럼 씁니다")
    return "\n".join(out)


# ---------------------------------------------------------------- 저장·화면 모양

def full_rows(sheet: Sheet, tables: Mapping[str, Any]) -> dict[str, Any]:
    """모델이 일정 열을 뺀 채 준 행·머리 글에 빈 일정 열을 끼워 실제 열 수에 맞춘다."""
    out = {}
    for table in sheet.tables:
        value = tables.get(table.id)
        if not isinstance(value, Mapping):
            continue
        text = [index for index in range(len(table.limits)) if index not in table.period]

        def spread(row: list[str]) -> list[str]:
            full = [""] * len(table.limits)
            for index, cell in zip(text, row):
                full[index] = cell
            return full
        out[table.id] = {"columns": spread(value.get("columns") or []), "rows": [spread(row) for row in value.get("rows") or []],
                         "bars": value.get("bars") or [], **({"periods": value["periods"]} if value.get("periods") else {})}
    return out


def view_of(sheet: Sheet, headline: str, values: Mapping[str, Any], refs: list[str], notes: str) -> dict[str, Any]:
    """칸 값 → 지금 장표 모양(항목·표). 미리 보기, 문단, 대응표 점검, 기본 서식 대체가 쓴다."""
    texts = values.get("cells") or {}
    items: list[dict[str, str]] = []

    def join(cells: Iterable[Cell]) -> list[str]:
        return [str(texts[cell.id]).replace("\n", " ") for cell in cells if texts.get(cell.id)]

    def inner(blocks: Iterable[Block]) -> list[str]:
        return [" ".join(join(item.cells)) for block in blocks for item in block.items if join(item.cells)]
    for cell in sheet.cells:
        if cell.role not in SERVER_ROLES and cell.role != "heading" and texts.get(cell.id):
            items.append({"title": "", "text": str(texts[cell.id]).replace("\n", " ")})
    for block in sheet.blocks:
        for item in block.items:
            found = [*join(item.cells), *inner(item.blocks)]
            if found:
                items.append({"title": found[0] if len(found) > 1 else "", "text": " ".join(found[1:] or found)})
    table = None
    for spec in sheet.tables:
        value = (values.get("tables") or {}).get(spec.id)
        if not value:
            continue
        plain = [index for index in range(len(spec.limits)) if index not in spec.period]
        head = [((value.get("columns") or [""] * len(spec.limits))[index] or spec.columns[index]) for index in plain]
        rows = [[str(row[index]) for index in plain] for row in value.get("rows") or []]
        if table is None:
            table = {"columns": head, "rows": rows}
        else:
            items += [{"title": row[0], "text": " ".join(row[1:])} for row in rows]
    return slide_shape({"visual": "table" if table else "cards", "headline": headline, "items": items, "table": table, "notes": notes,
                        "refs": refs})
