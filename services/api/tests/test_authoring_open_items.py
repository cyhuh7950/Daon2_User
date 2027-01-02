"""미결 목록 대조와 최종 문서의 작성 표시(WO-N17)."""
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.export import finished_document, result_document
from daon2_user_api.authoring.glossary import terms_in, unused
from daon2_user_api.authoring.open_items import UNDECIDED, finished_text, merged, settled
from daon2_user_api.authoring.outline import clean_title, without_marks
from daon2_user_api.studio_workspace import StudioError
from test_authoring_outline_deck import ctx

FACTS = [{"id": "F1", "kind": "requirement", "text": "카탈로그 기록 240건을 전산화한다.", "quote": "digitize 240 records"},
         {"id": "F2", "kind": "schedule", "text": "8주 안에 납품한다.", "quote": "within 8 weeks"},
         {"id": "F3", "kind": "role", "text": "검토 책임자를 둔다.", "quote": "Review lead"},
         {"id": "F4", "kind": "instruction", "text": "수행 인력의 이름과 금액은 미결로 둔다.", "quote": ""}]


class Model:
    def __init__(self, answered=(), left_out=(), error=None):
        self.data, self.error, self.prompts = {"answered": [{"no": no, "fact": fact} for no, fact in answered], "left_out": list(left_out)}, error, []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return SimpleNamespace(data=self.data, usage={}, model_id="m", provider_code="F", connection_short_code="F")


def test_what_the_facts_already_answer_is_not_open():
    items = ["전산화 대상 건수", "사업 기간", "투입 인력의 이름"]
    assert settled(ctx(), Model([(0, "F1"), (1, "F2")]), items, FACTS) == ["투입 인력의 이름"]


@pytest.mark.parametrize("item, fact", [("단계별 시작일", "F2"), ("사업비 금액", "F2"), ("단계별 세부 일정", "F2"), ("접근성 점검 기준서", "F3"), ("전산화 대상 건수", "F3"), ("사업 기간", "F9")])
def test_an_item_the_fact_does_not_really_answer_stays(item, fact):
    """모델이 답이라고 해도, 물은 종류의 값이나 낱말이 그 사실에 없으면 남긴다."""
    assert settled(ctx(), Model([(0, fact)]), [item], FACTS) == [item]


def test_what_the_user_left_blank_always_stays_once():
    model = Model([(0, "F2")])
    assert settled(ctx(), model, ["제안사 정보: [작성 필요]", "제안사 정보"], FACTS, kept=["제안사 정보: [작성 필요]", "가격과 일정 정보: [작성 필요]"]) == ["제안사 정보", "가격 정보"]


def test_the_schedule_stays_open_when_no_fact_tells_it():
    assert settled(ctx(), Model(), [], FACTS[:1], kept=["가격과 일정 정보: [작성 필요]"]) == ["가격과 일정 정보"]


def test_an_item_the_user_asked_to_leave_open_is_added():
    assert settled(ctx(), Model(left_out=["인력 이름", "서버 사양"]), ["사업비 금액"], FACTS) == ["사업비 금액", "인력 이름"]
    assert settled(ctx(), Model(left_out=["금액"]), ["사업비 금액"], FACTS) == ["사업비 금액"]


def test_nothing_is_lost_when_the_model_fails():
    model = Model(error=StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503))
    assert settled(ctx(), model, ["사업 기간", "사업 기간"], FACTS) == ["사업 기간"]


def test_the_same_item_is_listed_once_with_more_detail():
    assert merged(["사업비", "사업비 금액 [작성 필요]", "수행 조직 (미결)"]) == ["사업비 금액", "수행 조직"]


@pytest.mark.parametrize("text, shown", [
    ("사업비 산정: [작성 필요]", f"사업비 산정: {UNDECIDED}"), ("[작성 필요]", UNDECIDED), ("총 금액은 [작성 필요]이다.", "총 금액은 미정이다."), ("금액 [작성 필요]", "금액 (미정)"), ("검색한다.", "검색한다.")])
