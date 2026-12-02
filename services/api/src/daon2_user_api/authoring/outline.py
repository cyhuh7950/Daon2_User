"""작성자 목차: 모양 검사, 번호, 잎, 장(1단계) 작성 계획. 모델·저장소를 부르지 않는 순수 함수."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping, Sequence

from .templates import AuthoringError

OUTLINE_TEMPLATES = frozenset({"rfp_response_proposal", "reference_proposal_draft"})
MAX_LEVEL = 3
MAX_ITEMS = 400
MAX_LEAVES = 300
TITLE_MAX = 120
PAGES_MAX = 300
SOURCES = ("file", "rfp", "default", "user")

_KEY = re.compile(r"^o(\d+)$")
_ROMAN = ("Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ", "Ⅸ", "Ⅹ")
_RFP_REF_MAX = 64


def _invalid() -> AuthoringError:
    return AuthoringError("AUTHORING_INPUT_INVALID", 422)


def _too_large() -> AuthoringError:
    return AuthoringError("AUTHORING_OUTLINE_TOO_LARGE", 422)


def _is_int(value: Any) -> bool:
    return type(value) is int


def _is_leaf_at(outline: Sequence[Mapping[str, Any]], index: int) -> bool:
    return index + 1 >= len(outline) or outline[index + 1]["level"] <= outline[index]["level"]


def validate_outline(items: Sequence[Mapping[str, Any]], *, previous: Sequence[Mapping[str, Any]] = (),
                     next_key: int) -> tuple[list[dict[str, Any]], int]:
    """목차 모양을 검사하고 정리한다. (정리된 목차, 다음 next_key)를 돌려준다."""
    if not isinstance(items, (list, tuple)) or not items:
        raise _invalid()
    if len(items) > MAX_ITEMS:
        raise _too_large()
    if not _is_int(next_key) or next_key < 1:
        raise _invalid()
    before = {row.get("key"): row for row in previous if isinstance(row, Mapping)}
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    counter = next_key
    for item in items:
        found = _KEY.fullmatch(item["key"]) if isinstance(item, Mapping) and isinstance(item.get("key"), str) else None
        if found:
            counter = max(counter, int(found.group(1)) + 1)
    last_level = 0
    for item in items:
        if not isinstance(item, Mapping):
            raise _invalid()
        level, title, pages = item.get("level"), item.get("title"), item.get("pages")
        if not _is_int(level) or not 1 <= level <= MAX_LEVEL or level > last_level + 1:
            raise _invalid()
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= TITLE_MAX:
            raise _invalid()
        if pages is not None and (not _is_int(pages) or not 1 <= pages <= PAGES_MAX):
            raise _invalid()
        source = item.get("source")
        if source is not None and source not in SOURCES:
            raise _invalid()
        rfp_ref = item.get("rfp_ref")
        if rfp_ref is not None and (not isinstance(rfp_ref, str) or len(rfp_ref) > _RFP_REF_MAX):
            raise _invalid()
        title = title.strip()
        key = item.get("key")
        if key is None:
            key, source = f"o{counter}", "user"
            counter += 1
        else:
            match = _KEY.fullmatch(key) if isinstance(key, str) else None
            if match is None or key in seen:
                raise _invalid()
            old = before.get(key)
            if old is None and previous and int(match.group(1)) < next_key:
                key, source = f"o{counter}", "user"  # 지운 항목의 key는 세션 안에서 다시 쓰지 않는다
                counter += 1
            if old is not None:
                source = old.get("source") if old.get("title") == title and old.get("source") in SOURCES else "user"
            elif previous or source is None:
                source = "user"
        seen.add(key)
        row: dict[str, Any] = {"key": key, "level": level, "title": title, "pages": pages, "source": source}
        if rfp_ref is not None:
            row["rfp_ref"] = rfp_ref
        result.append(row)
        last_level = level
    if sum(1 for index in range(len(result)) if _is_leaf_at(result, index)) > MAX_LEAVES:
        raise _too_large()
    return result, counter


def leaves(outline: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(item) for index, item in enumerate(outline) if _is_leaf_at(outline, index)]


def ancestors(outline: Sequence[Mapping[str, Any]], key: str) -> list[dict[str, Any]]:
    """key 항목의 윗 항목들(1단계부터 가까운 부모까지)."""
    stack: list[Mapping[str, Any]] = []
    for item in outline:
        while stack and stack[-1]["level"] >= item["level"]:
            stack.pop()
        if item["key"] == key:
            return [dict(row) for row in stack]
        stack.append(item)
    return []


def outline_labels(outline: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """항목 번호표: 1단계 "Ⅲ"(열 번째까지, 이후 숫자), 2단계 "Ⅲ-1", 3단계 "Ⅲ-1-2"."""
    counts = [0, 0, 0]
    labels: dict[str, str] = {}
    for item in outline:
        level = item["level"]
        counts[level - 1] += 1
        for deeper in range(level, MAX_LEVEL):
            counts[deeper] = 0
        head = _ROMAN[counts[0] - 1] if counts[0] <= len(_ROMAN) else str(counts[0])
        labels[item["key"]] = "-".join([head, *(str(number) for number in counts[1:level])])
    return labels


def outline_signature(outline: Sequence[Mapping[str, Any]]) -> str:
    rows = [[item["key"], item["level"], item["title"]] for item in leaves(outline)]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def plan_from_outline(outline: Sequence[Mapping[str, Any]],
                      requirement_map: Mapping[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """1단계 항목마다 작성 계획 한 줄. 요구사항은 하위 잎에 연결된 것의 합."""
    requirement_map = requirement_map or {}
    plan: list[dict[str, Any]] = []
    for index, item in enumerate(outline):
        if item["level"] == 1:
            plan.append({"key": item["key"], "title": item["title"], "purpose": "", "knowledge_refs": [], "requirement_ids": []})
        if _is_leaf_at(outline, index) and plan:
            for requirement_id in requirement_map.get(item["key"], []):
                if requirement_id not in plan[-1]["requirement_ids"]:
                    plan[-1]["requirement_ids"].append(requirement_id)
    return plan
