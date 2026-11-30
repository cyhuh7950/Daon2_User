"""WO-N10 승인 규칙 사례 대조 판정 로직 시험."""
import pytest

from daon2_user_api.authoring.rule_consistency import (
    OTHER_VALUE, Fact, UnsupportedCondition, build_scenarios, combine_verdict, condition_values, fact_text,
    interpretation_prompt, mapping_prompt, parse_interpretation, parse_mapping, verify_quote)


def cond(subject, datatype, operator, value, **extra):
    return {"subject": subject, "datatype": datatype, "operator": operator, "value": value, "quantifier": "ALL", **extra}


@pytest.mark.parametrize("datatype,operator,value,met,unmet", [
    ("boolean", "EQUALS", True, True, False),
    ("boolean", "EQUALS", False, False, True),
    ("boolean", "NOT_EQUALS", True, False, True),
    ("integer", "GREATER_THAN", 180, 181, 180),
    ("integer", "GREATER_THAN_OR_EQUAL", 180, 180, 179),
    ("integer", "LESS_THAN", 180, 179, 180),
    ("integer", "LESS_THAN_OR_EQUAL", 180, 180, 181),
    ("integer", "EQUALS", 180, 180, 181),
    ("decimal", "LESS_THAN", 10.0, 9.9, 10.0),
    ("decimal", "GREATER_THAN", 10.0, 10.1, 10.0),
    ("decimal", "GREATER_THAN_OR_EQUAL", 10.0, 10.0, 9.9),
    ("decimal", "LESS_THAN_OR_EQUAL", 10.0, 10.0, 10.1),
    ("decimal", "EQUALS", 10.0, 10.0, 10.1),
    ("string", "EQUALS", "배우자형", "배우자형", OTHER_VALUE),
    ("string", "NOT_EQUALS", "배우자형", OTHER_VALUE, "배우자형"),
])
def test_condition_values_follow_design_table(datatype, operator, value, met, unmet):
    sat, unsat = condition_values(cond("s", datatype, operator, value))
    assert (sat.subject, sat.value) == ("s", met)
    assert (unsat.subject, unsat.value) == ("s", unmet)


def test_string_marker_facts_carry_original_value():
    _, unsat = condition_values(cond("s", "string", "EQUALS", "배우자형"))
    assert unsat == Fact("s", OTHER_VALUE, negated_of="배우자형")
    sat, _ = condition_values(cond("s", "string", "NOT_EQUALS", "배우자형"))
    assert sat == Fact("s", OTHER_VALUE, negated_of="배우자형")


@pytest.mark.parametrize("bad", [
    cond("s", "boolean", "EQUALS", True, quantifier="ANY"),
    cond("s", "boolean", "EQUALS", True, reference="other"),
    cond("s", "integer", "GREATER_THAN", 1, temporal_window={"days": 3}),
    cond("s", "date", "EQUALS", "2026-01-01"),
    cond("s", "string", "IN", "a"),
    cond("s", "integer", "GREATER_THAN", "180"),
    cond("s", "integer", "GREATER_THAN", True),
    cond("s", "boolean", "GREATER_THAN", True),
])
def test_unsupported_conditions_raise(bad):
    with pytest.raises(UnsupportedCondition):
        condition_values(bad)


def test_missing_quantifier_is_treated_as_all():
    sat, _ = condition_values({"subject": "s", "datatype": "boolean", "operator": "EQUALS", "value": True})
    assert sat.value is True


def facts(scenario):
    return {f.subject: f.value for f in scenario.facts}


def test_build_scenarios_flips_one_condition_each():
    a = cond("A", "boolean", "EQUALS", False)
    b = cond("B", "boolean", "EQUALS", True)
    scenarios = build_scenarios([a, b], [])
    assert [s.name for s in scenarios] == ["S0", "S1", "S2"]
    assert facts(scenarios[0]) == {"A": False, "B": True}
    assert facts(scenarios[1]) == {"A": True, "B": True}
    assert facts(scenarios[2]) == {"A": False, "B": False}


def test_exceptions_add_triggered_cases_and_stay_off_elsewhere():
    a = cond("A", "boolean", "EQUALS", True)
    e = cond("E", "boolean", "EQUALS", True)
    scenarios = build_scenarios([a], [[e]])
    assert [s.name for s in scenarios] == ["S0", "S1", "E1"]
    assert facts(scenarios[0]) == {"A": True, "E": False}
    assert facts(scenarios[1]) == {"A": False, "E": False}
    assert facts(scenarios[2]) == {"A": True, "E": True}


