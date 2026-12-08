"""WO-N11 ③ 작업 7: 작성 작업자의 슬라이드 구성 단계(가짜 LLM·가짜 템플릿 저장소, 라우트 → 작업자)."""
from __future__ import annotations

import copy
import json

import pytest
from pptx import Presentation

import test_authoring_template_choice as harness
from daon2_user_api.authoring.pptx_layouts import VISUALS
from daon2_user_api.studio_workspace import StudioError
from test_authoring_template_choice import FakeOriginalReader, FakeTemplateStore, build, confirm, template, to_review  # noqa: F401
from test_notebook_source_authoring import FixtureModel
from test_pptx_patterns import TOKEN, add_cards, add_kpi, save

CONTENT_VISUALS = set(VISUALS) - {"cover", "agenda", "section"}
SERVER_VISUALS = {"agenda", "cards", "icon_rows", "grid", "compare", "requirements", "text"}  # 서버 구성(fallback_slides) 유형
# 기본 틀 제목(44pt, 패턴 제목 칸 한 줄 약 14자)보다 긴 헤드라인 — fit_plan이 줄이기를 한 번 부른다.
PLAN = {"slides": [
    {"visual": "cover", "headline": "시범 운영 단계별 인수 체계 도입 제안서", "items": [{"title": "", "text": "다온 · 2026", "value": None}],
     "table": None, "chart": None, "notes": "", "refs": []},
    {"visual": "cards", "headline": "단계별 인수 목록으로 시범 운영의 누락을 막습니다",
     "items": [{"title": "인수 목록", "text": "단계마다 인수할 항목을 목록으로 둔다", "value": None},
               {"title": "단계 확인", "text": "각 단계에서 목록을 확인한다", "value": None},
               {"title": "시범 운영", "text": "시범 운영에서 먼저 쓴다", "value": None}],
     "table": None, "chart": None, "notes": "인수 목록 설명", "refs": []},
    {"visual": "steps", "headline": "세 단계로 인수합니다",
     "items": [{"title": "준비", "text": "목록 작성", "value": None}, {"title": "확인", "text": "단계별 확인", "value": None},
               {"title": "인수", "text": "인수 완료", "value": None}],
     "table": None, "chart": None, "notes": "", "refs": []},
    {"visual": "text", "headline": "핵심은 단계별 확인입니다", "items": [{"title": "", "text": "시범 운영에서는 단계별 인수 목록을 사용한다.", "value": None}],
     "table": None, "chart": None, "notes": "", "refs": []},
]}


class SlideModel(FixtureModel):
    fail_plan = False

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_slide_plan":
            self.prompts.append(prompt)
            if self.fail_plan:
                raise StudioError("STUDIO_VALIDATION_FAILED", 502)
            return _reply(PLAN)
        if prompt.schema_name == "authoring_slide_shorten":
            self.prompts.append(prompt)
            items = json.loads(prompt.user)
            return _reply({"items": [{"id": item["id"], "text": item["text"][:item["max_chars"]].strip()} for item in items]})
        return super().generate(context, prompt, cancel_check)


def _reply(data):
    from types import SimpleNamespace
    return SimpleNamespace(data=data, provider_code="FIXTURE", model_id="fixture", connection_short_code="FIXTURE")


class DeckStore(FakeTemplateStore):
    def __init__(self, content: bytes) -> None:
        super().__init__()
        self.content = content

    def read_bytes(self, tenant_id, workspace_id, template_id):
        assert self.get(tenant_id, workspace_id, template_id) is not None
        return self.content


def org_deck() -> bytes:
    """기본 틀(제목 44pt 그대로)에 옛 글자가 든 카드·숫자 슬라이드."""
    prs = Presentation()
    add_cards(prs)
    add_kpi(prs)
    return save(prs)


@pytest.fixture
def slide_env(build, monkeypatch):  # noqa: F811
    models = []

    class Recorded(SlideModel):
        def __init__(self):
            super().__init__()
            models.append(self)

    monkeypatch.setattr(harness, "FixtureModel", Recorded)

    def make(references=("slides-v1",), *, store=None):
        store = store or DeckStore(org_deck())
        store.add("tenant-test", "org-templates", template("dt-org", default=True))
        env = build(store, FakeOriginalReader())
        env.model = models[-1]
        output = to_review(env, references)
        assert confirm(env, output).status_code == 202
        return env

    return make


def generate(env):
    env.worker._process(env.repo.jobs.pop())
    return env.repo.content


def names(env):
    return [prompt.schema_name for prompt in env.model.prompts]


def test_pipeline_pptx_stores_slides_and_checks(slide_env):
    env = slide_env()
    content = generate(env)
    assert content["state"] == "completed" and content["output_formats"] == ["pptx"]
    assert "슬라이드 구성" in env.notes
    document = content["document"]
    slides = document["slides"]
    assert names(env).count("authoring_slide_plan") == 1 and names(env).count("authoring_slide_shorten") == 1
    assert slides[0]["visual"] == "cover"
    for slide in slides:
        assert set(slide) == {"visual", "headline", "items", "table", "chart", "notes", "refs", "continued"}
        assert slide["visual"] in VISUALS  # 글머리표 유형은 없다
    assert [s["visual"] for s in slides if s["visual"] in CONTENT_VISUALS] == ["cards", "steps", "text"]
    checks = {check["id"]: check for check in document["checks"]}
    slide_check = checks["slide_check"]
    assert slide_check["title"] == "슬라이드 점검" and slide_check["status"] == "done"
    assert slide_check["items"] == [], slide_check["items"]  # 44pt 틀 제목도 fit_plan이 맞춘 뒤 점검 0건
    assert slide_check["summary"] == {"slides": len(slides), "issues": 0}
    cleanup = checks["template_cleanup"]
    assert cleanup["title"] == "틀에서 지운 문구" and cleanup["status"] == "done"
    assert set(cleanup["summary"]) == {"removed_texts", "removed_pictures", "kept_small_pictures"}
    assert any(TOKEN in text for text in cleanup["items"])
    assert all(TOKEN not in slide["headline"] for slide in slides)


