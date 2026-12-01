"""WO-N11 ③ 작업 5: 내장 시각 구성 틀(설계 §5.3-B2·G).

모든 내용 슬라이드는 글 상자 말고도 정보를 담은 도형·표·차트가 있어야 한다(`text` 제외). 좌표는 슬라이드 크기(4:3·16:9)에
비례하고 가장자리 여백 ≥ 457,200 EMU, 카드 간격은 274,320 EMU 하나다. 제목 밑 장식 줄·왼쪽 색 띠 카드는 없다.
"""
from __future__ import annotations

import pytest
from pptx import Presentation
from pptx.util import Emu

from daon2_user_api.authoring.pptx_layouts import DEFAULT_THEME, GAP, MARGIN, VISUALS, draw, pick_layout

_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
WIDE = (12192000, 6858000)
NARROW = (9144000, 6858000)


def item(title: str, text: str, value: str | None = None) -> dict:
    return {"title": title, "text": text, "value": value}


SPECS: dict[str, dict] = {
    "cover": {"headline": "다온 행정 정보 시스템 구축 사업 제안", "items": [item("", "다온 컨소시엄 · 2026년 12월")]},
    "agenda": {"headline": "제안은 다섯 부분으로 이루어집니다",
               "items": [item("", text) for text in ("사업 이해", "추진 전략", "수행 방법", "사업 관리", "지원 방안")]},
    "section": {"headline": "사업 이해", "items": [item("", "현황과 과제를 정리합니다")], "number": "01"},
    "cards": {"headline": "세 가지 강점으로 사업 위험을 줄입니다",
              "items": [item("빠른 착수", "계약 뒤 2주 안에 인력과 장비를 갖춰 시작합니다"),
                        item("검증된 인력", "같은 분야 사업을 5년 이상 수행한 인력이 맡습니다"),
                        item("안정 운영", "무중단 전환 계획으로 업무 중단 없이 옮깁니다"),
                        item("품질 관리", "단계마다 품질 점검표로 산출물을 확인합니다")]},
    "icon_rows": {"headline": "운영 지원은 세 갈래로 나눕니다",
                  "items": [item("상주 지원", "현장 담당자가 업무 시간에 바로 응대합니다"),
                            item("원격 지원", "원격 접속으로 장애를 30분 안에 살핍니다"),
                            item("정기 점검", "매월 한 번 성능과 보안을 점검합니다")]},
    "steps": {"headline": "여섯 단계로 차례대로 전환합니다",
              "items": [item(f"{n}단계 준비", "현황을 조사하고 전환 범위를 정합니다") for n in range(1, 7)]},
    "timeline": {"headline": "12개월 안에 모든 기능을 엽니다",
                 "items": [item(f"{m}월", "설계를 마치고 개발 환경을 엽니다") for m in (1, 3, 6, 9, 12)]},
    "compare": {"headline": "새 구조는 장애 복구 시간을 줄입니다",
                "items": [item("지금", "서버 한 대에 모든 기능이 모여 장애가 나면 전체가 멈춥니다"),
                          item("제안", "기능을 나눠 여러 서버에 두고 한 곳이 멈춰도 나머지는 계속 돕니다")]},
    "grid": {"headline": "네 영역을 나눠 맡습니다",
             "items": [item("기획", "요구사항을 정리합니다"), item("설계", "구조와 화면을 그립니다"),
                       item("개발", "기능을 만들고 시험합니다"), item("운영", "전환 뒤 안정화를 돕습니다")]},
    "kpi": {"headline": "처리 시간이 크게 줄었습니다",
            "items": [item("처리 시간 단축", "", "35%"), item("연간 절감", "", "12억"), item("만족도", "", "4.8")]},
    "table": {"headline": "단계별 산출물을 표로 정리합니다", "items": [],
              "table": {"columns": ["단계", "산출물", "기간"],
                        "rows": [["분석", "요구사항 정의서", "1개월"], ["설계", "설계서", "2개월"],
                                 ["개발", "소스·시험 결과", "6개월"]]}},
    "chart": {"headline": "이용자는 해마다 늘었습니다", "items": [item("", "3년 동안 이용자가 두 배가 됐습니다")],
              "chart": {"kind": "bar", "categories": ["2023", "2024", "2025"],
                        "series": [{"name": "이용자(만 명)", "values": [12, 18, 24]}]}},
    "requirements": {"headline": "요구사항을 모두 충족합니다",
                     "items": [item("SFR-001 회원 관리", "회원 가입·탈퇴 기능 제공"),
                               item("SFR-002 통계", "월별 통계 화면 제공")]},
    "text": {"headline": "이용자 중심으로 바꿉니다", "items": [item("", "모든 화면을 이용자 시험으로 고칩니다.")]},
}


def spec(visual: str) -> dict:
    data = {"visual": visual, "table": None, "chart": None, "notes": "", "refs": [], "continued": False}
    data.update(SPECS[visual])
    return data


def blank_slide(size: tuple[int, int] = WIDE):  # type: ignore[no-untyped-def]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Emu(size[0]), Emu(size[1])
    return prs, prs.slides.add_slide(prs.slide_layouts[6])


