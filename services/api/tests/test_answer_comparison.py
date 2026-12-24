"""온톨로지 효과 비교: 실제 모델과 지식 판본이 같다고 확인된 사례만 개선율에 넣는다."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from daon2_user_api.answer_comparison import (
    ANSWERED, ASKED, DOCUMENTS, FAILED, NO_BASIS, ONTOLOGY, REASON_LABEL, ArmRun, Case, Edition, ModelCall, compare, exclusion, is_router_name, summary,
)
from daon2_user_api.answer_comparison_run import RecordingTransport, _all, outcome_of

MODEL = ModelCall("gw.example", "solar", "solar-pro4", (("reasoning_effort", "low"),))
ED = Edition(frozenset({("d1", "v1", "r1")}), frozenset({("rule", "a", "4")}))
DOC = ArmRun(DOCUMENTS, ANSWERED, "답", (MODEL,), (), frozenset({("d1", "v1")}), True, True)
ONT = ArmRun(ONTOLOGY, ASKED, "되물음", (MODEL, MODEL), ("ruleset_list",), frozenset(), True, True, True)


def test_same_model_and_same_knowledge_can_be_compared():
    assert exclusion(DOC, ONT, [ED] * 3) == (None, ())


@pytest.mark.parametrize(("doc", "ont", "editions", "reason"), [
    ({"calls": (replace(MODEL, reported=None),)}, {}, [ED] * 3, "MODEL_UNKNOWN"),
    ({"calls": (replace(MODEL, requested="auto", reported="auto"),)}, {"calls": (replace(MODEL, requested="auto", reported="auto"),)}, [ED] * 3, "MODEL_UNKNOWN"),
    ({}, {"calls": (MODEL, replace(MODEL, reported=None))}, [ED] * 3, "MODEL_UNKNOWN"),
    ({"calls": ()}, {}, [ED] * 3, "MODEL_UNKNOWN"),
    ({}, {"calls": (MODEL, replace(MODEL, reported="gpt-4o-mini"))}, [ED] * 3, "MODEL_DIFFERENT"),
    ({}, {"calls": (replace(MODEL, settings=(("reasoning_effort", "high"),)),)}, [ED] * 3, "MODEL_DIFFERENT"),
    ({}, {"calls": (replace(MODEL, settings=(), step="prepare"), replace(MODEL, settings=()))}, [ED] * 3, "MODEL_DIFFERENT"),
    ({}, {"calls": (replace(MODEL, host="other.example"),)}, [ED] * 3, "MODEL_DIFFERENT"),
    ({}, {}, [ED, replace(ED, documents=frozenset({("d1", "v2", "r2")})), ED], "KNOWLEDGE_CHANGED"),
    ({}, {}, [ED, ED, replace(ED, knowledge=frozenset({("rule", "a", "5")}))], "KNOWLEDGE_CHANGED"),
    ({}, {}, [ED, None, ED], "KNOWLEDGE_UNKNOWN"),
    ({}, {}, [replace(ED, documents=frozenset())] * 3, "KNOWLEDGE_UNKNOWN"),
    ({"documents": frozenset({("d1", "v0")})}, {}, [ED] * 3, "DOCUMENT_VERSION_DIFFERENT"),
    ({"question_sent": False}, {}, [ED] * 3, "QUESTION_CHANGED"),
    ({}, {"fresh": False}, [ED] * 3, "CONTEXT_MIXED"),
])
def test_what_is_not_confirmed_is_not_compared(doc, ont, editions, reason):
    assert exclusion(replace(DOC, **doc), replace(ONT, **ont), editions) == ("not_comparable", (reason,))
    assert REASON_LABEL[reason]


@pytest.mark.parametrize(("doc", "ont", "reason"), [
    ({"error": "TEXT_GENERATION_TIMEOUT"}, {}, "RUN_FAILED"), ({"tools": ("ruleset_list",)}, {}, "ONTOLOGY_CALLED"), ({}, {"ontology_checked": False}, "ONTOLOGY_NOT_CHECKED")])
def test_an_arm_that_did_not_run_as_meant_is_unmeasured(doc, ont, reason):
    assert exclusion(replace(DOC, **doc), replace(ONT, **ont), [ED] * 3) == ("unmeasured", (reason,))


def test_a_preparing_call_may_have_its_own_settings():
    """용어 뽑기 같은 준비 호출은 답 쓰기와 설정이 다르다. 되물은 답에는 답 쓰기 호출이 없다."""
    prepare = replace(MODEL, settings=(), step="prepare")
    assert exclusion(replace(DOC, calls=(prepare, MODEL)), replace(ONT, calls=(prepare, prepare)), [ED] * 3) == (None, ())


def test_a_routed_choice_counts_when_every_answer_names_the_same_real_model():
    routed = replace(MODEL, requested="auto", reported="gpt-4o-mini-2024-07-18")
    assert exclusion(replace(DOC, calls=(routed,)), replace(ONT, calls=(routed,)), [ED] * 3) == (None, ())
    assert all(map(is_router_name, ("auto", "openrouter/auto", "Auto", "auto:fast"))) and not is_router_name("uss/solar-pro4")


def test_only_the_original_question_reaches_the_answering_side():
    """기대 답·사례 번호는 넘기지 않고, 두 갈래의 질문은 글자까지 같으며, 먼저 도는 갈래는 번갈아 바뀐다."""
    seen = []

    def ask(*given):
        seen.append(given)
        return DOC if given[1] == DOCUMENTS else ONT

    compare([Case("M01", "M", "계약자 의무를 연대해서 지나요? ", ASKED), Case("M02", "M", "둘째", ASKED)], ask, lambda: ED)
    assert seen == [("계약자 의무를 연대해서 지나요? ", DOCUMENTS), ("계약자 의무를 연대해서 지나요? ", ONTOLOGY), ("둘째", ONTOLOGY), ("둘째", DOCUMENTS)]


def test_excluded_cases_are_in_neither_side_of_the_rate():
    """나아진 1건, 같은 1건, 모델을 모르는 1건(답은 나아 보임), 도중에 지식이 바뀐 1건(답은 나아 보임), 실패 1건 → 1/2."""
    unknown = replace(DOC, calls=(replace(MODEL, reported=None),))
    right = replace(ONT, outcome=NO_BASIS)
    runs = {"q1": (DOC, right), "q2": (DOC, replace(ONT, outcome=ANSWERED)), "q3": (unknown, right), "q4": (DOC, right), "q5": (replace(DOC, error="X"), right)}
    now = {"q": "", "n": 0}

    def ask(question, arm):
        now.update(q=question, n=now["n"] + 1)
        return runs[question][arm == ONTOLOGY]

    def edition():
        return replace(ED, knowledge=frozenset({("rule", "a", "5")})) if now["q"] == "q4" else ED

    cases = [Case(q, "N", q, NO_BASIS) for q in runs]
    seen = []
    results = [compare([case], ask, edition, seen.append)[0] for case in cases if not now.update(q="")]
    assert seen == results
    row = summary(results)["N"]
    assert (row["cases"], row["compared"], row["improved"], row["improved_rate"], row["not_comparable"], row["unmeasured"]) == (5, 2, 1, 0.5, 2, 1)
    assert row["excluded"] == {"MODEL_UNKNOWN": 1, "KNOWLEDGE_CHANGED": 1, "RUN_FAILED": 1}


def test_a_change_only_drops_the_case_it_happened_in():
    """둘째 사례의 첫 답과 둘째 답 사이에 바뀌면 둘째만 뺀다. 셋째는 바뀐 뒤 판본으로 앞뒤가 같다."""
    now = iter([ED, ED, ED, ED, new := replace(ED, documents=frozenset({("d1", "v1", "r2")})), new, new])
    cases = [Case(name, "A", name, ANSWERED) for name in ("A1", "A2", "A3")]
    results = compare(cases, lambda _q, arm: DOC if arm == DOCUMENTS else ONT, lambda: next(now))
    assert [r.reasons for r in results] == [(), ("KNOWLEDGE_CHANGED",), ()]


def test_asking_back_is_not_scored_against_an_arm_that_cannot_ask():
    """「문서만」에는 되묻는 기능이 없다. 되물음을 정답으로 두면 언제나 온톨로지가 이기므로 견주지 않는다."""
    [result] = compare([Case("M01", "M", "q", ASKED)], lambda _q, arm: DOC if arm == DOCUMENTS else ONT, lambda: ED)
    assert (result.status, result.reasons) == ("not_comparable", ("NO_COMMON_SCALE",))
    assert summary([result])["M"]["improved_rate"] is None


@pytest.mark.parametrize(("state", "called", "insufficient", "outcome"), [
    ("no_approved_basis", False, True, NO_BASIS), ("no_approved_basis", True, True, NO_BASIS), ("no_approved_basis", True, False, ANSWERED),
    (None, True, False, ANSWERED), (None, True, True, NO_BASIS), ("missing_facts", False, True, ASKED), ("answerable", True, False, ANSWERED), ("failed", False, True, FAILED)])
def test_both_arms_are_judged_by_what_the_reader_got(state, called, insufficient, outcome):
    """승인 규칙이 없어 문서로 답했으면 온톨로지 쪽도 「답함」이다. 「문서만」과 같은 잣대다."""
    assert outcome_of(state, SimpleNamespace(provider_called=called, result=SimpleNamespace(insufficient=insufficient))) == outcome


def test_no_comparable_case_gives_no_rate():
    [result] = compare([Case("N01", "N", "q", NO_BASIS)], lambda _q, arm: replace(DOC if arm == DOCUMENTS else ONT, calls=()), lambda: ED)
    assert summary([result])["N"]["improved_rate"] is None


def test_a_knowledge_list_is_read_to_the_end_or_not_at_all():
    pages = {None: {"rulesets": [1], "next_cursor": "b"}, "b": {"rulesets": [2], "next_cursor": None}}
    assert _all("rulesets", lambda asked: pages[asked.get("cursor")]) == [1, 2]
    with pytest.raises(ValueError):
        _all("rulesets", lambda asked: pages[None])


class Fake:
    def __init__(self, response):
        self.response = response

    def post_json(self, **_options):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_the_model_name_comes_from_the_response_not_from_the_choice():
    payload = {"model": "auto", "reasoning_effort": "low", "messages": [{"role": "user", "content": '{"question":"주소를 \\"바꾸면\\"?"}'}]}
    transport = RecordingTransport(Fake({"model": "gpt-4o-mini"}), '주소를 "바꾸면"?')
    transport.post_json(url="https://gw.example/v1", api_key="k", payload=payload, timeout_seconds=1)
    assert transport.calls == [ModelCall("gw.example", "auto", "gpt-4o-mini", (("reasoning_effort", "low"),), "prepare")] and transport.question_sent
    for response in ({}, {"model": " "}, TimeoutError()):
        transport = RecordingTransport(Fake(response), "다른 질문")
        try:
            transport.post_json(url="https://gw.example/v1", api_key="k", payload=payload, timeout_seconds=1)
        except TimeoutError:
            pass
        assert transport.calls[0].reported is None and not transport.question_sent
