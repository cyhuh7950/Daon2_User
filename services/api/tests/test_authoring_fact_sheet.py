"""제안서 사실 목록(WO-N16): 원문 문장마다 사실을 만들고, 출처·역할을 붙이고, 소목차 하나에 배정한다."""
import json
from types import SimpleNamespace

import pytest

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
        return reply({"facts": [{"id": one, "section": row["key"]} for row in self.assign(body)["sections"] for one in row["facts"]]})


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


def test_user_input_becomes_a_goal_and_instructions():
    said = {"가격": [fact("instruction", "가격은 미결로 둔다.")]}
    facts = made(Model({**GOOD, **said}), inputs={"purpose": "검색 개선을 위한 제안서를 작성해 주세요. 가격은 미결로 둔다. 짧게 써 주세요."})
    assert [(f["kind"], f["text"]) for f in facts if f["role"] == "input"] == [
        ("background", "이 제안의 목적은 검색 개선이다."), ("instruction", "가격은 미결로 둔다."), ("instruction", "짧게 써 주세요.")]
    sheet = assign_facts(ctx(), Model(assign=lambda body: {"sections": []}), UNITS, facts)
    assert not {f["id"] for f in facts if f["kind"] == "instruction"} & set(sheet["assigned"]["a"] + sheet["assigned"]["b"])


def test_when_the_model_cannot_answer_there_is_no_sheet():
    assert made(Model(StudioError)) is None


UNITS = [{"key": "a", "outline_key": "o1", "title": "사업 범위", "section_title": "개요", "purpose": ""},
         {"key": "b", "outline_key": "o2", "title": "추진 일정", "section_title": "계획", "purpose": ""}]


def test_every_fact_goes_to_one_section_and_missed_ones_are_counted():
    facts = made(Model(GOOD))
    model = Model(assign=lambda body: {"sections": [{"key": "a", "facts": ["F1", "F3", "F99"]}, {"key": "b", "facts": ["F1", "F2"]}]})
    sheet = assign_facts(ctx(), model, UNITS, facts)
    assert sheet["assigned"]["a"][:2] == ["F1", "F3"]
    assert sheet["missed"] == ["F4"]  # 모델이 빠뜨린 것
    given = sheet["assigned"]["a"] + sheet["assigned"]["b"]
    assert sorted(given) == ["F1", "F2", "F3", "F4"]
    assert set(sheet["support"]["b"]) == {"F1", "F2", "F3", "F4"} - set(sheet["assigned"]["b"])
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


def test_a_grouping_sentence_is_dropped_even_when_the_model_does_not_link_it():
    rows = [{"id": "REQ-1", "text": "search by title", "mandatory": True}, {"id": "REQ-2", "text": "search by author", "mandatory": True}]
    grouped = {"Mandatory": [fact("requirement", "필수 범위는 제목 검색과 저자 검색이다.")], "Extra": [fact("requirement", "제목 검색과 색인을 제공한다.")]}
    source = "Mandatory scope: search by title and author.\nExtra: search by title and rebuild index."
    facts = build_facts(ctx(), Model(grouped), [("rfp", [passage("S1", source)])], requirements=rows)
    assert [f["requirement_id"] for f in facts] == ["REQ-1", "REQ-2", None] and "색인" in facts[2]["text"]


def test_steps_stay_together_in_one_section():
    steps = [{"id": f"F{n}", "kind": "schedule", "text": f"{n}단계는 일을 한다.", "quote": "q", "ref": "S2", "role": "reference", "mandatory": False, "requirement_id": None} for n in (1, 2, 3)]
    model = Model(assign=lambda body: {"sections": [{"key": "a", "facts": ["F1"]}, {"key": "b", "facts": ["F2", "F3"]}]})
    assert assign_facts(ctx(), model, UNITS, steps)["assigned"] == {"a": [], "b": ["F1", "F2", "F3"]}


def test_facts_already_written_stay_where_they_were():
    facts = made(Model(GOOD))
    before = {"facts": facts, "assigned": {"a": ["F1"], "b": []}}
    model = Model(assign=lambda body: {"sections": [{"key": "b", "facts": [row["id"] for row in body["facts"]]}]})
    sheet = assign_facts(ctx(), model, UNITS, facts, before=before, written={"a"})
    assert sheet["assigned"] == {"a": ["F1"], "b": ["F2", "F3", "F4"]}


def test_a_skipped_sentence_is_asked_again_before_the_original_is_kept():
    model = Model({**GOOD, "eight": None})
    real = model.generate

    def generate(context, prompt, cancel_check=None):
        if sum(p.schema_name == "authoring_facts" for p in model.prompts) == 2:
            model.facts = GOOD
        return real(context, prompt)
    model.generate = generate
    assert made(model)[1]["text"] == "8주 안에 최종 인계를 마친다."


