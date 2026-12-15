"""소스에 없는 이야기를 지어낸 장과 숫자를 지어낸 제목을 가려낸다(2026-12-15 실제 화면)."""
from __future__ import annotations

import pytest

from daon2_user_api.studio_context_builder import ContextPack, Passage
from daon2_user_api.studio_grounding import grounding

MORE = "재단은 전화와 방문, 온라인 기록을 세 시스템에 나누어 적는다. 규정집은 부서별 폴더에 흩어져 있다. " * 15  # 짧은 소스는 판단하지 않는다
SOURCE = MORE + ("상담 이력과 규정을 한곳에서 찾고 상담원이 근거를 확인한 뒤 안내하는 통합 상담지식 시스템을 구축한다. 상담 처리 시간을 건당 평균 9분에서 6분 이하로 줄인다. "
          "사업 기간은 7개월, 예산은 480,000천원이다. 검색 결과는 동시 사용자 120명 조건에서 3초 이내에 보인다. 가용률은 99.5 퍼센트 이상이다.")


def pack(*texts):
    return ContextPack(tuple(Passage(f"S{i}", "sv-1", "src-1", "a.txt", None, "page", "1", None, t) for i, t in enumerate(texts or (SOURCE,), 1)), False, 1)


def row(headline, *items, refs=("S1",), **more):
    return {"visual": "cards", "headline": headline, "items": [{"title": a, "text": b, "value": None} for a, b in items],
            "table": None, "chart": None, "notes": "노트", "refs": list(refs), **more}


COVER = row("통합 상담지식 시스템")
GOOD = row("상담 처리 시간을 6분 이하로 줄인다", ("상담 이력", "상담 이력을 한곳에서 찾는다"), ("규정 검색", "규정과 근거를 확인한다"))
MADE_UP = row("청약철회, 전화 10초·모바일 20초면 가능", ("청약철회", "청약철회가 전화로보다 문자가 빠르다"), ("모바일", "문자로 신청하면 바로 끝난다"))
BORDER = row("상담을 받은 뒤 주민 모임 참여율이 올랐다", ("상담 전", "상담 전에는 주민 모임 참여율이 낮았다"), ("상담 후", "상담 뒤에는 근거를 확인한 뒤 안내한다"))


def check(*rows, key="slides", source=None, **more):
    data, strange = grounding(source or pack(), **more)({"title": "T", key: list(rows)})
    return data[key], strange


@pytest.mark.parametrize("key", ["slides", "scenes"])
def test_소스와_거의_겹치지_않는_장은_빼고_센다(key):
    assert check(COVER, GOOD, MADE_UP, key=key) == ([COVER, GOOD], 1)


def test_소스의_말로_쓴_답은_그대로_둔다():
    data = {"title": "T", "slides": [COVER, GOOD]}
    assert grounding(pack())(data) == (data, 0)


def test_어중간하게_겹치는_장은_근거_번호가_모두_가짜일_때만_뺀다():
    assert check(COVER, BORDER) == ([COVER, BORDER], 0)
    assert check(COVER, {**BORDER, "refs": ["S1", "S28"]})[1] == 0
    assert check(COVER, {**BORDER, "refs": ["S28"]}) == ([COVER], 1)


def test_말이_몇_개뿐인_장과_표지는_판단하지_않는다():
    few, cover = row("마지막 장면"), {**MADE_UP, "visual": "cover"}
    assert check(cover, few, GOOD) == ([cover, few, GOOD], 0)


def test_표에_소스의_말이_있으면_그_말도_센다():
    table = {"columns": ["구분", "내용"], "rows": [["상담 이력", "한곳에서 찾고 근거를 확인한다"], ["규정", "상담원이 안내하는 시스템을 구축한다"], ["검색 결과", "동시 사용자 조건"]]}
    one = row("청약철회 모바일 가능 문자 신청 비교 정리", table=table)
    assert check(COVER, one) == ([COVER, one], 0)


