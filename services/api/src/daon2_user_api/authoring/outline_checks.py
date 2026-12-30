"""목차 세션(WO-N12) 점검: RFP 목차 대비 빠진 항목, 목차에 연결하지 못한 요구사항, 워드 쪽수. 모델을 부르지 않는 순수 함수."""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from .outline import outline_labels, strip_numbering
from .agent import MIN_UNIT_CHARS
from .outline_pages import DOCX_CHARS_PER_PAGE
from .rfp import overlap
from .session import GROUNDING_WARNINGS

RFP_TITLE_MATCH = 0.5


def rfp_missing_check(outline: Sequence[Mapping[str, Any]], rfp_outline: Sequence[Mapping[str, Any]], *,
                      origin: str | None = None) -> dict[str, Any]:
    """작성자 목차의 rfp_ref 또는 제목 낱말 겹침(≥ 0.5)으로 대응하지 못한 RFP 목차 항목. 목차를 RFP에서 가져왔으면(origin rfp) 0건."""
    items: list[dict[str, str]] = []
    if origin != "rfp" and rfp_outline:
        referenced = {item.get("rfp_ref") for item in outline if item.get("rfp_ref")}
        titles = [strip_numbering(item["title"]) for item in outline]
        labels = outline_labels(rfp_outline)
        for row in rfp_outline:
            title = strip_numbering(row["title"])
            if row["key"] in referenced or any(overlap(title, mine) >= RFP_TITLE_MATCH for mine in titles):
                continue
            items.append({"label": labels.get(row["key"], ""), "title": row["title"]})
    return {"id": "outline_rfp_missing", "title": "RFP 목차 대비 빠진 항목", "status": "done", "summary": {"missing": len(items)}, "items": items}


def unmapped_check(requirements: Sequence[Mapping[str, Any]], unmapped: Sequence[str]) -> dict[str, Any]:
    """작성 시작 때 목차 잎에 잇지 못한 요구사항(요구사항 순서)."""
    left = set(unmapped)
    items = [{"id": row["id"], "text": row.get("text", "")} for row in requirements if row["id"] in left]
    return {"id": "outline_requirements", "title": "목차에 연결하지 못한 요구사항", "status": "done", "summary": {"unmapped": len(items)}, "items": items}


DOCX_LENGTH_TOLERANCE = 0.10  # 워드 분량 판정 ±10%(넘으면 경고만, 다시 쓰지 않음)


def _pages(chars: int) -> float:
    return round(chars / DOCX_CHARS_PER_PAGE, 1)


def docx_length_check(document: Mapping[str, Any], alloc: Mapping[str, int], labels: Mapping[str, str], *, scale: float = 1.0, floor: int = MIN_UNIT_CHARS) -> dict[str, Any]:
    """워드 쪽수 점검: 잎마다(목차 순서)와 전체에서 |실제 − 목표| / 목표 > 10%인 것만. 실제 쪽 = 본문 글자 수 ÷ 1,000(`DOCX_CHARS_PER_PAGE`, 소수 한 자리)."""
    chars: dict[str, int] = {}
    for section in document.get("sections") or []:
        key = section.get("outline_key")
        if key:
            chars[key] = chars.get(key, 0) + sum(len(str(p.get("text") or "")) for p in section.get("paragraphs") or [])
    titles = {str(item["key"]): str(item.get("title") or "") for item in document.get("outline") or []}
    order = [key for key in titles if key in alloc] + [key for key in alloc if key not in titles]
    items: list[dict[str, Any]] = []

    # 원문이 짧아 기본 분량을 줄였으면(F8-06 source_scale < 1) 줄인 목표(소수 한 자리 쪽)로 판정한다
    shown = (lambda pages: pages) if scale >= 1.0 else (lambda pages: round(pages * scale, 1))

    def judge(location: str, pages: int, written: int, units: int = 1) -> None:
        # 줄였으면 작성 단위와 같이 최소 글자(MIN_UNIT_CHARS) 아래로는 목표를 두지 않는다
        target = pages if scale >= 1.0 else max(pages * scale, floor * units / DOCX_CHARS_PER_PAGE)
        if target > 0 and abs(written / DOCX_CHARS_PER_PAGE - target) / target > DOCX_LENGTH_TOLERANCE:
            items.append({"location": location, "target_pages": shown(pages), "actual_pages": _pages(written)})

    for key in order:
        judge(f"{labels.get(key, '')} {titles.get(key, '')}".strip(), int(alloc[key]), chars.get(key, 0))
    page_total = sum(int(pages) for pages in alloc.values())
    written_total = sum(chars.get(key, 0) for key in alloc)
    judge("전체", page_total, written_total, len(alloc) if floor > MIN_UNIT_CHARS else 1)
    return {"id": "docx_length", "title": "쪽수 점검", "status": "done",
            "summary": {"target_pages": shown(page_total), "actual_pages": _pages(written_total), "issues": len(items)}, "items": items}


