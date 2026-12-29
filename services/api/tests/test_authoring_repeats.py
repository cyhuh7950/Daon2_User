"""F8-06: 앞 소목차에 이미 쓴 설명의 되풀이와 본문에 섞인 작성 상황 설명(군말)을 찾는다."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.repeats import repeated_sentences, split_notes
from daon2_user_api.studio_context_builder import ContextPack, Passage

try:
    from tests.test_authoring_outline_docx import OUTLINE, REGISTRY, Llm, Reader, _unit_prompts, ctx, outline_session
except ModuleNotFoundError:
    from test_authoring_outline_docx import OUTLINE, REGISTRY, Llm, Reader, _unit_prompts, ctx, outline_session

EARLIER = "수행은 기존 자료 검토, 검색과 CSV 내보내기 구현, 표본 확인과 담당자 교육의 순서로 진행한다."


def test_repeated_sentence_is_found_even_when_reworded():
    text = "먼저 기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다. 수행팀은 매주 시연 결과를 결정 기록으로 남긴다."
    assert repeated_sentences(text, [EARLIER]) == ["먼저 기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다."]
    assert repeated_sentences(text, []) == []
    assert repeated_sentences("자료를 검토한다.", [EARLIER]) == []  # 낱말이 적은 문장은 판정하지 않는다


def test_notes_about_the_writing_are_taken_out_of_the_body():
    kept, notes = split_notes("이 절은 인도 계획을 정리한다. 인도 항목은 검색 가이드와 시험 보고서이다. 제안사 정보와 가격은 미결로 남겨 둔다. "
                              "RFP 구간에는 검토 역할이 명시되어 있지 않다.")
    assert kept == "인도 항목은 검색 가이드와 시험 보고서이다."
    assert notes == ["제안사 정보와 가격은 미결로 남겨 둔다.", "RFP 구간에는 검토 역할이 명시되어 있지 않다."]


def test_lines_of_a_list_are_kept_apart():
    assert split_notes("- 검색 가이드를 낸다.\n- 가격은 미결로 남긴다.\n- 시험 보고서를 낸다.")[0] == "- 검색 가이드를 낸다.\n- 시험 보고서를 낸다."


def test_ordinary_sentences_are_not_notes():
    for text in ("이 절차는 품질 담당자가 관리한다.", "결정 사항은 기록으로 남긴다.", "미결 과제는 주간 회의에서 처리한다.",
                 "이 절은 240건의 목록을 기준으로 인수 조건을 정리한다."):  # 숫자가 든 문장은 요구 내용일 수 있어 남긴다
        assert split_notes(text) == (text, [])


class RepeatLlm(Llm):
    def __init__(self, first, second):
        super().__init__()
        self.answers = [first, second]

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        text = self.answers[1] if "[되풀이]" in prompt.user else self.answers[0]
        return SimpleNamespace(data={"paragraphs": [{"text": text, "refs": ["R1"]}], "open_items": [], "summary": "요약", "terms": []},
                               usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")


def _write(llm, title=None, template_id="reference_proposal_draft"):
    _, session = outline_session(OUTLINE[:3])
    session["template_id"] = template_id
    first, second = session["units"][0], session["units"][1]
    first.update({"status": "done", "paragraphs": [{"text": EARLIER, "refs": ["R1"]}], "summary": EARLIER})
    second["target_chars"] = 30
    if title:
        second["title"] = title
        next(row for row in session["outline"] if row["key"] == second["outline_key"])["title"] = title
    reference = ContextPack((Passage("R1", "참고.pdf", "참고.pdf", "v", None, "page", "1", None, EARLIER + " 매주 시연 결과를 결정 기록으로 남긴다."),), False, 1)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    return pipeline._write_unit(ctx(), session, REGISTRY.get(template_id), second, ContextPack((), False, 0), [], reference)


def test_unit_prompt_shows_the_whole_outline_and_asks_not_to_repeat():
    llm = RepeatLlm("수행팀은 매주 시연 결과를 결정 기록으로 남긴다.", "")
    _write(llm)
    prompt = _unit_prompts(llm)[0]
    assert "[전체 목차]" in prompt.user and "추진 배경" in prompt.user and "사업 이해 ← 지금 쓸 소목차" in prompt.user
    assert "되풀이하지" in prompt.system and "미결로 남기세요" not in prompt.system
    assert len(_unit_prompts(llm)) == 1


def test_repeating_unit_is_written_again_once_with_the_repeated_sentences():
    llm = RepeatLlm("기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다.", "수행팀은 매주 시연 결과를 결정 기록으로 남긴다.")
    result = _write(llm)
    again = [p.user for p in _unit_prompts(llm) if "[되풀이]" in p.user]
    assert len(again) == 1 and "기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다." in again[0]
    assert [p["text"] for p in result["paragraphs"]] == ["수행팀은 매주 시연 결과를 결정 기록으로 남긴다."]


def test_text_is_never_cut_when_repeats_remain_after_rewriting():
    """문장을 골라 빼면 「3단계에서는」만 남거나 가리키는 말이 사라진 장이 된다. 다시 쓴 글은 자르지 않는다."""
    mixed = "첫째, 기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다. 이 방법은 매주 시연 결과를 결정 기록으로 남긴다."
    assert [p["text"] for p in _write(RepeatLlm(mixed, mixed))["paragraphs"]] == [mixed]


def test_rewriting_asks_for_text_that_reads_on_its_own():
    llm = RepeatLlm("기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다.", "수행팀은 매주 시연 결과를 결정 기록으로 남긴다.")
    _write(llm)
    assert "따로 읽어도" in next(p.user for p in _unit_prompts(llm) if "[되풀이]" in p.user)


def test_first_chapter_about_stages_may_tell_the_stages():
    llm = RepeatLlm("기존 자료를 검토하고 검색과 CSV 내보내기를 구현한다.", "다른 답")
    result = _write(llm, title="단계별 수행 계획")
    assert not any("[되풀이]" in p.user for p in _unit_prompts(llm))
    assert result["paragraphs"][0]["text"].startswith("기존 자료를")


@pytest.mark.parametrize("note", [
    "조직명이 확정되지 않은 자료이므로 수행팀과 검토팀처럼 역할로 표현한다.",
    "실질적인 검수 활동은 수행 계획으로 표현한다.",
    "이 접근 방식은 산출물 중심으로 서술하며, 단정적인 성과 예보나 반복 경고 표현은 사용하지 않는다.",
    "항목 기준은 짧고 병렬적으로 정리한다.",
    "본 제안서는 접근 방식과 팀 배정을 핵심 구성 항목으로 삼아 작성되었다."])
def test_writing_instructions_do_not_stay_in_the_body(note):
    assert split_notes(f"검색 화면을 구현한다. {note}") == ("검색 화면을 구현한다.", [])


@pytest.mark.parametrize("text", [
    "검색 안내서는 입력 방식과 내보내기 절차를 짧고 병렬적으로 정리한다.",
    "화면에는 색만으로 뜻을 전하는 표현은 사용하지 않는다.",
    "처리 결과는 상태 색과 글자로 표현한다."])
def test_real_content_that_looks_alike_stays(text):
    assert split_notes(text) == (text, [])


def test_sentence_with_a_new_number_is_not_a_repeat():
    earlier = "통합 검색 기능은 응답 시간을 5초 이내로 보장하고 결과를 CSV 파일로 내보낸다."
    assert repeated_sentences(earlier.replace("5초", "3초"), [earlier]) == []
    assert repeated_sentences(earlier, [earlier]) == [earlier]


@pytest.mark.parametrize("text", [
    "본 절에서는 개인정보 암호화와 접근 통제를 적용하고 그 결과를 보고서로 제시한다.",
    "본 문단에서 제안하는 관제 체계는 장애를 자동 감지하고 담당자에게 알림을 제공하며 조치 이력을 기록하는 기능을 다룬다.",
    "요구사항은 확정되지 않은 상태로 두지 않고 매주 회의에서 확정한다.",
    "제안요청서 구간별 요구를 모두 반영한다."])
def test_sentences_with_real_content_stay(text):
    assert split_notes(text) == (text, [])


def test_bullet_mark_stays_when_its_first_sentence_leaves():
    assert split_notes("- 이 절은 수행 방식을 정리한다. 검색 화면을 구현한다.")[0] == "- 검색 화면을 구현한다."


def test_statement_of_work_written_as_things_to_do_is_not_taken_for_a_proposal():
    from daon2_user_api.authoring.rfp import looks_like_proposal
    text = "과업내용서\n제안서 제출 안내\n" + "시스템은 통합 검색 기능을 제공할 것. 장애가 나면 두 시간 안에 복구할 것. 보고서를 제출할 것.\n" * 80
    assert not looks_like_proposal(SimpleNamespace(filename="과업내용서.pdf", sections=[SimpleNamespace(text=text)]))


@pytest.mark.parametrize("template_id, named", [("reference_proposal_draft", False), ("rfp_response_proposal", True)])
def test_only_a_proposal_with_an_rfp_is_told_to_say_what_the_rfp_asks(template_id, named):
    """제안요청서가 없는 경로에서 「제안요청서는 …을 요구한다」고 쓰라고 하면 없는 문서를 근거로 든다."""
    llm = RepeatLlm("수행팀은 매주 시연 결과를 결정 기록으로 남긴다.", "")
    _write(llm, template_id=template_id)
    system = _unit_prompts(llm)[0].system
    assert ("'제안요청서는 …을 요구한다'" in system) is named and "'이 제안의 목표는 …이다'" in system
    assert ("제안요청서를 근거로 들지 마세요" in system) is not named
