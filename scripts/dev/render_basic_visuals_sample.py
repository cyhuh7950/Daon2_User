"""기본형 보강 견본 비교(개발용): 승인된 샘플 그림과 실제 엔진 결과를 나란히 보고, 변환 시간 비율을 잰다.

사용: PYTHONPATH=services/api/src python scripts/dev/render_basic_visuals_sample.py [출력 폴더]
출력 폴더 기본값은 시스템 임시 폴더 아래 basic-visuals-sample. 저장소 안에는 쓰지 않는다.
- 장별 PNG(slide-1..4.png): 목표 사양(slides_basic_visuals_target.json)을 deck_pptx로 그려 LibreOffice impress_png_Export(1600x900)로 낸다.
- compare.png: 장마다 [샘플 왼쪽(지금) | 샘플 오른쪽(목표) | 실제 엔진 결과].
- 시간: 같은 10장 덱을 (기준) 샘플 사양+render_deck(figures=False) / (새) 목표 사양+deck_pptx로 만들어 LibreOffice로 변환하는 시간,
  각각 3회 중 최고. ratio = 새/기준.
환경 변수 SOFFICE로 soffice 경로를 바꿀 수 있다.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "services" / "api" / "tests" / "fixtures"
SAMPLE_IMAGE = ROOT / "docs" / "superpowers" / "specs" / "assets" / "2026-12-11-basic-visuals-sample.png"
SOFFICE = os.environ.get("SOFFICE") or shutil.which("soffice.com") or shutil.which("soffice") \
    or r"C:/Program Files/LibreOffice/program/soffice.com"
COVER = {"visual": "cover", "headline": "도시 텃밭", "items": [], "table": None, "chart": None, "notes": "", "refs": []}
RUNS = 3


def _convert(args: list[str], profile: Path, timeout: int = 180) -> None:
    command = [SOFFICE, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore", *args]
    subprocess.run(command, check=True, capture_output=True, timeout=timeout)


def _png(pptx: Path, out_dir: Path, profile: Path) -> Path:
    options = json.dumps({"PixelWidth": {"type": "long", "value": "1600"}, "PixelHeight": {"type": "long", "value": "900"}})
    _convert(["--convert-to", f"png:impress_png_Export:{options}", "--outdir", str(out_dir), str(pptx)], profile)
    return out_dir / (pptx.stem + ".png")


def _ten(slides: list[dict]) -> list[dict]:
    """표지 + 4장 반복 9장 = 10장."""
    return [COVER, *(slides * 3)[:9]]


def _best_time(pptx_builder, work: Path, profile: Path) -> float:
    best = float("inf")
    for run in range(RUNS):
        start = time.perf_counter()
        data = pptx_builder()
        path = work / f"timing-{run}.pptx"
        path.write_bytes(data)
        _convert(["--convert-to", "pdf", "--outdir", str(work), str(path)], profile)
        best = min(best, time.perf_counter() - start)
    return best


def main() -> int:
    from PIL import Image
    from daon2_user_api.authoring.pptx_render import render_deck
    from daon2_user_api.studio_slide_render import CLOSING_NOTE, deck_pptx

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir()) / "basic-visuals-sample"
    out.mkdir(parents=True, exist_ok=True)
    profile = out / "lo-profile"
    target = json.loads((FIXTURES / "slides_basic_visuals_target.json").read_text(encoding="utf-8"))
    sample = json.loads((FIXTURES / "slides_basic_visuals_sample.json").read_text(encoding="utf-8"))

    # 1) 장별 PNG: 장 하나짜리 덱으로 각각 내보낸다(impress_png_Export는 첫 장만 낸다)
    ours: list[Image.Image] = []
    for index, slide in enumerate(target["slides"], 1):
        data, overflow = deck_pptx({"title": target["title"], "slides": [slide]})
        if overflow:
            print(f"경고: 장 {index} 넘침 {overflow}")
        path = out / f"slide-{index}.pptx"
        path.write_bytes(data)
        ours.append(Image.open(_png(path, out, profile)).convert("RGB"))

    # 2) 비교 그림: 샘플 그림의 행을 잘라 [지금 | 목표 | 우리]
    sheet = Image.open(SAMPLE_IMAGE).convert("RGB")
    w, h = sheet.size
    half = w // 2
    # 샘플 그림은 고정 배치다: 장 카드 4행(y 120+620k, 높이 540), 왼쪽 카드 x 30~990, 오른쪽 x 1020~1980(원본 2010x2580)
    assert (w, h) == (2010, 2580), f"샘플 그림 크기가 달라짐: {(w, h)}"
    rows = [(120 + 620 * k, 660 + 620 * k) for k in range(4)]
    cell_w, gap = 800, 8
    pieces = []
    for (y0, y1), mine in zip(rows, ours):
        left = sheet.crop((30, y0, 990, y1))
        right = sheet.crop((1020, y0, 1980, y1))
        height = int(cell_w * 9 / 16)
        pieces.append([im.resize((cell_w, height)) for im in (left, right, mine)])
    height = pieces[0][0].height
    canvas = Image.new("RGB", (cell_w * 3 + gap * 2, (height + gap) * len(pieces)), (230, 235, 245))
    for r, row in enumerate(pieces):
        for c, im in enumerate(row):
            canvas.paste(im, (c * (cell_w + gap), r * (height + gap)))
    compare = out / "compare.png"
    canvas.save(compare)

    # 3) 시간: 기준(옛 사양 10장, render_deck figures=False, labels_only 없음) vs 새(목표 사양 10장, deck_pptx)
    base = _best_time(lambda: render_deck(None, _ten(sample["slides"]), title=sample["title"], closing_note=CLOSING_NOTE,
                                          shrink_title=True, figures=False).content, out, profile)
    new = _best_time(lambda: deck_pptx({"title": target["title"], "slides": _ten(target["slides"])})[0], out, profile)
    ratio = new / base
    print(f"baseline={base:.2f}s new={new:.2f}s ratio={ratio:.2f}")
    print(f"compare={compare}")
    print("ratio <= 2.0" if ratio <= 2.0 else "ratio > 2.0 (초과)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
