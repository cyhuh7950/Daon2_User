"""F8-06: 참고 제안서의 단계 수를 읽고, 작성 본문의 단계 수가 그와 어긋나는 문단을 찾는다."""
from __future__ import annotations

from daon2_user_api.authoring.stages import reference_stage_count, stage_conflicts

REFERENCE = ("Phase one: review existing data; phase two: implement search and CSV export.\n"
             "Phase three: run an acceptance sample and train library staff.\n"
             "Retain the three-phase structure, milestone table and acceptance checklist.")


def test_reference_stage_count_reads_english_and_korean():
    assert reference_stage_count([REFERENCE]) == 3
    assert reference_stage_count(["수행은 세 단계 구조로 한다. 1단계 검토, 2단계 구현, 3단계 검수."]) == 3
    assert reference_stage_count(["Proposed work: catalogue search."]) is None
    assert reference_stage_count(["로그인은 2단계 인증을 쓴다. 1단계 사업은 끝났다."]) is None  # 개수 표현 없이 서수만으로는 정하지 않는다
    assert reference_stage_count(["Use a two-phase plan.", "Use a three-phase plan."]) is None  # 서로 다르면 정하지 않는다


def test_stage_conflicts_find_wrong_count_and_extra_ordinal():
    paragraphs = ["이 제안의 수행 계획은 세 단계로 구성된다. 두 번째 단계는 구현이다.",
                  "수행은 두 단계로 구성됩니다.",
                  "셋째 단계는 검수 표본 확인이다. 넷째 단계는 이용자 교육이다.",
                  "1단계로 기존 자료를 검토하고 3단계로 인수 표본을 실행한다. 검색은 단계적으로 적용한다.",
                  "다섯 번째 단계는 인계 확인이다."]
    assert stage_conflicts(paragraphs, 3) == [1, 2, 4]
    assert stage_conflicts(paragraphs, None) == []
