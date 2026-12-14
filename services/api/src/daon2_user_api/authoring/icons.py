"""Lucide 아이콘 모듈: 슬라이드 항목 아이콘을 그릴 때 이름 검증·색 입힌 PNG·모델 안내 목록을 제공한다.

PNG 원본은 흰색 선·투명 배경 512px이며(third_party/lucide/png), 알파를 살려 원하는 색을 입힌다.
저장소 구조(services/api/src/...)와 Docker 구조(/app/src/...) 모두에서 parents[3]이 third_party의 부모이다.
"""

from __future__ import annotations

import io
import json
import re
from functools import lru_cache
from pathlib import Path

from PIL import Image

ICON_DIR = Path(__file__).resolve().parents[3] / "third_party" / "lucide"
_HEX = re.compile(r"^[0-9A-Fa-f]{6}$")


def _load_catalog() -> dict[str, list[str]]:
    with (ICON_DIR / "catalog.json").open(encoding="utf-8") as handle:
        return json.load(handle)


_CATALOG = _load_catalog()
ICON_NAMES: tuple[str, ...] = tuple(_CATALOG)
_NAME_SET = frozenset(ICON_NAMES)


def normalize(name: object) -> str | None:
    """소문자·앞뒤 공백을 정리해 목록에 있으면 이름, 아니면 None."""
    if not isinstance(name, str):
        return None
    cleaned = name.strip().lower()
    return cleaned if cleaned in _NAME_SET else None


# 모델이 자주 쓰지만 목록에 없는 이름 → 같은 뜻의 목록 이름
_ALIASES = {"home": "house", "farm": "wheat", "cook": "utensils", "cooking-pot": "utensils", "chef-hat": "utensils",
            "kitchen": "utensils", "kitchen-set": "utensils", "lunch-box": "utensils", "box": "package", "cart": "shopping-cart",
            "money": "coins", "hand-holding-heart": "hand-heart", "medical": "hospital", "delivery": "truck", "chat": "message-circle",
            "shop": "store", "education": "graduation-cap", "team": "users", "people": "users", "location": "map-pin",
            "warning": "triangle-alert", "idea": "lightbulb", "time": "clock", "security": "shield", "newspaper": "file-text",
            "trash": "trash-2", "gear": "settings", "edit": "pencil", "bar-chart": "chart-column", "pie-chart": "chart-pie"}


def pick(name: object, title: object = "") -> str | None:
    """생성 때 아이콘 고르기: 목록 이름 → 비슷한 이름(별칭·단수/복수) → 항목 제목에 든 뜻 낱말(2자 이상, 긴 낱말·앞쪽 낱말 먼저).
    맞는 것이 없으면 None(번호 원)."""
    if isinstance(name, str):
        cleaned = name.strip().lower().replace("_", "-").replace(" ", "-")
        for candidate in (cleaned, _ALIASES.get(cleaned), cleaned + "s", cleaned.removesuffix("s")):
            if candidate in _NAME_SET:
                return candidate
    text = str(title or "")
    found = [(-len(word), order, key) for key, words in _CATALOG.items() for order, word in enumerate(words)
             if len(word) >= 2 and word in text]
    return min(found, key=lambda f: f[:2])[2] if found else None


@lru_cache(maxsize=512)
def icon_png(name: str, color: str, px: int = 256) -> bytes | None:
    """흰색 원본의 알파를 쓰고 RGB를 color(6자리 hex)로 채운 PNG. 없는 이름이면 None."""
    key = normalize(name)
    if key is None:
        return None
    hex_color = color.lstrip("#")
    if not _HEX.match(hex_color):
        raise ValueError(f"색은 6자리 hex여야 합니다: {color!r}")
    rgb = tuple(int(hex_color[i : i + 2], 16) for i in (0, 2, 4))
    with Image.open(ICON_DIR / "png" / f"{key}.png") as source:
        alpha = source.convert("RGBA").getchannel("A")
    if px != alpha.width:
        alpha = alpha.resize((px, px), Image.LANCZOS)
    image = Image.new("RGBA", alpha.size, rgb + (0,))
    image.putalpha(alpha)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def prompt_catalog() -> str:
    """모델 안내용 한 줄 목록: "users(이웃·사람·주민), wallet(돈·비용·절약), …"."""
    return ", ".join(f"{name}({'·'.join(words)})" for name, words in _CATALOG.items())