def test_pipeline_docx_has_no_slides(slide_env):
    env = slide_env(("proposal-v1",))
    content = generate(env)
    assert content["state"] == "completed" and content["output_formats"] == ["docx"]
    assert "slides" not in content["document"]
    assert not {"slide_check", "template_cleanup"} & {check["id"] for check in content["document"]["checks"]}
    assert "authoring_slide_plan" not in names(env) and "슬라이드 구성" not in env.notes


def test_slide_plan_model_failure_falls_back_to_visual_slides(slide_env, monkeypatch):
    monkeypatch.setattr(SlideModel, "fail_plan", True)
    env = slide_env()
    content = generate(env)
    assert content["state"] == "completed"
    slides = content["document"]["slides"]
    assert names(env).count("authoring_slide_plan") == 2  # 호출 실패(StudioError)는 한 번만 다시 부른다(E3)
    assert slides[0]["visual"] == "cover"
    assert {s["visual"] for s in slides[1:]} <= SERVER_VISUALS
    assert [s["visual"] for s in slides].count("text") <= 1
    assert any(item["text"] == "시범 운영에서는 단계별 인수 목록을 사용한다." for s in slides[1:] for item in s["items"])
    assert "SLIDE_PLAN_FALLBACK" in content["analysis_warnings"]
    assert {check["id"] for check in content["document"]["checks"]} >= {"slide_check", "template_cleanup"}


def test_fixed_theme_retry_keeps_fitted_slides(slide_env, monkeypatch):
    import daon2_user_api.authoring.pipeline as pipeline_module

    real = pipeline_module.fit_and_check
    received = []

    def flaky(slides, template, **options):
        if template is not None:  # 틀로 그리다 줄인 뒤 실패
            options["keep"]([{**slides[0], "headline": "줄인 표지"}] + slides[1:])
            raise RuntimeError("template render failed")
        received.append(slides)
        return real(slides, template, **options)

    monkeypatch.setattr(pipeline_module, "fit_and_check", flaky)
    env = slide_env()
    content = generate(env)
    assert received and received[0][0]["headline"] == "줄인 표지"  # 줄인 결과로 다시 그린다
    assert content["document"]["slides"][0]["headline"] == "줄인 표지"
    assert "template_cleanup" not in {check["id"] for check in content["document"]["checks"]}  # 틀을 쓰지 않음


def test_old_text_banned_excludes_body_and_numbers(slide_env, monkeypatch):
    """옛 글자 금지 목록에서 본문 문단·근거에도 있는 문구와 숫자 문구는 빠지고, 틀의 옛 글자는 남는다."""
    import daon2_user_api.authoring.pipeline as pipeline_module

    real = pipeline_module.fit_and_check
    seen = []

    def spy(slides, template, **options):
        seen.append(options["banned_texts"])
        return real(slides, template, **options)

    monkeypatch.setattr(pipeline_module, "fit_and_check", spy)
    monkeypatch.setattr(pipeline_module, "banned_terms", lambda names: ["2026", "시범 운영", "옛고객사이름"])
    env = slide_env()
    content = generate(env)
    banned = seen[0]
    body = " ".join(p["text"] for s in content["document"]["sections"] for p in s["paragraphs"])
    assert "시범 운영" in body and "시범 운영" not in banned  # 본문에 있는 낱말
    assert "2026" not in banned and "옛고객사이름" in banned
    assert any(TOKEN.casefold() in phrase for phrase in banned)  # 틀에서 지운 옛 글자


def test_fixed_theme_failure_retries_server_slides(slide_env, monkeypatch):
    """고정 테마로 그리다 예외가 나면 서버 구성(fallback_slides)으로 한 번 더 그린다(작성은 실패하지 않는다)."""
    import daon2_user_api.authoring.pipeline as pipeline_module

    real = pipeline_module.fit_and_check
    calls = []

    def flaky(slides, template, **options):
        calls.append(template is None)
        if len(calls) <= 2:  # 틀로 그리기·고정 테마 다시 그리기 모두 실패
            raise RuntimeError("render failed")
        return real(slides, template, **options)

    monkeypatch.setattr(pipeline_module, "fit_and_check", flaky)
    env = slide_env()
    content = generate(env)
    assert content["state"] == "completed"
    assert calls == [False, True, True]
    slides = content["document"]["slides"]
    assert slides[0]["visual"] == "cover" and {s["visual"] for s in slides[1:]} <= SERVER_VISUALS
    assert "SLIDE_COMPOSE_UNAVAILABLE" not in (content.get("analysis_warnings") or [])
    assert "SLIDE_PLAN_FALLBACK" in content["analysis_warnings"]  # 서버 구성으로 그렸다(E5, 원인 render_failed)


