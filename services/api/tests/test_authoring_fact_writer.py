"""제안서 소목차 작성(WO-N16): 문장마다 사실·제안을 나누고, 사실은 근거와 대조하고, 배정한 사실은 빠지지 않는다."""
import json
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.fact_writer import FactTask, groups_of, settle_plan, write_facts, write_units
from daon2_user_api.studio_workspace import StudioError
from test_authoring_outline_deck import ctx


def fact(number, text, role="rfp", **more):
    return {"id": f"F{number}", "kind": "requirement", "text": text, "quote": text, "ref": {"rfp": "S1", "reference": "S2"}.get(role), "role": role, "mandatory": role == "rfp",
            "requirement_id": None, **more}


SCAN, SEARCH, WEEKLY = fact(1, "카탈로그 기록 240건을 전산화한다."), fact(2, "제목으로 검색한다."), fact(3, "주간 시연을 진행한다.", "reference")


def line(text, *facts, kind="fact"):
    return {"kind": kind, "text": text, "facts": list(facts)}


class Model:
    open_items = ()
    extra = ()  # 분량이 모자랄 때 더할 문장
    loose = False  # 참이면 사실이 본문에 있는지 묻는 물음에 늘 있다고 답한다
    """drafts: 쓰기 답(부를 때마다 하나씩). wrong: 문장 조각 → 근거에 없는 부분. gone: 본문에 없다고 할 사실 글 조각."""

    def __init__(self, *drafts, wrong=None, gone=(), repair=None, premises=None):
        self.premises = premises or {}
        self.drafts, self.wrong, self.gone, self.repair, self.prompts = list(drafts), wrong or {}, gone, repair, []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if prompt.schema_name == "authoring_fact_unit":
            draft = self.drafts.pop(0)
            if isinstance(draft, Exception):
                raise draft
            data = {"paragraphs": [{"sentences": rows} for rows in draft], "open_items": list(self.open_items), "summary": "요약", "terms": []}
        elif prompt.schema_name == "authoring_meaning_check":
            rows, out = json.loads(prompt.user.split("[확인할 문장]\n")[1]), []
            for row in rows:
                missing = next((v for k, v in self.wrong.items() if k in row["text"]), "")
                said = prompt.user.split(f'<source id="{row["refs"][0]}">\n')[1].split("\n</source>")[0]
                missing = missing or ("빠짐" if "본문" in row["refs"] and row["text"][:-1] not in said and not self.loose else "")
                missing = missing or next(("빠짐" for part in self.gone if part in row["text"] and "본문" in row["refs"]), "")
                source = prompt.user.split(f'<source id="{row["refs"][0]}">\n')[1].split("\n</source>")[0]
                out.append({"no": row["no"], "quotes": [source], "missing": missing, "verdict": "partial" if missing else "supported"})
            data = {"results": out}
        elif prompt.schema_name == "authoring_fact_premise":
            rows = json.loads(prompt.user.split("[제안 문장]\n")[1])
            data = {"results": [{"no": row["no"], "kind": "problem", "claim": next((v for k, v in self.premises.items() if k in row["text"]), "")} for row in rows]}
        else:
            data = {"sentences": [*(self.repair(json.loads(prompt.user.split("[고칠 문장]\n")[1])) if self.repair else []),
                                  *([{"no": 8999, "parts": list(self.extra)}] if "[더 쓸 소목차]" in prompt.user else [])]}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="F", connection_short_code="F")


def write(model, facts=(SCAN, SEARCH), **more):
    task = FactTask(title="추진 범위", place="사업 개요", purpose="", target_chars=400, facts=list(facts), **more)
    return write_facts(ctx(), model, task)


def texts(result):
    return [s["text"] for p in result["paragraphs"] for s in p["sentences"]]


FULL = [[line("카탈로그 기록 240건을 전산화한다.", "F1"), line("제목으로 검색한다.", "F2")]]


def test_sentences_keep_their_kind_and_the_paragraph_carries_the_source():
    result = write(Model([[*FULL[0], line("전산화한 기록은 표본을 뽑아 다시 확인할 것을 제안한다.", "F1", kind="plan")]]))
    assert result["paragraphs"] == [{"text": "카탈로그 기록 240건을 전산화한다. 제목으로 검색한다. 전산화한 기록은 표본을 뽑아 다시 확인할 것을 제안한다.", "refs": ["S1"],
                                     "sentences": [{"kind": "fact", "text": "카탈로그 기록 240건을 전산화한다.", "facts": ["F1"]}, {"kind": "fact", "text": "제목으로 검색한다.", "facts": ["F2"]},
                                                   {"kind": "plan", "text": "전산화한 기록은 표본을 뽑아 다시 확인할 것을 제안한다.", "facts": ["F1"]}]}]
    assert result["open_items"] == []


