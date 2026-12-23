"""문장 중간에서 잘린 장표: 칸에 들어가는 글은 자르지 않고, 더 긴 글은 그 글만 짧게 다시 받는다. 숫자는 가운데서 자르지 않는다."""
import json
from types import SimpleNamespace

import pytest
from pptx import Presentation

from daon2_user_api.authoring.pptx_layouts import draw
from daon2_user_api.authoring.slide_capacity import WIDE, item_limits, item_room
from daon2_user_api.authoring.storyline import CUT_FLAG, SHORTENED_FLAG, _shorten, validate_written
from test_authoring_storyline import SlideLlm, item, ppt_session, row, run

HEAD = "이중화로 서비스 중단을 막습니다"
EVIDENCE = {"S1": "사업비 3억 6,000만원, 투입 인력 6명, 사업 기간 2027년 3월 1일부터 8월 31일까지, 선금 30%"}


def one(kind, items, table=None):
    data = {"slides": [{"slide_no": 1, "refs": ["S1"], "items": items, "table": table, "chart": None, "notes": ""}]}
    slides, flags, _ = validate_written(data, [row(1, HEAD, kind)], EVIDENCE, set(), size=WIDE)
    return slides[1], flags[1]


def test_a_sentence_that_fits_the_box_is_kept_whole():
    text = "요청이 들어오면 우선순위를 확인해 접수하고 상주 인력이 처리합니다."  # 예산 30자를 조금 넘는다
    assert item_limits("steps", 3, WIDE)["text"] < len(text) <= item_room("steps", 3, WIDE)["text"]
    slide, flags = one("steps", [item("접수", text), item("처리", "상주 처리"), item("보고", "주간 보고")])
    assert slide["items"][0]["text"] == text and CUT_FLAG not in flags


@pytest.mark.parametrize("size", [WIDE, (9_144_000, 6_858_000)])
@pytest.mark.parametrize("kind,count", [("steps", 6), ("steps", 3), ("cards", 4), ("grid", 4), ("icon_rows", 4), ("compare", 2), ("timeline", 6), ("text", 1)])
def test_the_room_really_fits_the_box(kind, count, size):
    room = item_room(kind, count, size)
    text = "시스템 통합 운영 관리 방안을 수립하고 데이터 연계 품질을 확보하여 업무 처리 시간을 줄입니다 " * 4
    items = [{"title": ("통합 운영 관리 데이터 연계 품질 " * 2)[:room.get("title", 0)], "text": text[index * 5:][:room["text"]], "value": None} for index in range(count)]
    prs = Presentation()
    prs.slide_width, prs.slide_height = size
    assert draw(prs.slides.add_slide(prs.slide_layouts[6]), {"visual": kind, "headline": HEAD, "items": items}, theme={}, dark=False, size=size)


@pytest.mark.parametrize("count", [1, 2, 3, 4])
@pytest.mark.parametrize("value", ["3억 6,000만원", "2027.3.1~8.31", "12억 3,456만원"])
def test_a_long_amount_stays_whole_on_a_number_card(value, count):
    items = [item("총 사업비", "", value), item("투입 인력", "", "6명"), item("선금", "", "30%"), item("상주", "", "6개월")][:count]
    prs = Presentation()
    prs.slide_width, prs.slide_height = WIDE
    assert draw(prs.slides.add_slide(prs.slide_layouts[6]), {"visual": "kpi", "headline": HEAD, "items": items}, theme={}, dark=False, size=WIDE)


def test_the_budget_is_not_cut_to_a_wrong_number():
    slide, flags = one("kpi", [item("총 사업비", "", "3억 6,000만원"), item("투입 인력", "", "6명")])
    assert slide["visual"] == "kpi" and slide["items"][0]["value"] == "3억 6,000만원" and CUT_FLAG not in flags


def test_a_sentence_sent_as_a_value_becomes_a_card():
    slide, _ = one("kpi", [item("사업 기간", "", "2027년 3월 1일부터 8월 31일까지"), item("투입 인력", "", "6명")])
    assert slide["visual"] == "cards" and "2027년 3월 1일부터 8월 31일까지" in slide["items"][0]["text"] and "6명" in slide["items"][1]["text"]


@pytest.mark.parametrize("text,limit,kept", [
    ("총사업비 3억 6,000만원 배분", 11, "총사업비"), ("사업 기간 2027년 3월 1일~8월 31일 상주", 15, "사업 기간"),
    ("처리 시간 40분 → 10분 단축", 10, "처리 시간"), ("투입 인력 6명 상주 운영", 11, "투입 인력 6명 상주")])
def test_cutting_never_splits_an_amount(text, limit, kept):
    assert _shorten(text, limit)[0] == kept


LONG = "투입 인력이 상주하며 접수부터 처리와 결과 보고까지 모든 요청을 빠짐없이 맡아 업무 공백이 생기지 않게 꾸준히 운영하고 매주 개선 사항을 함께 정리해 나가는 체계를 만듭니다"


class Wordy(SlideLlm):
    """첫 장표의 설명을 늘 길게 쓰는 모델. short는 줄이기 요청의 답."""

    def __init__(self, short="투입 인력이 상주하며 모든 요청을 처리합니다.", cell=False):
        super().__init__()
        self.short, self.cell, self.asked = short, cell, []

    def generate(self, context, prompt, cancel_check=None):
        if prompt.schema_name == "authoring_slide_shorten":
            self.prompts.append(prompt)
            self.asked.append(json.loads(prompt.user))
            return SimpleNamespace(data={"items": [{"id": part["id"], "text": self.short} for part in self.asked[-1]]}, usage={}, model_id="m",
                                   provider_code="CUSTOM", connection_short_code="MS")
        found = super().generate(context, prompt, cancel_check)
        if prompt.schema_name == "authoring_slide_write":
            for slide in found.data["slides"]:
                if slide["slide_no"] == 1:
                    slide["items"][0]["text"] = LONG
        return found


def first(llm):
    return run(ppt_session(), llm).session["units"][0]["slides"][0]


def test_text_too_long_for_the_box_is_shortened_by_the_model():
    llm = Wordy()
    got = first(llm)
    assert got["slide"]["items"][0]["text"] == llm.short and CUT_FLAG not in got["flags"] and SHORTENED_FLAG in got["flags"]
    assert [part["text"] for part in llm.asked[0]] == [LONG]  # 잘릴 글만 묻는다
    assert not any(key.startswith("_") for key in got["slide"])  # 작업용 칸은 저장하지 않는다


@pytest.mark.parametrize("short", ["", LONG, "투입 인력 9명이 상주합니다."])
def test_a_bad_short_answer_is_not_used(short):
    got = first(Wordy(short=short))
    assert CUT_FLAG in got["flags"] and LONG.startswith(got["slide"]["items"][0]["text"]) and not any(key.startswith("_") for key in got["slide"])
