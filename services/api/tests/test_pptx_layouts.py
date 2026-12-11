"""WO-N11 ③ 작업 5: 내장 시각 구성 틀(설계 §5.3-B2·G).

모든 내용 슬라이드는 글 상자 말고도 정보를 담은 도형·표·차트가 있어야 한다(`text` 제외). 좌표는 슬라이드 크기(4:3·16:9)에
비례하고 가장자리 여백 ≥ 457,200 EMU, 카드 간격은 274,320 EMU 하나다. 제목 밑 장식 줄·왼쪽 색 띠 카드는 없다.
"""
from __future__ import annotations

import pytest
from pptx import Presentation
from pptx.util import Emu

from daon2_user_api.authoring.pptx_layouts import (DEFAULT_THEME, GAP, MARGIN, REVEAL_VISUALS, VISUALS, draw,
                                                    pick_layout)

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
    # kpi 숫자 카드 배치를 보는 예시다. % 항목이 하나면 숫자 그림(도넛)이 되므로(설계 3.2) 그림 조건에 맞지 않는 값을 쓴다.
    # 숫자 그림은 test_pptx_figures.py가 본다(옛 값 35%·12억·4.8도 그곳 donut_cards 예시로 시험한다).
    "kpi": {"headline": "처리 시간이 크게 줄었습니다",
            "items": [item("처리 시간 단축", "", "3일"), item("연간 절감", "", "12억"), item("만족도", "", "4.8")]},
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
    # 도식 7종(pptx_diagrams, VISUALS 밖이지만 REVEAL_VISUALS에 든다)
    "cycle": {"headline": "한 해가 다시 처음으로 돌아옵니다", "center": "1년",
              "items": [item(t, "") for t in ("씨앗 심기", "가꾸기", "수확", "나눔", "퇴비")]},
    "funnel": {"headline": "신청 500가구 중 150가구가 이어갑니다",
               "items": [item("신청", "", "500"), item("선정", "", "200"), item("1년 지속", "", "150")]},
    "pyramid": {"headline": "기반 위에 서비스를 쌓습니다",
                "items": [item(t, "") for t in ("서비스", "플랫폼", "데이터", "기반 시설")]},
    "hierarchy": {"headline": "사업단은 네 팀으로 나뉩니다",
                  "items": [item(t, "") for t in ("사업단", "기획팀", "개발팀", "운영팀", "품질팀")]},
    "hub": {"headline": "플랫폼 하나로 네 기관을 잇습니다", "center": "플랫폼",
            "items": [item(t, "") for t in ("시청", "학교", "병원", "복지관")]},
    "matrix": {"headline": "비용과 효과로 네 과제를 나눕니다", "axes": ["비용", "효과"],
               "items": [item(t, "") for t in ("우선 추진", "검토", "빠른 성과", "보류")]},
    "before_after": {"headline": "처리 기간이 줄었습니다",
                     "items": [item("지금", "서류를 직접 냅니다", "7일"), item("바뀐 뒤", "온라인으로 냅니다", "1일")]},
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
    if visual == "cover":  # 표지는 슬라이드 배경(dk2)을 칠한다(전체 상자는 마스터 로고를 가린다)
        assert slide._element.find(f"{{{_P}}}cSld/{{{_P}}}bg/{{{_P}}}bgPr/{{{_A}}}solidFill") is not None
        assert not any(_full_bleed(shape, WIDE) for shape in slide.shapes)
    else:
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
        # 한 줄이면 n−1개, 두 줄·두 열로 나누면 줄·열 안에서만 잇는다(n−2개)
        assert len(SPECS[visual]["items"]) - 2 <= len(arrows) <= len(SPECS[visual]["items"]) - 1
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
    """4:3에서 카드 4장은 한 줄에 넣지 않고 2×2로 바꾼다(글자 크기는 그대로). 16:9 카드 3장은 한 줄."""
    prs, slide = blank_slide(WIDE)
    three = {**spec("cards"), "items": SPECS["cards"]["items"][:3]}
    draw(slide, three, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
    wide = [s for s in slide.shapes if _prst(s._element) == "roundRect"]
    narrow = [s for s in drawn("cards", NARROW).shapes if _prst(s._element) == "roundRect"]
    assert len(wide) == 3 and len({box.top for box in wide}) == 1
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


# ---------------------------------------------------------------- 검토 반영: 화면 균형·세로 흐름·좁은 칸·표 열 폭·차트 설명

BLOCK_TYPES = [v for v in VISUALS if v not in ("cover", "section")]


def _title_shape(slide, headline: str):  # type: ignore[no-untyped-def]
    return next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == headline and s.top == MARGIN)


