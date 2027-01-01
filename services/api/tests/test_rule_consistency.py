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
    cond("s", "boolean", "EQUALS", True, quantifier="EXACTLY_ONE"),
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


def test_any_quantifier_gives_the_same_values_as_all():
    """대조는 사실마다 값을 하나만 넣는다. 값이 하나면 「하나라도」와 「모두」의 결과가 같고, Daon2 판정기도 둘을 구별하지 않는다."""
    for datatype, operator, value in (("boolean", "EQUALS", True), ("integer", "GREATER_THAN", 180), ("string", "EQUALS", "배우자형")):
        assert condition_values(cond("s", datatype, operator, value, quantifier="ANY")) == condition_values(cond("s", datatype, operator, value))


def test_rule_with_any_conditions_is_checked_against_the_draft():
    daon2, model = three_rule_setup()
    expected = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    daon2, model = three_rule_setup()
    for condition in daon2.catalog["w1"][0]["formal"]["if"]:
        condition["quantifier"] = "ANY"
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert rule["verdict"] == "match"
    assert rule == expected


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
    assert prompt.schema_name == "rule_mapping" and prompt.prompt_version == "authoring-rule-consistency-v4"
    assert "따르지 않" in prompt.system


def test_interpretation_prompt_has_no_daon2_verdict_and_parse_pads():
    scenarios = build_scenarios([cond("A", "integer", "GREATER_THAN", 180)], [])
    prompt = interpretation_prompt({"name": "규칙", "purpose": "목적", "result": "「지급금」을(를) 지급·적용하지 않는다"}, {"key": "s1", "title": "제1조", "text": "본문"},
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


def test_prompts_use_document_label():
    rules = [{"key": "r1", "name": "규칙1", "purpose": "목적1"}]
    sections = [{"key": "s1", "title": "제1조", "text": "본문"}]
    scenarios = build_scenarios([cond("A", "integer", "GREATER_THAN", 180)], [])
    rule = {"name": "규칙", "purpose": "목적", "result": "「지급금」을(를) 지급·적용하지 않는다"}
    section = {"key": "s1", "title": "제1조", "text": "본문"}
    mapping = mapping_prompt(rules, sections, document_label="RFP 대응 제안서")
    reading = interpretation_prompt(rule, section, scenarios, {"A": "일수"}, document_label="RFP 대응 제안서")
    for prompt in (mapping, reading):
        text = prompt.system + prompt.user
        assert "RFP 대응 제안서 초안" in text and "보험 약관" not in text
        assert prompt.prompt_version == "authoring-rule-consistency-v4"
    assert "보험 약관 초안" in mapping_prompt(rules, sections).system
    assert "보험 약관 초안" in interpretation_prompt(rule, section, scenarios, {"A": "일수"}).system


# ---- 흐름(run_rule_consistency) ----
import json

from daon2_user_api.authoring.rule_consistency import result_statement, run_rule_consistency
from daon2_user_api.mcp_client import McpError
from daon2_user_api.studio_workspace import StudioError

APPROVED = "EXPERT_APPROVED"
BODY = "입원하면 보험금을 지급합니다. 단 서면 동의가 없으면 지급하지 않습니다."
SECTIONS = [{"key": "s1", "title": "제1조", "paragraphs": [{"text": BODY}]}]
PKG1 = {"project_id": "p1", "work_package_id": "w1", "work_package_name": "패키지1", "tenant_id": "t"}
PKG2 = {"project_id": "p1", "work_package_id": "w2", "work_package_name": "패키지2", "tenant_id": "t"}
LABELS = {"c1": "서면 동의", "c2": "입원", "c3": "가입", "claim": "보험금"}


def bool_cond(subject="c1", **extra):
    return {"condition_id": "x" + subject, "subject": subject, "operator": "EQUALS", "value": True, "reference": None,
            "datatype": "boolean", "quantifier": "ALL", "temporal_window": None, **extra}


def spec(rid, subjects=("c1",), **over):
    return {"ruleset_id": rid, "revision": 1, "name": f"규칙{rid}", "purpose": f"{rid} 목적", "published": True,
            "formal": {"if": [bool_cond(s) for s in subjects], "unless": [],
                       "then": [{"action_id": "a", "action_type": "pay", "target": "claim", "parameters": {"value": 100}}]},
            "evidence": [evidence_item(i) for i in range(7)], **over}


def evidence_item(i):
    """실제 Daon2 ruleset_get.evidence[] 모양(daon2_mcp_knowledge_tools). 1번은 위치를 못 푼 항목."""
    if i == 1:
        return {"evidence_id": f"e{i}", "resolved": False}
    return {"evidence_id": f"e{i}", "resolved": True, "document_id": "doc-1", "document_version": "ver-1",
            "block_id": f"blk-{i}", "page_no": i + 2, "block_no": i + 1}


class FakeDaon2:
    def __init__(self, catalog, labels=LABELS, page=20):
        self.catalog, self.labels, self.page, self.calls = catalog, labels, page, []
        self.fail = {}      # (tool, ruleset_id) -> Exception
        self.verdict = {}   # ruleset_id -> fn(facts dict) -> result
        self.list_provenance = APPROVED

    def __call__(self, package, tool, arguments):
        self.calls.append((package["work_package_id"], tool, json.loads(json.dumps(arguments))))
        rules = self.catalog.get(package["work_package_id"], [])
        if tool == "ruleset_list":
            offset = int(arguments.get("cursor") or 0)
            size = min(arguments["limit"], self.page)
            page = rules[offset:offset + size]
            more = offset + size < len(rules)
            out = {"rulesets": [{**{k: r[k] for k in ("ruleset_id", "revision", "name", "purpose", "published")}, "package_id": r.get("package_id", "k"), "package_version": r.get("package_version", 3)}
                                for r in page], "next_cursor": str(offset + size) if more else None}
            if self.list_provenance:
                out["provenance"] = self.list_provenance
            return out
        if tool == "ruleset_get":
            rule = next(r for r in rules if r["ruleset_id"] == arguments["ruleset_id"])
            err = self.fail.get((tool, rule["ruleset_id"]))
            if err:
                raise err
            out = {k: v for k, v in rule.items() if k != "no_provenance"}
            if not rule.get("no_provenance"):
                out["provenance"] = APPROVED
            return out
        if tool == "ontology_traverse":
            label = self.labels.get(arguments["concept_id"])
            nodes = [{"concept_id": arguments["concept_id"], "label": label}] if label else []
            return {"nodes": nodes, "edges": [], "provenance": APPROVED}
        if tool == "ruleset_evaluate":
            rid = arguments["ruleset_ids"][0]
            err = self.fail.get((tool, rid))
            if err:
                raise err
            facts = {f["key"]: f["value"] for f in arguments["facts"]}
            fn = self.verdict.get(rid, lambda f: "satisfied" if f and all(v is True for v in f.values()) else "not_satisfied")
            return {"results": [{"ruleset_id": rid, "revision": 1, "result": fn(facts), "published": True}], "provenance": APPROVED}
        raise AssertionError(tool)

    def count(self, tool):
        return sum(1 for _, t, _ in self.calls if t == tool)


class FakeModel:
    def __init__(self, mapping=None, interpretation=None):
        self.prompts, self.mapping, self.interpretation = [], mapping, interpretation

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if prompt.schema_name == "rule_mapping":
            if isinstance(self.mapping, Exception):
                raise self.mapping
            return self.mapping(prompt) if callable(self.mapping) else self.mapping
        if isinstance(self.interpretation, Exception):
            raise self.interpretation
        return self.interpretation(prompt) if callable(self.interpretation) else self.interpretation or {"rows": []}

    def count(self, name):
        return sum(1 for p in self.prompts if p.schema_name == name)


def answers(*items):
    return {"rows": [{"index": i, "answer": a, "quote": q} for i, (a, q) in enumerate(items)]}


Q_APPLY, Q_DENY = "입원하면 보험금을 지급합니다.", "서면 동의가 없으면 지급하지 않습니다."


def map_all(section="s1", none=()):
    def fn(prompt):
        aliases = [line[1:line.index("]")] for line in prompt.user.split("\n") if line.startswith("[R")]
        return {"rows": [{"rule": a, "section": "없음" if a in none else section} for a in aliases]}
    return fn


def three_rule_setup():
    daon2 = FakeDaon2({"w1": [spec("r1"), spec("r2"), spec("r3")]})

    def interp(prompt):
        if "규칙r1" in prompt.user:
            return answers(("applies", Q_APPLY), ("not_applies", Q_DENY))
        if "규칙r2" in prompt.user:
            return answers(("applies", Q_APPLY), ("applies", Q_APPLY))
        return answers(("not_stated", ""), ("not_stated", ""))
    return daon2, FakeModel(map_all(none={"R3"}), interp)


def by_id(result):
    return {r["ruleset_id"]: r for r in result["rules"]}


def test_end_to_end_three_verdicts():
    daon2, model = three_rule_setup()
    result = run_rule_consistency([PKG1], SECTIONS, daon2, model)
    assert result["status"] == "done" and result["id"] == "terms_rule_consistency"
    assert result["summary"] == {"match": 1, "mismatch": 1, "no_clause": 1, "undetermined": 0}
    rules = by_id(result)
    assert (rules["r1"]["verdict"], rules["r2"]["verdict"], rules["r3"]["verdict"]) == ("match", "mismatch", "no_clause")
    bad = rules["r2"]["scenarios"][1]
    assert (bad["daon2"], bad["draft"]) == ("not_applies", "applies")
    assert bad["quote"] in BODY and bad["quote_mismatch"] is False
    assert bad["facts"] == [{"label": "서면 동의", "value_text": "아니오"}]
    assert result["rules"][0]["verdict"] == "mismatch"  # 정렬: 불일치 먼저
    assert len(rules["r1"]["evidence"]) == 5 and rules["r1"]["section_title"] == "제1조"
    assert result["packages"] == [{"project_id": "p1", "work_package_id": "w1", "work_package_name": "패키지1", "package_version": 3}]
    assert result["notice"].startswith("참고 점검입니다")


def test_daon2_never_receives_draft_text():
    daon2, model = three_rule_setup()
    run_rule_consistency([PKG1], SECTIONS, daon2, model)
    dumped = json.dumps([c[2] for c in daon2.calls], ensure_ascii=False)
    assert "입원하면" not in dumped and "서면 동의가 없으면" not in dumped and BODY not in dumped
    for _, tool, args in daon2.calls:
        if tool == "ruleset_evaluate":
            assert set(args) == {"ruleset_ids", "facts"}


def test_model_never_sees_daon2_verdict():
    daon2, model = three_rule_setup()
    run_rule_consistency([PKG1], SECTIONS, daon2, model)
    interp = [p for p in model.prompts if p.schema_name == "rule_interpretation"]
    assert interp and all("satisfied" not in p.user and "satisfied" not in p.system for p in interp)


def test_unapproved_rules_are_excluded():
    daon2, model = three_rule_setup()
    daon2.list_provenance = None
    result = run_rule_consistency([PKG1], SECTIONS, daon2, model)
    assert (result["status"], result["reason"]) == ("skipped", "승인 범위에 평가할 규칙이 없습니다")
    assert model.prompts == []

    daon2, model = three_rule_setup()
    daon2.catalog["w1"][1]["published"] = False
    assert "r2" not in by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))

    daon2, model = three_rule_setup()
    daon2.catalog["w1"][0]["no_provenance"] = True
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["reason"]) == ("undetermined", "승인 표지 없음")
    assert daon2.count("ruleset_evaluate") > 0  # 다른 규칙은 평가됨


