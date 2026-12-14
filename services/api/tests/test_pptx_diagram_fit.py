"""도식이 지시문이 권하는 제목·이름표 길이에서 실제 맞추기 경로(fit_plan + 스튜디오 렌더)를 지나도 16:9 한 장의 도식으로
남는가. 들어갔다고 보고만 하고 잘리거나 겹치는 일이 없는지, 글자가 최소 크기 이상인지도 실제 도형으로 본다."""
from __future__ import annotations

import io

import pytest
from pptx import Presentation

from daon2_user_api.authoring.pptx_layouts import BODY_PT, MARGIN
from daon2_user_api.authoring.slide_plan import fit_plan, value_in_title
from daon2_user_api.studio_slide_plan import DIAGRAM_ITEMS
from daon2_user_api.studio_slide_render import FIT, deck_pptx
from test_pptx_diagrams import _is_textbox, _overlaps, _prst

HEAD = "작은 도서관이 함께 만드는 동네 돌봄과 배움의 선순환 구조가 주민 참여로 해마다 넓어진다"
LABELS = {6: ["신청서 접수", "서류 심사중", "현장 확인차", "대상자 선정", "지원금 지급", "사후 점검일"],
          12: ["온라인 신청서 접수하기", "제출 서류 꼼꼼히 심사", "현장 방문 확인과 면담", "지원 대상자 최종 선정",
               "분기별 지원금 나눠 지급", "일 년 뒤 사후 점검하기"]}
VALUES = ["1,200명", "900명", "640명", "410명", "150명", "90명"]
DRAWS_VALUE = {"funnel", "before_after"}
CASES = [(visual, count) for visual, (low, high) in DIAGRAM_ITEMS.items() for count in range(low, high + 1)]


def diagram(visual: str, count: int, head: int, label: int) -> dict:
    items = [{"title": LABELS[label][i], "text": "접수일부터 사흘 안에 담당자가 확인하고 알린다", "icon": "users",
              "value": VALUES[i] if visual in DRAWS_VALUE else None} for i in range(count)]
    return {"visual": visual, "headline": HEAD[:head].strip(), "items": items, "table": None, "chart": None, "notes": "",
            "refs": [], "continued": False, "center": "돌봄 배움", "axes": ["이용 효과", "운영 비용"]}


@pytest.mark.parametrize("label", [6, 12])
@pytest.mark.parametrize("head", [14, 24, 30, 36])
@pytest.mark.parametrize("visual,count", CASES)
def test_diagram_stays_whole_at_recommended_lengths(visual: str, count: int, head: int, label: int) -> None:
    slide = diagram(visual, count, head, label)
    fitted, remaining = fit_plan([slide], None, **FIT)
    assert [(s["visual"], len(s["items"])) for s in fitted] == [(visual, count)] and remaining == []
    content, overflow = deck_pptx({"title": "", "slides": fitted})
    assert overflow == []
    prs = Presentation(io.BytesIO(content))
    shapes = list(prs.slides[0].shapes)
    texts = [s for s in shapes if s.has_text_frame and s.text_frame.text.strip()]
    seen = " ".join(s.text_frame.text for s in texts)
    assert all(item["title"] in seen and (item["value"] or "") in seen for item in slide["items"])
    for shape in shapes:
        assert shape.left >= MARGIN and shape.left + shape.width <= prs.slide_width - MARGIN, shape.name
        assert shape.top >= MARGIN and shape.top + shape.height <= prs.slide_height - MARGIN, shape.name
    for shape in texts:
        assert all(run.font.size.pt >= BODY_PT for p in shape.text_frame.paragraphs for run in p.runs), shape.text_frame.text
    solid = [s for s in shapes if _is_textbox(s) or _prst(s) == "ellipse"]
    for index, a in enumerate(solid):
        for b in solid[index + 1:]:
            assert not _overlaps(a, b), (a.text_frame.text, b.text_frame.text)


@pytest.mark.parametrize("center", ["돌봄 배움", "가나다라마바사아"])
@pytest.mark.parametrize("visual,count", [("pyramid", 5), ("hub", 5), ("cycle", 6)])
def test_unbroken_labels_stay_whole(visual: str, count: int, center: str) -> None:
    """빈칸이 없어 글자 단위로 꺾이는 이름표와 가장 긴(8자) 가운데 말도 두 줄 제목 아래 들어간다."""
    slide = {**diagram(visual, count, 36, 12), "center": center}
    slide["items"] = [{**item, "title": "가나다라마바사아자차카타"} for item in slide["items"]]
    fitted, remaining = fit_plan([slide], None, **FIT)
    assert [s["visual"] for s in fitted] == [visual] and remaining == []


# ---------------------------------------------------------------- 그래도 넘쳐 카드가 될 때 값은 장에 남는다

LONG = "주민이 직접 참여해 신청부터 사후 점검까지 함께 확인하는 길고 자세한 단계 이름표 " * 2


def _drawn(slides: list[dict]) -> str:
    """노트가 아니라 장 위에 보이는 글 전부."""
    prs = Presentation(io.BytesIO(deck_pptx({"title": "", "slides": slides})[0]))
    return "\n".join(s.text_frame.text for slide in prs.slides for s in slide.shapes if s.has_text_frame)


@pytest.mark.parametrize("split", [True, False])
@pytest.mark.parametrize("visual,count", [("funnel", 5), ("before_after", 2)])
def test_overflowing_value_diagram_keeps_values_on_slide(visual: str, count: int, split: bool) -> None:
    slide = diagram(visual, count, 36, 12)
    slide["items"][0]["title"] = LONG * (1 if visual == "funnel" else 4)
    fitted, _ = fit_plan([slide], None, split=split, **FIT)
    assert visual not in {s["visual"] for s in fitted}
    seen = _drawn(fitted)
    assert [seen.count(value) for value in VALUES[:count]] == [1] * count
    assert all(not item["value"] for s in fitted for item in s["items"])


@pytest.mark.parametrize("title,value,expected", [
    ("신청", "500가구", "신청 500가구"), ("신청 500가구", "500가구", "신청 500가구"), ("신청 500 가구", "500가구", "신청 500 가구"),
    ("신청 1,500가구", "500가구", "신청 1,500가구 500가구"), ("신청, 500가구", "500가구", "신청, 500가구"),
    ("500명대 신청", "50", "500명대 신청 50"), ("", "500가구", "500가구"), ("신청", None, "신청")])
def test_value_goes_into_title_once(title: str, value: str | None, expected: str) -> None:
    item = {"title": title, "text": "설명", "value": value, "icon": "users"}
    assert value_in_title(item) == {"title": expected, "text": "설명", "value": None, "icon": "users"}