def _sizes(element) -> list[float]:  # type: ignore[no-untyped-def]
    return [int(node.get("sz")) / 100 for node in element.iter(f"{{{_A}}}rPr") if node.get("sz")]


@pytest.mark.parametrize("size", [NARROW, WIDE], ids=["4:3", "16:9"])
@pytest.mark.parametrize("visual", BLOCK_TYPES)
def test_body_block_is_balanced_and_body_18_to_24(visual: str, size: tuple[int, int]) -> None:
    slide = drawn(visual, size)
    title = _title_shape(slide, SPECS[visual]["headline"])
    area_top, area_bottom = title.top + title.height + GAP, size[1] - MARGIN
    block = [s for s in slide.shapes if s.shape_id != title.shape_id]
    top = min(s.top for s in block)
    bottom = max(s.top + s.height for s in block)
    assert bottom <= area_bottom
    above, below = top - area_top, area_bottom - bottom
    assert abs(above - below) <= 0.15 * (area_bottom - area_top), (visual, above, below)
    # 본문(라벨 14~16pt·숫자 강조 60pt 이상 제외)은 18~24pt, 제목은 본문의 2배 이상
    sizes = [pt for shape in block for pt in _sizes(shape._element)]
    body = [pt for pt in sizes if 18 <= pt < 60 or pt < 14]
    title_pt = _sizes(title._element)[0]
    assert title_pt == (40 if size == WIDE else 36)  # 덱 단위 제목 크기
    if visual == "text":  # 핵심 메시지 예외: 28pt, 본문 영역 폭 80% 안, 가운데
        (box,) = block
        assert set(sizes) == {28.0}
        assert box.width <= 0.8 * (size[0] - 2 * MARGIN) + 1
        assert abs((box.left + box.width / 2) - size[0] / 2) <= 1
        return
    if visual == "kpi":  # 숫자 강조 60~72pt + 라벨 14~16pt뿐
        assert all(60 <= pt <= 72 or 14 <= pt <= 16 for pt in sizes), sizes
        return
    assert body and all(18 <= pt <= 24 for pt in body), (visual, body)
    assert title_pt >= 2 * min(body)


def _rect(shape) -> tuple[int, int, int, int]:  # type: ignore[no-untyped-def]
    return shape.left, shape.top, shape.left + shape.width, shape.top + shape.height


def _overlaps(a, b) -> bool:  # type: ignore[no-untyped-def]
    ax1, ay1, ax2, ay2 = _rect(a)
    bx1, by1, bx2, by2 = _rect(b)
    return min(ax2, bx2) > max(ax1, bx1) and min(ay2, by2) > max(ay1, by1)


def _assert_no_overlap(slide) -> None:  # type: ignore[no-untyped-def]
    parts = [s for s in slide.shapes if _is_textbox(s._element) or _prst(s._element) == "ellipse"]
    for index, a in enumerate(parts):
        for b in parts[index + 1:]:
            assert not _overlaps(a, b), (a.name, _rect(a), b.name, _rect(b))


TWO_LINE = "기존 시스템을 멈추지 않고 여섯 단계로 차례대로 전환합니다"
THREE_LINE = "기존 시스템을 멈추지 않고 여섯 단계로 차례대로 새 시스템으로 안전하게 옮겨 전환합니다"