def test_slide_compose_failure_saves_without_slides(slide_env, monkeypatch):
    """서버 구성으로도 그리지 못하면 slides 없이 저장(예전 내보내기 경로)하고 세션 경고를 남긴다."""
    import daon2_user_api.authoring.pipeline as pipeline_module

    def broken(slides, template, **options):
        raise RuntimeError("render failed")

    monkeypatch.setattr(pipeline_module, "fit_and_check", broken)
    env = slide_env()
    content = generate(env)
    assert content["state"] == "completed"
    assert "slides" not in content["document"]
    assert "SLIDE_COMPOSE_UNAVAILABLE" in content["analysis_warnings"]
    assert "slide_check" not in {check["id"] for check in content["document"]["checks"]}


def test_slide_compose_cancel_is_not_swallowed(slide_env, monkeypatch):
    import daon2_user_api.authoring.pipeline as pipeline_module
    from daon2_user_api.studio_v2_generation import StudioCancelled

    def cancelled(slides, template, **options):
        raise StudioCancelled()

    monkeypatch.setattr(pipeline_module, "fit_and_check", cancelled)
    env = slide_env()
    generate(env)
    assert env.repo.status == "cancelled"  # 대체 그리기로 삼키지 않고 취소로 끝난다


def test_pipeline_gives_slide_target_from_request_text(slide_env):
    """실서버 1차 D6: 요청 글의 "N~M장"을 슬라이드 수 목표로 프롬프트에 준다(학습 패턴은 우선 쓸 유형으로)."""
    env = slide_env()
    env.repo.content["request_text"] = "제안서를 PPTX로 짧게(5~6장 분량) 만들어 주세요."
    generate(env)
    plan = [prompt for prompt in env.model.prompts if prompt.schema_name == "authoring_slide_plan"][0]
    assert "5~6장" in plan.user and "최대 9장" in plan.user
    assert "우선 쓸 구성 유형" in plan.user and "cards" in plan.user


def test_pipeline_warns_when_slide_count_stays_over_target(slide_env):
    """메인 결정(D6): 다시 물은 뒤에도 내용 슬라이드가 목표의 1.5배를 넘으면 세션 경고 SLIDE_COUNT_OVER_TARGET."""
    env = slide_env()
    env.repo.content["request_text"] = "1장 분량으로 만들어 주세요."  # PLAN 내용 3장 > 1×1.5
    content = generate(env)
    assert names(env).count("authoring_slide_plan") == 2  # 위반으로 한 번 다시 물음
    assert "SLIDE_COUNT_OVER_TARGET" in content["analysis_warnings"]
    env2 = slide_env()
    env2.repo.content["request_text"] = "5~6장 분량으로 만들어 주세요."
    assert "SLIDE_COUNT_OVER_TARGET" not in (generate(env2).get("analysis_warnings") or [])


# ---------------------------------------------------------------- 실서버 재시험 결함(2차): 모델 실패·망가진 응답(E3·E5)

FAIL = StudioError("STUDIO_VALIDATION_FAILED", 502)
META = {"slides": [PLAN["slides"][0], {**PLAN["slides"][1], "headline": "차별점과 강점을 묶는다"}] + PLAN["slides"][2:]}


def _replies(monkeypatch, *replies):
    """슬라이드 구성 요청마다 차례로 돌려줄 응답(예외면 던진다). 다 쓰면 PLAN."""
    queue = list(replies)
    real = SlideModel.generate

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_slide_plan" and queue:
            self.prompts.append(prompt)
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return _reply(reply)
        return real(self, context, prompt, cancel_check)

    monkeypatch.setattr(SlideModel, "generate", generate)


def _content_visuals(content):
    return [s["visual"] for s in content["document"]["slides"] if s["visual"] in CONTENT_VISUALS]


def test_slide_plan_call_failure_is_retried_once(slide_env, monkeypatch, caplog):
    """E3: 첫 호출 실패(StudioError)는 한 번 더 부른다. 다음 응답이 좋으면 그대로 쓰고 대체 경고는 없다."""
    _replies(monkeypatch, FAIL)
    env = slide_env()
    content = generate(env)
    assert names(env).count("authoring_slide_plan") == 2
    assert _content_visuals(content) == ["cards", "steps", "text"]
    assert "SLIDE_PLAN_FALLBACK" not in (content.get("analysis_warnings") or [])
    assert "SLIDE_PLAN_FALLBACK" not in caplog.text


def test_slide_plan_call_failures_fall_back_with_warning(slide_env, monkeypatch, caplog):
    """E3·E5: 호출 실패가 두 번이면 서버 구성으로 가고 세션 경고 SLIDE_PLAN_FALLBACK과 로그(call_failed)를 남긴다."""
    _replies(monkeypatch, FAIL, FAIL)
    env = slide_env()
    with caplog.at_level("WARNING"):
        content = generate(env)
    assert names(env).count("authoring_slide_plan") == 2
    assert "SLIDE_PLAN_FALLBACK" in content["analysis_warnings"]
    assert "AUTHORING_SLIDE_PLAN_FALLBACK reason=call_failed" in caplog.text


