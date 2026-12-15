"""제안서 장표 시험용 합성 템플릿(A4 세로). 실제 고객 템플릿은 쓰지 않는다."""
from __future__ import annotations

import io
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Pt

W, H = 595, 842


def box(slide: Any, x: float, y: float, w: float, h: float) -> Any:
    return slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(x), Pt(y), Pt(w), Pt(h))


def text(slide: Any, x: float, y: float, w: float, h: float, value: str, size: float = 10, bold: bool = False) -> Any:
    shape = slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
    frame = shape.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = Pt(3)
    frame.margin_top = frame.margin_bottom = Pt(1.5)
    for number, line in enumerate(value.split("\n")):
        paragraph = frame.paragraphs[0] if number == 0 else frame.add_paragraph()
        run = paragraph.add_run()
        run.text = line
        run.font.size = Pt(size)
        run.font.bold = bold
    return shape


def table(slide: Any, x: float, y: float, widths: list[float], rows: list[list[str]], row_h: float, size: float = 10) -> Any:
    shape = slide.shapes.add_table(len(rows), len(widths), Pt(x), Pt(y), Pt(sum(widths)), Pt(row_h * len(rows)))
    for column, width in zip(shape.table.columns, widths):
        column.width = Pt(width)
    for row, values in zip(shape.table.rows, rows):
        row.height = Pt(row_h)
        for cell, value in zip(row.cells, values):
            run = cell.text_frame.paragraphs[0].add_run()
            run.text = value
            run.font.size = Pt(size)
    return shape


def heading(slide: Any, y: float, value: str) -> None:
    box(slide, 25, y + 2, 16, 16)
    text(slide, 45, y, 490, 20, value, 11.5, True)


def frame(slide: Any, number: str, chapter: str, page: str, section: str, requirement: str, message: str, bar: str) -> None:
    box(slide, 0, 0, W, 49)
    box(slide, 0, 0, 52, 49)
    text(slide, 0, 3, 52, 43, number, 24)
    text(slide, 63, 7, 324, 35, chapter, 18)
    text(slide, 389, 9, 184, 32, "발주기관명 / 사업부서")
    box(slide, 25, 801, 545, 1)
    text(slide, 25, 805, 180, 25, "[발주기관 로고 / 기관명]")
    text(slide, 238, 805, 120, 25, page)
    text(slide, 389, 805, 181, 25, "[제안사 / 컨소시엄 로고]")
    text(slide, 25, 63, 418, 26, section, 14, True)
    if requirement:
        box(slide, 491, 66, 79, 20)
        text(slide, 491, 66, 79, 20, requirement)
    box(slide, 25, 95, 545, 66)
    box(slide, 35, 101, 68, 55)
    text(slide, 35, 128, 68, 26, "Key\nMessage")
    text(slide, 111, 102, 451, 52, message, 10.5)
    box(slide, 25, 173, 545, 24)
    text(slide, 33, 173, 529, 24, bar, 12, True)


def cover(prs: Any, slide: Any) -> None:
    text(slide, 400, 40, 162, 37, "[발주기관 로고 / 기관명]")
    text(slide, 47, 173, 500, 112, "2026 [사업명 입력]\n제안서 제목을 입력하세요", 34, True)
    text(slide, 47, 292, 500, 32, "[제안 부제를 입력하세요]", 16)
    text(slide, 47, 407, 500, 32, "2026. OO. OO", 16)
    box(slide, 0, 475, W, 367)
    box(slide, 40, 515, 516, 241)
    text(slide, 61, 598, 473, 76, "[표지 이미지 삽입 영역]")
    text(slide, 47, 781, 502, 32, "[제안사명 / 컨소시엄명]", 14)


def section(prs: Any, slide: Any) -> None:
    box(slide, 0, 0, W, 295)
    box(slide, 32, 32, 530, 230)
    text(slide, 47, 119, 502, 61, "[장 구분 이미지 삽입 영역]")
    text(slide, 52, 356, 76, 68, "I", 54)
    text(slide, 133, 366, 410, 52, "대분류 장 제목을 입력하세요", 26)
    text(slide, 135, 462, 403, 187, "1. 첫 번째 항목명을 입력하세요\n2. 두 번째 항목명을 입력하세요", 13.5)


def cards(prs: Any, slide: Any) -> None:
    frame(slide, "III", "서비스 구축", "III-1", "1. 기능 요구사항", "SFR-001", "• 핵심 전략을 입력하세요", "가. 기능 구현 방안을 입력하세요")
    heading(slide, 207, "현장 이슈 및 문제 정의")
    for number, x in enumerate((25, 211, 397), 1):
        box(slide, x, 236, 173, 234)
        box(slide, x + 33, 246, 108, 23)
        text(slide, x + 33, 246, 108, 23, ("이슈 하나", "이슈 둘", "이슈 셋")[number - 1], 10.5, True)
        text(slide, x + 10, 277, 153, 56, "문제점을\n작성하세요." + "!" * number)
        box(slide, x + 9, 369, 156, 91)
        text(slide, x + 13, 374, 147, 20, f"[해결 전략 {number}]", 10.5, True)
        text(slide, x + 13, 396, 147, 58, "개선 방안을\n작성하세요." + "!" * number)
    heading(slide, 484, "화면 시안")
    for x in (25, 305):
        text(slide, x, 513, 265, 20, "▼ 화면 UI 시안", 10.5)
        box(slide, x, 536, 265, 241)
        text(slide, x + 18, 664, 229, 50, "[화면 캡처 삽입 영역]")