@pytest.mark.parametrize("size", [NARROW, WIDE], ids=["4:3", "16:9"])
@pytest.mark.parametrize("visual", ["steps", "timeline", "icon_rows", "agenda", "cards", "kpi", "grid", "compare"])
def test_long_headline_stays_inside_without_overlap(visual: str, size: tuple[int, int]) -> None:
    prs, slide = blank_slide(size)
    draw(slide, {**spec(visual), "headline": TWO_LINE}, theme=dict(DEFAULT_THEME), dark=False, size=size)
    for shape in slide.shapes:
        assert shape.left >= MARGIN and shape.top >= MARGIN, (visual, shape.name)
        assert shape.left + shape.width <= size[0] - MARGIN, (visual, shape.name)
        assert shape.top + shape.height <= size[1] - MARGIN, (visual, shape.name, shape.top + shape.height)
    _assert_no_overlap(slide)


def test_three_line_headline_steps_do_not_overlap() -> None:
    prs, slide = blank_slide(NARROW)
    draw(slide, {**spec("steps"), "headline": THREE_LINE}, theme=dict(DEFAULT_THEME), dark=False, size=NARROW)
    title = _title_shape(slide, THREE_LINE)
    assert title.height <= round(36 * 1.32 * 3 * 12700) + 91440  # 제목 높이 상한(세 줄)
    _assert_no_overlap(slide)
    assert len([s for s in slide.shapes if _prst(s._element) == "ellipse"]) == 6


@pytest.mark.parametrize("visual,size", [("steps", WIDE), ("steps", NARROW), ("timeline", NARROW),
                                         ("timeline", WIDE)])
def test_flow_text_boxes_hold_at_least_8_chars_per_line(visual: str, size: tuple[int, int]) -> None:
    from daon2_user_api.authoring.pptx_layouts import FLOW_MIN_CHARS

    assert FLOW_MIN_CHARS >= 8
    slide = drawn(visual, size)
    title = _title_shape(slide, SPECS[visual]["headline"])
    boxes = [s for s in slide.shapes if _is_textbox(s._element) and s.text_frame.text and s.shape_id != title.shape_id]
    body_pt = min(_sizes(box._element)[0] for box in boxes)
    for box in boxes:  # 원 아래·옆 글 상자는 본문 8자 이상이 한 줄에 든다
        assert box.width - 2 * 91440 >= FLOW_MIN_CHARS * body_pt * 12700, (visual, box.text_frame.text)