def test_one_failed_evaluate_marks_only_that_rule():
    daon2, model = three_rule_setup()
    daon2.fail[("ruleset_evaluate", "r2")] = McpError("MCP_RATE_LIMITED")
    rules = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))
    assert (rules["r2"]["verdict"], rules["r2"]["reason"]) == ("undetermined", "호출 실패")
    assert rules["r1"]["verdict"] == "match"
    assert model.count("rule_interpretation") == 1  # r2는 해석 모델도 부르지 않음


def test_s0_not_satisfied_is_undetermined():
    daon2, model = three_rule_setup()
    daon2.verdict["r1"] = lambda facts: "needs_review"
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["reason"]) == ("undetermined", "규칙 판정 확인 필요")
    assert rule["scenarios"][0]["daon2"] == "needs_review"
    assert all("규칙r1" not in p.user for p in model.prompts if p.schema_name == "rule_interpretation")


def test_unsupported_or_unlabeled_condition():
    daon2, model = three_rule_setup()
    daon2.catalog["w1"][0]["formal"]["if"][0]["quantifier"] = "EXACTLY_ONE"
    daon2.labels = {}
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["reason"]) == ("undetermined", "조건 형식")

    daon2, model = three_rule_setup()
    daon2.labels = {}
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["reason"]) == ("undetermined", "조건 이름 없음")