def test_broken_plans_twice_fall_back_with_warning(slide_env, monkeypatch, caplog):
    """E2·E5: 망가진 응답(n113_raw0)이 다시 물은 뒤에도 오면 그 구성을 버리고 서버 구성(글 나열 아님) + 경고(unusable)."""
    from test_slide_plan import BROKEN_PLAN

    _replies(monkeypatch, BROKEN_PLAN, BROKEN_PLAN)
    env = slide_env()
    with caplog.at_level("WARNING"):
        content = generate(env)
    assert names(env).count("authoring_slide_plan") == 2  # 망가진 응답 다시 묻기는 1회
    assert "SLIDE_PLAN_FALLBACK" in content["analysis_warnings"]
    assert "AUTHORING_SLIDE_PLAN_FALLBACK reason=unusable" in caplog.text
    slides = content["document"]["slides"]
    assert all(s["headline"] != BROKEN_PLAN["slides"][0]["headline"] for s in slides)
    assert _content_visuals(content).count("text") <= 1


def test_broken_plan_then_good_plan_uses_good_without_warning(slide_env, monkeypatch):
    """E5: 다시 물은 결과를 쓰면 경고가 없다."""
    from test_slide_plan import BROKEN_PLAN

    _replies(monkeypatch, BROKEN_PLAN)
    env = slide_env()
    content = generate(env)
    assert names(env).count("authoring_slide_plan") == 2
    assert _content_visuals(content) == ["cards", "steps", "text"]
    assert "SLIDE_PLAN_FALLBACK" not in (content.get("analysis_warnings") or [])


def test_reask_call_failure_is_retried_within_three_calls(slide_env, monkeypatch):
    """E3: 위반으로 다시 묻는 호출이 실패하면 한 번 더(총 3회 상한). 첫 호출 실패 + 망가진 응답 + 다시 묻기도 3회에서 멈춘다."""
    _replies(monkeypatch, META, FAIL)
    env = slide_env()
    content = generate(env)
    assert names(env).count("authoring_slide_plan") == 3
    assert "SLIDE_PLAN_FALLBACK" not in (content.get("analysis_warnings") or [])
    from test_slide_plan import BROKEN_PLAN

    _replies(monkeypatch, FAIL, BROKEN_PLAN, BROKEN_PLAN, FAIL)
    env2 = slide_env()
    content2 = generate(env2)
    assert names(env2).count("authoring_slide_plan") == 3
    assert "SLIDE_PLAN_FALLBACK" in content2["analysis_warnings"]


def test_slide_plan_malformed_reply_is_unusable_not_fatal(slide_env, monkeypatch, caplog):
    """검토 4: 응답 모양 이상(ValueError·KeyError·TypeError)은 작성을 실패시키지 않고 쓸 수 없는 응답으로 다시 묻는다."""
    _replies(monkeypatch, ValueError("bad"))
    env = slide_env()
    content = generate(env)
    assert content["state"] == "completed" and names(env).count("authoring_slide_plan") == 2
    assert _content_visuals(content) == ["cards", "steps", "text"]
    _replies(monkeypatch, KeyError("data"), TypeError("shape"))
    env2 = slide_env()
    with caplog.at_level("WARNING"):
        content2 = generate(env2)
    assert content2["state"] == "completed" and names(env2).count("authoring_slide_plan") == 2
    assert "SLIDE_PLAN_FALLBACK" in content2["analysis_warnings"]
    assert "AUTHORING_SLIDE_PLAN_FALLBACK reason=unusable" in caplog.text


def test_target_pages_is_not_slide_count(slide_env):
    """검토 5: 요청 글에 장 수가 없으면 문서 쪽수(target_pages 30)를 슬라이드 수로 쓰지 않는다(내용 3장 구성을 버리지 않음)."""
    env = slide_env()
    env.repo.content["request_text"] = "제안서를 PPTX로 만들어 주세요."
    env.repo.content["target_pages"] = 30
    content = generate(env)
    plan = [prompt for prompt in env.model.prompts if prompt.schema_name == "authoring_slide_plan"]
    assert len(plan) == 1 and "문서 분량] 30쪽" in plan[0].user and "슬라이드 수 목표" not in plan[0].user
    assert _content_visuals(content) == ["cards", "steps", "text"]
    assert not {"SLIDE_PLAN_FALLBACK", "SLIDE_COUNT_OVER_TARGET"} & set(content.get("analysis_warnings") or [])


# ---------------------------------------------------------------- WO-N11 ④ 작업 6: 문서 구성 단계(DOCX)

DOCX_TABLE = {"after_unit": "a__u1", "type": "table", "text": None, "items": None, "refs": ["S1"],
              "table": {"columns": ["단계", "내용"], "rows": [["시범 운영", "단계별 확인 절차"]]}}
DOCX_PLAN = {"chapters": [{"chapter_key": "a", "summary": ["시범 운영에서는 단계별 인수 목록을 사용한다."], "refs": ["S1"],
                           "blocks": [DOCX_TABLE]}], "author": "주식회사 다온"}
PROPOSER = "제안사 주식회사 다온 · 수행 실적 20건"


def _docx_replies(monkeypatch, *replies):
    """문서 구성 요청마다 차례로 돌려줄 응답(예외면 던진다). 다 쓰면 DOCX_PLAN."""
    queue = list(replies)
    real = SlideModel.generate

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_docx_plan":
            self.prompts.append(prompt)
            reply = queue.pop(0) if queue else DOCX_PLAN
            if isinstance(reply, Exception):
                raise reply
            return _reply(reply)
        return real(self, context, prompt, cancel_check)

    monkeypatch.setattr(SlideModel, "generate", generate)


