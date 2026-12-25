"""문서로 답할 때 묻지 않은 대상의 제목 아래 근거와 답 끝의 근거 목록을 보이지 않는다(2026-12-25, M09·M02)."""
from dataclasses import replace

import pytest

from daon2_user_api.question_answerability import document_notice, strip_closing_evidence_list
from daon2_user_api.question_answering import strip_citation_labels
from daon2_user_api.question_cited_headings import on_subject_citations
import test_question_answerability as helpers
from test_question_procedure import missing, service_with

QUESTION = "손가락에 금속 고정물이 있으면 제거한 뒤 평가하나요?"
RULE = "1) 골절부에 금속 고정물을 사용하여 그것이 기능장해의 원인이 되는 때에는 그 고정물이 제거된 후에\n평가합니다. 단, 제거가 불가능하면 고정물이 있는 상태에서 평가합니다."
ANSWER = "골절부에 금속 고정물을 사용하여 그것이 기능장해의 원인이 되는 때에는 그 고정물이 제거된 후에 평가합니다. 다만 제거가 불가능하면 고정물이 있는 상태에서 평가합니다."
FINGER = f"15) 다리 길이의 단축은 따로 측정합니다.\n10. 손가락의 장해 \n가. 장해의 분류\n{RULE}"
TOE = f"[약관 9쪽] 4) 다른 네 손가락에는 3개의 손가락관절이 있다.\n9) 손가락의 평가는 운동범위 제한으로 한다.\n11. 발가락의 장해\n{RULE}"
ARM = f"[약관 3쪽] 8. 팔의 장해 \n{RULE}"


def kept(cited, question=QUESTION, answer=ANSWER, **texts):
    return on_subject_citations(question, answer, tuple(cited), {"f": FINGER, "t": TOE, "a": ARM, **texts})


def test_evidence_under_another_heading_is_dropped_when_the_asked_one_says_it():
    assert kept("tfa") == ("f",)
    assert kept("ft", question="발가락에 금속 고정물이 있으면 제거한 뒤 평가하나요?") == ("t",)


@pytest.mark.parametrize(("cited", "options"), [
    ("ta", {}),  # 물은 대상의 근거가 없으면 버리지 않는다. 근거가 모두 사라지거나 답을 뒷받침하지 못한다
    ("ft", {"question": "손가락과 발가락에 금속 고정물이 있으면 어떻게 평가하나요?"}),
    ("ft", {"question": "금속 고정물이 있으면 제거한 뒤 평가하나요?"}),
    ("fx", {"x": RULE}),  # 제목이 보이지 않는 쪽은 무엇의 기준인지 알 수 없다
    ("fx", {"x": f"11. 발가락의 치료\n{RULE}"}),  # 다른 종류의 제목
    ("fx", {"x": f"{TOE}\n10. 손가락의 장해\n{RULE}"}),  # 물은 대상의 기준도 함께 있다
])
def test_evidence_is_kept_when_it_may_be_about_the_asked_subject(cited, options):
    assert kept(cited, **options) == tuple(cited)


def test_evidence_that_alone_supports_a_sentence_is_kept():
    only = "발가락 기준에서는 관절을 쓰지 않아 생긴 일시적인 장해는 평가하지 않습니다."
    assert kept("ft", answer=f"{ANSWER}\n- {only}", t=f"{TOE}\n2) {only}") == ("f", "t")


@pytest.mark.parametrize("tail", [
    "**[근거 자료]**\n- 제2-10조 피보험자 범위 관련 약관 (효력 상실 규정)",
    "[인용 근거]\n- 67쪽\n- 85쪽",
    "[인용 근거]\n67쪽, 85쪽",
    "### 근거 문서\n\n- 약관 제3조",
    "인용한 근거:\n1. 약관 제3조\n2. 약관 제4조",
    "**[근거 자료]**",
])
def test_a_closing_evidence_list_is_dropped(tail):
    assert strip_closing_evidence_list("효력이 있나요?", f"효력이 없습니다.\n- 다만 3개월 안에 신청하면 유지됩니다.\n\n{tail}") == "효력이 없습니다.\n- 다만 3개월 안에 신청하면 유지됩니다."


@pytest.mark.parametrize("line", [
    "이 기준은 다음 증거들에서 동일하게 확인됩니다.",
    "위 내용은 아래 근거에서 확인할 수 있습니다:",
    "관련 근거는 다음과 같습니다.",
])
def test_a_last_line_that_only_points_at_the_erased_evidence_is_dropped(line):
    """ysna 화면 M09: 근거 번호 목록을 지운 뒤 목록을 가리키는 말만 남았다."""
    assert strip_closing_evidence_list("평가하나요?", f"제거한 뒤 평가합니다.\n\n{line}") == "제거한 뒤 평가합니다."