def test_limits():
    """읽은 규칙 50개는 모두 대조한다. 뒤쪽 규칙을 「상한」으로 남기면 실제 위반이 가려진다(2026-12-25 실서버: 소멸시효 규칙)."""
    specs = [spec(f"r{i:02d}", ("c1", "c2", "c3")) for i in range(60)]
    daon2 = FakeDaon2({"w1": specs})
    model = FakeModel(map_all(), answers(("not_stated", "")))
    result = run_rule_consistency([PKG1], SECTIONS, daon2, model)
    assert daon2.count("ruleset_list") == 3 and len(result["rules"]) == 50
    assert daon2.count("ruleset_get") == 50 and daon2.count("ruleset_evaluate") == 200
    assert daon2.count("ontology_traverse") == 4  # 조건 3개 + 결과 대상 1개
    assert len(model.prompts) == 51 and model.count("rule_mapping") == 1
    assert not [r for r in result["rules"] if r.get("reason") == "상한"]
    assert result["summary"]["no_clause"] == 50


def test_call_limit_marks_the_rest_undetermined(monkeypatch):
    monkeypatch.setattr("daon2_user_api.authoring.rule_consistency.MAX_EVALUATE_CALLS", 8)
    daon2 = FakeDaon2({"w1": [spec(f"r{i}", ("c1", "c2", "c3")) for i in range(5)]})
    result = run_rule_consistency([PKG1], SECTIONS, daon2, FakeModel(map_all(), answers(("not_stated", ""))))
    capped = [r for r in result["rules"] if r.get("reason") == "상한"]
    assert daon2.count("ruleset_evaluate") == 8 and len(capped) == 3 and all(r["verdict"] == "undetermined" for r in capped)


