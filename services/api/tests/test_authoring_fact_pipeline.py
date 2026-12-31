"""WO-N16 연결: 제안서 워드의 목차 세션만 사실 목록으로 쓰고, 저장한 목록을 이어 쓰고, 모델이 답하지 못하면 앞선 방식으로 쓴다."""
import copy
import json
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.checks import evidence_integrity
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.studio_workspace import StudioError
from test_authoring_outline_docx import OUTLINE, REGISTRY, Llm, Reader, Store, ctx, outline_session

SAID = "보안 대책과 시스템 구성 방안을 제시한다."
PLAN = "담당자를 정해 매주 점검할 것을 제안한다."
PLANS = [PLAN, "회의록은 이틀 안에 돌려 볼 것을 제안한다."]


class FactLlm(Llm):
    """사실은 요구서 한 문장에서 나온다. fail: 이 스키마는 답하지 못한다. stop_after: 소목차를 이만큼 쓴 뒤 멈춘다."""

    def __init__(self, fail=(), stop_after=None):
        super().__init__()
        self.fail, self.stop_after, self.written = fail, stop_after, 0

    def generate(self, context, prompt, cancel_check=None):
        name = prompt.schema_name
        if name in self.fail:
            self.prompts.append(prompt)
            raise StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503)
        if not name.startswith(("authoring_fact", "authoring_meaning")):
            return super().generate(context, prompt, cancel_check)
        if name == "authoring_fact_unit" and self.stop_after is not None and self.names().count(name) >= self.stop_after:
            raise KeyboardInterrupt
        self.prompts.append(prompt)
        if name == "authoring_facts":
            rows = json.loads(prompt.user.split("[자료]\n")[1])["sentences"]
            data = {"rows": [{"no": row["no"], "facts": [{"kind": "requirement", "text": SAID}]} for row in rows]}
        elif name == "authoring_fact_assign":
            body = json.loads(prompt.user.split("[자료]\n")[1])
            data = {"facts": [{"id": fact["id"], "section": body["sections"][0]["key"]} for fact in body["facts"]]}
        elif name == "authoring_fact_unit":
            data = {"units": [self.unit(at + 1) for at in range(prompt.user.count("[맡은 것]"))]}
            data = data if len(data["units"]) > 1 else data["units"][0]
        elif name == "authoring_meaning_check":
            rows = json.loads(prompt.user.split("[확인할 문장]\n")[1])
            data = {"results": [{"no": row["no"], "quotes": [SAID], "missing": "", "verdict": "supported"} for row in rows]}
        else:
            data = {}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")

    def unit(self, section):
        self.written += 1
        own = [{"kind": "fact", "text": SAID, "facts": ["F1"]}] if self.written == 1 else []
        return {"section": section, "paragraphs": [{"sentences": [*own, {"kind": "plan", "text": PLANS[(self.written - 1) % len(PLANS)], "facts": []}]}], "open_items": [], "terms": []}

    def names(self):
        return [prompt.schema_name for prompt in self.prompts]


def run(session, llm):
    store = Store(session)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    try:
        return pipeline.generate_units(ctx(), store.session).content, store
    except KeyboardInterrupt:
        return None, store


def test_a_proposal_outline_is_written_from_the_fact_sheet():
    _, session = outline_session(OUTLINE[:3])
    llm = FactLlm()
    content, _ = run(session, llm)
    assert content["state"] == "completed" and "authoring_unit" not in llm.names()
    first = content["document"]["sections"][0]["paragraphs"][0]
    assert first["refs"] == ["S1"] and [row["kind"] for row in first["sentences"]] == ["fact", "plan"]
    assert content["fact_sheet"]["facts"][0]["ref"] == "S1"


def test_a_stopped_session_continues_with_the_saved_sheet():
    _, session = outline_session(OUTLINE[:3])
    stopped, store = run(session, FactLlm(stop_after=0))
    assert stopped is None and store.session["fact_sheet"]
    llm = FactLlm()
    content, _ = run(store.session, llm)
    assert content["state"] == "completed" and "authoring_facts" not in llm.names()


@pytest.mark.parametrize("fail", ["authoring_facts", "authoring_fact_unit"])
def test_when_the_model_fails_the_earlier_way_is_used(fail):
    _, session = outline_session(OUTLINE[:3])
    llm = FactLlm(fail=(fail,))
    content, _ = run(session, llm)
    assert content["state"] == "completed" and "authoring_unit" in llm.names()


@pytest.mark.parametrize("change", [{"output_formats": ["docx", "pptx"]}, {"outline_meta": None}])
def test_other_sessions_keep_the_earlier_way(change):
    _, session = outline_session(OUTLINE[:3])
    session = {**copy.deepcopy(session), **change}
    pipeline = AuthoringPipeline(REGISTRY, Reader(), FactLlm(), None, lambda *_: {})
    assert pipeline._prepare_facts(ctx(), session, REGISTRY.get("rfp_response_proposal"), None, [], 0) is session


