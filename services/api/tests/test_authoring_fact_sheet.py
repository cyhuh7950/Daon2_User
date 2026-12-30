"""제안서 사실 목록(WO-N16): 원문 문장마다 사실을 만들고, 출처·역할을 붙이고, 소목차 하나에 배정한다."""
import json
from types import SimpleNamespace

from daon2_user_api.authoring.fact_sheet import assign_facts, build_facts, facts_of
from daon2_user_api.studio_context_builder import Passage
from daon2_user_api.studio_workspace import StudioError
from test_authoring_outline_deck import ctx

RFP = "Goal: digitize 240 catalogue records for a library.\nDelivery: final handover in eight weeks.\nSynthetic fixture only."
OLD = "Example plan: weekly demonstrations and document decisions."


def passage(ref, text):
    return Passage(ref, "sv", "s", "f.pdf", None, "page", "1", None, text)


def reply(data):
    return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="F", connection_short_code="F")


class Model:
    """schema 이름 → 답을 만드는 함수(문장 목록을 받는다)."""

    def __init__(self, facts=None, assign=None, wrong=()):
        self.facts, self.assign, self.wrong, self.prompts = facts or {}, assign, set(wrong), []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        body = json.loads(prompt.user.split("[자료]\n")[1])
        if prompt.schema_name == "authoring_facts":
            if self.facts is StudioError:
                raise StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503)
            return reply({"rows": [{"no": row["no"], "facts": found} for row in body["sentences"]
                                   if (found := next((v for k, v in self.facts.items() if k in row["text"]), None)) is not None]})
        if prompt.schema_name == "authoring_fact_check":
            return reply({"wrong": [{"no": row["no"], "why": "기간"} for row in body["rows"] if self.wrong & set(row["facts"])]})
        return reply(self.assign(body))


def fact(kind, text, **more):
    return {"kind": kind, "text": text, **more}


GOOD = {"240": [fact("requirement", "가상 도서관의 카탈로그 기록 240건을 전산화한다.")],
        "eight": [fact("schedule", "8주 안에 최종 인계를 마친다.")],
        "Synthetic": [fact("notice", "합성 자료다.")],
        "weekly": [fact("method", "주간 시연을 한다."), fact("method", "결정 사항을 문서로 남긴다.")]}


def made(model, *, requirements=(), inputs=None):
    return build_facts(ctx(), model, [("rfp", [passage("S1", RFP)]), ("reference", [passage("S2", OLD)])], requirements=requirements, inputs=inputs or {})


def test_each_fact_keeps_its_source_role_and_original_sentence():
    facts = made(Model(GOOD))
    assert [(f["id"], f["role"], f["ref"], f["kind"]) for f in facts] == [
        ("F1", "rfp", "S1", "requirement"), ("F2", "rfp", "S1", "schedule"), ("F3", "reference", "S2", "method"), ("F4", "reference", "S2", "method")]
    assert facts[0]["quote"].startswith("Goal: digitize 240")
    assert "합성" not in json.dumps(facts, ensure_ascii=False)


def test_a_sentence_the_model_skips_or_changes_stays_as_the_original():
    facts = made(Model({**GOOD, "240": [fact("requirement", "카탈로그 기록 250건을 전산화한다.")], "eight": None}))
    assert facts[0]["text"] == "Goal: digitize 240 catalogue records for a library."
    assert facts[1]["text"] == "Delivery: final handover in eight weeks."


def test_a_translation_the_second_look_rejects_is_replaced_by_the_original():
    model = Model(GOOD, wrong=["8주 안에 최종 인계를 마친다."])
    facts = made(model)
    assert facts[1]["text"] == "Delivery: final handover in eight weeks."
    again = [json.loads(p.user.split("[자료]\n")[1])["sentences"] for p in model.prompts if p.schema_name == "authoring_facts"][1]
    assert [row["before"] for row in again] == [{"facts": ["8주 안에 최종 인계를 마친다."], "why": "기간"}]  # 걸린 문장만 이유와 함께 다시 묻는다


