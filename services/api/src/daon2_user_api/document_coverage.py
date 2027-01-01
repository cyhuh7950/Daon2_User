"""Daon2 문서의 승인 범위(coverage)를 읽고 판정하는 한 곳.

계약: Daon2 docs/design/DAON2_DOCUMENT_COVERAGE_MCP_CONTRACT.md(daon.document_coverage.v1).
- coverage가 없으면 「범위 정보 없음」이다. 전체 승인으로 보지 않고 지금까지처럼 쓴다.
- 형식이 틀리면 그 문서의 근거를 쓰지 않는다.
- 제외 쪽은 내용이 없다는 뜻이 아니라 확인하지 못했다는 뜻이다. 답하지 않을 때는 정해진 문장으로 알린다.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Collection, Iterable, Mapping

SCHEMA = "daon.document_coverage.v1"
CANNOT_ANSWER = "해당 범위의 근거가 확인되지 않아 답변할 수 없습니다"
PARTIAL_MARK = " (부분 승인)"
MAX_RANGES = 200
SHOWN_RANGES, SHOWN_DOCUMENTS = 10, 5
REASONS: Mapping[str, str] = {
    "output_truncated": "읽은 결과가 잘림",
    "table_misaligned": "표의 칸이 어긋남",
    "table_unverified": "표가 원본과 맞는지 확인하지 못함",
    "text_unverified": "글자가 원본과 맞는지 확인하지 못함",
    "unreadable": "읽지 못함",
    "human_mismatch": "원본과 다름",
    "other": "기타 사유",
}
COVERAGE_RULE = (
    "[부분 승인 문서] 제공된 근거에는 확인된 쪽만 들어 있고, 확인하지 못한 쪽은 빠져 있습니다. 그래서 근거에 보이지 않는 내용이 문서에 없다고 볼 수 없습니다.\n"
    "- 근거로 답할 수 있는 부분은 인용과 함께 답하고 insufficient=false로 둡니다.\n"
    f"- 근거로 답할 수 없는 부분에는 다른 설명을 붙이지 말고 이 문장만 그대로 씁니다: 「{CANNOT_ANSWER}.」\n"
    "- 「문서에 없습니다」「자료에 포함되어 있지 않습니다」「명시되어 있지 않습니다」처럼 쓰지 않습니다. 어디에 있을지 짐작해 안내하지도 않습니다.\n"
    "- 표를 요청받았어도 확인되지 않은 칸을 채우거나 만들지 않습니다.\n"
    "- 질문의 어느 부분도 근거로 답할 수 없으면 insufficient=true로 둡니다."
)


class CoverageInvalid(ValueError):
    """coverage가 계약과 다르다. 그 문서의 근거를 쓰지 않는다."""


def _number(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise CoverageInvalid
    return value


def _pages(start: int, end: int) -> str:
    return f"{start}쪽" if start == end else f"{start}–{end}쪽"


@dataclass(frozen=True, slots=True)
class Coverage:
    document_id: str
    version_id: str
    run_id: str
    total: int
    verified_auto: int
    verified_human: int
    excluded_pages: int
    excluded: tuple[tuple[int, int, str], ...]  # (처음 쪽, 끝 쪽, 사유 코드)
    truncated: bool

    @property
    def partial(self) -> bool:
        return self.excluded_pages > 0

    def allows(self, page: int) -> bool:
        return 1 <= page <= self.total and not any(start <= page <= end for start, end, _reason in self.excluded)

    @property
    def confirmed_text(self) -> str:
        """확인된 쪽. 제외 목록이 잘렸으면 어느 쪽인지 말하지 않고 수만 말한다."""
        if self.truncated:
            return f"{self.total}쪽 중 {self.total - self.excluded_pages}쪽"
        ranges, following = [], 1
        for start, end, _reason in (*self.excluded, (self.total + 1, self.total + 1, "")):
            if start > following:
                ranges.append(_pages(following, start - 1))
            following = end + 1
        return _joined(ranges) or "없음"

    @property
    def excluded_text(self) -> str:
        grouped: dict[str, list[str]] = {}
        for start, end, reason in self.excluded:  # 사유가 같은 쪽을 묶어 사유를 되풀이하지 않는다
            grouped.setdefault(reason, []).append(_pages(start, end))
        text = ", ".join(f"{_joined(pages)}({REASONS[reason]})" for reason, pages in grouped.items())
        return f"{text} 외 더 있음" if self.truncated else text


def _joined(parts: list[str]) -> str:
    more = f" 외 {len(parts) - SHOWN_RANGES}곳" if len(parts) > SHOWN_RANGES else ""
    return ", ".join(parts[:SHOWN_RANGES]) + more


def parse_coverage(value: Any, document_id: str | None = None, version_id: str | None = None, run_id: str | None = None) -> Coverage | None:
    """없으면 None(범위 정보 없음). 형식·합계·식별자가 다르면 CoverageInvalid."""
    if value is None:
        return None
    if not isinstance(value, Mapping) or value.get("schema") != SCHEMA:
        raise CoverageInvalid
    ids = tuple(value.get(key) for key in ("document_id", "version_id", "run_id"))
    if any(not isinstance(item, str) or not item for item in ids) or any(want is not None and want != have for want, have in zip((document_id, version_id, run_id), ids)):
        raise CoverageInvalid
    pages, rows, truncated = value.get("pages"), value.get("excluded"), value.get("excluded_truncated")
    if not isinstance(pages, Mapping) or not isinstance(rows, list) or type(truncated) is not bool or len(rows) > MAX_RANGES:
        raise CoverageInvalid
    total, auto, human, out, unconfirmed = (_number(pages.get(key)) for key in ("total", "verified_auto", "verified_human", "excluded", "unconfirmed"))
    if total < 1 or unconfirmed or total != auto + human + out or value.get("approval") != ("partial" if out else "full"):
        raise CoverageInvalid
    ranges, last = [], 0
    for row in rows:
        if not isinstance(row, Mapping):
            raise CoverageInvalid
        start, end, reason = _number(row.get("from")), _number(row.get("to")), row.get("reason")
        if not last < start <= end <= total:
            raise CoverageInvalid
        ranges.append((start, end, reason if isinstance(reason, str) and reason in REASONS else "other"))
        last = end
    listed = sum(end - start + 1 for start, end, _reason in ranges)
    if listed > out or (listed != out and not truncated):
        raise CoverageInvalid
    return Coverage(*ids, total, auto, human, out, tuple(ranges), truncated)


@dataclass(slots=True)
class DocumentScope:
    """이 질문에서 고른 업무 패키지의 승인 문서와 그 범위."""

    documents: dict[str, tuple[str, Coverage | None]] = field(default_factory=dict)
    unreadable: dict[str, str] = field(default_factory=dict)  # 범위 형식이 틀려 쓰지 않는 문서
    supported: bool = False  # 서버가 coverage를 준다
    complete: bool = True  # 목록을 끝까지 읽었다

    def add(self, name: Any, coverage: Coverage | None, document_id: str | None = None) -> None:
        key = coverage.document_id if coverage is not None else document_id
        if key:
            self.unreadable.pop(key, None)
            self.documents[key] = (name if isinstance(name, str) and name else "문서", coverage)

    def refuse(self, name: Any, document_id: str) -> None:
        self.documents.pop(document_id, None)
        self.unreadable[document_id] = name if isinstance(name, str) and name else "문서"

    @property
    def partial(self) -> tuple[tuple[str, Coverage], ...]:
        return tuple((name, coverage) for name, coverage in self.documents.values() if coverage is not None and coverage.partial)

    @property
    def limited(self) -> bool:
        """확인되지 않은 범위가 있어, 찾지 못한 것을 「문서에 없음」으로 볼 수 없다."""
        return bool(self.partial or self.unreadable)

    def coverage(self, document_id: str) -> Coverage | None:
        return self.documents.get(document_id, ("", None))[1]

    def is_partial(self, document_id: str) -> bool:
        found = self.coverage(document_id)
        return found is not None and found.partial

    def copy(self) -> "DocumentScope":
        return DocumentScope(dict(self.documents), dict(self.unreadable), self.supported, self.complete)

    def trusts(self, detail: Mapping[str, Any]) -> bool:
        """이미 게시된 지식(규칙·온톨로지·GraphRAG)의 근거가 지금 승인된 쪽에 있는가.

        게시된 지식은 원본을 다시 처리하거나 쪽을 빼도 저절로 내려가지 않는다. 한 근거라도 제외 쪽이면 전체를 쓰지 않는다.
        쪽을 알 수 없는 근거는 부분 승인 문서가 있을 때만 쓰지 않는다."""
        rows = detail.get("evidence")
        if lost_approval(detail):
            return False
        if not self.supported or not isinstance(rows, list):
            return True
        for row in rows:
            document_id, page = (row.get("document_id"), row.get("page_no")) if isinstance(row, Mapping) else (None, None)
            if not isinstance(document_id, str) or not document_id:
                if self.limited:
                    return False
                continue
            if document_id in self.unreadable or (document_id not in self.documents and self.complete):
                return False
            coverage = self.coverage(document_id)
            # 문서만 알고 쪽을 모르는 근거(승인 자산)는 그 문서가 부분 승인일 때 쓰지 않는다.
            if coverage is not None and (not coverage.allows(page) if type(page) is int else coverage.partial):
                return False
        return True


def lost_approval(detail: Mapping[str, Any]) -> bool:
    """근거를 만든 문서 처리분이 지금 승인된 것이 아니다(승인 취소·재처리). 같은 문서의 새 처리분이 승인돼 있어도 쓰지 않는다. 항목이 없으면(이전 판) 거짓."""
    rows = detail.get("evidence")
    return isinstance(rows, list) and any(isinstance(row, Mapping) and row.get("source_approved") is False for row in rows)


def approval_lost(detail: Mapping[str, Any]) -> bool | None:
    """lost_approval과 같되, 위치를 아는 근거가 하나도 없어 승인 여부를 알려 주지 않으면 None."""
    if lost_approval(detail):
        return True
    rows = detail.get("evidence")
    return False if isinstance(rows, list) and any(isinstance(row, Mapping) and row.get("resolved", "document_id" in row) is True for row in rows) else None


def usable(scope: DocumentScope | None, detail: Mapping[str, Any]) -> bool:
    """게시된 지식을 근거로 써도 되는가. 승인 문서 목록을 받지 못했어도 승인이 사라진 근거는 쓰지 않는다."""
    return not lost_approval(detail) if scope is None else scope.trusts(detail)


def titled(name: str, coverage: Coverage | None) -> str:
    """질문 화면 밖(소스 이름·작성 근거)에서 부분 승인임을 잃지 않게 이름에 붙인다."""
    return name + PARTIAL_MARK if coverage is not None and coverage.partial and not name.endswith(PARTIAL_MARK) else name


def _lines(rows: Iterable[tuple[str, Coverage]]) -> list[str]:
    rows = list(rows)
    lines = [f"- {name}: 부분 승인, 확인된 쪽 {coverage.confirmed_text}, 제외된 쪽 {coverage.excluded_text}" for name, coverage in rows[:SHOWN_DOCUMENTS]]
    return lines + ([f"- 그 밖의 부분 승인 문서 {len(rows) - SHOWN_DOCUMENTS}개"] if len(rows) > SHOWN_DOCUMENTS else [])


def scope_note(scope: DocumentScope, document_ids: Collection[str] | None = None) -> str:
    """답 아래에 붙이는 승인 범위. document_ids를 주면 답이 쓴 문서만 적는다."""
    lines = _lines((name, coverage) for name, coverage in scope.partial if document_ids is None or coverage.document_id in document_ids)
    if document_ids is None and scope.unreadable:
        lines += [f"- {name}: 승인 범위를 확인하지 못해 쓰지 않음" for name in list(scope.unreadable.values())[:SHOWN_DOCUMENTS]]
    return "\n".join(["※ 문서 승인 범위", *lines]) if lines else ""


def refusal(scope: DocumentScope) -> str:
    return f"{CANNOT_ANSWER}.\n\n{scope_note(scope)}"


def copied_header(coverage: Coverage) -> str:
    """부분 승인 문서를 소스로 복사할 때 본문 첫 줄에 남기는 범위."""
    return f"[문서 승인 범위] 부분 승인. 확인된 쪽 {coverage.confirmed_text}, 제외된 쪽 {coverage.excluded_text}. 제외된 쪽은 이 글에 없습니다."


def copied_partial(names: Iterable[str]) -> tuple[str, ...]:
    """소스 이름 가운데 부분 승인 문서를 복사해 온 것."""
    return tuple(dict.fromkeys(name for name in names if isinstance(name, str) and PARTIAL_MARK.strip() in name))


def copied_refusal(names: Collection[str]) -> str:
    return f"{CANNOT_ANSWER}.\n\n{copied_note(names)}"


def copied_note(names: Collection[str]) -> str:
    return "\n".join(["※ 문서 승인 범위", *(f"- {name}: 제외된 쪽은 소스 첫 줄에 있음" for name in list(names)[:SHOWN_DOCUMENTS])])


_PLACE = r"(?:근거|자료|증거|문서|약관|본문|원문)(?:의 범위)?(?:에서는|에서|에는|에)"  # 어디에 없는지를 말한 것만 본다. 「금액에 포함되지 않습니다」는 문서 내용이다
_END = r"(?:습니다|았습니다|었습니다|음|다|아 (?:확인|답변|답|알|안내)[가-힣 ]*없습니다|으므로[^.]*)"
_ABSENT = re.compile(
    rf"(?:{_PLACE}.*(?:포함|기재|제시|명시|언급|수록)(?:되어 있|돼 있|되)(?:지는? ?않)|(?:근거|자료|증거|문서|약관|본문|원문|내용|정보|수치|비율|금액).*(?:확인되지 ?않|확인할 수 ?없|찾을 수 ?없|(?:나와|나타나|적혀|들어) ?있지 ?않)"
    rf"|{_PLACE} (?:(?!따[르라]|의[하해]|대[하해]|관[하해]).{{0,40}}(?:내용|정보|수치|근거|언급|설명|항목)[이가은는도]? ?)?없){_END}[.。]?$")
_ABSENT_CLAUSE = re.compile(rf"^(.*{_PLACE}.*(?:(?:포함|기재|제시|명시|언급|수록|확인)(?:되어 있|돼 있|되)지는? ?않|(?:확인할|찾을) 수 ?없))으며,? (.+)$")
_TOPIC = re.compile(r"^(?:[-*•\s]*)[^.,]{2,80}?(?:에 (?:관|대)해서는|에 (?:관|대)한 내용은|의 경우|[은는]),? ")


def without_absence(answer: str) -> str:
    """부분 승인 문서로 만든 답에서 「자료에 없다」는 문장을 정해진 안내로 바꾼다. 빠진 쪽에 있을 수 있어 없다고 말할 수 없다."""
    lines = []
    for line in answer.split("\n"):
        parts: list[str] = []
        sentences: list[str] = []
        for sentence in re.split(r"(?<=[.。])\s+", line):
            clause = _ABSENT_CLAUSE.match(sentence)  # 「없으며, 뒤 내용」이면 뒤 내용은 남긴다
            sentences += [clause[1] + "습니다.", clause[2]] if clause else [sentence]
        for sentence in sentences:
            if CANNOT_ANSWER in sentence or not _ABSENT.search(sentence.strip()):
                parts.append(sentence)
                continue
            topic = _TOPIC.match(sentence) if re.match(r".{2,90}?에 (?:관|대)해서는", sentence) else None
            parts.append((topic[0] if topic else "") + CANNOT_ANSWER + ".")
        kept = [part for index, part in enumerate(parts) if index == 0 or part != parts[index - 1]]
        text = " ".join(kept)
        if not (text == CANNOT_ANSWER + "." and any(CANNOT_ANSWER in earlier for earlier in lines)):
            lines.append(text)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def only_refusal(answer: str) -> bool:
    return not answer.replace(CANNOT_ANSWER, "").strip(" .\n-")


_REFUSED_LABEL = re.compile(rf"(?m)(?:(?<=^)|(?<=[.。] ))[^.。\n]{{0,80}}(?:[:：|]|[은는도]|대해서는)[ \t]*{CANNOT_ANSWER}[.。]?")


def without_refused_labels(answer: str, question: str) -> str:
    """답에서 「120회 지급금: (정해진 안내)」처럼 답하지 않은 항목의 이름을 뺀 글. 이름에 옮겨 적은 질문의 숫자는 주장이 아니다.
    이름의 모든 말이 질문에 있을 때만 뺀다. 「번호는 60번이며 …」처럼 다른 말이 섞이면 그대로 두어 숫자를 검사한다."""
    said = re.sub(r"\s+", "", unicodedata.normalize("NFKC", question)).casefold()

    def named(match: re.Match[str]) -> str:
        label = re.sub(r"에 대해서는", "", match[0].replace(CANNOT_ANSWER, ""))
        words = [re.sub(r"[은는도]$", "", word) for word in re.findall(r"[\w,.]+", unicodedata.normalize("NFKC", label).casefold())]
        if re.search(r",(?!\d)|[은는]\s+\w", label.strip()):
            return match[0]  # 「연체료는 5,000원, 상한은 …」처럼 다른 주장이 함께 있다
        return CANNOT_ANSWER if all(word.strip(".,") in said for word in words) else match[0]

    return _REFUSED_LABEL.sub(named, answer)


_SAME_PAGE = re.compile(r"^(?:그|이|해당|위|방금|앞)\s?(?:쪽|페이지|내용|표|부분|범위)")


def points_at_same_page(question: str) -> bool:
    """「그 내용을 표로」처럼 앞 질문이 말한 쪽을 다시 가리키는 질문."""
    return not asked_pages(question) and _SAME_PAGE.match(question.strip()) is not None


def within_scope(scope: DocumentScope | None, detail: Mapping[str, Any]) -> Mapping[str, Any]:
    """게시된 규칙의 근거가 제외 쪽이면 근거를 빼고 표시한다. 받는 쪽은 그 규칙을 기준으로 쓰지 않는다. 근거를 빼므로 승인 취소 여부를 함께 알린다."""
    return detail if usable(scope, detail) else {**detail, "evidence": [], "outside_scope": True, "lost_approval": approval_lost(detail)}


_PAGE = re.compile(r"(?:제\s*)?(\d{1,4})\s*(?:[~∼〜–-]\s*(\d{1,4})\s*)?(?:쪽|페이지)(?!(?:으로|로)|\s*[은는을를]?\s*(?:짜리|이내|이하|이상|정도|분량|내외|안팎|안으로|까지|부터|말고|빼|제외|이외|외에|보고서|요약본))|\bp\.?\s*(\d{1,4})\b", re.IGNORECASE)


def asked_pages(question: str) -> set[int]:
    """질문이 직접 말한 쪽 번호. 답의 분량을 말한 것은 넣지 않는다."""
    found: set[int] = set()
    for match in _PAGE.finditer(unicodedata.normalize("NFKC", question)):
        start = int(match[1] or match[3])
        end = int(match[2]) if match[2] else start
        if 1 <= start <= end <= start + 500:
            found |= set(range(start, end + 1))
    return found


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text)).casefold()


def page_refusal(question: str, scope: DocumentScope, *, other_sources: bool, other_names: Iterable[str] = ()) -> str:
    """질문이 말한 쪽이 모두 제외 쪽이면 안내 글, 아니면 빈 글.

    문서 이름을 말했으면 그 문서로(같은 질문이 이름을 말한 다른 소스가 있으면 막지 않는다), 말하지 않았으면 승인 문서가 하나뿐이고 다른 소스가 없을 때만 본다(다른 문서의 같은 쪽을 막지 않는다)."""
    pages = asked_pages(question)
    if not pages or not scope.partial:
        return ""
    said = _plain(question)
    named = [(name, coverage) for name, coverage in scope.documents.values() if len(stem := _plain(name.rsplit(".", 1)[0])) >= 2 and stem in said]
    if any(len(stem := _plain(name.rsplit(".", 1)[0])) >= 2 and stem in said for name in other_names):
        return ""
    rows = named or (list(scope.documents.values()) if len(scope.documents) == 1 and not other_sources and scope.complete else [])
    if len(rows) != 1 or rows[0][1] is None or not rows[0][1].partial or any(rows[0][1].allows(page) for page in pages):
        return ""
    if any(page > rows[0][1].total for page in pages):
        return ""  # 없는 쪽을 물은 것이지 제외된 쪽이 아니다
    return "\n".join([f"{CANNOT_ANSWER}.", "", "※ 문서 승인 범위", *_lines([(rows[0][0], rows[0][1])])])


def process_rows(scope: DocumentScope | None, used: Collection[str]) -> list[dict[str, Any]] | None:
    """화면에 보일 문서별 승인 범위. 답이 쓴 문서와, 쓰지 않았어도 부분 승인인 문서. 범위 정보를 주지 않는 서버면 None."""
    if scope is None or not scope.supported:
        return None
    rows = [(name, coverage) for name, coverage in scope.documents.values() if coverage is not None and (coverage.partial or coverage.document_id in used)]
    rows.sort(key=lambda row: (row[1].document_id not in used, not row[1].partial))
    return [{"title": name, "version_id": coverage.version_id, "approval": "partial" if coverage.partial else "full", "used": coverage.document_id in used,
             "total": coverage.total, "verified_auto": coverage.verified_auto, "verified_human": coverage.verified_human, "excluded_pages": coverage.excluded_pages,
             "excluded": [{"from": start, "to": end, "reason": reason} for start, end, reason in coverage.excluded], "truncated": coverage.truncated}
            for name, coverage in rows]
