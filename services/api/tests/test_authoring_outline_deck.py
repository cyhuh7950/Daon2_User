"""WO-N12 작업 8: 목차 PPT 세션의 덱 조립(장수 고정)·장표 점검 위치."""
from __future__ import annotations

import copy
import io
from types import SimpleNamespace

from pptx import Presentation

from daon2_user_api.authoring import pipeline as pipeline_module
from daon2_user_api.authoring.outline import NO_EXCLUDES, outline_signature, plan_from_outline
from daon2_user_api.authoring.outline_pages import allocate, fixed_pages, outline_units
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.slide_plan import render_checked, slide_shape
from daon2_user_api.authoring.storyline import assemble_deck
from daon2_user_api.studio_context_builder import ContextPack
from test_authoring_outline_docx import REGISTRY, Reader, ctx
from test_authoring_storyline import ppt_session


def outline_of(chapters: int, leaves_per_chapter: int = 1) -> list[dict]:
    rows, key = [], 1
    for chapter in range(chapters):
        rows.append({"key": f"o{key}", "level": 1, "title": f"제{chapter + 1}부 사업 수행 방안", "pages": None, "source": "file"})
        key += 1
        for leaf in range(leaves_per_chapter):
            rows.append({"key": f"o{key}", "level": 2, "title": f"세부 방안 {chapter + 1}-{leaf + 1}", "pages": None, "source": "file"})
            key += 1
    return rows


def fake_slide(tag: str, visual: str = "cards") -> dict:
    return slide_shape({"visual": visual, "headline": f"{tag} 결론으로 업무 공백을 없앱니다",
                        "items": [{"title": "가", "text": "보안 대책"}, {"title": "나", "text": "운영 대책"}], "refs": ["S1"]})


def filled(units: list[dict]) -> list[dict]:
    """단위마다 target_slides만큼 다 쓴 장표 행을 채운다."""
    for number, unit in enumerate(units):
        rows = []
        for no in range(1, int(unit["target_slides"]) + 1):
            slide = fake_slide(f"{number}-{no}")
            rows.append({"slide_no": no, "headline": slide["headline"], "type": "cards", "purpose": "", "needs": "", "status": "done",
                         "slide": slide, "flags": []})
        unit.update({"slides": rows, "status": "done"})
    return units


def deck_session(outline: list[dict], *, target: int | None = None, excludes=NO_EXCLUDES) -> dict:
    session = ppt_session(outline)
    alloc, actual = allocate(outline, fmt="pptx", target=target, scores={}, excludes=excludes)
    session.update({"outline_alloc": alloc, "target_pages": actual, "units": filled(outline_units(outline, alloc, fmt="pptx")),
                    "outline_meta": {**session["outline_meta"], "excludes": dict(excludes), "requirements_for": outline_signature(outline)},
                    "plan": {"sections": plan_from_outline(outline), "assumptions": []}})
    return session


class Llm:
    def __init__(self):
        self.prompts = []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if prompt.schema_name == "authoring_slide_shorten":
            return SimpleNamespace(data={"items": []}, provider_code="F", model_id="f", connection_short_code="F")
        return SimpleNamespace(data={}, provider_code="F", model_id="f", connection_short_code="F")


def pipeline(llm=None) -> AuthoringPipeline:
    return AuthoringPipeline(REGISTRY, Reader(), llm or Llm(), None, lambda *_: {})


def compose(session: dict, llm=None):
    template = REGISTRY.get("rfp_response_proposal")
    document = {"title": template.draft_title, "sections": []}
    return pipeline(llm)._compose_outline_deck(ctx(), session, template, document, ContextPack((), False, 0), [], ())


# ---------------------------------------------------------------- 조립


