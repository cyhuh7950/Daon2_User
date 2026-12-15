"""목차의 고정 쪽·쪽수 나누기·작성 단위·예상. 모델·저장소를 부르지 않는 순수 함수."""
from __future__ import annotations

from fractions import Fraction
from math import ceil
from typing import Any, Mapping, Sequence

from .agent import CHARS_PER_PAGE, MAX_UNIT_CHARS, MIN_UNIT_CHARS, _unit
import copy

from .outline import NO_EXCLUDES, ancestors, leaves, _is_leaf_at
from .templates import AuthoringError

FORMAT_UNIT = {"pptx": "장", "docx": "쪽"}
AGENDA_PER_SLIDE = 8
TOC_LINES_PER_PAGE = 40
DEFAULT_LEAF_PAGES = {"pptx": 3, "docx": 2}
SLIDE_BATCH = 3
REQUIREMENTS_PER_SLIDE = 6  # 장표 한 장의 표에 읽기 좋게 담는 요구 수. 화면 authoring-outline.js와 같은 값
# 확인 단계 예상 시간: 호출 종류별 가중치(초). 실서버 재시험 두 번(같은 목차 잎 7개·장표 23장 + 고정 5장: 1차 약 10분 — 취소·
# 이어 쓰기 포함, 기획 일부 2~3분 / 2차 약 5분)의 가운데(약 8분)가 나오게 기획 40초·3장 묶음(자료 계획 + 작성) 20초.
# 워드 단위는 12단위 약 5분(25초)·6단위 약 5분 30초(55초, 늘려 쓰기 많음)의 가운데 40초.
# 화면 packages/ui/src/authoring-outline.js의 ESTIMATE_SECONDS와 같은 값.
PLAN_SECONDS = 40
SLIDE_BATCH_SECONDS = 20
DOCX_UNIT_SECONDS = 40
MAX_OUTLINE_UNITS = 400
MAX_PARTS = 99
# 워드 목차 세션의 1쪽 = 본문 1,000자 하나(목표 글자·부분 나누기·쪽수 점검·늘려 쓰기 판정). 실서버 워드(본문 약 10,200자 →
# LibreOffice 약 11쪽)와 ④ 합성 문서 실측(쪽당 약 890~1,250자)의 가운데 값. 화면 packages/ui/src/authoring-outline.js와 같은 값.
# PPT 단위·목차 세션이 아닌 세션은 1,500자(agent.CHARS_PER_PAGE) 그대로.
DOCX_CHARS_PER_PAGE = 1000
# 모델 프롬프트에 적는 글자 수만 목표의 1.5배. 모델은 요청보다 적게 쓴다(실서버 실측 요청의 약 60~70%): 1,500자를 요청하면
# 쪽당 약 1,000자가 나온다. 판정에는 쓰지 않는다.
PROMPT_CHARS_RATIO = 1.5
# F8-06: 쪽수를 정하지 않은 워드 세션은 근거 원문 글자 수 × 3까지만 기본 분량으로 쓴다. 장마다 2쪽을 그대로 두면 짧은 원문에서
# 모델이 방법·세부를 지어내거나 같은 문장을 되풀이한다(합성 평가: 원문 약 1,150자에 목표 8,000자).
SOURCE_EXPANSION = 3


def _split_int(total: int, weights: Sequence[Any], minimum: int = 1) -> list[int]:
    """total을 비율대로 정수로 나눈다(큰 나머지 순, 같으면 앞). 각 몫은 minimum 이상(모자라면 모두 minimum)."""
    count = len(weights)
    if count == 0:
        return []
    if total <= minimum * count:
        return [minimum] * count
    ratios = [Fraction(str(weight)) if weight and weight > 0 else Fraction(0) for weight in weights]
    whole = sum(ratios)
    if whole == 0:
        ratios, whole = [Fraction(1)] * count, Fraction(count)
    exact = [total * ratio / whole for ratio in ratios]
    shares = [int(value) for value in exact]
    order = sorted(range(count), key=lambda i: (-(exact[i] - shares[i]), i))
    for index in order[:total - sum(shares)]:
        shares[index] += 1
    for index in range(count):
        while shares[index] < minimum:
            donor = max((i for i in range(count) if shares[i] > minimum), key=lambda i: (shares[i], i))
            shares[donor] -= 1
            shares[index] += 1
    return shares


def _check_format(fmt: str) -> None:
    if fmt not in FORMAT_UNIT:
        raise AuthoringError("AUTHORING_INPUT_INVALID", 422)


