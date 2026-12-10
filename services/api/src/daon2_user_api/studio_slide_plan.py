"""스튜디오 슬라이드 v2: 문서 작성 슬라이드 계획 형식(visual·headline·items·table·chart)으로 묻고 검증한다.

슬라이드·동영상 디자인 1단계(설계 docs/superpowers/specs/2026-12-10-slide-video-design-design.md §5-2).
근거는 소스 구간 번호(S1…)이고, kpi·chart 숫자는 그 슬라이드 refs 원문에 있는 숫자만 남긴다.
"""
from __future__ import annotations

from typing import Any, Mapping

from .authoring import slide_plan as P
from .studio_context_builder import ContextPack
from .studio_validation import Warnings, check_anchors, clean_refs, ensure_size, fail_if_all_unreferenced, text_field
from .studio_workspace import StudioError

SCHEMA_NAME = "studio.slides.v2"
STUDIO_VISUALS = tuple(v for v in P.VISUALS if v != "requirements")  # 스튜디오에는 요구사항 대응표가 없다


def is_v2(content: Mapping[str, Any] | None) -> bool:
    return isinstance(content, Mapping) and content.get("schema") == SCHEMA_NAME


def plan_prompt(task: str) -> str:
    """스튜디오 슬라이드 요청 지시문. task는 장 수·확정 구성 문구."""
    return (f"{task}. 첫 장은 표지(cover)이고, 그다음은 소스의 주제 하나당 한 장입니다. "
            "1) headline은 그 슬라이드 내용이 말하는 주장·결론 문장(40자 이내)이고, headline만 이어 읽어도 흐름이 서야 합니다. "
            "슬라이드가 하는 일을 설명하는 문장('특징을 정리합니다' 같은 것)은 쓰지 않습니다. "
            f"2) 내용 슬라이드마다 정보를 담은 시각 구성({', '.join(v for v in STUDIO_VISUALS if v not in P._NON_CONTENT and v != 'text')}) "
            "하나를 고릅니다. 글머리표 나열 슬라이드는 만들지 않습니다. text는 핵심 메시지 하나일 때만 씁니다. "
            "절차·단계는 steps, 일정·연혁은 timeline, 근거 있는 숫자는 kpi, 두 가지 비교는 compare, 네 갈래는 grid입니다. "
            "3) 같은 visual을 3장 넘게 연달아 쓰지 않습니다. "
            "4) 글자는 소스 구간에서 확인한 내용만 줄여 씁니다. 새 사실·숫자·이름을 넣지 않습니다. kpi 값과 chart 숫자는 그 슬라이드 refs "
            "구간에 그대로 있는 숫자만 씁니다. refs에는 구간 번호만 하나씩 씁니다(예: [\"S1\", \"S3\"]). "
            f"5) 유형별 항목 수와 글자 예산(공백 포함)을 지킵니다: {P.BUDGET_TEXT} "
            "6) notes에 발표자 노트를 씁니다.")


def _source_numbers(refs: list[str], pack: ContextPack) -> set[str]:
    known = pack.by_ref()
    return P._numbers("\n".join(known[r].text for r in refs if r in known))


def _check_numbers(slide: dict[str, Any], refs: list[str], pack: ContextPack, w: Warnings, path: str) -> dict[str, Any] | None:
    """kpi 값·chart 숫자가 refs 원문에 없으면 지운다. 지운 뒤 담을 것이 없으면 None(슬라이드를 뺀다)."""
    allowed = _source_numbers(refs, pack)
    if slide["visual"] == "kpi":
        items = []
        for item in slide["items"]:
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


def validate_v2(data: Mapping[str, Any], pack: ContextPack, *, min_slides: int = 2,
                max_slides: int = 20, headline_max: int = P.HEADLINE_MAX * 2) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """(body, warnings, used_refs). body = {title, slides:[{visual, headline, items, table, chart, notes, refs}]}."""
    w = Warnings()
    raw = data.get("slides") if isinstance(data, Mapping) else None
    shaped = P._shaped(list(raw)[:max_slides] if isinstance(raw, list) else [], [])
    used: list[str] = []
    slides: list[dict[str, Any]] = []
    for index, (_, slide) in enumerate(shaped):
        path = f"slides[{index}]"
        if index == 0:
            slide = {**slide, "visual": "cover", "table": None, "chart": None}
        elif slide["visual"] not in STUDIO_VISUALS or slide["visual"] == "cover":
            slide = {**slide, "visual": "cards"}
        slide["headline"] = text_field(slide["headline"], headline_max)
        if not slide["headline"]:
            continue
        refs = clean_refs(slide["refs"], pack, w, path, required=index != 0)
        checked = _check_numbers(slide, refs, pack, w, path)
        if checked is None:
            continue
        text = "\n".join([checked["headline"], *(f"{i['title']} {i['text']}" for i in checked["items"])])
        check_anchors(text, refs, pack, w, path)
        used += refs
        checked.pop("continued", None)
        checked["notes"] = text_field(checked["notes"], 1500)
        slides.append({**checked, "refs": refs})
    if len(slides) < min_slides:
        raise StudioError("STUDIO_VALIDATION_FAILED", 502)
    fail_if_all_unreferenced(bool(used))
    body = {"title": text_field(data.get("title"), 160) or slides[0]["headline"], "slides": slides}
    ensure_size(body)
    return body, w.items, used
