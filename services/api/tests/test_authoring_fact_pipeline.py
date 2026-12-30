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


class FactLlm(Llm):
    """사실은 요구서 한 문장에서 나온다. fail: 이 스키마는 답하지 못한다. stop_after: 소목차를 이만큼 쓴 뒤 멈춘다."""

    def __init__(self, fail=(), stop_after=None):
        super().__init__()
        self.fail, self.stop_after = fail, stop_after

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
            own = [{"kind": "fact", "text": SAID, "facts": ["F1"]}] if self.names().count(name) == 1 else []
            data = {"paragraphs": [{"sentences": [*own, {"kind": "plan", "text": PLAN, "facts": []}]}], "open_items": [], "terms": []}
        elif name == "authoring_meaning_check":
            rows = json.loads(prompt.user.split("[확인할 문장]\n")[1])
            data = {"results": [{"no": row["no"], "quotes": [SAID], "missing": "", "verdict": "supported"} for row in rows]}
        else:
            data = {}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")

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
    stopped, store = run(session, FactLlm(stop_after=1))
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