def test_two_packages_keep_rules_apart_and_share_limits():
    daon2 = FakeDaon2({"w1": [spec("same")], "w2": [spec("same")]})
    model = FakeModel(map_all(), answers(("applies", Q_APPLY), ("not_applies", Q_DENY)))
    result = run_rule_consistency([PKG1, PKG2], SECTIONS, daon2, model)
    assert [r["work_package_name"] for r in result["rules"]] == ["패키지1", "패키지2"]
    assert {c[0] for c in daon2.calls} == {"w1", "w2"}
    assert model.count("rule_mapping") == 1 and model.count("rule_interpretation") == 2
    assert [p["work_package_id"] for p in result["packages"]] == ["w1", "w2"]

    many = FakeDaon2({"w1": [spec(f"a{i}") for i in range(30)], "w2": [spec(f"b{i}") for i in range(30)]})
    result = run_rule_consistency([PKG1, PKG2], SECTIONS, many, FakeModel(map_all(none={f"R{i}" for i in range(1, 51)}), answers()))
    assert len(result["rules"]) == 50 and many.count("ruleset_list") <= 5


def test_mapping_model_failure_skips_check():
    daon2, _ = three_rule_setup()
    result = run_rule_consistency([PKG1], SECTIONS, daon2, FakeModel(StudioError("PROVIDER_UNAVAILABLE", 503)))
    assert (result["status"], result["reason"]) == ("skipped", "규칙 찾기 실패")


def test_quote_mismatch_becomes_not_stated():
    daon2 = FakeDaon2({"w1": [spec("r1")]})
    model = FakeModel(map_all(), answers(("applies", "초안에 없는 문장입니다."), ("not_applies", Q_DENY)))
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    first = rule["scenarios"][0]
    assert (first["draft"], first["quote_mismatch"], first["quote"]) == ("not_stated", True, "")
    assert rule["verdict"] == "no_clause"  # S0 초안 답이 not_stated


def test_result_statement_by_action_type():
    labels = {"t1": "입원간병인사용급여금(요양병원 제외)", "t2": "계약 무효", "t3": "보험수익자 미지정 시 보험수익자",
              "t4": "주소·연락처 변경 통지 의무 이행 여부", "t5": "특약"}

    def one(kind, target, **parameters):
        return {"then": [{"action_type": kind, "target": target, "parameters": parameters}]}
    assert result_statement(one("EXCLUDE", "t1"), labels) == "「입원간병인사용급여금(요양병원 제외)」을(를) 지급·적용하지 않는다"
    assert result_statement(one("ASSERT", "t2"), labels) == "「계약 무효」이(가) 성립한다"
    assert result_statement(one("SET_VALUE", "t3", value="피보험자의 법정상속인"), labels) ==         "「보험수익자 미지정 시 보험수익자」은(는) 「피보험자의 법정상속인」이다"
    assert result_statement(one("SET_VALUE", "t3"), labels) == "「보험수익자 미지정 시 보험수익자」의 값이 정해진다"
    assert result_statement(one("REQUIRE", "t4"), labels) == "「주소·연락처 변경 통지 의무 이행 여부」이(가) 요구된다"
    assert result_statement(one("NOTIFY", "t5"), labels) == "「특약」에 NOTIFY 동작이 적용된다"
    both = {"then": [one("EXCLUDE", "t1")["then"][0], one("ASSERT", "t2")["then"][0]]}
    assert result_statement(both, labels) == "「입원간병인사용급여금(요양병원 제외)」을(를) 지급·적용하지 않는다 그리고 「계약 무효」이(가) 성립한다"
    assert result_statement({"then": []}, labels) == "" and result_statement(None, labels) == ""


def test_interpretation_prompt_v2_separates_result_from_rule_conditions():
    scenarios = build_scenarios([cond("A", "integer", "GREATER_THAN", 180)], [])
    result = "「입원간병인사용급여금(요양병원 제외)」을(를) 지급·적용하지 않는다"
    prompt = interpretation_prompt({"name": "간병인을 사용하지 않은 날 미지급", "purpose": "IF 간병인 미사용 THEN 제외", "result": result},
                                   {"key": "s1", "title": "제1조", "text": "본문"}, scenarios, {"A": "사용일수"})
    assert prompt.prompt_version == "authoring-rule-consistency-v4"
    assert "결과: " + result in prompt.user and "규칙 설명(참고용)" in prompt.user
    assert "숫자·조건은 판단에 쓰지 마세요" in prompt.user and "not_stated로 답하세요" in prompt.user
    assert "지급하지 않으면 applies" in prompt.user
    text = prompt.system + prompt.user
    for banned in ("satisfied", "결론 적용"):
        assert banned not in text


def test_result_reaches_interpretation_prompt():
    daon2 = FakeDaon2({"w1": [spec("r1")]})
    model = FakeModel(map_all(), answers(("applies", Q_APPLY), ("not_applies", Q_DENY)))
    run_rule_consistency([PKG1], SECTIONS, daon2, model)
    prompt = next(p for p in model.prompts if p.schema_name == "rule_interpretation")
    assert "결과: 「보험금」에 pay 동작이 적용된다" in prompt.user


