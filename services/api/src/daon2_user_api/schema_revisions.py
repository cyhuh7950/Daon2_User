"""이 코드가 받아들이는 DB 판(alembic revision). 이관 파일을 더하면 여기 한 곳에만 더한다(시험이 이관 파일과 견준다)."""
from __future__ import annotations

SUPPORTED: tuple[str, ...] = (
    "0070", "0071", "0072", "0073", "0074", "0075", "0076", "0077", "0078", "0079",
    "0080", "0081", "0082", "0083", "0084", "0085", "0086", "0087", "0088", "0089",
    "0090", "0091", "0092", "0093", "0094", "0095", "0096", "0097", "0098", "0099",
    "0100",
)


def since(first: str) -> frozenset[str]:
    """first 판부터 마지막 판까지. 목록에 없는 미래 판은 받지 않는다."""
    return frozenset(name for name in SUPPORTED if name >= first)
