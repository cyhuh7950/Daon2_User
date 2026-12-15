"""스튜디오 슬라이드 PPTX·화면 그림 렌더러(슬라이드·동영상 디자인 1단계 작업 2)."""
from __future__ import annotations

import io
import zipfile
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from pptx import Presentation

from daon2_user_api import studio_slide_render as R
from daon2_user_api.studio_slide_render import PREVIEW_KIND, deck_pptx, preview_strip, strip_frames


def _items(n):
    return [{"title": f"제목{i}", "text": f"설명 글 {i}", "value": None} for i in range(n)]


BODY_3 = {"title": "가상 도서관", "slides": [
    {"visual": "cover", "headline": "가상 도서관 무인 대출", "items": [], "table": None, "chart": None, "notes": "", "refs": []},
    {"visual": "cards", "headline": "회원증만 대면 대출이 끝납니다", "items": _items(3), "table": None, "chart": None, "notes": "n", "refs": ["S1"]},
    {"visual": "steps", "headline": "반납은 세 단계로 끝납니다", "items": _items(3), "table": None, "chart": None, "notes": "n", "refs": ["S1"]},
]}


def make_strip(count, width, height):
    image = Image.new("RGB", (width, height * count), "white")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def test_deck_pptx는_장_수만큼_슬라이드를_만든다():
    pptx, overflow = deck_pptx(BODY_3)
    assert len(Presentation(io.BytesIO(pptx)).slides) == 3
    assert overflow == []


def test_soffice가_없으면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert preview_strip(deck_pptx(BODY_3)[0]) is None


def test_변환이_시간을_넘기면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    def raise_timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="soffice", timeout=1)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert preview_strip(b"pptx") is None


def test_strip_frames는_같은_높이로_자른다():
    frames = strip_frames(make_strip(3, 1280, 720), 3)
    assert [Image.open(io.BytesIO(f)).size for f in frames] == [(1280, 720)] * 3


def test_그림_종류는_png():
    assert PREVIEW_KIND == "png" and R.MAX_STRIP_BYTES == 32 * 1024 * 1024


@pytest.mark.skipif(shutil.which("soffice") is None or shutil.which("pdftoppm") is None, reason="LibreOffice·poppler 없음")
def test_실제_변환은_장_수만큼_높이를_가진다():
    image = Image.open(io.BytesIO(preview_strip(deck_pptx(BODY_3)[0])))
    assert image.width == 1280 and image.height == 720 * 3


@pytest.mark.skipif(shutil.which("soffice") is None or shutil.which("pdftoppm") is None, reason="LibreOffice·poppler 없음")
def test_slide_pngs_returns_one_png_per_slide():
    pngs = R.slide_pngs(deck_pptx(BODY_3)[0])
    assert pngs is not None and len(pngs) == 3
    assert all(Image.open(io.BytesIO(png)).size == (1280, 720) for png in pngs)


def test_slide_pngs는_도구가_없으면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert R.slide_pngs(deck_pptx(BODY_3)[0]) is None


def test_preview_strip은_slide_pngs를_이어_붙인다(monkeypatch):
    page = make_strip(1, 64, 36)
    monkeypatch.setattr(R, "slide_pngs", lambda pptx, **kw: [page, page])
    assert Image.open(io.BytesIO(preview_strip(b"pptx"))).size == (64, 72)
    monkeypatch.setattr(R, "slide_pngs", lambda pptx, **kw: None)
    assert preview_strip(b"pptx") is None


def test_시간이_넘으면_프로세스_묶음을_통째로_끈다(monkeypatch):
    import os
    killed = []

    class FakeProcess:
        pid = 4321
        returncode = None

        def communicate(self, timeout=None):
            if timeout is not None:
                raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout)
            return b"", b""

        def kill(self):
            killed.append("kill")

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: FakeProcess())
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append(("killpg", pid)), raising=False)
    with pytest.raises(subprocess.TimeoutExpired):
        R._run(["soffice"], 1)
    assert ("killpg", 4321) in killed or (not hasattr(os, "setsid") and "kill" in killed)


