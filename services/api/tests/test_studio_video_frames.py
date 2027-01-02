"""동영상 장면 그림 구간(studio_video_frames): 항목 등장 시각·구간 전환·자막 얹기·대체 그림."""
from __future__ import annotations

import io

import pytest

from PIL import Image

from daon2_user_api import studio_video_frames as F
from daon2_user_api.studio_video_frames import Frame, Motion, build_frames, overlay_subtitle, reveal_times

_COLORS = [(200, 30, 30), (30, 200, 30), (30, 30, 200), (200, 200, 30), (30, 200, 200), (200, 30, 200), (120, 120, 120)]


def _png(color: tuple[int, int, int], size: tuple[int, int] = (1280, 720)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "PNG")
    return buffer.getvalue()


def _fake_render(monkeypatch, calls: list | None = None) -> None:
    """slide_pngs를 장 수만큼 서로 다른 색 그림으로 바꾼다(덱의 장 수는 PPTX에서 센다)."""
    from pptx import Presentation

    def fake(pptx: bytes, **_kwargs):
        count = len(Presentation(io.BytesIO(pptx)).slides)
        if calls is not None:
            calls.append(count)
        return [_png(_COLORS[index % len(_COLORS)]) for index in range(count)]

    monkeypatch.setattr(F, "slide_pngs", fake)


def _color(png: bytes, xy: tuple[int, int] = (20, 20)) -> tuple[int, int, int]:
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel(xy)


def _cards_scene() -> dict:
    items = [{"title": f"항목 {n}", "text": f"설명 {n}", "value": ""} for n in range(1, 4)]
    return {"visual": "cards", "headline": "세 가지 핵심", "items": items, "narration": "하나. 둘. 셋.",
            "title": "세 가지 핵심", "bullets": ["항목 1", "항목 2", "항목 3"]}


def _cover_scene() -> dict:
    items = [{"title": "", "text": "부제", "value": ""}]
    return {"visual": "cover", "headline": "표지", "items": items, "narration": "시작합니다.", "title": "표지", "bullets": ["부제"]}


def _assert_contiguous(frames: list[Frame], end_ms: int) -> None:
    assert frames[0].start_ms == 0
    for before, after in zip(frames, frames[1:]):
        assert before.end_ms == after.start_ms
        assert before.start_ms < before.end_ms
    assert frames[-1].end_ms == end_ms


def test_reveal_times_follow_sentence_starts():
    sentences = [(1000, 3000), (3200, 5000), (5300, 7000)]
    assert reveal_times(3, sentences, {"start_ms": 1000, "end_ms": 8000}) == [1000, 3200, 5300]


def test_reveal_times_spread_when_fewer_sentences():
    times = reveal_times(4, [(0, 7000)], {"start_ms": 0, "end_ms": 8000})
    assert times == [0, 2000, 4000, 6000]
    assert all(b > a for a, b in zip(times, times[1:]))
    assert times[-1] <= 8000 - 500
    short = reveal_times(4, [], {"start_ms": 0, "end_ms": 1600})
    assert short[0] == 0 and all(b > a for a, b in zip(short, short[1:])) and short[-1] <= 1100


def test_reveal_times_repairs_repeated_sentence_starts():
    # 항목 4·문장 2: floor(i*2/4) → 문장 0,0,1,1 → 같은 시각은 사이로 펼쳐 늘 증가시킨다
    times = reveal_times(4, [(0, 4000), (4000, 9000)], {"start_ms": 0, "end_ms": 10000})
    assert times[0] == 0 and times[2] == 4000
    assert all(b > a for a, b in zip(times, times[1:])) and times[-1] <= 9500