def test_a_sentence_with_something_the_source_does_not_say_is_rewritten():
    model = Model([[line("전문 사서 팀이 카탈로그 기록 240건을 전산화한다.", "F1"), line("제목으로 검색한다.", "F2")]], wrong={"전문 사서": "전문 사서 팀이"},
                  repair=lambda rows: [{"no": row["no"], "parts": [line("카탈로그 기록 240건을 전산화한다.", "F1")]} for row in rows])
    result = write(model)
    assert texts(result) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]
    asked = json.loads(next(p for p in model.prompts if p.schema_name == "authoring_fact_repair").user.split("[고칠 문장]\n")[1])
    assert len(asked) == 1 and "전문 사서 팀이" in asked[0]["why"]


def test_a_sentence_that_stays_wrong_is_replaced_by_the_checked_fact():
    model = Model([[line("전문 사서 팀이 카탈로그 기록 240건을 전산화한다.", "F1"), line("제목으로 검색한다.", "F2")]], wrong={"전문 사서": "전문 사서 팀이"})
    assert texts(write(model)) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


@pytest.mark.parametrize("text", ["카탈로그 기록 250건을 전산화한다.", "카탈로그 기록 240건을 3일 안에 전산화한다."])
def test_a_number_the_fact_does_not_have_never_stays(text):
    assert texts(write(Model([[line(text, "F1"), line("제목으로 검색한다.", "F2")]]))) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_only_the_rfp_can_be_named_as_the_source_of_a_demand():
    result = write(Model([[line("제안요청서는 주간 시연을 요구한다.", "F3")]]), facts=[WEEKLY])
    assert texts(result) == ["주간 시연을 진행한다."]
    model = Model([[line("제안요청서는 카탈로그 기록 240건의 전산화를 요구한다.", "F1")]])
    model.loose = True
    kept = write(model, facts=[SCAN])
    assert texts(kept) == ["제안요청서는 카탈로그 기록 240건의 전산화를 요구한다."]


def test_facts_from_different_sources_are_not_joined_in_one_sentence():
    model = Model([[line("카탈로그 기록 240건을 전산화하고 주간 시연을 진행한다.", "F1", "F3")]])
    assert texts(write(model, facts=[SCAN, WEEKLY])) == ["카탈로그 기록 240건을 전산화한다.", "주간 시연을 진행한다."]


def test_an_assigned_fact_left_out_is_put_back():
    assert "제목으로 검색한다." in texts(write(Model([[line("카탈로그 기록 240건을 전산화한다.", "F1")]])))


def test_a_requirement_said_only_in_part_is_put_back_whole():
    """「240건」만 말하고 전산화를 빠뜨린 문장은 필수 요구를 반영한 것이 아니다."""
    model = Model([[line("작업 대상은 카탈로그 기록 240건이다.", "F1"), line("제목으로 검색한다.", "F2")]], gone=["전산화한다"])
    assert texts(write(model)) == ["작업 대상은 카탈로그 기록 240건이다.", "카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_a_new_plan_must_read_as_a_proposal():
    model = Model([[*FULL[0], line("검토팀이 매일 결과를 확인하는 방식이다.", kind="plan")]],
                  repair=lambda rows: [{"no": rows[0]["no"], "parts": [line("검토팀이 결과를 확인할 것을 제안한다.", kind="plan")]}])
    assert texts(write(model))[-1] == "검토팀이 결과를 확인할 것을 제안한다."
    dropped = write(Model([[*FULL[0], line("검토팀이 매일 결과를 확인하는 방식이다.", kind="plan")]]))
    assert texts(dropped) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]
    assert dropped["open_items"] == []


def test_a_plan_does_not_bring_new_numbers():
    result = write(Model([[*FULL[0], line("표본 50건을 다시 확인할 것을 제안한다.", kind="plan")]]))
    assert "50" not in " ".join(texts(result))


def test_a_sentence_already_written_in_an_earlier_section_is_not_repeated():
    said = "카탈로그 기록을 검토한 뒤 검색 기능과 내보내기 기능을 차례로 구현하고 표본으로 인수를 확인할 것을 제안한다."
    result = write(Model([[*FULL[0], line(said, kind="plan")]]), written=[said])
    assert said not in texts(result) and result["open_items"] == []


def test_a_section_without_facts_is_open_instead_of_invented():
    result = write(Model([[]]), facts=[])
    assert result["paragraphs"] == [] and result["open_items"] == ["추진 범위: 확인된 자료가 없습니다."]


def test_a_failed_call_returns_nothing_so_the_old_way_is_used():
    assert write(Model(StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503), StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503))) is None


def test_a_plan_does_not_assume_a_problem_nobody_stated():
    plan = "처리 지연을 줄이도록 색인을 고칠 것을 제안한다."
    model = Model([[*FULL[0], line(plan, kind="plan")]], premises={"처리 지연": "처리 지연"},
                  repair=lambda rows: [{"no": rows[0]["no"], "parts": [line("색인을 고칠 것을 제안한다.", kind="plan")]}])
    assert texts(write(model))[-1] == "색인을 고칠 것을 제안한다."


def test_the_body_does_not_talk_about_its_sources():
    result = write(Model([[line("참고 제안서는 주간 시연을 진행한다.", "F3")]]), facts=[WEEKLY])
    assert texts(result) == ["주간 시연을 진행한다."]


