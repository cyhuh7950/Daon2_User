"""확인 단계에 보일 장표 정보(설계 2026-12-14 제안서 템플릿 장표 §4.5·4.7): 템플릿마다 장표 수, 요구사항 대응표 항목 제안."""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping, Sequence

from ..studio_v2_generation import StudioCancelled
from .outline import MAX_ITEMS, PAGES_MAX
from .pptx_template_source import load_sheets
from .sheet_catalog import SheetBook, read_book
from .sheet_pages import MATRIX, MATRIX_TITLE, matrix_pages
from .template_choice import GENERATE_OPTION_PREFIX, NOTEBOOK_OPTION_PREFIX, notebook_source, option_origin

_LOG = logging.getLogger(__name__)
_TEMPLATES_MAX = 12


def promised(session: Mapping[str, Any]) -> bool:
    """확인 단계에서 「장표 N장」으로 보인 템플릿을 골랐는가."""
    counts, choice = (session.get("outline_meta") or {}).get("template_sheets"), session.get("template_choice")
    if not isinstance(counts, Mapping) or not isinstance(choice, Mapping):
        return False
    prefix = {"notebook": NOTEBOOK_OPTION_PREFIX, "generate": GENERATE_OPTION_PREFIX}.get(str(choice.get("origin")))
    return (f"{prefix}{choice.get('source_version_id')}" if prefix else str(choice.get("template_id"))) in counts


def template_books(context: Any, session: Mapping[str, Any], *, store: Any, reader: Any,
                   cancel_check: Callable[[], None] = lambda: None) -> tuple[dict[str, int], SheetBook | None]:
    """(선택지 id → 본문에 쓸 장표 수, 기본으로 쓸 템플릿의 장표). 장표로 쓸 수 없는 템플릿은 빠진다."""
    choices: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    notebook = notebook_source(session, "pptx")
    learning = session.get("style_source_version_id")
    if notebook:
        choices[NOTEBOOK_OPTION_PREFIX + notebook] = {"origin": "notebook", "source_version_id": notebook}
        order.append(NOTEBOOK_OPTION_PREFIX + notebook)
    try:
        if store is not None:
            default = store.org_default(context.tenant_id, "pptx")
            found = [row for row in store.list_for_workspace(context.tenant_id, context.workspace_id) if row.format == "pptx"]
            if default is not None:
                order.append(default.id)
                found = [default, *(row for row in found if row.id != default.id)]
            for row in found[:_TEMPLATES_MAX]:
                choices[row.id] = {"origin": option_origin(row), "template_id": row.id, "source_version_id": row.source_version_id}
    except StudioCancelled:
        raise
    except Exception:  # noqa: BLE001 — 저장소를 못 읽으면 장표 수를 보이지 않을 뿐이다
        _LOG.warning("AUTHORING_TEMPLATE_SHEETS_UNAVAILABLE")
    if isinstance(learning, str) and learning:
        choices[GENERATE_OPTION_PREFIX + learning] = {"origin": "generate", "source_version_id": learning}
        order.append(GENERATE_OPTION_PREFIX + learning)
    counts: dict[str, int] = {}
    first: SheetBook | None = None
    for name, choice in choices.items():
        cancel_check()
        original = load_sheets(context, {"format": "pptx", **choice}, store=store, reader=reader)
        book = read_book(original) if original else None
        if book is not None:
            counts[name] = len(book.choices)
            if name == order[0]:  # 큰 템플릿을 여럿 붙들지 않는다
                first = book
    return counts, first


def add_matrix(outline: Sequence[Mapping[str, Any]], next_key: int, requirements: Sequence[Mapping[str, Any]],
               book: SheetBook | None) -> tuple[list[dict[str, Any]], int]:
    """템플릿에 조견표 장이 있으면 목차 맨 앞에 「요구사항 대응표」를 요구 수에 맞는 장수로 넣는다. 작성자가 바꾸거나 지울 수 있다."""
    rows = [dict(row) for row in outline]
    pages = matrix_pages(requirements, book)
    if not pages or len(rows) >= MAX_ITEMS:
        return rows, next_key
    item = {"key": f"o{next_key}", "level": 1, "title": MATRIX_TITLE, "pages": min(PAGES_MAX, pages), "source": "default", "fill": MATRIX}
    return [item, *rows], next_key + 1