def test_다른_말로_된_소스는_옮겨_쓴_것일_수_있어_판단하지_않는다():
    english = "The library digitises 240 catalogue records within eight weeks and validates thirty samples."
    assert check(COVER, MADE_UP, source=pack(english)) == ([COVER, MADE_UP], 0)
    assert check(COVER, {**MADE_UP, "refs": ["S2"]}, source=pack(SOURCE * 20, english))[1] == 0  # 근거가 영어 소스인 장


def test_사용자가_지시에_쓴_말은_지어낸_말이_아니다():
    assert check(COVER, MADE_UP, said="청약철회를 전화와 모바일, 문자로 신청하면 얼마나 빠르게 끝나는지 10초, 20초로 비교해 줘") == ([COVER, MADE_UP], 0)


@pytest.mark.parametrize("text,rows", [
    ("연차는 입사 1년 뒤 15일이 생긴다. 쓰지 않으면 사라진다.",
     row("기한 안에 쓰지 않으면 없어진다", ("받는 때", "일년이 지나면 보름치 휴가를 받는다"), ("없어지는 때", "기한 안에 쓰지 않으면 없어진다"))),
    (SOURCE, None)])
def test_짧은_소스와_말투를_지시한_생성은_풀어_쓴_장을_빼지_않는다(text, rows):
    one = rows or row("김치찌개 끓이듯 재료부터 모은다", ("재료 손질", "냄비에 묵은지와 돼지고기를 넣는다"), ("불 조절", "약한 불에서 오래 끓인다"))
    assert check(COVER, one, source=pack(text), styled=rows is None) == ([COVER, one], 0)


def test_말이_적은_장도_제목의_숫자까지_지어냈으면_뺀다():
    kpi = {**row("청약철회, 전화 10초·모바일 20초면 가능"), "visual": "kpi",
           "items": [{"title": "전화", "text": "", "value": "10초"}, {"title": "모바일", "text": "", "value": "20초"}]}
    assert check(COVER, kpi, GOOD, source=pack(SOURCE + "\n10. 검수 방법\n- 20 -\n")) == ([COVER, GOOD], 1)


def test_영문이_섞인_한국어_소스도_판단하고_옮겨_쓴_장은_판단하지_않는다():
    mixed = pack(SOURCE + " FastAPI PostgreSQL REST API Docker container OpenAPI schema worker queue" * 5)
    assert check(COVER, MADE_UP, GOOD, source=mixed) == ([COVER, GOOD], 1)
    english = "The library digitises catalogue records within eight weeks and validates thirty samples. " * 3
    assert check(COVER, {**MADE_UP, "refs": []}, source=pack(SOURCE, english))[1] == 0  # 영어 구간을 옮기고 근거를 비운 장일 수 있다
    chinese = "图书馆将在八周内完成目录数字化并核对样本。" * 30
    assert check(COVER, MADE_UP, source=pack(chinese + "상담 기록"))[1] == 0


def test_확정한_구성에서는_제목이_조금_달라도_자리를_지킨다():
    renamed = {**MADE_UP, "headline": "2. 가입 배경"}
    rows, strange = check(COVER, renamed, {**GOOD, "headline": " 지급 기준 14시간 "}, titles=["가입 배경", "지급 기준 14시간"])
    assert strange == 1 and [r["headline"] for r in rows] == [COVER["headline"], "2. 가입 배경", " 지급 기준 14시간 "] and not rows[1]["items"]


def test_확정한_제목의_장은_자리를_지키고_지어낸_본문만_비운다():
    rows, strange = check(COVER, MADE_UP, GOOD, titles=[MADE_UP["headline"]])
    assert strange == 1 and rows[0] == COVER and rows[2] == GOOD
    assert rows[1]["headline"] == MADE_UP["headline"] and not any(rows[1].get(k) for k in ("items", "table", "chart", "notes")) and rows[1]["refs"] == ["S1"]