def test_a_writing_mark_is_told_in_plain_words(text, shown):
    assert finished_text(text) == shown


def test_a_saved_proposal_opens_without_marks_but_a_contract_keeps_its_blanks():
    doc = {"style": "proposal", "sections": [{"key": "a", "title": "[작성 필요] 사업비", "paragraphs": [{"text": "사업비: [작성 필요]", "refs": []}]}],
           "outline": [{"key": "a", "level": 1, "title": "일정(미결)"}], "open_items": ["사업비: [작성 필요]"]}
    shown = result_document(doc)
    assert "작성 필요" not in str(shown) and "미결" not in str(shown["outline"]) and shown["open_items"] == ["사업비"]
    assert finished_document({**doc, "style": "contract"})["sections"] == doc["sections"] and "작성 필요" in str(doc)


def test_a_reconciled_list_does_not_get_removed_items_back():
    doc = {"style": "proposal", "sections": [], "open_items": ["가격 정보"], "open_items_settled": True, "assumptions": [{"key": "price_schedule", "reason": "user_skipped", "default": "[작성 필요]"}]}
    assert result_document(doc)["open_items"] == ["가격 정보"]


@pytest.mark.parametrize("title, clean", [("1-1. 배경", "배경"), ("-1. 배경", "배경"), ("Ⅰ-1. 배경", "배경"), ("[작성 필요] 사업 기간", "사업 기간"), ("가격(미결)", "가격"), ("8주 계획", "8주 계획"), ("3단계 계획", "3단계 계획"), ("2027 사업 계획", "2027 사업 계획")])
def test_a_made_title_has_no_number_or_mark(title, clean):
    assert clean_title(title) == clean


def test_a_shown_title_keeps_its_own_number():
    assert without_marks("3 대 원칙") == "3 대 원칙" and without_marks("-1. 배경 [작성 필요]") == "배경"


def test_terms_of_the_source_have_one_translation():
    source = "Run the acceptance samples and keep the acceptance checklist."
    assert terms_in(source) == {"acceptance sample": "인수 시험 표본", "acceptance checklist": "인수 점검표"}
    assert unused(source, ["인수시험 표본을 시험한다.", "점검표를 유지한다."]) == ["인수 점검표"] and terms_in("Search by title.") == {}


def test_a_word_for_nothing_or_a_copied_instruction_is_not_an_open_item():
    items = ["없음", "해당 없음", "제안사 정보와 가격은 미결로 남긴다.", "현재 운영 현황은 기존 자료에 없는 내용으로 쓰지 않는다.", "접근성 점검 기준서"]
    assert settled(ctx(), Model(), items, FACTS[:1]) == ["제안사 정보와 가격", "접근성 점검 기준서"]


def test_an_item_the_section_of_the_same_name_answers_is_not_open():
    assert settled(ctx(), Model(), ["사업비 산정 방식", "사업비 금액"], FACTS[:1], told=["사업비 산정 방식", "사업비 금액"]) == ["사업비 금액"]


def test_the_same_money_or_bidder_item_is_listed_once():
    items = ["사업비 금액 미결", "제안사 정보 미결", "제안사 정보와 가격"]
    assert settled(ctx(), Model(), items, FACTS[:1], kept=["가격과 일정 정보: [작성 필요]"]) == ["제안사 정보와 가격", "일정 정보"]


def test_the_period_of_each_step_is_open_when_only_the_whole_period_is_told():
    steps = {"id": "F5", "kind": "requirement", "text": "재고 검토, 시범 운영, 검증, 최종 인수인계를 진행한다.", "quote": ""}
    assert settled(ctx(), Model(), [], [*FACTS[:3], steps]) == ["단계별 기간과 시작일"]
    assert settled(ctx(), Model(), ["단계별 시작일"], [*FACTS[:3], steps]) == ["단계별 시작일"]
    assert settled(ctx(), Model(), [], [*FACTS[:3], steps, {"id": "F6", "kind": "schedule", "text": "1단계는 2주, 2단계는 6주 동안 한다.", "quote": ""}]) == []