def drawn(visual: str, size: tuple[int, int] = WIDE, *, dark: bool = False):  # type: ignore[no-untyped-def]
    prs, slide = blank_slide(size)
    draw(slide, spec(visual), theme=dict(DEFAULT_THEME), dark=dark, size=size)
    return slide


def _local(element) -> str:  # type: ignore[no-untyped-def]
    return element.tag.split("}")[-1]


def _is_textbox(element) -> bool:  # type: ignore[no-untyped-def]
    return _local(element) == "sp" and element.find(f"{{{_P}}}nvSpPr/{{{_P}}}cNvSpPr").get("txBox") == "1"


def _prst(element) -> str | None:  # type: ignore[no-untyped-def]
    geom = element.find(f"{{{_P}}}spPr/{{{_A}}}prstGeom")
    return geom.get("prst") if geom is not None else None


def _visuals(slide) -> list:  # type: ignore[no-untyped-def]
    return [shape for shape in slide.shapes if not _is_textbox(shape._element)]


def _full_bleed(shape, size) -> bool:  # type: ignore[no-untyped-def]
    return shape.left == 0 and shape.top == 0 and shape.width == size[0] and shape.height == size[1]


def _fill(element) -> str | None:  # type: ignore[no-untyped-def]
    found = element.find(f"{{{_P}}}spPr/{{{_A}}}solidFill/{{{_A}}}srgbClr")
    return found.get("val") if found is not None else None


BUILTIN = [visual for visual in VISUALS if visual != "text"]


@pytest.mark.parametrize("visual", BUILTIN)
def test_each_builtin_type_draws_visual(visual: str) -> None:
    slide = drawn(visual)
    shapes = _visuals(slide)
    assert shapes, f"{visual}: 글 상자 말고는 아무것도 없다"
    texts = " ".join(shape.text_frame.text for shape in slide.shapes if shape.has_text_frame)
    if visual not in ("table", "chart", "requirements"):
        assert SPECS[visual]["headline"] in texts
    if visual == "table":
        assert any(shape.has_table for shape in shapes)
    if visual == "requirements":
        table = next(shape.table for shape in shapes if shape.has_table)
        assert table.cell(1, 0).text == "SFR-001 회원 관리" and table.cell(1, 1).text == "회원 가입·탈퇴 기능 제공"
    if visual == "chart":
        chart = next(shape.chart for shape in shapes if shape.has_chart)
        assert list(chart.plots[0].categories) == ["2023", "2024", "2025"]
    if visual in ("steps", "timeline", "icon_rows", "agenda"):
        # 덱 모티프: 강조색 번호 원
        circles = [shape for shape in shapes if _prst(shape._element) == "ellipse"]
        assert len(circles) == len(SPECS[visual]["items"])
        assert {_fill(shape._element) for shape in circles} == {DEFAULT_THEME["accent1"]}
        assert [shape.text_frame.text for shape in circles] == [str(n) for n in range(1, len(circles) + 1)]
    if visual in ("steps", "timeline"):
        arrows = [shape for shape in shapes if _local(shape._element) == "cxnSp"]
        assert len(arrows) == len(SPECS[visual]["items"]) - 1
        for arrow in arrows:
            assert arrow._element.find(f".//{{{_A}}}tailEnd").get("type") == "triangle"


def test_text_type_is_short_paragraph() -> None:
    slide = drawn("text")
    texts = [shape.text_frame.text for shape in slide.shapes if shape.has_text_frame]
    assert "모든 화면을 이용자 시험으로 고칩니다." in texts


def _runs(slide):  # type: ignore[no-untyped-def]
    for shape in slide.shapes:
        if shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                yield from paragraph.runs


def _rows(boxes, key):  # type: ignore[no-untyped-def]
    groups: dict[int, list] = {}
    for box in boxes:
        groups.setdefault(key(box), []).append(box)
    return groups.values()


@pytest.mark.parametrize("size", [NARROW, WIDE], ids=["4:3", "16:9"])
@pytest.mark.parametrize("visual", list(VISUALS))
def test_builtin_layouts_scale_to_4_3_and_16_9(visual: str, size: tuple[int, int]) -> None:
    slide = drawn(visual, size)
    width, height = size
    for shape in slide.shapes:
        if _full_bleed(shape, size):  # 표지·장 구분 배경판
            continue
        assert shape.left >= MARGIN and shape.top >= MARGIN, (visual, shape.name)
        assert shape.left + shape.width <= width - MARGIN, (visual, shape.name)
        assert shape.top + shape.height <= height - MARGIN, (visual, shape.name)
    # 카드(둥근 사각형) 사이 간격은 가로·세로 모두 274,320 하나
    cards = [shape for shape in slide.shapes if _prst(shape._element) == "roundRect"]
    if visual in ("cards", "grid", "kpi", "compare"):
        assert len(cards) == len(SPECS[visual]["items"])
        for row in _rows(cards, lambda box: box.top):
            row = sorted(row, key=lambda box: box.left)
            assert all(b.left - (a.left + a.width) == GAP for a, b in zip(row, row[1:])), visual
        for column in _rows(cards, lambda box: box.left):
            column = sorted(column, key=lambda box: box.top)
            assert all(b.top - (a.top + a.height) == GAP for a, b in zip(column, column[1:])), visual
        assert len({card.width for card in cards}) == 1
    # 글자: 최소 12pt, 제목은 본문(18pt)의 2배 이상
    sizes = [run.font.size.pt for run in _runs(slide) if run.font.size is not None]
    assert sizes and min(sizes) >= 12
    if visual not in ("cover", "section"):
        assert max(sizes) >= 36