def layers(prs: Any, slide: Any) -> None:
    frame(slide, "III", "서비스 구축", "III-2", "1. 기능 요구사항", "SFR-002", "• 흐름을 입력하세요", "나. 계층 구조를 입력하세요")
    for row in range(4):
        y = 212 + row * 107
        box(slide, 25, y, 545, 95)
        box(slide, 31, y + 6, 117, 84)
        text(slide, 36, y + 10, 107, 40, f"{row + 1}. 계층\nLayer {'ABCD'[row]}", 12, True)
        text(slide, 36, y + 57, 107, 27, "역할 " + "가나다라"[row])
        for column in range(4):
            x = 157 + column * 102.3
            box(slide, x, y + 10, 94, 75)
            text(slide, x + 4, y + 16, 85, 63, f"모듈 {'ABCD'[row]}{column}\n(OO 기능)")
    heading(slide, 648, "핵심 특화 방안")
    for x, name in ((25, "하나"), (305, "둘")):
        box(slide, x, 675, 265, 102)
        text(slide, x + 12, 683, 242, 23, "특화 방안 " + name, 11, True)
        text(slide, x + 12, 708, 242, 62, "설명을 입력하세요 " + name)


def response(prs: Any, slide: Any) -> None:
    frame(slide, "IV", "기술 및 기능", "IV-1", "1. 보안 요구사항", "SER-001", "• 관리 체계를 입력하세요", "가. 상세 대응 방안을 입력하세요")
    heading(slide, 207, "항목별 대응 방안")
    table(slide, 25, 236, [111, 201, 231], [["구분", "세부 요구사항", "대응 방안"]]
          + [[f"항목 {n}", "• 기준을 입력하세요", "• 방안을 입력하세요"] for n in range(1, 6)], 54)
    heading(slide, 580, "핵심 원칙")
    for x, name in ((25, "하나"), (211, "둘"), (397, "셋")):
        box(slide, x, 606, 173, 90)
        text(slide, x + 9, 613, 156, 23, "원칙 " + name, 11, True)
        text(slide, x + 9, 641, 156, 49, "설명을 입력하세요 " + name)
    box(slide, 25, 711, 545, 66)
    text(slide, 40, 717, 516, 55, "핵심 결론: 결론을 입력하세요", 11)


def schedule(prs: Any, slide: Any) -> None:
    frame(slide, "VI", "프로젝트 관리", "VI-1", "1. 프로젝트 관리", "PMR-001", "• 일정 원칙을 입력하세요", "가. 일정 관리를 입력하세요")
    heading(slide, 328, "추진 일정 (WBS)")
    shape = table(slide, 25, 354, [56, 164, 60, 60, 60, 60, 60], [["구분", "업무 상세", "기간", "M", "M+1", "M+2", "M+3"]]
                  + [[f"Phase {n}", "업무를 입력하세요", "1M", "", "", "", ""] for n in range(1, 7)], 38)
    for number, row in enumerate(shape.table.rows):
        for index, cell in enumerate(row.cells):
            cell.fill.solid()
            active = number and index == 3 + (number - 1) % 4
            cell.fill.fore_color.rgb = RGBColor.from_string("8F93E6" if active else "312B6E" if not number else "F4F4FA")


def matrix(prs: Any, slide: Any) -> None:
    frame(slide, "0", "조견표", "0-1", "1. 상세 요구사항", "", "• 요구를 입력하세요", "가. 대응표를 입력하세요")
    for y, name in ((230, "기능요구사항 (SFR)"), (520, "데이터 요구사항 (DAR)")):
        heading(slide, y, name)
        table(slide, 25, y + 26, [54, 183, 235, 72], [["번호", "요구사항 명칭", "제안 내용", "해당 페이지"]]
              + [[f"00{n}", "명칭을 입력하세요", "목차를 입력하세요", "OO"] for n in range(1, 6)], 39)


def profile(prs: Any, slide: Any) -> None:
    """이름과 값이 번갈아 놓인 회사 정보 표와 연도별 연혁. 기본 묶음에는 넣지 않는다."""
    frame(slide, "I", "일반현황", "I-1", "1. 제안사 일반현황", "", "• 강점을 입력하세요", "가. 제안사 일반현황을 입력하세요")
    table(slide, 25, 210, [90, 180, 90, 180], [["회사명", "회사명을 입력하세요", "대표자", "대표자명"],
                                               ["사업 분야", "분야를 입력하세요", "설립연도", "0000"], ["주소", "주소", "전화", "전화"]], 40)
    for row in range(4):
        y = 360 + row * 100
        box(slide, 25, y, 545, 90)
        text(slide, 35, y + 30, 90, 25, str(2026 - row), 13, True)
        text(slide, 140, y + 8, 420, 74, f"{2026 - row}. OO 주요 실적을 입력하세요")


PAGES = {"cover": cover, "section": section, "cards": cards, "layers": layers, "response": response, "schedule": schedule,
         "matrix": matrix}


EXTRA = {"profile": profile}


def template(*names: str) -> bytes:
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(W), Pt(H)
    for name in names or PAGES:
        (PAGES | EXTRA)[name](prs, prs.slides.add_slide(prs.slide_layouts[6]))
    buffer = io.BytesIO()
    prs.save(buffer)
    return buffer.getvalue()


def opened(*names: str) -> Any:
    return Presentation(io.BytesIO(template(*names)))