def fixed_pages(outline: Sequence[Mapping[str, Any]], fmt: str, excludes: Mapping[str, bool]) -> dict[str, int]:
    _check_format(fmt)
    chapters = sum(1 for item in outline if item["level"] == 1 and item.get("fill") != "matrix")  # 대응표는 장 구분 쪽이 없다
    if fmt == "pptx":
        found = {"cover": 1, "toc": max(1, ceil(chapters / AGENDA_PER_SLIDE)), "divider": chapters}
    else:
        found = {"cover": 1, "toc": max(1, ceil(len(outline) / TOC_LINES_PER_PAGE)), "divider": 0}
    return {name: 0 if excludes.get(name) else count for name, count in found.items()}


def _children_have_pages(outline: Sequence[Mapping[str, Any]], index: int) -> bool:
    level = outline[index]["level"]
    for item in outline[index + 1:]:
        if item["level"] <= level:
            break
        if item.get("pages") is not None:
            return True
    return False


def _subtree_leaves(outline: Sequence[Mapping[str, Any]], index: int) -> list[str]:
    level, keys = outline[index]["level"], []
    for position in range(index + 1, len(outline)):
        if outline[position]["level"] <= level:
            break
        if _is_leaf_at(outline, position):
            keys.append(outline[position]["key"])
    return keys


def _weights(outline: Sequence[Mapping[str, Any]], scores: Mapping[str, float], keys: Sequence[str]) -> list[Any]:
    """잎 가중치: 자기 배점 > 가장 가까운 윗 항목 배점 ÷ 그 아래 대상 잎 수 > 배점 있는 잎들의 평균. 하나도 없으면 모두 0(같은 비율)."""
    def score(key: str) -> float:
        value = scores.get(key)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else 0

    chains = {key: ancestors(outline, key) for key in keys}
    under: dict[str, int] = {}
    for chain in chains.values():
        for row in chain:
            under[row["key"]] = under.get(row["key"], 0) + 1
    found: list[Any] = []
    for key in keys:
        weight: Any = Fraction(str(score(key))) if score(key) else None
        for row in reversed(chains[key]):
            if weight is None and score(row["key"]):
                weight = Fraction(str(score(row["key"]))) / under[row["key"]]
        found.append(weight)
    known = [weight for weight in found if weight is not None]
    if not known:
        return [0] * len(keys)
    mean = sum(known) / len(known)
    return [mean if weight is None else weight for weight in found]


def _specified(outline: Sequence[Mapping[str, Any]], scores: Mapping[str, float]) -> dict[str, int]:
    """작성자가 정한 쪽수를 잎으로 풀어 낸다. 정한 잎 그대로 > 하위가 모두 빈 상위는 하위에 나눔 >
    하위 일부만 정했으면 (상위 - 정한 하위 합)을 빈 하위에 나눔(정한 합이 더 크면 하위 합을 따름)."""
    fixed: dict[str, int] = {}
    partial: list[int] = []
    for index, item in enumerate(outline):
        if item.get("pages") is None:
            continue
        if _is_leaf_at(outline, index):
            fixed[item["key"]] = item["pages"]
        elif not _children_have_pages(outline, index):
            keys = _subtree_leaves(outline, index)
            fixed.update(zip(keys, _split_int(item["pages"], _weights(outline, scores, keys), 1)))
        else:
            partial.append(index)
    for index in sorted(partial, key=lambda i: -outline[i]["level"]):
        mine = _subtree_leaves(outline, index)
        free = [key for key in mine if key not in fixed]
        if free:
            budget = outline[index]["pages"] - sum(fixed.get(key, 0) for key in mine)
            shares = _split_int(max(budget, len(free)), _weights(outline, scores, free), 1)
            fixed.update(zip(free, shares))
    return fixed


def allocate(outline: Sequence[Mapping[str, Any]], *, fmt: str, target: int | None, scores: Mapping[str, float],
             excludes: Mapping[str, bool], page_limit: int | None = None) -> tuple[dict[str, int], int]:
    """잎마다 쪽수를 정한다. (잎 key → 쪽수, 실제 목표 쪽수)."""
    fixed_total = sum(fixed_pages(outline, fmt, excludes).values())
    pinned = _specified(outline, scores)
    rest = [leaf["key"] for leaf in leaves(outline) if leaf["key"] not in pinned]
    goal = target if target is not None else page_limit
    pinned_sum = sum(pinned.values())
    if goal is None:
        shares = [DEFAULT_LEAF_PAGES[fmt]] * len(rest)
    else:
        remaining = max(goal - fixed_total - pinned_sum, len(rest))
        shares = _split_int(remaining, _weights(outline, scores, rest), 1)
    pages = {**pinned, **dict(zip(rest, shares))}
    alloc = {leaf["key"]: pages[leaf["key"]] for leaf in leaves(outline)}
    return alloc, fixed_total + sum(alloc.values())