def test_stages_the_sentence_does_not_mention_are_not_added():
    wrong = {"weekly": [fact("method", "1단계에서 주간 시연을 한다.")], "Phase": [fact("schedule", "두 단계로 진행한다.")]}
    facts = build_facts(ctx(), Model(wrong), [("rfp", [passage("S2", OLD + "\nPhase one: review data.")])])
    assert [f["text"] for f in facts] == ["Example plan: weekly demonstrations and document decisions.", "Phase one: review data."]


def test_step_words_without_a_number_and_request_endings_are_fine():
    rows = [{"id": "REQ-1", "text": "inventory review, pilot, and final handover", "mandatory": True}, {"id": "REQ-2", "text": "search by title", "mandatory": True}]
    said = {"inventory": [fact("requirement", "재고 검토, 시범 운영, 최종 인계 단계로 진행한다.")], "title": [fact("requirement", "제목으로 검색할 것.")]}
    assert [f["text"] for f in build_facts(ctx(), Model(said), [], requirements=rows)] == ["재고 검토, 시범 운영, 최종 인계 단계로 진행한다.", "제목으로 검색한다."]


def test_a_fact_talks_about_the_work_not_about_the_document():
    facts = build_facts(ctx(), Model({"weekly": [fact("method", "참고 제안서는 주간 시연을 다룬다.")]}), [("reference", [passage("S2", OLD)])])
    assert "참고 제안서" not in facts[0]["text"]


def test_a_left_over_foreign_word_is_named_when_asking_again():
    model = Model({"weekly": [fact("role", "Delivery owner를 둔다.")]})
    build_facts(ctx(), model, [("reference", [passage("S2", OLD)])])
    again = [json.loads(p.user.split("[자료]\n")[1])["sentences"][0] for p in model.prompts if p.schema_name == "authoring_facts"][1]
    assert "Delivery" in again["before"]["why"]


def test_the_list_of_chapters_is_not_a_fact_and_a_cut_ending_is_refused():
    facts = build_facts(ctx(), Model({"weekly": [fact("deliverable", "제안서에는 접근 방식, 납기 계획의 항목을 포함한다.")]}), [("reference", [passage("S2", OLD)])])
    assert facts == []
    cut = build_facts(ctx(), Model({"weekly": [fact("method", "주간 시연을 진행한.")]}), [("rfp", [passage("S2", OLD)])])
    assert cut[0]["text"] == OLD


def test_a_section_without_its_own_fact_gets_the_fact_that_answers_it():
    class Answers(Model):
        def generate(self, context, prompt, cancel_check=None):
            if prompt.schema_name == "authoring_fact_answers":
                return reply({"rows": [{"section": "b", "facts": ["F2", "F9"]}, {"section": "a", "facts": ["F1"]}]})
            return super().generate(context, prompt, cancel_check)

    facts = made(Model(GOOD))
    sheet = assign_facts(ctx(), Answers(assign=lambda body: {"sections": [{"key": "a", "facts": [row["id"] for row in body["facts"]]}]}), UNITS, facts)
    assert sheet["answers"]["b"] == ["F2"] and sheet["assigned"]["b"] == []


def test_a_reference_line_that_stays_untranslated_is_left_out():
    assert build_facts(ctx(), Model({}), [("reference", [passage("S2", OLD)])]) == []
    assert [f["text"] for f in build_facts(ctx(), Model({}), [("rfp", [passage("S1", OLD)])])] == [OLD]


def test_a_section_whose_facts_do_not_answer_its_title_also_gets_the_one_that_does():
    class Answers(Model):
        def generate(self, context, prompt, cancel_check=None):
            if prompt.schema_name == "authoring_fact_answers":
                return reply({"rows": [{"section": "a", "facts": ["F2"]}, {"section": "b", "facts": ["F2"]}]})
            return super().generate(context, prompt, cancel_check)

    facts = made(Model(GOOD))
    sheet = assign_facts(ctx(), Answers(assign=lambda body: {"sections": [{"key": "a", "facts": ["F1"]}, {"key": "b", "facts": [row["id"] for row in body["facts"] if row["id"] != "F1"]}]}), UNITS, facts)
    assert sheet["assigned"]["a"] == ["F1", "F2"] and sheet["assigned"]["b"].count("F2") == 1
    assert sheet["answers"] == {"a": ["F2"], "b": ["F2"]}