def test_build_frames_reveal_and_scene_transitions(monkeypatch):
    calls: list[int] = []
    _fake_render(monkeypatch, calls)
    scenes = [_cover_scene(), _cards_scene()]
    spans = [{"start_ms": 0, "end_ms": 3000}, {"start_ms": 3000, "end_ms": 12000}]
    sentences = [[(0, 2500)], [(3000, 5000), (6000, 8000), (9000, 11000)]]
    frames, warnings = build_frames(scenes, spans, sentences, [[], []], Motion())
    assert warnings == []
    assert calls == [4]  # 표지 1장 + 카드 등장 단계 3장, 덱 한 번
    assert len(frames) == 4
    assert [f.transition for f in frames] == ["cut", "scene", "item", "item"]
    assert [f.start_ms for f in frames] == [0, 3000, 6000, 9000]
    _assert_contiguous(frames, 12000)
    assert [_color(f.png) for f in frames] == _COLORS[:4]


def test_build_frames_reveal_off_one_frame_per_scene(monkeypatch):
    calls: list[int] = []
    _fake_render(monkeypatch, calls)
    scenes = [_cover_scene(), _cards_scene()]
    spans = [{"start_ms": 0, "end_ms": 3000}, {"start_ms": 3000, "end_ms": 12000}]
    sentences = [[(0, 2500)], [(3000, 5000), (6000, 8000), (9000, 11000)]]
    frames, warnings = build_frames(scenes, spans, sentences, [[], []], Motion(reveal=False))
    assert warnings == [] and calls == [2]
    assert [f.transition for f in frames] == ["cut", "scene"]
    _assert_contiguous(frames, 12000)
    off = build_frames(scenes, spans, sentences, [[], []], Motion(reveal=False, transitions=False))[0]
    assert [f.transition for f in off] == ["cut", "cut"]


def test_subtitle_splits_frames_at_cue_boundaries(monkeypatch):
    _fake_render(monkeypatch)
    scenes = [_cover_scene()]
    spans = [{"start_ms": 0, "end_ms": 6000}]
    cues = [[{"start_ms": 0, "end_ms": 2000, "text": "첫 문장"}, {"start_ms": 2000, "end_ms": 4500, "text": "둘째 문장"}]]
    frames, _ = build_frames(scenes, spans, [[(0, 2000), (2000, 4500)]], cues, Motion())
    assert [(f.start_ms, f.end_ms) for f in frames] == [(0, 2000), (2000, 4500), (4500, 6000)]
    assert [f.transition for f in frames] == ["cut", "cut", "cut"]
    bottom = (640, 700)
    plain = _png(_COLORS[0])
    assert frames[0].png != plain and frames[1].png != plain
    assert frames[2].png == plain  # 자막 사이(꼬리 무음)는 자막 없음
    assert _color(frames[0].png, bottom) != _COLORS[0]  # 아래 띠가 어둡게 얹힘
    assert _color(frames[0].png) == _COLORS[0]  # 위쪽 그림은 그대로
    no_subs = build_frames(scenes, spans, [[(0, 2000), (2000, 4500)]], cues, Motion(subtitles=False))[0]
    assert len(no_subs) == 1 and no_subs[0].png == plain


def test_subtitle_wraps_two_lines():
    out = overlay_subtitle(_png((255, 255, 255)), "아주 긴 자막 문장입니다. " * 40)
    image = Image.open(io.BytesIO(out))
    assert image.size == (1280, 720)
    assert image.convert("RGB").getpixel((5, 715))[0] < 200  # 띠가 반투명 어두운 바탕
    assert image.convert("RGB").getpixel((5, 590)) == (255, 255, 255)  # 띠(120px) 위는 그대로


def test_build_frames_falls_back_without_render_tools(monkeypatch):
    monkeypatch.setattr(F, "slide_pngs", lambda pptx, **_kwargs: None)
    scenes = [_cover_scene(), _cards_scene()]
    spans = [{"start_ms": 0, "end_ms": 3000}, {"start_ms": 3000, "end_ms": 12000}]
    cues = [[{"start_ms": 0, "end_ms": 3000, "text": "시작"}], [{"start_ms": 3000, "end_ms": 12000, "text": "본문"}]]
    frames, warnings = build_frames(scenes, spans, [[(0, 2500)], [(3000, 11000)]], cues, Motion())
    assert [w["code"] for w in warnings] == ["VIDEO_DESIGN_UNAVAILABLE"]
    assert len(frames) == 2 and [f.transition for f in frames] == ["cut", "scene"]
    _assert_contiguous(frames, 12000)
    assert Image.open(io.BytesIO(frames[0].png)).size == (1280, 720)