def test_studio_deck_shrinks_long_headlines_instead_of_overflowing() -> None:
    """스튜디오 덱은 긴 헤드라인을 줄여 그린다(넘침 장으로 보고하지 않는다)."""
    from daon2_user_api.studio_slide_render import deck_pptx
    long = "세 가지 강점으로 사업 위험을 줄이고 착수부터 운영까지 끊김 없이 이어 가며 품질을 단계마다 점검해 확인합니다 그리고 더 길게"
    body = {"title": "시험", "slides": [
        {"visual": "cover", "headline": "시험 덱", "items": [], "table": None, "chart": None, "notes": "", "refs": []},
        {"visual": "cards", "headline": long, "items": [{"title": "가", "text": "하나", "value": None},
                                                       {"title": "나", "text": "둘", "value": None}],
         "table": None, "chart": None, "notes": "", "refs": ["S1"]}]}
    import io as _io
    from pptx import Presentation
    from daon2_user_api.authoring.text_fit import measure_height
    content, overflow = deck_pptx(body)
    assert overflow == []
    slide = Presentation(_io.BytesIO(content)).slides[1]
    title = next(shape for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text == long)
    run = title.text_frame.paragraphs[0].runs[0]
    need = measure_height(long, font_name=run.font.name or "Malgun Gothic", size_pt=run.font.size.pt, width_emu=title.width - 2 * 91440)
    assert need <= title.height, "긴 헤드라인이 제목 상자 안에 들어간다(아래 카드와 겹치지 않음)"


def test_slide_pngs_logs_the_cause_on_timeout(monkeypatch, caplog):
    import logging
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")

    def raise_timeout(command, timeout_s, env=None):
        raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout_s)

    monkeypatch.setattr(R, "_run", raise_timeout)
    with caplog.at_level(logging.WARNING, logger=R.__name__):
        assert R.slide_pngs(b"pptx", timeout_s=7) is None
    record = next(r for r in caplog.records if r.name == R.__name__)
    assert record.levelno == logging.WARNING and record.exc_info is not None


FIXTURE = Path(__file__).parent / "fixtures" / "slides_basic_visuals_sample.json"


def _shown(slide):
    return " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)


def test_deck_moves_item_text_to_notes():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    pptx, _ = deck_pptx(body)
    prs = Presentation(io.BytesIO(pptx))
    slide = prs.slides[1]  # icon_rows
    notes = slide.notes_slide.notes_text_frame.text
    assert "함께 물을 주고" not in _shown(slide) and "함께 물을 주고" in notes
    assert "· 이웃과 가까워진다: 함께 물을 주고" in notes
    assert "이웃과 가까워진다" in _shown(slide)


def test_kpi_keeps_title_and_value_on_slide():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    prs = Presentation(io.BytesIO(deck_pptx(body)[0]))
    shown = _shown(prs.slides[0])
    assert "120" in shown and "340" in shown and "첫해에는" not in shown


def test_compare_keeps_text_on_slide():
    body = {"title": "t", "slides": [{"visual": "compare", "headline": "비교합니다", "items": [
        {"title": "가", "text": "왼쪽 설명입니다", "value": None}, {"title": "나", "text": "오른쪽 설명입니다", "value": None}],
        "table": None, "chart": None, "notes": "", "refs": []}]}
    assert R.labels_only(body["slides"])[0]["items"][0]["text"] == "왼쪽 설명입니다"
    prs = Presentation(io.BytesIO(deck_pptx(body)[0]))
    assert "왼쪽 설명입니다" in _shown(prs.slides[0])


def test_labels_only_does_not_mutate_input():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))
    before = json.dumps(body, ensure_ascii=False, sort_keys=True)
    out = R.labels_only(body["slides"])
    assert json.dumps(body, ensure_ascii=False, sort_keys=True) == before
    assert out[1]["items"][0]["text"] == "" and out[1]["notes"].startswith("· 이웃과 가까워진다: ")


def test_labels_only_appends_after_existing_notes_and_skips_empty():
    slides = [{"visual": "steps", "headline": "h", "notes": "기존 노트", "items": [
        {"title": "가", "text": "설명", "value": None}, {"title": "나", "text": "", "value": None}]},
        {"visual": "steps", "headline": "h", "notes": "그대로", "items": [{"title": "다", "text": "", "value": None}]}]
    out = R.labels_only(slides)
    assert out[0]["notes"] == "기존 노트\n\n· 가: 설명"
    assert out[1]["notes"] == "그대로"