def follow_requirements(outline: Sequence[Mapping[str, Any]], alloc: Mapping[str, int], scores: Mapping[str, float],
                        counts: Mapping[str, int]) -> dict[str, int]:
    """요구가 몰린 잎에 남는 잎의 장을 하나씩 옮긴다. 전체 장수와 작성자가 정한 장수는 그대로고, 주는 잎은 처음 장수의 절반은 남긴다."""
    pinned = _specified(outline, scores)
    need = {key: max(1, ceil(int(counts.get(key) or 0) / REQUIREMENTS_PER_SLIDE)) for key in alloc if key not in pinned}
    least = {key: max(need[key], ceil(alloc[key] / 2)) for key in need}
    pages = dict(alloc)
    while True:
        short = max(need, key=lambda key: need[key] - pages[key], default=None)
        spare = max(need, key=lambda key: pages[key] - least[key], default=None)
        if short is None or spare is None or need[short] <= pages[short] or pages[spare] <= least[spare]:
            return pages
        pages[short] += 1
        pages[spare] -= 1


def outline_scores(outline: Sequence[Mapping[str, Any]], meta: Mapping[str, Any]) -> dict[str, float]:
    """목차 항목 key → 배점. 항목의 rfp_ref가 가리키는 RFP 목차 항목 점수."""
    rfp_scores = {row.get("key"): row.get("score") for row in meta.get("rfp_outline") or [] if isinstance(row, Mapping)}
    found: dict[str, float] = {}
    for item in outline:
        score = rfp_scores.get(item.get("rfp_ref"))
        if isinstance(score, (int, float)) and not isinstance(score, bool) and score > 0:
            found[item["key"]] = score
    return found


def session_allocate(outline: Sequence[Mapping[str, Any]], meta: Mapping[str, Any], fmt: str,
                     target: int | None) -> tuple[dict[str, int], int]:
    """세션의 outline_meta(배점·제외 규정·RFP 분량)로 allocate를 부른다. 확인 단계와 멈춘 상태 목차 바꾸기가 함께 쓴다."""
    page_limit = meta.get("page_limit")
    scores = outline_scores(outline, meta)
    alloc, actual = allocate(outline, fmt=fmt, target=target, scores=scores, excludes=meta.get("excludes") or NO_EXCLUDES,
                             page_limit=page_limit if isinstance(page_limit, int) and not isinstance(page_limit, bool) else None)
    counts = meta.get("requirement_counts")
    return (follow_requirements(outline, alloc, scores, counts) if fmt == "pptx" and isinstance(counts, Mapping) else alloc), actual


def source_scale(meta: Mapping[str, Any], fmt: str, target: int | None, alloc: Mapping[str, int],
                 outline: Sequence[Mapping[str, Any]] = ()) -> float:
    """작성자(전체 목표·목차 항목 쪽수)·RFP가 쪽수를 정하지 않은 워드 세션에서 근거 원문이 기본 분량보다 짧으면 (원문 × SOURCE_EXPANSION) ÷ 본문 글자 비율, 아니면 1."""
    chars = meta.get("source_chars")
    page_limit = meta.get("page_limit")
    if fmt != "docx" or target is not None or (isinstance(page_limit, int) and not isinstance(page_limit, bool)):
        return 1.0
    if any(item.get("pages") is not None for item in outline):  # 작성자가 정한 쪽수가 있으면 줄이지 않는다
        return 1.0
    if not isinstance(chars, int) or isinstance(chars, bool) or chars <= 0:
        return 1.0
    body = sum(alloc.values()) * DOCX_CHARS_PER_PAGE
    return min(1.0, chars * SOURCE_EXPANSION / body) if body > 0 else 1.0


def _part_chars(pages: int, parts: int, scale: float = 1.0) -> list[int]:
    return [max(MIN_UNIT_CHARS, min(MAX_UNIT_CHARS, round(size * scale)))
            for size in _split_int(pages * DOCX_CHARS_PER_PAGE, [1] * parts, MIN_UNIT_CHARS)]


def _parts_of(pages: int, scale: float = 1.0) -> int:
    chars = pages * DOCX_CHARS_PER_PAGE * min(scale, 1.0)
    return min(MAX_PARTS, max(1, ceil(chars / MAX_UNIT_CHARS)))


