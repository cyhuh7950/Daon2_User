"""틀의 표지·장 구분 디자인(실서버 제안서 보완): 학습 PPTX 첫 장(표지)과 장 구분 장을 비워 남기고, 표지·장 구분
슬라이드를 그 디자인에 채운다. 채울 수 없는 칸(로고·날짜·그림 자리 안내)은 지워 빈 틀이 보이지 않게 한다."""
from __future__ import annotations

import io

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches

from daon2_user_api.authoring.pptx_frames import frame_type_of
from daon2_user_api.authoring.pptx_render import render_deck
from daon2_user_api.authoring.template_maker import make_template
from test_pptx_patterns import TOKEN, _shape, _text, add_cards, save

A4 = (Inches(8.27), Inches(11.69))


def frame_deck() -> bytes:
    """A4 세로: 표지(로고·큰 제목·부제·날짜·그림 자리) → 장 구분(큰 번호·장 제목·중분류 목록) → 카드."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = A4
    blank = prs.slide_layouts[6]
    cover = prs.slides.add_slide(blank)
    _text(cover, 5.5, 0.4, 2.3, 0.5, f"[{TOKEN} 발주기관 로고]", 10)
    _text(cover, 0.6, 2.4, 7.0, 1.5, f"{TOKEN} 사업명 제안서 제목을 입력하세요", 30)
    _text(cover, 0.6, 4.1, 7.0, 0.5, f"[{TOKEN} 제안 부제를 입력하세요]", 13)
    _text(cover, 0.6, 5.7, 7.0, 0.5, "2026. OO. OO", 16)
    _shape(cover, MSO_SHAPE.RECTANGLE, 0.0, 6.6, 8.27, 5.09)
    _shape(cover, MSO_SHAPE.ROUNDED_RECTANGLE, 0.6, 7.2, 7.0, 3.3)
    _text(cover, 0.9, 8.3, 6.4, 1.0, f"[{TOKEN} 표지 그림 삽입 영역]", 11)
    section = prs.slides.add_slide(blank)
    _shape(section, MSO_SHAPE.RECTANGLE, 0.0, 0.0, 8.27, 4.1)
    _text(section, 0.7, 4.9, 1.0, 0.95, "I", 54)
    _text(section, 1.85, 5.05, 5.7, 0.7, f"{TOKEN} 대분류 장 제목을 입력하세요", 26)
    _text(section, 1.85, 6.4, 5.6, 2.6, f"1. {TOKEN} 첫 번째 중분류 항목명", 13)
    add_cards(prs)
    return save(prs)


def test_template_keeps_cover_and_section_frames() -> None:
    result = make_template(frame_deck(), "pptx")
    prs = Presentation(io.BytesIO(result.content))
    assert [frame_type_of(slide) for slide in prs.slides] == ["cover", "section", None]
    assert result.info["frames"] == [{"slide": 1, "type": "cover"}, {"slide": 2, "type": "section"}]
    assert [pattern["type"] for pattern in result.info["patterns"]] == ["cards"]
    texts = "".join(shape.text_frame.text for slide in prs.slides for shape in slide.shapes if shape.has_text_frame)
    assert TOKEN not in texts


def test_cover_and_section_use_the_template_design() -> None:
    template = make_template(frame_deck(), "pptx").content
    slides = [{"visual": "cover", "headline": "전기안전 AI 플랫폼 구축 제안",
               "items": [{"title": "", "text": "데이터 기반 안전관리 플랫폼", "value": None}]},
              {"visual": "section", "headline": "사업 개요", "items": [{"title": "", "text": "배경과 범위", "value": None}]},
              {"visual": "section", "headline": "수행 방법", "items": []}]
    result = render_deck(template, slides, title="t", closing_note="")
    assert result.used == ["frame:cover", "frame:section", "frame:section"]
    prs = Presentation(io.BytesIO(result.content))
    assert len(prs.slides) == 3  # 틀 원본은 지운다
    texts = [[shape.text_frame.text for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text]
             for slide in prs.slides]
    assert texts[0] == ["전기안전 AI 플랫폼 구축 제안", "데이터 기반 안전관리 플랫폼"]
    assert texts[1] == ["01", "사업 개요", "배경과 범위"]
    assert texts[2] == ["02", "수행 방법"]
    # 로고·날짜·그림 자리 안내 칸과 그 안내만 담던 작은 상자는 지운다(큰 바탕 띠는 디자인이라 남긴다)
    cover_boxes = [shape for shape in prs.slides[0].shapes if not (shape.has_text_frame and shape.text_frame.text)]
    assert [round(shape.width / Inches(1), 2) for shape in cover_boxes] == [8.27]


def test_frame_title_that_cannot_fit_falls_back_to_builtin() -> None:
    template = make_template(frame_deck(), "pptx").content
    slides = [{"visual": "section", "headline": "아주 긴 장 제목 " * 12, "items": []}]
    assert render_deck(template, slides, title="t", closing_note="").used == ["builtin:section"]


def test_frame_takes_subtitle_from_item_title_and_drops_chapter_prefix() -> None:
    """모델이 부제를 항목 title에 넣기도 한다. 장 번호 칸이 있으면 헤드라인 앞 "1장"은 번호와 겹치므로 뺀다."""
    template = make_template(frame_deck(), "pptx").content
    slides = [{"visual": "cover", "headline": "제안", "items": [{"title": "데이터 기반 플랫폼", "text": "", "value": None}]},
              {"visual": "section", "headline": "1장 사업 배경, 범위",
               "items": [{"title": "배경과 범위를 정합니다", "text": "", "value": None}]}]
    prs = Presentation(io.BytesIO(render_deck(template, slides, title="t", closing_note="").content))
    texts = [[shape.text_frame.text for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text]
             for slide in prs.slides]
    assert texts == [["제안", "데이터 기반 플랫폼"], ["01", "사업 배경, 범위", "배경과 범위를 정합니다"]]