def test_labels_only_keeps_text_when_nothing_else_shows():
    grid = {"visual": "grid", "headline": "h", "notes": "", "items": [{"title": "", "text": "설명만", "value": None}]}
    kpi_value = {"visual": "kpi", "headline": "h", "notes": "", "items": [{"title": "", "text": "값 설명", "value": "12"}]}
    kpi_none = {"visual": "kpi", "headline": "h", "notes": "", "items": [{"title": "", "text": "남김", "value": None}]}
    g, kv, kn = R.labels_only([grid, kpi_value, kpi_none])
    assert g["items"][0]["text"] == "설명만" and g["notes"] == ""
    assert kv["items"][0]["text"] == "" and kv["notes"] == "· 값 설명"
    assert kn["items"][0]["text"] == "남김" and kn["notes"] == ""


def test_전후_비교는_값이_없으면_설명을_장에_남긴다():
    from daon2_user_api.studio_slide_render import labels_only
    items = [{"title": "열기 전", "text": "한 달 500kg", "value": None}, {"title": "지금", "text": "한 달에 버린 양", "value": "150kg"}]
    out = labels_only([{"visual": "before_after", "headline": "h", "items": items, "notes": ""}])[0]
    assert out["items"][0]["text"] == "한 달 500kg"
    assert out["items"][1]["text"] == "" and "한 달에 버린 양" in out["notes"]


# ---------------------------------------------------------------- 글자 크기 짜임새(2026-12-15)

HEADLINES = ("혼자 먹는 저녁이 일주일에 5번에서 2번으로 줄었습니다", "동네 부엌 하나를 다섯 협력 기관이 둘러싸고 잇습니다",
             "운영 위원회가 맨 위에 있고 그 아래 세 팀이 각각 일을 맡습니다", "짧은 제목")


def _cards(headline: str) -> dict:
    return {"visual": "cards", "headline": headline, "notes": "", "refs": [],
            "items": [{"title": name, "text": "", "value": None} for name in ("하나", "둘", "셋")]}


def _titles(pptx: bytes, headlines) -> list:
    shapes = [shape for slide in Presentation(io.BytesIO(pptx)).slides for shape in slide.shapes if shape.has_text_frame]
    return [next(shape for shape in shapes if shape.text_frame.text == headline) for headline in headlines]


def _pt(shape) -> float:
    return shape.text_frame.paragraphs[0].runs[0].font.size.pt


def _malgun_bold_width(text: str, pt: float) -> float:
    """맑은 고딕 굵게(글꼴 파일에서 잰 글자 폭: 한글 1, 빈칸 0.352, 숫자 0.58)로 그린 한 줄 폭(EMU), 자간 좁힘은 빼지 않는다."""
    return sum(0.352 if ch == " " else 0.58 if ch.isdigit() else 1.0 for ch in text) * pt * 12700


def test_덱의_제목은_모두_같은_크기로_한_줄에_들어간다():
    pptx, _ = deck_pptx({"title": "", "slides": [_cards(text) for text in HEADLINES]})
    titles = _titles(pptx, HEADLINES)
    assert len({_pt(shape) for shape in titles}) == 1, "장마다 제목 크기가 다르지 않다"
    for shape in titles:
        assert _malgun_bold_width(shape.text_frame.text, _pt(shape)) * 0.97 <= shape.width - 2 * 91440
        assert shape.height < 2 * _pt(shape) * 1.2 * 12700, "제목 상자는 한 줄 높이"


def test_아주_긴_제목_하나가_다른_장_제목을_줄이지_않고_두_줄은_고르게_나눈다():
    long = "남은 식재료를 모아 요리하고 나누는 일이 이웃의 저녁과 동네의 쓰레기와 어르신의 건강을 함께 바꾸었습니다"
    pptx, _ = deck_pptx({"title": "", "slides": [_cards(long), _cards("짧은 제목")]})
    wide, short = _titles(pptx, (long, "짧은 제목"))
    assert _pt(short) == 32 and _pt(wide) == 24
    assert wide.width < short.width, "두 줄 제목은 상자를 좁혀 마지막 줄에 낱말 하나만 남지 않게 한다"