def test_left_out_facts_are_first_asked_for_as_one_sentence():
    both = "카탈로그 기록 240건을 전산화하고 제목으로 검색한다."
    model = Model([[line("작업 범위를 정할 것을 제안한다.", kind="plan")]], repair=lambda rows: [{"no": 9999, "parts": [line(both, "F1", "F2")]}])
    model.loose = True
    assert texts(write(model)) == ["작업 범위를 정할 것을 제안한다.", both]


def test_a_section_without_facts_is_not_padded_with_plans():
    plans = [line(f"{name} 확인할 것을 제안한다.", kind="plan") for name in ("범위를", "화면을", "자료를", "절차를", "양식을")]
    assert len(texts(write(Model([plans]), facts=[]))) == 3


def test_an_open_item_is_listed_once_in_the_document():
    model = Model(FULL)
    real = model.generate

    def generate(context, prompt, cancel_check=None):
        made = real(context, prompt)
        if prompt.schema_name == "authoring_fact_unit":
            made.data["open_items"] = ["사업비 금액", "교육 인원"]
        return made
    model.generate = generate
    assert write(model, opened=["사업비 금액"])["open_items"] == ["교육 인원"]


def test_a_sentence_mostly_about_something_else_is_not_backed_by_the_fact():
    """확인 모델이 통과시켜도, 댄 사실에 없는 말이 대부분이면 남기지 않는다."""
    result = write(Model([[line("데이터베이스는 허구 자료로만 구성하고 개인 데이터와 상업적 약속은 포함하지 않는다.", "F2")]]), facts=[SEARCH])
    assert texts(result) == ["제목으로 검색한다."]


def test_a_plan_does_not_promise_an_effect():
    result = write(Model([[*FULL[0], line("검색 절차를 정리해 찾는 시간을 줄일 것을 제안한다.", kind="plan")]]))
    assert texts(result) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


@pytest.mark.parametrize("text", ["제안요청서는 제목으로 검색한다.", "제목으로 검색疒한다."])
def test_a_wrong_subject_or_broken_letter_is_replaced(text):
    assert texts(write(Model([[line(text, "F2")]]), facts=[SEARCH])) == ["제목으로 검색한다."]


def test_a_plan_to_write_the_section_is_not_a_plan():
    assert texts(write(Model([[*FULL[0], line("추진 범위를 정리할 것을 제안한다.", kind="plan")]]))) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_the_word_summary_goes_back_to_checked_sentences():
    body = ["카탈로그 기록 240건을 전산화한다.", "검토 책임자를 둘 것을 제안한다."]
    table = {"type": "table", "text": None, "items": None, "table": {"columns": ["구분", "내용"], "rows": [["보안 관제", "전담 인력 상주 운영"]]}}
    plan = {"chapters": [{"chapter_key": "o1", "summary": ["검토 책임자가 품질을 검토한다(S1)."], "refs": [], "blocks": [
        {"type": "callout", "text": "검토 책임자를 두어 운영한다.", "items": None, "table": None}, {"type": "callout", "text": "기록 240건 전산화", "items": None, "table": None}, table]}]}
    short = settle_plan(plan, {"o1": body})["chapters"][0]
    assert short["summary"] == [] and short["blocks"] == []  # 두 문장뿐인 장에 같은 문장을 요약으로 되풀이하지 않는다
    rest = ["제목으로 검색한다.", "저자로 검색한다.", "8주 안에 납품한다.", "주간 시연을 한다."]
    chapter = settle_plan(plan, {"o1": [*body, *rest]})["chapters"][0]
    assert chapter["summary"] == [body[1]] and [row["text"] for row in chapter["blocks"]] == [body[0]]


def test_a_fact_reworded_as_a_plan_is_put_back_only_once():
    model = Model([[line("제목으로 검색할 것을 제안한다.", "F2", kind="plan"), line("카탈로그 기록 240건을 전산화한다.", "F1")]], gone=["제목으로"])
    assert texts(write(model)) == ["제목으로 검색한다.", "카탈로그 기록 240건을 전산화한다."]


def test_a_fact_whose_only_sentence_is_removed_is_put_back():
    """빠짐 확인 때는 본문에 있었지만 그 문장이 근거 확인에서 떨어지면, 사실을 확인된 문장으로 되돌린다."""
    model = Model([[line("모든 이용자가 제목으로 검색한다.", "F2"), line("카탈로그 기록 240건을 전산화한다.", "F1")]], wrong={"모든 이용자": "모든 이용자가"},
                  repair=lambda rows: [{"no": row["no"], "parts": [line("모든 이용자가 늘 제목으로 검색한다.", "F2")]} for row in rows])
    model.loose = True
    assert texts(write(model)) == ["제목으로 검색한다.", "카탈로그 기록 240건을 전산화한다."]


def test_an_empty_section_repeats_the_fact_that_answers_its_title():
    result = write(Model([[line("추진 범위를 정리할 것을 제안한다.", kind="plan")]]), facts=[], answers=[SCAN])
    assert texts(result) == [SCAN["text"]] and result["paragraphs"][0]["refs"] == ["S1"]


