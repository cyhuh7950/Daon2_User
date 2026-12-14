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


def test_pick_matches_words_not_fragments():
    """제목 낱말 속에 우연히 든 글자로 엉뚱한 아이콘을 고르지 않는다."""
    for title in ("의사결정", "의사소통", "문화재", "불만 처리"):
        assert icons.pick(None, title) is None, title
    assert icons.pick(None, "정보 보안") in ("shield-check", "lock")
    assert icons.pick(None, "도서 지역") == "map"
    assert icons.pick(None, "전문의 상담") == "message-circle"
    assert icons.pick(None, "농가에서") == icons.pick(None, "농가") == "wheat"
