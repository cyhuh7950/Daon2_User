"""목차 세션(WO-N12) 점검: RFP 목차 대비 빠진 항목, 목차에 연결하지 못한 요구사항. 모델을 부르지 않는 순수 함수."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from .outline import outline_labels, strip_numbering
from .rfp import overlap

RFP_TITLE_MATCH = 0.5


def rfp_missing_check(outline: Sequence[Mapping[str, Any]], rfp_outline: Sequence[Mapping[str, Any]], *,
                      origin: str | None = None) -> dict[str, Any]:
    """작성자 목차의 rfp_ref 또는 제목 낱말 겹침(≥ 0.5)으로 대응하지 못한 RFP 목차 항목. 목차를 RFP에서 가져왔으면(origin rfp) 0건."""
    items: list[dict[str, str]] = []
    if origin != "rfp" and rfp_outline:
        referenced = {item.get("rfp_ref") for item in outline if item.get("rfp_ref")}
        titles = [strip_numbering(item["title"]) for item in outline]
        labels = outline_labels(rfp_outline)
        for row in rfp_outline:
            title = strip_numbering(row["title"])
            if row["key"] in referenced or any(overlap(title, mine) >= RFP_TITLE_MATCH for mine in titles):
                continue
            items.append({"label": labels.get(row["key"], ""), "title": row["title"]})
    return {"id": "outline_rfp_missing", "title": "RFP 목차 대비 빠진 항목", "status": "done", "summary": {"missing": len(items)}, "items": items}


def unmapped_check(requirements: Sequence[Mapping[str, Any]], unmapped: Sequence[str]) -> dict[str, Any]:
    """작성 시작 때 목차 잎에 잇지 못한 요구사항(요구사항 순서)."""
    left = set(unmapped)
    items = [{"id": row["id"], "text": row.get("text", "")} for row in requirements if row["id"] in left]
    return {"id": "outline_requirements", "title": "목차에 연결하지 못한 요구사항", "status": "done", "summary": {"unmapped": len(items)}, "items": items}