@pytest.mark.parametrize(("question", "answer"), [
    ("효력이 있나요?", "[근거 자료]\n- 약관 제3조"),  # 이것뿐이면 답이 사라진다
    ("효력이 있나요?", "없습니다.\n\n[근거 자료]\n- 약관 제3조\n\n다만 신청하면 유지됩니다."),  # 뒤에 본문이 있다
    ("효력이 있나요?", "없습니다.\n\n[근거]\n- 3개월 안에 신청하면 유지됩니다."),  # 목록이 내용을 말한다
    ("효력이 있나요?", "없습니다.\n\n[근거]\n- 한도는 185일입니다 (64쪽)."),
    ("효력이 있나요?", "없습니다.\n\n제출 서류:\n- 진단서\n- 신청서"),
    ("효력이 있나요?", "없습니다.\n\n판단 근거\n- 약관 제3조"),
    ("그 근거 조항은 무엇인가요?", "다음과 같습니다.\n\n근거:\n- 약관 제3조"),
    ("평가하나요?", "이 기준은 다음 증거들에서 확인됩니다."),  # 이것뿐이면 답이 사라진다
    ("평가하나요?", "합니다.\n\n이 기준은 다음 증거들에서 확인됩니다.\n- 제거가 불가능하면 그대로 평가합니다."),  # 뒤에 내용이 있다
    ("평가하나요?", "합니다.\n\n제거가 불가능한 경우는 다음 문서에서 정한 3개월 뒤에 확인됩니다."),  # 내용을 말한다
    ("근거가 있나요?", "있습니다.\n\n이 기준은 다음 증거들에서 확인됩니다."),
])
def test_other_lists_and_headings_stay(question, answer):
    assert strip_closing_evidence_list(question, answer) == answer


def test_the_saved_answer_has_neither():
    harness, service, _ = service_with([missing("고정물 여부")])
    harness.transport.answer_text = "고정물을 제거한 뒤 평가합니다.\n\n**[근거 자료]**\n- 약관 제3조"
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer == f"고정물을 제거한 뒤 평가합니다.\n\n{document_notice(('고정물 여부',))}"


def test_the_saved_citations_leave_out_the_other_subject():
    harness, service, _ = service_with([missing("고정물 여부")])
    found = [replace(item, text=text, chunk=replace(item.chunk, text=text)) for item, text in ((helpers.external("doc-f"), FINGER), (helpers.external("doc-t"), TOE))]
    harness.found_items(service, found)
    harness.transport.cited = [item.chunk.chunk_id for item in found]
    harness.transport.answer_text = ANSWER
    harness.ask(service, question=QUESTION)
    saved = harness.repository.persisted
    assert len(set(harness.transport.cited)) == 2
    assert [item.chunk.chunk_id for item in saved["external_citations"]] == [found[0].chunk.chunk_id] and not saved["result"].insufficient


@pytest.mark.parametrize(("text", "kept"), [
    ("새 입원으로 봅니다. (ext-a1, 64쪽)", "새 입원으로 봅니다."),
    ("새 입원으로 봅니다 (ext-a1, 64쪽; ext-b2, 85쪽).", "새 입원으로 봅니다."),
    ("새 입원으로 봅니다 (근거: ext-a1 64쪽, ext-b2).", "새 입원으로 봅니다."),
    ("새 입원으로 봅니다. (chunk: ext-a1, 64쪽)", "새 입원으로 봅니다."),
    ("한 약관( chunk ext-a1 )은 다릅니다.", "한 약관은 다릅니다."),
    ("새 입원으로 봅니다 [ext-a1].", "새 입원으로 봅니다."),
    ("한도는 185일입니다(ext-a1, 요양병원 제외, 64쪽).", "한도는 185일입니다(, 요양병원 제외, 64쪽)."),  # 내용이 든 괄호는 통째로 지우지 않는다
    ("약관(64쪽)에 따라 봅니다 (ext-a1).", "약관(64쪽)에 따라 봅니다."),
])
def test_an_evidence_id_takes_its_page_with_it(text, kept):
    assert strip_citation_labels(text, ("ext-a1", "ext-b2")) == kept


@pytest.mark.parametrize("text", ["}}}", "...", "**"])
def test_an_answer_without_words_is_written_again(text):
    """ysna 화면 M06: 모델이 「}}}」만 보냈는데 답으로 저장했다."""
    harness, service, _ = service_with([missing("고정물 여부")])
    texts = iter([text, "고정물을 제거한 뒤 평가합니다."])
    harness.transport.__class__ = type("Twice", (type(harness.transport),), {"answer_text": property(lambda self: next(texts))})
    harness.ask(service, question=QUESTION)
    assert harness.repository.persisted["result"].answer == f"고정물을 제거한 뒤 평가합니다.\n\n{document_notice(('고정물 여부',))}"