@pytest.fixture
def docx_env(slide_env, monkeypatch):
    """학습 DOCX(한빛 옛 글자·패턴)를 조직 기본 DOCX 템플릿으로 둔 제안서 세션(출력 DOCX)."""
    import datetime

    import daon2_user_api.authoring.pipeline as pipeline_module
    from test_docx_patterns import learning_docx

    monkeypatch.setattr(pipeline_module, "_today", lambda: datetime.date(2026, 12, 2))
    _docx_replies(monkeypatch)

    def make(*, with_template=True):
        store = DeckStore(learning_docx())
        if with_template:
            store.add("tenant-test", "org-templates", template("dt-docx", fmt="docx", default=True, name="조직 문서"))
        env = slide_env(("proposal-v1",), store=store)
        env.repo.content["inputs"]["proposer_profile"] = PROPOSER
        return env

    return make


def test_pipeline_docx_stores_plan_render_and_checks(docx_env):
    env = docx_env()
    content = generate(env)
    assert content["state"] == "completed" and content["output_formats"] == ["docx"]
    assert content["template_choice"]["origin"] == "org" and content["template_choice"]["format"] == "docx"
    assert "문서 구성" in env.notes and names(env).count("authoring_docx_plan") == 1
    prompt = [p for p in env.model.prompts if p.schema_name == "authoring_docx_plan"][0]
    assert "주식회사 다온" in prompt.user and "### [a__u1]" in prompt.user
    document = content["document"]
    assert document["docx_plan"] == {"chapters": [{"chapter_key": "a", "summary": ["시범 운영에서는 단계별 인수 목록을 사용한다."],
                                                   "refs": ["S1"], "blocks": [DOCX_TABLE]}]}
    assert document["docx_render"] == 1
    assert document["docx_cover"] == {"title": document["title"], "subtitle": "", "author": "주식회사 다온", "date": "2026년 12월 2일"}
    assert "slides" not in document
    checks = {check["id"]: check for check in document["checks"]}
    docx_check = checks["docx_check"]
    assert docx_check["title"] == "문서 점검" and docx_check["status"] == "done"
    assert docx_check["summary"]["blocks"] >= 5  # 표지·목차·장 제목·요약 상자·표·부록
    assert not [item for item in docx_check["items"] if item["code"] in ("old_text", "pattern_leftover", "placeholder_token")]
    cleanup = checks["template_cleanup"]
    assert cleanup["title"] == "틀에서 지운 문구" and "kept_cover_pictures" in cleanup["summary"]
    assert "DOCX_PLAN_FALLBACK" not in (content.get("analysis_warnings") or [])


def test_docx_old_text_banned_includes_plan_and_cover_text(docx_env, monkeypatch):
    """옛 글자 금지어에서 이번 작성 글자(본문·문서 구성 요약·블록 글·표지 작성 주체)에 있는 문구는 뺀다."""
    import daon2_user_api.authoring.pipeline as pipeline_module

    real = pipeline_module.check_docx
    seen = []

    def spy(content, **options):
        seen.append(options["banned_texts"])
        return real(content, **options)

    monkeypatch.setattr(pipeline_module, "check_docx", spy)
    monkeypatch.setattr(pipeline_module, "banned_terms", lambda names: ["단계별 확인 절차", "주식회사 다온", "옛고객사이름"])
    generate(docx_env())
    assert "옛고객사이름" in seen[0]
    assert "단계별 확인 절차" not in seen[0] and "주식회사 다온" not in seen[0]
    assert "한빛" in " ".join(seen[0])  # 틀에서 지운 옛 글자는 남는다


def test_pipeline_terms_docx_style_faithful(docx_env, monkeypatch):
    """약관·계약서는 문서 구성(모델) 없이 스타일 충실형으로 렌더·점검만 하고 docx_render = 1."""
    from dataclasses import replace

    from daon2_user_api.authoring.pipeline import AuthoringPipeline

    real = AuthoringPipeline._compose_docx  # 작성까지는 범용 문서 그대로, 문서 구성 단계에만 약관 문서로 넘긴다
    monkeypatch.setattr(AuthoringPipeline, "_compose_docx",
                        lambda self, ctx, session, template, document, *rest: real(
                            self, ctx, session, replace(template, style="terms"), {**document, "style": "terms"}, *rest))
    env = docx_env()
    content = generate(env)
    assert content["state"] == "completed"
    document = content["document"]
    assert "authoring_docx_plan" not in names(env) and "문서 구성" not in env.notes
    assert "docx_plan" not in document and document["docx_render"] == 1
    assert document["docx_cover"]["author"] == "" and document["docx_cover"]["date"] == "2026년 12월 2일"
    assert {"docx_check", "template_cleanup"} <= {check["id"] for check in document["checks"]}