def test_the_proposal_as_the_doer_is_dropped_from_a_fact():
    facts = build_facts(ctx(), Model({"weekly": [fact("method", "제안서는 주간 시연을 진행한다.")]}), [("rfp", [passage("S2", OLD)])])
    assert facts[0]["text"] == "주간 시연을 진행한다."


def test_a_section_named_by_its_title_is_understood():
    class Titles(Model):
        def generate(self, context, prompt, cancel_check=None):
            if prompt.schema_name == "authoring_fact_answers":
                return reply({"rows": [{"section": UNITS[1]["title"], "facts": ["F2"]}, {"section": "없는 제목", "facts": ["F1"]}]})
            return super().generate(context, prompt, cancel_check)

    facts = made(Model(GOOD))
    sheet = assign_facts(ctx(), Titles(assign=lambda body: {"sections": [{"key": UNITS[0]["title"], "facts": [row["id"] for row in body["facts"]]}]}), UNITS, facts)
    assert sheet["answers"] == {"b": ["F2"]} and sheet["missed"] == [] and len(sheet["assigned"]["a"]) == len(facts)


def test_a_step_number_lost_in_translation_is_put_back():
    source = "Phase one: review existing data; phase two: implement search and CSV export."
    rows = [fact("schedule", "1단계는 기존 자료를 검토한다."), fact("method", "검색과 CSV 내보내기를 구현한다.")]
    facts = build_facts(ctx(), Model({"Phase one": rows}), [("reference", [passage("S2", source)])])
    assert [f["text"] for f in facts] == ["1단계는 기존 자료를 검토한다.", "2단계는 검색과 CSV 내보내기를 구현한다."]
    single = build_facts(ctx(), Model({"Phase one": rows[:1]}), [("reference", [passage("S2", source)])])
    assert [f["text"] for f in single] == ["1단계는 기존 자료를 검토한다."]


def _row(number, text, role, **more):
    return {"id": f"F{number}", "kind": "requirement", "text": text, "quote": text, "ref": "S1", "role": role, "mandatory": role == "rfp", "requirement_id": None, **more}


def test_the_frame_of_the_old_proposal_does_not_compete_with_the_rfp():
    """RFP의 단계 옆에 참고 제안서의 「3단계 구조를 유지한다」를 쓰면 원문 조건과 어긋난다. RFP가 없으면 그대로 쓴다."""
    frame = _row(2, "3단계 구조를 유지한다.", "reference")
    everything = lambda body: {"sections": [{"key": "a", "facts": [row["id"] for row in body["facts"]]}]}  # noqa: E731
    with_rfp = assign_facts(ctx(), Model(assign=everything), UNITS, [_row(1, "검토, 시범, 검증, 인계를 진행한다.", "rfp"), frame])
    assert "F2" not in [one for ids in with_rfp["assigned"].values() for one in ids] and with_rfp["missed"] == []
    alone = assign_facts(ctx(), Model(assign=everything), UNITS, [frame])
    assert alone["assigned"]["a"] == ["F2"]


def test_a_background_section_is_answered_by_the_purpose_the_user_gave():
    units = [{**UNITS[0], "title": "사업 배경"}, UNITS[1]]
    goal = _row(2, "이 제안의 목적은 검색 개선이다.", "input", kind="background")
    sheet = assign_facts(ctx(), Model(assign=lambda body: {"sections": [{"key": "b", "facts": [row["id"] for row in body["facts"]]}]}), units, [_row(1, "제목으로 검색한다.", "reference"), goal])
    assert sheet["answers"]["a"] == ["F2"]


def test_a_step_is_not_named_twice():
    source = "Phase one: review existing data; phase two: implement search and CSV export."
    rows = [fact("schedule", "첫 단계에서 기존 자료를 검토한다."), fact("method", "둘째 단계에서는 검색과 CSV 내보내기를 구현한다.")]
    facts = build_facts(ctx(), Model({"Phase one": rows}), [("reference", [passage("S2", source)])])
    assert [f["text"] for f in facts] == ["1단계는 기존 자료를 검토한다.", "2단계는 검색과 CSV 내보내기를 구현한다."]


def test_an_export_is_told_in_plain_korean():
    facts = build_facts(ctx(), Model({"Export": [fact("requirement", "목록 CSV를 내보내기 한다.")]}), [("rfp", [passage("S1", "Export the catalogue CSV.")])])
    assert facts[0]["text"] == "목록 CSV를 내보낸다."