def test_a_thin_section_gets_more_plans_that_pass_the_same_checks():
    model = Model(FULL, premises={"지연": "처리 지연"})
    model.extra = [line("담당자를 정해 매주 표본을 대조할 것을 제안한다.", kind="plan"), line("처리 지연을 막도록 순서를 조정할 계획이다.", kind="plan"),
                   line("본문에 일정을 정리할 계획이다.", kind="plan"), line("기록 500건을 더 옮길 계획이다.", kind="plan"), line("늘 검색한다.", "F2")]
    assert texts(write(model)) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다.", "담당자를 정해 매주 표본을 대조할 것을 제안한다."]


def test_a_long_enough_section_is_not_extended():
    model = Model(FULL)
    write_facts(ctx(), model, FactTask(title="추진 범위", place="", purpose="", target_chars=30, facts=[SCAN, SEARCH]))
    assert "authoring_fact_repair" not in [p.schema_name for p in model.prompts]


def test_a_plan_that_restates_a_fact_carries_its_source():
    """모델이 번호를 빠뜨려도, 다른 원문의 사실을 말한 제안 문장 때문에 문단의 출처가 틀리지 않게 한다."""
    result = write(Model([[line("주간 시연을 진행한다.", "F3"), line("제목으로 검색하는 순서를 담당자와 매번 맞출 것을 제안한다.", kind="plan")]]), facts=[WEEKLY], support=[SEARCH])
    assert result["paragraphs"][0]["refs"] == ["S2", "S1"]


def test_a_broken_quote_of_the_rfp_is_replaced():
    assert texts(write(Model([[line("제안요청서에는 제목으로 검색한다.", "F2")]]), facts=[SEARCH])) == ["제목으로 검색한다."]


def test_the_same_fact_in_other_words_is_said_once():
    steps = fact(7, "구성 단계는 목록 검토, 시범 운영, 검증, 최종 인수이다.")
    result = write(Model([[line(steps["text"], "F7"), line("구성 단계는 목록 검토와 시범 운영, 검증, 최종 인수로 이루어진다.", "F7")]]), facts=[steps])
    assert texts(result) == [steps["text"]]


def test_a_fact_carried_as_a_heading_is_not_repeated():
    """앞 문장의 사실을 머리말처럼 다시 붙인 문장은 빼고, 새 사실만 제 문장으로 쓴다."""
    work, first, second = fact(1, "작업 내용은 가상 도서관의 목록 검색과 내보내기이다."), fact(2, "1단계는 기존 자료를 검토한다."), fact(3, "주간 시연을 진행한다.")
    result = write(Model([[line("작업 내용은 가상 도서관의 목록 검색과 내보내기이며 1단계는 기존 자료를 검토한다.", "F1", "F2"),
                           line("작업 내용은 가상 도서관의 목록 검색과 내보내기이며 주간 시연을 진행한다.", "F1", "F3")]]), facts=[work, first, second])
    assert texts(result) == ["작업 내용은 가상 도서관의 목록 검색과 내보내기이며 1단계는 기존 자료를 검토한다.", "주간 시연을 진행한다."]


def test_an_extension_that_says_nothing_new_is_dropped():
    model = Model(FULL)
    model.extra = [line("제목으로 검색하고 카탈로그 기록 240건을 전산화할 계획이다.", kind="plan")]
    assert texts(write(model)) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_the_proposal_is_not_the_one_who_works():
    assert texts(write(Model([[line("제안서는 제목으로 검색한다.", "F2")]]), facts=[SEARCH])) == ["제목으로 검색한다."]


def test_a_field_name_does_not_leak_into_the_open_items():
    model = Model(FULL)
    model.open_items = ["수용 기준을 정리해야 하면 open_items 항목으로 둔다.", "사업비 금액"]
    assert write(model)["open_items"] == ["사업비 금액"]


def test_a_fact_number_is_removed_from_an_open_item():
    model = Model(FULL)
    model.open_items = ["사업비 금액은 미결로 둔다 (F13)"]
    assert write(model)["open_items"] == ["사업비 금액은 미결로 둔다"]


def test_a_section_left_without_sentences_tells_the_fact_that_answers_it():
    model = Model([[line("본문에 핵심 내용을 정리할 계획이다.", kind="plan")]])
    result = write_facts(ctx(), model, FactTask(title="제안 핵심", place="", purpose="", target_chars=10, facts=[], answers=[SEARCH], earlier=["제목으로 검색한다."]))
    assert texts(result) == ["제목으로 검색한다."] and result["open_items"] == []


def test_a_fact_told_without_its_step_is_replaced_by_the_whole_fact():
    step = fact(4, "3단계는 승인 표본을 실행하고 도서관 직원을 교육한다.")
    assert texts(write(Model([[line("승인 표본을 실행하고 도서관 직원을 교육한다.", "F4")]]), facts=[step])) == [step["text"]]


@pytest.mark.parametrize("text", ["표본을 실제 운영 데이터에서 고를 것을 제안한다.", "차별점은 제시하지 않을 계획이다.", "산출물 제목은 미결로 둘 계획이다."])
def test_a_plan_that_brings_real_data_or_only_declines_is_dropped(text):
    assert texts(write(Model([[*FULL[0], line(text, kind="plan")]]))) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다."]