BAN = {"id": "F8", "kind": "instruction", "text": "기존 자료에 없는 운영 현황은 쓰지 않는다.", "quote": ""}


@pytest.mark.parametrize("item", ["기존 자료에 없는 운영 현황", "운영 현황은 기존 자료에 있는 경우에만 다룬다", "운영 현황 관련 항목"])
def test_what_the_user_told_not_to_write_is_not_an_open_item(item):
    assert settled(ctx(), Model(), [item, "접근성 점검 기준서"], [*FACTS[:1], BAN]) == ["접근성 점검 기준서"]


def test_what_the_user_told_to_leave_open_stays_open():
    assert settled(ctx(), Model(), ["수행 인력의 이름"], [FACTS[0], BAN, FACTS[3]]) == ["수행 인력의 이름"]


SAMPLE = {"id": "F7", "kind": "requirement", "text": "표본 30건을 확인한다.", "quote": "verify 30 samples"}


def test_a_check_without_a_pass_mark_leaves_the_mark_open():
    """본문은 합격 기준을 지어내지 않는다. 원문에 없으면 미결로 밝힌다."""
    assert settled(ctx(), Model(), [], [SAMPLE]) == ["표본의 합격 기준"]
    assert settled(ctx(), Model(), ["표본 확인의 합격 기준"], [SAMPLE]) == ["표본 확인의 합격 기준"]
    assert settled(ctx(), Model(), [], [SAMPLE, {"id": "F9", "kind": "condition", "text": "오류가 2% 이하면 합격으로 본다.", "quote": ""}]) == []
    assert settled(ctx(), Model(), [], [{**SAMPLE, "text": "인수 시험 표본을 실행한다.", "quote": "run an acceptance sample"}]) == ["표본의 수량과 합격 기준"]


def test_a_team_section_without_names_leaves_the_people_open():
    lead = [{**FACTS[2], "text": "납품 책임자를 둔다."}]
    assert settled(ctx(), Model(), [], lead, told=["team assignments"]) == ["역할별 담당자와 인원"]
    assert settled(ctx(), Model(), ["담당자 이름"], lead, told=["수행 조직 및 역할"]) == ["담당자 이름"]
    assert settled(ctx(), Model(), [], lead, told=["추진 일정"]) == []


def test_what_the_body_already_proposes_is_not_open():
    plans = ["납품 책임자와 검토 책임자를 각각 두고, 담당 범위를 산출물 인도와 결과 확인으로 구분할 것을 제안한다.", "사업비는 작업 항목별로 나누어 산정할 계획이다."]
    items = ["검토 책임자와 납품 책임자의 담당 범위 세부 구분", "사업비 산정 항목 구분", "사업비 금액", "조직 구성 인원 수", "CSV 내보내기의 기존 운영 현황"]
    assert settled(ctx(), Model(), items, FACTS, proposed=plans) == ["사업비 금액", "조직 구성 인원 수", "CSV 내보내기의 기존 운영 현황"]


def test_a_written_section_is_not_open_even_when_its_title_carries_a_mark():
    assert settled(ctx(), Model(), ["수행 조직 구성 및 역할", "사업비 금액"], FACTS, told=["[작성 필요] 수행 조직 구성 및 역할"]) == ["사업비 금액", "역할별 담당자와 인원"]


# 독립 검토에서 나온 것(2027-01-02)
def _told(text):
    return {"id": "F8", "kind": "instruction", "text": text, "quote": ""}


def test_a_request_to_write_something_is_not_a_ban():
    assert settled(ctx(), Model(), ["운영 현황"], [FACTS[0], _told("운영 현황을 써 주세요.")]) == ["운영 현황"]