def test_table_columns_follow_text_length() -> None:
    from daon2_user_api.authoring.pptx_layouts import TABLE_MIN_RATIO, column_widths

    data = {**spec("table"), "table": {"columns": ["번호", "내용", "기간"],
                                       "rows": [["1", "요구사항 정의서와 화면 설계서를 함께 냅니다", "1개월"],
                                                ["2", "소스 코드와 시험 결과 보고서", "2개월"]]}}
    prs, slide = blank_slide(WIDE)
    draw(slide, data, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
    table = next(s for s in slide.shapes if s.has_table)
    widths = [column.width for column in table.table.columns]
    assert widths[1] > widths[2] and widths[1] > widths[0]
    assert sum(widths) == table.width
    assert min(widths) >= TABLE_MIN_RATIO * table.width - 1
    # 열이 너무 많아 최소 폭 합이 넘치면 똑같이
    assert len(set(column_widths(["a"] * 9, [["x"] * 9], 1000000))) <= 2


def test_chart_note_fits_content_and_centers_on_chart() -> None:
    slide = drawn("chart")
    chart = next(s for s in slide.shapes if s.has_chart)
    note = next(s for s in slide.shapes if _prst(s._element) == "roundRect")
    assert note.height < chart.height / 2
    assert abs((note.top + note.height / 2) - (chart.top + chart.height / 2)) <= 1


# ---------------------------------------------------------------- 재검토 반영: 넘침 신호·여백 자르기·덱 단위 제목

LONG_ITEMS = [{"title": f"{n}단계 준비 작업", "text": "현황을 조사하고 전환 범위를 정한 뒤 담당자와 일정을 확정합니다",
               "value": None} for n in range(1, 7)]


@pytest.mark.parametrize("size", [NARROW, WIDE], ids=["4:3", "16:9"])
@pytest.mark.parametrize("visual", BLOCK_TYPES)
@pytest.mark.parametrize("long_items", [False, True], ids=["std", "long"])
def test_every_shape_stays_inside_margins_or_reports_overflow(visual: str, size: tuple[int, int],
                                                               long_items: bool) -> None:
    data = {**spec(visual), "headline": THREE_LINE}
    if long_items and visual in ("steps", "timeline", "icon_rows", "cards", "agenda"):
        data["items"] = LONG_ITEMS[:4] if visual in ("cards", "icon_rows") else LONG_ITEMS
    prs, slide = blank_slide(size)
    fits = draw(slide, data, theme=dict(DEFAULT_THEME), dark=False, size=size)
    assert isinstance(fits, bool)
    for shape in slide.shapes:  # 들어가든 못 들어가든(못 들어가면 잘라서) 모든 도형이 여백 안
        assert shape.left >= MARGIN and shape.top >= MARGIN, (visual, shape.name)
        assert shape.left + shape.width <= size[0] - MARGIN, (visual, shape.name)
        assert shape.top + shape.height <= size[1] - MARGIN, (visual, shape.name, shape.top + shape.height)
    if fits:
        _assert_no_overlap(slide)


def test_three_line_headline_long_steps_report_overflow() -> None:
    """메인 재현(edge3): 4:3·세 줄 헤드라인·긴 설명 6단계는 어떤 배치로도 안 들어간다 → False, 그래도 여백 안."""
    prs, slide = blank_slide(NARROW)
    fits = draw(slide, {**spec("steps"), "headline": THREE_LINE, "items": LONG_ITEMS}, theme=dict(DEFAULT_THEME),
                dark=False, size=NARROW)
    assert fits is False
    assert all(s.top + s.height <= NARROW[1] - MARGIN for s in slide.shapes)
    texts = " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)
    assert all(item["text"] in texts for item in LONG_ITEMS)  # 글자는 그대로(작업 7이 나눈다)
    prs, slide = blank_slide(NARROW)
    assert draw(slide, spec("steps"), theme=dict(DEFAULT_THEME), dark=False, size=NARROW) is True


def test_deck_title_size_is_fixed_by_slide_width() -> None:
    from daon2_user_api.authoring.pptx_layouts import deck_title_pt

    assert (deck_title_pt(NARROW[0]), deck_title_pt(WIDE[0]), deck_title_pt(10668000)) == (36, 40, 38)
    for size in (NARROW, WIDE):
        sizes = set()
        for visual in BLOCK_TYPES:
            slide = drawn(visual, size)
            sizes.add(_sizes(_title_shape(slide, SPECS[visual]["headline"])._element)[0])
        assert sizes == {deck_title_pt(size[0])}


def test_text_color_follows_wcag_contrast() -> None:
    """중간 어두운 바탕(3A5A8C: 지각 밝기 0.34, WCAG 0.10)에서도 흰색이 대비가 커서 흰 글자."""
    from daon2_user_api.authoring.pptx_layouts import contrast, text_color_on

    assert text_color_on("3A5A8C", DEFAULT_THEME) == "FFFFFF"
    assert contrast("FFFFFF", "3A5A8C") > contrast("000000", "3A5A8C")
    assert text_color_on("EEF1F6", DEFAULT_THEME) == "000000"
    assert text_color_on(DEFAULT_THEME["dk2"], DEFAULT_THEME) == "FFFFFF"
    assert text_color_on(DEFAULT_THEME["accent1"], DEFAULT_THEME) == "FFFFFF"


def test_cards_never_leave_last_row_empty() -> None:
    """카드 배치는 마지막 줄을 비우지 않는다: N열이 안 되면 글자를 18pt까지 줄이고, 그래도 안 되면 세로 한 열."""
    from pptx.enum.shapes import MSO_SHAPE

    for n in (2, 3, 4):
        for size in (NARROW, WIDE):
            slide = drawn_with({**spec("cards"), "items": SPECS["cards"]["items"][:n]}, size)
            rows: dict[int, int] = {}
            for s in slide.shapes:
                if s.shape_type == 1 and s.auto_shape_type == MSO_SHAPE.ROUNDED_RECTANGLE:
                    rows[s.top] = rows.get(s.top, 0) + 1
            counts = [rows[t] for t in sorted(rows)]
            assert len(set(counts)) == 1 and sum(counts) == n, (n, size, counts)
            assert counts[0] > 1, (n, size, counts)  # 18pt에서 들어가면 세로 한 열로 가지 않는다


def drawn_with(item: dict, size: tuple[int, int]):  # type: ignore[no-untyped-def]
    prs, slide = blank_slide(size)
    draw(slide, item, theme=dict(DEFAULT_THEME), dark=False, size=size)
    return slide


def test_table_widths_rebalanced_to_lower_table_height() -> None:
    """열 폭 재배분(실서버 1차 D1): 글자 길이 비율 폭보다 표 높이가 낮으면 재배분한 폭을 쓴다. 폭 합은 표 폭 그대로."""
    from daon2_user_api.authoring import pptx_layouts as layouts
    from test_slide_plan import TABLE_COLUMNS, TABLE_ROWS

    prs, slide = blank_slide((9144000, 6858000))
    ctx = layouts._Ctx(slide, 9144000, 6858000, dict(DEFAULT_THEME), False, ("Calibri", None), ("Calibri", None),
                       dry=True)
    width = 9144000 - 2 * layouts.MARGIN
    rows = [list(row) for row in TABLE_ROWS]

    def height(widths):  # type: ignore[no-untyped-def]
        return sum(max(ctx.measure(v, ctx.body, widths[c], major=r == 0) for c, v in enumerate(values))
                   for r, values in enumerate([TABLE_COLUMNS] + rows))

    plain = layouts.column_widths(TABLE_COLUMNS, rows, width, ctx.body)
    balanced = layouts._balance_widths(ctx, TABLE_COLUMNS, rows, plain, width)
    assert sum(balanced) == width
    assert height(balanced) < height(plain)
    assert min(balanced) >= layouts.TABLE_MIN_RATIO * width - 1


def _measured_text_height(shape) -> int:  # type: ignore[no-untyped-def]
    from daon2_user_api.authoring.text_fit import measure_height
    run = shape.text_frame.paragraphs[0].runs[0]
    pt = run.font.size.pt
    return measure_height(shape.text_frame.text, font_name=run.font.name or "Malgun Gothic", size_pt=pt, width_emu=shape.width - 2 * 91440)


def test_long_headline_shrinks_to_fit_its_box_and_never_reaches_the_cards() -> None:
    """긴 헤드라인(80자)이 줄 상한을 넘으면 글자를 줄여 제목 상자 안에 넣는다. 상자 아래 카드와 겹치지 않는다."""
    prs, slide = blank_slide(WIDE)
    data = spec("cards")
    data["headline"] = "세 가지 강점으로 사업 위험을 줄이고 착수부터 운영까지 끊김 없이 이어 가며 품질을 단계마다 점검해 확인합니다 그리고 더 길게"
    draw(slide, data, theme=dict(DEFAULT_THEME), dark=False, size=WIDE, shrink_title=True)
    title = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text == data["headline"])
    assert _measured_text_height(title) <= title.height, "제목 글이 제목 상자 높이를 넘지 않는다"
    below = [shape for shape in slide.shapes if shape is not title and shape.top > title.top]
    assert below and min(shape.top for shape in below) >= title.top + title.height, "본문 도형은 제목 상자 아래에서 시작한다"