def test_제목과_이름표와_작은_글의_크기_차이가_크지_않다():
    body = {"title": "", "slides": [_cards(HEADLINES[0]), {**_cards(HEADLINES[1]), "visual": "kpi",
            "items": [{"title": "만족도", "text": "", "value": "87%"}, {"title": "감소", "text": "", "value": "30%"}]}]}
    slides = Presentation(io.BytesIO(deck_pptx(body)[0])).slides
    sizes = [{_pt(shape) for shape in slide.shapes if shape.has_text_frame and shape.text_frame.text} for slide in slides]
    assert min(sizes[0] | sizes[1]) >= 16
    assert max(sizes[1]) <= 54


def test_표지_제목도_한_줄에_들어가면_한_줄로_그린다():
    cover = {"visual": "cover", "headline": "남은 식재료를 이웃과 나누는 우리동네 공유부엌", "items": [], "notes": "", "refs": []}
    shape = _titles(deck_pptx({"title": "", "slides": [cover]})[0], [cover["headline"]])[0]
    assert _malgun_bold_width(cover["headline"], _pt(shape)) * 0.97 <= shape.width - 2 * 91440


def test_그림으로_바꿀_때_맑은_고딕_자리를_나눔고딕_하나로_채운다(monkeypatch, tmp_path):
    """서버에 맑은 고딕이 없으면 숫자만 다른 글꼴(DejaVu)로 나온다."""
    seen = {}

    def run(command, timeout_s, env=None):
        seen.setdefault("env", env)
        if env:
            seen.setdefault("conf", Path(env["FONTCONFIG_FILE"]).read_text(encoding="utf-8"))

    monkeypatch.setattr(R.shutil, "which", lambda name: name)
    monkeypatch.setattr(R, "_run", run)
    R.slide_pngs(deck_pptx({"title": "", "slides": [_cards("짧은 제목")]})[0])
    assert "맑은 고딕" in seen["conf"] and "NanumGothic" in seen["conf"]


def _odp(content):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.presentation")
        z.writestr("styles.xml", '<style:paragraph-properties fo:margin="0" style:text-autospace="ideograph-alpha"/>')
        z.writestr("content.xml", content)
    return buffer.getvalue()


def test_그림용_중간_파일은_한글과_숫자_사이_띄우기를_끄고_직선의_꺾인_경로를_지운다():
    """LibreOffice는 「1,200명」을 「1,200 명」처럼 벌리고, 직선 연결선에 꺾인 경로(svg:d)를 적는다."""
    line = '<draw:connector draw:type="line" svg:x1="1cm" svg:d="M0 1v-2h3v-4" svg:viewBox="0 0 3 4"/>'
    bent = '<draw:connector svg:d="M0 1v-2"/>'
    with zipfile.ZipFile(io.BytesIO(R.close_script_gaps(_odp("<style:paragraph-properties/>1,200명" + line + bent)))) as z:
        assert z.namelist()[0] == "mimetype"
        assert z.read("styles.xml").decode().count('style:text-autospace="none"') == 1 and b"ideograph" not in z.read("styles.xml")
        content = z.read("content.xml").decode()
    assert '<style:paragraph-properties style:text-autospace="none"/>1,200명' in content
    assert '<draw:connector draw:type="line" svg:x1="1cm"/>' in content and bent in content


@pytest.mark.parametrize("fail", [None, "bad_zip", "bad_data", "odp_error", "odp_timeout", "pdf_error"])
def test_중간_파일_변환이_실패하면_원래_덱을_바로_그린다(monkeypatch, fail):
    seen = []

    def run(command, timeout_s, env=None):
        if "--convert-to" not in command:
            return
        kind, name = command[command.index("--convert-to") + 1], Path(command[-1]).name
        out = Path(command[command.index("--outdir") + 1])
        if fail == "odp_timeout" and kind == "odp":
            raise subprocess.TimeoutExpired("soffice", timeout_s)
        if (fail, kind) == ("odp_error", "odp") or (fail, name) == ("pdf_error", "deck.odp"):
            raise subprocess.CalledProcessError(1, "soffice")
        if kind == "odp":
            data = {"bad_zip": b"x", "bad_data": _odp("가" * 400).replace("가".encode() * 3, b"\xff" * 9, 1)}.get(fail, _odp("<a/>"))
            (out / "deck.odp").write_bytes(data)
        else:
            seen.append(name)
            (out / "deck.pdf").write_bytes(b"%PDF")

    monkeypatch.setattr(R.shutil, "which", lambda name: name)
    monkeypatch.setattr(R, "_run", run)
    R.slide_pngs(b"pptx")
    assert seen == (["deck.pptx"] if fail else ["deck.odp"])