def _flag_codes(value: Any) -> list[str]:
    rows = value if isinstance(value, (list, tuple)) else []
    codes = [row.get("code") if isinstance(row, Mapping) else row for row in rows]
    return list(dict.fromkeys(code for code in codes if isinstance(code, str) and code))


def flagged_check(session: Mapping[str, Any]) -> dict[str, Any]:
    """목차 세션: 근거가 맞지 않아 표시만 하고 계속 쓴 단위·장표를 목차 위치와 함께 모은다(작성 순서)."""
    outline = session.get("outline") or []
    labels = outline_labels(outline)
    titles = {str(item["key"]): str(item.get("title") or "") for item in outline}
    items: list[dict[str, Any]] = []
    for unit in session.get("units") or []:
        key = unit.get("outline_key")
        where = f"{labels.get(key, '')} {titles.get(key, '')}".strip() if key else str(unit.get("title") or "")
        short = labels.get(key, "") or where
        title = titles.get(key) or str(unit.get("title") or "")
        slides = unit.get("slides") or []
        slide_items = [(number, slide) for number, slide in enumerate(slides, 1) if isinstance(slide, Mapping) and _flag_codes(slide.get("flags"))]
        # 단위 warnings가 비면 NO_MATERIAL. 장표에 표시 코드가 있으면(PPT 잎, 작업 7) 장표 코드만 쓴다(단위 기본 코드를 덧붙이지 않음).
        unit_codes = (_flag_codes(unit.get("warnings")) or ([] if slide_items else ["NO_MATERIAL"])) if unit.get("status") == "flagged" else []
        if unit_codes and not slide_items:
            items.append({"location": where, "unit_key": unit["key"], "slide_no": None, "title": title, "codes": unit_codes})
        for number, slide in slide_items:
            items.append({"location": f"{short} · {number}/{len(slides)}", "unit_key": unit["key"], "slide_no": number,
                          "title": str(slide.get("headline") or slide.get("title") or title),
                          "codes": list(dict.fromkeys([*unit_codes, *_flag_codes(slide.get("flags"))]))})
    return {"id": "flagged_review", "title": "확인 필요 장표", "status": "done", "summary": {"items": len(items)}, "items": items}


def flagged_paragraph_indexes(unit: Mapping[str, Any]) -> list[int]:
    """flagged 단위에서 근거 대조 경고(warnings.path `….pN`)가 가리키는 문단 번호. 경로가 없으면 단위의 모든 문단."""
    from .storyline import unit_paragraphs  # storyline → outline 순환을 피한다

    count = len(unit_paragraphs(unit))
    found: set[int] = set()
    for warning in unit.get("warnings") or []:
        if not isinstance(warning, Mapping) or warning.get("code") not in GROUNDING_WARNINGS:
            continue
        match = re.search(r"\.p(\d+)$", str(warning.get("path") or ""))
        if match is None:
            return list(range(count))
        found.add(int(match[1]))
    return sorted(index for index in found if index < count)