def test_terms_and_half_written_sessions_keep_the_earlier_way():
    template, session = outline_session(OUTLINE[:3])
    pipeline = AuthoringPipeline(REGISTRY, Reader(), FactLlm(), None, lambda *_: {})
    terms = SimpleNamespace(style="terms")
    assert pipeline._prepare_facts(ctx(), session, terms, None, [], 0) is session
    session["units"][0]["status"] = "done"
    assert pipeline._prepare_facts(ctx(), session, template, None, [], 0) is session


def test_a_paragraph_of_proposals_is_counted_apart():
    rows = [{"text": SAID, "refs": ["S1"], "sentences": [{"kind": "fact"}]}, {"text": PLAN, "refs": ["S1"], "sentences": [{"kind": "plan"}]}, {"text": "근거 없는 문단이다.", "refs": []}]
    assert evidence_integrity([{"key": "a", "title": "a", "paragraphs": rows}], {"S1"})["summary"] == {"verified": 1, "unverified": 1, "proposed": 1}


def test_sections_written_together_are_all_saved_before_a_pause():
    """묶어 쓴 소목차는 멈추기 전에 모두 저장한다. 이어서 쓸 때 같은 것을 다시 쓰지 않는다."""
    _, session = outline_session(OUTLINE[:3])
    store = Store(session)
    llm = FactLlm()
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    saved, merge = [], store.merge

    def pausing(*args):
        content = merge(*args)
        if any(unit["status"] == "done" for unit in content["units"]):
            content["pause_requested"] = True
            store.session["pause_requested"] = True
            saved.append(sum(unit["status"] == "done" for unit in content["units"]))
        return content

    pipeline._checkpoint = pausing
    content = pipeline.generate_units(ctx(), store.session).content
    assert content["state"] == "paused" and saved[-1] == len(session["units"]) == 2
    assert llm.names().count("authoring_fact_unit") == 2  # 한 쪽짜리 소목차는 저마다 한 묶음이고, 두 번째도 처음에 함께 썼다


def test_each_call_is_recorded_by_purpose_and_a_second_run_adds_to_it():
    _, session = outline_session(OUTLINE[:3])
    llm = FactLlm()
    content, _ = run(session, llm)
    assert {name: row["calls"] for name, row in content["call_stats"].items() if row["calls"]} == {name: llm.names().count(name) for name in set(llm.names())}
    again, _ = run({**session, "call_stats": content["call_stats"]}, FactLlm())
    assert again["call_stats"]["authoring_fact_unit"]["calls"] == 2 * content["call_stats"]["authoring_fact_unit"]["calls"]


def test_a_short_chapter_is_not_sent_for_a_layout_that_would_be_thrown_away():
    _, session = outline_session(OUTLINE[:3])
    llm = FactLlm()
    content, _ = run(session, llm)
    assert content["state"] == "completed" and not any("docx" in name for name in llm.names())


def test_the_same_material_is_analysed_once():
    _, session = outline_session(OUTLINE[:3])
    llm, store = FactLlm(), Store(session)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    row = {"ref": "K1", "page": 1, "text": "점검 결과를 표로 남긴다.", "heading": "", "connector_id": "c", "document_id": "d", "version_id": "v", "block_id": "b"}

    def gather(_ctx, _unit, knowledge):
        if not any(one["ref"] == "K1" for one in knowledge):
            knowledge.append(copy.deepcopy(row))
        return [row]

    pipeline._gather_unit = gather
    pipeline.generate_units(ctx(), store.session)
    assert sum("점검 결과를 표로" in p.user for p in llm.prompts if p.schema_name == "authoring_facts") == 1


def test_designed_methods_reach_the_document_and_a_failed_design_stops_nothing():
    text = "보안 대책마다 점검할 항목을 표로 만들어 하나씩 대조할 것을 제안한다."

    class Designing(FactLlm):
        def generate(self, context, prompt, cancel_check=None):
            made = super().generate(context, prompt, cancel_check)
            if prompt.schema_name == "authoring_fact_design":
                key = json.loads(prompt.user.split("[자료]\n")[1])["sections"][0]["key"]
                made.data["works"] = [{"fact": "F1", "methods": [{"section": key, "text": text}]}]
            return made

    _, session = outline_session(OUTLINE[:3])
    session["units"][1]["title"] = "수행 방법"
    llm = Designing()
    content, _ = run(session, llm)
    assert content["state"] == "completed" and text in str(content["document"]["sections"]) and llm.names().count("authoring_fact_design") == 1
    content, _ = run(outline_session(OUTLINE[:3])[1], FactLlm(fail=("authoring_fact_design",)))
    assert content["state"] == "completed" and content["fact_sheet"]["methods"] == []