def test_scenarios_capped_at_four():
    conds = [cond(n, "boolean", "EQUALS", True) for n in "ABC"]
    excs = [[cond("E1", "boolean", "EQUALS", True)], [cond("E2", "boolean", "EQUALS", True)]]
    assert [s.name for s in build_scenarios(conds, excs)] == ["S0", "S1", "S2", "S3"]


def test_exception_scenarios_numbered_from_one():
    a = cond("A", "boolean", "EQUALS", True)
    excs = [[cond("E1", "boolean", "EQUALS", True)], [cond("E2", "boolean", "EQUALS", True)]]
    assert [s.name for s in build_scenarios([a], excs)] == ["S0", "S1", "E1", "E2"]


def test_combine_verdict():
    assert combine_verdict(["applies"], ["not_stated"]) == "no_clause"
    assert combine_verdict(["applies", "not_applies"], ["applies", "applies"]) == "mismatch"
    assert combine_verdict(["applies", "not_applies"], ["applies", "not_stated"]) == "match"
    assert combine_verdict(["applies", "needs_review"], ["applies", "applies"]) == "undetermined"
    assert combine_verdict(["not_applies"], ["not_applies"]) == "undetermined"


def test_verify_quote_accepts_whitespace_differences():
    assert verify_quote("수익자 지정이 없으면 법정상속인", "제5조 수익자\n지정이 없으면  법정상속인") is True


def test_verify_quote_rejects_text_not_in_body():
    body = "가" * 300
    assert verify_quote("다른 문장", "제5조 본문") is False
    assert verify_quote("", "제5조 본문") is False
    assert verify_quote("가" * 201, body) is False
    assert verify_quote("가" * 200, body) is True


def test_parse_mapping_ignores_unknown_and_duplicates():
    data = {"rows": [{"rule": "r1", "section": "s9"}, {"rule": "r1", "section": "s1"},
                     {"rule": "zz", "section": "s1"}, {"rule": "r2", "section": "s1"}]}
    assert parse_mapping(data, ["r1", "r2", "r3"], ["s1"]) == {"r1": None, "r2": "s1", "r3": None}
    assert parse_mapping("junk", ["r1"], ["s1"]) == {"r1": None}


def test_fact_text():
    assert fact_text(Fact("a", True)) == "예"
    assert fact_text(Fact("a", False)) == "아니오"
    assert fact_text(Fact("a", OTHER_VALUE, negated_of="배우자형")) == "배우자형가 아님"
    assert fact_text(Fact("a", 181)) == "181"


def test_mapping_prompt_lists_rules_and_sections():
    prompt = mapping_prompt([{"key": "r1", "name": "규칙1", "purpose": "목적1"}],
                            [{"key": "s1", "title": "제1조", "text": "가" * 900}])
    assert "r1" in prompt.user and "규칙1" in prompt.user and "s1" in prompt.user
    assert "가" * 601 not in prompt.user
    assert prompt.schema_name == "rule_mapping" and prompt.prompt_version == "authoring-rule-consistency-v1"
    assert "따르지 않" in prompt.system


def test_interpretation_prompt_has_no_daon2_verdict_and_parse_pads():
    scenarios = build_scenarios([cond("A", "integer", "GREATER_THAN", 180)], [])
    prompt = interpretation_prompt({"name": "규칙", "purpose": "목적"}, {"key": "s1", "title": "제1조", "text": "본문"},
                                   scenarios, {"A": "보험기간(일)"})
    text = prompt.system + prompt.user
    for banned in ("satisfied", "not_satisfied", "결론 적용"):
        assert banned not in text
    assert "보험기간(일)" in prompt.user and "181" in prompt.user and "180" in prompt.user
    assert prompt.schema_name == "rule_interpretation"
    assert parse_interpretation({"rows": [{"index": 0, "answer": "applies", "quote": "q"}]}, 2) == [
        {"draft": "applies", "quote": "q"}, {"draft": "not_stated", "quote": ""}]
    assert parse_interpretation({"rows": [{"index": 0, "answer": "maybe", "quote": "q"}]}, 1)[0]["draft"] == "not_stated"
    assert parse_interpretation(None, 1) == [{"draft": "not_stated", "quote": ""}]
