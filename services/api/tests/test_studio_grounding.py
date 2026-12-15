"""소스에 없는 이야기를 지어낸 장과 숫자를 지어낸 제목을 가려낸다(2026-12-15 실제 화면)."""
from __future__ import annotations

import time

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
    """지어낸 것으로 센 장의 수."""
    return grounding(source or pack(), **more)({"title": "T", key: list(rows)})[0]


@pytest.mark.parametrize("key", ["slides", "scenes"])
def test_소스와_거의_겹치지_않는_장을_센다(key):
    assert check(COVER, GOOD, MADE_UP, key=key) == 1


def test_소스의_말로_쓴_답은_그대로_둔다():
    assert check(COVER, GOOD) == 0


def test_있는_근거를_댄_장과_가짜_근거를_댄_지어낸_장의_수도_준다():
    """다시 물은 답의 근거가 모두 없는 번호이면 생성이 실패하므로 두 답을 견줄 때 쓴다."""
    rows = [COVER, {**GOOD, "refs": ["S9", "S1"]}, {**GOOD, "refs": ["S9"]}, {**GOOD, "refs": []}, {**GOOD, "refs": None}, MADE_UP, {**MADE_UP, "refs": ["S28"]}, {**MADE_UP, "refs": []},
            {**BORDER, "refs": ["S28"]}]  # 마지막은 풀어 쓴 바른 장이 번호만 틀린 것일 수 있어 가짜로 세지 않는다
    assert grounding(pack())({"slides": rows}) == (4, 3, 1)


def test_어중간하게_겹치는_장은_근거_번호가_모두_가짜일_때만_센다():
    assert check(COVER, BORDER) == 0
    assert check(COVER, {**BORDER, "refs": ["S1", "S28"]}) == 0
    assert check(COVER, {**BORDER, "refs": ["S28"]}) == 1


@pytest.mark.parametrize("refs", [["[S1]"], ["[S1, S1]"], ["S1: 2"], "S1", ["[S9][S1]"]])
def test_근거_번호를_검증_단계와_같게_읽는다(refs):
    """2026-12-15 재검토: 「[S1]」로 적은 바른 덱이 없는 번호를 댄 것으로 세어져 장이 줄었다."""
    assert grounding(pack())({"slides": [COVER, {**BORDER, "refs": refs}]}) == (0, 2, 0)


def test_말이_몇_개뿐인_장과_표지는_판단하지_않는다():
    few, cover = row("마지막 장면"), {**MADE_UP, "visual": "cover"}
    assert check(cover, few, GOOD) == 0


def test_표에_소스의_말이_있으면_그_말도_센다():
    table = {"columns": ["구분", "내용"], "rows": [["상담 이력", "한곳에서 찾고 근거를 확인한다"], ["규정", "상담원이 안내하는 시스템을 구축한다"], ["검색 결과", "동시 사용자 조건"]]}
    one = row("청약철회 모바일 가능 문자 신청 비교 정리", table=table)
    assert check(COVER, one) == 0


def test_다른_말로_된_소스는_옮겨_쓴_것일_수_있어_판단하지_않는다():
    english = "The library digitises 240 catalogue records within eight weeks and validates thirty samples."
    assert check(COVER, MADE_UP, source=pack(english)) == 0
    assert check(COVER, {**MADE_UP, "refs": ["S2"]}, source=pack(SOURCE * 20, english)) == 0  # 근거가 영어 소스인 장


def test_사용자가_지시에_쓴_말은_지어낸_말이_아니다():
    assert check(COVER, MADE_UP, said="청약철회를 전화와 모바일, 문자로 신청하면 얼마나 빠르게 끝나는지 10초, 20초로 비교해 줘") == 0


@pytest.mark.parametrize("text,rows", [
    ("연차는 입사 1년 뒤 15일이 생긴다. 쓰지 않으면 사라진다.",
     row("기한 안에 쓰지 않으면 없어진다", ("받는 때", "일년이 지나면 보름치 휴가를 받는다"), ("없어지는 때", "기한 안에 쓰지 않으면 없어진다"))),
    (SOURCE, None)])
def test_짧은_소스와_말투를_지시한_생성은_풀어_쓴_장을_세지_않는다(text, rows):
    one = rows or row("김치찌개 끓이듯 재료부터 모은다", ("재료 손질", "냄비에 묵은지와 돼지고기를 넣는다"), ("불 조절", "약한 불에서 오래 끓인다"))
    assert check(COVER, one, source=pack(text), styled=rows is None) == 0


def test_말이_적은_장도_제목의_숫자까지_지어냈으면_센다():
    kpi = {**row("청약철회, 전화 10초·모바일 20초면 가능"), "visual": "kpi",
           "items": [{"title": "전화", "text": "", "value": "10초"}, {"title": "모바일", "text": "", "value": "20초"}]}
    assert check(COVER, kpi, GOOD, source=pack(SOURCE + "\n10. 검수 방법\n- 20 -\n")) == 1


