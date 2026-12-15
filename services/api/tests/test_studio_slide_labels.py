"""뜻이 틀린 항목 이름과 표에 보이는 근거 번호를 고친다(2026-12-15 내려받은 PPTX)."""
from __future__ import annotations

import json

import pytest

from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_slide_labels import with_true_labels
from daon2_user_api.studio_slide_plan import validate_v2
from test_studio_slide_plan import s

SOURCE = "답변 초안을 제시한다. 근거가 없으면 초안을 만들지 않아야 한다. 검수 완료 후 12개월 동안 무상 하자 보수를 제공한다."
TEXT = "근거가 없으면 답변 초안을 만들지 않습니다."


def item(title, text=TEXT, **more):
    return {"title": title, "text": text, "value": None, **more}


def asked(title, reply, text=TEXT, *, verdict="opposite", visual="hub", source=SOURCE):
    """(바뀐 이름, 보낸 요청 수)."""
    sent = []

    def ask(prompt):
        sent.append(json.loads(prompt.user))
        return None if reply is None else {"items": [{"id": "1:0", "verdict": verdict, "new_title": reply}]}
    out = with_true_labels([s("cover", "표지"), s(visual, "제목", items=[item(title, text), item("답변 초안 제시", "답변 초안을 제시합니다.")])], ask, source)
    return out[1]["items"][0]["title"], len(sent)


@pytest.mark.parametrize("new", ["근거 없으면 초안 안 만듦", "근거 없으면 만들지 않음", "근거 없으면 초안 만들지 않음"])
def test_소스에도_설명에도_없는_말이_든_이름은_물어서_설명의_말로_고친다(new):
    assert asked("근거 없으면 찬성", new) == (new, 1)


@pytest.mark.parametrize("title", ["근거 없으면 만들지 않음", "답변 초안", "초안 제시", ""])
def test_소스나_설명에_있는_말만_쓴_이름은_묻지_않는다(title):
    assert asked(title, "답변 초안") == (title, 0)


@pytest.mark.parametrize("reply", [None, "", "근거 없을 때 초안 금지", "근거 없으면 초안 만듦", "근거 없으면 답변 초안을 만들지 않습니다 정말로", "답변 초안 제시", "초안 3건 안 만듦 없으면"])
def test_답이_없거나_없는_말이거나_뜻이_뒤집히거나_길거나_겹치면_그대로_둔다(reply):
    assert asked("근거 없으면 찬성", reply) == ("근거 없으면 찬성", 1)


def test_맞다고_하면_그대로_두고_때를_나타내는_비교_장은_묻지_않는다():
    assert asked("근거 없으면 찬성", "근거 없으면 초안 안 만듦", verdict="ok") == ("근거 없으면 찬성", 1)
    assert asked("현재", "답변 초안", visual="before_after")[1] == asked("현재", "답변 초안", visual="compare")[1] == 0


@pytest.mark.parametrize("data", [{}, {"items": "x"}, {"items": [None, {"id": 3}, {"id": "9:9", "verdict": "opposite", "new_title": "초안"}, {"id": "1:0", "verdict": "opposite", "new_title": 5}]}, []])
def test_이상한_답에도_원래_장을_둔다(data):
    slides = [s("cover", "표지"), s("hub", "제목", items=[item("찬성")])]
    assert with_true_labels(slides, lambda prompt: data, SOURCE) == slides


@pytest.mark.parametrize("title", ["현재", "현재 처리 시간", "도입 이후", "목표 수준", "기존 문제점"])
def test_때나_기준을_나타내는_이름은_묻지_않는다(title):
    assert asked(title, "답변 초안") == (title, 0)


def table(columns, rows, source=SOURCE, refs=("S1",)):
    pack = ContextPack(tuple(Passage(r, "sv-1", "src-1", "a.pdf", None, "page", "1", None, source) for r in ("S1", "S3", "S4")), False, 1)
    plan = {"title": "t", "slides": [s("cover", "표지"), {**s("table", "표", items=[], refs=list(refs)), "table": {"columns": columns, "rows": rows}},
                                     s("cards", "카드", items=[item("가"), item("나")], refs=["S1"])]}
    return validate_v2(plan, pack)[0]["slides"][1]["table"]


def test_근거_번호만_든_열은_뺀다():
    assert table(["요구", "대응", "참고"], [["조회", "화면", "S3·S4"], ["검색", "가림", "[S3]"], ["초안", "표시", ""]]) == {
        "columns": ["요구", "대응"], "rows": [["조회", "화면"], ["검색", "가림"], ["초안", "표시"]]}


def test_다른_글과_섞인_열은_번호만_지운다():
    assert table(["요구", "비고"], [["조회", "S3, S4"], ["검색 [S3]", "관리자만"]])["rows"] == [["조회", ""], ["검색", "관리자만"]]


def test_소스에_적힌_기호나_없는_번호는_지우지_않는다():
    rows = [["가", "S3"], ["나", "S4"]]
    assert table(["모델", "등급"], rows, source=SOURCE + " 등급은 S3과 S4로 나눈다.")["rows"] == rows
    assert table(["모델", "등급"], [["가", "S7"], ["나", "S9"]])["rows"] == [["가", "S7"], ["나", "S9"]]
