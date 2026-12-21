"""모델이 한글 낱말에 엉뚱한 영문을 붙여 쓴 답을 찾는다(실제 사례: 「계약_signer」 「가동상태를monitoring한」 「지분율silver는」).

기본 모델(solar-pro4)이 드물게 내는 실수다(저장된 답 780건 중 3건). 「API를」 「monitoring을」처럼 영문 뒤에 조사가 붙는 것은 바른 표기라 보지 않는다.
파일 이름과 웹 주소도 보지 않는다. 한글로만 된 오자는 가려낼 수 없다.
"""

from __future__ import annotations

import re

BROKEN_WORD_RULE = (
    "Your previous answer contained a broken word: a Korean word with an unrelated English word stuck to it. "
    "Write the answer again as a JSON object in the required format, in natural Korean, "
    "and copy terms exactly as the evidence writes them."
)
_GLUED = re.compile(r"[가-힣]_([A-Za-z]{2,})(?!\w*\.[A-Za-z0-9])|(?<![A-Za-z])([A-Za-z]{2,})_[가-힣]|[가-힣](?!https?:)([a-z]{3,})(?!\w*\.[A-Za-z0-9])")
_WORD = re.compile(r"[a-z]+")


def has_broken_word(answer: str, known: str) -> bool:
    """known(질문과 근거 글)에 있는 영문 낱말이면 근거를 옮긴 것으로 본다."""
    glued = {next(filter(None, match.groups())).lower() for match in _GLUED.finditer(answer)}
    return bool(glued) and not glued <= set(_WORD.findall(known.lower()))