def test_a_plan_that_only_restates_a_fact_of_the_same_section_is_dropped():
    guide = fact(4, "검색 안내서를 만든다.")
    plan, longer = line("검색 안내서를 만들 것을 제안한다.", "F4", kind="plan"), line("검색 안내서에 입력 규칙과 내보내기 순서를 담을 것을 제안한다.", "F4", kind="plan")
    assert texts(write(Model([[plan, line(guide["text"], "F4"), longer]]), facts=[guide])) == [guide["text"], longer["text"]]


def test_a_plan_with_the_same_subject_twice_is_dropped():
    broken = line("검토 책임자가 이 절차를 맡는 방안을 검토 책임자가 맡을 것을 제안한다.", kind="plan")
    fine = line("납품 책임자가 산출물을 넘기고 검토 책임자가 확인할 것을 제안한다.", kind="plan")
    assert texts(write(Model([[*FULL[0], broken, fine]]))) == ["카탈로그 기록 240건을 전산화한다.", "제목으로 검색한다.", fine["text"]]


class Group(Model):
    """units: 묶음 답(소목차 번호 → 문장들). 하나씩 다시 물으면 single을 준다."""

    def __init__(self, units, single=None, **more):
        super().__init__(**more)
        self.units, self.single = units, single

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name != "authoring_fact_unit":
            return super().generate(context, prompt, cancel_check)
        self.prompts.append(prompt)
        rows = lambda lines: {"paragraphs": [{"sentences": lines}], "open_items": [], "terms": []}  # noqa: E731
        data = {"units": [{"section": no, **rows(lines)} for no, lines in self.units.items()]} if "[소목차 2]" in prompt.user else rows(self.single)
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="F", connection_short_code="F")

    def count(self, name):
        return sum(1 for prompt in self.prompts if prompt.schema_name == name)


def two(**more):
    return [FactTask(title="추진 범위", place="", purpose="", target_chars=20, facts=[SCAN], support=[SEARCH], leaf="a", **more),
            FactTask(title="검색 방안", place="", purpose="", target_chars=20, facts=[SEARCH], support=[SCAN], leaf="b", **more)]


def test_neighbouring_sections_are_written_and_checked_together():
    model = Group({1: [line(SCAN["text"], "F1")], 2: [line("검색은 제목으로 한다.", "F2")]})
    first, second = write_units(ctx(), model, two())
    assert (texts(first), texts(second)) == ([SCAN["text"]], ["제목으로 검색한다."]) or texts(second) == ["검색은 제목으로 한다."]
    assert model.count("authoring_fact_unit") == 1 and len(model.prompts) <= 5


def test_a_section_missing_from_the_group_answer_is_asked_alone():
    model = Group({1: [line(SCAN["text"], "F1")]}, single=[line(SEARCH["text"], "F2")])
    assert [texts(result) for result in write_units(ctx(), model, two())] == [[SCAN["text"]], [SEARCH["text"]]] and model.count("authoring_fact_unit") == 2


def test_only_the_wrong_sentence_of_one_section_is_fixed():
    model = Group({1: [line(SCAN["text"], "F1")], 2: [line("모든 이용자가 제목으로 검색한다.", "F2")]}, wrong={"모든 이용자": "모든 이용자가"},
                  repair=lambda rows: [{"no": row["no"], "parts": [line("검색은 제목을 넣어 한다.", "F2")]} for row in rows if "모든" in row["text"]])
    model.loose = True
    assert texts(write_units(ctx(), model, two())[1]) == ["검색은 제목을 넣어 한다."]
    asked = json.loads(next(p for p in model.prompts if p.schema_name == "authoring_fact_repair").user.split("[고칠 문장]\n")[1])
    assert [row["text"] for row in asked] == ["모든 이용자가 제목으로 검색한다."]


def test_a_fact_of_another_section_is_not_told_again():
    plan = "담당자를 정해 매주 표본을 대조할 것을 제안한다."
    model = Group({1: [line(SCAN["text"], "F1"), line(SEARCH["text"], "F2")], 2: [line(SEARCH["text"], "F2"), line(plan, kind="plan")]})
    first, second = write_units(ctx(), model, two())
    assert texts(first) == [SCAN["text"]] and texts(second) == [SEARCH["text"], plan]


def test_a_plan_told_in_one_section_is_dropped_from_the_next():
    plan = line("담당자를 정해 매주 표본을 대조할 것을 제안한다.", kind="plan")
    first, second = write_units(ctx(), Group({1: [line(SCAN["text"], "F1"), plan], 2: [line(SEARCH["text"], "F2"), plan]}), two())
    assert plan["text"] in texts(first) and plan["text"] not in texts(second)


def test_a_plan_against_the_facts_is_dropped():
    model = Model([[line(SCAN["text"], "F1"), line("주제어로만 찾는 화면을 따로 둘 것을 제안한다.", kind="plan")]], premises={"주제어": "주제어로만 찾는"})
    result = write(model, facts=[SCAN], inputs=[fact(9, "가상 자료만 쓴다.", "input")])
    assert texts(result) == [SCAN["text"]] and "가상 자료만 쓴다." in next(p for p in model.prompts if p.schema_name == "authoring_fact_premise").user