def outline_units(outline: Sequence[Mapping[str, Any]], alloc: Mapping[str, int], *, fmt: str,
                  previous_units: Sequence[Mapping[str, Any]] = (), scale: float = 1.0) -> list[dict[str, Any]]:
    """잎마다 작성 단위. 워드는 잎을 부분으로 나누고, PPT는 잎 하나가 단위 하나."""
    _check_format(fmt)
    before = {unit.get("key"): unit for unit in previous_units}
    units: list[dict[str, Any]] = []
    for leaf in leaves(outline):
        pages = alloc[leaf["key"]]
        chain = ancestors(outline, leaf["key"])
        section = chain[0] if chain else leaf
        number = int(leaf["key"][1:]) * 100
        purpose = " > ".join(row["title"] for row in chain)
        if fmt == "pptx":
            sizes = [max(MIN_UNIT_CHARS, min(MAX_UNIT_CHARS, pages * CHARS_PER_PAGE))]
        else:
            sizes = _part_chars(pages, _parts_of(pages, scale), scale)
        for part, size in enumerate(sizes, 1):
            unit = _unit(section["key"], section["title"], number + part, leaf["title"], purpose, size)
            unit.update({"outline_key": leaf["key"], "part": part, "parts": len(sizes), "requirement_ids": []})
            if fmt == "pptx":
                unit.update({"target_slides": pages, "storyline": [], "slides": []})
                if leaf.get("content_kind"):
                    unit["content_kind"] = leaf["content_kind"]
            old = before.get(unit["key"])
            same = old is not None and old.get("outline_key") == leaf["key"] and old.get("title") == leaf["title"] \
                and old.get("target_chars") == size and old.get("parts") == len(sizes) \
                and (fmt != "pptx" or old.get("target_slides") == pages and old.get("content_kind") in (None, unit.get("content_kind")))
            if same:
                unit = copy.deepcopy(dict(old))
                unit.update({"section_title": section["title"], "purpose": purpose,
                             **({"content_kind": leaf["content_kind"]} if fmt == "pptx" and leaf.get("content_kind") else {})})
            units.append(unit)
    if len(units) > MAX_OUTLINE_UNITS:
        raise AuthoringError("AUTHORING_OUTLINE_TOO_LARGE", 422)
    return units


def estimate(outline: Sequence[Mapping[str, Any]], alloc: Mapping[str, int], *, fmt: str,
             excludes: Mapping[str, bool], scale: float = 1.0) -> dict[str, int]:
    _check_format(fmt)
    body = sum(alloc.values()) if scale >= 1.0 else max(1, ceil(sum(alloc.values()) * scale))
    pages = body + sum(fixed_pages(outline, fmt, excludes).values())
    if fmt == "pptx":
        units = len(alloc)
        groups = sum(ceil(count / SLIDE_BATCH) for count in alloc.values())
        calls = units + 2 * groups
        seconds = units * PLAN_SECONDS + groups * SLIDE_BATCH_SECONDS
    else:
        units = sum(_parts_of(count, scale) for count in alloc.values())
        calls = 2 * units
        seconds = units * DOCX_UNIT_SECONDS
    return {"pages": pages, "units": units, "calls": calls, "minutes": ceil(seconds / 60)}


PROGRESS_UNIT = {"pptx": "장표", "docx": "부분"}
RECENT_UNITS = 10


def eta_minutes(recent_seconds: Sequence[float], remaining: int) -> int | None:
    """남은 시간(분) = 최근 10단위 평균 × 남은 수(올림). 잰 단위가 없거나 남은 것이 없으면 None."""
    recent = [float(value) for value in list(recent_seconds)[-RECENT_UNITS:]]
    if not recent or remaining <= 0:
        return None
    return max(1, ceil(sum(recent) / len(recent) * remaining / 60))


def progress_text(label: str, title: str, done_in_unit: int, unit_total: int, done: int, total: int, eta_minutes: int | None,
                  *, fmt: str) -> str:
    """진행 문구 `"Ⅲ-1 시스템 구성 방안 · 장표 5/15 · 전체 37/120 · 남은 약 12분"`(워드는 "부분", 남은 시간이 없으면 뒷부분 생략)."""
    _check_format(fmt)
    head = f"{label} {title}".strip()
    text = f"{head} · {PROGRESS_UNIT[fmt]} {done_in_unit}/{unit_total} · 전체 {done}/{total}"
    return text if eta_minutes is None else f"{text} · 남은 약 {eta_minutes}분"
