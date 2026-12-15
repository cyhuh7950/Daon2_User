"""소리로 읽는 글(speech)이 화면·자막에 보이는 글과 같은 내용인지 본다.

모델은 숫자를 읽는 대로 풀어 적으라는 speech에 가끔 요약이나 전혀 다른 문장을 적는다(2026-12-15 실제 동영상: 자막 259자에 소리는 한 문장).
그대로 합성하면 자막과 소리가 다르므로, 숫자·영문·기호를 읽는 법만 다를 때 speech를 쓰고 아니면 보이는 글을 읽게 한다.
"""
from __future__ import annotations

import re

# 글 조각: 숫자·영문(뒤에 붙은 천·만·억까지), 읽을 수도 안 읽을 수도 있는 기호, 한글.
_PIECE = re.compile(r"(?P<spelled>[0-9A-Za-z][0-9A-Za-z.,]*(?:\s?[백천만억조]+)?)|(?P<hangul>[가-힣]+)|(?P<sign>[^\s가-힣0-9A-Za-z.,!?·…'\"“”‘’()\[\]「」『』〈〉《》:;]+)")
_PLAIN = re.compile(r"[\s.,!?·…'\"“”‘’()\[\]「」『』〈〉《》:;]+")
_DIGITS = re.compile(r"\d[\d.,]*")
_PER_LETTER = 4  # 글자 하나를 읽는 말의 최대 길이(W → 더블유, % → 퍼센트)


def _digits(text: str) -> set[str]:
    return {found.replace(",", "").rstrip(".") for found in _DIGITS.findall(text)}


def reads_same(shown: str, read: str) -> bool:
    """read가 shown을 그대로 읽은 글이다. 한글은 순서대로 모두 같아야 하고, 숫자·영문·기호 자리만 다른 말이 올 수 있다."""
    if not _digits(read) <= _digits(shown) or len(read.split()) > 2 * len(shown.split()) + 2:  # 「사 업 예 산」처럼 띄운 글은 읽지 못한다
        return False
    text = _PLAIN.sub("", read)
    ends = {0}  # 지금까지의 조각을 읽은 뒤 있을 수 있는 자리
    for piece in _PIECE.finditer(shown):
        found = piece.group()
        if piece.lastgroup == "hangul":
            ends = {end + len(found) for end in ends if text.startswith(found, end)}
        else:
            least, most = (1, _PER_LETTER * len(found) + 2) if piece.lastgroup == "spelled" else (0, _PER_LETTER * len(found))
            ends = {end + size for end in ends for size in range(least, most + 1) if end + size <= len(text)}
        if not ends:
            return False
    return bool(text) and len(text) in ends
