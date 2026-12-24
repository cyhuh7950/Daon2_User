"""모델이 두 번 다 「근거에 있다」고 해도, 문장의 대상·기간·목적·조건이 근거의 한 구절과 맞지 않으면 「근거 확인」이 아니다."""
import pytest

from daon2_user_api.authoring.fact_check import unbacked
from test_authoring_content_unverified import made
from test_authoring_slide_check import Checker, check, support, yes
from test_authoring_storyline import item

# 실제 PPT의 사업 개요와 지난 제안서(시험용으로 만든 허구의 글)
OVERVIEW = ("사업명: 정하지 않음\n사용자가 적은 내용:\n- purpose: 도서관 카탈로그 검색 및 CSV 내보내기 개선을 위한 제안서를 작성해 주세요. "
            "기존 자료에 없는 운영 현황은 쓰지 말고, 제안사 정보와 가격은 미결로 남겨 주세요. 사업 기간은 2027년 3월 1일부터 2027년 8월 31일까지이고 사업비는 3억 6,000만원이다. "
            "월 평균 검색 요청은 1,200건, 내보내기 요청은 800건이다. 내보내기 처리 시간을 40분에서 10분으로 줄인다. 투입 인력은 6명이 6개월 상주하며 선금은 30%이다.")
OLD = "[지난 제안서]\n요구 분석, 설계, 구현, 시험, 인계 순서로 진행한다.\n결함은 등록, 수정, 재확인 순서로 관리한다."
EXPORTS, PERIOD, STAFF = "내보내기 요청은 800건이다", "사업 기간은 2027년 3월 1일부터 2027년 8월 31일까지", "투입 인력은 6명이 6개월 상주하며"
# 실제로 「근거 확인」으로 통과한 문장과, 그때 모델이 댄 것과 같은 구절
PASSED_WRONGLY = [
    ("월 800건 보고용 내보내기 요청: 월 800건", [EXPORTS], "보고용"),
    ("보고용 내보내기: 월 800건 처리", [EXPORTS], "보고용"),
    ("800 월 내보내기량: 보고용 내보내기 월 800건", [EXPORTS], "보고용"),
    ("구현: 2027년 3월 1일부터 8월 31일까지 6명이 상주하며 실행한다.", [PERIOD, STAFF, "구현"], "구현"),
]


@pytest.mark.parametrize("text,quotes,wrong", PASSED_WRONGLY)
def test_a_sentence_the_model_approved_twice_is_not_verified_when_the_evidence_says_less(text, quotes, wrong):
    row = made([item("", text)], ["S1"])[0]
    llm = Checker({text: {"quotes": quotes, "missing": "", "verdict": "supported"}})
    _, paragraphs, result = check([row], llm, evidence={"S1": OLD}, overview=OVERVIEW)
    assert support(paragraphs, text) == "numbers" and result["summary"]["verified"] == 0
    assert wrong in next(p["gap"] for p in paragraphs if p["text"] == text)


@pytest.mark.parametrize("text", [
    "투입 인력은 6명이 6개월 상주합니다",
    "투입 인력: 6명이 6개월 상주",
    "내보내기 처리 시간을 40분에서 10분으로 단축한다",
    "내보내기 처리 시간: 40분 → 10분",
    "40분 현재 내보내기 처리 시간",
    "800건 월 평균 내보내기 요청",
    "월 평균 검색 요청 1,200건과 내보내기 요청 800건",
    "사업 기간은 2027년 3월 1일부터 8월 31일까지입니다",
    "사업비는 3억 6,000만원이고 선금은 30%이다",
    "도서관 카탈로그 검색과 CSV 내보내기를 개선한다",
])
def test_a_sentence_that_says_what_the_evidence_says_still_passes(text):
    assert unbacked(text, [OVERVIEW, OLD]) == []
    row = made([item("", text)])[0]
    quotes = [q for q in (EXPORTS, "월 평균 검색 요청은 1,200건", PERIOD, STAFF, "사업비는 3억 6,000만원", "선금은 30%", "내보내기 처리 시간을 40분에서 10분으로 줄인다", "도서관 카탈로그 검색 및 CSV 내보내기 개선")]
    _, paragraphs, _ = check([row], Checker({text: {"quotes": quotes, "missing": "", "verdict": "supported"}}), overview=OVERVIEW)
    assert support(paragraphs, text) == "verified"