@pytest.mark.parametrize("headline", ["운영 시간 14시간 동안 상담 이력을 찾는다", "예산 480,000원으로 구축한다", "동시 사용자 300명 조건", "가용률 98% 이상", "예산 5억 원", "월 300만 원"])
def test_제목의_숫자와_단위가_소스에_없으면_항목_이름으로_바꾼다(headline):
    [_, one], strange = check(COVER, {**GOOD, "headline": headline})
    assert (one["headline"], strange) == ("상담 이력·규정 검색", 1)


@pytest.mark.parametrize("headline", ["상담 시간을 9분에서 6분으로", "예산 480,000천원", "사용자 120인, 3 초 이내", "가용률 99.5% 이상", "4단계로 2개 기준을 확인한다", "3분기 3분야 3분의 1", "가용률 99.50%", "2026년에 상담 시스템 구축"])
def test_소스에_있는_숫자와_개수를_센_말은_그대로_둔다(headline):
    assert check(COVER, {**GOOD, "headline": headline})[1] == 0


def test_금액은_띄어_써도_같은_금액이다():
    source = pack(SOURCE + " 기기값은 4,800만 원이고 총 3억 원이다.")
    assert check(COVER, {**GOOD, "headline": "기기값 4,800만원, 총 3억원"}, source=source)[1] == 0


def test_항목_이름이_길면_앞_이름만_이어_제목으로_쓴다():
    names = ("상담 이력 통합 조회", "규정 낱말과 뜻 검색", "답변 초안과 근거 추천")
    one = {**GOOD, "headline": "상담 14시간 절감", "items": [{"title": n, "text": "상담 이력", "value": None} for n in names]}
    assert check(COVER, one)[0][1]["headline"] == "상담 이력 통합 조회·규정 낱말과 뜻 검색"


@pytest.mark.parametrize("headline,ok", [("4319068583원으로 구축한다", True), ("참여율 37.5%", True), ("운영 시간 10초", False), ("운영 시간 20명", False)])
def test_소스에_단위_없이_적힌_숫자는_단위를_붙여도_된다(headline, ok):
    """금액을 「4,319,068,583(부가세포함)」으로 적거나 표 머리에만 단위를 적는 소스가 많다. 「10월」·「20시」의 숫자는 아니다."""
    source = pack(SOURCE, "사업금액: 4,319,068,583(부가세포함)\n참여율(%)\n37.5\n기간은 4월부터 10월까지, 08시부터 20시까지 운영한다")
    assert check(COVER, {**GOOD, "headline": headline}, source=source)[1] == (not ok)


def test_이름표가_없으면_말하는_글의_첫_문장을_제목으로_쓴다():
    one = {**GOOD, "headline": "운영 시간 14시간", "items": [{"title": "", "text": "상담 이력을 찾는다", "value": None}],
           "narration": "상담 이력을 한곳에서 찾습니다. 규정도 찾습니다."}
    assert check(COVER, one)[0][1]["headline"] == "상담 이력을 한곳에서 찾습니다"


def test_바꿀_말이_없거나_확정한_제목이면_제목을_둔다():
    bare = {**GOOD, "headline": "운영 시간 14시간", "items": [], "notes": ""}
    assert check(COVER, bare) == ([COVER, bare], 1)
    mine = {**GOOD, "headline": "운영 시간 14시간"}
    assert check(COVER, mine, titles=["운영 시간 14시간"]) == ([COVER, mine], 0)


@pytest.mark.parametrize("data", [{}, {"slides": None}, {"slides": ["글", None, {"headline": None, "items": "글", "refs": None}, {"items": [None, "글"]}]}, {"slides": [], "scenes": None}])
def test_모양이_틀린_답도_받는다(data):
    assert grounding(pack())(data) == (data, 0)


def test_빈_slides_옆의_scenes도_본다():
    assert grounding(pack())({"slides": [], "scenes": [COVER, MADE_UP]}) == ({"slides": [], "scenes": [COVER]}, 1)