@pytest.mark.parametrize("text", ["구체적인 산출물 제목은 미결로 둘 계획이다.", "검토 절차를 제안할 계획이다.", "실제 운영 흐름대로 차례를 맞출 것을 제안한다.", "결과를 확인 확인하고 넘길 것을 제안한다.", "담당자가 같 이 살펴볼 것을 제안한다."])
def test_a_sentence_about_writing_or_a_broken_one_is_dropped(text):
    assert texts(write(Model([[line(SCAN["text"], "F1"), line(text, kind="plan")]]), facts=[SCAN])) == [SCAN["text"]]


def test_groups_stay_within_the_length_a_model_can_write_at_once():
    tasks = [FactTask(title=str(at), place="", purpose="", target_chars=chars, facts=[]) for at, chars in enumerate([500, 500, 500, 500, 2500, 100, 100, 100, 100, 100])]
    assert groups_of(tasks) == [[0, 1, 2], [3], [4], [5, 6, 7, 8], [9]]


def test_a_good_plan_with_a_plain_ending_only_gets_its_ending_changed():
    """내용은 두고 끝말만 코드로 바꾼다. 고치기 호출이 없다."""
    model = Model([[line(SCAN["text"], "F1"), line("담당자가 매주 표본을 대조한다.", kind="plan"), line("어긋난 기록은 따로 모아 다시 확인할 것이다.", kind="plan")]])
    result = write_facts(ctx(), model, FactTask(title="추진 범위", place="", purpose="", target_chars=30, facts=[SCAN]))
    assert texts(result)[1:] == ["담당자가 매주 표본을 대조할 것을 제안한다.", "어긋난 기록은 따로 모아 다시 확인할 계획이다."]
    assert "authoring_fact_repair" not in [prompt.schema_name for prompt in model.prompts]


def test_a_fact_number_is_not_written_in_the_text():
    assert texts(write(Model([[line(SCAN["text"], "F1"), line("관련 사실 F7을 바탕으로 순서를 정할 것을 제안한다.", kind="plan")]]), facts=[SCAN])) == [SCAN["text"]]


def test_a_highlight_is_one_sentence_and_never_a_whole_paragraph_again():
    """상자가 바로 아래 문단과 똑같이 나오던 것(실제 Word에서 확인)을 막는다."""
    body = ["카탈로그 기록을 전산화한다.", "제목으로 검색한다.", "저자로 검색한다.", "8주 안에 납품한다.", "주간 시연을 한다.", "책임자를 둔다."]
    plan = {"chapters": [{"chapter_key": "o1", "summary": [], "blocks": [{"type": "callout", "text": " ".join(body[3:5])}]}]}
    assert [row["text"] for row in settle_plan(plan, {"o1": body})["chapters"][0]["blocks"]] == [body[3]]
    assert [row["text"] for row in settle_plan(plan, {"o1": body}, {body[3]})["chapters"][0]["blocks"]] == [body[4]]
    assert settle_plan(plan, {"o1": body}, set(body))["chapters"][0]["blocks"] == []


@pytest.mark.parametrize("given", [[], [". 제안요청서·필수, F1"], ["F1 [제안요청서·필수]"], ["F99"]])
def test_a_missing_or_garbled_fact_number_is_restored_from_the_text(given):
    """묶어 쓴 실제 답은 사실 문장 58개 가운데 45개의 번호가 없거나 깨졌다. 멀쩡한 문장을 고치기로 보내지 않는다."""
    model = Model([[line("도서관의 카탈로그 기록 240건을 전산화한다.", *given)]])
    result = write_facts(ctx(), model, FactTask(title="추진 범위", place="", purpose="", target_chars=20, facts=[SCAN], support=[SEARCH]))
    assert result["paragraphs"][0]["sentences"] == [{"kind": "fact", "text": "도서관의 카탈로그 기록 240건을 전산화한다.", "facts": ["F1"]}]
    names = [prompt.schema_name for prompt in model.prompts]
    assert "authoring_meaning_check" in names and "authoring_fact_repair" not in names  # 되살린 번호도 근거와 대조한다


def test_a_restored_number_does_not_let_an_unsupported_sentence_pass():
    model = Model([[line("도서관의 카탈로그 기록 240건을 전산화한다."), line("전담 인력 다섯 명이 상주한다.")]], wrong={"도서관의": "도서관의"})
    assert texts(write(model, facts=[SCAN])) == [SCAN["text"]]


def test_a_sentence_joining_two_facts_gets_both_numbers():
    model = Model([[line("제목으로 검색하고 저자로 검색한다.")]])
    model.loose = True
    result = write_facts(ctx(), model, FactTask(title="추진 범위", place="", purpose="", target_chars=20, facts=[SEARCH, fact(4, "저자로 검색한다.")]))
    assert result["paragraphs"][0]["sentences"][0]["facts"] == ["F2", "F4"]


