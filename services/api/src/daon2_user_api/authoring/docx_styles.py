"""DOCX 템플릿 스타일 매핑·제목 번호·직접 서식 제목(WO-N11 ④ 작업 2, 설계 §5.4-C2·F).

- `style_map(doc, info=None)`: 틀에서 실제 쓰인 스타일(이름 w:name·styleId 둘 다 별칭으로, outline 수준 w:outlineLvl은 basedOn까지)로
  표지 제목·제목 1~3·본문·목록·표·캡션·목차 제목을 찾는다. 사용 빈도는 템플릿 정보 `styles`(학습 문서에서 센 값, 템플릿 본문은
  비어 있다)가 있으면 그것을, 없으면 문서 본문 사용 수를 쓴다. 못 찾으면 기본 스타일(제목 1·2·본문) 또는 None.
- `numbered_headings`: basedOn 사슬의 `w:numPr`(numId 0은 번호 끔)·numbering의 `w:pStyle` 연결로 자동 번호가 붙는 제목 스타일.
  이 스타일로 제목을 쓸 때는 `strip_heading_number`로 글자 앞 번호를 떼어 번호가 두 번 나오지 않게 한다.
- `direct_heading_format(doc)`: 스타일 없이 크기·굵게로 제목처럼 쓴 짧은 문단이 반복될 때 그 서식. 본문이 비는 템플릿이 아니라
  학습 문서 원본에서 계산해야 하므로 `template_maker`가 템플릿을 만들 때 정보 `heading_format`에 저장한다.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Mapping

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_DEFAULT_PT = 10.0
_HEADING_MAX_CHARS = 40
_BODY_MIN_CHARS = 30


def _w(name: str) -> str:
    return f"{{{_W}}}{name}"


def _key(value: str | None) -> str:
    return re.sub(r"[\s_\-]+", "", value or "").lower()


_LEVEL_ALIASES = {level: (f"heading{level}", f"제목{level}") for level in range(1, 10)}
_ALIASES = {
    "title": ("title", "제목", "표지제목", "문서제목"),
    "subtitle": ("subtitle", "부제", "부제목", "표지부제"),
    "body": ("bodytext", "본문", "본문텍스트", "바탕글", "normal", "표준"),
    "bullet": ("listbullet", "글머리기호", "글머리표", "글머리기호목록"),
    "number": ("listnumber", "번호목록", "번호매기기", "목록번호"),
    "caption": ("caption", "캡션"),
    "toc_heading": ("tocheading", "목차제목"),
}
_NOT_DIRECT = frozenset(alias for key in ("title", "subtitle", "caption", "toc_heading") for alias in _ALIASES[key]) | {
    "toc1", "toc2", "toc3", "목차1", "목차2", "목차3"}
_NUMBER_JA = "ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ"
_NUMBER_RE = re.compile(
    rf"^\s*(제\s*\d+\s*[장조절]|[{_NUMBER_JA}]+\.|\d+(\.\d+)*\.?|[가-하]\.|\(\d+\))\s*")


def strip_heading_number(text: str) -> str:
    """자동 번호가 붙는 제목 스타일에 넣을 글자에서 앞의 번호(`1.1 `·`제2장`·`Ⅲ.`·`가.`·`(3)`)를 뗀다. 번호만 있거나(떼면 빈 글)
    번호가 아니라 글자의 일부일 때(`2024년`: 숫자로 끝나고 뒤에 공백 없이 글자가 이어짐)는 그대로 둔다."""
    match = _NUMBER_RE.match(text)
    if match is None:
        return text
    head = match.group(1)
    if head[-1].isdigit() and match.end() == match.end(1) and match.end() < len(text):
        return text
    rest = text[match.end():]
    return rest if rest.strip() else text


@dataclass(frozen=True)
class StyleMap:
    """문서 요소별 스타일 id(w:styleId). 틀에 없으면 제목 1·2·본문은 기본 스타일, 나머지는 None."""
    title: str | None
    subtitle: str | None
    h1: str
    h2: str
    h3: str | None
    body: str
    bullet: str | None
    number: str | None
    table: str | None
    caption: str | None
    toc_heading: str | None
    numbered_headings: frozenset[str]


# ---------------------------------------------------------------- 스타일 읽기

class _Doc:
    """python-docx 문서에서 스타일 파트·본문·numbering을 읽는 얇은 도우미. 스타일 파트가 없으면 빈 값."""

    def __init__(self, doc: Any) -> None:
        self.body = doc.element.body
        self.by_id: dict[str, Any] = {}
        self.order: list[str] = []
        self.default_paragraph: str | None = None
        self.default_pt = _DEFAULT_PT
        self.default_fonts: Any = None
        styles = None
        try:
            styles = doc.styles.element
        except Exception:  # noqa: BLE001 — 스타일 파트가 없는 문서
            styles = None
        if styles is not None:
            size = styles.find(f"{_w('docDefaults')}/{_w('rPrDefault')}/{_w('rPr')}/{_w('sz')}")
            self.default_pt = _half_points(size) or _DEFAULT_PT
            self.default_fonts = styles.find(f"{_w('docDefaults')}/{_w('rPrDefault')}/{_w('rPr')}/{_w('rFonts')}")
            for style in styles.iterchildren(_w("style")):
                style_id = style.get(_w("styleId"))
                if style_id:
                    self.by_id[style_id] = style
                    self.order.append(style_id)
                    if style.get(_w("type")) == "paragraph" and style.get(_w("default")) in ("1", "true", "on"):
                        self.default_paragraph = style_id
        self.linked = _numbering_links(doc)

    def chain(self, style_id: str | None) -> list[Any]:
        chain: list[Any] = []
        seen: set[str] = set()
        while style_id and style_id not in seen and style_id in self.by_id:
            seen.add(style_id)
            style = self.by_id[style_id]
            chain.append(style)
            based = style.find(_w("basedOn"))
            style_id = based.get(_w("val")) if based is not None else None
        return chain

    def names(self, style_id: str) -> set[str]:
        """별칭 비교용: styleId와 w:name 둘 다."""
        style = self.by_id.get(style_id)
        name = style.find(_w("name")) if style is not None else None
        keys = {_key(style_id)}
        if name is not None:
            keys.add(_key(name.get(_w("val"))))
        return keys

    def outline(self, style_id: str) -> int | None:
        for style in self.chain(style_id):
            level = style.find(f"{_w('pPr')}/{_w('outlineLvl')}")
            if level is not None:
                value = level.get(_w("val"))
                return int(value) if value is not None and value.isdigit() else None
        return None

    def heading_level(self, style_id: str | None) -> int | None:
        """제목 스타일이면 수준(1~9), 아니면 None. 이름·styleId 별칭을 먼저, 그다음 outline 수준(basedOn 포함)."""
        if not style_id:
            return None
        keys = self.names(style_id) if style_id in self.by_id else {_key(style_id)}
        for level, aliases in _LEVEL_ALIASES.items():
            if keys & set(aliases):
                return level
        if keys & set(_ALIASES["toc_heading"]):
            return None
        level = self.outline(style_id)
        return level + 1 if level is not None and 0 <= level <= 8 else None

    def usage(self, info: Mapping[str, Any] | None) -> dict[str, int]:
        listed = info.get("styles") if isinstance(info, Mapping) else None
        if isinstance(listed, list) and listed:
            counts: dict[str, int] = {}
            for item in listed:
                if isinstance(item, Mapping) and isinstance(item.get("style_id"), str):
                    used = item.get("used")
                    counts[item["style_id"]] = counts.get(item["style_id"], 0) + (used if isinstance(used, int) and used > 0 else 0)
            return counts
        return style_usage(self.body, self.default_paragraph)

    def is_numbered(self, style_id: str) -> bool:
        for style in self.chain(style_id):
            num_pr = style.find(f"{_w('pPr')}/{_w('numPr')}")
            if num_pr is not None:
                num_id = num_pr.find(_w("numId"))
                if num_id is not None:
                    return (num_id.get(_w("val")) or "0") != "0"
            if style.get(_w("styleId")) in self.linked:
                return True
        return False


def _half_points(size: Any) -> float | None:
    if size is None:
        return None
    try:
        return int(size.get(_w("val"))) / 2
    except (TypeError, ValueError):
        return None


def _numbering_links(doc: Any) -> set[str]:
    """numbering의 수준 `w:pStyle`로 번호 목록에 연결된 스타일 id(실제 `w:num`이 있는 abstractNum만)."""
    try:
        part = next((rel.target_part for rel in doc.part.rels.values()
                     if rel.reltype.endswith("/numbering") and not rel.is_external), None)
        root = getattr(part, "element", None)
    except Exception:  # noqa: BLE001 — numbering 파트를 못 읽으면 연결 없음
        return set()
    if root is None:
        return set()
    used = {ref.get(_w("val")) for num in root.iterchildren(_w("num")) for ref in num.iterchildren(_w("abstractNumId"))}
    links: set[str] = set()
    for abstract in root.iterchildren(_w("abstractNum")):
        if abstract.get(_w("abstractNumId")) not in used:
            continue
        for link in abstract.iterfind(f"{_w('lvl')}/{_w('pStyle')}"):
            if link.get(_w("val")):
                links.add(link.get(_w("val")))
    return links


def style_usage(body: Any, default_paragraph: str | None) -> dict[str, int]:
    """본문(표·패턴 블록 포함)에서 스타일 id별 쓰인 수: 문단(스타일 없으면 기본 문단 스타일)·글자·표 스타일."""
    counts: dict[str, int] = {}
    for paragraph in body.iter(_w("p")):
        style = paragraph.find(f"{_w('pPr')}/{_w('pStyle')}")
        style_id = style.get(_w("val")) if style is not None else default_paragraph
        if style_id:
            counts[style_id] = counts.get(style_id, 0) + 1
    for tag in ("rStyle", "tblStyle"):
        for element in body.iter(_w(tag)):
            style_id = element.get(_w("val"))
            if style_id:
                counts[style_id] = counts.get(style_id, 0) + 1
    return counts


# ---------------------------------------------------------------- 스타일 매핑

def style_map(doc: Any, *, info: Mapping[str, Any] | None = None) -> StyleMap:
    reader = _Doc(doc)
    usage = reader.usage(info)

    def paragraph_styles() -> list[str]:
        return [style_id for style_id in reader.order if reader.by_id[style_id].get(_w("type")) == "paragraph"]

    def best(candidates: list[str]) -> str | None:
        """가장 많이 쓰인 것(같으면 문서 순서). 후보 목록은 별칭 일치가 앞에 온다."""
        if not candidates:
            return None
        return max(candidates, key=lambda style_id: (usage.get(style_id, 0), -candidates.index(style_id)))

    def by_alias(kind: str) -> str | None:
        aliases = set(_ALIASES[kind])
        return best([style_id for style_id in paragraph_styles() if reader.names(style_id) & aliases])

    def heading(level: int) -> str | None:
        found = [style_id for style_id in paragraph_styles() if reader.heading_level(style_id) == level]
        aliased = set(_LEVEL_ALIASES[level])
        found.sort(key=lambda style_id: 0 if reader.names(style_id) & aliased else 1)  # 같은 빈도면 별칭이 앞
        return best(found)

    body = by_alias("body") or reader.default_paragraph or "Normal"
    table_styles = [style_id for style_id in reader.order if reader.by_id[style_id].get(_w("type")) == "table"
                    and reader.by_id[style_id].get(_w("default")) not in ("1", "true", "on") and usage.get(style_id, 0) > 0]
    numbered = frozenset(style_id for style_id in paragraph_styles()
                         if reader.heading_level(style_id) is not None and reader.is_numbered(style_id))
    return StyleMap(
        title=by_alias("title"), subtitle=by_alias("subtitle"),
        h1=heading(1) or "Heading1", h2=heading(2) or "Heading2", h3=heading(3),
        body=body, bullet=by_alias("bullet"), number=by_alias("number"), table=best(table_styles),
        caption=by_alias("caption"), toc_heading=by_alias("toc_heading"), numbered_headings=numbered)


# ---------------------------------------------------------------- 직접 서식 제목

_ALIGN = {"left": "left", "start": "left", "center": "center", "right": "right", "end": "right", "both": "justify",
          "distribute": "justify", "justify": "justify"}


def _flag(element: Any) -> bool:
    return element is not None and (element.get(_w("val")) or "true").lower() not in ("0", "false", "off")


def _paragraph_text(paragraph: Any) -> str:
    return "".join(text.text or "" for text in paragraph.iter(_w("t")))


def _runs(paragraph: Any) -> list[Any]:
    return [run for run in paragraph.iter(_w("r")) if any((t.text or "").strip() for t in run.iterchildren(_w("t")))]


def _run_props(reader: _Doc, paragraph: Any, run: Any) -> dict[str, Any]:
    """글꼴 크기·굵게·색·글꼴: 런 서식 → 문단 스타일 사슬 → 문서 기본값."""
    style = paragraph.find(f"{_w('pPr')}/{_w('pStyle')}")
    style_id = style.get(_w("val")) if style is not None else reader.default_paragraph
    sources = [run.find(_w("rPr"))] + [item.find(_w("rPr")) for item in reader.chain(style_id)]
    sources = [source for source in sources if source is not None]

    def first(find: Any) -> Any:
        for source in sources:
            value = find(source)
            if value is not None:
                return value
        return None

    size = first(lambda rpr: _half_points(rpr.find(_w("sz"))))
    bold = first(lambda rpr: rpr.find(_w("b")))
    color = first(lambda rpr: rpr.find(_w("color")))
    fonts = first(lambda rpr: rpr.find(_w("rFonts")))
    color_value = color.get(_w("val")) if color is not None else None
    font = None
    for holder in (fonts, reader.default_fonts):
        if holder is not None:
            font = holder.get(_w("ascii")) or holder.get(_w("eastAsia")) or holder.get(_w("hAnsi"))
            if font:
                break
    return {"size_pt": size or reader.default_pt, "bold": _flag(bold),
            "color": color_value.upper() if color_value and color_value.lower() != "auto" else None, "font": font or None}


def _paragraph_props(reader: _Doc, paragraph: Any) -> dict[str, Any]:
    style = paragraph.find(f"{_w('pPr')}/{_w('pStyle')}")
    style_id = style.get(_w("val")) if style is not None else reader.default_paragraph
    sources = [paragraph.find(_w("pPr"))] + [item.find(_w("pPr")) for item in reader.chain(style_id)]
    sources = [source for source in sources if source is not None]

    def spacing(attribute: str) -> float:
        for source in sources:
            element = source.find(_w("spacing"))
            if element is not None and element.get(_w(attribute)) is not None:
                try:
                    return round(int(element.get(_w(attribute))) / 20, 1)
                except ValueError:
                    return 0.0
        return 0.0

    align = None
    for source in sources:
        jc = source.find(_w("jc"))
        if jc is not None:
            align = _ALIGN.get(jc.get(_w("val")) or "")
            break
    return {"align": align, "space_before_pt": spacing("before"), "space_after_pt": spacing("after")}


def direct_heading_format(doc: Any) -> dict[str, Any] | None:
    """제목 스타일 없이(Normal 등) 크기·굵게로 제목처럼 쓴 짧은 문단이 2번 이상 같은 서식으로 반복되면 그 서식.
    키: size_pt, bold, color, align, space_before_pt, space_after_pt, font. 없으면 None."""
    reader = _Doc(doc)
    sized: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    body_sizes: Counter[float] = Counter()
    body_bold: Counter[bool] = Counter()
    for paragraph in reader.body.iterchildren(_w("p")):
        text = _paragraph_text(paragraph).strip()
        runs = _runs(paragraph)
        if not text or not runs:
            continue
        props = [_run_props(reader, paragraph, run) for run in runs]
        if any((item["size_pt"], item["bold"]) != (props[0]["size_pt"], props[0]["bold"]) for item in props):
            continue  # 글자 서식이 섞인 문단은 제목 서식 후보가 아니다
        if len(text) >= _BODY_MIN_CHARS:
            body_sizes[props[0]["size_pt"]] += len(text)
            body_bold[props[0]["bold"]] += len(text)
            continue
        style = paragraph.find(f"{_w('pPr')}/{_w('pStyle')}")
        style_id = style.get(_w("val")) if style is not None else None
        if style_id and (reader.heading_level(style_id) is not None or reader.names(style_id) & _NOT_DIRECT
                         or _key(style_id) in _NOT_DIRECT):
            continue
        if len(text) > _HEADING_MAX_CHARS or text.endswith((".", "。", ",", ":", ";")) and not _NUMBER_RE.fullmatch(text):
            continue
        sized.append((text, props[0], _paragraph_props(reader, paragraph)))
    body_pt = body_sizes.most_common(1)[0][0] if body_sizes else reader.default_pt
    body_is_bold = bool(body_bold) and body_bold.most_common(1)[0][0]
    groups: Counter[tuple] = Counter()
    for _text, run_props, paragraph_props in sized:
        if run_props["size_pt"] - body_pt >= 1.0 or (run_props["bold"] and not body_is_bold):
            groups[tuple(sorted({**run_props, **paragraph_props}.items(), key=lambda item: item[0]))] += 1
    repeated = [(key, count) for key, count in groups.items() if count >= 2]
    if not repeated:
        return None
    key, _count = max(repeated, key=lambda item: (dict(item[0])["size_pt"], item[1]))
    chosen = dict(key)
    return {"size_pt": float(chosen["size_pt"]), "bold": bool(chosen["bold"]), "color": chosen["color"],
            "align": chosen["align"], "space_before_pt": float(chosen["space_before_pt"]),
            "space_after_pt": float(chosen["space_after_pt"]), "font": chosen["font"]}