def test_assemble_deck_order_cover_agenda_dividers_leaves():
    outline = outline_of(3, 2)
    session = deck_session(outline, target=20)
    slides, locations = assemble_deck(outline, session["units"], title="문서 제목", business="관제 고도화 사업")
    visuals = [slide["visual"] for slide in slides]
    assert visuals[:3] == ["cover", "agenda", "section"]
    assert slides[0]["headline"] == "관제 고도화 사업"
    assert [item["text"] for item in slides[1]["items"]] == ["Ⅰ. 제1부 사업 수행 방안", "Ⅱ. 제2부 사업 수행 방안", "Ⅲ. 제3부 사업 수행 방안"]
    sections = [index for index, visual in enumerate(visuals) if visual == "section"]
    assert len(sections) == 3 and [slides[i]["headline"] for i in sections] == [row["title"] for row in outline if row["level"] == 1]
    assert locations[:3] == ["표지", "목차", "Ⅰ"]
    leaf_count = session["units"][0]["target_slides"]
    assert locations[3] == f"Ⅰ-1 · 1/{leaf_count}"
    assert slides[3] == session["units"][0]["slides"][0]["slide"]
    assert [locations[i] for i in sections] == ["Ⅰ", "Ⅱ", "Ⅲ"]
    assert not any(slide.get("continued") or "(계속)" in slide["headline"] for slide in slides)
    no_name, _ = assemble_deck(outline, session["units"], title="문서 제목", business="")
    assert no_name[0]["headline"] == "문서 제목"
    # 1단계가 3개 미만이면 2단계 제목까지 8개 안에서, 그래도 3개 미만이면 text
    small = outline_of(1, 2)
    slides, _ = assemble_deck(small, filled(outline_units(small, {"o2": 1, "o3": 1}, fmt="pptx")), title="t", business="b")
    assert slides[1]["visual"] == "agenda" and len(slides[1]["items"]) == 3
    tiny = outline_of(1, 1)
    slides, _ = assemble_deck(tiny, filled(outline_units(tiny, {"o2": 1}, fmt="pptx")), title="t", business="b")
    assert slides[1]["visual"] == "text" and len(slides[1]["items"]) == 1


def test_deck_length_equals_target_when_counted():
    outline = outline_of(3, 2)
    session = deck_session(outline, target=20)
    assert sum(session["outline_alloc"].values()) == 15
    slides, locations = assemble_deck(outline, session["units"], title="t", business="b")
    assert len(slides) == len(locations) == 20 == 1 + 1 + 3 + 15


def test_excluded_cover_toc_not_counted():
    outline = outline_of(3, 2)
    excludes = {"cover": True, "toc": True, "divider": False}
    session = deck_session(outline, target=20, excludes=excludes)
    assert sum(session["outline_alloc"].values()) == 17
    slides, _ = assemble_deck(outline, session["units"], title="t", business="b")
    assert len(slides) == 22 == 1 + 1 + 3 + 17  # 제외된 표지·목차도 그린다
    fitted, checks, warnings = compose(session)
    assert len(fitted) == 22 and "SLIDE_COUNT_MISMATCH" not in warnings


def test_agenda_spans_two_slides_and_count_matches():
    outline = outline_of(9)
    session = deck_session(outline)
    slides, locations = assemble_deck(outline, session["units"], title="t", business="b")
    agendas = [slide for slide in slides if slide["visual"] == "agenda"]
    assert len(agendas) == 2 and locations[1:3] == ["목차", "목차"]
    assert sum(len(slide["items"]) for slide in agendas) == 9 and all(3 <= len(slide["items"]) <= 8 for slide in agendas)
    fixed = fixed_pages(outline, "pptx", NO_EXCLUDES)
    assert fixed == {"cover": 1, "toc": 2, "divider": 9}
    assert len(slides) == sum(fixed.values()) + sum(session["outline_alloc"].values())
    fitted, _, warnings = compose(session)
    assert len(fitted) == len(slides) and "SLIDE_COUNT_MISMATCH" not in warnings
    broken = copy.deepcopy(session)
    broken["units"][0]["slides"].pop()  # 잎 장표가 배정 장수보다 적다
    _, _, warnings = compose(broken)
    assert "SLIDE_COUNT_MISMATCH" in warnings


# ---------------------------------------------------------------- 넘침·점검 위치


