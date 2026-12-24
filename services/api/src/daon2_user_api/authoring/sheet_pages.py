"""저장한 목차·장표에서 덱 쪽 만들기(설계 2026-12-14 제안서 템플릿 장표 §4.5·4.8). 완료 단계와 내려받기가 같이 쓴다."""
from __future__ import annotations

import re
from math import ceil
from typing import Any, Mapping, Sequence

from .outline import NO_EXCLUDES, outline_labels
from .outline_pages import fixed_pages
from .pptx_sheet_deck import CONTINUED, SheetDeck, _matrix_cell, pack_groups, render_sheets
from .sheet_catalog import SheetBook, clean_original
from .slide_plan import _clip, slide_shape
from .storyline import leaf_location

MATRIX = "matrix"
MATRIX_TITLE = "요구사항 대응표"
_MARKS = "가나다라마바사아자차카타파하"
_GROUPS = (("SFR", "기능 요구사항"), ("PER", "성능 요구사항"), ("SIR", "시스템 장비 구성·인터페이스 요구사항"), ("ECR", "시스템 장비 구성 요구사항"),
           ("INR", "인터페이스 요구사항"), ("IFR", "인터페이스 요구사항"), ("DAR", "데이터 요구사항"), ("TER", "시험 요구사항"), ("SER", "보안 요구사항"),
           ("QUR", "품질 요구사항"), ("COR", "제약사항"), ("PMR", "프로젝트 관리 요구사항"), ("PSR", "프로젝트 지원 요구사항"))
_AGENCY = re.compile(r"(?:발주|주관|수요)\s*(?:기관|처)(?:명)?\s*[:：|\t]\s*([^\n,/|(\t]{2,30})")
_LINE_HEAD = r"^[^\S\n]*(?:[□■○●◦·▪※\-]|\d+[.)]|[가-하][.)])?[^\S\n]*"
_LINE_VALUE = r"[^\S\n]*\n[^\S\n]*([^\n:：|\t]{2,60}?)[^\S\n]*$"  # 이름 다음 줄에 적은 값(표를 옮긴 원문)
_AGENCY_BELOW = re.compile(_LINE_HEAD + r"(?:발주|주관|수요)\s*기관(?:명)?" + _LINE_VALUE, re.M)
_PROJECT = re.compile(_LINE_HEAD + r"(?:사업|과업|용역)\s*명\s*[:：|\t]\s*([^\n|\t]{4,60}?)[^\S\n]*$", re.M)
_PROJECT_BELOW = re.compile(_LINE_HEAD + r"(?:사업|과업|용역)\s*명" + _LINE_VALUE, re.M)
# 이름 다음 줄이 값이 아니라 다음 항목인 것: 번호·기호로 시작하는 줄, 「사업기간」·「수행기관」 같은 이름
_NOT_VALUE = re.compile(r"^(?:[□■○●◦·▪※\-]|\d+[.)]|[가-하][.)])|^(?:사업|과업|용역|계약|입찰)\s*(?:명|기간|금액|예산|방법|방식)"
                        r"|^(?:사업|과업|용역|제안|추진)?\s*(?:비|개요|목적|범위|내용|배경|대상|목표|규모|근거|일정)(?:\s*\(.*\))?$"
                        r"|^(?:발주|주관|수요|수행|참여|전담|협력)\s*(?:기관|처|사|업체)(?:명)?$|담당|(?:다|함|음)\.?$")
_COMPANY = re.compile(r"(?:회사명|제안사(?:명)?|업체명|상호)\s*[:：|\t]\s*([^\n,/|\t]{2,30})")
_CORPORATE = re.compile(r"(?:㈜|\(주\)|주식회사)\s?[가-힣A-Za-z0-9]{2,20}|[가-힣A-Za-z0-9]{2,20}\s?(?:㈜|\(주\))")


def is_matrix(outline: Sequence[Mapping[str, Any]], unit: Mapping[str, Any]) -> bool:
    return any(item["key"] == unit.get("outline_key") and item.get("fill") == MATRIX for item in outline)


def has_sheets(units: Sequence[Mapping[str, Any]]) -> bool:
    return any(isinstance(row.get("sheet"), int) and row.get("values") for unit in units for row in unit.get("slides") or [])