def test_채움_위_글자는_남색과_흰색만_쓰고_검정을_섞지_않는다():
    slide = {"visual": "funnel", "headline": "단계마다 줄어든다", "table": None, "chart": None, "notes": "", "refs": [],
             "items": [{"title": f"단계 {n}", "text": "", "value": f"{v}명"} for n, v in enumerate((1200, 900, 640, 410, 150))]}
    prs = Presentation(io.BytesIO(deck_pptx({"title": "", "slides": [slide]})[0]))
    colors = {str(run.font.color.rgb) for shape in prs.slides[0].shapes if shape.has_text_frame
              for para in shape.text_frame.paragraphs for run in para.runs if run.text.endswith("명")}
    assert len(colors) == 2 and "FFFFFF" in colors and "000000" not in colors



def test_도식_옆_이름표는_줄_수를_넉넉히_잡아도_칸_가운데에_온다():
    """어림보다 실제 줄 수가 적으면 위로 올라가 보였다(「안내를 신청했습니다」)."""
    from pptx.enum.text import MSO_ANCHOR
    slide = {"visual": "funnel", "headline": "단계마다 줄어든다", "table": None, "chart": None, "notes": "", "refs": [],
             "items": [{"title": f"안내를 신청했습니다 {n}", "text": "", "value": f"{v}명"} for n, v in enumerate((900, 640, 410))]}
    prs = Presentation(io.BytesIO(deck_pptx({"title": "", "slides": [slide]})[0]))
    labels = [s.text_frame for s in prs.slides[0].shapes if s.has_text_frame and s.text_frame.text.startswith("안내를")]
    assert len(labels) == 3 and {frame.vertical_anchor for frame in labels} == {MSO_ANCHOR.MIDDLE}


def test_핵심_메시지_장은_다른_장_제목_크기를_낮추지_않는다():
    """항목 없는 text 장은 제목을 따로 정한 크기로 그리므로 덱 제목 크기를 정할 때 빼야 한다."""
    from daon2_user_api.authoring.pptx_render import deck_title
    long = "남은 식재료가 이웃의 저녁과 동네의 쓰레기를 함께 바꾸었습니다"
    statement = {"visual": "text", "headline": long, "items": []}
    assert deck_title([_cards("짧은 제목"), statement]) == deck_title([_cards("짧은 제목")]) == 32
    assert deck_title([_cards("짧은 제목"), _cards(long)]) < 32


def test_한_줄에_드는_제목을_넘침으로_세지_않는다():
    from daon2_user_api.authoring.slide_plan import _measure
    slides = [_cards("1,200명 식재료를 나누는 함께 식사와 함께 모아 바꾸었습니다 저녁 동네의")]
    assert _measure(slides, None, view=R.labels_only, figures=True, shrink_title=True)[0] == {}


def test_도식_글자_크기_상한은_스튜디오에서만_쓴다():
    """figures 없이 그리는 덱(문서 작성)은 예전 크기 그대로다."""
    from daon2_user_api.authoring.pptx_render import render_deck
    slide = {**_cards("전과 후"), "visual": "before_after", "items": [
        {"title": "전", "text": "", "value": "500kg"}, {"title": "후", "text": "", "value": "150kg"}]}

    def value_pt(**kw):
        prs = Presentation(io.BytesIO(render_deck(None, [slide], title="", closing_note="", **kw).content))
        return next(run.font.size.pt for shape in prs.slides[0].shapes if shape.has_text_frame
                    for para in shape.text_frame.paragraphs for run in para.runs if run.text == "500kg")
    assert (value_pt(), value_pt(figures=True, shrink_title=True)) == (44, 45)
