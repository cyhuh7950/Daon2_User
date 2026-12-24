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


def test_reduced_and_overflowing_slide_counts_in_both_and_cut_is_a_problem():
    outline = outline_of(1, 1)
    session = deck_session(outline, target=6)
    slides = session["units"][0]["slides"]
    slides[1]["slide"] = overflowing_table()
    slides[1]["flags"] = ["slide_shortened"]
    slides[0]["flags"] = ["slide_cut"]
    _, checks, _ = compose(session)
    check = next(c for c in checks if c["id"] == "slide_check")
    codes = {item["code"] for item in check["items"] if item["slide"] == 5}
    assert {"slide_overflow", "slide_shortened"} <= codes and check["summary"]["shortened"] == 1
    assert [i["location"] for i in check["items"] if i["code"] == "slide_cut"] == ["Ⅰ-1 · 1/3"]
    assert check["summary"]["issues"] == len(check["items"]) - 1


def test_slide_check_items_have_outline_location():
    outline = outline_of(3, 2)
    session = deck_session(outline, target=20)
    session["units"][2]["slides"][0]["flags"] = ["slide_shortened"]  # 작성 때 글자 예산을 넘어 줄인 장표
    session["units"][3]["slides"][0]["flags"] = ["slide_overflow"]  # 배포 전 리비전의 같은 행 표시(옛 이름)
    session["units"][3]["slides"][0]["status"] = "flagged"
    session["units"][3]["status"] = "flagged"
    session["units"][2]["slides"][0]["status"] = "flagged"
    session["units"][2]["status"] = "flagged"
    template = REGISTRY.get("rfp_response_proposal")
    result = pipeline()._finish_units(ctx(), session, template, ContextPack((), False, 0), ("", "", ""))
    document = result.content["document"]
    assert len(document["slides"]) == 20 and document["outline"][0] == {"key": "o1", "level": 1, "title": outline[0]["title"]}
    check = next(check for check in document["checks"] if check["id"] == "slide_check")
    assert check["items"] and all(item.get("location") for item in check["items"])
    # 작성 때 줄인 장표는 참고 코드 slide_shortened(렌더 뒤 남은 넘침 slide_overflow와 다름)
    marked = [item for item in check["items"] if item["code"] == "slide_shortened"]
    count = session["units"][2]["target_slides"]
    assert [item["location"] for item in marked] == [f"Ⅱ-1 · 1/{count}", f"Ⅱ-2 · 1/{session['units'][3]['target_slides']}"]
    assert not any(item["code"] == "slide_overflow" and item["location"].startswith(("Ⅱ-1 · 1/", "Ⅱ-2 · 1/")) for item in check["items"])
    _, locations = assemble_deck(outline, session["units"], title="t", business="b")
    assert locations[marked[0]["slide"] - 1] == marked[0]["location"]
    # 요약: 문제 수(issues)는 남은 넘침 등 실제 문제만, 작성 때 줄인 장표는 shortened로 따로
    shortened = len(marked)
    assert check["summary"]["shortened"] == shortened
    assert check["summary"]["issues"] == len(check["items"]) - shortened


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


# ---------------------------------------------------------------- 큰 덱의 리비전 크기(최종 검토 I3)

LIMIT = int(1.6 * 1024 * 1024)  # 리비전 상한 2 MiB에 여유를 둔 단언 상한


def heavy_slide(number: int, refs: list[str]) -> dict:
    return slide_shape({"visual": "cards", "headline": f"결론 {number}호 방안이 업무 공백을 없앱니다",
                        "items": [{"title": f"핵심 항목 {k}", "text": "운영 안정성과 보안 대책을 함께 갖춘 전환 방안을 적용합니다"} for k in range(4)],
                        "refs": refs, "notes": "발표자는 이 장표에서 전환 절차와 보안 대책의 연결을 설명하고 근거 자료의 수치를 짚어 줍니다. " * 2})


def knowledge_rows(count: int, start: int = 1) -> list[dict]:
    return [{"ref": f"K{start + i}", "connector_id": "c", "document_id": "d", "version_id": "v", "block_id": f"b{start + i}", "page": 1,
             "project_id": None, "work_package_id": None, "heading": "수행 사례", "text": ("과거 수행 사례 근거 본문 " * 80)[:1200],
             "resource_uri": "", "tool": "search_document_evidence"} for i in range(count)]


