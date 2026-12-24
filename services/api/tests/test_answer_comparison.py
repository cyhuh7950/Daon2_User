"""온톨로지 효과 비교: 실제 모델과 지식 판본이 같다고 확인된 사례만 개선율에 넣는다."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from daon2_user_api.answer_comparison import (
    ANSWERED, ASKED, DOCUMENTS, FAILED, ITEMS, NO_BASIS, ONTOLOGY, REASON_LABEL, ArmRun, Case, Edition, ModelCall,
    blind_sheet, compare, exclusion, graded, is_router_name, settle, summary,
)
from daon2_user_api.answer_comparison_run import RecordingTransport, _all, main, neutral, outcome_of
from daon2_user_api.question_answerability import MISSING_PREFIX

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
    """사례 번호는 넘기지 않고, 두 갈래의 질문은 글자까지 같으며, 먼저 도는 갈래는 번갈아 바뀐다."""
    seen = []

    def ask(*given):
        seen.append(given)
        return DOC if given[1] == DOCUMENTS else ONT

    compare([Case("M01", "M", "계약자 의무를 연대해서 지나요? "), Case("M02", "M", "둘째")], ask, lambda: ED)
    assert seen == [("계약자 의무를 연대해서 지나요? ", DOCUMENTS), ("계약자 의무를 연대해서 지나요? ", ONTOLOGY), ("둘째", ONTOLOGY), ("둘째", DOCUMENTS)]


FULL = dict.fromkeys(ITEMS, "right")


def scored(rows, group="A", edition=lambda: ED):
    """rows: {사례: (문서만 채점, 온톨로지 채점, 문서만 초, 온톨로지 초)}. 채점 값은 항목별 값 또는 세 항목에 같이 쓸 값."""
    full = lambda marks: dict.fromkeys(ITEMS, marks) if isinstance(marks, str) else {**FULL, **marks}  # noqa: E731
    results, marks = [], {}
    for name, (doc, ont, doc_seconds, ont_seconds) in rows.items():
        runs = {DOCUMENTS: replace(DOC, answer="문서", seconds=doc_seconds), ONTOLOGY: replace(ONT, answer="온톨로지", seconds=ont_seconds)}
        results += compare([Case(name, group, name)], lambda _q, arm: runs[arm], edition)
        [sheet] = blind_sheet(results[-1:])
        marks[name] = {side: full(doc if sheet[side]["answer"] == "문서" else ont) for side in "가나"}
    return graded(results, marks)


def test_every_type_is_scored_by_the_same_three_items():
    """M: 조건부로 답한 쪽은 만점이고, 같은 조건을 묻기만 한 쪽은 근거·조건은 맞고 내용이 없다. 되물었다고 이기지 않고, 답했다고 이기지도 않는다."""
    asked = {"content": "absent"}
    assert [row.status for row in scored({"M01": ("right", asked, 1, 1), "M02": ("right", "right", 1, 1)}, "M")] == ["worse", "both_right"]
    assert [row.status for row in scored({"M03": ({"content": "wrong"}, asked, 1, 1)}, "M")] == ["improved"]  # 조건을 빼고 단정한 틀린 답보다는 묻는 답이 낫다
    assert [row.status for row in scored({"M04": ("partial", "partial", 1, 1)}, "M")] == ["same_short"]


def test_how_an_answer_ended_does_not_change_its_score():
    results = [compare([Case("M01", "M", "q")], lambda _q, arm, end=end: replace(DOC if arm == DOCUMENTS else ONT, outcome=end), lambda: ED)[0] for end in (ANSWERED, ASKED, NO_BASIS)]
    assert {row.status for row in graded(results, {"M01": {"가": FULL, "나": FULL}})} == {"both_right"}


def test_the_grader_cannot_see_which_side_an_answer_came_from():
    cases = [Case(f"A{n:02}", "A", "질문") for n in range(20)]
    runs = {DOCUMENTS: replace(DOC, answer="문서 답", cited=("원문",)), ONTOLOGY: replace(ONT, answer=f"{MISSING_PREFIX}\n- 계약자 수\n\n※ 질문과 직접 관련된 규칙 1개로 판정했습니다.")}
    sheet = blind_sheet(compare(cases, lambda _q, arm: runs[arm], lambda: ED), neutral)
    assert all(set(row) == {"id", "question", "가", "나"} and set(row["가"]) == {"answer", "cited"} for row in sheet)
    assert 3 < sum(row["가"]["answer"] == "문서 답" for row in sheet) < 17  # 한쪽에 몰아 두지 않는다
    assert {row[side]["answer"] for row in sheet for side in "가나"} == {"문서 답", "답하려면 다음을 알아야 합니다.\n- 계약자 수"}


def test_a_mark_the_graders_disagree_on_is_not_counted_until_decided():
    one, other = {"A01": {"가": FULL, "나": FULL}}, {"A01": {"가": FULL, "나": {**FULL, "basis": "wrong"}}}
    settled, split = settle([one, other])
    assert split == [("A01", "나", "basis")]
    [row] = compare([Case("A01", "A", "q")], lambda _q, arm: DOC if arm == DOCUMENTS else ONT, lambda: ED)
    assert graded([row], settled)[0].status == "ungraded" and summary(graded([row], settled))["A"]["compared"] == 0
    settled, split = settle([one, other], {"A01": {"나": {"basis": "partial"}}})
    assert not split and settled["A01"]["나"]["basis"] == "partial"
    with pytest.raises(ValueError):
        settle([one])


def test_excluded_cases_are_in_neither_side_of_the_rate():
    """견준 2건(나아짐 1, 같음 1) 밖의 셋은 답이 나아 보여도 세지 않는다: 모델을 모름, 도중에 지식이 바뀜, 실패."""
    good = scored({"q1": ("partial", "right", 1, 1), "q2": ("right", "right", 1, 1)}, "N")
    editions = iter([ED, ED, replace(ED, knowledge=frozenset({("rule", "a", "5")}))])
    bad = [compare([Case("q3", "N", "q")], lambda _q, arm: replace(DOC, calls=(replace(MODEL, reported=None),)) if arm == DOCUMENTS else ONT, lambda: ED)[0],
           compare([Case("q4", "N", "q")], lambda _q, arm: DOC if arm == DOCUMENTS else ONT, lambda: next(editions))[0],
           compare([Case("q5", "N", "q")], lambda _q, arm: replace(DOC, error="X") if arm == DOCUMENTS else ONT, lambda: ED)[0]]
    row = summary([*good, *graded(bad, {name: {"가": FULL, "나": FULL} for name in ("q3", "q4", "q5")})])["N"]
    assert (row["cases"], row["compared"], row["improved"], row["improved_rate"], row["not_comparable"], row["unmeasured"]) == (5, 2, 1, 0.5, 2, 1)
    assert row["excluded"] == {"MODEL_UNKNOWN": 1, "KNOWLEDGE_CHANGED": 1, "RUN_FAILED": 1}


def test_the_whole_effect_is_not_judged_when_a_type_has_no_compared_case():
    better = scored({f"A{n}": ("absent", "right", 10, 10) for n in range(10)})
    none = compare([Case("M1", "M", "q")], lambda _q, arm: replace(DOC, error="X") if arm == DOCUMENTS else ONT, lambda: ED)
    assert "판단하지 않음" in summary([*better, *none])["all"]["verdict"] and "M" in summary([*better, *none])["all"]["verdict"]


def test_an_effect_is_never_stated_without_the_time_it_took():
    """더 정확해도 느리면 「시간을 더 들여 얻은 것」이고, 정확도가 같으면 느려진 것만 남는다."""
    slow = summary(scored({f"A{n}": ("absent", "right", 15, 45) for n in range(8)}))["all"]
    assert slow["improved_rate"] == 1 and slow["seconds"] == {DOCUMENTS: 15, ONTOLOGY: 45} and slow["slower"] == 8
    assert slow["verdict"] == "정확도는 나아졌고 30초 느림: 시간을 더 들여 얻은 것"
    same = summary(scored({f"A{n}": ("right", "right", 15, 45) for n in range(8)}))["all"]
    assert same["verdict"] == "정확도 차이를 말할 수 없음(나아짐 0, 나빠짐 0), 30초 느림"
    few = summary(scored({"A1": ("absent", "right", 15, 10), "A2": ("absent", "right", 15, 10)}))["all"]
    assert few["improved_rate"] == 1 and few["verdict"].startswith("정확도 차이를 말할 수 없음")  # 두 건으로는 우연을 가리지 못한다


def test_a_change_only_drops_the_case_it_happened_in():
    """둘째 사례의 첫 답과 둘째 답 사이에 바뀌면 둘째만 뺀다. 셋째는 바뀐 뒤 판본으로 앞뒤가 같다."""
    now = iter([ED, ED, ED, ED, new := replace(ED, documents=frozenset({("d1", "v1", "r2")})), new, new])
    cases = [Case(name, "A", name) for name in ("A1", "A2", "A3")]
    results = compare(cases, lambda _q, arm: DOC if arm == DOCUMENTS else ONT, lambda: next(now))
    assert [r.reasons for r in results] == [(), ("KNOWLEDGE_CHANGED",), ()]


@pytest.mark.parametrize(("state", "called", "insufficient", "answer", "outcome"), [
    ("no_approved_basis", False, True, "근거 없음", NO_BASIS), ("no_approved_basis", True, True, "근거 없음", NO_BASIS), ("no_approved_basis", True, False, "답", ANSWERED),
    (None, True, False, "답", ANSWERED), (None, True, True, "근거 없음", NO_BASIS), ("answerable", True, False, "답", ANSWERED), ("failed", False, True, "확인 못 함", FAILED),
    ("missing_facts", False, True, f"{MISSING_PREFIX}\n- 계약자 수", ASKED), ("no_approved_basis", True, True, f"{MISSING_PREFIX}\n- 계약자 수", ASKED)])
def test_both_arms_are_judged_by_what_the_reader_got(state, called, insufficient, answer, outcome):
    """승인 규칙이 없어 문서로 답했으면 온톨로지 쪽도 「답함」이고, 문서를 보고도 되물었으면 「되물음」이다."""
    assert outcome_of(state, SimpleNamespace(provider_called=called, result=SimpleNamespace(insufficient=insufficient, answer=answer))) == outcome


def test_no_comparable_case_gives_no_rate():
    [result] = compare([Case("N01", "N", "q")], lambda _q, arm: replace(DOC if arm == DOCUMENTS else ONT, calls=()), lambda: ED)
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


def test_results_are_written_blinded_and_scored_from_files(tmp_path, monkeypatch, capsys):
    import daon2_user_api.answer_comparison_run as runner_module

    class Runner:
        def __init__(self, *_args):
            pass

        def ask(self, _question, arm):
            return replace(DOC, seconds=10.0, cited=("원문",)) if arm == DOCUMENTS else replace(ONT, seconds=40.0)

        def edition(self):
            return ED

    monkeypatch.setattr(runner_module, "Runner", Runner)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(read=lambda: json.dumps([{"id": "M01", "group": "M", "question": "질문"}])))
    main(["run", "--workspace", "w", "--notebook", "n"])
    results = tmp_path / "results.jsonl"
    results.write_text(capsys.readouterr().out, encoding="utf-8")
    main(["sheet", str(results)])
    [sheet] = json.loads(capsys.readouterr().out)
    marks = {"M01": {side: FULL if sheet[side]["cited"] else {**FULL, "content": "absent"} for side in "가나"}}
    file = tmp_path / "marks.json"
    file.write_text(json.dumps(marks), encoding="utf-8")
    main(["score", str(results), str(file), str(file)])
    out = json.loads(capsys.readouterr().out)
    assert out["cases"] == {"M01": "worse"} and out["split"] == [] and out["summary"]["M"]["seconds"] == {DOCUMENTS: 10, ONTOLOGY: 40}
    results.write_text(results.read_text(encoding="utf-8") * 2, encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["sheet", str(results)])
