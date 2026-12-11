"""Lucide 아이콘 모듈 시험: 목록·PNG 자산 일치, 이름 정규화, 색 입히기, 안내문 목록."""

import io
from pathlib import Path

from PIL import Image

from daon2_user_api.authoring import icons

ICON_DIR = Path(__file__).resolve().parents[1] / "third_party" / "lucide"


def test_catalog_and_pngs_match():
    assert 150 <= len(icons.ICON_NAMES) <= 250
    for name in icons.ICON_NAMES:
        assert (ICON_DIR / "png" / f"{name}.png").is_file()
    for required in ("users", "graduation-cap", "wallet", "sprout", "droplets",
                     "wheat", "hand-heart", "recycle", "trending-up"):
        assert required in icons.ICON_NAMES


def test_normalize():
    assert icons.normalize(" Users ") == "users"
    assert icons.normalize("사람") is None and icons.normalize(None) is None and icons.normalize("") is None


def test_icon_png_recolors():
    png = icons.icon_png("users", "3B6FD8", px=64)
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    assert image.size == (64, 64)
    opaque = [p for p in image.getdata() if p[3] > 200]
    assert opaque and all(p[:3] == (0x3B, 0x6F, 0xD8) for p in opaque)
    assert icons.icon_png("no-such-icon", "FFFFFF") is None


def test_prompt_catalog_lists_every_icon():
    text = icons.prompt_catalog()
    assert all(f"{name}(" in text for name in icons.ICON_NAMES)
    assert "\n" not in text