@pytest.mark.parametrize("item, shown", [("정하지 않은 유지보수 범위", "정하지 않은 유지보수 범위"), ("착수일은 정하지 않는다.", "착수일"), ("운영 현황은 쓰지 않는다.", None)])
def test_an_item_named_as_undecided_stays(item, shown):
    assert settled(ctx(), Model(), [item], FACTS[:1]) == ([shown] if shown else [])


@pytest.mark.parametrize("title, open_", [("투입 인력", True), ("제안사 실적", True), ("표본 합격 기준", True), ("사업비 산정 방식", False), ("수행 조직 구성 및 역할", False)])
def test_a_section_title_does_not_answer_a_value(title, open_):
    assert settled(ctx(), Model(), [title], FACTS[:1], told=[title]) == ([title] if open_ else [])


def test_items_that_ask_different_things_are_both_listed():
    items = ["사업비 금액", "견적 제출 방식"]
    assert settled(ctx(), Model(), items, FACTS[:1]) == items and merged(["사업비", "사업비 산정 방식"]) == ["사업비", "사업비 산정 방식"]


def test_what_the_user_left_open_survives_a_similar_proposal():
    plan = ["검토 방법과 담당 범위를 결과 확인으로 구분할 것을 제안한다."]
    assert settled(ctx(), Model(), ["담당 범위 구분"], FACTS[:1], proposed=plan) == []
    assert settled(ctx(), Model(), ["담당 범위 구분"], [FACTS[0], _told("담당 범위 구분은 미결로 둔다.")], proposed=plan) == ["담당 범위 구분"]


def test_a_proposal_to_decide_later_is_not_an_answer():
    assert settled(ctx(), Model(), ["검토 책임자 담당 범위"], FACTS[:1], proposed=["검토 책임자의 담당 범위를 발주처와 협의해 정할 것을 제안한다."]) == ["검토 책임자 담당 범위"]


def test_a_value_of_something_else_is_not_an_answer():
    assert settled(ctx(), Model([(0, "F2")]), ["하자보수 기간"], FACTS[:2]) == ["하자보수 기간"]


def test_a_list_of_things_is_not_a_list_of_steps():
    fields = {"id": "F5", "kind": "requirement", "text": "제목, 저자, 연도로 검색한다.", "quote": ""}
    assert settled(ctx(), Model(), [], [*FACTS[:2], fields]) == []


@pytest.mark.parametrize("data", [{"answered": 3, "left_out": 1}, {"answered": [{"no": [0], "fact": ["F1"]}], "left_out": {"a": 1}}, {"answered": "x", "left_out": [None, ["a"]]}])
def test_an_answer_of_the_wrong_shape_loses_nothing(data):
    model = Model()
    model.data = data
    assert settled(ctx(), model, ["사업 기간"], FACTS[:2]) == ["사업 기간"]


# 병합 전 독립 검토에서 나온 것(2027-01-02)
PRICE = "가격과 일정 정보: [작성 필요]"


@pytest.mark.parametrize("items, kept, shown", [
    (["사업비 금액", "하자보수 비용"], [], ["사업비 금액", "하자보수 비용"]),
    (["총사업비", "서버 임차 단가"], [], ["총사업비", "서버 임차 단가"]),
    (["비용", "하자보수 비용"], [], ["비용", "하자보수 비용"]),
    (["사업비 금액", "라이선스 비용"], [PRICE], ["라이선스 비용", "가격과 일정 정보"]),
    (["사업비", "총 사업비 산정 내역"], [], ["총 사업비 산정 내역"]),
    (["제안사 정보와 가격: 확인된 자료가 없습니다.", "제안사 정보와 가격"], [PRICE], ["제안사 정보와 가격: 확인된 자료가 없습니다.", "일정 정보"]),
    (["제안사 정보(가격 포함)"], [PRICE], ["제안사 정보(가격 포함)", "일정 정보"]),
    (["사업비 산정 근거와 세부 항목 단가 기준"], [PRICE], ["사업비 산정 근거와 세부 항목 단가 기준", "일정 정보"])])