def test_pipeline_docx_plan_fallback_warning(docx_env, monkeypatch, caplog):
    """모델 호출이 두 번 실패하면 장마다 첫 문장 요약만(블록 없음) + 세션 경고 DOCX_PLAN_FALLBACK + 로그(call_failed)."""
    _docx_replies(monkeypatch, FAIL, FAIL)
    env = docx_env()
    with caplog.at_level("WARNING"):
        content = generate(env)
    assert names(env).count("authoring_docx_plan") == 2
    assert content["document"]["docx_plan"] == {"chapters": [{"chapter_key": "a", "summary": ["시범 운영에서는 단계별 인수 목록을 사용한다."],
                                                              "refs": ["S1"], "blocks": []}]}
    assert content["document"]["docx_cover"]["author"] == ""
    assert "DOCX_PLAN_FALLBACK" in content["analysis_warnings"]
    assert "AUTHORING_DOCX_PLAN_FALLBACK reason=call_failed" in caplog.text
    # 위반이 있으면 한 번 다시 묻고, 다시 물은 결과도 쓸 수 없으면 서버 요약(unusable)
    _docx_replies(monkeypatch, {"chapters": [{"chapter_key": "zz"}]}, {"chapters": []})
    env2 = docx_env()
    with caplog.at_level("WARNING"):
        content2 = generate(env2)
    assert names(env2).count("authoring_docx_plan") == 2
    assert "zz" in [p for p in env2.model.prompts if p.schema_name == "authoring_docx_plan"][1].user  # 위반 목록과 함께
    assert "AUTHORING_DOCX_PLAN_FALLBACK reason=unusable" in caplog.text
    assert "DOCX_PLAN_FALLBACK" in content2["analysis_warnings"]


def test_pipeline_docx_render_failure_falls_back(docx_env, monkeypatch):
    """틀로 그리지 못하면 고정 서식(안내 문구)으로, 그것도 못하면 docx_render 없이 저장(예전 경로) + DOCX_COMPOSE_UNAVAILABLE."""
    import daon2_user_api.authoring.pipeline as pipeline_module

    real = pipeline_module.render_document
    calls = []

    def flaky(template, document, plan, **options):
        calls.append((template is None, options.get("missing_template")))
        if template is not None:
            raise RuntimeError("template render failed")
        return real(template, document, plan, **options)

    monkeypatch.setattr(pipeline_module, "render_document", flaky)
    content = generate(docx_env())
    assert calls == [(False, False), (True, True)]
    assert content["document"]["docx_render"] == 1
    assert "template_cleanup" not in {check["id"] for check in content["document"]["checks"]}  # 틀을 쓰지 않음

    def broken(template, document, plan, **options):
        raise RuntimeError("render failed")

    monkeypatch.setattr(pipeline_module, "render_document", broken)
    content = generate(docx_env())
    assert content["state"] == "completed"
    assert not {"docx_render", "docx_plan", "docx_cover"} & set(content["document"])
    assert "DOCX_COMPOSE_UNAVAILABLE" in content["analysis_warnings"]
    assert "docx_check" not in {check["id"] for check in content["document"]["checks"]}


def test_pipeline_docx_without_template_uses_fixed_style(docx_env):
    """틀이 없어도(고정 서식) 문서 구성·내장 블록으로 렌더하고 docx_render = 1."""
    env = docx_env(with_template=False)
    content = generate(env)
    assert content["template_choice"]["origin"] == "none"
    assert content["document"]["docx_render"] == 1 and content["document"]["docx_plan"]["chapters"]
    assert "template_cleanup" not in {check["id"] for check in content["document"]["checks"]}


def test_docx_export_matches_checked_render(docx_env, monkeypatch):
    """작업 7: 내보내기는 작성 단계가 그리고 점검한 파일과 같은 바이트를 만든다(같은 render 인자, 결정성)."""
    import daon2_user_api.authoring.pipeline as pipeline_module
    from daon2_user_api.studio_v2_export import export_v2

    real = pipeline_module.render_document
    for with_template in (True, False):
        seen = []

        def spy(template, document, plan, **options):
            result = real(template, document, plan, **options)
            seen.append((template, options, result.content))
            return result

        monkeypatch.setattr(pipeline_module, "render_document", spy)
        content = generate(docx_env(with_template=with_template))
        template, options, checked = seen[-1]
        assert (template is not None) == with_template and options["evidence"]
        output = {"output_id": "o1", "type_id": "authored_document", "title": "제안서", "evidence": list(reversed(options["evidence"])),
                  "revision": {"revision_no": 1, "content": json.loads(json.dumps(content, ensure_ascii=False))}}
        exported = export_v2("docx", output, template_bytes=template, template_info=options["info"])
        assert exported.content == checked, with_template


def test_pipeline_pptx_unchanged(slide_env, monkeypatch):
    _docx_replies(monkeypatch)
    env = slide_env()
    content = generate(env)
    document = content["document"]
    assert document["slides"] and "authoring_docx_plan" not in names(env) and "문서 구성" not in env.notes
    assert not {"docx_plan", "docx_render", "docx_cover"} & set(document)
    assert "docx_check" not in {check["id"] for check in document["checks"]}


def test_docx_fixed_fallback_recorded_and_exported_same(docx_env, monkeypatch):
    """틀로 그렸지만 점검(check_docx)이 실패해 고정 서식으로 저장하면 그 사실을 document에 남기고, 내보내기는 틀을 읽어도
    같은 고정 서식으로 그린다(내보낸 파일 = 점검한 파일)."""
    import daon2_user_api.authoring.pipeline as pipeline_module
    from daon2_user_api.studio_v2_export import export_v2

    real_render, real_check = pipeline_module.render_document, pipeline_module.check_docx
    seen = []

    def spy(template, document, plan, **options):
        result = real_render(template, document, plan, **options)
        seen.append((template, options, result.content))
        return result

    def flaky_check(content, **options):
        if len(seen) == 1:
            raise RuntimeError("check failed")
        return real_check(content, **options)

    monkeypatch.setattr(pipeline_module, "render_document", spy)
    monkeypatch.setattr(pipeline_module, "check_docx", flaky_check)
    content = generate(docx_env())
    assert [template is None for template, _, _ in seen] == [False, True]
    assert content["document"]["docx_fixed_format"] is True
    template_bytes, options, _ = seen[0]
    checked = seen[-1][2]
    output = {"output_id": "o1", "type_id": "authored_document", "title": "제안서", "evidence": list(options["evidence"]),
              "revision": {"revision_no": 1, "content": json.loads(json.dumps(content, ensure_ascii=False))}}
    assert export_v2("docx", output, template_bytes=template_bytes, template_info=options["info"]).content == checked
    # 틀로 점검까지 마치면 표시가 없다
    monkeypatch.setattr(pipeline_module, "check_docx", real_check)
    assert "docx_fixed_format" not in generate(docx_env())["document"]


