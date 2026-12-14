"""코드가 받아들이는 DB 판이 마지막 이관 파일까지 닿는지 확인한다."""
from __future__ import annotations

import re
from pathlib import Path

API = Path(__file__).resolve().parents[1]
SRC = API / "src" / "daon2_user_api"


def _migrations() -> list[str]:
    return sorted({path.name[:4] for path in (API / "migrations" / "versions").glob("[0-9][0-9][0-9][0-9]_*.py")})


def test_지원하는_판은_이관_파일과_같다():
    from daon2_user_api.schema_revisions import SUPPORTED
    assert list(SUPPORTED) == [name for name in _migrations() if name >= SUPPORTED[0]]


def test_판_목록을_손으로_적은_곳이_없다():
    """여러 곳에 적은 목록에 0094~0096이 빠져 질문과 알림이 멈췄다(2026-12-14 실제 화면)."""
    listed = re.compile(r"""(['"]00\d\d['"]\s*,\s*){9}""")
    found = [path.name for path in SRC.rglob("*.py") if path.name != "schema_revisions.py" and listed.search(path.read_text(encoding="utf-8"))]
    assert found == []


def test_시작_판부터_고른다():
    from daon2_user_api.schema_revisions import SUPPORTED, since
    assert since("0073") == frozenset(name for name in SUPPORTED if name >= "0073")
    assert "0072" not in since("0073") and "9999" not in since("0073")