def test_the_cost_of_one_thing_is_not_the_whole_price(items, kept, shown):
    assert settled(ctx(), Model(), items, FACTS[:1], kept=kept) == shown


@pytest.mark.parametrize("title", ["사업 기간", "추진 일정", "납품 기한", "하자보수 기간", "책임자 연락처"])
def test_a_section_title_does_not_answer_a_period_or_a_contact(title):
    assert settled(ctx(), Model(), [title], FACTS[:1], told=[title]) == [title]


def test_a_period_section_answers_when_the_source_tells_the_period():
    assert settled(ctx(), Model(), ["사업 기간", "하자보수 기간", "일정 관리 방안"], FACTS[:2], told=["사업 기간", "하자보수 기간", "일정 관리 방안"]) == ["하자보수 기간"]


@pytest.mark.parametrize("plan", ["데이터 이관 범위는 발주처가 정한 뒤 기록할 것을 제안한다.", "데이터 이관 범위를 착수 회의에서 정하고 기록할 것을 제안한다.", "데이터 이관 범위를 목록으로 만들어 담당자에게 물을 것을 제안한다."])
def test_a_proposal_to_ask_or_decide_first_is_not_an_answer(plan):
    assert settled(ctx(), Model(), ["데이터 이관 범위"], FACTS[:1], proposed=[plan]) == ["데이터 이관 범위"]


def test_a_fact_that_puts_the_decision_off_is_not_an_answer():
    later = {"id": "F5", "kind": "condition", "text": "서버 사양은 추후 정한다.", "quote": ""}
    assert settled(ctx(), Model([(0, "F5")]), ["서버 사양"], [FACTS[0], later]) == ["서버 사양"]


def test_a_number_without_a_source_is_not_answered_by_its_own_sentence():
    text = "검색 항목 [확인 필요]개를 대조할 것을 제안한다."
    assert settled(ctx(), Model(), [f"근거에 없는 숫자: {text}"], FACTS[:1], proposed=[text])


def test_the_finished_body_is_kept_when_the_last_look_is_over_the_quota():
    assert settled(ctx(), Model(error=StudioError("STUDIO_QUOTA_EXCEEDED", 429)), ["서버 사양"], FACTS[:1]) == ["서버 사양"]
    with pytest.raises(StudioError):
        settled(ctx(), Model(error=StudioError("STUDIO_CANCELLED", 409)), ["서버 사양"], FACTS[:1])


@pytest.mark.parametrize("item, told", [("사업 기간", "하자보수는 납품 뒤 12개월 제공한다."), ("납품 기한", "교육은 2일 동안 한다."), ("추진 일정", "2027년 기록을 전산화한다."), ("사업 기간", "기록은 5년 보관한다.")])
def test_the_period_of_another_work_does_not_answer_the_whole_period(item, told):
    other = {"id": "F5", "kind": "condition", "text": told, "quote": ""}
    assert settled(ctx(), Model([(0, "F5")]), [item], [FACTS[0], other], told=[item]) == [item]
    assert settled(ctx(), Model(), [item], [*FACTS[:2], other], told=[item]) == []


def test_a_fact_that_will_be_agreed_is_not_an_answer():
    later = {"id": "F5", "kind": "condition", "text": "서버 사양은 발주처와 협의한다.", "quote": ""}
    assert settled(ctx(), Model([(0, "F5")]), ["서버 사양"], [FACTS[0], later]) == ["서버 사양"]


@pytest.mark.parametrize("name", ["예상 사업비", "추정 가격", "최종 금액", "입찰 가격", "공급 가격", "소요 예산", "부가세 포함 금액"])
def test_another_name_of_the_whole_price_is_listed_once(name):
    assert settled(ctx(), Model(), [name], FACTS[:1], kept=[PRICE]) == ["가격과 일정 정보"]