BUSINESS_HEAD = "다온시 민원 통합 시스템 고도화 사업 제안요청서"


def _with_heading(monkeypatch):
    """학습 문서 구간의 제목(heading)에만 사업명 원문이 있다(본문 글에는 없음)."""
    from dataclasses import replace

    from test_notebook_source_authoring import FixtureSources

    real = FixtureSources.read

    def read(self, context, ids, **options):
        return tuple(replace(source, sections=tuple(replace(section, heading=BUSINESS_HEAD) for section in source.sections))
                     for source in real(self, context, ids, **options))

    monkeypatch.setattr(FixtureSources, "read", read)


def test_docx_cover_title_is_business_name_from_heading(docx_env, monkeypatch):
    """④ 품질 1: 근거 조각 제목에 있는 사업명을 찾아 제안서 표지 제목 = "<사업명> 제안서", 부제 줄은 지운다(None).
    문서 제목·목차는 그대로, 표지 제목도 옛 글자 금지어 계산의 이번 작성 글자다. 내보내기도 같은 표지."""
    import daon2_user_api.authoring.pipeline as pipeline_module
    from daon2_user_api.studio_v2_export import export_v2
    from docx import Document

    _with_heading(monkeypatch)
    real_check, real_render = pipeline_module.check_docx, pipeline_module.render_document
    seen, rendered = [], []
    monkeypatch.setattr(pipeline_module, "check_docx", lambda content, **o: (seen.append(o["banned_texts"]), real_check(content, **o))[1])
    monkeypatch.setattr(pipeline_module, "render_document",
                        lambda t, d, p, **o: (lambda r: (rendered.append((t, o, r.content)), r)[1])(real_render(t, d, p, **o)))
    monkeypatch.setattr(pipeline_module, "banned_terms", lambda names: ["민원 통합 시스템 고도화 사업 제안서"])
    env = docx_env()
    env.repo.content["request_text"] = "다온시 민원 통합 시스템 고도화 사업 제안서를 워드(DOCX)로 만들어 주세요."
    content = generate(env)
    document = content["document"]
    assert document["docx_cover"] == {"title": "다온시 민원 통합 시스템 고도화 사업 제안서", "subtitle": None,
                                      "author": "주식회사 다온", "date": "2026년 12월 2일"}
    assert document["title"] != document["docx_cover"]["title"]  # 문서 제목은 그대로
    assert "민원 통합 시스템 고도화 사업 제안서" not in seen[-1]
    template, options, checked = rendered[-1]
    texts = [p.text for p in Document(__import__("io").BytesIO(checked)).paragraphs]
    assert "다온시 민원 통합 시스템 고도화 사업 제안서" in " ".join(texts)
    output = {"output_id": "o1", "type_id": "authored_document", "title": "제안서", "evidence": options["evidence"],
              "revision": {"revision_no": 1, "content": json.loads(json.dumps(content, ensure_ascii=False))}}
    assert export_v2("docx", output, template_bytes=template, template_info=options["info"]).content == checked


def test_docx_cover_without_business_name_keeps_document_title(docx_env):
    """사업명을 못 찾으면 표지 제목 = 문서 제목, 부제 빈 값(지금처럼)."""
    env = docx_env()
    env.repo.content["request_text"] = "다온시 민원 통합 시스템 고도화 사업 제안서를 워드(DOCX)로 만들어 주세요."
    document = generate(env)["document"]
    assert document["docx_cover"]["title"] == document["title"] and document["docx_cover"]["subtitle"] == ""


def test_old_docx_cover_without_title_uses_document_title():
    """예전에 저장된 docx_cover(title 없음)는 문서 제목을 표지 제목으로 그린다."""
    import io

    from daon2_user_api.authoring.docx_render import render_document
    from docx import Document

    document = {"title": "운영 보고서", "style": "general", "sections": [{"key": "a__u1", "title": "현황", "paragraphs": [
        {"text": "현황을 정리한다.", "refs": []}]}]}
    old = render_document(None, document, None, style="general", notice="", cover={"subtitle": "", "author": "", "date": ""})
    new = render_document(None, document, None, style="general", notice="",
                          cover={"title": "다른 표지 제목", "subtitle": None, "author": "", "date": ""})
    first = lambda content: [p.text for p in Document(io.BytesIO(content)).paragraphs if p.text.strip()][0]  # noqa: E731
    assert first(old.content) == "운영 보고서" and first(new.content) == "다른 표지 제목"


