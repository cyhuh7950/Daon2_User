"""WO-N12 작업 9: 오래 걸리는 작성 — 진행 문구·남은 시간·작업 이어 걸기(CHAIN_SECONDS)."""
from __future__ import annotations

import copy
from types import SimpleNamespace

from daon2_user_api.authoring.outline_pages import eta_minutes, progress_text
from daon2_user_api.authoring.pipeline import CHAIN_SECONDS, AuthoringPipeline
from daon2_user_api.studio_v2_generation import GenerationContext
from test_authoring_outline_docx import CTX, REGISTRY, Reader
from test_authoring_outline_docx import Llm as DocxLlm
from test_authoring_outline_docx import outline_session
from test_authoring_storyline import SlideLlm, Store, ppt_session

THREE_LEAVES = [
    {"key": "o1", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
    {"key": "o2", "level": 2, "title": "시스템 구성", "pages": 1, "source": "file"},
    {"key": "o3", "level": 2, "title": "보안 대책", "pages": 1, "source": "file"},
    {"key": "o4", "level": 2, "title": "운영 방안", "pages": 1, "source": "file"},
]


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class TimedLlm:
    """작성 호출(장표 묶음·워드 단위)마다 가짜 시계를 step초 민다."""

    def __init__(self, inner, clock, step):
        self.inner, self.clock, self.step = inner, clock, step

    @property
    def prompts(self):
        return self.inner.prompts

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name in ("authoring_slide_write", "authoring_unit"):
            self.clock.now += self.step
        return self.inner.generate(context, prompt, cancel_check)


def gen_ctx(notes):
    return GenerationContext(CTX, "sv2-x", "authored_document", None, {"step": "generate"}, (), "", "ko", "create",
                             lambda pct, note: notes.append((pct, note)), lambda: None)


def run(session, llm, clock, store=None, notes=None):
    store = store or Store(session)
    store.session = session
    notes = [] if notes is None else notes
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge, clock=clock)
    pipeline._gather_unit = lambda *_: []
    pipeline._finish_units = lambda ctx, current, *args, **kwargs: SimpleNamespace(content=current, next_step=None)
    store.result = pipeline.generate_units(gen_ctx(notes), store.session)
    store.notes = notes
    return store


def test_long_run_chains_after_limit_and_next_job_continues():
    assert CHAIN_SECONDS == 600
    clock = Clock()
    session = ppt_session(THREE_LEAVES)
    first = run(session, TimedLlm(SlideLlm(), clock, 300), clock)  # 잎 하나 = 장표 묶음 1회 = 300초
    result = first.result
    assert result.next_step == "generate"
    content = result.content
    assert content["state"] == "generating" and content["language"] == "ko" and content["warnings"] == []
    assert [unit["status"] for unit in content["units"]] == ["done", "done", "pending"]  # 잎 2개(600초) 뒤 이어 걸기
    llm = SlideLlm()
    second = run(copy.deepcopy(content), TimedLlm(llm, clock, 300), clock)  # 다음 작업: 시작 시각을 새로 잰다
    assert second.result.next_step is None
    assert [unit["status"] for unit in second.session["units"]] == ["done"] * 3
    names = [prompt.schema_name for prompt in llm.prompts]
    assert names.count("authoring_storyline") == 1 and names.count("authoring_slide_write") == 1  # 남은 잎부터


def test_no_chain_when_finished_or_paused():
    clock = Clock()
    single = [THREE_LEAVES[0], THREE_LEAVES[1]]
    finished = run(ppt_session(single), TimedLlm(SlideLlm(), clock, 5000), clock)
    assert finished.result.next_step is None  # 남은 단위가 없으면 이어 걸지 않고 끝낸다
    assert finished.session["units"][0]["status"] == "done"

    class PausingStore(Store):
        def merge(self, context, output_id, mutate):
            result = super().merge(context, output_id, mutate)
            self.session["pause_requested"] = True
            result["pause_requested"] = True
            return result

    paused = run(ppt_session(THREE_LEAVES), TimedLlm(SlideLlm(), clock, 5000), clock, PausingStore(None))
    assert paused.result.next_step is None
    assert paused.result.content["state"] == "paused" and paused.result.content["pause_reason"] == "user"

    _, docx = outline_session(THREE_LEAVES)
    store = run(docx, TimedLlm(DocxLlm(), clock, 100), clock)  # 워드: 단위마다 보되 600초가 안 되면 끝까지
    assert store.result.next_step is None and all(unit["status"] != "pending" for unit in store.session["units"])


def test_progress_text_and_eta():
    assert progress_text("Ⅲ-1", "시스템 구성 방안", 5, 15, 37, 120, 12, fmt="pptx") == "Ⅲ-1 시스템 구성 방안 · 장표 5/15 · 전체 37/120 · 남은 약 12분"
    assert progress_text("Ⅲ-1", "시스템 구성 방안", 2, 3, 7, 40, None, fmt="docx") == "Ⅲ-1 시스템 구성 방안 · 부분 2/3 · 전체 7/40"
    assert eta_minutes([8.4] * 10, 83) == 12  # 최근 10단위 평균 × 남은 수(올림)
    assert eta_minutes([60.0] * 12, 3) == 3  # 최근 10개만
    assert eta_minutes([], 10) is None and eta_minutes([5.0], 0) is None


def test_progress_saved_with_checkpoint():
    clock = Clock()
    store = run(ppt_session(), TimedLlm(SlideLlm(), clock, 30), clock)  # 잎 7장 + 2장, 묶음마다 30초
    progress = [snap["progress"] for snap in store.snapshots]
    assert [(p["done"], p["total"]) for p in progress] == [(3, 9), (6, 9), (7, 9), (9, 9)]
    assert progress[0]["recent_seconds"] == [10.0, 10.0, 10.0] and len(progress[2]["recent_seconds"]) == 7
    assert progress[0]["eta_minutes"] == 1 and progress[0]["text"] == "Ⅰ-1 시스템 구성 · 장표 3/7 · 전체 3/9 · 남은 약 1분"
    assert progress[3]["eta_minutes"] is None and progress[3]["text"] == "Ⅰ-2 보안 대책 · 장표 2/2 · 전체 9/9"
    assert (5 + 85 * 3 // 9, progress[0]["text"]) in store.notes
    assert (5 + 85 * 9 // 9, progress[3]["text"]) in store.notes

    _, docx = outline_session()
    done = run(docx, TimedLlm(DocxLlm(), clock, 20), clock)
    texts = [snap["progress"]["text"] for snap in done.snapshots if snap.get("progress")]
    total = len(docx["units"])
    assert texts[2].startswith(f"Ⅲ-1-1 서버 구성 · 부분 1/3 · 전체 3/{total} · 남은 약 ")
    assert done.snapshots[-1]["progress"]["done"] == total


def test_legacy_session_keeps_old_progress_and_never_chains():
    clock = Clock()
    _, legacy = outline_session(THREE_LEAVES)
    legacy.pop("outline_meta")
    for unit in legacy["units"]:
        for key in ("outline_key", "part", "parts"):
            unit.pop(key)
    store = run(legacy, TimedLlm(DocxLlm(), clock, 5000), clock)
    assert getattr(store.result, "next_step", None) is None
    assert any(note.startswith("소목차 작성 1/") for _pct, note in store.notes)
    assert "progress" not in store.session
