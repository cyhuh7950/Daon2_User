"""모델이 한국어 답에 엉뚱한 영문을 섞어 쓴 답을 찾는다.

실제 사례: 「계약_signer」 「가동상태를monitoring한」 「지분율silver는」(한글에 붙음), 「무해약환급금 Goldstone형」 「consumer 유형」 「상품의 Detail에」(낱말째 섞임).
질문·근거·지시문에 있는 영문은 옮겨 쓴 것으로 보고, 괄호 안 풀이·약어·파일 이름·웹 주소도 보지 않는다.
한글로만 된 오자(「납최고」)는 여기서 가려내지 못한다.
"""

from __future__ import annotations

import re

BROKEN_WORD_RULE = (
    "Your previous answer contained a broken word: an unrelated English word mixed into the Korean text. "
    "Write the answer again as a JSON object in the required format, in natural Korean, "
    "and copy terms exactly as the evidence writes them."
)
_GLUED = re.compile(r"[가-힣]_([A-Za-z]{2,})(?!\w*\.[A-Za-z0-9])|(?<![A-Za-z])([A-Za-z]{2,})_[가-힣]|[가-힣](?!https?:)([a-z]{3,})(?!\w*\.[A-Za-z0-9])")
_WORD = re.compile(r"[a-z]+")
# 낱말로 보지 않을 곳: 코드 표시, 괄호 안 풀이, 웹 주소, 이메일, 파일 이름
_SKIP = re.compile(r"`[^`]*`|\([^()]*\)|(?:https?://|www\.)[^\s가-힣]+|\S+@\S+|[\w-]+(?:\.[A-Za-z0-9]+)+")
_ENGLISH = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z]{3,}(?![A-Za-z0-9_-])")
_MAX_STRAY = 3  # 모르는 영문 낱말이 이보다 많으면 실수가 아니라 영문을 쓰려고 쓴 답으로 본다


def _stray_words(answer: str) -> set[str]:
    text = _SKIP.sub(" ", answer)
    if len(re.findall(r"[가-힣]", text)) * 3 < len(re.findall(r"[A-Za-z]", text)):
        return set()  # 영어로 쓴 답
    return {word.lower() for word in _ENGLISH.findall(text) if sum(map(str.isupper, word)) < 2}  # ADLs·PDF 같은 약어는 뺀다


def has_broken_word(answer: str, known: str) -> bool:
    """known: 질문·근거·지시문 글. 여기에 있는 영문 낱말이면 옮겨 쓴 것으로 본다."""
    words = set(_WORD.findall(known.lower()))
    glued = {next(filter(None, match.groups())).lower() for match in _GLUED.finditer(answer)}
    return bool(glued - words) or 1 <= len(_stray_words(answer) - words) <= _MAX_STRAY
