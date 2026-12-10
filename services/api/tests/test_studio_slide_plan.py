"""스튜디오 슬라이드 v2 계획 검증(슬라이드·동영상 디자인 1단계 작업 1)."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_slide_plan import SCHEMA_NAME, is_v2, plan_prompt, validate_v2
from daon2_user_api.studio_workspace import StudioError


def pack(refs, text="가상 도서관은 무인 대출 기기를 운영한다. 참여율 12%"):
    return ContextPack(tuple(Passage(r, "sv-1", "src-1", "a.txt", None, "page", "1", None, text) for r in refs), False, 1)


def s(visual, headline, *, items=None, refs=None):
    if items is None:
        items = [{"title": "가", "text": "무인 대출 기기", "value": None}, {"title": "나", "text": "회원증 인식", "value": None},
                 {"title": "다", "text": "반납함 운영", "value": None}]
    return {"visual": visual, "headline": headline, "items": items, "table": None, "chart": None, "notes": "노트",
            "refs": ["S1"] if refs is None else refs}


def test_첫_장은_표지로_고정한다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cards", "가"), s("steps", "나")]}, pack(["S1"]))
    assert body["slides"][0]["visual"] == "cover"


def test_모르는_근거_번호는_버리고_모두_없으면_경고():
    body, warnings, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("cards", "가", refs=["S9"]),
                                                               s("cards", "나")]}, pack(["S1"]))
    assert body["slides"][1]["refs"] == []
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


def test_kpi_숫자가_근거에_없으면_값을_지운다():
    slide = s("kpi", "가", items=[{"title": "참여", "text": "기관", "value": "37%"}, {"title": "참여율", "text": "이용자", "value": "12%"}])
    body, warnings, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"]))
    values = [item["value"] for item in body["slides"][1]["items"]]
    assert values == [None, "12%"]
    assert any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)


def test_정해진_구성이_아니면_cards로_바꾼다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("bogus", "가")]}, pack(["S1"]))
    assert body["slides"][1]["visual"] == "cards"


def test_장_수가_하한보다_적으면_STUDIO_VALIDATION_FAILED():
    with pytest.raises(StudioError) as error:
        validate_v2({"title": "T", "slides": [s("cover", "표지")]}, pack(["S1"]))
    assert error.value.code == "STUDIO_VALIDATION_FAILED"


def test_요청문에는_장_수와_글머리표_금지가_들어간다():
    text = plan_prompt("발표 자료 슬라이드 6장")
    assert "발표 자료 슬라이드 6장" in text and "글머리표" in text


def test_is_v2는_스키마_이름으로_판단한다():
    assert is_v2({"schema": SCHEMA_NAME}) and not is_v2({"schema": "studio.slides.v1"}) and SCHEMA_NAME == "studio.slides.v2"
