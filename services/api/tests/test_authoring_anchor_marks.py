"""「근거와 다름」 표시: 줄여 쓴 날짜·차례 번호·단위를 뺀 값에는 붙이지 않고, 근거에 없는 값에는 붙인다."""
import pytest
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.storyline import business_overview, validate_written
from daon2_user_api.studio_context_builder import ContextPack, Passage
from test_authoring_storyline import REGISTRY

PURPOSE = ("사업 기간은 2027년 3월 1일부터 2027년 8월 31일까지이고 사업비는 3억 6,000만원이다. 월 평균 검색 요청은 1,200건, "
           "내보내기 요청은 800건이다. 처리 시간을 40분에서 10분으로 줄인다. 6명이 6개월 상주한다.")
OVERVIEW = business_overview({"request_text": "요청", "inputs": {"purpose": PURPOSE}})


def flags_of(headline="검색을 개선한다", text="검색 개선", value=""):
    row = {"slide_no": 1, "headline": headline, "type": "cards", "purpose": "", "needs": ""}
    item = {"slide_no": 1, "items": [{"title": value or "가", "text": text}, {"title": "나", "text": "검색 개선"}], "refs": ["S1"], "notes": "설명"}
    return validate_written({"slides": [item]}, [row], {"S1": "검색을 개선한다. 응답은 3초다."}, set(), OVERVIEW)[1][1]


@pytest.mark.parametrize("text", [
    "8월 31일까지 마친다", "3월 1일~8월 31일", "4월 설계, 7월 시험", "4~7월 개발", "2027년 사업", "2027.03~2027.08", "2027년 8월 종료",
    "1단계 분석, 2단계 구현, 3단계 검수", "1. 분석", "30분 단축(40분에서 10분)", "3억6천 규모", "응답 3초"])
def test_right_values_are_not_marked(text):
    assert "ANCHOR_MISMATCH" not in flags_of(text=text)


@pytest.mark.parametrize("text", [
    "9월 30일까지 마친다", "2028년 사업", "2027년 8월 30일", "2027.11 종료", "월 1,500건", "77 달성", "ISO 27001 인증", "4억 6천 규모", "15명 투입", "응답 5초"])
def test_values_not_in_the_evidence_are_marked(text):
    assert "ANCHOR_MISMATCH" in flags_of(text=text)


@pytest.mark.parametrize("value, marked", [("1200", False), ("800", False), ("40", False), ("1300", True)])
def test_a_figure_without_its_unit_is_compared_by_value(value, marked):
    assert ("ANCHOR_MISMATCH" in flags_of(value=value)) is marked


@pytest.mark.parametrize("headline, marked", [("4단계로 나눠 추진한다", False), ("8월 31일에 마친다", False), ("4월부터 개발한다", False), ("9월 30일에 마친다", True), ("77건을 처리한다", True)])
def test_headlines_follow_the_same_rule(headline, marked):
    assert ("ANCHOR_MISMATCH" in flags_of(headline=headline)) is marked


@pytest.mark.parametrize("text, marked", [("월 1,200건을 8월 31일까지 개선한다.", False), ("월 1,500건을 9월 30일까지 개선한다.", True)])
def test_word_paragraphs_are_compared_with_what_the_user_wrote_too(text, marked):
    template = REGISTRY.get("reference_proposal_draft")
    pack = ContextPack((Passage("S1", "", "", "", None, "page", "", None, "검색을 개선한다."),), False, 0)
    unit = {"key": "u1", "title": "사업 목표", "section": template.sections[0]["key"], "purpose": "", "target_chars": 200, "requirement_ids": [], "knowledge_refs": []}
    data = {"paragraphs": [{"text": text, "refs": ["S1"]}], "summary": "요약", "terms": []}
    checked = AuthoringPipeline._checked_unit_paragraphs(data, template, unit, pack, [], {"purpose": PURPOSE})
    found = str([checked[0], checked[1].items])
    assert text in found and ("ANCHOR_MISMATCH" in found) is marked