def test_영문이_섞인_한국어_소스도_판단하고_옮겨_쓴_장은_판단하지_않는다():
    mixed = pack(SOURCE + " FastAPI PostgreSQL REST API Docker container OpenAPI schema worker queue" * 5)
    assert check(COVER, MADE_UP, GOOD, source=mixed) == 1
    english = "The library digitises catalogue records within eight weeks and validates thirty samples. " * 3
    assert check(COVER, {**MADE_UP, "refs": []}, source=pack(SOURCE, english)) == 0  # 영어 구간을 옮기고 근거를 비운 장일 수 있다
    chinese = "图书馆将在八周内完成目录数字化并核对样本。" * 30
    assert check(COVER, MADE_UP, source=pack(chinese + "상담 기록")) == 0


@pytest.mark.parametrize("headline", ["운영 시간 14시간 동안 상담 이력을 찾는다", "예산 480,000원으로 구축한다", "동시 사용자 300명 조건", "가용률 98% 이상", "예산 5억 원", "월 300만 원"])
def test_제목의_숫자와_단위가_소스에_없으면_센다(headline):
    one = {**GOOD, "headline": headline}
    assert check(COVER, one) == 1


@pytest.mark.parametrize("headline", ["상담 시간을 9분에서 6분으로", "예산 480,000천원", "사용자 120인, 3 초 이내", "가용률 99.5% 이상", "4단계로 2개 기준을 확인한다", "3분기 3분야 3분의 1", "가용률 99.50%", "2026년에 상담 시스템 구축"])
def test_소스에_있는_숫자와_개수를_센_말은_그대로_둔다(headline):
    assert check(COVER, {**GOOD, "headline": headline}) == 0


def test_금액은_띄어_써도_같은_금액이다():
    source = pack(SOURCE + " 기기값은 4,800만 원이고 총 3억 원이다.")
    assert check(COVER, {**GOOD, "headline": "기기값 4,800만원, 총 3억원"}, source=source) == 0


@pytest.mark.parametrize("headline,ok", [("통신비는 월 3만 원까지", True), ("입사 3개월 뒤 신청", True), ("위반 2회면 6개월 제한", True), ("면담은 20분", True), ("정원은 12명", True), ("8시간 동안 일한다", True), ("4개월마다 점검", True),
                                         ("통신비는 월 4만 원까지", False), ("입사 5개월 뒤 신청", False), ("면담은 30분", False), ("정원은 2명", False)])
def test_소스가_한글로_적은_수는_숫자로_적어도_된다(headline, ok):
    """실제 모델 답: 「삼만 원」·「석 달」·「여섯 달」을 「3만 원」·「3개월」·「6개월」로 적은 바른 제목이 걸렸다."""
    source = pack(SOURCE, "통신비는 달마다 삼만 원까지 돌려준다. 입사한 지 석 달이 지나야 한다. 어기면 여섯 달 동안 쉰다. 면담은 이십 분이고 정원은 열두 명이다. 1일 여덟 시간 일하고 4달마다 점검한다.")
    assert check(COVER, {**GOOD, "headline": headline}, source=source) == (not ok)


@pytest.mark.parametrize("headline", ["운영 2시간", "처리 4시간", "참여 9%", "정원 2명", "정원 4명", "대기 2분", "대기 3분", "응답 2초", "비용 4원", "교육 1시간"])
def test_다른_낱말이_이어져_수처럼_보이는_말은_수가_아니다(headline):
    source = pack(SOURCE, "이 시간에는 행사 시간과 연구 프로젝트를 정한다. 이 명단은 사명감으로 적는다. 이 분야의 삼분의 일은 이 초안을 따른다. 사원 교육에 필요한 시간을 둔다.")
    assert check(COVER, {**GOOD, "headline": headline}, source=source) == 1


@pytest.mark.parametrize("headline,ok", [("4319068583원으로 구축한다", True), ("참여율 37.5%", True), ("운영 시간 10초", False), ("운영 시간 20명", False)])
def test_소스에_단위_없이_적힌_숫자는_단위를_붙여도_된다(headline, ok):
    """금액을 「4,319,068,583(부가세포함)」으로 적거나 표 머리에만 단위를 적는 소스가 많다. 「10월」·「20시」의 숫자는 아니다."""
    source = pack(SOURCE, "사업금액: 4,319,068,583(부가세포함)\n참여율(%)\n37.5\n기간은 4월부터 10월까지, 08시부터 20시까지 운영한다")
    assert check(COVER, {**GOOD, "headline": headline}, source=source) == (not ok)


@pytest.mark.parametrize("data", [{}, {"slides": None}, {"slides": ["글", None, {"headline": None, "items": "글", "refs": None}, {"items": [None, "글"]}]}, {"slides": [], "scenes": None}])
def test_모양이_틀린_답도_받는다(data):
    assert grounding(pack())(data) == (0, 0, 0)


def test_빈_slides_옆의_scenes도_본다():
    assert grounding(pack())({"slides": [], "scenes": [COVER, MADE_UP]}) == (1, 2, 0)


def test_빈_줄이_길게_이어진_소스도_금방_읽는다():
    started = time.perf_counter()
    grounding(pack(SOURCE + "\n" * 24000 + " \n" * 12000))
    assert time.perf_counter() - started < 1
