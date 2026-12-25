"""문서 전문에서 제목을 찾아 절로 나눈다(F5-03).

실제 Daon2-RAG에는 목차·절 읽기 도구가 없고 전문만 있다. 약관·계약서는 「제N조 (제목)」을, 그 밖의 문서는 번호가 붙은 짧은 제목을 절의 시작으로 본다.
차례 쪽의 줄은 뒤에 본문이 없으므로 버리고, 본문 속 조 인용은 제목으로 보지 않는다.
"""
from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

_SPACE = re.compile(r"[\s\uf000-\uf0ff]+")  # PDF에서 뽑은 글에는 빈칸 자리에 사용자 영역 글자가 섞인다
_ARTICLE_OPEN = re.compile(r"제\s*\d+(?:-\d+)?\s*조(?:\s*의\s*\d+)?\s*[\[(【]")
_ARTICLE = re.compile(r"제\s*\d+(?:-\d+)?\s*조(?:\s*의\s*\d+)?\s*(?:\[[^\]]{1,80}\]|\((?:[^()]|\([^()]*\)){1,80}\)|【[^】]{1,80}】)")
_ARTICLE_BARE = re.compile(r"제\s*\d+(?:-\d+)?\s*조(?:\s*의\s*\d+)?\s+(?!제\s*\d+\s*[조항호관장]|및 |또는 |내지 |에|의 |을 |를 |은 |는 |이 |가 )[가-힣“‘\"'].{1,50}")  # 「제 1 조 목적」처럼 괄호 없는 제목
_CHAPTER = re.compile(r"(?:제\s*\d+\s*[편장절관](?:\s*의\s*\d+)?\s+\S.{0,50}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\s*\.\s*\S.{0,50})")
_NUMBERED = re.compile(r"\d{1,2}(?:\.\d{1,2}){0,3}\.?\s+[가-힣A-Za-z].{0,38}")
_SENTENCE = re.compile(r"(?:다|함|음|(?<!책)임)[.\s]*$|[,:;]$")
_CONTENTS_LINE = re.compile(r"(?:[.·…]\s*){3,}\d*\s*$|\s\d{1,4}$")
_ANNEX = re.compile(r"[\[<【(]\s*(?:별\s*[표첨지]|부록|붙임)\s*\d*.*|별\s*[표첨지]\s*\d*")  # 조문 뒤의 별표. 마지막 조의 본문으로 붙이지 않는다
_PATH = re.compile(r"[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\s*\.[^>]{1,60}(?:>[^>]{1,80})+")  # 쪽마다 되풀이되는 「Ⅰ. 장 > 1. 절」 줄
_PAGE_MARK = re.compile(r"\d{1,4}|https?://\S+")  # 차례에서 따로 떨어진 쪽 번호, 안내 쪽의 링크
_MIN_BODY = 15  # 이보다 짧으면 차례의 줄이거나 제목만 있는 자리다
_GUIDE_WORDS = 40  # 조 제목 하나에 딸린 글이 평균 이보다 짧은 쪽은 조항 위치 안내다. 쪽 번호가 함께 있으면 두 배까지 차례로 본다
_ARTICLE_PAGES = 0.3  # 이 비율 넘는 쪽에 조 제목이 있으면 조문 문서로 본다


@dataclass(slots=True)
class Section:
    title: str
    chapter: str
    page: int
    block_id: str
    lines: list[tuple[str, int, str]] = field(default_factory=list)  # (블록, 쪽, 글)

    @property
    def text(self) -> str:
        return "\n".join(line for _, _, line in self.lines)

    def pieces(self, limit: int) -> Iterator[tuple[str, int, str]]:
        """긴 절을 줄 경계에서 나눈 (시작 블록, 시작 쪽, 글)."""
        start: tuple[str, int] | None = None
        kept: list[str] = []
        size = 0
        for block_id, page, line in self.lines:
            for part in [line[i:i + limit] for i in range(0, len(line), limit)]:
                if start is not None and size + len(part) + 1 > limit:
                    yield start[0], start[1], "\n".join(kept)
                    start, kept, size = None, [], 0
                if start is None:
                    start = (block_id, page)
                kept.append(part)
                size += len(part) + 1
        if start is not None:
            yield start[0], start[1], "\n".join(kept)


def _plain(text: str) -> str:
    return _SPACE.sub(" ", text).strip()


def _article(line: str) -> str | None:
    """조 제목이면 그 제목. 뒤에 조사나 낱말이 바로 이어지면 본문 속 인용이다."""
    found = _ARTICLE.match(line)
    if found is None:
        return line if _ARTICLE_BARE.fullmatch(line) and not _SENTENCE.search(line) else None
    rest = line[found.end():]
    return found[0] if not rest or re.match(r"\s*[①-⑳]|\s+(?!제\s*\d|및 |또는 |에 |의 |을 |를 )\S", rest) else None