def written_300() -> tuple[dict, AuthoringPipeline]:
    """잎 30개·300장 덱을 장표 묶음 저장(_save_slides) 경로로 쌓는다. 근거 지식 200건(+ 인용 안 한 60건)·요구사항 300건."""
    outline = outline_of(6, 5)
    session = deck_session(outline, target=300)
    session["requirements"] = [{"id": f"R{i + 1}", "text": f"요구사항 {i + 1}: 관제 시스템의 가용성과 보안 요건을 충족하는 운영 방안을 제시할 것",
                                "mandatory": i % 2 == 0} for i in range(300)]
    session["knowledge"] = []
    knowledge = knowledge_rows(200)
    p = pipeline()
    number = 0
    for unit in session["units"]:
        rows = []
        for no in range(1, int(unit["target_slides"]) + 1):
            number += 1
            slide = heavy_slide(number, [f"K{number % 200 + 1}", f"K{(number * 7) % 200 + 1}"])
            rows.append({"slide_no": no, "headline": slide["headline"], "type": "cards", "purpose": "전환 절차가 업무 공백 없이 이어짐을 설득",
                         "needs": "RFP 전환 요구·과거 수행 사례 수치", "status": "done", "slide": slide, "flags": []})
        extra = knowledge_rows(2, start=1000 + number)  # 묶음마다 찾았지만 인용하지 않은 근거
        knowledge = knowledge + extra
        session = p._save_slides(ctx(), session, unit["key"], rows, [], knowledge, None)
    return session, p


def test_300_slide_revision_stays_under_size_limit():
    from daon2_user_api.studio_v2_postgres import canonical

    session, p = written_300()
    assert sum(int(unit["target_slides"]) for unit in session["units"]) == 292
    assert all(unit["paragraphs"] == [] and not unit.get("storyline") for unit in session["units"])  # 장표 내용은 slides에만
    assert len(canonical(session)) < LIMIT  # 작성 중 체크포인트
    refs = {f"K{n % 200 + 1}" for n in range(1, 293)} | {f"K{(n * 7) % 200 + 1}" for n in range(1, 293)}
    assert {row["ref"] for row in session["knowledge"]} == refs  # 인용하지 않은 근거는 남기지 않는다
    template = REGISTRY.get("rfp_response_proposal")
    result = p._finish_units(ctx(), session, template, ContextPack((), False, 0), ("", "", ""))
    content = result.content
    assert len(canonical(content)) < LIMIT  # 완료 리비전(덱·점검 포함)
    from daon2_user_api.studio_v2_postgres import MAX_REVISION_BYTES
    assert pipeline_module.MAX_REVISION_BYTES == MAX_REVISION_BYTES  # 작성 단계의 상한 판정이 저장소와 같다
    assert pipeline_module._revision_bytes(content) == len(canonical(content))
    document = content["document"]
    assert len(document["slides"]) == 300 and "SLIDE_COUNT_MISMATCH" not in (content.get("analysis_warnings") or [])
    integrity = next(check for check in document["checks"] if check["id"] == "evidence_integrity")
    assert integrity["summary"]["verified"] == 0 and integrity["summary"]["content_unverified"] + integrity["summary"]["numbers_only"] > 1000 and integrity["summary"]["unverified"] == 0  # 근거 무결성은 장표에서 만든 문단으로
    assert {row["ref_id"] for row in result.evidence} == refs  # 근거 기록도 장표 refs로
    # 저장한 문서의 섹션 문단은 비우고, 읽을 때(내보내기·화면) 장표에서 만든다
    assert all(section["paragraphs"] == [] for section in document["sections"])
    from daon2_user_api.authoring.export import document_of
    from daon2_user_api.authoring.service import _view
    from daon2_user_api.authoring.storyline import slide_paragraphs
    expected = slide_paragraphs(session["units"][0]["slides"])
    assert document_of({"revision": {"content": content}})["sections"][0]["paragraphs"] == expected
    assert _view(content, 9, "completed")["document"]["sections"][0]["paragraphs"] == expected


def test_template_path_assembles_exact_count_without_split(monkeypatch):
    """Task 8 권고: 학습 틀(pattern_deck)로 목차 덱을 그려도 장수가 정확하고 "(계속)" 나누기가 없다."""
    from daon2_user_api.authoring.template_maker import make_template
    from test_pptx_patterns import pattern_deck

    made = make_template(pattern_deck(), "pptx")
    monkeypatch.setattr(pipeline_module, "load_template", lambda *args, **kwargs: made)
    outline = outline_of(3, 2)
    session = deck_session(outline, target=20)
    session["template_choice"] = {"origin": "saved", "format": "pptx", "template_id": "dt-1"}
    fitted, checks, warnings = compose(session)
    assert len(fitted) == 20 and "SLIDE_COUNT_MISMATCH" not in warnings
    assert not any(slide.get("continued") or "(계속)" in str(slide.get("headline")) for slide in fitted)
    assert any(check["id"] == "template_cleanup" for check in checks)  # 틀 경로로 그렸다(고정 테마면 정리 점검이 없다)
