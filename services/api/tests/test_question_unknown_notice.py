"""답 아래 「확인하지 못한 사실」에는 질문과 이어진 조건만 적는다. 규칙 고르기가 확실하지 않으면 걸린 규칙 전부의 조건 87개가 붙었다(M02)."""
import json

import pytest

from daon2_user_api.question_answerability import MISSING_PREFIX, document_notice
from daon2_user_api.question_rule_first import Rule, pick_rules
import test_question_answerability as helpers
from test_question_procedure import missing, service_with

QUESTION = "배우자형 피보험자가 자격을 잃으면 계약은 어떻게 되나요?"


def wide(*facts):
    """규칙 여럿이 걸린 판정. facts는 (조건 이름, 그 조건을 쓰는 규칙들)이다."""
    found = helpers.checked("missing_facts", helpers.R1, helpers.R2)
    found["missing_facts"] = [{"key": f"k{n}", "name": name, "required_by": [{"ruleset_id": rule, "revision": 1, "part": "condition"} for rule in by]}
                              for n, (name, by) in enumerate(facts)]
    return found


def ask(choice, *facts, insufficient=False):
    harness, service, _ = service_with([wide(*facts)], choice=choice)
    harness.transport.answer_text = "그때부터 효력이 없어집니다."
    harness.transport.insufficient = insufficient
    harness.ask(service, question=QUESTION)
    return harness.repository.persisted["result"].answer, harness.audits[0]


FACTS = (("배우자 자격상실 여부", [helpers.R1]), ("전암상태 해당 여부", [helpers.R2]), ("신청서 접수 여부", [helpers.R2, helpers.R1]))


def test_unsure_choice_names_only_the_facts_of_the_guessed_rules():
    answer, audit = ask({"sure": False, "rules": ["R1"]}, *FACTS)
    assert "(확인하지 못한 사실: 배우자 자격상실 여부, 신청서 접수 여부)" in answer and "전암상태" not in answer
    assert audit["missing_total"] == 3 and audit["missing_names"] == ["배우자 자격상실 여부", "신청서 접수 여부"]


def test_unsure_choice_without_a_guess_names_no_fact():
    answer, _ = ask({"sure": False, "rules": []}, *FACTS)
    assert answer.endswith(document_notice(())) and "확인하지 못한 사실" not in answer


@pytest.mark.parametrize(("choice", "judged", "asked"), [({"sure": False, "rules": ["R1"]}, (helpers.R1, helpers.R2), (helpers.R1,)),
                                                         ({"sure": False, "rules": []}, (helpers.R1, helpers.R2), ()), (helpers.PICK_R1, (helpers.R1,), (helpers.R1,))])
def test_verdict_names_the_rules_behind_the_facts_it_asks(monkeypatch, choice, judged, asked):
    """승인이 취소된 규칙의 조건을 묻지 않으려면, 묻는 조건이 어느 규칙의 것인지 알아야 한다."""
    from daon2_user_api import question_answerability as module
    seen, plain = [], module.check_package
    monkeypatch.setattr(module, "check_package", lambda *args, **options: seen.append(plain(*args, **options)) or seen[-1])
    found = helpers.checked("missing_facts", *judged)
    found["missing_facts"] = wide(*[fact for fact in FACTS if set(fact[1]) & set(judged)])["missing_facts"]
    for fact in found["missing_facts"]:
        fact["required_by"] = [source for source in fact["required_by"] if source["ruleset_id"] in judged]
    harness, service, _ = service_with([found], choice=choice)
    harness.transport.insufficient = True
    harness.ask(service, question=QUESTION)
    assert [verdict.asked for verdict in seen if verdict.state == module.MISSING] == [asked]


def test_asking_back_after_an_unsure_choice_is_narrowed_too():
    answer, _ = ask({"sure": False, "rules": ["R1"]}, *FACTS, insufficient=True)
    assert answer.startswith(MISSING_PREFIX) and "- 배우자 자격상실 여부" in answer and "전암상태" not in answer


def test_unsure_choice_without_a_guess_asks_for_more_detail():
    answer, _ = ask({"sure": False, "rules": []}, *FACTS, insufficient=True)
    assert "- 질문한 상황을 더 자세히 적어 주세요." in answer and "여부" not in answer


@pytest.mark.parametrize(("count", "shown"), [(1, "가0"), (3, "가0, 가1, 가2"), (4, "가0, 가1, 가2 외 1개"), (26, "가0, 가1, 가2 외 23개")])
def test_a_long_list_is_shortened_in_the_notice(count, shown):
    assert f"(확인하지 못한 사실: {shown})" in document_notice([f"가{n}" for n in range(count)])


def test_chosen_rules_keep_every_fact_when_asking_back():
    """판정에 필요한 사실을 물을 때는 줄이지 않는다. 일부만 물으면 답해도 판정하지 못한다."""
    names = ("배우자 자격상실 여부", "전암상태 해당 여부", "신청서 접수 여부", "해지 여부")
    harness, service, _ = service_with([missing(*names)])
    harness.transport.insufficient = True
    harness.ask(service, question=QUESTION)
    answer = harness.repository.persisted["result"].answer
    assert answer.startswith(MISSING_PREFIX) and all(f"- {name}" in answer for name in names)


@pytest.mark.parametrize(("choice", "guessed"), [
    ({"sure": False, "rules": ["R2"]}, ["b"]), ({"sure": False, "rules": []}, []),
    ({"sure": True, "rules": ["R1", "R2", "R3"]}, []),  # 너무 많이 고르면 질문과 이어진 규칙을 모르는 것이다
])
def test_a_guess_is_kept_apart_from_the_chosen_rules(choice, guessed):
    listed = [Rule(name, 1, name, "", "P1", 1) for name in "abc"]
    pick = pick_rules(listed, QUESTION, lambda *_: json.dumps(choice))
    assert (pick.kind, pick.rules, [rule.ruleset_id for rule in pick.guessed]) == ("ambiguous", (), guessed)
