"""스튜디오 슬라이드 v2: 문서 작성 슬라이드 계획 형식(visual·headline·items·table·chart)으로 묻고 검증한다.

슬라이드·동영상 디자인 1단계(설계 docs/superpowers/specs/2026-12-10-slide-video-design-design.md §5-2).
근거는 소스 구간 번호(S1…)이고, kpi·chart 숫자는 그 슬라이드 refs 원문에 있는 숫자만 남긴다.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Mapping

from .authoring import icons
from .authoring import slide_plan as P
from .authoring.pptx_diagrams import DIAGRAM_VISUALS
from .studio_context_builder import ContextPack
from .studio_spoken import spoken_notes
from .studio_validation import Warnings, check_anchors, clean_refs, ensure_size, fail_if_all_unreferenced, text_field
from .studio_workspace import StudioError

SCHEMA_NAME = "studio.slides.v2"
# 스튜디오에는 요구사항 대응표가 없고, 도식 7종(기본형 보강)이 더해진다
STUDIO_VISUALS = tuple(v for v in P.VISUALS if v != "requirements") + DIAGRAM_VISUALS
# 도식별 항목 수 범위(벗어나면 cards 등 안전한 구성으로 바꾼다)
DIAGRAM_ITEMS: dict[str, tuple[int, int]] = {"cycle": (3, 6), "funnel": (3, 5), "pyramid": (3, 5), "hierarchy": (3, 6),
                                             "hub": (3, 6), "matrix": (4, 4), "before_after": (2, 2)}
CENTER_MAX = 8
AXIS_MAX = 12
_COUNT_FALLBACK = {"cycle": "steps", "before_after": "compare"}  # 그 밖의 도식은 cards


def _count_fallback(visual: str, count: int) -> str:
    """항목 수가 범위를 벗어난 도식의 대체 유형: 짝 유형의 항목 범위 안이면 그것, 아니면 cards(넘침은 뒤의 fit이 처리)."""
    mapped = _COUNT_FALLBACK.get(visual, "cards")
    low, high = P.SLIDE_TYPES[mapped]["items"]
    return mapped if low <= count <= high else "cards"


def _studio_schema() -> dict[str, Any]:
    """P.SLIDE_PLAN_SCHEMA 사본에 도식 7종·아이콘·center·axes를 더한다(원본은 문서 작성이 쓰므로 바꾸지 않는다)."""
    schema = copy.deepcopy(P.SLIDE_PLAN_SCHEMA)
    slide = schema["properties"]["slides"]["items"]["properties"]
    slide["visual"]["enum"] = list(STUDIO_VISUALS)
    slide["items"]["items"]["properties"]["icon"] = {"type": ["string", "null"], "description": "아이콘 목록의 이름 하나, 없으면 null"}
    slide["items"]["items"]["properties"]["layer"] = {
        "type": ["integer", "null"], "description": "pyramid만: 층 번호. 맨 아래 바탕이 1, 위로 갈수록 커진다. 그 밖은 null"}
    slide["center"] = {"type": ["string", "null"], "description": f"cycle·hub 가운데 글({CENTER_MAX}자 이내)"}
    slide["axes"] = {"type": ["array", "null"], "items": {"type": "string"}, "description": f"matrix 가로·세로 이름표 2개({AXIS_MAX}자 이내)"}
    slide["cells"] = {"type": ["array", "null"], "items": {"type": "string"},
                      "description": "matrix만: 문자열 4개, items와 같은 순서. 문자열 하나에 두 기준을 함께 적는다. 예: \"효과 큼, 준비 부담 작음\". 그 밖은 null"}
    # 선택 항목이면 모델이 통째로 빼먹어 도식이 카드·네 칸으로 바뀐다. 쓰지 않는 장에서는 null을 적는다.
    # 항목의 icon·layer까지 필수로 하면 답이 길어져 한두 장만 쓰고 끝내는 일이 늘어(실측) 선택으로 둔다.
    schema["properties"]["slides"]["items"]["required"] += ["center", "axes", "cells"]
    return schema


STUDIO_SLIDE_SCHEMA = _studio_schema()


def is_v2(content: Mapping[str, Any] | None) -> bool:
    return isinstance(content, Mapping) and content.get("schema") == SCHEMA_NAME


DIAGRAM_BUDGET = ("cycle 3~6개, funnel 3~5개(value는 소스에 있는 숫자만), pyramid 3~5개, hierarchy 3~6개, hub 3~6개, "
                  "matrix 정확히 4개, before_after 정확히 2개.")


def plan_prompt(task: str) -> str:
    """스튜디오 슬라이드 요청 지시문. task는 장 수·확정 구성 문구."""
    return (f"{task}. 첫 장은 표지(cover)이고 headline에 발표 제목을 꼭 씁니다. 그다음은 소스의 주제 하나당 한 장입니다. "
            "1) headline은 그 슬라이드 내용이 말하는 주장·결론 문장(30자 이내, 화면 한 줄)이고, headline만 이어 읽어도 흐름이 서야 합니다. "
            "슬라이드가 하는 일을 설명하는 문장('특징을 정리합니다' 같은 것)은 쓰지 않습니다. "
            f"2) 내용 슬라이드마다 정보를 담은 시각 구성({', '.join(v for v in STUDIO_VISUALS if v not in P._NON_CONTENT and v != 'text')}) "
            "하나를 고릅니다. 글머리표 나열 슬라이드는 만들지 않습니다. text는 핵심 메시지 하나일 때만 씁니다. "
            "표지와 text를 빼고는 items(표·차트 장은 table·chart)를 비운 장을 만들지 않습니다. 정리하는 마지막 장도 남길 내용을 items에 적습니다. "
            "절차·단계는 steps, 일정·연혁은 timeline, 근거 있는 숫자는 kpi, 두 가지 비교는 compare, 네 갈래는 grid입니다. "
            "다시 처음으로 돌아오는 흐름은 cycle, 수가 줄어드는 단계는 funnel, 층이 있는 기반은 pyramid(pyramid는 첫 항목이 맨 위 꼭대기, 마지막 항목이 맨 아래 바탕이고, 항목마다 layer에 맨 아래 바탕을 1로 한 층 번호를 적습니다), "
            "위아래 조직·분류는 hierarchy(첫 항목이 위), 가운데 하나와 둘레는 hub(center 필수), "
            "두 기준 네 칸은 matrix(axes 필수), 바뀌기 전·후는 before_after(첫 항목이 전)입니다. "
            "matrix는 cells에 items와 같은 순서로 문자열 4개를 적습니다. 문자열 하나에 그 항목의 두 기준을 함께 쓰고(예: 효과 큼, 준비 부담 작음), 기준 이름은 axes와 같게 쓰며 "
            "네 항목의 조합이 서로 달라야 합니다. before_after의 두 항목은 같은 것의 전과 후이고(title은 때를 나타내는 말), value에는 그때의 숫자 하나만 "
            "적습니다(예: 첫 항목 500kg, 둘째 항목 150kg). 한 장에는 한 가지 변화만 담고 headline도 그 변화만 말하며, 바뀐 것이 둘이면 장을 나눕니다(대기 시간과 비용이 함께 줄었으면 대기 시간 한 장, 비용 한 장). value에는 숫자가 든 값만 쓰고 숫자가 없으면 null입니다. "
            "같은 것을 두 시점에 잰 숫자는 kpi에서 시점마다 항목 하나로 적습니다(title은 시점, value는 그 값). "
            "value에는 소스에 적힌 단위까지 씁니다(87이 아니라 87%, 500이 아니라 500kg). "
            "cycle 항목은 실제 단계만 쓰고 '다시 시작'처럼 처음으로 돌아간다는 항목은 넣지 않습니다(화살표가 잇습니다). "
            "cycle·hub는 가운데 글 center(8자 이내, cycle은 순환 전체를 부르는 이름, hub 둘레 items에는 가운데 글과 같은 항목을 넣지 않습니다), matrix는 가로·세로 이름표 axes(각 12자 이내)를 함께 씁니다. "
            f"항목마다 아래 아이콘 목록에서 icon 이름 하나를 고르고 맞는 것이 없으면 null입니다: {icons.prompt_catalog()} "
            "그림만 보고 이해되게 만듭니다. 도식·아이콘·숫자 그림이 주인공이고, 장 위 글은 짧은 낱말로 씁니다. "
            "이름표(title)는 내용을 나타내는 12자 이내 낱말이고('1', '1단계'처럼 번호만 쓰지 않습니다), 설명은 notes로 가니 항목 text는 한 문장입니다. "
            f"도식 항목 수: {DIAGRAM_BUDGET} "
            "3) 같은 visual을 3장 넘게 연달아 쓰지 않습니다. "
            "4) 글자는 소스 구간에서 확인한 내용만 줄여 씁니다. 새 사실·숫자·이름을 넣지 않습니다. kpi 값과 chart 숫자는 그 슬라이드 refs "
            "구간에 그대로 있는 숫자만 씁니다. refs에는 구간 번호만 하나씩 씁니다(예: [\"S1\", \"S3\"]). "
            f"5) 유형별 항목 수와 글자 예산(공백 포함)을 지킵니다: {P.BUDGET_TEXT} "
            "6) notes에는 발표자가 그 장에서 청중에게 소리 내어 말할 문장을 2~3개 씁니다. 소스의 사실과 숫자를 바로 말합니다"
            "(예: '버려지는 식재료가 한 달 500kg에서 150kg으로 줄었습니다.'). 장이나 그림을 소개하는 말('흐름을 설명합니다', '네 칸에 배치했습니다', "
            "'비교해 보여 줍니다', '이 슬라이드는', '표지입니다')과 visual 이름(before_after, kpi 등)은 쓰지 않습니다. "
            "발표자에게 이르는 말투('순환이라고 말합니다', '늘었다고 덧붙입니다', '그대로 말씀하시면 됩니다')가 아니라 "
            "청중에게 하는 말('순환입니다', '늘었습니다')로 씁니다.")


_BIG = ("큼", "크고", "크다", "크지만", "큽니다", "큰", "높음", "높고", "높은", "많음", "많고", "많은", "high", "large", "big")
_SMALL = ("작음", "작고", "작다", "작지만", "작습니다", "작은", "낮음", "낮고", "낮은", "적음", "적고", "적은", "low", "small")
_LEVEL_WORD = "|".join(_BIG + _SMALL)
_LEVEL = re.compile(rf"([^,·;/]*?)\s*(?<![a-z])({_LEVEL_WORD})(?![a-z])")
_AXIS_SCALE = re.compile(rf"\s*[:(\[]?\s*(?<![a-z])({_LEVEL_WORD})\s*[/↔~·→-].*$", re.I)
_TURNED = re.compile("절감|감소|단축|절약|완화")


def _levels(text: object) -> list[tuple[str, bool]]:
    """「효과 큼, 준비 부담 작음」 → [("효과", True), ("준비 부담", False)]."""
    if not isinstance(text, str):
        return []
    plain = re.sub(r"[:=()\[\]'\"「」]", " ", text.lower())
    return [(" ".join(name.split()), word in _BIG) for name, word in _LEVEL.findall(plain)]


def _axis_name(text: object) -> str:
    """이름표에 붙은 「(작음↔큼)」, 「: 큼/작음」을 뗀 기준 이름."""
    return _AXIS_SCALE.sub("", text).strip() if isinstance(text, str) else ""


def _with_matrix_axes(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """생성한 matrix의 axes를 기준 이름만 남기고, 빠졌으면 첫 항목의 levels에 적힌 이름으로 채운다."""
    if raw.get("visual") != "matrix":
        return raw
    axes = [_axis_name(a) for a in raw["axes"]] if isinstance(raw.get("axes"), list) else []
    if len(axes) != 2 or not all(axes):
        rows = raw.get("items") if isinstance(raw.get("items"), list) else []
        axes = [name for name, _ in _levels(rows[0].get("levels"))] if rows and isinstance(rows[0], Mapping) else []
    return {**raw, "axes": axes}


def _same_axis(a: str, b: str) -> int:
    """두 기준 이름이 닮은 정도: 띄어쓰기·대소문자를 빼고 같으면 100, 아니면 함께 쓰는 낱말 수(조사는 뗀다).
    한쪽에만 「절감」처럼 크고 작음을 뒤집는 낱말이 있으면 0."""
    a, b = a.lower(), b.lower()
    if bool(_TURNED.search(a)) != bool(_TURNED.search(b)):
        return 0
    if "".join(a.split()) == "".join(b.split()):
        return 100
    words = [{re.sub(r"(?<=..)[이가은는]$", "", w) for w in text.split()} for text in (a, b)]
    return len(words[0] & words[1])


def _ends_with(name: str, axis: str) -> bool:
    """설명에서 찾은 「준비 부담이」·「부담도」가 기준 이름 「준비 부담」을 가리키는가(「비용 부담」은 아니다)."""
    words, wanted = name.lower().split(), axis.lower().split()
    if not words or not wanted:
        return False
    size = min(len(words), len(wanted))
    return any([*words[:-1], last][-size:] == wanted[-size:] for last in (words[-1], re.sub(r"(?<=.)[이가은는도]$", "", words[-1])))


def _placed_matrix(slide: dict[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    """생성한 matrix의 항목을 levels(기준 이름과 큼·작음)에 맞는 칸 순서(왼쪽 위·오른쪽 위·왼쪽 아래·오른쪽 아래)로 놓는다.
    이름으로 맞추므로 모델이 축 순서를 바꿔 적어도 틀리지 않는다. 네 칸이 하나씩 차지 않으면 축 없는 grid로 바꾼다."""
    if slide["visual"] != "matrix":
        return slide
    rows = raw.get("items") if isinstance(raw.get("items"), list) else []
    across, up = slide["axes"]

    def cell_of(text: object, *, described: bool = False) -> tuple[bool, bool] | None:
        """글에 적힌 두 기준의 크고 작음 → (가로, 세로). described(항목 설명)는 두 기준 이름이 모두 맞아야 한다."""
        found = _levels(text)
        if len(found) != 2 or re.search("아니|아님|않|못" if described else "아니|아님|않", str(text)):
            return None
        (a, a_big), (b, b_big) = found
        straight, crossed = _same_axis(across, a) + _same_axis(up, b), _same_axis(across, b) + _same_axis(up, a)
        if described and not (_ends_with(a, across) and _ends_with(b, up) or _ends_with(a, up) and _ends_with(b, across)):
            return None
        turned = [bool(_TURNED.search(name)) for name in (across, up, a, b)]
        if straight == crossed or sorted(turned[:2]) != sorted(turned[2:]):
            return None
        return (a_big, b_big) if straight > crossed else (b_big, a_big)

    cells: dict[tuple[bool, bool], dict[str, Any]] = {}
    for item, row in zip(slide["items"], rows):
        # levels를 빼먹었으면 「효과가 크고 준비 부담이 작은 일」 같은 설명에서 찾는다. 둘이 어긋나면 어느 쪽이 맞는지 알 수 없다.
        given, told = cell_of(row.get("levels") if isinstance(row, Mapping) else None), cell_of(item["text"], described=True)
        cell = told if given is None else given
        if cell is not None and told in (None, cell):
            cells[cell] = item
    if len(cells) == 4:
        return {**slide, "items": [cells[cell] for cell in ((False, True), (True, True), (False, False), (True, False))]}
    return {**{k: v for k, v in slide.items() if k != "axes"}, "visual": "grid"}


def _stacked_pyramid(slide: dict[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    """생성한 pyramid의 항목을 층 번호가 큰 것부터(위에서 아래로) 놓는다. 번호가 빠지거나 겹치면 적힌 순서를 둔다."""
    rows = raw.get("items") if isinstance(raw.get("items"), list) else []
    if slide["visual"] != "pyramid" or len(rows) != len(slide["items"]):
        return slide
    pairs = [(row.get("layer") if isinstance(row, Mapping) else None, item) for row, item in zip(rows, slide["items"])
             if item["title"] or item["text"] or item["value"]]
    layers = [layer for layer, _ in pairs]
    if any(type(n) is not int for n in layers) or len(set(layers)) != len(layers):
        return slide
    return {**slide, "items": [item for _, item in sorted(pairs, key=lambda pair: -pair[0])]}


_RESTART = re.compile(r"^(다시 ?(시작|시작하기|시작함)|(다시 ?)?(처음|첫째|첫 ?단계|1단계)(으로|로)?( ?(돌아가기|돌아감|돌아간다|되돌아가기))?)$")


def _cells(cells: object, titles: list[str]) -> list[Any]:
    """matrix의 cells를 항목마다 하나씩으로 맞춘다. 「도시락 나눔: 효과 큼, …」처럼 이름표를 붙였으면 이름표로 찾는다. 모델이 두 기준을 쪼개 적으면(「효과 큼」, 「부담 작음」, … 또는 「효과」 넷 다음
    「부담」 넷) 둘씩 짝짓는다. 짝이 분명하지 않으면 빈 목록."""
    if not isinstance(cells, list):
        return []
    if len(cells) == len(titles):
        named = {title: text[len(title):].lstrip(" :：-") for title in titles for text in cells
                 if title and isinstance(text, str) and re.match(rf"{re.escape(title)}\s*[:：-]", text)}
        return [named[title] for title in titles] if len(named) == len(titles) else cells
    found = [one for cell in cells for one in _levels(cell)]
    if len(titles) != 4 or len(found) != 8:
        return []
    for first, second in ((found[::2], found[1::2]), (found[:4], found[4:])):
        names = [{name for name, _ in part} for part in (first, second)]
        if len(names[0]) == len(names[1]) == 1 and names[0] != names[1]:
            return [", ".join(f"{name} {'큼' if big else '작음'}" for name, big in pair) for pair in zip(first, second)]
    return []


def _tidied(raw: object) -> object:
    """matrix의 cells(장에 한 번 적은 칸 기준)를 항목마다 나누고, 모델이 도식에 잘못 넣은 것을 항목 수를 세기 전에 뺀다: matrix에 다섯째로 섞인 기준 이름, cycle 끝의 「다시 시작」(화살표가 이미
    처음으로 잇는다), 한 단계의 낱말이거나 visual 이름인 cycle 가운데 글. 긴 가운데 글은 hub면 뒤 낱말만 남기고(「우리동네 공유부엌」 → 「공유부엌」) cycle이면 비운다."""
    rows = raw.get("items") if isinstance(raw, Mapping) else None
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        return raw
    titles = [" ".join(str(row.get("title") or "").split()) for row in rows]

    def with_cells(rows: list[Any], titles: list[str]) -> dict[str, Any]:
        cells = _cells(raw.get("cells"), titles) or [None] * len(rows)
        return {**raw, "items": [{**row, "levels": row.get("levels") or cell} if cell else row for row, cell in zip(rows, cells)]}
    if raw.get("visual") == "matrix" and len(rows) == 4:
        return with_cells(rows, titles)
    if raw.get("visual") == "matrix" and len(rows) > 4:
        raw = with_cells(rows, titles)
        rows = raw["items"]
        axes = _with_matrix_axes(raw)["axes"]
        rest = [row for row, title in zip(rows, titles) if not any(title and _same_axis(_axis_name(re.sub(r" ?기준$", "", title)), axis) == 100 for axis in axes)]
        return with_cells(rest, [" ".join(str(row.get("title") or "").split()) for row in rest]) if len(rest) == 4 else raw
    if raw.get("visual") not in ("cycle", "hub"):
        return raw
    center = " ".join(raw["center"].split()) if isinstance(raw.get("center"), str) else ""
    if raw["visual"] == "hub":
        while len(center) > CENTER_MAX and " " in center:
            center = center.split(" ", 1)[1]
        return {**raw, "center": center or None}
    raw = {**raw, "center": center if 0 < len(center) <= CENTER_MAX else None}
    if len(rows) > DIAGRAM_ITEMS["cycle"][0] and (_RESTART.search(titles[-1]) or titles[-1] and titles[-1] == titles[0]):
        raw, titles = {**raw, "items": rows[:-1]}, titles[:-1]
    one_step = re.compile(rf"(^|\s){re.escape(center)}(을|를|이|가)?(\s|$)")
    if center and (center in STUDIO_VISUALS or sum(bool(one_step.search(title)) for title in titles) == 1):
        raw = {**raw, "center": None}
    return raw


def _numbers_only(slide: dict[str, Any]) -> dict[str, Any]:
    """생성한 도식에서 숫자가 없는 값(이름표를 되풀이한 「농가」, 「맨 위」 등)을 값 자리에서 뺀다. 도식은 값을 크게 그린다.
    이름표와 같으면 지우고 아니면 설명으로 옮긴다. 값을 견주는 전후 비교·깔때기는 「종이」, 「수천 명」 같은 값도 그대로 둔다."""
    if slide["visual"] not in DIAGRAM_VISUALS:
        return slide

    def clean(item: dict[str, Any]) -> dict[str, Any]:
        value, text = str(item["value"] or "").strip(), str(item["text"] or "")
        if not value or any(c.isdigit() for c in value):
            return item
        repeated = value == str(item["title"] or "").strip()
        if slide["visual"] in ("before_after", "funnel") and not repeated:
            return item
        return {**item, "value": None, "text": text if repeated or value in text else f"{value} {text}".strip()}
    return {**slide, "items": [clean(i) for i in slide["items"]]}


def _without_center(slide: dict[str, Any]) -> dict[str, Any]:
    """생성한 hub의 둘레에서 가운데 글과 같은 항목을 뺀다(빼고도 그릴 수 있는 개수일 때만)."""
    if slide["visual"] != "hub":
        return slide
    same = "".join(slide["center"].split())
    rest = [item for item in slide["items"] if "".join(item["title"].split()) != same]
    return {**slide, "items": rest} if len(rest) >= DIAGRAM_ITEMS["hub"][0] else slide


def _diagram_extras(slide: dict[str, Any], raw: Mapping[str, Any], *, pick_icons: bool = False) -> dict[str, Any]:
    """P._shaped가 버리는 icon·center·axes를 원본 슬라이드에서 붙이고, 도식 규칙(항목 수·center·axes)에 맞춘다.
    pick_icons(생성)면 목록에 없거나 빈 아이콘을 비슷한 이름·제목 낱말로 고른다. 편집은 저장된 값을 그대로 둔다."""
    raw_items = raw.get("items") if isinstance(raw.get("items"), list) else []
    names = [raw_items[i].get("icon") if i < len(raw_items) and isinstance(raw_items[i], Mapping) else None for i in range(len(slide["items"]))]
    items = [{**item, "icon": icons.pick(name, item.get("title")) if pick_icons else icons.normalize(name)}
             for item, name in zip(slide["items"], names)]
    slide = {**slide, "items": items}
    visual = slide["visual"]
    if visual not in DIAGRAM_ITEMS:
        return slide
    low, high = DIAGRAM_ITEMS[visual]
    if not low <= len(items) <= high:
        return {**slide, "visual": _count_fallback(visual, len(items))}
    if visual in ("cycle", "hub"):
        center = text_field(raw.get("center"), CENTER_MAX)
        if center:
            return {**slide, "center": center}
        return {**slide, "visual": "cards"} if visual == "hub" else slide
    if visual == "matrix":
        axes = [text_field(a, AXIS_MAX) for a in raw.get("axes")] if isinstance(raw.get("axes"), list) else []
        if len(axes) == 2 and all(axes):
            return {**slide, "axes": axes}
        return {**slide, "visual": "grid"}
    return slide


def _keep_values(slide: dict[str, Any], planned: str) -> dict[str, Any]:
    """도식(planned)이 값을 그리지 않는 구성으로 바뀌었으면 값을 이름표로 옮긴다. 생성에서는 근거 검사 뒤에 부른다."""
    if planned not in DIAGRAM_VISUALS or slide["visual"] in DIAGRAM_VISUALS:
        return slide
    return {**slide, "items": [P.value_in_title(item) for item in slide["items"]]}


def _never_blank(slide: dict[str, Any]) -> dict[str, Any]:
    """항목이 빈 장이 제목만 있는 빈 화면이 되지 않게 한다: 표·차트 자료가 있으면 그것을 그리는 장으로, 없으면 제목을 크게 보이는
    핵심 메시지 장(text)으로 바꾼다. 장 구분(section)은 제목만으로 그리는 장이라 그대로 둔다."""
    items = [item for item in slide["items"] if item["title"] or item["text"] or item["value"]]
    if slide["visual"] == "section" or items:
        return slide
    drawn = [visual for visual, body in (("table", "rows"), ("chart", "series")) if (slide.get(visual) or {}).get(body)]
    if slide["visual"] in drawn:
        return slide
    bare = {**{k: v for k, v in slide.items() if k not in ("center", "axes")}, "items": []}
    return {**bare, "visual": drawn[0]} if drawn else {**bare, "visual": "text", "table": None, "chart": None}


def _source_numbers(refs: list[str], pack: ContextPack) -> set[str]:
    known = pack.by_ref()
    return P._numbers("\n".join(known[r].text for r in refs if r in known))


def _check_numbers(slide: dict[str, Any], refs: list[str], pack: ContextPack, w: Warnings, path: str) -> dict[str, Any] | None:
    """항목 값(모든 구성)과 chart 숫자가 refs 원문에 없으면 지운다. 지운 뒤 담을 것이 없으면 None(슬라이드를 뺀다)."""
    allowed = _source_numbers(refs, pack)
    items = []
    for item in slide["items"]:  # 값을 그리지 않는 구성도 항목 목록·글 내보내기에는 값이 나간다
        value = item.get("value")
        if value and not P._numbers(value) <= allowed:
            w.add("UNVERIFIED_CLAIM", path)
            value = None
        items.append({**item, "value": value})
    slide = {**slide, "items": items}
    chart = slide.get("chart")
    if chart:
        numbers = {P._number_text(v) for series in chart.get("series", []) for v in series.get("values", [])}
        if not numbers <= allowed:
            w.add("UNVERIFIED_CLAIM", path)
            slide = {**slide, "chart": None}
            if slide["visual"] == "chart":
                slide["visual"] = "cards"
                if not slide["items"]:
                    return None
    return slide


_REF_HEAD = re.compile(r"근거|출처|증거|참고|참조|관련\s*(?:규정|근거|자료|조항)|비고|자료|\brefs?\b", re.I)
_REFS_ONLY = re.compile(r"(?:출처|근거)?\s*[\[(（]?\s*S\d+(?:[\s·ㆍ,，/~&]+S\d+)*\s*[\])）]?")
_SYMBOL = re.compile(r"(?<![A-Za-z0-9])S[\s-]?\d", re.I)


def _without_ref_column(table: Mapping[str, Any], known: set[str]) -> dict[str, Any] | None:
    """표에서 근거 번호(「S3·S4」)만 적은 열을 뺀다. 머리글이 근거를 적는 열이 아니거나 다른 글이 섞였으면 내용일 수 있으므로 둔다."""
    def marks(k: int) -> bool:
        cells = [row[k] for row in table["rows"] if row[k]]
        return bool(cells and _REF_HEAD.search(table["columns"][k])) and all(
            _REFS_ONLY.fullmatch(cell) and set(re.findall(r"S\d+", cell)) <= known for cell in cells)
    kept = [k for k in range(len(table["columns"])) if not marks(k)]
    return {"columns": [table["columns"][k] for k in kept], "rows": [[row[k] for k in kept] for row in table["rows"]]} if kept else None


def validate_v2(data: Mapping[str, Any], pack: ContextPack, *, min_slides: int = 2,
                max_slides: int = 20, headline_max: int = P.HEADLINE_MAX * 2) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """(body, warnings, used_refs). body = {title, slides:[{visual, headline, items, table, chart, notes, refs}]}."""
    w = Warnings()
    raw = data.get("slides") if isinstance(data, Mapping) else None
    raw = [_tidied(one) for one in raw] if isinstance(raw, list) else None
    shaped = P._shaped(list(raw)[:max_slides] if isinstance(raw, list) else [], [])
    used: list[str] = []
    said = "\n".join(p.text for p in pack.passages)
    known = set() if _SYMBOL.search(said) else {p.ref for p in pack.passages}  # 소스가 S1 같은 기호를 쓰면 표의 S1도 내용이다
    slides: list[dict[str, Any]] = []
    raw_list = list(raw)[:max_slides] if isinstance(raw, list) else []
    for index, (number, slide) in enumerate(shaped):
        path = f"slides[{index}]"
        if slide["table"] and known:
            slide = {**slide, "table": _without_ref_column(slide["table"], known)}
        if index == 0:
            slide = {**slide, "visual": "cover", "table": None, "chart": None}
        elif slide["visual"] not in STUDIO_VISUALS or slide["visual"] == "cover":
            slide = {**slide, "visual": "cards"}
        original = P._unescaped(raw_list[number - 1]) if 0 < number <= len(raw_list) and isinstance(raw_list[number - 1], Mapping) else {}
        if slide["visual"] == "compare" and len(slide["items"]) > P.SLIDE_TYPES["compare"]["items"][1]:
            slide = {**slide, "visual": "cards"}  # compare는 둘만 그려 셋째 항목부터 사라진다
        if index:
            slide = _never_blank(slide)  # 표·차트 장으로 바뀌면 아래 숫자 검사도 받는다
        planned = slide["visual"]
        original = _with_matrix_axes(original)
        slide = _diagram_extras(slide, original, pick_icons=slide["visual"] not in P._NON_CONTENT)
        slide = _numbers_only(_without_center(_stacked_pyramid(_placed_matrix(slide, original), original)))
        slide["headline"] = text_field(slide["headline"], headline_max)
        if index == 0 and not slide["headline"]:  # 제목을 비운 표지를 버리면 덱이 표지 없이 시작한다
            slide["headline"] = text_field(data.get("title"), headline_max) or next(
                (text_field(i["title"], headline_max) for i in slide["items"] if text_field(i["title"], headline_max)), "")
        if not slide["headline"]:
            continue
        refs = clean_refs(slide["refs"], pack, w, path, required=index != 0)
        checked = _check_numbers(slide, refs, pack, w, path)
        if checked is None:
            continue
        checked = _keep_values(checked, planned)
        if index:
            checked = _never_blank(checked)  # 검사에서 표·차트가 빠진 장
        text = "\n".join([checked["headline"], *(f"{i['title']} {i['text']}" for i in checked["items"])])
        check_anchors(text, refs, pack, w, path)
        used += refs
        checked.pop("continued", None)
        checked["notes"] = text_field(spoken_notes(checked["notes"], said), 1500)
        slides.append({**checked, "refs": refs})
    if len(slides) < min_slides:
        raise StudioError("STUDIO_VALIDATION_FAILED", 502)
    fail_if_all_unreferenced(bool(used))
    body = {"title": text_field(data.get("title"), 160) or slides[0]["headline"], "slides": slides}
    ensure_size(body)
    return body, w.items, used