@pytest.mark.parametrize("labels", [(3, 4), (2, 2), (0, 1)])
def test_a_group_answer_numbered_by_the_outline_is_read_in_order(labels):
    """실제 답은 묶음 안 번호 대신 목차 번호를 적기도 한다. 버리고 다시 부르지 않는다."""
    model = Group({})
    model.units = SimpleNamespace(items=lambda: list(zip(labels, [[line(SCAN["text"], "F1")], [line(SEARCH["text"], "F2")]])))
    assert [texts(result) for result in write_units(ctx(), model, two())] == [[SCAN["text"]], [SEARCH["text"]]] and model.count("authoring_fact_unit") == 1


def test_facts_put_back_one_by_one_read_as_joined_sentences():
    said = "원문의 한 문장"  # 잇는 것은 원문의 같은 문장에서 나온 사실뿐이다
    facts = [fact(1, "제목으로 검색한다.", quote=said), fact(2, "납품 책임자를 둔다.", quote=said), fact(3, "검색 안내서를 만든다.", quote=said), fact(4, "문제 기록을 남긴다.", quote=said), fact(5, "주간 시연을 한다.", "reference")]
    result = write(Model([[]], repair=lambda rows: []), facts=facts)
    assert texts(result) == ["제목으로 검색하고, 납품 책임자를 두고, 검색 안내서를 만든다.", "문제 기록을 남긴다.", "주간 시연을 한다."]
    assert result["paragraphs"][0]["sentences"][0]["facts"] == ["F1", "F2", "F3"]


def test_facts_of_different_source_sentences_are_not_run_together():
    """실제 결과의 「8주 안에 납품하고, 제목으로 검색하고, 개인 데이터는 포함하지 않는다」. 출처와 문단이 같아도 원문의 다른 문장이면 잇지 않는다."""
    facts = [fact(1, "8주 안에 납품한다."), fact(2, "제목으로 검색한다.", quote="검색"), fact(3, "목록을 내보낸다.", quote="검색"), fact(4, "개인 데이터는 포함하지 않는다.")]
    assert texts(write(Model([[]], repair=lambda rows: []), facts=facts)) == ["8주 안에 납품한다.", "제목으로 검색하고, 목록을 내보낸다.", "개인 데이터는 포함하지 않는다."]


METHOD = {"id": "M1", "facts": ["F2"], "text": "제목 일부만 넣어도 찾는지 표본 검색어로 대조할 것을 제안한다."}


def test_a_designed_method_the_draft_left_out_follows_its_fact():
    model = Model(FULL)
    result = write(model, methods=[METHOD])
    assert texts(result) == [SCAN["text"], SEARCH["text"], METHOD["text"]]
    assert result["paragraphs"][0]["sentences"][2] == {"kind": "plan", "text": METHOD["text"], "facts": ["F2"]}
    assert METHOD["text"] in model.prompts[0].user


def test_a_designed_method_the_draft_used_is_not_repeated():
    used = "제목 일부만 넣어도 찾는지를 표본 검색어로 대조할 계획이다."
    assert texts(write(Model([[*FULL[0], line(used, "F2", kind="plan")]]), methods=[METHOD])) == [SCAN["text"], SEARCH["text"], used]


def test_a_designed_method_is_checked_like_any_other_plan():
    assert texts(write(Model(FULL, premises={"표본 검색어": "표본 검색어"}), methods=[METHOD])) == [SCAN["text"], SEARCH["text"]]


def test_a_method_can_rest_on_a_fact_told_elsewhere():
    away = fact(9, "저자로 검색한다.", ref="S7")
    result = write(Model(FULL), methods=[{**METHOD, "facts": ["F9"]}], method_facts=[away])
    assert texts(result)[-1] == METHOD["text"] and result["paragraphs"][0]["refs"] == ["S1", "S7"]


@pytest.mark.parametrize("claim, kept", [("검색 화면", True), ("실제 화면", True), ("검색 결과 목록", True), ("회원 관리 화면", False), ("통계 기능", False)])
def test_a_part_needed_for_the_stated_work_is_not_a_made_up_thing(claim, kept):
    """「제목으로 검색한다」를 하려면 검색 화면이 있어야 한다. 사실에 없는 업무의 화면은 그대로 막는다."""
    text = f"{claim}에 넣을 항목을 견본으로 먼저 보여 줄 것을 제안한다."

    class Thing(Model):
        def generate(self, context, prompt, cancel_check=None):
            made = super().generate(context, prompt, cancel_check)
            for row in made.data.get("results") or [] if prompt.schema_name == "authoring_fact_premise" else []:
                row["kind"] = "thing"
            return made

    assert (text in texts(write(Thing([[*FULL[0], line(text, "F2", kind="plan")]], premises={claim: claim})))) is kept


def test_a_proposal_does_not_say_that_the_proposal_proposes():
    assert texts(write(Model([[*FULL[0], line("이 제안은 검색어 표본을 먼저 정할 것을 제안한다.", "F2", kind="plan")]])))[-1] == "검색어 표본을 먼저 정할 것을 제안한다."


def test_two_related_short_facts_read_as_one_sentence():
    leads = [fact(1, "납품 책임자를 둔다.", kind="role"), fact(2, "검토 책임자를 둔다.", kind="role")]
    assert texts(write(Model([[line(row["text"], row["id"]) for row in leads]]), facts=leads)) == ["납품 책임자를 두고, 검토 책임자를 둔다."]