def test_motion_from_settings():
    assert Motion.from_settings({}) == Motion()
    assert Motion.from_settings({"scene_transition": "off", "item_reveal": "off", "subtitles": "off"}) == Motion(False, False, False)
    assert Motion.from_settings({"item_reveal": "on", "subtitles": "off"}) == Motion(True, True, False)


def _record_overlay(monkeypatch) -> list[str]:
    shown: list[str] = []

    def fake(png: bytes, text: str) -> bytes:
        shown.append(text)
        return png + text.encode("utf-8")
    monkeypatch.setattr(F, "overlay_subtitle", fake)
    return shown


def test_burned_subtitle_strips_ref_labels(monkeypatch):
    _fake_render(monkeypatch)
    shown = _record_overlay(monkeypatch)
    cues = [[{"start_ms": 0, "end_ms": 2000, "text": "첫 문장 [S1]."}, {"start_ms": 2000, "end_ms": 4000, "text": "둘째 (S2, S3) 문장."}]]
    build_frames([_cover_scene()], [{"start_ms": 0, "end_ms": 5000}], [[(0, 2000), (2000, 4000)]], cues, Motion())
    assert shown == ["첫 문장.", "둘째 문장."]


def test_long_whole_scene_cue_is_burned_in_timed_chunks(monkeypatch):
    _fake_render(monkeypatch)
    shown = _record_overlay(monkeypatch)
    sentences = [f"{n}번째 문장은 자막 띠 두 줄을 채울 만큼 꽤 길게 이어지는 설명 문장입니다." for n in range(1, 7)]
    text = " ".join(sentences)
    assert F.wrap(text, F.SUBTITLE_SIZE, 1280 - 2 * F.SUBTITLE_MARGIN, 2)[1]  # 두 줄에 다 들어가지 않는 글
    cues = [[{"start_ms": 0, "end_ms": 30000, "text": text}]]
    frames, _ = build_frames([_cover_scene()], [{"start_ms": 0, "end_ms": 30000}], [[(0, 30000)]], cues, Motion())
    _assert_contiguous(frames, 30000)
    assert len(shown) >= 2 and len(frames) == len(shown)
    assert " ".join(shown) == text  # 빠짐없이 차례대로
    for piece in shown:
        assert not F.wrap(piece, F.SUBTITLE_SIZE, 1280 - 2 * F.SUBTITLE_MARGIN, 2)[1]  # 조각마다 두 줄 안
    durations = [f.end_ms - f.start_ms for f in frames]
    lengths = [len(p) for p in shown]
    for d, n in zip(durations, lengths):  # 글 길이에 비례한 시간
        assert abs(d - 30000 * n / sum(lengths)) <= 50


@pytest.mark.parametrize("text", [
    "지급이 늦어지면 우편으로 그 사실을 알리고, 청구 결과는 인편으로 배달해 전달합니다.",
    "보험금 처리는 한 번의 단선으로 끝나는 일이 아니라, 접수·심사와 통지가 이어지는 흐름입니다.",
    "회사는 약관에서 정한 사고에 보험금을 지급하고, 계약자와 회사는 계약 사항을 지킵니다.",
])
def test_subtitle_lines_break_only_at_spaces(text):
    lines, over = F._subtitle_lines(text, F.SUBTITLE_WIDTH)
    assert len(lines) == 2 and not over
    assert " ".join(lines) == text  # 낱말 가운데에서 끊지 않고 마침표만 다음 줄로 떨어지지 않는다
    assert all(F._font(F.SUBTITLE_SIZE).getlength(line) <= F.SUBTITLE_WIDTH for line in lines)


def test_overlay_draws_the_lines_broken_at_spaces(monkeypatch):
    from PIL import ImageDraw
    drawn: list[str] = []
    real = ImageDraw.ImageDraw.text
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", lambda self, xy, text, *a, **k: (drawn.append(text), real(self, xy, text, *a, **k))[1])
    overlay_subtitle(_png((255, 255, 255)), "지급이 늦어지면 우편으로 그 사실을 알리고, 청구 결과는 인편으로 배달해 전달합니다.")
    assert drawn == ["지급이 늦어지면 우편으로 그 사실을 알리고, 청구 결과는 인편으로 배달해", "전달합니다."]


