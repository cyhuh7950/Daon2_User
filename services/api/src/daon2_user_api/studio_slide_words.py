"""스튜디오 슬라이드·동영상 계획의 긴 제목과 번호뿐인 이름표를 짧은 말로 바꾼다(2026-12-15 실제 화면).

모델이 제목을 47~59자로 쓰면 가장 작은 덱 제목 크기에서도 두 줄이 되고, 단계 이름을 「1」·「2」로 적으면 장에 번호만 남는다.
그런 장이 있을 때만 줄이기 요청을 한 번 보낸다. 답이 없거나 조건(한 줄·원문에 있는 숫자와 단위만)에 안 맞으면 원래 글을 둔다.
도식이 넘치는지 재기(fit_plan·keep_whole) 전에 부른다.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

from .authoring import slide_plan as P
from .authoring.pptx_layouts import is_statement, one_line_chars
from .authoring.pptx_render import WIDE

LABEL_CHARS = 12  # 지시문이 권하는 이름표 길이
LABEL_MAX = 20
Words = Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
_CIRCLED = "①②③④⑤⑥⑦⑧⑨"
_ORDER = re.compile(r"[(\[]?\s*(?:제|단계|step|no\.?)?\s*(\d{1,2})\s*(?:단계|번째|번)?\s*[)\]]?\s*[.:]?", re.I)
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([십백천만억조]*\s*[^\s\d]?)")


def _order(title: str) -> int | None:
    """번호뿐인 이름표(「1」·「2단계」·「③」)의 번호. 다른 말이 있으면 None."""
    if len(title) == 1 and title in _CIRCLED:
        return _CIRCLED.index(title) + 1
    found = _ORDER.fullmatch(title)
    return int(found.group(1)) if found else None


def _numbered(slide: Mapping[str, Any]) -> bool:
    """모든 이름표가 1부터 차례로 매긴 번호이고 설명이 따로 있다(날짜·거꾸로 매긴 등급은 뜻이 있으므로 아니다)."""
    items = slide["items"]
    return len(items) > 1 and all(item["text"] and _order(item["title"]) == k for k, item in enumerate(items, 1))


def _amounts(text: str) -> set[tuple[str, str]]:
    """숫자와 바로 뒤 단위의 첫 글자까지(「910,000천원」과 「910,000원」을 가른다)."""
    return {(number.replace(",", ""), re.sub(r"\s", "", unit)) for number, unit in _AMOUNT.findall(text)}


def with_short_words(slides: Sequence[Mapping[str, Any]], shorten: P.Shorten, *, headlines: bool = True) -> list[dict[str, Any]]:
    """한 줄에 들지 않는 제목을 줄이고 번호뿐인 이름표를 이름으로 바꾼 장 목록. headlines가 False면(사용자가 확정한 제목) 제목은 묻지 않는다."""
    out = [{**slide, "items": [dict(item) for item in slide["items"]]} for slide in slides]
    wanted: dict[str, dict[str, Any]] = {}

    def want(slot: str, text: str, limit: int) -> None:
        wanted[slot] = {"id": slot, "text": text, "max_chars": limit}
    for index, slide in enumerate(out):
        room = one_line_chars(slide["headline"], WIDE[0])
        if headlines and room is not None and slide["visual"] not in ("cover", "section") and not is_statement(slide):
            want(f"{index}:headline", slide["headline"], room)
        for k, item in enumerate(slide["items"] if _numbered(slide) else []):
            # 짧은 설명은 그대로 이름이 된다. 긴 설명은 이름을 묻고, 답이 없을 때 장에 설명이 보이게 번호를 비운다(값이 있으면 값만 남으므로 옮긴다)
            if len(item["text"]) <= LABEL_MAX or item.get("value"):
                item["title"], item["text"] = item["text"], ""
            else:
                item["title"] = ""
            if len(item["title"] or item["text"]) > LABEL_MAX:
                want(f"{index}:items.{k}.title", item["title"] or item["text"], LABEL_CHARS)
    if not wanted:
        return out
    data = shorten(P.shorten_prompt(list(wanted.values())))
    rows = data.get("items") if isinstance(data, Mapping) else None
    for row in rows if isinstance(rows, list) else []:
        asked = wanted.get(str(row.get("id"))) if isinstance(row, Mapping) else None
        text = P._s(P._unescaped(row.get("text"))) if asked else ""
        if not asked or not text or not _amounts(text) <= _amounts(asked["text"]):
            continue
        index, slot = asked["id"].split(":", 1)
        if slot == "headline":
            if one_line_chars(text, WIDE[0]) is None:
                out[int(index)]["headline"] = text
        elif len(text) <= LABEL_MAX and _order(text) is None:
            item = out[int(index)]["items"][int(slot.split(".")[1])]
            item["title"], item["text"] = text, asked["text"]
    return out
