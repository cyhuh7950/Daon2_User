"""PPT 장표에 모델용 작성 지시가 섞이지 않는다(2026-12-23, ysna에서 48장 중 4장 이상 재현).

틀에서 나눔: 값 칸은 kpi 장표를 쓸 때만 주고 kpi 장표에서만 받는다. 저장 전 검증: 실제로 보낸 지시문과 대조(정해 둔 금칙어 목록이 아니다)."""
from __future__ import annotations

import pytest

from daon2_user_api.authoring.prompt_echo import PromptGuard
from daon2_user_api.authoring.slide_plan import AUTHORING_PLAN_SCHEMA, slide_plan_prompt, validate_plan
from daon2_user_api.authoring.storyline import separate_notes, slide_guard, slide_write_prompt, validate_written

EVIDENCE = {"S1": "보안 관제는 24시간 운영하며 처리 건수는 100건이다. 게시판 제목은 30자 이하로 제한한다."}
CLEAN_NOTES = "관제 인력이 24시간 교대로 살핍니다. 처리한 일은 100건입니다."


def row(no, kind="steps", headline="관제 절차를 세 단계로 운영합니다"):
    return {"slide_no": no, "headline": headline, "type": kind, "purpose": "", "needs": "", "status": "pending", "slide": None, "flags": []}


def item(title, text, value=None):
    return {"title": title, "text": text, **({} if value is None else {"value": value})}


STEPS = [item("탐지", "24시간 관제"), item("분석", "원인 분석"), item("조치", "즉시 조치")]


def answer(no, *, items=STEPS, notes=CLEAN_NOTES, visual="steps", table=None):
    return {"slide_no": no, "visual": visual, "headline": "x", "items": list(items), "table": table, "chart": None,
            "notes": notes, "refs": ["S1"]}


def guard(rows=(row(1),), evidence=EVIDENCE):
    return slide_guard(rows, evidence, overview="사업명: 관제 고도화", label="Ⅰ-1 관제")


# ---------------------------------------------------------------- 틀에서 나누기

def test_value_field_is_offered_only_when_a_kpi_slide_is_asked():
    def fields(*kinds):
        prompt = slide_write_prompt([row(n, kind) for n, kind in enumerate(kinds, 1)], unit={}, label="", overview="", glossary=[], evidence_block="")
        return set(prompt.json_schema["properties"]["slides"]["items"]["properties"]["items"]["items"]["properties"])
    assert fields("steps", "table") == {"title", "text"} and fields("steps", "kpi") == {"title", "text", "value"}


@pytest.mark.parametrize("leak", [': 3~6개 제목을 12자 이하로" "succeds', "S1,page 1", "해당 없음", "처음 보는 군더더기"])
def test_value_outside_kpi_never_reaches_the_slide(leak):
    """값 칸은 kpi 장표의 틀에만 있다. 무슨 말이 왔는지 보지 않고 받지 않는다. 제목·설명은 그대로다."""
    slides, _, _ = validate_written({"slides": [answer(1, items=[{**i, "value": leak} for i in STEPS])]}, [row(1)], EVIDENCE, set())
    assert [(i["title"], i["text"], i["value"]) for i in slides[1]["items"]] == [(i["title"], i["text"], None) for i in STEPS]


def test_kpi_slide_keeps_its_numbers():
    data = {"slides": [answer(1, visual="kpi", items=[item("관제", "", "24시간"), item("처리", "", "100건")])]}
    slides, flags, violations = validate_written(data, [row(1, "kpi")], EVIDENCE, set())
    assert slides[1]["visual"] == "kpi" and [i["value"] for i in slides[1]["items"]] == ["24시간", "100건"]
    assert flags[1] == [] and violations == []


# ---------------------------------------------------------------- 저장 전 검증

@pytest.mark.parametrize("text", [
    "각 설명을 30자 이하로 맞추었습니다.", "불편을 확인한 내용을 80자 이내로 정리합니다.",
    "값 8자 이하, 항목 제목 20자 이하를 지킨다.", "각 칸은 24자 이하로 제한했습니다.",
    "근거가 없는 항목은 지어내지 말고 표시했습니다."])
def test_guard_finds_what_was_copied_from_the_prompt(text):
    assert guard((row(1), row(2, "table"))).copied(text)


@pytest.mark.parametrize("text", [
    CLEAN_NOTES, "게시판 제목은 30자 이하로 제한합니다.", "주민번호 뒤 8자리는 저장하지 않습니다.", "제3자 제공 동의를 받습니다.",
    "사업 예산 안에서 단계별로 나눠 집행합니다.", "본문은 90자 이하로 발송합니다."])
def test_guard_keeps_real_content(text):
    """근거에 있는 글자 수, 지시문에 없던 글자 수, 비슷한 낱말은 내용이다."""
    assert not guard().copied(text)