def test_subtitle_word_wider_than_the_band_is_still_split():
    lines, over = F._subtitle_lines("앞 " + "가" * 50 + " 뒤", F.SUBTITLE_WIDTH)
    assert "".join(lines).replace(" ", "") == "앞" + "가" * 50 + "뒤" and not over
    assert all(F._font(F.SUBTITLE_SIZE).getlength(line) <= F.SUBTITLE_WIDTH for line in lines)
    lines, over = F._subtitle_lines("가" * 200, F.SUBTITLE_WIDTH)
    assert len(lines) == 2 and over and lines[-1].endswith("…")


def test_subtitle_chunks_fit_two_lines_when_words_stay_whole():
    sentence = ("약관에서정한사고에대해서만 보험금을지급한다는원칙을 먼저확인해두시는편이좋습니다 " * 4).strip()
    pieces = F._subtitle_chunks(sentence)
    assert " ".join(pieces) == sentence
    assert all(not F._subtitle_lines(p, F.SUBTITLE_WIDTH)[1] for p in pieces)


def test_subtitle_chunks_split_one_long_sentence_at_spaces():
    sentence = "쉼표만 있고 마침표가 없는 아주 긴 한 문장이 자막 띠 두 줄을 여러 번 넘도록 길게 이어지는 경우에도, " * 3
    sentence = sentence.strip()
    pieces = F._subtitle_chunks(sentence)
    assert len(pieces) >= 2 and " ".join(pieces) == sentence
    assert all(not F.wrap(p, F.SUBTITLE_SIZE, F.SUBTITLE_WIDTH, 2)[1] for p in pieces)


def test_long_variant_deck_is_rendered_in_chunks(monkeypatch):
    calls: list[int] = []
    _fake_render(monkeypatch, calls)
    scenes = [_cover_scene()] + [_cards_scene() for _ in range(30)]  # 1 + 30×3 = 91 변형 장
    spans = [{"start_ms": i * 9000, "end_ms": (i + 1) * 9000} for i in range(len(scenes))]
    sentences = [[(s["start_ms"], s["start_ms"] + 2000), (s["start_ms"] + 3000, s["start_ms"] + 5000),
                  (s["start_ms"] + 6000, s["start_ms"] + 8000)] for s in spans]
    frames, warnings = build_frames(scenes, spans, sentences, [[] for _ in scenes], Motion(subtitles=False))
    assert warnings == []
    assert sum(calls) == 91 and max(calls) <= F.RENDER_CHUNK and len(calls) >= 3
    assert len(frames) == 91
    # 덩이를 나눠도 장 순서가 그대로다(가짜 그림은 덩이마다 색이 처음부터 다시 돈다)
    _assert_contiguous(frames, spans[-1]["end_ms"])