def _numbered(line: str) -> str | None:
    return line if _NUMBERED.fullmatch(line) and not _SENTENCE.search(line) else None


def _joined_titles(rows: Sequence[tuple[str, int, str]]) -> list[tuple[str, int, str]]:
    """괄호가 닫히지 않은 채 다음 줄로 넘어간 조 제목을 한 줄로 잇는다."""
    found: list[tuple[str, int, str]] = []
    for row in rows:
        last = found[-1] if found else None
        if last is not None and last[1] == row[1] and _ARTICLE_OPEN.match(last[2]) and not _ARTICLE.match(last[2]) and _ARTICLE.match(f"{last[2]} {row[2]}"):
            found[-1] = (last[0], last[1], f"{last[2]} {row[2]}")
        else:
            found.append(row)
    return found


def _contents_pages(rows: Sequence[tuple[str, int, str]], title_of: Any) -> set[int]:
    """제목마다 본문 대신 쪽 번호나 링크만 붙은 쪽(차례·안내)."""
    titles: dict[int, int] = {}
    marks: dict[int, int] = {}
    words: dict[int, int] = {}
    for _, page, line in rows:
        titled = title_of(line) is not None or title_of(line.rstrip("0123456789 ")) is not None
        titles[page] = titles.get(page, 0) + titled
        words[page] = words.get(page, 0) + (0 if titled else len(line))
        marks[page] = marks.get(page, 0) + (_PAGE_MARK.fullmatch(line) is not None or _CONTENTS_LINE.search(line) is not None)
    if title_of is not _article:
        return {page for page, count in titles.items() if count >= 3 and marks[page] >= count / 2}
    return {page for page, count in titles.items() if count >= 3 and words[page] < count * _GUIDE_WORDS * (2 if marks[page] >= count / 2 else 1)}


def text_sections(blocks: Sequence[Mapping[str, Any]]) -> list[Section]:
    rows = [(str(block["block_id"]), int(block["page_no"]), _plain(line)) for block in blocks for line in str(block["text"]).split("\n")]
    rows = _joined_titles([row for row in rows if row[2]])
    pages = {page for _, page, _ in rows}
    with_article = {page for _, page, line in rows if _article(line) and not _CONTENTS_LINE.search(line)}
    title_of = _article if pages and len(with_article) / len(pages) > _ARTICLE_PAGES else _numbered
    skipped = _contents_pages(rows, title_of)
    found: list[Section] = []
    chapter, current = "", None
    for block_id, page, line in rows:
        if page in skipped:
            chapter, current = "", None
            continue
        if _PATH.fullmatch(line):
            if line != chapter:
                chapter, current = line, Section(line.rsplit(">", 1)[1].strip(), line, page, block_id)
                found.append(current)
            continue
        contents = _CONTENTS_LINE.search(line) is not None
        if not contents and _CHAPTER.fullmatch(line) and not _SENTENCE.search(line):
            chapter, current = line, None
            continue
        if title_of is _article and _ANNEX.fullmatch(line):
            current = None
            continue
        title = None if contents else title_of(line)
        if title is not None:
            current = Section(title, chapter, page, block_id)
            found.append(current)
            line = line[len(title):].strip()
        if current is not None and line and not (contents and not current.lines):
            current.lines.append((block_id, page, line))
    return [section for section in found if len(section.text) >= _MIN_BODY]


def pick_sections(sections: Sequence[Section], hints: Sequence[str], limit: int) -> list[Section]:
    """제목이나 장 이름에 찾는 말이 있는 절. 많으면 말마다 고르게 앞에서부터 뽑아 문서 순서로 돌려준다."""
    if not hints:
        return list(sections[:limit])
    squeezed = [(_SPACE.sub("", section.title), _SPACE.sub("", section.chapter)) for section in sections]
    queues = []
    for hint in dict.fromkeys(_SPACE.sub("", hint) for hint in hints):
        own = [i for i, (title, _) in enumerate(squeezed) if hint in title]
        queues.append(own + [i for i, (title, chapter) in enumerate(squeezed) if hint in chapter and hint not in title])
    chosen: set[int] = set()
    while len(chosen) < limit and any(queues):
        for queue in queues:
            while queue and queue[0] in chosen:
                queue.pop(0)
            if queue and len(chosen) < limit:
                chosen.add(queue.pop(0))
    return [sections[i] for i in sorted(chosen)]


__all__ = ["Section", "pick_sections", "text_sections"]
