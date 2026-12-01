"""학습 문서 문체 통계·예시 문장·장절 목록(서버 계산). WO-N11 ② 작업 1. 모델 호출 없이 정규식만 쓴다."""

from __future__ import annotations

import re
from typing import Sequence

from ..studio_source_reader import SourceSection

# 이전 조직·가짜 제안서 제목을 찾는 규칙. pipeline.py도 여기서 가져다 쓴다.
_SYNTHETIC_PROPOSAL_TITLE = re.compile(r"(?im)^\s*(?:[A-Z]{2,}\d+\s+)?synthetic\s+(?:reference\s+)?proposal\b[^\n]*")
_REFERENCE_PARTY = re.compile(
    r"(?im)\b(?P<role>delivery owner|review owner|client name|customer name|고객명|발주처명|납품 담당 조직|검토 담당 조직)"
    r"\s*[:：]\s*[^\n.!?]+"
)

ENDING_KEYS = ("da", "nida", "noun", "yo", "other")
NUMBERING_PATTERNS = {
    "article": re.compile(r"^제\s*\d+\s*조"),
    "decimal_dot": re.compile(r"^\d{1,2}\.(?!\d)(?:\s+|$)"),
    "decimal_paren": re.compile(r"^\d{1,2}\)"),
    "hangul_dot": re.compile(r"^[가-하]\."),
    "circled": re.compile(r"^[①-⑳]"),
    "roman": re.compile(r"^[Ⅰ-Ⅻ]\s*[.)]?"),
}
_BULLET = re.compile(r"^(?P<indent>[ \t]*)(?P<mark>[•·●○▪■□◦▶▷※*\-–—])[ \t]+")
_TRAILING = " \t\r\n\"'”’)」』]》.?!。…"
_NOUN_END = re.compile(r"(?:함|음|임|됨)$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.?!。])\s+")
_OUTLINE_PREFIX = re.compile(r"^(?:제\s*\d+\s*[장절편조]|\d{1,2}[.)]|[①-⑳]|[Ⅰ-Ⅻ]\s*[.)]?)")
_CITATION_TAIL = re.compile(r"(?:\s*\[[SKL]\d+[^\]]*\])+\s*$")
_PAREN_TAIL = re.compile(r"\s*[(（][^)）]*[)）]\s*$")
_DIGITS = re.compile(r"\d+(?:[.,]\d+)*")
OUTLINE_LINE_MAX = 80
MASK_CHAR = "○"


def sentence_ending(sentence: str) -> str:
    """문장 끝 분류 키 하나: da · nida · noun · yo · other."""
    core = _CITATION_TAIL.sub("", sentence.strip()).rstrip(_TRAILING + ":：")
    if not core:
        return "other"
    if core.endswith(("니다", "니까")):
        return "nida"
    if core.endswith("요"):
        return "yo"
    if core.endswith("다"):
        return "da"
    if _NOUN_END.search(core):
        return "noun"
    return "other"


def _strip_bullet(line: str) -> str:
    line = line.strip()
    bullet = _BULLET.match(line)
    return line[bullet.end():].strip() if bullet else line


def _numbering_key(line: str) -> str | None:
    line = line.strip()
    for key, pattern in NUMBERING_PATTERNS.items():
        if pattern.match(line):
            return key
    return None


def _strip_numbering(line: str) -> str:
    for pattern in NUMBERING_PATTERNS.values():
        match = pattern.match(line)
        if match and match.end() < len(line):
            rest = line[match.end():].strip()
            return rest if rest else line
    return line


def split_sentences(text: str) -> list[str]:
    """문장 나누기: . ? ! 와 줄바꿈 기준, 글머리표·번호 기호는 뗀다."""
    out: list[str] = []
    for line in text.splitlines():
        line = _strip_numbering(_strip_bullet(line))
        if not line:
            continue
        out.extend(part.strip() for part in _SENTENCE_SPLIT.split(line) if part.strip())
    return out


def _stat_sentences(sections: Sequence[SourceSection]) -> list[str]:
    """통계 대상 문장. 끝 기호 없는 30자 이하 제목 줄은 뺀다(글머리표 줄은 끝 형태가 있을 때만 센다)."""
    out = []
    for section in sections:
        for raw in section.text.splitlines():
            bullet = bool(_BULLET.match(raw))
            for sentence in split_sentences(raw):
                if len(sentence) < 2:
                    continue
                if sentence[-1] not in ".?!。":
                    if bullet:
                        if sentence_ending(sentence) == "other":
                            continue
                    elif len(sentence) <= 30:
                        continue
                out.append(sentence)
    return out


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