def test_the_steps_of_the_old_proposal_become_work_under_the_steps_of_the_rfp():
    """RFP의 네 단계와 참고 제안서의 「1·2·3단계」가 나란히 놓이면 단계가 둘이 된다. 하는 일은 남기고 이름표만 뗀다."""
    everything = lambda body: {"sections": [{"key": "a", "facts": [row["id"] for row in body["facts"]]}]}  # noqa: E731
    old = _row(2, "1단계에서는 기존 자료를 검토한다.", "reference")
    texts = lambda rows: [row["text"] for row in assign_facts(ctx(), Model(assign=everything), UNITS, rows)["facts"]]  # noqa: E731
    assert texts([_row(1, "재고 검토, 시범 운영, 검증, 최종 인수인계를 진행한다.", "rfp"), old])[1] == "기존 자료를 검토한다."
    assert texts([_row(1, "제목으로 검색한다.", "rfp"), old])[1] == old["text"] and texts([old]) == [old["text"]]


def test_a_fact_about_the_reference_keeps_its_beginning():
    """「참고 제안서가 다루는 작업은」에서 조사를 남기고 지우면 「가 다루는 작업은」이 된다(실제 결과)."""
    from daon2_user_api.authoring.fact_sheet import _usable
    assert _usable("참고 제안서가 다루는 작업은 목록 검색이다.", "Proposed work: catalogue search.") == "다루는 작업은 목록 검색이다."
    assert _usable("참고 제안서의 작업은 목록 검색이다.", "Proposed work: catalogue search.") == "작업은 목록 검색이다."
    assert _usable("참고 제안서: 목록을 검색한다.", "Proposed work: catalogue search.") == "목록을 검색한다."


def test_a_step_count_inside_a_name_is_kept():
    from daon2_user_api.authoring.fact_sheet import _LABEL, _TWICE_NAMED, is_frame

    assert _LABEL.sub("", "2단계 인증을 적용한다.") == "2단계 인증을 적용한다." and _LABEL.sub("", "2단계는 검색을 만든다.") == _LABEL.sub("", "2단계: 검색을 만든다.") == "검색을 만든다."
    assert _TWICE_NAMED.sub("", "두 단계 승인을 거친다.") == "두 단계 승인을 거친다." and _TWICE_NAMED.sub("", "두 번째 단계에서 승인한다.") == "승인한다."
    assert not is_frame({"role": "reference", "text": "장애 대응은 3단계로 구성한다.", "quote": ""})
    assert is_frame({"role": "reference", "text": "사업은 3단계로 구성한다.", "quote": "사업은 3단계로 나눈다"})


@pytest.mark.parametrize("text, frame", [
    ("장애 대응 체계는 3단계로 구성한다.", False), ("보안 점검 계획은 3단계로 구성한다.", False), ("권한을 3단계 체계로 나눈다.", False), ("로그인 화면에 2단계 구성의 인증을 둔다.", False),
    ("3단계 구조를 유지한다.", True), ("사업 수행 체계는 3단계로 구성한다.", True), ("전체 사업은 3단계 구조로 진행한다.", True), ("세 단계 구조와 주요 단계표, 인수 점검표를 유지한다.", True), ("제안 작업은 3단계 구조, 일정표, 인수 점검표를 유지한다.", True), ("장애 대응을 세 단계 체계로 나눈다.", False), ("검토, 시범, 인계의 3단계 구조를 유지한다.", True)])
def test_only_the_shape_of_the_whole_proposal_is_a_frame(text, frame):
    from daon2_user_api.authoring.fact_sheet import is_frame

    assert is_frame({"role": "reference", "text": text, "quote": text.replace("세 단계", "3단계")}) is frame


@pytest.mark.parametrize("section", [["a"], {"key": "a"}, 3, None])
def test_an_assignment_of_the_wrong_shape_does_not_stop_the_work(section):
    fact = _row(1, "제목으로 검색한다.", "rfp")
    made = assign_facts(ctx(), Model(assign=lambda body: {"sections": [{"key": section, "facts": ["F1"]}]}), UNITS, [fact])
    assert made["missed"] == ["F1"]


@pytest.mark.parametrize("text, frame", [
    ("품질을 위해 3단계 구조를 유지한다.", True), ("고객 요구에 맞춰 3단계 구조로 진행한다.", True), ("위험을 줄이기 위해 사업을 3단계 구조로 진행한다.", True),
    ("일관성을 위해 전체 사업을 3단계로 구성한다.", True), ("사업 기간에 3단계 구조를 유지한다.", True), ("사업 추진 절차는 3단계로 구성한다.", True), ("보안을 위해 권한을 3단계 체계로 나눈다.", False)])
def test_a_reason_before_the_frame_does_not_hide_it(text, frame):
    from daon2_user_api.authoring.fact_sheet import is_frame

    assert is_frame({"role": "reference", "text": text, "quote": text}) is frame