def test_name_sources_reads_rfp_head():
    """근거 묶음에 원문 첫 제목 줄이 없어도 RFP 원문 첫 부분(NAME_SOURCE_CHARS자)을 읽어 사업명 대조에 넣는다. 읽기 실패는 무시."""
    from types import SimpleNamespace

    from daon2_user_api.authoring.pipeline import NAME_SOURCE_CHARS, AuthoringPipeline
    from daon2_user_api.authoring.slide_plan import _business_name
    from daon2_user_api.studio_context_builder import ContextPack
    from daon2_user_api.studio_source_reader import SourceSection, SourceText

    calls = []

    class Reader:
        def read(self, context, ids, **options):
            calls.append((list(ids), options))
            return (SourceText("s", "rfp-v9", "rfp.docx", (SourceSection("rfp-v9", None, "docx_part", '{"part":1}', None,
                                                                        BUSINESS_HEAD + "\n1. 개요"),), False),)

    fake = SimpleNamespace(_reader=Reader())
    ctx = SimpleNamespace(context="ctx")
    session = {"inputs": {"rfp_document": {"source_version_ids": ["rfp-v9"]}}}
    template = SimpleNamespace(source_input="rfp_document")
    sources = AuthoringPipeline._name_sources(fake, ctx, session, template, {"title": "RFP 대응 제안서 초안"},
                                              ContextPack((), True, 3), [])
    assert calls == [(["rfp-v9"], {"max_chars_per_source": NAME_SOURCE_CHARS})]
    assert _business_name("다온시 민원 통합 시스템 고도화 사업 제안서를 워드로", sources) == "다온시 민원 통합 시스템 고도화 사업"

    class Broken:
        def read(self, context, ids, **options):
            raise RuntimeError("db")

    fake._reader = Broken()
    assert AuthoringPipeline._name_sources(fake, ctx, session, template, {"title": "제목"}, ContextPack((), False, 0), []) == ["제목"]


def test_docx_plan_dropped_blocks_logged(docx_env, monkeypatch, caplog):
    """④ 품질 2: 검사에서 뺀 블록은 개수·이유 코드만 로그로 남긴다(본문 글자 없음)."""
    text = "시범 운영에서는 단계별 인수 목록을 사용한다."
    box = {"after_unit": "a__u1", "type": "callout", "text": text, "items": None, "table": None, "refs": []}
    repeated = {"chapters": [{"chapter_key": "a", "summary": [text], "refs": ["S1"], "blocks": [box, dict(box)]}], "author": None}
    _docx_replies(monkeypatch, repeated, repeated)
    with caplog.at_level("WARNING"):
        content = generate(docx_env())
    assert "AUTHORING_DOCX_PLAN_BLOCKS_DROPPED count=1 reasons=repeat_callout:1" in caplog.text
    assert text not in caplog.text
    assert [b["type"] for b in content["document"]["docx_plan"]["chapters"][0]["blocks"]] == ["callout"]


def test_pptx_reads_rfp_head_only_for_server_slides(slide_env, monkeypatch):
    """검토 수정 4: PPTX는 서버 구성(사업명이 필요할 때)에만 사업명 대조 범위(RFP 원문 다시 읽기)를 만든다."""
    from daon2_user_api.authoring.pipeline import AuthoringPipeline

    calls = []
    real = AuthoringPipeline._name_sources
    monkeypatch.setattr(AuthoringPipeline, "_name_sources", lambda self, *a: (calls.append(1), real(self, *a))[1])
    generate(slide_env())
    assert calls == []  # 모델 구성 성공 → 읽지 않음
    monkeypatch.setattr(SlideModel, "fail_plan", True)
    generate(slide_env())
    assert len(calls) == 1  # 서버 구성 → 한 번만(다시 그려도 같은 값)


def test_docx_cover_uses_rfp_title_name_without_request_name(docx_env, monkeypatch):
    """검토 1회차 5: 요청 글에 사업명이 없고 RFP 제목 줄(titles)만 있으면 표지 제목 = "<RFP 사업명> 제안서".
    (이 시험 환경의 템플릿은 RFP 입력이 없어 제목 후보만 name_sources에 직접 넣는다.)"""
    import daon2_user_api.authoring.pipeline as pipeline_module

    real = pipeline_module.name_sources
    monkeypatch.setattr(pipeline_module, "name_sources", lambda *a, **k: real(*a, **{**k, "titles": [BUSINESS_HEAD]}))
    env = docx_env()
    env.repo.content["request_text"] = "제안서를 워드(DOCX)로 만들어 주세요."
    assert generate(env)["document"]["docx_cover"]["title"] == "다온시 민원 통합 시스템 고도화 사업 제안서"


def test_pipeline_docx_partial_plan_warning(docx_env, monkeypatch, caplog):
    """WO-N12 후속4: 일부 장 묶음만 실패하면(구성은 있음) 빠진 장은 서버 요약 + 세션 경고 DOCX_PLAN_PARTIAL(전체 대체 경고는 아님)."""
    from daon2_user_api.authoring.pipeline import AuthoringPipeline

    monkeypatch.setattr(AuthoringPipeline, "_plan_docx",
                        lambda self, *args: ({"chapters": [copy.deepcopy(DOCX_PLAN["chapters"][0])]}, DOCX_PLAN, "partial"))
    with caplog.at_level("WARNING"):
        content = generate(docx_env())
    warnings = content.get("analysis_warnings") or []
    assert "DOCX_PLAN_PARTIAL" in warnings and "DOCX_PLAN_FALLBACK" not in warnings
    assert content["document"]["docx_plan"]["chapters"][0]["blocks"] == [DOCX_TABLE]
    assert "AUTHORING_DOCX_PLAN_PARTIAL" in caplog.text
