"""뜻이 틀린 항목 이름과 표에 보이는 근거 번호를 고친다(2026-12-15 내려받은 PPTX)."""
from __future__ import annotations

import json

import pytest

from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_slide_labels import with_true_labels
from daon2_user_api.studio_slide_plan import validate_v2
from test_studio_slide_plan import s

SOURCE = "답변 초안을 제시한다. 근거가 없으면 초안을 만들지 않아야 한다. 검수 완료 후 12개월 동안 무상 하자 보수를 제공한다."
TEXT = "근거가 없으면 답변 초안을 만들지 않습니다."


def item(title, text=TEXT, **more):
    return {"title": title, "text": text, "value": None, **more}


def asked(title, reply, text=TEXT, *, verdict="opposite", visual="hub", source=SOURCE):
    """(바뀐 이름, 보낸 요청 수)."""
    sent = []

    def ask(prompt):
        sent.append(json.loads(prompt.user))
        return None if reply is None else {"items": [{"id": "1:0", "verdict": verdict, "new_title": reply}]}
    out = with_true_labels([s("cover", "표지"), s(visual, "제목", items=[item(title, text), item("답변 초안 제시", "답변 초안을 제시합니다.")])], ask, source)
    return out[1]["items"][0]["title"], len(sent)


@pytest.mark.parametrize("new", ["근거 없으면 초안 안 만듦", "근거 없으면 만들지 않음", "근거 없으면 초안 만들지 않음"])
def test_소스에도_설명에도_없는_말이_든_이름은_물어서_설명의_말로_고친다(new):
    assert asked("근거 없으면 찬성", new) == (new, 1)


@pytest.mark.parametrize("title", ["근거 없으면 만들지 않음", "답변 초안", "초안 제시", ""])
def test_소스나_설명에_있는_말만_쓴_이름은_묻지_않는다(title):
    assert asked(title, "답변 초안") == (title, 0)


@pytest.mark.parametrize("reply", [None, "", "근거 없을 때 초안 금지", "근거 없으면 초안 만듦", "근거 없으면 답변 초안을 만들지 않습니다 정말로", "답변 초안 제시", "초안 3건 안 만듦 없으면"])
def test_답이_없거나_없는_말이거나_뜻이_뒤집히거나_길거나_겹치면_그대로_둔다(reply):
    assert asked("근거 없으면 찬성", reply) == ("근거 없으면 찬성", 1)


def test_맞다고_하면_그대로_두고_때를_나타내는_비교_장은_묻지_않는다():
    assert asked("근거 없으면 찬성", "근거 없으면 초안 안 만듦", verdict="ok") == ("근거 없으면 찬성", 1)
    assert asked("현재", "답변 초안", visual="before_after")[1] == asked("현재", "답변 초안", visual="compare")[1] == 0


@pytest.mark.parametrize("data", [{}, {"items": "x"}, {"items": [None, {"id": 3}, {"id": "9:9", "verdict": "opposite", "new_title": "초안"}, {"id": "1:0", "verdict": "opposite", "new_title": 5}]}, []])
def test_이상한_답에도_원래_장을_둔다(data):
    slides = [s("cover", "표지"), s("hub", "제목", items=[item("찬성")])]
    assert with_true_labels(slides, lambda prompt: data, SOURCE) == slides


@pytest.mark.parametrize("title", ["현재", "현재 처리 시간", "도입 이후", "목표 수준", "기존 문제점", "상반기", "하반기 운영"])
def test_때나_기준을_나타내는_이름은_묻지_않는다(title):
    assert asked(title, "답변 초안") == (title, 0)


def test_설명이_두_절이면_한_절의_말로_지은_이름은_받는다():
    assert asked("찬성", "초안 안 만듦", "근거를 확인하고 없으면 초안을 만들지 않습니다.") == ("찬성", 1)  # 「없으면」을 빠뜨렸다
    assert asked("찬성", "결함 추적", "시험을 진행하고 결함을 끝까지 추적합니다.") == ("결함 추적", 1)
    assert asked("찬성", "안전 사고 예방", "안전 사고 예방 교육을 합니다.") == ("안전 사고 예방", 1)


def table(columns, rows, source=SOURCE, refs=("S1",)):
    pack = ContextPack(tuple(Passage(r, "sv-1", "src-1", "a.pdf", None, "page", "1", None, source) for r in ("S1", "S3", "S4")), False, 1)
    plan = {"title": "t", "slides": [s("cover", "표지"), {**s("table", "표", items=[], refs=list(refs)), "table": {"columns": columns, "rows": rows}},
                                     s("cards", "카드", items=[item("가"), item("나")], refs=["S1"])]}
    return validate_v2(plan, pack)[0]["slides"][1]["table"]


