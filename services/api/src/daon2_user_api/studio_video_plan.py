"""스튜디오 동영상 v2: 장면을 슬라이드 계획 형식(visual·headline·items·table·chart)+내레이션으로 묻고 검증한다.

슬라이드·동영상 디자인 2단계 작업 1. 장면 하나는 슬라이드 한 장과 같은 모양에 narration(자막 원문)·speech(읽는 형태)를 더한 것이다.
옛 Pillow 렌더러가 읽는 호환 키 title(=headline)·bullets(=항목 글)도 함께 담는다.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from .authoring import slide_plan as P
from .studio_context_builder import ContextPack
from .studio_slide_plan import STUDIO_SLIDE_SCHEMA, plan_prompt as _slide_plan_prompt, validate_v2
from .studio_slide_render import FIT
from .studio_slide_words import Words
from .studio_reading import reads_same
from .studio_spoken import paired_without_rules
from .studio_validation import Warnings, check_anchors, ensure_size, text_field
from .studio_workspace import StudioError

SCHEMA_NAME = "studio.video.v2"
NARRATION_MAX = 600
HEADLINE_MAX = P.HEADLINE_MAX * 2
BULLETS_MAX = 4
CARDS_MIN, CARDS_MAX = P.SLIDE_TYPES["cards"]["items"]
CARDS_TEXT_MAX = P.SLIDE_TYPES["cards"]["text"]
TEXT_TEXT_MAX = P.SLIDE_TYPES["text"]["text"]
_SENTENCE_END = re.compile(r"(?<=[.!?。！？…])\s+")  # studio_video.split_sentences와 같은 경계


def clip_at_sentence(text: str, limit: int) -> tuple[str, bool]:
    """(limit자 안의 글, 잘렸는지). 넘치면 limit 안에서 끝나는 마지막 문장 경계에서 자르고, 첫 문장부터 넘치면
    띄어쓰기에서 자른다(그것도 없으면 limit자에서)."""
    clean = " ".join(str(text).split())
    if len(clean) <= limit:
        return clean, False
    kept = ""
    for sentence in _SENTENCE_END.split(clean):
        candidate = f"{kept} {sentence}".strip()
        if len(candidate) > limit:
            break
        kept = candidate
    if not kept:
        cut = clean.rfind(" ", 0, limit + 1)
        kept = clean[:cut if cut > limit // 2 else limit].strip()
    return kept, True


def _video_schema() -> dict[str, Any]:
    """스튜디오 슬라이드 계획 스키마(도식·icon·center·axes 포함)의 slide 항목에 narration·speech를 더한 것(narration만 필수)."""
    import copy
    schema = copy.deepcopy(STUDIO_SLIDE_SCHEMA)
    slide = schema["properties"]["slides"]["items"]
    slide["properties"]["narration"] = {"type": "string"}
    slide["properties"]["speech"] = {"type": "string"}
    slide["required"] = [*slide["required"], "narration"]
    schema["properties"] = {"title": {"type": "string"}, "slides": schema["properties"]["slides"]}
    return schema


VIDEO_PLAN_SCHEMA: dict[str, Any] = _video_schema()


def plan_prompt(lo: int, hi: int, span: str) -> str:
    """동영상 장면 요청 지시문. 슬라이드 계획 지시문에 내레이션·speech 규칙을 더한다."""
    task = f"소스의 핵심을 설명하는 동영상 개요의 장면 {lo}~{hi}개를 만드세요({span} 분량)"
    return (_slide_plan_prompt(task)
            + " 7) 첫 장면은 표지(cover)로 주제를 소개하고, 마지막 장면은 정리합니다. "
              "8) 각 장면에 내레이션(narration, 화면 자막용 원문, 한 장면 300자 이내의 말하는 문장)을 씁니다. notes처럼 장면이나 그림을 소개하거나 발표자에게 이르지 않고 시청자에게 내용을 바로 말합니다. "
              "9) 화면에 보이는 headline·항목·narration에는 숫자와 기호를 소스 원문 그대로 씁니다(예: 1,000,000원, 90일). "
              "소리 내어 읽는 형태(백만 원, 구십 일)는 오직 speech에만 적고, 읽는 형태가 narration과 같으면 speech를 생략합니다. "
              "소스에 없는 사실·숫자를 만들지 마세요.")


def _item_text(item: Mapping[str, Any]) -> str:
    return " ".join(part for part in (str(item.get("title") or "").strip(), str(item.get("text") or "").strip()) if part)


def _compat(scene: dict[str, Any]) -> dict[str, Any]:
    """옛 렌더러용 호환 키: title(=headline), bullets(=항목 글, 최대 4개)."""
    bullets = [t for t in (_item_text(i) or str(i.get("value") or "").strip() for i in scene.get("items") or []) if t]
    return {**scene, "title": scene["headline"], "bullets": bullets[:BULLETS_MAX]}


def _fallback_narration(scene: Mapping[str, Any]) -> str:
    parts = [str(scene["headline"]), *(_item_text(i) for i in scene.get("items") or [])]
    return text_field(" ".join(p for p in parts if p), NARRATION_MAX)


def _raw_rows(data: Mapping[str, Any], max_scenes: int) -> list[Any]:
    raw = data.get("scenes") if isinstance(data.get("scenes"), list) else data.get("slides")
    return list(raw)[:max_scenes] if isinstance(raw, list) else []


def _paired_rows(raw: list[Any], kept: list[dict[str, Any]]) -> list[Mapping[str, Any]]:
    """validate_v2가 뺐거나 나눈 장이 있어도 맞도록, 남은 장을 headline으로 원래 행에 앞에서부터 짝짓는다."""
    shaped = P._shaped(raw, [])
    pool = [(raw[number - 1], P._unescaped(raw[number - 1])) for number, _ in shaped]
    heads = [(text_field(slide["headline"], HEADLINE_MAX)) for _, slide in shaped]
    if heads and not heads[0] and kept and kept[0]["visual"] == "cover":
        heads[0] = kept[0]["headline"]  # 빈 표지 제목은 validate_v2가 채운다
    used: set[int] = set()
    rows: list[Mapping[str, Any]] = []
    for scene in kept:
        found: Mapping[str, Any] = {}
        for i, head in enumerate(heads):
            if i not in used and head == scene["headline"]:
                used.add(i)
                found = pool[i][1] if isinstance(pool[i][1], Mapping) else {}
                break
        rows.append(found)
    return rows


def validate_video_plan(data: Mapping[str, Any], pack: ContextPack, *,
                        max_scenes: int, words: Words = list) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """(body, warnings, used_refs). body = {title, scenes:[슬라이드 계획 키 + narration·speech + 호환 키]}. 장면 2개 미만이면 실패.
    words는 긴 제목·번호뿐인 이름표를 고치는 함수(`with_short_words`)다. 내레이션 짝을 지은 뒤, 도식이 넘치는지 재기 전에 부른다."""
    raw = _raw_rows(data, max_scenes)
    body, warnings, used = validate_v2({"title": data.get("title"), "slides": raw}, pack, min_slides=2, max_slides=max_scenes)
    w = Warnings()
    w.items.extend(warnings)
    rows = _paired_rows(raw, body["slides"])
    said = "\n".join(p.text for p in pack.passages)
    body["slides"] = P.keep_whole(words(body["slides"]), **FIT)  # 넘치는 도식은 cards로(장면 수·원문 유지, 유료 호출 없음)
    scenes: list[dict[str, Any]] = []
    for index, (slide, row) in enumerate(zip(body["slides"], rows)):
        shown, read = paired_without_rules(row.get("narration"), row.get("speech"), said)
        narration = text_field(shown, NARRATION_MAX)
        if not narration:
            narration = _fallback_narration(slide)
            w.add("NARRATION_FALLBACK", f"scenes[{index}]")
        check_anchors(narration, slide["refs"], pack, w, f"scenes[{index}].narration")
        scene = {**slide, "narration": narration}
        speech = text_field(read, NARRATION_MAX)
        if speech != narration and reads_same(narration, speech):
            scene["speech"] = speech
        scenes.append(_compat(scene))
    if len(scenes) < 2:
        raise StudioError("STUDIO_VALIDATION_FAILED", 502)
    result: dict[str, Any] = {"title": body["title"], "scenes": scenes}
    ensure_size(result)
    return result, w.items, used


def scenes_from_confirmed(confirmed: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """사람이 확정한 장면 목록(title·bullets·narration_summary)을 장면으로. 첫 장면 cover, 글머리가 있으면 cards, 없으면 text."""
    if not confirmed.get("scenes"):
        raise StudioError("STUDIO_VALIDATION_FAILED", 502)
    warnings: list[dict[str, Any]] = []
    scenes: list[dict[str, Any]] = []
    for index, item in enumerate(confirmed["scenes"]):
        headline = str(item["title"])
        bullets = [str(b) for b in item.get("bullets", []) if str(b).strip()]
        if index == 0:
            visual, items = "cover", []
        elif len(bullets) >= CARDS_MIN:  # 슬라이드 cards 한도: 항목 2~4개, 글 80자
            visual = "cards"
            items = [{"title": "", "text": text_field(b, CARDS_TEXT_MAX), "value": None} for b in bullets[:CARDS_MAX]]  # _label이 title 없으면 text를 쓴다
        elif bullets:  # 글머리 1개는 text(항목 1개, 글 200자)
            visual, items = "text", [{"title": "", "text": text_field(bullets[0], TEXT_TEXT_MAX), "value": None}]
        else:
            visual, items = "text", []
        scene: dict[str, Any] = {"visual": visual, "headline": headline, "items": items, "table": None, "chart": None,
                                 "notes": "", "refs": []}
        narration = text_field(str(item.get("narration_summary") or ""), NARRATION_MAX)
        if not narration:
            narration = text_field(" ".join([headline, *bullets]), NARRATION_MAX)
            warnings.append({"code": "NARRATION_FALLBACK", "path": f"scenes[{index}]"})
        scene["narration"] = narration
        scenes.append({**scene, "title": headline, "bullets": bullets[:BULLETS_MAX]})
    body: dict[str, Any] = {"title": str(confirmed.get("title") or scenes[0]["headline"]), "scenes": scenes}
    ensure_size(body)
    return body, warnings, []


def scenes_from_slides(slides_body: Mapping[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """슬라이드 v2 본문의 각 장을 장면으로. narration = 그 장 notes(비면 headline+항목 글, NARRATION_FALLBACK). LLM을 부르지 않는다."""
    if not slides_body.get("slides"):
        raise StudioError("STUDIO_VALIDATION_FAILED", 502)
    warnings: list[dict[str, Any]] = []
    scenes: list[dict[str, Any]] = []
    used: list[str] = []
    for index, slide in enumerate(slides_body.get("slides") or []):
        scene = dict(slide)
        notes = scene.get("notes")
        narration, truncated = clip_at_sentence(notes, NARRATION_MAX) if isinstance(notes, str) else ("", False)
        if truncated:
            warnings.append({"code": "NARRATION_TRUNCATED", "path": f"scenes[{index}]"})
        if not narration:
            narration = _fallback_narration(scene)
            warnings.append({"code": "NARRATION_FALLBACK", "path": f"scenes[{index}]"})
        scene["narration"] = narration
        used += [str(r) for r in scene.get("refs") or []]
        scenes.append(_compat(scene))
    body: dict[str, Any] = {"title": str(slides_body.get("title") or scenes[0]["headline"]), "scenes": scenes}
    ensure_size(body)
    return body, warnings, list(dict.fromkeys(used))