def test_guard_follows_the_prompt_not_a_word_list():
    assert PromptGuard("각 장은 77자 이내로 쓴다", ()).copied("이 장은 77자 이내입니다")
    assert not PromptGuard("각 장은 55자 이내로 쓴다", ()).copied("이 장은 77자 이내입니다")


def written(*slides, rows=None):
    rows = rows or [row(s["slide_no"], s["visual"]) for s in slides]
    done = validate_written({"slides": list(slides)}, rows, EVIDENCE, set())
    return rows, done[0], done[1]


def test_clean_slides_are_not_asked_again_or_changed():
    rows, slides, flags = written(answer(1), answer(2))
    before = {no: dict(s) for no, s in slides.items()}
    separate_notes(slides, flags, rows, guard(rows), lambda *_: pytest.fail("다시 물으면 안 된다"))
    assert slides == before and flags == {1: [], 2: []}


def test_leaked_notes_are_rewritten_and_the_body_stays():
    rows, slides, flags = written(answer(1), answer(2, notes="각 설명을 30자 이하로 맞추었습니다."))
    body = [dict(i) for i in slides[2]["items"]]
    asked = []

    def again(leaked, notes):
        asked.append(([r["slide_no"] for r in leaked], notes))
        return written(answer(2, items=[item("다른", "본문")] * 3, notes="새 대본입니다."))[1:]
    separate_notes(slides, flags, rows, guard(rows), again)
    assert asked[0][0] == [2] and slides[2]["notes"] == "새 대본입니다."  # 섞인 장만 묻고 메모만 바꾼다
    assert slides[2]["items"] == body and flags == {1: [], 2: []}


@pytest.mark.parametrize("second", ["각 설명은 30자 이내입니다.", "", None])
def test_notes_still_leaking_are_withheld_and_marked(second):
    rows, slides, flags = written(answer(1, notes="각 설명을 30자 이하로 맞추었습니다."))
    separate_notes(slides, flags, rows, guard(rows), lambda *_: None if second is None else written(answer(1, notes=second))[1:])
    assert slides[1]["notes"] == "" and flags[1] == ["NOTES_WITHHELD"] and len(slides[1]["items"]) == 3


def test_leaked_body_is_replaced_or_not_saved():
    bad = [item("탐지", "설명 30자 이하"), *STEPS[1:]]
    rows, slides, flags = written(answer(1, items=bad), answer(2))
    separate_notes(slides, flags, rows, guard(rows), lambda *_: written(answer(1))[1:])
    assert slides[1]["items"][0]["text"] == "24시간 관제"
    rows, slides, flags = written(answer(1, items=bad), answer(2))
    separate_notes(slides, flags, rows, guard(rows), lambda *_: written(answer(1, items=bad))[1:])
    assert set(slides) == set(flags) == {2}  # 섞인 본문은 저장하지 않는다(빠진 장표로 처리: 이어서 작성)


def test_prompt_tells_where_each_kind_of_text_goes():
    prompt = slide_write_prompt([row(1)], unit={"title": "관제"}, label="Ⅰ-1", overview="", glossary=[], evidence_block="")
    assert prompt.prompt_version == "authoring-slide-write-v2" and "소리 내어 말할 문장만" in prompt.system


# ---------------------------------------------------------------- 문서에서 만든 PPT 구성(목차 세션이 아닌 경로)

DOCUMENT = {"title": "관제 고도화 제안", "coverage": [], "sections": [{"key": "a", "title": "관제", "paragraphs": [
    {"text": EVIDENCE["S1"], "refs": ["S1"]}]}]}


def test_plan_path_reports_and_separates_copied_instructions():
    slide = {**answer(1, notes="각 설명을 30자 이하로 맞추었습니다."), "headline": "관제를 24시간 이어 갑니다"}
    slides, violations = validate_plan({"slides": [slide]}, DOCUMENT, EVIDENCE)
    shown = next(s for s in slides if s["visual"] == "steps")
    assert shown["notes"] == "" and len(shown["items"]) == 3 and any("notes에 작성 지시" in v for v in violations)
    slides, _ = validate_plan({"slides": [{**slide, "notes": CLEAN_NOTES, "items": [item("탐지", "설명 30자 이하"), *STEPS[1:]]}]}, DOCUMENT, EVIDENCE)
    assert slides == []  # 본문에 섞인 구성은 쓰지 않는다(다시 묻고, 그래도면 문서에서 만든 기본 구성)
    prompt = slide_plan_prompt(DOCUMENT, style_profile=None, pattern_types=[])
    assert prompt.json_schema is AUTHORING_PLAN_SCHEMA and "소리 내어 말할 문장만" in prompt.system
