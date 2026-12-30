"""제안서 원문에 자주 나오는 영어 용어의 우리말(WO-N17). 모델이 옮길 때마다 말이 달라지고, 없는 말(「수중요건용 표본」)이 나와 정해 둔다.

원문에 그 용어가 있을 때만 쓴다."""

from __future__ import annotations

import re

_TERMS = {
    "acceptance sample": "인수 시험 표본", "acceptance checklist": "인수 점검표", "acceptance criteria": "인수 기준", "acceptance test": "인수 시험", "acceptance report": "인수 보고서",
    "milestone table": "일정표", "milestone": "주요 일정", "handover": "인수인계", "handoff": "인수인계", "test report": "시험 보고서", "accessibility checklist": "접근성 점검표",
    "delivery lead": "납품 책임자", "review lead": "검토 책임자", "weekly demo": "주간 시연", "weekly demonstration": "주간 시연", "issue log": "문제 기록", "search guide": "검색 안내서",
    "statement of work": "과업 내용서", "work breakdown": "작업 분류", "kickoff": "착수 회의", "kick-off": "착수 회의", "user acceptance": "사용자 인수", "service level": "서비스 수준",
}
_ALSO = {"인수인계": ("인계", "인수"), "주요 일정": ("일정",), "일정표": ("일정 표",)}  # 이렇게 옮긴 것도 바르다
_FOUND = {term: re.compile(rf"\b{re.escape(term)}s?\b".replace(r"\ ", r"[\s-]+"), re.IGNORECASE) for term in sorted(_TERMS, key=len, reverse=True)}


def terms_in(source: str) -> dict[str, str]:
    """원문에 있는 용어 → 우리말. 더 긴 용어에 든 짧은 용어는 뺀다."""
    out: dict[str, str] = {}
    for term, pattern in _FOUND.items():
        if pattern.search(source):
            out[term] = _TERMS[term]
            source = pattern.sub(" ", source)
    return out


def unused(source: str, texts: list[str]) -> list[str]:
    """옮긴 글에 쓰지 않은 우리말."""
    whole = "".join(" ".join(texts).split())
    return [word for word in terms_in(source).values() if not any("".join(one.split()) in whole for one in (word, *_ALSO.get(word, ())))]