def test_key_message_slide_without_items_shows_the_headline_as_the_message_in_the_middle() -> None:
    """항목 없는 핵심 메시지(text) 장은 위쪽 제목만 있고 빈 화면이 되지 않게 헤드라인을 가운데 크게 둔다."""
    prs, slide = blank_slide(WIDE)
    data = spec("text")
    data["items"] = []
    draw(slide, data, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
    boxes = [shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text.strip()]
    assert [shape.text_frame.text for shape in boxes] == [data["headline"]]
    box = boxes[0]
    middle = box.top + box.height // 2
    assert abs(middle - WIDE[1] // 2) < WIDE[1] * 0.1, "헤드라인이 세로 가운데에 있다"


def test_headline_too_long_even_at_min_size_grows_its_box_and_pushes_the_body_down() -> None:
    """편집으로 160자까지 들어온 헤드라인은 최소 크기로도 3줄을 넘는다. 상자를 키워 글을 담고 본문은 그 아래에서 시작한다."""
    prs, slide = blank_slide(WIDE)
    data = spec("cards")
    data["headline"] = ("세 가지 강점으로 사업 위험을 줄이고 착수부터 운영까지 끊김 없이 이어 가며 품질을 단계마다 점검해 확인합니다 " * 3)[:160]
    draw(slide, data, theme=dict(DEFAULT_THEME), dark=False, size=WIDE, shrink_title=True)
    title = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text == data["headline"])
    assert _measured_text_height(title) <= title.height
    below = [shape for shape in slide.shapes if shape is not title and shape.top > title.top]
    assert min(shape.top for shape in below) >= title.top + title.height


# ---------------------------------------------------------------- 항목 등장용 부분 그리기(reveal, 동영상 2단계)

def _drawn_reveal(visual: str, reveal: int | None, size: tuple[int, int] = WIDE):  # type: ignore[no-untyped-def]
    prs, slide = blank_slide(size)
    draw(slide, spec(visual), theme=dict(DEFAULT_THEME), dark=False, size=size, reveal=reveal)
    return slide


def _boxes(slide) -> set[tuple[int, int, int, int]]:  # type: ignore[no-untyped-def]
    return {(int(s.left), int(s.top), int(s.width), int(s.height)) for s in slide.shapes}


@pytest.mark.parametrize("visual", sorted(REVEAL_VISUALS))
@pytest.mark.parametrize("size", [WIDE, NARROW])
def test_reveal_keeps_positions_of_shown_items(visual: str, size: tuple[int, int]) -> None:
    # 항목이 둘뿐인 compare는 2개를 보이면 전체와 같으므로 1개만 보인다
    k = min(2, len(SPECS[visual]["items"]) - 1)
    full = _drawn_reveal(visual, None, size)
    part = _drawn_reveal(visual, k, size)
    assert _boxes(part) <= _boxes(full)
    assert len(part.shapes) < len(full.shapes)


def test_reveal_zero_draws_only_headline() -> None:
    slide = _drawn_reveal("cards", 0)
    texts = [shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text.strip()]
    assert [shape.text_frame.text for shape in texts] == [SPECS["cards"]["headline"]]
    assert len(slide.shapes) == 1


@pytest.mark.parametrize("visual", ["table", "chart", "text", "cover"])
def test_reveal_ignored_for_non_item_visuals(visual: str) -> None:
    assert len(_drawn_reveal(visual, 0).shapes) == len(_drawn_reveal(visual, None).shapes)


def test_reveal_does_not_change_body_size_or_layout_choice() -> None:
    # 본문 글자 크기·배치는 항목 전체로 정한다: 보이는 항목의 글 크기·위치가 전체와 같다
    full = _drawn_reveal("steps", None)
    part = _drawn_reveal("steps", 1)
    sizes = {(int(s.left), int(s.top)): _sizes(s._element) for s in full.shapes if s.has_text_frame}
    for shape in part.shapes:
        if shape.has_text_frame:
            assert sizes[(int(shape.left), int(shape.top))] == _sizes(shape._element)


def test_render_deck_passes_internal_reveal_key_to_draw() -> None:
    import io

    from daon2_user_api.authoring.pptx_render import render_deck
    slides = [spec("cards"), {**spec("cards"), "reveal": 1}]
    result = render_deck(None, slides, title="t", closing_note="")
    deck = Presentation(io.BytesIO(result.content))
    full, part = (_boxes(slide) for slide in deck.slides)
    assert part < full and result.overflow == []


# ---------------------------------------------------------------- 삽화(디자인 3단계 작업 6)

def _png(size: tuple[int, int] = (1376, 768)) -> bytes:
    import io as _io

    from PIL import Image
    buffer = _io.BytesIO()
    Image.new("RGB", size, (40, 120, 200)).save(buffer, "PNG")
    return buffer.getvalue()


def _text_shape(slide, text: str):  # type: ignore[no-untyped-def]
    return next(s for s in slide.shapes if s.has_text_frame and s.text_frame.text == text)


def test_cover_with_illustration_has_picture_and_narrower_title() -> None:
    prs, slide = blank_slide(WIDE)
    draw(slide, {**spec("cover"), "illustration": _png()}, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
    pictures = [shape for shape in slide.shapes if _local(shape._element) == "pic"]
    assert len(pictures) == 1
    picture = pictures[0]
    assert picture.left >= int(WIDE[0] * 0.55) and picture.left + picture.width <= WIDE[0]
    title = _text_shape(slide, SPECS["cover"]["headline"])
    assert title.left + title.width <= MARGIN + int(WIDE[0] * 0.55)
    assert title.width <= int(WIDE[0] * 0.55)


def test_section_with_illustration_keeps_text_left_of_picture() -> None:
    prs, slide = blank_slide(WIDE)
    draw(slide, {**spec("section"), "illustration": _png()}, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
    pictures = [shape for shape in slide.shapes if _local(shape._element) == "pic"]
    assert len(pictures) == 1
    title = _text_shape(slide, SPECS["section"]["headline"])
    assert title.left + title.width <= MARGIN + int(WIDE[0] * 0.55)


def test_content_slide_illustration_is_faded_background() -> None:
    prs, slide = blank_slide(WIDE)
    fits = draw(slide, {**spec("cards"), "illustration": _png()}, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
    assert fits
    back = list(slide.shapes)[0]
    assert _local(back._element) == "pic"
    assert _full_bleed(back, WIDE)
    fade = back._element.find(f".//{{{_A}}}blip/{{{_A}}}alphaModFix")
    assert fade is not None and fade.get("amt") == "12000"
    assert sum(1 for shape in slide.shapes if _local(shape._element) == "pic") == 1


def test_no_illustration_draws_no_picture() -> None:
    for visual in ("cover", "section", "cards"):
        assert not [shape for shape in drawn(visual).shapes if _local(shape._element) == "pic"]


def test_long_cover_title_with_illustration_fits_box_height() -> None:
    from daon2_user_api.authoring.pptx_layouts import COVER_PT, SECTION_PT
    long = "다온 행정 정보 시스템 고도화와 통합 운영 체계 구축을 위한 단계별 추진 전략 및 세부 이행 계획 제안"
    for visual, base in (("cover", COVER_PT), ("section", SECTION_PT)):
        prs, slide = blank_slide(WIDE)
        draw(slide, {**spec(visual), "headline": long, "illustration": _png()}, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
        title = _text_shape(slide, long)
        sizes = _sizes(title._element)
        assert sizes and max(sizes) < base  # 좁은 폭에 맞춰 줄였다
        assert title.height <= int(WIDE[1] * 0.4)
        from daon2_user_api.authoring.text_fit import measure_height
        inner = title.width - 2 * 91440
        need = measure_height(long, font_name="맑은 고딕", size_pt=max(sizes), width_emu=inner) + 2 * 45720
        assert need <= int(WIDE[1] * 0.4) + 2 * 45720
        # 그림이 없으면 원래 크기 그대로
        prs, plain = blank_slide(WIDE)
        draw(plain, {**spec(visual), "headline": long}, theme=dict(DEFAULT_THEME), dark=False, size=WIDE)
        assert max(_sizes(_text_shape(plain, long)._element)) == base


def test_grown_table_never_exceeds_its_area_by_rounding() -> None:
    """행을 영역까지 늘릴 때 반올림 때문에 표가 영역보다 1 EMU라도 커지면 넘침으로 잡혀 쓸데없이 나뉜다(A4 세로 실서버 재현)."""
    from daon2_user_api.authoring import pptx_layouts as layouts

    size = (7560259, 10692079)
    prs, slide = blank_slide(size)
    ctx = layouts._Ctx(slide, *size, dict(DEFAULT_THEME), False, ("Calibri", None), ("Calibri", None), dry=True)
    rows = [["영역", "품질보증"], ["주요 내용", "QAO 중심 품질보증계획, 검토·조정, 교육, 단계별 품질보증 활동을 연계합니다."],
            ["영역", "보안관리"], ["주요 내용", "인력·문서·자료·장비·보안점검 항목을 관리하고 승인 절차를 운영합니다."]]
    for h in (7601407, 7601408, 5000001, 4000003):
        assert layouts._draw_table(ctx, (["항목", "내용"], rows), 457200, 2633472, 6645859, h) <= h
