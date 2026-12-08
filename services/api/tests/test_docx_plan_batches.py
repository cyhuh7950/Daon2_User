"""WO-N12 후속4: 문서 구성(DOCX)을 장 묶음마다 따로 묻는다 — 묶음 실패·묶음 사이 되풀이·진단 로그."""
from __future__ import annotations

import types


from daon2_user_api.authoring import docx_plan
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.studio_workspace import StudioError
from test_docx_plan import SESSION, callout, chapter, chapters_of, document, kpi

EVIDENCE = {"S1": "처리 시간 30% 단축, 응답 30분 이내, 점검 월 1회, 만족도 4.5점, 인력 5명"}
FAIL = StudioError("STUDIO_VALIDATION_FAILED", 502)
FOUR = ("30%", "30분", "월 1회", "4.5점")


class Replies:
    def __init__(self, *replies):
        self.queue = list(replies)
        self.prompts = []

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        reply = self.queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return types.SimpleNamespace(data=reply)


def _doc() -> dict:
    doc = document()
    for section in doc["sections"]:
        section["paragraphs"][0]["refs"] = ["S1"]
    return doc


def _plan(monkeypatch, *replies, batch=2):
    monkeypatch.setattr(docx_plan, "PLAN_BATCH_CHAPTERS", batch)
    pipeline = object.__new__(AuthoringPipeline)
    pipeline._llm = Replies(*replies)
    ctx = types.SimpleNamespace(context=None, cancel_check=lambda: None)
    doc = _doc()
    result = pipeline._plan_docx(ctx, doc, chapters_of(SESSION, doc), None, EVIDENCE, "제안사 주식회사 다온")
    return result, pipeline._llm


def test_each_batch_asked_separately_with_its_chapters(monkeypatch, caplog):
    first = {"chapters": [chapter("c1", kpi("c1__u1", *FOUR)), chapter("c2", callout("c2__u1"))], "author": "주식회사 다온"}
    second = {"chapters": [chapter("c3", callout("c3__u1", "운영 인력은 5명입니다.")), chapter("c4")], "author": None}
    with caplog.at_level("WARNING"):
        (plan, data, reason), llm = _plan(monkeypatch, first, second)
    assert reason is None and data["author"] == "주식회사 다온"  # 작성 주체는 이름을 준 묶음 응답에서
    assert [c["chapter_key"] for c in plan["chapters"]] == ["c1", "c2", "c3", "c4"]
    assert len(llm.prompts) == 2
    assert "## [c1]" in llm.prompts[0].user and "## [c3]" not in llm.prompts[0].user
    assert "## [c3]" in llm.prompts[1].user and "## [c2]" not in llm.prompts[1].user
    assert llm.prompts[0].max_output_tokens == docx_plan.plan_output_tokens(2)
    assert "AUTHORING_DOCX_PLAN_BATCH index=1/2 chapters=2 returned=2 blocks=2 truncated=0 result=ok" in caplog.text
    assert "AUTHORING_DOCX_PLAN_BATCH index=2/2 chapters=2 returned=2 blocks=1 truncated=0 result=ok" in caplog.text


def test_failed_batch_leaves_other_batches(monkeypatch, caplog):
    """한 묶음이 끝내 실패해도 다른 묶음 구성은 쓴다(빠진 장은 뒤에서 complete_plan이 서버 요약으로)."""
    first = {"chapters": [chapter("c1", kpi("c1__u1", *FOUR)), chapter("c2")], "author": None}
    with caplog.at_level("WARNING"):
        (plan, data, reason), llm = _plan(monkeypatch, first, FAIL, FAIL)
    assert reason == "partial" and [c["chapter_key"] for c in plan["chapters"]] == ["c1", "c2"]
    assert len(llm.prompts) == 3
    assert "AUTHORING_DOCX_PLAN_BATCH index=2/2 chapters=2 returned=0 blocks=0 truncated=0 result=call_failed" in caplog.text



def test_repeat_across_batches_dropped_and_logged(monkeypatch, caplog):
    first = {"chapters": [chapter("c1", kpi("c1__u1", *FOUR)), chapter("c2")], "author": None}
    second = {"chapters": [chapter("c3", kpi("c3__u1", "4.5점", "월 1회", "30분", "30%")), chapter("c4")], "author": None}
    with caplog.at_level("WARNING"):
        (plan, _, _), _ = _plan(monkeypatch, first, second)
    assert [[b["type"] for b in c["blocks"]] for c in plan["chapters"]] == [["kpi_row"], [], [], []]
    assert "AUTHORING_DOCX_PLAN_BLOCKS_DROPPED count=1 reasons=repeat_kpi:1 scope=document" in caplog.text


def test_long_chapter_logged_as_truncated(monkeypatch, caplog):
    monkeypatch.setattr(docx_plan, "DOCUMENT_CHARS", 20)
    replies = [{"chapters": [chapter(key)], "author": None} for key in ("c1", "c2", "c3", "c4")]
    with caplog.at_level("WARNING"):
        (plan, _, _), llm = _plan(monkeypatch, *replies, batch=4)
    assert len(llm.prompts) == 4  # 글자 상한으로 장마다 한 묶음
    assert "AUTHORING_DOCX_PLAN_BATCH index=1/4 chapters=1 returned=1 blocks=0 truncated=1 result=ok" in caplog.text




def test_all_batches_unusable_returns_reason(monkeypatch):
    (plan, data, reason), llm = _plan(monkeypatch, {"chapters": []}, {"chapters": []}, {"chapters": []}, {"chapters": []})
    assert plan is None and data is None and reason == "unusable" and len(llm.prompts) == 4


def test_call_failure_stops_remaining_batches(monkeypatch, caplog):
    """호출이 끝내 실패한 묶음 뒤의 묶음은 묻지 않는다(제공사 장애 때 묶음마다 기다리지 않게, 유료 호출 상한)."""
    first = {"chapters": [chapter("c1")], "author": None}
    with caplog.at_level("WARNING"):
        (plan, _, reason), llm = _plan(monkeypatch, first, FAIL, FAIL, batch=1)
    assert len(llm.prompts) == 3 and reason == "partial"
    assert [c["chapter_key"] for c in plan["chapters"]] == ["c1"]
    assert "AUTHORING_DOCX_PLAN_BATCH index=3/4 chapters=1 returned=0 blocks=0 truncated=0 result=skipped" in caplog.text
    (plan, _, reason), llm = _plan(monkeypatch, FAIL, FAIL, batch=1)
    assert plan is None and reason == "call_failed" and len(llm.prompts) == 2


def test_author_from_first_answer_with_verbatim_proposer_name(monkeypatch):
    first = {"chapters": [chapter("c1"), chapter("c2")], "author": "다온컨설팅"}  # 제안사 소개 글에 없는 이름
    second = {"chapters": [chapter("c3"), chapter("c4")], "author": "주식회사 다온"}
    (_, data, _), _ = _plan(monkeypatch, first, second)
    assert data["author"] == "주식회사 다온"


def test_cancel_propagates_through_batches(monkeypatch):
    from daon2_user_api.studio_v2_generation import StudioCancelled

    try:
        _plan(monkeypatch, {"chapters": [chapter("c1"), chapter("c2")], "author": None}, StudioCancelled())
    except StudioCancelled:
        return
    raise AssertionError("취소가 묶음 반복을 뚫고 올라가야 한다")