def style_stats(sections: Sequence[SourceSection], *, slides: bool) -> dict:
    sentences = _stat_sentences(sections)
    counts = {key: 0 for key in ENDING_KEYS}
    for sentence in sentences:
        counts[sentence_ending(sentence)] += 1
    total = len(sentences)
    endings = {key: round(n / total, 3) for key, n in counts.items() if n} if total else {}

    bullets: dict[str, int] = {}
    numbering: dict[str, int] = {}
    paragraph_lens: list[int] = []
    bullet_lens: list[int] = []
    per_slide: list[int] = []
    depth = 0
    for section in sections:
        slide_bullets = 0
        for raw in section.text.splitlines():
            if not raw.strip():
                continue
            bullet = _BULLET.match(raw)
            if bullet:
                mark = bullet["mark"]
                bullets[mark] = bullets.get(mark, 0) + 1
                indent = bullet["indent"].replace("\t", "    ")
                depth = max(depth, len(indent) // 2 + 1)
                body = raw[bullet.end():].strip()
                bullet_lens.append(len(body))
                slide_bullets += 1
            else:
                body = raw.strip()
            key = _numbering_key(body)
            if key:
                numbering[key] = numbering.get(key, 0) + 1
            paragraph_lens.append(len(body))
        if section.locator_kind == "pptx_slide":
            per_slide.append(slide_bullets)
    headings = [len(s.heading) for s in sections if s.heading]
    stats: dict = {
        "endings": endings,
        "sentence_chars": _mean([len(s) for s in sentences]),
        "paragraph_chars": _mean(paragraph_lens),
        "bullets": bullets,
        "bullet_depth": depth,
        "numbering": numbering,
        "heading_chars": _mean(headings),
    }
    if slides:
        stats["bullets_per_slide"] = _mean(per_slide)
        stats["bullet_chars"] = _mean(bullet_lens)
    return stats


def banned_terms(filenames: Sequence[str]) -> list[str]:
    """파일 이름에서 확장자를 뺀 이름을 _ - 공백으로 나눈 2글자 이상 낱말."""
    out: list[str] = []
    for name in filenames:
        base = re.split(r"[\\/]", name)[-1]
        stem = base.rsplit(".", 1)[0] if "." in base else base
        for word in re.split(r"[_\-\s]+", stem):
            if len(word) >= 2 and word not in out:
                out.append(word)
    return out


def mask(text: str, banned: Sequence[str], *, keep_numbering: bool = False) -> str:
    """숫자는 ○로, 파일 이름 낱말·이전 조직 이름은 지운다. keep_numbering이면 앞쪽 번호 기호의 숫자는 둔다."""
    prefix = ""
    if keep_numbering:
        match = _OUTLINE_PREFIX.match(text)
        if match:
            prefix, text = text[:match.end()], text[match.end():]
    text = _SYNTHETIC_PROPOSAL_TITLE.sub("", text)
    text = _REFERENCE_PARTY.sub("", text)
    for word in sorted(banned, key=len, reverse=True):
        word = _PAREN_TAIL.sub("", word)
        if word:
            text = re.sub(re.escape(word), "", text, flags=re.IGNORECASE)
    text = _DIGITS.sub(MASK_CHAR, text)
    return re.sub(r"[ 	]{2,}", " ", prefix + text).strip()


def pick_examples(sections: Sequence[SourceSection], endings: dict, banned: Sequence[str], *, count: int = 5) -> list[str]:
    """가장 많은 끝 분류이고 길이가 평균 ±50% 안인 문장. 원래 숫자 없는 문장 우선, 문서 순서."""
    if not endings:
        return []
    dominant = max(ENDING_KEYS, key=lambda key: endings.get(key, 0.0))
    sentences = _stat_sentences(sections)
    if not sentences:
        return []
    average = sum(len(s) for s in sentences) / len(sentences)
    fits = [(i, s) for i, s in enumerate(sentences)
            if sentence_ending(s) == dominant and 0.5 * average <= len(s) <= 1.5 * average]
    chosen = [p for p in fits if not re.search(r"\d", p[1])][:count]
    if len(chosen) < count:
        taken = {i for i, _ in chosen}
        chosen += [p for p in fits if p[0] not in taken and re.search(r"\d", p[1])][:count - len(chosen)]
    out: list[str] = []
    for _, sentence in sorted(chosen):
        masked = mask(sentence, banned)
        if len(masked) >= 3 and masked not in out:
            out.append(masked)
    return out


def outline(sections: Sequence[SourceSection], banned: Sequence[str], *, limit: int = 30) -> list[str]:
    """구간 제목과 번호 체계에 맞는 줄(장·절 제목). 가린 뒤 중복 없이 문서 순서."""
    out: list[str] = []

    def add(line: str) -> None:
        masked = mask(line, banned, keep_numbering=True)
        if masked and len(out) < limit and masked not in out:
            out.append(masked)

    for section in sections:
        if section.heading and len(section.heading.strip()) <= OUTLINE_LINE_MAX:
            add(section.heading.strip())
        for raw in section.text.splitlines():
            line = raw.strip()
            if not line or len(line) > OUTLINE_LINE_MAX or line[-1] in ".?!。":
                continue
            if _numbering_key(line):
                add(line)
    return out