def test_render_failure_retries_one_picture_per_scene_before_pillow(monkeypatch, caplog):
    import logging
    calls: list[int] = []
    good = []
    _fake_render(monkeypatch, good)
    fake = F.slide_pngs

    def flaky(pptx: bytes, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("soffice 실패")
        return fake(pptx, **kwargs)
    monkeypatch.setattr(F, "slide_pngs", flaky)
    scenes = [_cover_scene(), _cards_scene()]
    spans = [{"start_ms": 0, "end_ms": 3000}, {"start_ms": 3000, "end_ms": 12000}]
    sentences = [[(0, 2500)], [(3000, 5000), (6000, 8000), (9000, 11000)]]
    with caplog.at_level(logging.WARNING, logger=F.__name__):
        frames, warnings = build_frames(scenes, spans, sentences, [[], []], Motion(subtitles=False))
    assert [w["code"] for w in warnings] == ["VIDEO_REVEAL_UNAVAILABLE"]
    assert good == [2]  # 다시 그릴 때는 장면마다 한 장
    assert [f.transition for f in frames] == ["cut", "scene"] and [_color(f.png) for f in frames] == _COLORS[:2]
    assert any(r.exc_info for r in caplog.records if r.name == F.__name__)


def test_pillow_fallback_logs_the_cause(monkeypatch, caplog):
    import logging
    monkeypatch.setattr(F, "slide_pngs", lambda pptx, **_kwargs: None)
    scenes = [_cover_scene(), _cards_scene()]
    spans = [{"start_ms": 0, "end_ms": 3000}, {"start_ms": 3000, "end_ms": 12000}]
    with caplog.at_level(logging.WARNING, logger=F.__name__):
        _, warnings = build_frames(scenes, spans, [[(0, 2500)], [(3000, 11000)]], [[], []], Motion())
    assert [w["code"] for w in warnings] == ["VIDEO_DESIGN_UNAVAILABLE"]
    assert len([r for r in caplog.records if r.name == F.__name__]) >= 2  # 등장 단계 실패·한 장 실패 둘 다 남긴다


def test_subtitle_band_does_not_cover_the_picture(monkeypatch):
    """그림 맨 아래 내용이 자막 띠 위에 보여야 한다(2026-12-14 실제 화면: 깔때기 마지막 층이 가려짐)."""
    image = Image.new("RGB", (1280, 720), (255, 255, 255))
    image.paste((200, 0, 0), (200, 680, 1080, 712))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    monkeypatch.setattr(F, "slide_pngs", lambda _pptx, **_k: [buffer.getvalue()])
    spans = [{"start_ms": 0, "end_ms": 4000}]
    cues = [[{"start_ms": 0, "end_ms": 2000, "text": "시작합니다."}]]
    for motion, lifted in ((Motion(reveal=False), True), (Motion(reveal=False, subtitles=False), False)):
        frames, _ = build_frames([_cover_scene()], spans, [[(0, 2000)]], cues, motion)
        for frame in frames:
            picture = Image.open(io.BytesIO(frame.png)).convert("RGB")
            assert picture.size == (1280, 720)
            rows = [y for y in range(720) if picture.getpixel((640, y))[0] > 150 and picture.getpixel((640, y))[1] < 60]
            assert rows and (max(rows) < 720 - F.BAND_HEIGHT) is lifted
            assert picture.getpixel((10, 300)) == (255, 255, 255)


def test_above_band_fills_each_side_with_its_own_color_ignoring_blurred_edge():
    image = Image.new("RGB", (1280, 720), (30, 40, 70))
    image.paste((200, 180, 160), (640, 0, 1280, 720))
    image.paste((185, 185, 190), (0, 0, 1, 720))  # 변환 때 흐려진 가장자리 한 줄
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    out = Image.open(io.BytesIO(F._above_band(buffer.getvalue()))).convert("RGB")
    assert out.getpixel((20, 300)) == (30, 40, 70) and out.getpixel((1260, 300)) == (200, 180, 160)


def _banded(draw):
    image = Image.new("RGB", (1280, 720), (255, 255, 255))
    draw(image)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return Image.open(io.BytesIO(F._above_band(buffer.getvalue()))).convert("RGB")


def test_above_band_ignores_thin_accent_bar():
    """대체 그림은 왼쪽에 폭 14px 강조 막대가 있다. 그 색으로 여백과 띠를 채우면 큰 색 덩어리가 된다."""
    out = _banded(lambda image: image.paste((40, 90, 220), (0, 0, 14, 720)))
    assert out.getpixel((20, 300)) == (255, 255, 255) and out.getpixel((300, 680)) == (255, 255, 255)


def test_above_band_keeps_the_accent_bar_on_the_left_edge():
    """그림을 줄이는 장면에서도 강조 막대는 다른 장면처럼 화면 왼쪽 끝에 있어야 한다."""
    out = _banded(lambda image: image.paste((40, 90, 220), (0, 0, 14, 720)))
    assert out.getpixel((3, 300)) == (40, 90, 220) and out.getpixel((3, 700)) == (40, 90, 220)
    assert all(out.getpixel((x, 300)) == (255, 255, 255) for x in range(18, 200))


def test_above_band_splits_band_where_picture_starts():
    def cover(image):
        image.paste((30, 40, 70), (0, 0, 800, 720))
        image.paste((200, 180, 160), (800, 0, 1280, 720))
    out = _banded(cover)
    edge = 106 + round(800 * 600 / 720)
    assert out.getpixel((edge - 12, 680)) == (30, 40, 70) and out.getpixel((edge + 12, 680)) == (200, 180, 160)


def test_덩이로_나눠_그려도_제목_크기는_영상_전체에서_같다(monkeypatch):
    sizes = []
    monkeypatch.setattr(F, "RENDER_CHUNK", 1)
    monkeypatch.setattr(F, "deck_pptx", lambda body, title_pt=None: (sizes.append(title_pt), (b"", []))[1])
    monkeypatch.setattr(F, "slide_pngs", lambda pptx: [b"p"])
    scenes = [{"visual": "cards", "headline": "짧은 제목", "items": []},
              {"visual": "cards", "headline": "운영 위원회가 맨 위에 있고 그 아래 세 팀이 각각 일을 맡습니다", "items": []}]
    assert F._render_steps(scenes, [1, 1]) == [[b"p"], [b"p"]]
    assert len(set(sizes)) == 1 and sizes[0] < 32


def _decks(monkeypatch):
    """그린 덱마다 (장 너비 인치, 높이/너비 비율, 장 수)."""
    from pptx import Presentation
    seen = []

    def fake(pptx, **_kwargs):
        prs = Presentation(io.BytesIO(pptx))
        seen.append((round(prs.slide_width / 914400, 1), round(prs.slide_height / prs.slide_width, 3), len(prs.slides)))
        return [_png(_COLORS[0], (1280, round(1280 * prs.slide_height / prs.slide_width))) for _ in prs.slides]
    monkeypatch.setattr(F, "slide_pngs", fake)
    return seen


def test_장면은_내용이_들어가는_작은_판에_자막_자리를_빼고_그린다(monkeypatch):
    seen = _decks(monkeypatch)
    spans, sentences = [{"start_ms": 0, "end_ms": 3000}, {"start_ms": 3000, "end_ms": 6000}], [[(0, 2500)], [(3000, 5500)]]
    cues = [[{"start_ms": 0, "end_ms": 2000, "text": "시작합니다."}], []]
    frames, warnings = build_frames([_cover_scene(), _cards_scene()], spans, sentences, cues, Motion(reveal=False))
    assert warnings == [] and seen == [(9.6, round(600 / 1280, 3), 2)]  # 표지도 내용 장면과 같은 판
    assert all(Image.open(io.BytesIO(f.png)).size == (1280, 720) for f in frames)
    seen.clear()
    build_frames([_cover_scene(), _cards_scene()], spans, sentences, [[], []], Motion(reveal=False, subtitles=False))
    assert seen == [(9.6, round(720 / 1280, 3), 2)]


def test_내용이_많은_장면은_더_큰_판에_그린다():
    rows = [[f"항목 {n}", "창고마다 따로 관리하던 정보를 한곳에서 관리합니다"] for n in range(1, 6)]
    table = {"visual": "table", "headline": "다섯 항목", "items": [], "table": {"columns": ["구분", "내용"], "rows": rows}}
    small, big = F._stages([_cards_scene(), table], {}, True)
    assert small[0] < big[0] and small[1] / small[0] == pytest.approx(600 / 1280, abs=1e-3)


def test_표지_그림은_동영상에만_있고_삽화가_있으면_그리지_않는다():
    from pptx import Presentation
    from daon2_user_api.studio_slide_render import deck_pptx

    def shapes(**extra):
        spec = {"visual": "cover", "headline": "창고 관리 시스템", "items": [], **extra}
        return len(Presentation(io.BytesIO(deck_pptx({"title": "", "slides": [spec]})[0])).slides[0].shapes)
    plain = shapes()
    assert shapes(stage=True) == plain + 3  # 원 두 개와 아이콘
    assert shapes(stage=True, illustration=_png((1, 2, 3))) == shapes(illustration=_png((1, 2, 3)))