def test_one_line_paragraphs_become_one_paragraph():
    rows = [fact(1, "카탈로그 기록 240건을 전산화한다."), fact(2, "제목으로 검색한다."), fact(3, "저자로 검색한다.")]
    assert len(write(Model([[line(row["text"], row["id"])] for row in rows]), facts=rows)["paragraphs"]) == 1


@pytest.mark.parametrize("text", ["두 작업을 순차적으로 이어가며 차례를 맞출 계획이다.", "그렇게 하는 차례는 표본 대조부터 잡을 계획이다."])
def test_a_plan_that_points_at_a_removed_sentence_is_dropped(text):
    model = Model([[line("전담 인력 다섯 명이 상주한다."), line(text, kind="plan"), line(SCAN["text"], "F1")]])
    assert texts(write(model, facts=[SCAN])) == [SCAN["text"]]


def test_a_plan_does_not_change_what_the_rfp_fixed():
    model = Model([[line(SCAN["text"], "F1"), line("맞지 않으면 표본 범위와 점검 항목을 다시 정해 검사를 반복할 계획이다.", kind="plan")]])
    assert texts(write(model, facts=[SCAN])) == [SCAN["text"]]


@pytest.mark.parametrize("text, shown", [
    ("담당자마다 확인할 표본을 따로 둔다.", "담당자마다 확인할 표본을 따로 둘 것을 제안한다."), ("각 단계의 끝에 대조 시간을 넣는다.", "각 단계의 끝에 대조 시간을 넣을 것을 제안한다."),
    ("이 제안은 표본 대조를 매주 하는 데 초점을 둔다.", "표본 대조를 매주 하는 데 초점을 둘 것을 제안한다."), ("담당자마다 대조표를 만든다.", "담당자마다 대조표를 만들 것을 제안한다.")])
def test_other_plain_endings_of_a_plan_also_only_get_their_ending_changed(text, shown):
    model = Model([[line(SCAN["text"], "F1"), line(text, kind="plan")]])
    assert texts(write_facts(ctx(), model, FactTask(title="추진 범위", place="", purpose="", target_chars=30, facts=[SCAN])))[1:] == [shown]


def test_a_dictionary_ending_is_written_as_a_sentence():
    report = fact(1, "시험 보고서를 작성하다.")
    assert texts(write(Model([[line(report["text"], "F1")]]), facts=[report])) == ["시험 보고서를 작성한다."]


@pytest.mark.parametrize("text", ["다른 방법과 달리 표본을 매주 함께 대조하는 방식으로 운영할 것을 제안한다.", "표본을 매주 대조해 어긋난 기록을 더 빠르게 찾도록 할 것을 제안한다.", "대조표를 다루기 쉽도록 손질할 계획이다."])
def test_a_plan_does_not_compare_with_others_or_promise_an_effect(text):
    assert texts(write(Model([[line(SCAN["text"], "F1"), line(text, kind="plan")]]), facts=[SCAN])) == [SCAN["text"]]


@pytest.mark.parametrize("text", ["단계마다 넣는 것, 하는 일, 나오는 것을 함께 정리할 것을 제안한다.", "검토 책임자가 맡은 일을 수행할 것을 제안한다.", "일의 방법과 그 차례를 구체적으로 제시할 것을 제안한다."])
def test_the_instruction_for_the_section_is_not_its_content(text):
    """소목차에 준 「맡은 것」을 끝만 바꿔 옮긴 문장은 무엇을 하겠다는 말이 아니다(실제 결과)."""
    good = "입력한 기록을 원본과 줄마다 대조할 것을 제안한다."
    made = write(Model([[*FULL[0], line(text, "F1", kind="plan"), line(good, "F1", kind="plan")]]), role="단계마다 넣는 것, 하는 일, 나오는 것")
    assert text not in texts(made) and good in texts(made)


def test_a_value_for_the_whole_is_not_told_as_a_value_for_each():
    """「8주 안에 납품한다」를 「각 단계는 8주 안에」로 바꾸면 기간이 몇 배가 된다(실제 결과)."""
    within = fact(1, "8주 안에 납품한다.")
    made = write(Model([[line("각 단계는 8주 안에 납품하도록 맞춘다.", "F1")]]), facts=[within])
    assert texts(made) == ["8주 안에 납품한다."]
    each = fact(1, "각 단계는 2주 안에 마친다.")
    assert texts(write(Model([[line("각 단계는 2주 안에 마친다.", "F1")]]), facts=[each])) == ["각 단계는 2주 안에 마친다."]


def test_answers_of_the_wrong_shape_count_as_missing():
    from daon2_user_api.authoring.fact_writer import _premises, _units

    for data in ({"units": "없음"}, {"units": 3}, ["units"], {"units": [3, {"section": 1, "paragraphs": "글"}]}):
        assert _units(SimpleNamespace(data=data), 2) == {}
    assert _units(SimpleNamespace(data=["units"]), 1) == {0: {}}
    assert _premises(SimpleNamespace(data={"results": "없음"}), ["제안"]) == _premises(SimpleNamespace(data=[1]), ["제안"]) == _premises(None, ["제안"]) == {}