def all_sheets(content: Mapping[str, Any]) -> bool:
    """본문 장표가 모두 템플릿 장표인가. 앞서 만든 세션·일부를 기본 디자인으로 기획했거나 쓴 세션은 아니다."""
    outline = content.get("outline") or []
    rows = [row for unit in content.get("units") or [] if not is_matrix(outline, unit) for row in unit.get("slides") or []]
    return all(isinstance(row.get("sheet"), int) and (not row.get("slide") or isinstance(row.get("values"), Mapping)) for row in rows)


def _below(pattern: re.Pattern[str], texts: Sequence[str]) -> str:
    return next((found[1].strip() for text in texts for found in pattern.finditer(text) if not _NOT_VALUE.search(found[1].strip())), "")


def labelled_project(rfp: Sequence[str], spoken: Sequence[str] = ()) -> str:
    """제안요청서에 「사업명」으로 적힌 이름. 원문에서 띄어쓰기가 사라졌으면 작성자가 쓴 글(spoken)의 띄어쓰기를 따른다."""
    name = next((found[1].strip() for text in rfp for found in _PROJECT.finditer(text)), "") or _below(_PROJECT_BELOW, rfp)
    if not name:
        return ""
    letters = r"\s*".join(re.escape(letter) for letter in re.sub(r"\s", "", name))
    same = [re.sub(r"\s+", " ", found[0]) for text in spoken for found in re.finditer(letters, text)]
    return max([name, *same], key=lambda text: text.count(" "))


def proposer_name(profile: str) -> str:
    named = _COMPANY.search(profile) or _CORPORATE.search(profile)
    return (named[1] if named.re is _COMPANY else named[0]).strip() if named else ""


def cover_of(project: str, title: str, date: str, rfp: Sequence[str], profile: str) -> dict[str, str]:
    """표지·머리말 값. 발주기관은 제안요청서에서, 제안사는 작성자 입력에서만 찾고 없으면 비운다."""
    agency = next((found[1].strip() for text in rfp for found in [_AGENCY.search(text)] if found), "") or _below(_AGENCY_BELOW, rfp)
    return {"title": "제안서" if project else title, "project": project, "date": date, "agency": agency,
            "proposer": proposer_name(profile)}


def requirement_groups(requirements: Sequence[Mapping[str, Any]], name_limit: int = 60) -> list[dict[str, Any]]:
    """요구를 번호 머리(SFR·SER…)나 분류로 묶는다. 원문에 번호가 없던 요구(REQ-)는 분류 이름이 없으면 「요구사항」."""
    groups: dict[str, list[dict[str, str]]] = {}
    for row in requirements:
        number = str(row["id"])
        head = re.match(r"[A-Z]{2,4}", number)
        known = dict(_GROUPS).get(head[0]) if head else None
        title = f"{known} ({head[0]})" if known and head else str(row.get("category") or "").strip() or "요구사항"
        text = re.sub(r"\s+", " ", str(row.get("text") or "")).strip()
        groups.setdefault(title, []).append({"no": number, "name": _clip(text.removeprefix(number).strip(" :-"), name_limit)})
    known_titles = {f"{name} ({head})" for head, name in _GROUPS}
    ordered = sorted(groups.items(), key=lambda item: item[0] not in known_titles)  # 번호가 없던 요구(예산·기간 등)는 뒤에 모은다
    return [{"title": title, "rows": rows} for title, rows in ordered]


def matrix_pages(requirements: Sequence[Mapping[str, Any]], book: SheetBook | None) -> int:
    """대응표에 필요한 장 수(묶음마다 표 하나씩 새로 시작한다)."""
    tables = [table.max_rows for table in book.matrix.tables] if book is not None and book.matrix is not None else []
    if not tables or not requirements:
        return 0
    each = max(1, min(tables))
    return max(1, ceil(len(pack_groups([(group["title"], group["rows"]) for group in requirement_groups(requirements)], each)) / len(tables)))


def matrix_rows(content: Mapping[str, Any], n: int) -> list[dict[str, Any]]:
    """대응표 잎의 장표 행(모델을 부르지 않는다). 쪽 번호는 덱을 만들 때 넣는다."""
    rows = [[row["no"], _matrix_cell("명칭", row)] for group in requirement_groups(content.get("requirements") or []) for row in group["rows"]]
    size, more = divmod(len(rows), n)  # 앞 장부터 하나씩 더 담아 빈 장이 생기지 않게 한다
    out = []
    for index in range(n):
        headline = MATRIX_TITLE if n == 1 else f"{MATRIX_TITLE} {index + 1}/{n}"
        start = index * size + min(index, more)
        part = rows[start:start + size + (index < more)]
        slide = slide_shape({"visual": "table" if part else "text", "headline": headline, "items": [],
                             "table": {"columns": ["번호", "요구사항"], "rows": part} if part else None})
        out.append({"slide_no": index + 1, "headline": headline, "type": "table", "purpose": "", "needs": "", "status": "done", "slide": slide,
                    "flags": []})
    return out