def overflowing_table() -> dict:
    rows = [[f"{r}행 {c}열 " + "긴 설명 문장이 계속 이어집니다 " * 3 for c in range(5)] for r in range(14)]
    return slide_shape({"visual": "table", "headline": "열네 가지 과업을 한 표로 관리합니다", "items": [],
                        "table": {"columns": ["가", "나", "다", "라", "마"], "rows": rows}, "refs": ["S1"]})


def test_outline_fit_never_splits_and_marks_slide_overflow():
    outline = outline_of(1, 1)
    session = deck_session(outline, target=6)
    unit = session["units"][0]
    unit["slides"][1]["slide"] = overflowing_table()
    before, _ = assemble_deck(outline, session["units"], title="t", business="b")
    fitted, checks, _ = compose(session)
    assert len(fitted) == len(before) == 6
    assert not any(slide.get("continued") for slide in fitted)
    items = next(check for check in checks if check["id"] == "slide_check")["items"]
    overflow = [item for item in items if item["slide"] == 5]
    assert overflow and all(item["code"] == "slide_overflow" for item in overflow)
    assert not any(item["code"] == "overflow" for item in items)
    assert overflow[0]["location"] == "Ⅰ-1 · 2/3"


def test_slide_check_items_have_outline_location():
    outline = outline_of(3, 2)
    session = deck_session(outline, target=20)
    session["units"][2]["slides"][0]["flags"] = ["slide_overflow"]  # 작성 때 글자 예산을 넘어 줄인 장표
    session["units"][2]["slides"][0]["status"] = "flagged"
    session["units"][2]["status"] = "flagged"
    template = REGISTRY.get("rfp_response_proposal")
    result = pipeline()._finish_units(ctx(), session, template, ContextPack((), False, 0), ("", "", ""))
    document = result.content["document"]
    assert len(document["slides"]) == 20 and document["outline"][0] == {"key": "o1", "level": 1, "title": outline[0]["title"]}
    check = next(check for check in document["checks"] if check["id"] == "slide_check")
    assert check["items"] and all(item.get("location") for item in check["items"])
    marked = [item for item in check["items"] if item["code"] == "slide_overflow" and item["location"].startswith("Ⅱ-1 ·")]
    count = session["units"][2]["target_slides"]
    assert [item["location"] for item in marked] == [f"Ⅱ-1 · 1/{count}"]
    _, locations = assemble_deck(outline, session["units"], title="t", business="b")
    assert locations[marked[0]["slide"] - 1] == marked[0]["location"]


def test_old_pptx_session_uses_compose_slides(monkeypatch):
    calls = []

    def old(self, *args, **kwargs):
        calls.append("old")
        return [fake_slide("예전")], [], []

    def new(self, *args, **kwargs):
        calls.append("new")
        return None, [], []

    monkeypatch.setattr(AuthoringPipeline, "_compose_slides", old)
    monkeypatch.setattr(AuthoringPipeline, "_compose_outline_deck", new)
    template = REGISTRY.get("rfp_response_proposal")
    session = deck_session(outline_of(2))
    session.pop("outline_meta")
    result = pipeline()._finish_units(ctx(), session, template, ContextPack((), False, 0), ("", "", ""))
    assert calls == ["old"] and result.content["document"]["slides"] == [fake_slide("예전")]
    calls.clear()
    result = pipeline()._finish_units(ctx(), deck_session(outline_of(2)), template, ContextPack((), False, 0), ("", "", ""))
    assert calls == ["new"] and "slides" not in result.content["document"]
    assert pipeline_module.SLIDE_COMPOSE_WARNING in result.content["analysis_warnings"]


def test_outline_deck_renders_120_slides():
    outline = outline_of(3, 5)
    session = deck_session(outline, target=120)
    fitted, checks, warnings = compose(session)
    assert len(fitted) == 120 and "SLIDE_COUNT_MISMATCH" not in warnings
    result, _ = render_checked(None, fitted, banned_texts=[], title="t", closing_note="")
    assert len(Presentation(io.BytesIO(result.content)).slides) == 120
