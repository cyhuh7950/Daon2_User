"""fit_plan 기본 경로 불변(문서 작성): 스튜디오용 선택 인자(view·figures·whole)를 주지 않으면 결과와 줄이기 요청이
origin/main(84587441) slide_plan으로 뽑아 둔 기준 자료와 글자 하나까지 같아야 한다."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from daon2_user_api.authoring.slide_plan import fit_plan

BASELINE = Path(__file__).parent / "fixtures" / "pptx_fit_baseline.json"
LONG = ("접수일부터 3일 안에 지급하며 한도는 1,000,000원이다 " * 5).strip()


def _slide(visual: str, headline: str, items: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"visual": visual, "headline": headline, "items": items, "table": None, "chart": None, "notes": "노트",
            "refs": ["S1"], "continued": False, **extra}


def _items(count: int, text: str, value: str | None = None) -> list[dict[str, Any]]:
    return [{"title": f"항목 {i + 1}", "text": text, "value": value} for i in range(count)]


def deck() -> list[dict[str, Any]]:
    return [
        _slide("cover", "보험금 지급 안내", []),
        _slide("cards", "네 가지를 먼저 확인합니다", _items(4, LONG)),
        _slide("steps", "여섯 단계로 처리합니다", _items(6, LONG)),
        _slide("kpi", "처리 시간이 줄었습니다", [{"title": "2024년 처리", "text": LONG, "value": "7일"},
                                       {"title": "2026년 처리", "text": LONG, "value": "3일"},
                                       {"title": "만족도", "text": "[S2] 응답 기준", "value": "87%"}]),
        _slide("compare", "두 방식을 견줍니다", _items(2, LONG * 2)),
        _slide("grid", "네 갈래로 나눕니다", _items(4, "짧은 설명")),
        _slide("icon_rows", "세 가지가 달라집니다", _items(3, LONG)),
        _slide("table", "기한과 한도를 정리합니다", [], table={"columns": ["구분", "기한", "한도"],
                                                  "rows": [[f"구분 {i}", LONG[:60], "3일"] for i in range(8)]}),
    ]


def record(**options: Any) -> dict[str, Any]:
    calls: list[str] = []

    def shorten(prompt: Any) -> dict[str, Any]:
        calls.append(prompt.user)
        rows = json.loads(prompt.user)
        return {"items": [{"id": row["id"], "text": row["text"][:row["max_chars"]]} for row in rows if not row["id"].endswith("1.text")]}

    slides, remaining = fit_plan(deck(), None, shorten=shorten, **options)
    return {"slides": slides, "remaining": [list(row) for row in remaining], "calls": calls}


@pytest.mark.parametrize("case,options", [("split", {}), ("fixed", {"split": False})])
def test_fit_plan_default_path_is_unchanged(case: str, options: dict[str, Any]) -> None:
    expected = json.loads(BASELINE.read_text(encoding="utf-8"))[case]
    got = record(**options)
    assert got["calls"] == expected["calls"] and len(got["calls"]) == 1
    assert json.dumps(got, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False)