def test_confirmed_requirements_stay_required_and_are_not_doubled():
    rows = [{"id": "REQ-001", "text": "digitize 240 catalogue records for a library.", "mandatory": True, "refs": []}]
    model = Model({**GOOD, "240": [fact("requirement", "가상 도서관의 카탈로그 기록 240건을 전산화한다.")],
                   "Goal": [fact("requirement", "가상 도서관의 카탈로그 기록 240건을 전산화한다.", same_as=["REQ-001"])]})
    facts = made(model, requirements=rows)
    named = [f for f in facts if "240" in f["text"]]
    assert len(named) == 1 and named[0]["requirement_id"] == "REQ-001" and named[0]["mandatory"] and named[0]["ref"] == "S1"


def test_a_sentence_that_only_groups_confirmed_requirements_is_not_a_new_fact():
    rows = [{"id": "REQ-1", "text": "제목으로 검색한다.", "mandatory": True}, {"id": "REQ-2", "text": "저자로 검색한다.", "mandatory": True}]
    grouped = {"scope": [fact("requirement", "필수 범위는 제목 검색과 저자 검색이다.", same_as=["REQ-1", "REQ-2"])]}
    facts = build_facts(ctx(), Model(grouped), [("rfp", [passage("S1", "Mandatory scope: search by title and author.")])], requirements=rows)
    assert [(f["requirement_id"], f["ref"]) for f in facts] == [("REQ-1", "S1"), ("REQ-2", "S1")]


def test_user_input_is_a_fact_without_asking_the_model():
    facts = made(Model(GOOD), inputs={"purpose": "검색을 개선한다. 가격은 미결로 둔다."})
    assert [(f["role"], f["text"]) for f in facts if f["role"] == "input"] == [("input", "검색을 개선한다."), ("input", "가격은 미결로 둔다.")]


def test_when_the_model_cannot_answer_there_is_no_sheet():
    assert made(Model(StudioError)) is None


UNITS = [{"key": "a", "outline_key": "o1", "title": "사업 범위", "section_title": "개요", "purpose": ""},
         {"key": "b", "outline_key": "o2", "title": "추진 일정", "section_title": "계획", "purpose": ""}]


def test_every_fact_goes_to_one_section_and_missed_ones_are_counted():
    facts = made(Model(GOOD))
    model = Model(assign=lambda body: {"sections": [{"key": "a", "facts": ["F1", "F3", "F99"]}, {"key": "b", "facts": ["F1", "F2"], "support": ["F1"]}]})
    sheet = assign_facts(ctx(), model, UNITS, facts)
    assert sheet["assigned"]["a"][:2] == ["F1", "F3"]
    assert sheet["missed"] == ["F4"]  # 모델이 빠뜨린 것
    given = sheet["assigned"]["a"] + sheet["assigned"]["b"]
    assert sorted(given) == ["F1", "F2", "F3", "F4"]
    assert sheet["support"]["b"] == ["F1"]
    assert [f["id"] for f in facts_of(sheet, "b")] == sheet["assigned"]["b"]


def test_a_requirement_follows_the_outline_link():
    facts = [{**made(Model(GOOD))[0], "requirement_id": "REQ-001", "mandatory": True}]
    model = Model(assign=lambda body: {"sections": [{"key": "a", "facts": ["F1"]}]})
    sheet = assign_facts(ctx(), model, [{**UNITS[0]}, {**UNITS[1], "requirement_ids": ["REQ-001"]}], facts)
    assert sheet["assigned"] == {"a": [], "b": ["F1"]} and sheet["missed"] == []


def test_assignment_still_happens_when_the_model_fails():
    def fail(body):
        raise StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503)
    sheet = assign_facts(ctx(), Model(assign=fail), UNITS, made(Model(GOOD)))
    assert sorted(sheet["assigned"]["a"] + sheet["assigned"]["b"]) == ["F1", "F2", "F3", "F4"] and len(sheet["missed"]) == 4
