"""긴 제목과 번호뿐인 이름표만 한 번 줄여 달라고 묻는다(2026-12-15 실제 화면)."""
from __future__ import annotations

import json

import pytest

from daon2_user_api.authoring.pptx_layouts import one_line_chars
from daon2_user_api.authoring.pptx_render import WIDE
from daon2_user_api.studio_slide_plan import validate_v2
from daon2_user_api.studio_slide_words import with_short_words
from test_studio_slide_plan import pack, s

LONG = "상담 이력 통합부터 규정 검색, 답변 초안 추천, 확인, 품질 관리, 개정 관리까지 여섯 기능으로 구성한다"
MIXED = "새솔복지공단 사업은 2024년 4월부터 10월까지 수행하고 총사업비는 910,000천원이다"


def asked(slides, reply, **more):
    """(바뀐 장, 보낸 요청들). reply는 {id: 글} 또는 None(실패)."""
    sent = []

    def shorten(prompt):
        sent.append(json.loads(prompt.user))
        return None if reply is None else {"items": [{"id": k, "text": v} for k, v in reply.items()]}
    return with_short_words(slides, shorten, **more), sent


def test_한_줄_제목만_있으면_묻지_않는다():
    slides = [s("cover", LONG), s("cards", "상담 처리 시간을 9분에서 6분으로 줄인다"), s("text", LONG, items=[])]
    assert asked(slides, {}) == (slides, [])


def test_두_줄_제목은_한_줄_글자_수를_일러_주고_줄인다():
    out, sent = asked([s("cover", "표지"), s("steps", LONG)], {"1:headline": "여섯 기능으로 상담을 한곳에 모은다"})
    assert out[1]["headline"] == "여섯 기능으로 상담을 한곳에 모은다"
    [[one]] = sent
    assert one["id"] == "1:headline" and 25 <= one["max_chars"] < len(LONG)
    assert one_line_chars(LONG[:one["max_chars"]], WIDE[0]) is None  # 일러 준 글자 수면 한 줄에 든다


@pytest.mark.parametrize("reply", [None, {}, {"1:headline": ""}, {"1:headline": LONG}, {"1:headline": "사업비 920,000천원으로 수행한다"},
                                   {"9:headline": "딴 장"}])
def test_답이_없거나_여전히_길거나_없던_숫자면_원래_제목을_둔다(reply):
    assert asked([s("cover", "표지"), s("cards", MIXED)], reply)[0][1]["headline"] == MIXED


def test_확정한_제목은_묻지_않는다():
    assert asked([s("cover", "표지"), s("cards", LONG)], {"1:headline": "짧게"}, headlines=False)[1] == []


def numbered(visual, titles, text="번째로 상담 이력을 한 화면에서 시간 순서로 보여 준다", value=None):
    return s(visual, "나", items=[{"title": t, "text": f"{t} {text}", "value": value} for t in titles])


@pytest.mark.parametrize("titles", [("1", "2단계", "3."), ("①", "②", "③"), ("(1)", "(2)", "(3)"), ("STEP 1", "제2단계", "3:")])
def test_번호뿐인_단계_이름은_설명으로_이름을_짓는다(titles):
    slide = numbered("steps", titles)
    out, sent = asked([s("cover", "표지"), slide], {"1:items.0.title": "이력 조회", "1:items.1.title": "이름표로 쓰기에는 너무 길어서 받지 않는 글",
                                                  "1:items.2.title": "3단계"})
    assert [item["title"] for item in out[1]["items"]] == ["이력 조회", "", ""] and len(sent[0]) == 3
    assert [item["text"] for item in out[1]["items"]] == [item["text"] for item in slide["items"]]


@pytest.mark.parametrize("titles", [("1", "점검", "3"), ("3", "10", "17"), ("3단계", "2단계", "1단계"), ("2024", "2025", "2026"), ("1월", "2월", "3월"), ("1",)])
def test_뜻이_있는_이름표는_그대로_둔다(titles):
    slides = [s("cover", "표지"), numbered("timeline", titles)]
    assert asked(slides, {}) == (slides, [])


def test_짧은_설명은_묻지_않고_이름으로_쓴다():
    rows = [{"title": str(i), "text": t, "value": v} for i, (t, v) in enumerate((("신청 접수", "9"), ("서류 심사", "6"), ("지급 완료", "3")), 1)]
    out, sent = asked([s("cover", "표지"), s("funnel", "나", items=rows)], {})
    assert sent == [] and [(i["title"], i["text"], i["value"]) for i in out[1]["items"]] == [
        ("신청 접수", "", "9"), ("서류 심사", "", "6"), ("지급 완료", "", "3")]


def test_값이_있는_항목은_이름을_못_받아도_설명이_장에_남는다():
    slide = numbered("funnel", ("1", "2", "3"), value="9건")
    assert [i["title"] for i in asked([s("cover", "표지"), slide], None)[0][1]["items"]] == [i["text"] for i in slide["items"]]


def test_제목의_단위가_바뀐_답은_받지_않는다():
    assert asked([s("cover", "표지"), s("cards", MIXED)], {"1:headline": "총사업비는 910,000원이다"})[0][1]["headline"] == MIXED
    assert asked([s("cover", "표지"), s("cards", MIXED)], {"1:headline": "총사업비는 910,000천원이다"})[0][1]["headline"] != MIXED


@pytest.mark.parametrize("visual", ["cards", "kpi", "steps", "chart", "hub"])
def test_항목_없이_표만_있는_장은_표로_그린다(visual):
    slide = {**s(visual, "가", items=[]), "table": {"columns": ["가", "나"], "rows": [["1", "2"]]}}
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"]))
    assert body["slides"][1]["visual"] == "table" and body["slides"][1]["table"]["rows"] == [["1", "2"]]


@pytest.mark.parametrize("value, visual", [(12, "chart"), (77, "text")])
def test_항목_없이_차트만_있는_장은_근거에_있는_숫자면_차트로_그린다(value, visual):
    slide = {**s("cards", "가", items=[]), "chart": {"kind": "bar", "categories": ["참여율"], "series": [{"name": "%", "values": [value]}]}}
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide, s("cards", "나")]}, pack(["S1"]))
    assert [one["visual"] for one in body["slides"] if one["headline"] == "가"] in ([visual], [])


@pytest.mark.parametrize("visual", ["kpi", "matrix", "cards", "steps", "agenda", "table", "chart", "hub", "before_after"])
def test_비운_장은_제목을_크게_보이는_장으로_바꾼다(visual):
    for rows in ([], [{"title": "", "text": "", "value": None}]):
        body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s(visual, "처리 시간을 줄인다", items=rows)]}, pack(["S1"]))
        assert body["slides"][0]["visual"] == "cover"
        assert (body["slides"][1]["visual"], body["slides"][1]["items"]) == ("text", [])


def test_장_구분은_항목이_없어도_그대로_둔다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("section", "2부", items=[])]}, pack(["S1"]))
    assert body["slides"][1]["visual"] == "section"


def test_표만_있는_장은_그대로_둔다():
    table = {**s("table", "표", items=[]), "table": {"columns": ["가", "나"], "rows": [["1", "2"]]}}
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), table]}, pack(["S1"]))
    assert body["slides"][1]["visual"] == "table" and body["slides"][1]["table"]["rows"]