def test_narrow_slide_rearranges_instead_of_shrinking() -> None:
    """4:3에서 카드 4장은 한 줄에 넣지 않고 2×2로 바꾼다(글자 크기는 그대로)."""
    wide = [s for s in drawn("cards", WIDE).shapes if _prst(s._element) == "roundRect"]
    narrow = [s for s in drawn("cards", NARROW).shapes if _prst(s._element) == "roundRect"]
    assert len({box.top for box in wide}) == 1
    assert len({box.top for box in narrow}) == 2
    body = {run.font.size.pt for run in _runs(drawn("cards", NARROW))}
    assert min(body) >= 18


def test_dark_background_uses_light_text_on_slide() -> None:
    slide = drawn("cards", dark=True)
    title = next(shape for shape in slide.shapes if shape.has_text_frame
                 and shape.text_frame.text == SPECS["cards"]["headline"])
    assert str(title.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FFFFFF"
    # 밝은 카드(lt2) 위 글자는 어두운 색
    body = next(shape for shape in slide.shapes if shape.has_text_frame
                and shape.text_frame.text == SPECS["cards"]["items"][0]["text"])
    assert str(body.text_frame.paragraphs[0].runs[0].font.color.rgb) != "FFFFFF"


def test_fill_under_30_percent_gets_white_text() -> None:
    for visual in ("cover", "section", "steps"):
        slide = drawn(visual)
        for shape in slide.shapes:
            fill = _fill(shape._element) if _local(shape._element) == "sp" else None
            if fill is None or not shape.has_text_frame or not shape.text_frame.text:
                continue
            from daon2_user_api.authoring.pptx_geometry import luminance
            if luminance(fill) < 0.30:
                assert all(str(run.font.color.rgb) == "FFFFFF" for p in shape.text_frame.paragraphs for run in p.runs)


def test_fonts_are_theme_fonts_only() -> None:
    for visual in BUILTIN:
        slide = drawn(visual)
        faces = {node.get("typeface") for node in slide._element.iter(f"{{{_A}}}latin", f"{{{_A}}}ea")}
        assert faces <= {"+mj-lt", "+mn-lt", "+mj-ea", "+mn-ea"}, (visual, faces)


@pytest.mark.parametrize("visual", BUILTIN)
def test_no_title_underline_or_left_stripe(visual: str) -> None:
    slide = drawn(visual)
    for shape in slide.shapes:
        element = shape._element
        if _local(element) == "cxnSp":
            # 선은 단계·타임라인을 잇는 화살표뿐(장식 줄 아님)
            assert element.find(f".//{{{_A}}}tailEnd") is not None, visual
            continue
        if _local(element) != "sp" or _is_textbox(element):
            continue
        assert not (shape.height < 72000 and shape.width > shape.height), f"{visual}: 가로 막대 {shape.name}"
        assert not (shape.width < 108000 and shape.height > 3 * shape.width), f"{visual}: 세로 띠 {shape.name}"
        assert _prst(element) not in ("line", "straightConnector1"), visual
    text = "".join(node.text or "" for node in slide._element.iter(f"{{{_A}}}t"))
    assert not any(ord(ch) >= 0x1F300 for ch in text)  # 이모지 없음


def _layout_ph_count(layout) -> int:  # type: ignore[no-untyped-def]
    return sum(1 for ph in layout.placeholders if ph.placeholder_format.type not in (16, 15, 13))  # 날짜·바닥글·번호 제외


def test_pick_layout_order() -> None:
    prs = Presentation()
    assert pick_layout(prs, "cover").name == "Title Slide"
    assert pick_layout(prs, "section").name == "Section Header"
    assert pick_layout(prs, "cards").name == "Blank"
    prs.slide_layouts.remove(prs.slide_layouts.get_by_name("Blank"))
    assert pick_layout(prs, "cards").name == "Title Only"
    prs.slide_layouts.remove(prs.slide_layouts.get_by_name("Title Only"))
    chosen = pick_layout(prs, "steps")
    assert _layout_ph_count(chosen) == min(_layout_ph_count(layout) for layout in prs.slide_layouts)


def test_builtin_without_blank_layout_removes_unused_placeholders() -> None:
    prs = Presentation()
    for name in ("Blank", "Title Only"):
        prs.slide_layouts.remove(prs.slide_layouts.get_by_name(name))
    layout = pick_layout(prs, "cards")
    slide = prs.slides.add_slide(layout)
    assert len(slide.placeholders) > 0
    draw(slide, spec("cards"), theme=dict(DEFAULT_THEME), dark=False, size=NARROW)
    assert len(slide.placeholders) == 0
    assert _visuals(slide)