@pytest.mark.parametrize("what,text", [
    ("대상", "검색 요청은 월 평균 800건이다"),
    ("대상", "내보내기 인력은 6명이 6개월 상주한다"),
    ("기간", "시험 기간은 2027년 3월 1일부터 8월 31일까지이다"),
    ("기간", "내보내기 요청은 하루 평균 800건이다"),
    ("기간", "내보내기 요청은 800건이다"),  # 「월 평균」이 빠지면 다른 값이다
    ("기간", "구현하며 6명이 6개월 상주한다"),
    ("목적", "통계 작성을 위해 CSV 내보내기를 개선한다"),
    ("조건", "내보내기 처리 시간을 40분 이내에서 10분으로 줄인다"),
    ("방향", "내보내기 처리 시간을 10분에서 40분으로 줄인다"),
    ("실적", "내보내기 처리 시간을 40분에서 10분으로 줄였다"),
    ("부정", "기존 자료에 없는 운영 현황을 쓴다"),
    ("부정", "투입 인력은 6명이 6개월 상주하지 않는다"),
])
def test_every_part_must_match_one_statement_of_the_evidence(what, text):
    assert unbacked(text, [OVERVIEW, OLD])


@pytest.mark.parametrize("source,text", [
    ("관리자가 승인한 경우에만 이력을 파기한다.", "이력을 파기한다"),
    ("화면 응답은 4초를 넘지 않아야 한다.", "화면 응답은 4초를 넘는다"),
    ("백업본은 최대 10년 보관한다.", "백업본은 10년 보관한다"),
    ("총무과가 감사팀의 승인을 받아 이력을 파기한다.", "감사팀이 총무과의 승인을 받아 이력을 파기한다"),
    ("이용자 교육을 월 2회 연다.", "이용 교육을 월 2회 연다"),
    ("처리 시간을 15분으로 줄이는 것을 목표로 한다.", "처리 시간을 15분으로 줄인다"),
])
def test_a_dropped_condition_or_changed_role_is_not_the_same_statement(source, text):
    assert unbacked(source, [source]) == []
    assert unbacked(text, [source])


def saved(row, checks=True):
    from daon2_user_api.authoring.storyline import SECTIONS_FROM_SLIDES, _leaf_slide
    units = [{"key": "a", "title": "가", "status": "done", "target_slides": 1, "slides": [row], "warnings": []}]
    document = {SECTIONS_FROM_SLIDES: True, "sections": [{"key": "a", "title": "가", "paragraphs": []}], "slides": [_leaf_slide(row)],
                "checks": [{"id": "evidence_integrity", "summary": {"verified": 9}}, {"id": "flagged_review", "summary": {"items": 0}, "items": []}]}
    return {"units": units, "document": document}


def test_a_saved_result_of_the_old_rule_is_not_shown_as_verified():
    """앞서 저장한 PPT: 옛 규칙으로 확인한 장표는 읽을 때 확인 전으로 되돌리고 집계도 다시 센다. 저장한 것은 그대로다."""
    from daon2_user_api.authoring.slide_check import without_old_checks
    from daon2_user_api.authoring.storyline import CHECKED_BASIS, expand_document
    text = "투입 인력은 6명이 6개월 상주합니다"
    row = made([item("", text)], headline=text)[0]
    check([row], Checker({text: yes(STAFF)}), overview=OVERVIEW)
    assert row["slide"]["basis"] == CHECKED_BASIS
    new = saved(row)
    assert without_old_checks(new) is new
    row["checked"].pop("rule")
    old = saved(row)
    read = without_old_checks(old)
    document = expand_document(read)
    assert {p["support"] for p in document["sections"][0]["paragraphs"]} == {"numbers"}
    assert [c["summary"] for c in document["checks"]] == [{"verified": 0, "unverified": 0, "numbers_only": 2, "content_unverified": 0}, {"items": 1}]
    assert document["slides"][0]["basis"] == "overview" and old["units"][0]["slides"][0]["slide"]["basis"] == CHECKED_BASIS
    llm = Checker({text: yes(STAFF)})
    check([row], llm, overview=OVERVIEW)  # 다시 마치면 지금 규칙으로 확인한다
    assert llm.prompts and row["checked"]["rule"]


def test_a_blocked_sentence_is_not_asked_a_second_time():
    text = PASSED_WRONGLY[1][0]
    row = made([item("", text)])[0]
    llm = Checker({text: yes(EXPORTS)})
    check([row], llm, overview=OVERVIEW)
    assert llm.asked.count(text) == 1
