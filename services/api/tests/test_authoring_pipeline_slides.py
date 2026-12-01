"""WO-N11 ③ 작업 7: 작성 작업자의 슬라이드 구성 단계(가짜 LLM·가짜 템플릿 저장소, 라우트 → 작업자)."""
from __future__ import annotations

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