def test_근거_번호만_든_열은_뺀다():
    assert table(["요구", "대응", "참고"], [["조회", "화면", "S3·S4"], ["검색", "가림", "[S3]"], ["초안", "표시", ""]]) == {
        "columns": ["요구", "대응"], "rows": [["조회", "화면"], ["검색", "가림"], ["초안", "표시"]]}


@pytest.mark.parametrize("head,cells", [("출처", ["S1·S3", "S4"]), ("근거", ["출처 S1", "(S3, S4)"]), ("refs", ["S1", ""]), ("관련 규정", ["[S3]", "S3"])])
def test_근거를_적는_머리글_아래_번호만_있으면_뺀다(head, cells):
    assert table(["요구", head], [["조회", cells[0]], ["검색", cells[1]]]) == {"columns": ["요구"], "rows": [["조회"], ["검색"]]}


@pytest.mark.parametrize("source,head,cells", [
    ("중대 장애 (S1)는 1시간, 경미 장애 (S2)는 4시간", "비고", ["중대 장애 (S1)", "경미 장애 (S3)"]), ("", "비고", ["S3", "관리자만"]), ("", "모델", ["S3", "S4"]),
    ("등급은 S1~S4로 나눈다", "관련 등급", ["S3", "S4"]), ("등급은 S-1, S-2이다", "참고", ["S1", "S3"]), ("등급은 s1, s2이다", "참고", ["S1", "S3"]),
    ("", "번호", ["S1", "W1"]), ("", "관련 강점", ["S1", "S3"]), ("", "참고", ["S7", "S9"]), ("", "참고", ["", ""])])
def test_내용일_수_있는_칸은_그대로_둔다(source, head, cells):
    rows = [["가", cells[0]], ["나", cells[1]]]
    assert table(["구분", head], rows, source=SOURCE + source) == {"columns": ["구분", head], "rows": rows}


@pytest.mark.parametrize("title,text,new", [
    ("외부 유출 차단", "고객 자료의 외부 반출은 불가합니다.", "고객 자료 외부 반출"), ("비밀 유지", "비공개 자료는 따로 보관합니다.", "공개 자료 보관"),
    ("비용 아끼기", "비용이 늘면 인력을 줄입니다.", "인력 늘면 비용 줄임"), ("순서 바꾸기", "절차를 줄입니다.", "절감"),
    ("효과", "비용이 줄고 품질이 늘어납니다.", "비용 늘어남"), ("정리", "승인된 자료는 보관하고 미승인 자료는 폐기합니다.", "승인 자료 폐기"),
    ("판정", "한도를 초과하면 반려하고 이내면 승인합니다.", "초과하면 승인"), ("혜택", "수수료를 면제합니다.", "수수료"),
    ("보호", "개인정보를 저장하고 있지 않습니다.", "개인정보 저장"), ("미정", "자동 결제를 지원하고 있지 않습니다.", "자동 결제 지원"),
    ("보안 강화", "원본을 외부로 보내고 있지는 않습니다.", "원본 외부로 보냄"), ("보호", "고객 정보를 저장하거나 외부에 공유하지 않습니다.", "고객 정보 저장"),
    ("비밀 유지", "자료를 복사하거나 반출할 수 없습니다.", "자료 복사"),
    ("보안 강화", "외부 공유를 막습니다.", "외부 공유"), ("보안 강화", "개인정보 노출을 방지합니다.", "개인정보 노출"), ("위험 감소", "장애 발생을 예방합니다.", "장애 발생"),
    ("보안 강화", "비밀번호를 공유해서는 안됩니다.", "비밀번호 공유"), ("보안 강화", "비밀번호를 공유해서는 안 됩니다.", "비밀번호 공유"),
    ("보안 강화", "계좌번호는 화면에서 가립니다.", "계좌번호 화면"), ("정돈", "오래된 기록을 삭제합니다.", "오래된 기록"), ("문 열기", "외부인 출입을 제한합니다.", "외부인 출입")])
def test_모델이_잘못_답해도_반대_뜻이_되는_이름은_받지_않는다(title, text, new):
    assert asked(title, new, text, verdict="unrelated") == (title, 1)


@pytest.mark.parametrize("title,visual", [("2027년 상반기", "cards"), ("1단계 준비", "steps"), ("착수", "timeline")])
def test_숫자가_든_이름과_일정은_묻지_않는다(title, visual):
    assert asked(title, "답변 초안", visual=visual) == (title, 0)