def deck_pages(content: Mapping[str, Any], cover: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """(장표 덱의 쪽, 쪽마다 점검 위치). 순서는 표지 → 목차 → 목차 항목 순(1단계마다 장 구분, 대응표는 장 구분 없음)."""
    outline = content.get("outline") or []
    labels = outline_labels(outline)
    units: dict[str, list[Mapping[str, Any]]] = {}
    for unit in content.get("units") or []:
        units.setdefault(str(unit.get("section_key") or ""), []).append(unit)
    pages: list[dict[str, Any]] = [{"kind": "cover", "project": cover.get("project"), "subtitle": cover.get("subtitle"), "date": cover.get("date")}]
    locations = ["표지"]
    for _ in range(fixed_pages(outline, "pptx", NO_EXCLUDES)["toc"]):
        pages.append({"kind": "toc"})
        locations.append("목차")
    has_matrix = any(item.get("fill") == MATRIX for item in outline)
    number = 0
    for chapter in (item for item in outline if item["level"] == 1):
        if chapter.get("fill") != MATRIX:
            number += 1
            pages.append({"kind": "section", "chapter": number, "chapter_title": chapter["title"]})
            locations.append(labels.get(chapter["key"], ""))
        for unit in units.get(chapter["key"], []):
            rows = list(unit.get("slides") or [])
            for index, row in enumerate(rows):
                if chapter.get("fill") == MATRIX:
                    groups = requirement_groups(content.get("requirements") or []) if index == 0 else []
                    pages.append({"kind": "matrix", "section_title": unit["title"], "groups": groups})
                else:
                    pages.append(_body(row, index, unit, labels, number, chapter["title"], has_matrix))
                locations.append(leaf_location(labels, unit, index + 1, len(rows)))
    return pages, locations


def _body(row: Mapping[str, Any], index: int, unit: Mapping[str, Any], labels: Mapping[str, str], chapter: int, title: str,
          has_matrix: bool) -> dict[str, Any]:
    parts = labels.get(str(unit.get("outline_key") or ""), "").split("-")[1:]
    names = [str(name) for name in row.get("requirements") or []]
    shown = [name for name in names if has_matrix or not name.startswith("REQ-")]  # 원문에 없던 번호는 대응표가 있을 때만 보인다
    slide = row.get("slide") or {}
    notes = [str(slide.get("notes") or "").strip(), "관련 요구: " + ", ".join(shown) if len(shown) > 1 else ""]
    mark = f"{_MARKS[index]}. " if index < len(_MARKS) else ""
    return {"kind": "body", "sheet": row["sheet"], "chapter": chapter, "chapter_title": title,
            "section_title": f"{'.'.join(parts)}. {unit['title']}" if parts else unit["title"], "headline": f"{mark}{row['headline']}",
            "requirement": shown[0] if shown else "", "requirements": names, "values": row.get("values") or {},
            "notes": "\n".join(note for note in notes if note), "refs": slide.get("refs") or [], "basis": slide.get("basis")}


def draw(content: Mapping[str, Any], template: bytes, cover: Mapping[str, Any], *, closing_note: str = "") -> tuple[SheetDeck, list[str]]:
    """template은 옛 자료를 지운 장표 파일(`SheetBook.content`)."""
    pages, locations = deck_pages(content, cover)
    deck = render_sheets(template, pages, title=str(cover.get("title") or "제안서"), agency=str(cover.get("agency") or ""),
                         proposer=str(cover.get("proposer") or ""), closing_note=closing_note)
    return deck, [locations[at] + (CONTINUED if number and deck.origins[number - 1] == at else "") for number, at in enumerate(deck.origins)]


def draw_saved(content: Mapping[str, Any], original: bytes | None, *, closing_note: str = "") -> bytes | None:
    """내려받기: 저장한 장표 덱을 다시 그린다. 장표 덱이 아니거나 템플릿 원본이 없거나 바뀌었으면 None."""
    saved = (content.get("document") or {}).get("sheet_deck")
    if not isinstance(saved, Mapping) or original is None:
        return None
    template, digest = clean_original(original)
    if digest != saved.get("sha256"):
        return None
    return draw(content, template, saved.get("cover") or {}, closing_note=closing_note)[0].content