def test_missing_result_target_label_is_undetermined():
    daon2, model = three_rule_setup()
    daon2.labels = {k: v for k, v in LABELS.items() if k != "claim"}
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["reason"]) == ("undetermined", "조건 이름 없음")
    assert model.count("rule_interpretation") == 0


def test_progress_is_called_per_rule_and_before_model_calls():
    daon2, model = three_rule_setup()
    notes = []
    run_rule_consistency([PKG1], SECTIONS, daon2, model, progress=notes.append)
    assert len(notes) >= 3 + model.count("rule_mapping") + model.count("rule_interpretation")
    assert any("1/3" in note for note in notes) and any("3/3" in note for note in notes)


def test_cancel_during_check_propagates():
    from daon2_user_api.studio_v2_generation import StudioCancelled

    daon2, _ = three_rule_setup()
    model = FakeModel(map_all(), StudioCancelled())
    with pytest.raises(StudioCancelled):
        run_rule_consistency([PKG1], SECTIONS, daon2, model)

    daon2, model = three_rule_setup()

    def cancel(note):
        if "2/3" in note:
            raise StudioCancelled()
    with pytest.raises(StudioCancelled):
        run_rule_consistency([PKG1], SECTIONS, daon2, model, progress=cancel)


def test_rule_row_keeps_real_evidence_shape():
    daon2, model = three_rule_setup()
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert rule["evidence"][0] == evidence_item(0) and rule["evidence"][1] == {"evidence_id": "e1", "resolved": False}


def test_rule_row_counts_unanswered_scenarios():
    daon2 = FakeDaon2({"w1": [spec("r1", ("c1", "c2"))]})
    model = FakeModel(map_all(), answers(("applies", Q_APPLY), ("not_stated", ""), ("not_applies", Q_DENY)))
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["unanswered"], rule["quote_mismatch"]) == ("match", 1, False)

    daon2, model = three_rule_setup()
    rules = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))
    assert rules["r1"]["unanswered"] == 0 and rules["r3"]["unanswered"] == 0


def test_quote_mismatch_mark_survives_no_clause():
    daon2 = FakeDaon2({"w1": [spec("r1")]})
    model = FakeModel(map_all(), answers(("applies", "초안에 없는 문장입니다."), ("not_applies", Q_DENY)))
    rule = by_id(run_rule_consistency([PKG1], SECTIONS, daon2, model))["r1"]
    assert (rule["verdict"], rule["quote_mismatch"], rule["section_title"]) == ("no_clause", True, "제1조")


class Flaky:
    """지정한 도구의 앞 n번 호출에서 오류를 내고 이후는 가짜 Daon2에 넘긴다."""

    def __init__(self, inner, tool, error, times=None):
        self.inner, self.tool, self.error, self.times, self.raised = inner, tool, error, times, 0

    def __call__(self, package, tool, arguments):
        if tool == self.tool and (self.times is None or self.raised < self.times):
            self.raised += 1
            raise self.error
        return self.inner(package, tool, arguments)


def test_limit_exceeded_waits_and_retries():
    base_daon2, base_model = three_rule_setup()
    expected = run_rule_consistency([PKG1], SECTIONS, base_daon2, base_model)

    daon2, model = three_rule_setup()
    flaky = Flaky(daon2, "ruleset_evaluate", McpError("LIMIT_EXCEEDED", retryable=True), times=2)
    sleeps, notes = [], []
    result = run_rule_consistency([PKG1], SECTIONS, flaky, model, progress=notes.append, sleep=sleeps.append)
    assert flaky.raised == 2 and sleeps == [5, 5]
    assert notes.count("Daon2 호출 한도 대기") == 2
    assert {r["ruleset_id"]: r["verdict"] for r in result["rules"]} == {r["ruleset_id"]: r["verdict"] for r in expected["rules"]}
    assert result["summary"] == expected["summary"]
    assert daon2.count("ruleset_evaluate") == base_daon2.count("ruleset_evaluate")  # 실패한 호출은 가짜까지 못 닿음


