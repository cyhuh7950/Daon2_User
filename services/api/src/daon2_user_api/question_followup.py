"""앞 질문을 가리키는 질문(「그건 언제까지야?」)에 앞 대화를 붙인다.

찾는 단계와 답을 만드는 단계는 이번 질문 글만 보므로, 그대로 두면 무엇을 묻는지 알 수 없다.
홀로 뜻이 통하는 질문은 바꾸지 않는다. 앞 대화가 섞이면 엉뚱한 것을 찾기 때문이다.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

Turn = tuple[str, str]  # (질문, 답). 오래된 것부터

MAX_TURNS = 10  # 거슬러 가 볼 앞 질문 수
KEPT_FOLLOWUPS = 2  # 처음 질문과 함께 붙일 바로 앞 이어 묻기 수
MAX_POINTING_CHARS = 100  # 이보다 길면 무엇을 묻는지 스스로 적었다고 본다
MAX_TEXT = 1900  # 모델 요청의 질문 한도(2,000자) 안
QUESTION_CHARS = 300
ANSWER_CHARS = 600

# 앞말을 가리키는 말은 문장 첫머리에 올 때만 본다. 「회사와 그 임직원」「사용자가 그 사실을 알면」처럼 문장 안의 「그」는 앞 대화가 아니다.
# 「그런데」「그래프」「그림」은 가리키는 말이 아니고, 「이 문서」「이건 무슨 문서야」는 앞 대화가 아니라 고른 자료다.
_END = r"(?=[\s,.?？!]|요|$)"
_FILLER = r"(?:(?:혹시|근데|그리고|네|예|응|아|음|저)[\s,.]+)*"
_THING = rf"그(?:건|거|게|것|걸)(?:[은는이을도만의]|로|라면|에)?{_END}"
_THEN = rf"(?:그럼|그러면){_END}"
_POINTING = re.compile(
    rf"{_FILLER}(?:{_THING}|{_THEN}|이(?:건|거|게|것|걸)(?:[은는이을도만의]|로|라면|에)?{_END}(?!.*(?:문서|파일|자료|계약서|요약|내용))"
    rf"|(?:그|이)(?:렇다면|렇게|때|럴\s?때|[런럴]?\s경우)(?:[는도에]|에는|에도)?{_END}|그렇지\s?않으면{_END}|그래서{_END}|그\s?중(?:에|에서|에는)?{_END}"
    r"|그\s+[가-힣]"
    r"|(?:위|앞|방금|아까)(?:에서|의|에)?\s+(?:말|답|질문|얘기|이야기|내용|설명|항목)"
    r"|(?:첫|두|세|네|다섯|여섯|일곱)\s*번째(?:[은는이가을를도]|\s+(?:항목|것|거|건|내용))|마지막\s*(?:항목|것|거|건|내용))"
    rf"|\S+\s+(?:{_THING}|{_THEN})")
# 묻는 말만 있고 무엇에 대한 것인지는 없는 질문(「언제까지야?」「왜?」「더 자세히 알려줘」)
_ASK_WORD = re.compile(
    r"(?:언제|어디|누가|누구|무엇|뭐|왜|얼마나?|며칠|몇|어떻게|어떤)(?:까지|부터|에게|한테|에서|로|를|가)?(?:인지|인가요|인가|이에요|예요|이야|야|죠|요)?"
    r"|(?:알려|설명해|말해|보여|정리해|만들어|들어)(?:줘|줘요|주세요|줄래|줄래요)"
    r"|혹시|근데|그리고|네|응|좀|더|다시|조금|쉽게|자세히|자세하게|구체적으로|간단히|간단하게|짧게|예를|예시|예시를|들어|들어서|표로|이유는|이유가|근거는|예외는"
    r"|해|해요|하나요|돼|돼요|되나요|있어|있나요|없어|없나요|그래|그런가요")


def refers_back(question: str) -> bool:
    """앞 대화를 보아야 무엇을 묻는지 알 수 있는 질문인가."""
    text = " ".join(unicodedata.normalize("NFC", question).split())
    if not text or len(text) > MAX_POINTING_CHARS:
        return False
    plain = " ".join(re.sub(r"[.,!?~。！？…]+", " ", text).split())
    return bool(_POINTING.match(text) or plain and all(_ASK_WORD.fullmatch(word) for word in plain.split()))


def _short(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _earlier(question: str, history: Sequence[Turn]) -> tuple[Turn, ...]:
    """이번 질문이 가리키는 앞 질문들. 앞 질문도 가리키는 말이면 홀로 뜻이 통하는 질문까지 거슬러 가고, 사이가 길면 그 질문과 바로 앞 것만 남긴다."""
    if not refers_back(question):
        return ()
    now = _short(question, MAX_POINTING_CHARS)
    found: list[Turn] = []
    for asked, answered in reversed(tuple(history)[-MAX_TURNS:]):
        points = refers_back(asked)
        if points and (not answered.strip() or _short(asked, MAX_POINTING_CHARS) == now):
            continue  # 답하지 못한 이어 묻기와 같은 질문을 다시 한 것은 알려 주는 것이 없다
        found.insert(0, (asked, answered))
        if not points:
            break
    return tuple(found if len(found) <= KEPT_FOLLOWUPS + 1 else [found[0], *found[-KEPT_FOLLOWUPS:]])


def question_for_search(question: str, history: Sequence[Turn]) -> str:
    """찾을 때 쓰는 글. 앞 답은 틀렸을 수 있고 다른 낱말이 많아 넣지 않는다."""
    earlier = _earlier(question, history)
    return "\n".join([*(_short(asked, QUESTION_CHARS) for asked, _answered in earlier), _short(question, MAX_POINTING_CHARS)]) if earlier else question


def question_for_answer(question: str, history: Sequence[Turn]) -> str:
    """답을 만드는 모델에 주는 질문. 가리키는 것을 알게 할 뿐이고, 앞 대화는 근거가 아니다."""
    earlier = _earlier(question, history)
    if not earlier:
        return question
    answer = next((_plain(answered, ANSWER_CHARS) for _asked, answered in reversed(earlier) if answered.strip()), "")
    return "\n".join(["[앞 대화 - 이번 질문이 가리키는 것을 알기 위한 참고이며 근거가 아님. 여기 나온 숫자와 날짜는 evidence에도 있을 때만 쓸 것]",
                      *(f"질문: {_plain(asked, QUESTION_CHARS)}" for asked, _answered in earlier), *([f"답: {answer}"] if answer else []),
                      "", "[이번 질문 - 이 질문에만 답할 것]", _short(question, MAX_POINTING_CHARS)])


def _plain(text: str, limit: int) -> str:
    """앞 대화에 든 글이 위 머리글 흉내를 내지 못하게 대괄호를 바꾼다."""
    return _short(text, limit).translate(str.maketrans("[]", "()"))
