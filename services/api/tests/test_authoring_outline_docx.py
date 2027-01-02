"""WO-N12 작업 5: 워드 목차 세션 — 잎 산문 프롬프트·출력 토큰, 문서의 목차·단위 표시, 쪽수 점검(docx_length)."""
from __future__ import annotations

import copy
import re
from types import SimpleNamespace

from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.outline import NO_EXCLUDES, leaves, outline_labels, plan_from_outline
from daon2_user_api.authoring.outline_checks import docx_length_check
from daon2_user_api.authoring.outline_pages import PROMPT_CHARS_RATIO, allocate, fixed_pages, outline_units
from daon2_user_api.authoring.pipeline import AuthoringPipeline
from daon2_user_api.authoring.templates import TemplateRegistry
from daon2_user_api.studio_context_builder import ContextPack
from daon2_user_api.studio_source_reader import SourceSection, SourceText
from daon2_user_api.studio_v2_generation import GenerationContext
from daon2_user_api.studio_workspace import StudioContext, StudioError

CTX = StudioContext("tenant-1", "workspace-1", "actor-1", "trace-1", "policy-1", "notebook-1")
REGISTRY = TemplateRegistry()

OUTLINE = [
    {"key": "o1", "level": 1, "title": "사업 개요", "pages": None, "source": "file"},
    {"key": "o2", "level": 2, "title": "추진 배경", "pages": 1, "source": "file"},
    {"key": "o3", "level": 1, "title": "사업 이해", "pages": 1, "source": "file"},
    {"key": "o5", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
    {"key": "o6", "level": 2, "title": "시스템 구성", "pages": None, "source": "file"},
    {"key": "o7", "level": 3, "title": "서버 구성", "pages": 6, "source": "file"},
    {"key": "o8", "level": 3, "title": "네트워크 구성", "pages": 1, "source": "file"},
    {"key": "o9", "level": 2, "title": "보안 대책", "pages": 1, "source": "file"},
]
RFP_TEXT = "보안 대책과 시스템 구성 방안을 제시해야 한다."


def ctx():
    return GenerationContext(CTX, "sv2-x", "authored_document", None, {"step": "generate"}, (), "", "ko", "create",
                             lambda p, n: None, lambda: None)


class Reader:
    def read(self, context, ids, **options):
        return tuple(SourceText(v, v, "요구서.pdf", (SourceSection(v, None, "page", "1", None, RFP_TEXT),), False) for v in ids)


class Stop(Exception):
    pass


class Llm:
    """목차 잇기는 빈 줄, 단위는 목표 글자 수만큼 근거 S1 문단, 문서 구성은 빈 구성(서버 요약)."""

    def __init__(self, stop_on_unit=False, scale=1.0, again_scale=None, fail_again=False, discount=True):
        self.discount = discount
        self.prompts, self.stop_on_unit, self.scale = [], stop_on_unit, scale
        self.again_scale, self.fail_again = again_scale, fail_again

    def generate(self, context, prompt, cancel_check=None):
        self.prompts.append(prompt)
        name = prompt.schema_name
        if name == "authoring_unit":
            if self.stop_on_unit:
                raise Stop
            target = int(re.search(r"\[목표 글자 수\] 약 (\d+)자", prompt.user).group(1))
            scale = self.scale
            if "[분량 부족]" in prompt.user:
                if self.fail_again:
                    raise StudioError("STUDIO_PROVIDER_UNAVAILABLE", 503)
                scale = self.again_scale if self.again_scale is not None else scale
            if "[분량 초과]" not in prompt.user and self.discount:  # 프롬프트에만 부풀린 글자 수 → 실제 목표 기준
                target = round(target / PROMPT_CHARS_RATIO)
            text = ("보안 대책" * 2000)[:int(target * scale)]
            data = {"paragraphs": [{"text": text, "refs": ["S1"]}], "open_items": [], "summary": "요약", "terms": []}
        elif name == "authoring_outline_requirements":
            data = {"rows": []}
        elif name == "authoring_docx_plan":
            data = {"chapters": [], "author": None}
        else:
            data = {}
        return SimpleNamespace(data=data, usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")


class Store:
    def __init__(self, session):
        self.session = session

    def merge(self, context, output_id, mutate):
        self.session = mutate(copy.deepcopy(self.session))
        return copy.deepcopy(self.session)


def outline_session(outline=OUTLINE, target=None):
    template = REGISTRY.get("rfp_response_proposal")
    session = S.new_session(template, mode="agent", notebook_references=True)
    session = S.apply_answers(template, session, [{"key": "rfp_document", "source_version_ids": ["rfp-v1"]}], skip_remaining=True)
    alloc, actual = allocate(outline, fmt="docx", target=target, scores={}, excludes=NO_EXCLUDES)
    session.update({"state": "generating", "requirements": [], "output_formats": ["docx"], "target_pages": actual,
                    "outline": copy.deepcopy(outline), "outline_alloc": alloc, "units": outline_units(outline, alloc, fmt="docx"),
                    "outline_meta": {"origin": "file", "page_limit": None, "excludes": dict(NO_EXCLUDES), "rfp_outline": [],
                                     "warnings": [], "next_key": 10, "requirements_for": None},
                    "plan": {"sections": plan_from_outline(outline), "assumptions": []}})
    return template, session


def prompt_for(unit_key, session=None, template=None):
    if session is None:
        template, session = outline_session()
    unit = next(unit for unit in session["units"] if unit["key"] == unit_key)
    llm = Llm(stop_on_unit=True)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    try:
        pipeline._write_unit(ctx(), session, template, unit, ContextPack((), False, 0), [])
    except Stop:
        pass
    return llm.prompts[-1]


def test_docx_leaf_prompt_has_path_and_part():
    template, session = outline_session()
    keys = [unit["key"] for unit in session["units"] if unit["outline_key"] == "o7"]
    assert keys == ["o5__u701", "o5__u702", "o5__u703"]  # 6쪽 = 6,000자(워드 쪽당 1,000자) → 3부분
    second = prompt_for("o5__u702", session, template).user
    assert "[절] Ⅲ. 기술 부문 > Ⅲ-1 시스템 구성\n" in second
    assert "[작성할 소목차] 서버 구성\n" in second
    assert "(2/3부분, 앞부분에 이어 씁니다. 제목을 다시 쓰지 마세요)" in second
    first = prompt_for("o5__u701", session, template).user
    assert "(1/3부분" in first and "앞부분에 이어 씁니다" not in first
    single = prompt_for("o5__u901", session, template).user  # 부분이 하나면 부분 표시 없음
    assert "[절] Ⅲ. 기술 부문\n" in single and "부분" not in single.split("[목적]", 1)[1].split("\n", 1)[0]
    top = prompt_for("o3__u301", session, template).user  # 1단계 잎: 절은 그 장 자신
    assert "[절] Ⅱ. 사업 이해\n" in top and "[작성할 소목차] 사업 이해\n" in top


def test_docx_outline_unit_output_tokens_raised():
    template, session = outline_session()
    assert prompt_for("o5__u701", session, template).max_output_tokens == 5400  # 프롬프트 3,000자 × 2 → 상한 5,400
    assert prompt_for("o5__u801", session, template).max_output_tokens == 3000  # 워드 1쪽 1,000자, 프롬프트에는 1,500자 × 2
    legacy_template = REGISTRY.get("rfp_response_proposal")
    legacy = copy.deepcopy(session)
    legacy.pop("outline_meta")
    for unit in legacy["units"]:
        for key in ("outline_key", "part", "parts"):
            unit.pop(key)
    assert prompt_for("o5__u701", legacy, legacy_template).max_output_tokens == 1800  # 목차 세션이 아니면 지금 그대로


def run_pipeline(session, llm):
    store = Store(session)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {}, checkpoint=store.merge)
    pipeline._gather_unit = lambda *_: []
    return pipeline.generate_units(ctx(), store.session)


def test_document_sections_carry_outline_key():
    _, session = outline_session()
    result = run_pipeline(session, Llm())
    content = result.content
    assert content["state"] == "completed"
    document = content["document"]
    assert document["outline"] == [{"key": item["key"], "level": item["level"], "title": item["title"]} for item in OUTLINE]
    sections = document["sections"]
    assert [(s["key"], s["outline_key"], s["part"]) for s in sections][:4] == [
        ("o1__u201", "o2", 1), ("o3__u301", "o3", 1), ("o5__u701", "o7", 1), ("o5__u702", "o7", 2)]
    length = next(check for check in document["checks"] if check["id"] == "docx_length")
    assert length["summary"]["issues"] == 0 and length["items"] == []
    assert document["docx_render"] == 1


def test_docx_length_check_warns_beyond_10_percent():
    outline = [{"key": "o1", "level": 1, "title": "기술 부문", "pages": None, "source": "file"},
               {"key": "o2", "level": 2, "title": "시스템 구성", "pages": 10, "source": "file"}]
    labels = outline_labels(outline)

    def document(chars):
        half = chars // 2
        return {"outline": [{"key": i["key"], "level": i["level"], "title": i["title"]} for i in outline],
                "sections": [{"key": "o1__u201", "outline_key": "o2", "part": 1, "paragraphs": [{"text": "가" * half}]},
                             {"key": "o1__u202", "outline_key": "o2", "part": 2, "paragraphs": [{"text": "나" * (chars - half)}]}]}

    over = docx_length_check(document(11_200), {"o2": 10}, labels)  # 워드 1쪽 = 본문 1,000자
    assert over["id"] == "docx_length" and over["title"] == "쪽수 점검" and over["status"] == "done"
    assert over["summary"] == {"target_pages": 10, "actual_pages": 11.2, "issues": 2}
    assert over["items"] == [{"location": "Ⅰ-1 시스템 구성", "target_pages": 10, "actual_pages": 11.2},
                             {"location": "전체", "target_pages": 10, "actual_pages": 11.2}]
    ok = docx_length_check(document(10_400), {"o2": 10}, labels)
    assert ok["summary"] == {"target_pages": 10, "actual_pages": 10.4, "issues": 0} and ok["items"] == []
    short = docx_length_check(document(8_800), {"o2": 10}, labels)  # 8.8쪽: 12% 모자람도 경고
    assert short["summary"]["issues"] == 2
    # F8-06: 원문이 짧아 기본 분량을 줄였으면(source_scale) 줄인 목표로 판정한다
    scaled = docx_length_check(document(3_800), {"o2": 10}, labels, scale=0.375)
    assert scaled["summary"] == {"target_pages": 3.8, "actual_pages": 3.8, "issues": 0}
    assert docx_length_check(document(10_000), {"o2": 10}, labels, scale=0.375)["summary"]["issues"] == 2
    # 단위 최소 글자(150자)보다 작은 목표로는 판정하지 않는다
    tiny = docx_length_check(document(150), {"o2": 1}, labels, scale=0.045)
    assert tiny["summary"]["issues"] == 0
    # WO-N17: 사실 목록으로 쓰는 문서는 소목차마다 350자까지 쓴다. 점검도 같은 분량으로 본다
    assert docx_length_check(document(350), {"o2": 1}, labels, scale=0.045, floor=350)["summary"]["issues"] == 0
    assert docx_length_check(document(700), {"o2": 1}, labels, scale=0.045, floor=350)["summary"]["issues"] == 2


def test_docx_outline_pipeline_completes_100_page_outline():
    outline = []
    for chapter in range(1, 5):
        outline.append({"key": f"o{len(outline) + 1}", "level": 1, "title": f"장 {chapter}", "pages": None, "source": "file"})
        for leaf in range(1, 11):
            outline.append({"key": f"o{len(outline) + 1}", "level": 2, "title": f"절 {chapter}-{leaf}", "pages": None, "source": "file"})
    fixed = sum(fixed_pages(outline, "docx", NO_EXCLUDES).values())
    template, session = outline_session(outline, target=fixed + 100)
    assert len(leaves(outline)) == 40
    assert sum(session["outline_alloc"].values()) == 100 and set(session["outline_alloc"].values()) == {2, 3}  # 잎마다 2.5쪽
    assert len(session["units"]) == 60  # 2쪽(2,000자) 1부분·3쪽(3,000자) 2부분
    llm = Llm()
    result = run_pipeline(session, llm)
    content = result.content
    assert content["state"] == "completed"
    assert [p.schema_name for p in llm.prompts].count("authoring_unit") == 60
    assert all(unit["status"] == "done" for unit in content["units"])
    document = content["document"]
    assert len(document["sections"]) == 60 and len(document["outline"]) == 44
    length = next(check for check in document["checks"] if check["id"] == "docx_length")
    assert length["summary"]["target_pages"] == 100 and length["summary"]["issues"] == 0
    assert document["docx_render"] == 1


def _unit_prompts(llm):
    return [p for p in llm.prompts if p.schema_name == "authoring_unit"]


def _extend_prompts(llm):
    return [p for p in _unit_prompts(llm) if "[분량 부족]" in p.user]


def test_short_docx_outline_unit_is_asked_once_to_extend():
    """워드 목차 세션: 한 부분이 목표 글자의 70% 미만이면 한 번 늘려 쓰기를 요청한다(늘어난 답만 받는다)."""
    _, session = outline_session(OUTLINE[:2])  # 잎 하나(1쪽 = 1,000자)
    llm = Llm(scale=0.6, again_scale=1.0)
    content = run_pipeline(session, llm).content
    prompts = _unit_prompts(llm)
    assert len(prompts) == 2 and "[분량 부족]" in prompts[1].user and "앞 답변이 600자" in prompts[1].user
    assert "약 1500자" in prompts[1].user and "보안 대책" in prompts[1].user.split("[분량 부족]", 1)[1]  # 앞 답을 이어 늘린다
    assert len(content["units"][0]["paragraphs"][0]["text"]) == 1000
    # 70% 이상이면 다시 묻지 않는다
    _, session = outline_session(OUTLINE[:2])
    llm = Llm(scale=0.7)
    run_pipeline(session, llm)
    assert len(_unit_prompts(llm)) == 1


def test_docx_goal_is_1000_and_only_prompt_is_inflated():
    """목표·점검·늘려 쓰기 판정은 1,000자 하나, 프롬프트에만 1.5배. 1,000자를 다 쓴 잎은 다시 묻지 않고 점검도 통과."""
    _, session = outline_session(OUTLINE[:2])
    assert session["units"][0]["target_chars"] == 1000
    llm = Llm()
    content = run_pipeline(session, llm).content
    prompts = _unit_prompts(llm)
    assert len(prompts) == 1 and "[목표 글자 수] 약 1500자" in prompts[0].user
    assert len(content["units"][0]["paragraphs"][0]["text"]) == 1000
    check = next(c for c in content["document"]["checks"] if c["id"] == "docx_length")
    assert check["summary"] == {"target_pages": 1, "actual_pages": 1.0, "issues": 0}
    # 부풀린 1,500자를 정말 다 쓰면 진짜 목표(1,000자)로 한 번 줄이고, 그 프롬프트에는 1,500자가 남지 않는다
    _, session = outline_session(OUTLINE[:2])
    llm = Llm(discount=False)
    content = run_pipeline(session, llm).content
    shorter = _unit_prompts(llm)[1].user
    assert "약 1000자로 줄여" in shorter and "약 1500자" not in shorter
    assert len(content["units"][0]["paragraphs"][0]["text"]) == 1000


def test_extend_failure_or_shorter_answer_keeps_first():
    _, session = outline_session(OUTLINE[:2])
    llm = Llm(scale=0.5, fail_again=True)
    content = run_pipeline(session, llm).content
    assert len(_unit_prompts(llm)) == 2 and len(content["units"][0]["paragraphs"][0]["text"]) == 500
    _, session = outline_session(OUTLINE[:2])
    llm = Llm(scale=0.5, again_scale=0.4)  # 더 짧아지면 처음 답
    content = run_pipeline(session, llm).content
    assert len(_unit_prompts(llm)) == 2 and len(content["units"][0]["paragraphs"][0]["text"]) == 500


def test_extend_only_for_outline_sessions():
    template, session = outline_session(OUTLINE[:2])
    legacy = copy.deepcopy(session)
    legacy.pop("outline_meta")
    for unit in legacy["units"]:
        for key in ("outline_key", "part", "parts"):
            unit.pop(key)
    llm = Llm(scale=0.5, again_scale=1.0)
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    pipeline._write_unit(ctx(), legacy, template, legacy["units"][0], ContextPack((), False, 0), [])
    assert _extend_prompts(llm) == []  # 목차 세션이 아니면 지금 그대로


class NumberLlm(Llm):
    """F8-06: 처음 답은 필수 요구의 숫자(240)를 빠뜨리고, 빠진 요구를 알려 주면(fixes=True) 넣어 쓴다."""

    def __init__(self, fixes=True):
        super().__init__()
        self.fixes = fixes

    def generate(self, context, prompt, cancel_check=None):
        result = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_unit" and self.fixes and "[빠진 필수 요구]" in prompt.user:
            result.data["paragraphs"].append({"text": "대상 카탈로그 240건을 디지털화한다.", "refs": ["S1"]})
        return result


def _requirement_session():
    template, session = outline_session(OUTLINE[:2])
    session["requirements"] = [{"id": "REQ-001", "text": "digitize 240 catalogue records.", "mandatory": True, "category": "goal", "refs": []},
                               {"id": "REQ-002", "text": "provide title search.", "mandatory": True, "category": "scope", "refs": []}]
    session["units"][0]["requirement_ids"] = ["REQ-001", "REQ-002"]
    return template, session


def _missing_prompts(llm):
    return [p for p in _unit_prompts(llm) if "[빠진 필수 요구]" in p.user]


def _write(session, template, llm):
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    return pipeline._write_unit(ctx(), session, template, session["units"][0], ContextPack((), False, 0), [])


def test_missing_mandatory_requirement_number_is_rewritten_once():
    template, session = _requirement_session()
    llm = NumberLlm()
    result = _write(session, template, llm)
    prompts = _missing_prompts(llm)
    assert len(prompts) == 1 and "digitize 240 catalogue records." in prompts[0].user.split("[빠진 필수 요구]", 1)[1]
    assert "provide title search." not in prompts[0].user.split("[빠진 필수 요구]", 1)[1]  # 숫자가 없는 요구는 판정하지 않는다
    assert any("240" in p["text"] for p in result["paragraphs"])
    assert not any("필수 요구" in item for item in result["open_items"])


def test_still_missing_requirement_number_goes_to_open_items():
    template, session = _requirement_session()
    llm = NumberLlm(fixes=False)
    result = _write(session, template, llm)
    assert len(_missing_prompts(llm)) == 1
    assert "필수 요구 미반영: digitize 240 catalogue records." in result["open_items"]


def test_requirement_number_present_or_optional_needs_no_rewrite():
    template, session = _requirement_session()
    session["requirements"][0]["mandatory"] = False
    llm = NumberLlm()
    _write(session, template, llm)
    assert _missing_prompts(llm) == []


class StageLlm(Llm):
    """F8-06: 첫 답은 참고 제안서(세 단계)에 없는 '넷째 단계'를 쓰고, 근거 검사 후 수정 요청에는 뺀다."""

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_unit" and "[목표 글자 수]" not in prompt.user:  # 원문 발췌 다시 쓰기 등
            self.prompts.append(prompt)
            return SimpleNamespace(data={"paragraphs": [{"text": "보안 대책", "refs": ["R1"]}], "open_items": [], "summary": "요약", "terms": []},
                                   usage={}, model_id="m", provider_code="CUSTOM", connection_short_code="MS")
        result = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_unit":
            for paragraph in result.data["paragraphs"]:
                paragraph["refs"] = ["R1"]  # 시험 자료 묶음의 참고 제안서 라벨
            if "[근거 검사 후 수정]" not in prompt.user:
                result.data["paragraphs"].append({"text": "넷째 단계는 이용자 교육이다.", "refs": ["R1"]})
        return result


def test_reference_stage_count_is_fixed_in_prompt_and_mismatch_is_repaired():
    from daon2_user_api.studio_context_builder import Passage
    template, session = outline_session(OUTLINE[:2])
    session["outline_meta"]["reference_stages"] = 3  # 분석 때 참고 원문 전체에서 읽어 둔 단계 수
    reference = ContextPack((Passage("R1", "참고.pdf", "참고.pdf", "v", None, "page", "1", None, "Phase one: review existing data."),), False, 1)
    llm = StageLlm()
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    result = pipeline._write_unit(ctx(), session, template, session["units"][0], ContextPack((), False, 0), [], reference)
    prompts = _unit_prompts(llm)
    assert "[단계 구성] 참고 제안서의 수행 단계는 3단계" in prompts[0].user
    repair = [p for p in prompts if "[근거 검사 후 수정]" in p.user]
    assert repair and "STAGE_COUNT_MISMATCH" in repair[0].user
    assert not any("넷째 단계" in p["text"] for p in result["paragraphs"])


def test_stage_check_only_for_outline_proposal_sessions():
    from daon2_user_api.studio_context_builder import Passage
    template, session = outline_session(OUTLINE[:2])
    session["outline_meta"]["reference_stages"] = 3
    legacy = copy.deepcopy(session)
    legacy.pop("outline_meta")
    for unit in legacy["units"]:
        for key in ("outline_key", "part", "parts"):
            unit.pop(key)
    reference = ContextPack((Passage("R1", "참고.pdf", "참고.pdf", "v", None, "page", "1", None, "Retain the three-phase structure."),), False, 1)
    llm = StageLlm()
    pipeline = AuthoringPipeline(REGISTRY, Reader(), llm, None, lambda *_: {})
    pipeline._gather_unit = lambda *_: []
    pipeline._write_unit(ctx(), legacy, template, legacy["units"][0], ContextPack((), False, 0), [], reference)
    assert not any("[단계 구성]" in p.user or "STAGE_COUNT_MISMATCH" in p.user for p in _unit_prompts(llm))