def test_all_listed_rules_survive_the_default_call_rate():
    """연결 기본 한도(분당 30회)에서 규칙 50개를 끝까지 대조한다(2026-12-25 실서버: 300초만 기다려 18개가 「호출 실패」)."""
    inner, clock, sent = FakeDaon2({"w1": [spec(f"r{i:02d}", ("c1", "c2", "c3")) for i in range(50)]}), [0.0], []

    def limited(package, tool, arguments):
        sent[:] = [at for at in sent if clock[0] - at < 60]
        if len(sent) >= 30:
            raise McpError("LIMIT_EXCEEDED", retryable=True)
        sent.append(clock[0])
        return inner(package, tool, arguments)
    result = run_rule_consistency([PKG1], SECTIONS, limited, FakeModel(map_all(), answers(("not_stated", ""))),
                                  sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    assert not [r for r in result["rules"] if r["verdict"] == "undetermined"]


def test_limit_exceeded_gives_up_after_budget():
    daon2, model = three_rule_setup()
    flaky = Flaky(daon2, "ruleset_evaluate", McpError("LIMIT_EXCEEDED", retryable=True))
    sleeps = []
    result = run_rule_consistency([PKG1], SECTIONS, flaky, model, sleep=sleeps.append)
    assert 0 < sum(sleeps) <= 900 and set(sleeps) == {5}
    rules = by_id(result)
    assert (rules["r1"]["verdict"], rules["r1"]["reason"]) == ("undetermined", "호출 실패")
    assert result["status"] == "done"


def test_other_mcp_errors_are_not_retried():
    daon2, model = three_rule_setup()
    flaky = Flaky(daon2, "ruleset_evaluate", McpError("NOT_FOUND"))
    sleeps = []
    result = run_rule_consistency([PKG1], SECTIONS, flaky, model, sleep=sleeps.append)
    assert sleeps == []
    assert by_id(result)["r1"]["verdict"] == "undetermined"


def test_cancel_during_throttle_wait_propagates():
    from daon2_user_api.studio_v2_generation import StudioCancelled

    daon2, model = three_rule_setup()
    flaky = Flaky(daon2, "ruleset_evaluate", McpError("LIMIT_EXCEEDED", retryable=True), times=1)

    def cancel(note):
        if note == "Daon2 호출 한도 대기":
            raise StudioCancelled()
    with pytest.raises(StudioCancelled):
        run_rule_consistency([PKG1], SECTIONS, flaky, model, progress=cancel, sleep=lambda s: None)


# ---- 대응 조항 찾기 정확도(제안서 실서버에서 5건 모두 놓침, 2026-12-01) ----
from pathlib import Path

from daon2_user_api.authoring.rule_consistency import CANDIDATE_FALLBACK_SCORE, candidate_sections

PROPOSAL = json.loads((Path(__file__).parent / "fixtures" / "rule_consistency_proposal.json").read_text(encoding="utf-8"))
P_RULES = {r["name"]: r for r in PROPOSAL["rules"]}
P_SECTIONS = PROPOSAL["sections"]
INTEGRITY, VOID, TAX, LARGE, SPEAKER = (
    "청렴계약_conditions_준수_의무", "입찰무효_규칙", "입찰참가자격_제한_조세포탈_규칙",
    "입찰참가자격_제한_대기업_규칙", "제안서발표_주체_제한_규칙")
UNDERSTANDING = {"understanding__u1", "understanding__u2", "understanding__u3"}


def rule_text(name):
    return P_RULES[name]["name"] + " " + P_RULES[name]["purpose"]


def test_parse_mapping_accepts_labelled_rule_keys():
    data = {"rows": [{"rule": "[R1] 청렴계약_conditions_준수_의무", "section": "s1"},
                     {"rule": "R2: 입찰무효_규칙", "section": "s2"},
                     {"rule": "[R3]", "section": "s1"},
                     {"rule": "R9", "section": "s1"},
                     {"rule": "R1", "section": "s2"}]}  # 같은 규칙 두 번째는 무시
    assert parse_mapping(data, ["R1", "R2", "R3", "R4"], ["s1", "s2"]) == {"R1": "s1", "R2": "s2", "R3": "s1", "R4": None}
    assert parse_mapping({"rows": [{"rule": "R12 이름", "section": "s1"}]}, ["R1", "R12"], ["s1"]) == {"R1": None, "R12": "s1"}


def test_candidate_sections_on_real_proposal_fixture():
    speaker = candidate_sections(rule_text(SPEAKER), P_SECTIONS)
    by_key = {s["key"]: s for s in P_SECTIONS}
    assert len(speaker) == 2 and speaker[0][1] >= speaker[1][1] > 0
    assert "발표" in by_key[speaker[0][0]]["text"] and speaker[0][1] >= CANDIDATE_FALLBACK_SCORE
    tax = candidate_sections(rule_text(TAX), P_SECTIONS)
    assert tax and tax[0][1] < CANDIDATE_FALLBACK_SCORE
    for name in (LARGE, VOID, INTEGRITY):
        top = candidate_sections(rule_text(name), P_SECTIONS)[0]
        assert top[0] in UNDERSTANDING and top[1] >= CANDIDATE_FALLBACK_SCORE
    # 흔한 낱말만 겹치면 후보가 아니다(불용어 2-gram 제외)
    assert candidate_sections("규칙 한다 있다 경우 의무", [{"key": "s1", "text": "규칙에 따라 한다. 있다. 경우. 의무"}]) == []
    assert candidate_sections("청렴", [{"key": "s1", "text": "무관한 본문"}]) == []


def test_mapping_prompt_v4_lists_candidates_and_same_topic_rule():
    listing = [{"key": f"R{i + 1}", "name": r["name"], "purpose": r["purpose"]} for i, r in enumerate(PROPOSAL["rules"])]
    prompt = mapping_prompt(listing, P_SECTIONS, document_label="RFP 대응 제안서")
    assert prompt.prompt_version == "authoring-rule-consistency-v4"
    assert "다르거나 반대되더라도" in prompt.user and "RFP 대응 제안서 초안" in prompt.user
    lines = {line[1:line.index("]")]: line for line in prompt.user.split("\n") if line.startswith("[R")}
    speaker = candidate_sections(rule_text(SPEAKER), P_SECTIONS)
    assert lines["R5"].endswith(f"(후보: {speaker[0][0]}, {speaker[1][0]})")
    assert all("(후보: " in line for line in lines.values())
    no_candidate = mapping_prompt([{"key": "R1", "name": "가나", "purpose": ""}], [{"key": "s1", "title": "t", "text": "다라"}])
    assert "(후보:" not in no_candidate.user


def test_fallback_assigns_rule_when_model_says_none():
    specs = [spec(f"p{i}", name=r["name"], purpose=r["purpose"]) for i, r in enumerate(PROPOSAL["rules"])]
    daon2 = FakeDaon2({"w1": specs})
    sections = [{"key": s["key"], "title": s["title"], "paragraphs": [{"text": s["text"]}]} for s in P_SECTIONS]
    model = FakeModel(map_all(none={f"R{i}" for i in range(1, 6)}), answers(("not_stated", ""), ("not_stated", "")))
    result = run_rule_consistency([PKG1], sections, daon2, model, document_label="RFP 대응 제안서")
    rows = {r["name"]: r for r in result["rules"]}
    for name in (SPEAKER, LARGE, VOID, INTEGRITY):
        assert rows[name]["section_key"] is not None, name
    assert rows[SPEAKER]["section_key"] == candidate_sections(rule_text(SPEAKER), P_SECTIONS)[0][0]
    assert (rows[TAX]["verdict"], rows[TAX]["section_key"]) == ("no_clause", None)
    assert model.count("rule_interpretation") == 4 and daon2.count("ruleset_get") == 4

    # 모델이 버려진 답(모르는 섹션 key)을 줘도 같은 보완
    daon2 = FakeDaon2({"w1": specs})
    model = FakeModel(map_all(section="nope"), answers(("not_stated", ""), ("not_stated", "")))
    run_rule_consistency([PKG1], sections, daon2, model)
    assert model.count("rule_interpretation") == 4


def lost_setup(lost):
    """대응 조항이 없는 규칙만 있는 점검. lost면 근거를 만든 문서의 승인이 취소된 상태다."""
    row = {"document_id": "d", "resolved": False, "source_approved": False} if lost else {"document_id": "d", "resolved": True}
    daon2 = FakeDaon2({"wp-a": [{**spec(f"r{i}"), "evidence": [row]} for i in range(1, 4)]})
    model = FakeModel(mapping=map_all(none=("R1", "R2", "R3")))
    return daon2, run_rule_consistency([{"work_package_id": "wp-a", "work_package_name": "A"}], SECTIONS, daon2, model)


def test_rule_that_lost_approval_is_not_reported_as_a_missing_clause():
    daon2, result = lost_setup(True)
    assert result["summary"] == {"match": 0, "mismatch": 0, "no_clause": 0, "undetermined": 3}
    assert {row["reason"] for row in result["rules"]} == {"승인이 취소된 문서의 규칙"}
    assert daon2.count("ruleset_get") == 1  # 지식 판본마다 하나만 읽는다
    daon2, result = lost_setup(False)
    assert result["summary"]["no_clause"] == 3 and daon2.count("ruleset_get") == 1


LOST = [{"document_id": "d", "resolved": False, "source_approved": False}]
UNKNOWN = [{"evidence_id": "e", "resolved": False}]
WP = {"work_package_id": "wp-a", "work_package_name": "A"}


@pytest.mark.parametrize("split", [{"package_id": "k2"}, {"package_version": 4}])
def test_lost_approval_is_told_apart_by_knowledge_edition(split):
    from daon2_user_api.authoring.rule_consistency import published_rules
    daon2 = FakeDaon2({"wp-a": [{**spec("r1"), "evidence": LOST}, {**spec("r2"), **split}]})
    result = run_rule_consistency([WP], SECTIONS, daon2, FakeModel(mapping=map_all(none=("R1", "R2"))))
    assert {row["ruleset_id"]: row["verdict"] for row in result["rules"]} == {"r1": "undetermined", "r2": "no_clause"}
    assert [rule["ruleset_id"] for rule in published_rules([WP], daon2)[0]] == ["r2"]


@pytest.mark.parametrize("unreadable", [False, True])
def test_rule_without_located_evidence_does_not_settle_the_edition(unreadable):
    """실제 점검처럼 within_scope를 거친다. 범위를 읽지 못한 문서가 함께 있어도 같다."""
    from daon2_user_api.document_coverage import DocumentScope, within_scope
    scope = DocumentScope()
    scope.supported = True
    if unreadable:
        scope.refuse("다른 문서.pdf", "other")
    daon2 = FakeDaon2({"wp-a": [{**spec("r1"), "evidence": UNKNOWN}, {**spec("r2"), "evidence": LOST}]})
    call = lambda package, tool, arguments: within_scope(scope, daon2(package, tool, arguments)) if tool == "ruleset_get" else daon2(package, tool, arguments)
    result = run_rule_consistency([WP], SECTIONS, call, FakeModel(mapping=map_all(none=("R1", "R2"))))
    assert {row["reason"] for row in result["rules"]} == {"승인이 취소된 문서의 규칙"} and daon2.count("ruleset_get") == 2
    result = run_rule_consistency([WP], SECTIONS, call, FakeModel(mapping=map_all(none=("R1",))))  # r2는 대응 섹션이 있다
    assert by_id(result)["r2"]["reason"] == "승인이 취소된 문서의 규칙" and result["summary"]["undetermined"] == 2


@pytest.mark.parametrize(("interpretation", "before"), [(answers(("applies", Q_APPLY), ("not_applies", Q_DENY)), "match"),
                                                        (answers(("not_stated", ""), ("not_stated", "")), "no_clause"),
                                                        (McpError("LIMIT_EXCEEDED"), "undetermined")])
def test_rule_with_a_section_is_not_judged_when_its_edition_lost_approval(interpretation, before):
    """근거 위치를 모르는 규칙은 스스로 취소를 알려 주지 않는다. 같은 판본의 다른 규칙이 알려 준다."""
    def check(*rules):
        return by_id(run_rule_consistency([WP], SECTIONS, FakeDaon2({"wp-a": list(rules)}), FakeModel(map_all(none=("R2",)), interpretation)))["r1"]

    first = {**spec("r1"), "evidence": UNKNOWN}
    assert check(first)["verdict"] == before
    row = check(first, {**spec("r2"), "evidence": LOST})
    assert (row["verdict"], row.get("reason"), row["scenarios"], row["evidence"]) == ("undetermined", "승인이 취소된 문서의 규칙", [], []) and row["section_key"]


def test_edition_check_reads_few_rules_and_tells_unknown_from_unread():
    from daon2_user_api.authoring.rule_consistency import published_rules
    daon2 = FakeDaon2({"wp-a": [{**spec(f"r{i}"), "evidence": UNKNOWN} for i in range(6)]})
    rules, incomplete = published_rules([WP], daon2)
    beats = []
    published_rules([WP], FakeDaon2({"wp-a": [{**spec(f"r{i}"), "package_version": i} for i in range(6)]}), beats.append)
    assert beats.count("승인 규칙 확인") == 6  # 읽을 때마다 작업을 살려 둔다
    assert (len(rules), incomplete, daon2.count("ruleset_get")) == (6, False, 3)  # 모두 읽었지만 알려 주는 것이 없다
    daon2 = FakeDaon2({"wp-a": [{**spec("r1"), "evidence": UNKNOWN}, {**spec("r2"), "evidence": LOST}]})
    daon2.fail[("ruleset_get", "r2")] = McpError("LIMIT_EXCEEDED", status=429)
    rules, incomplete = published_rules([WP], daon2)
    assert (len(rules), incomplete) == (2, True)


def test_plan_list_says_when_it_was_not_fully_read():
    from daon2_user_api.authoring.rule_consistency import MAX_RULES_LISTED, published_rules
    daon2 = FakeDaon2({"wp-a": [spec("r1")]})
    daon2.fail[("ruleset_get", "r1")] = McpError("LIMIT_EXCEEDED", status=429)
    rules, incomplete = published_rules([WP], daon2)
    assert (len(rules), incomplete) == (1, True)  # 승인 여부를 읽지 못했다
    many = [{**spec(f"r{i}"), **({"evidence": LOST, "package_version": 2} if i else {})} for i in range(MAX_RULES_LISTED + 5)]
    assert (lambda found: (len(found[0]), found[1]))(published_rules([WP], FakeDaon2({"wp-a": many}))) == (1, True)


def test_unreadable_rule_keeps_the_missing_clause_result():
    daon2 = FakeDaon2({"wp-a": [spec("r1")]})
    daon2.fail[("ruleset_get", "r1")] = McpError("UPSTREAM", status=502)
    result = run_rule_consistency([{"work_package_id": "wp-a", "work_package_name": "A"}], SECTIONS, daon2, FakeModel(mapping=map_all(none=("R1",))))
    assert result["summary"]["no_clause"] == 1


def test_published_rules_leave_out_rules_that_lost_approval():
    from daon2_user_api.authoring.rule_consistency import published_rules
    lost = [{"document_id": "d", "resolved": False, "source_approved": False}]
    daon2 = FakeDaon2({"wp-a": [{**spec("r1"), "evidence": lost}, {**spec("r2"), "evidence": lost}], "wp-b": [spec("r3")]})
    rules, incomplete = published_rules([{"work_package_id": "wp-a"}, {"work_package_id": "wp-b"}], daon2)
    assert ([rule["ruleset_id"] for rule in rules], incomplete) == (["r3"], False)
