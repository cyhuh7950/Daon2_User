# WO-N10 약관 초안 승인 규칙 사례 대조 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 약관 초안 작성이 끝날 때, 실제 Daon2 활성 보험 패키지의 고정 규칙으로 사례를 만들어 Daon2 판정과 초안 해석을 비교한 "승인 규칙 사례 대조" 점검을 만든다.

**Architecture:** 판정 로직(사례 만들기·판정 합치기·인용 검사·모델 입력/출력 해석·흐름)은 새 순수 모듈 `authoring/rule_consistency.py`에 둔다. 모델 호출과 Daon2 호출은 함수로 주입한다. Daon2 호출은 기존 `NotebookKnowledgeEvidence`에 범위 고정 호출 메서드를 하나 더해 쓴다. 작성 파이프라인의 `ruleset()`이 약관 + 실제 연결일 때 이 흐름을 부르고, 점검 탭·DOCX·설명서가 결과를 보인다.

**Tech Stack:** Python 3.12(FastAPI 서비스 코드, unittest), React(packages/ui), Node test runner

**Spec:** `docs/work_orders/WO-N10-terms-ruleset-check.md`

## Global Constraints

- 점검 id `terms_rule_consistency`, 제목 `승인 규칙 사례 대조`
- 안내 문구(그대로): `참고 점검입니다. 규칙 판정은 Daon2 승인 규칙의 시뮬레이션이고, 초안 해석은 모델이 읽은 결과입니다. 최종 판단은 담당자가 합니다.`
- 상한(점검 1회 전체 합계): 규칙 목록 50건·목록 호출 5회, 대응 규칙 12건(`ruleset_get` 12회), `ontology_traverse` 48회, 규칙당 사례 4개, `ruleset_evaluate` 48회, 모델 호출 13회
- 섹션 미리보기 600자, 해석용 섹션 본문 6,000자, 인용 200자
- 문자열 불충족 표지값 `__daon2_user_other__`
- 승인 표지: 응답 `provenance == "EXPERT_APPROVED"`, 규칙 `published is True`. 아니면 쓰지 않는다
- Daon2에는 규칙 id와 사례 값만 보낸다(초안 본문 금지). 모델 해석 입력에는 Daon2 판정을 넣지 않는다
- 점검 실패는 작성 완료를 막지 않는다(`status: "skipped"` 또는 규칙별 판정 불가)
- 가상 연결 경로, 계약서·제안서 템플릿의 점검 결과는 바꾸지 않는다
- Daon2·Daon2-RAG 코드와 데이터는 바꾸지 않는다
- 화면: 칸 안 스크롤, 페이지 전체 스크롤 없음

## Review Focus

1. 승인 표지가 섞인 목록(일부 규칙 `published: false`, 응답 provenance 없음) → 그 규칙은 평가·표시하지 않음 (Task 2 `test_unapproved_rules_are_excluded`)
2. 모델이 없는 섹션 key, 목록에 없는 규칙 id, 같은 규칙 중복을 돌려줌 → 없음/무시로 처리, 오류 없음 (Task 1 `test_parse_mapping_ignores_unknown_and_duplicates`)
3. 인용이 줄바꿈·공백만 다르면 인정, 다른 섹션에만 있는 문장이면 불인정 (Task 1 `test_verify_quote_*`)
4. 평가 호출 하나가 실패 → 그 규칙만 판정 불가, 다른 규칙 결과와 문서 완료는 유지 (Task 2 `test_one_failed_evaluate_marks_only_that_rule`)
5. 승인 범위에 업무 패키지 둘, 같은 ruleset_id가 양쪽에 있음 → 패키지별로 구분, 상한은 합계로 셈 (Task 2 `test_two_packages_keep_rules_apart_and_share_limits`)

---

### Task 1: 판정 로직 모듈(사례·판정·인용·모델 입출력)

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/rule_consistency.py`
- Test: `services/api/tests/test_rule_consistency.py`

**Interfaces:**
- Produces:
  - 상수: `CHECK_ID = "terms_rule_consistency"`, `CHECK_TITLE = "승인 규칙 사례 대조"`, `NOTICE`(위 문구), `OTHER_VALUE = "__daon2_user_other__"`, `MAX_RULES_LISTED=50`, `MAX_LIST_CALLS=5`, `MAX_MATCHED_RULES=12`, `MAX_TRAVERSE_CALLS=48`, `MAX_SCENARIOS=4`, `MAX_EVALUATE_CALLS=48`, `MAX_MODEL_CALLS=13`, `SECTION_PREVIEW_CHARS=600`, `SECTION_BODY_CHARS=6000`, `QUOTE_CHARS=200`
  - `class UnsupportedCondition(ValueError)`
  - `@dataclass(frozen=True) class Fact: subject: str; value: Any; negated_of: str | None = None` (`negated_of`는 문자열 표지값일 때 원래 값 "a")
  - `@dataclass(frozen=True) class Scenario: name: str; facts: tuple[Fact, ...]` (name: `S0`, `S1`.., `E1`..)
  - `condition_values(condition: Mapping[str, Any]) -> tuple[Fact, Fact]` → (충족, 불충족). 설계서 5.2 표. 표 밖이면 `UnsupportedCondition`
  - `build_scenarios(conditions: Sequence[Mapping], exceptions: Sequence[Sequence[Mapping]]) -> list[Scenario]`
  - `combine_verdict(daon2: Sequence[str], draft: Sequence[str]) -> str` — 사례 순서 정렬된 두 목록. daon2 ∈ {applies, not_applies, needs_review}, draft ∈ {applies, not_applies, not_stated}. 반환 ∈ {match, mismatch, no_clause, undetermined}
  - `verify_quote(quote: str, body: str) -> bool`
  - `mapping_prompt(rules: Sequence[Mapping], sections: Sequence[Mapping]) -> StudioPrompt`; `parse_mapping(data: Any, rule_keys: Sequence[str], section_keys: Sequence[str]) -> dict[str, str | None]`
  - `interpretation_prompt(rule: Mapping, section: Mapping, scenarios: Sequence[Scenario], labels: Mapping[str, str]) -> StudioPrompt`; `parse_interpretation(data: Any, count: int) -> list[dict]` (각 항목 `{"draft": ..., "quote": str}`)
  - `fact_text(fact: Fact) -> str` (True→`예`, False→`아니오`, 표지값→`{negated_of}가 아님`, 그 밖 `str(value)`)

- [ ] **Step 1: 실패하는 시험 작성** — `test_rule_consistency.py`에 다음 시험을 쓴다(값은 그대로).
  - `test_condition_values_follow_design_table`: 설계서 5.2 표의 10행을 각각 단언. 예: `{"datatype":"integer","operator":"GREATER_THAN","value":180}` → 충족 `181`, 불충족 `180`; `{"datatype":"decimal","operator":"LESS_THAN","value":10.0}` → `9.9`, `10.0`; `{"datatype":"string","operator":"EQUALS","value":"배우자형"}` → `"배우자형"`, `Fact(subject, OTHER_VALUE, negated_of="배우자형")`
  - `test_unsupported_conditions_raise`: quantifier `ANY`, `reference` 값 있음, `temporal_window` 있음, datatype `date`, operator `IN` 각각 `UnsupportedCondition`
  - `test_build_scenarios_flips_one_condition_each`: 조건 둘(A boolean EQUALS false, B boolean EQUALS true) → `S0`={A:False,B:True}, `S1`={A:True,B:True}, `S2`={A:False,B:False}
  - `test_exceptions_add_triggered_cases_and_stay_off_elsewhere`: 조건 하나 + 예외 하나(E boolean EQUALS true) → S0·S1의 E=False, `E1`은 조건 충족 + E=True
  - `test_scenarios_capped_at_four`: 조건 3 + 예외 2 → 이름 순서 `["S0","S1","S2","S3"]`
  - `test_combine_verdict`: `(["applies"],["not_stated"])`→`no_clause`; `(["applies","not_applies"],["applies","applies"])`→`mismatch`; `(["applies","not_applies"],["applies","not_stated"])`→`match`; `(["applies","needs_review"],["applies","applies"])`→`undetermined`; `(["not_applies"],["not_applies"])`→`undetermined`(S0이 applies가 아님)
  - `test_verify_quote_accepts_whitespace_differences`: body `"제5조 수익자\n지정이 없으면  법정상속인"`, quote `"수익자 지정이 없으면 법정상속인"` → True
  - `test_verify_quote_rejects_text_not_in_body`: 다른 문장, 빈 문자열, 201자 이상 → False
  - `test_parse_mapping_ignores_unknown_and_duplicates`: data `{"rows":[{"rule":"r1","section":"s9"},{"rule":"r1","section":"s1"},{"rule":"zz","section":"s1"},{"rule":"r2","section":"s1"}]}`, rules `["r1","r2","r3"]`, sections `["s1"]` → `{"r1": None, "r2": "s1", "r3": None}` (첫 항목만 인정)
  - `test_interpretation_prompt_has_no_daon2_verdict_and_parse_pads`: 프롬프트 문자열에 `satisfied`·`not_satisfied`·`결론 적용`이 없음; 사례 문장에 라벨과 `fact_text` 값이 들어감; `parse_interpretation({"rows":[{"index":0,"answer":"applies","quote":"q"}]}, 2)` → `[{"draft":"applies","quote":"q"},{"draft":"not_stated","quote":""}]`; 모르는 answer는 `not_stated`

- [ ] **Step 2: 실패 확인** — Run: `cd services/api && PYTHONPATH="src;tests" .venv/Scripts/python -m pytest -q -p no:cacheprovider tests/test_rule_consistency.py` / Expected: import 오류로 FAIL

- [ ] **Step 3: 구현** — 위 시그니처대로. `build_scenarios`: S0(모든 조건 충족·모든 예외 대상은 불충족값) → 조건마다 하나 뒤집기 → 예외마다 그 예외 조건 모두 충족값, 4개에서 자름. 같은 subject가 겹치면 뒤에 정한 값이 이긴다. `verify_quote`: 공백류를 한 칸으로 줄인 뒤 부분 문자열, 길이 1~200. 프롬프트는 기존 `StudioPrompt`(law_crosscheck와 같은 형식, JSON 스키마·`prompt_version="authoring-rule-consistency-v1"`, schema_name `rule_mapping`/`rule_interpretation`). 구간 안 지시문은 따르지 않는다는 시스템 문구를 넣는다.

- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: PASS

- [ ] **Step 5: 커밋** — `git add services/api/src/daon2_user_api/authoring/rule_consistency.py services/api/tests/test_rule_consistency.py && git commit -m "WO-N10 작업 1: 사례 대조 판정 로직"`

### Task 2: 대조 흐름과 Daon2 범위 호출

**Files:**
- Modify: `services/api/src/daon2_user_api/question_external_evidence.py` (`NotebookKnowledgeEvidence`에 메서드 추가)
- Modify: `services/api/src/daon2_user_api/authoring/rule_consistency.py` (흐름 함수 추가)
- Test: `services/api/tests/test_rule_consistency.py`, `services/api/tests/test_question_external_evidence.py`(`daon2_call` 시험)

**Interfaces:**
- Consumes: Task 1 전부
- Produces:
  - `NotebookKnowledgeEvidence.daon2_call(target: EvidenceTarget, package: Mapping[str, str], tool: str, arguments: Mapping[str, Any]) -> Mapping[str, Any]` — 인자에 `{"scope": {tenant_id, project_id, work_package_id}}`를 붙여 `target.daon2_connector_id`로 호출. `tenant_id`나 연결이 없거나 `is_error`·Mapping 아님 → `ExternalEvidenceError`. `McpError`는 그대로 올린다
  - `run_rule_consistency(packages: Sequence[Mapping[str, str]], sections: Sequence[Mapping[str, Any]], daon2: Callable[[Mapping[str, str], str, Mapping[str, Any]], Mapping[str, Any]], generate: Callable[[StudioPrompt], Mapping[str, Any]]) -> dict[str, Any]` — 설계서 5.1 단계 1~7, 반환은 5.4 형식. `sections` 항목은 `{"key","title","paragraphs":[{"text":...}]}`. 실패로 잡을 예외: `McpError`, `ExternalEvidenceError`, `ConnectorError`, `StudioError`, `ValueError`, `KeyError`, `TypeError`

- [ ] **Step 1: 실패하는 시험 작성** — 가짜 `daon2`(도구별 응답 사전·호출 기록)와 가짜 `generate`(schema_name별 응답·프롬프트 기록)로 다음을 쓴다. 규칙 응답 모양은 Daon2 `daon2_mcp_ruleset_tools.py`의 `list_rulesets`·`get_ruleset`·`evaluate` 반환과 같게 만든다(`formal.if`/`then`/`unless`, `results[].result ∈ satisfied|not_satisfied|needs_review`).
  - `test_end_to_end_three_verdicts`: 규칙 3개(r1 일치, r2 불일치, r3 대응 없음) → `summary == {"match":1,"mismatch":1,"no_clause":1,"undetermined":0}`, r2의 불일치 사례에 `daon2:"not_applies"`, `draft:"applies"`, 인용이 섹션 본문에 있음
  - `test_daon2_never_receives_draft_text`: 모든 `daon2` 호출 인자를 JSON으로 바꿔도 섹션 본문 문장이 없음. `ruleset_evaluate` 인자 키는 `{"ruleset_ids","facts"}`만
  - `test_model_never_sees_daon2_verdict`: 해석 프롬프트 문자열에 `satisfied`가 없음
  - `test_unapproved_rules_are_excluded`: 목록 provenance 없음 → 규칙 0, `status:"skipped"`, reason `승인 범위에 평가할 규칙이 없습니다`; 목록 일부 `published:false` → 그 규칙은 결과에 없음; `ruleset_get` provenance 없음 → 그 규칙 `undetermined`, reason `승인 표지 없음`
  - `test_one_failed_evaluate_marks_only_that_rule`: r2 평가에서 `McpError` → r2 `undetermined`(reason `호출 실패`), r1 결과 유지
  - `test_s0_not_satisfied_is_undetermined`: S0 평가가 `needs_review` → reason `규칙 판정 확인 필요`, 해석 모델 호출 없음
  - `test_unsupported_or_unlabeled_condition`: 조건 quantifier `ANY` → reason `조건 형식`; `ontology_traverse`가 라벨을 못 찾음 → reason `조건 이름 없음`
  - `test_limits`: 목록 60건(쪽 넘김 3회) → 50건까지만, 대응 규칙 15건 → 평가 12건 + 3건 reason `상한`; 모델 호출 수 ≤ 13, `ruleset_evaluate` ≤ 48, `ontology_traverse` ≤ 48(같은 subject는 한 번)
  - `test_two_packages_keep_rules_apart_and_share_limits`: 두 패키지에 같은 ruleset_id → 결과 2행, 각 행 `work_package_name`이 다름, 상한은 합계
  - `test_mapping_model_failure_skips_check`: 대응 조항 찾기 `generate`가 `StudioError` → `status:"skipped"`, reason `규칙 찾기 실패`
  - `test_quote_mismatch_becomes_not_stated`: 모델 인용이 본문에 없음 → 그 사례 `draft:"not_stated"`, `quote_mismatch: True`
  - `test_daon2_call_adds_scope_and_rejects_errors`(`test_question_external_evidence.py`): 가짜 연결로 인자에 scope가 붙는지, `is_error` 응답은 `ExternalEvidenceError`인지

- [ ] **Step 2: 실패 확인** — `pytest ... tests/test_rule_consistency.py` / Expected: `run_rule_consistency`·`daon2_call` 없음으로 FAIL

- [ ] **Step 3: 구현** — 흐름은 설계서 5.1 순서. 규칙 키는 `f"{work_package_id}:{ruleset_id}"`. 대응 조항 찾기 모델 입력의 규칙 id는 이 키 대신 `R1..Rn` 별칭을 쓰고 되돌린다. 결론 문장 = `name` + `purpose` + then 동작의 `action_type`·`parameters.value`(있으면). 정렬: mismatch → undetermined → match → no_clause. 규칙별 `evidence`는 `ruleset_get`의 `evidence` 앞 5개. `packages` 결과에는 규칙을 하나라도 읽은 패키지만 넣는다.

- [ ] **Step 4: 통과 확인** — 같은 명령 + `pytest ... tests/test_question_external_evidence.py` / Expected: PASS

- [ ] **Step 5: 커밋** — `git commit -m "WO-N10 작업 2: 사례 대조 흐름과 Daon2 범위 호출"`

### Task 3: 작성 파이프라인 연결

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py:1044-1060` (`ruleset()`), 새 메서드 `_terms_rule_consistency`
- Test: `services/api/tests/test_authoring_templates.py` (`TermsTests`)

**Interfaces:**
- Consumes: `run_rule_consistency`, `NotebookKnowledgeEvidence.daon2_call`, `prepare`
- Produces: `AuthoringPipeline._terms_rule_consistency(self, ctx: GenerationContext, sections: Sequence[Mapping[str, Any]]) -> dict[str, Any]`

- [ ] **Step 1: 실패하는 시험 작성** — `TermsTests`에서:
  - `test_live_ruleset_does_not_receive_unmapped_virtual_draft`를 고친다: 약관 + 실제 연결 + `_evidence.prepare`가 None → `{"id":"terms_rule_consistency","status":"skipped","reason":"노트북에서 사용할 수 있는 승인 지식 범위가 없습니다"}`, 연결 호출 0
  - `test_live_terms_rule_consistency_runs_with_scope`: `_evidence`를 `prepare`(EvidenceTarget, daon2_connector_id 있음)와 `daon2_call`(가짜)을 가진 객체로 바꾸고 `ruleset()` 결과 `id == "terms_rule_consistency"`, `status == "done"`
  - `test_live_contract_still_skips_with_old_reason`: `contract_draft` + 실제 연결 → 기존 문구 `실제 Daon2의 게시 RuleSet과 작성 항목이 연결되지 않았습니다` 그대로
  - `test_rule_consistency_error_does_not_fail_generation`: `daon2_call`이 매번 `ExternalEvidenceError` → 생성 결과 completed, 점검 `skipped`
  - 기존 `test_generated_terms_carry_change_marks_deletions_and_rule_check`(가상 연결, `terms_required_clauses` 7건)는 그대로 통과해야 함

- [ ] **Step 2: 실패 확인** — `pytest ... tests/test_authoring_templates.py` / Expected: 새 시험 FAIL

- [ ] **Step 3: 구현** — `ruleset()`의 실제 연결 분기에서 `template.style == "terms"`이면 `self._terms_rule_consistency(ctx, sections)`를 돌려준다. 이 메서드는 `_approved_terms`와 같은 방식으로 범위를 얻는다(`prepare` None → 위 문구, `daon2_connector_id` None → `connector_not_registered`). `generate`는 `lambda p: self._llm.generate(ctx.context, p).data`, `daon2`는 `lambda pkg, tool, args: self._evidence.daon2_call(target, pkg, tool, args)`. 섹션 본문은 `paragraphs[].text`를 줄바꿈으로 잇는다. 두 점검 위치(`_finish_units`, `generate`)는 이미 `ruleset()`을 부르므로 그대로 둔다.

- [ ] **Step 4: 통과 확인** — `pytest ... tests/test_authoring_templates.py tests/test_authoring.py tests/test_rule_consistency.py` / Expected: PASS

- [ ] **Step 5: 커밋** — `git commit -m "WO-N10 작업 3: 약관 실제 연결에서 사례 대조 실행"`

### Task 4: 점검 탭·DOCX·설명서

**Files:**
- Modify: `packages/ui/src/authoring-wizard.jsx:210-216` (점검 탭 분기)
- Modify: `packages/ui/src/authoring-messages.ko.js` (문구)
- Modify: `services/api/src/daon2_user_api/authoring/export.py:73-96` (점검 결과 분기)
- Modify: `apps/web/public/manual/daon-user-manual.md`, `docs/manual/daon-user-manual/index.md` (2-7 문서 작성 절, 보험 약관 초안 문단 뒤)
- Test: `scripts/tests/authoring-wizard-react.test.mjs`, `services/api/tests/test_authoring_templates.py`(기존 작성 DOCX 시험과 같은 파일), `scripts/tests/manual-content.test.mjs`

**Interfaces:**
- Consumes: 5.4 결과 형식(`summary`, `rules[].verdict/reason/section_title/scenarios[]/evidence`, `notice`)
- Produces: 화면 문구 키 `authoring.check.rule_consistency`(요약: `일치 {match} · 불일치 {mismatch} · 대응 조항 없음 {no_clause} · 판정 불가 {undetermined}`), `authoring.rule_verdict.match|mismatch|no_clause|undetermined`(`일치`/`불일치`/`대응 조항 없음`/`판정 불가`), `authoring.rule_case.applies|not_applies|needs_review|not_stated`(`결론 적용`/`결론 미적용`/`확인 필요`/`초안에 없음`)

- [ ] **Step 1: 실패하는 시험 작성**
  - React: `rule consistency check lists mismatches first with cases and quote` — 점검 `{id:"terms_rule_consistency", status:"done", notice, summary:{match:1,mismatch:1,no_clause:1,undetermined:0}, rules:[...]}`를 넘겨 요약 문구, 안내 문구, 첫 행이 불일치 규칙, 행을 펼치면 사례 표(조건 값·Daon2·초안·인용)와 근거, 대응 조항 없음은 이름만 보임. 목록 칸에 `overflow: auto`(칸 안 스크롤)
  - DOCX: `test_docx_rule_consistency_section` — 요약 한 줄, 불일치·판정 불가 표 머리 `["규칙","사례","Daon2","초안","인용"]`, 일치·대응 조항 없음 이름 목록, 안내 문구
  - 설명서: `manual-content.test.mjs`에 두 설명서 모두 `승인 규칙 사례 대조` 문단이 있는지

- [ ] **Step 2: 실패 확인** — `node --test scripts/tests/authoring-wizard-react.test.mjs scripts/tests/manual-content.test.mjs`와 export pytest / Expected: FAIL

- [ ] **Step 3: 구현** — 화면은 기존 `c.results` 분기보다 앞에 `c.id === "terms_rule_consistency"` 분기를 둔다(설계서 5.5 순서·내용). 펼침은 `<details>`. DOCX는 기존 `check.get("results")` 분기보다 앞. 설명서 문단: 실제 Daon2 연결과 노트북 승인 지식 범위가 있으면 약관 초안 완료 후 점검 탭에 **승인 규칙 사례 대조**가 보이고, 네 판정의 뜻, 안내 문구, Daon2에는 사례 값만 보낸다는 점을 쓴다.

- [ ] **Step 4: 통과 확인** — 같은 명령 / Expected: PASS

- [ ] **Step 5: 커밋** — `git commit -m "WO-N10 작업 4: 사례 대조 점검 표시·DOCX·설명서"`

### Task 5: 전체 시험·ysna 실서버 1차·기록

**Files:**
- 합성 시험 자료(커밋하지 않음): 스크래치 폴더의 합성 상해·질병 특약 약관 DOCX 또는 TXT
- Modify: `WORK_STATUS.md`, `docs/daon2_user_development_plan.md`(F5-04·F6-13 진행 표기), `docs/work_orders/WO-N10-terms-ruleset-check.md`(§10 구현 기록 추가)

- [ ] **Step 1: 전체 시험** — API: `cd services/api && PYTHONPATH="src;tests" .venv/Scripts/python -m pytest -q -p no:cacheprovider tests -rf` / Expected: 알려진 실패 9건(notification_dispatch_runtime 1, recovery_postgres 2, tts_audio 6)만. Node: `node --test scripts/tests/*.test.mjs` / Expected: 기준선 목록 대비 새 실패 0(흔들리는 시험은 단독 재실행으로 확인)

- [ ] **Step 2: 병합·배포** — PR Broker로 병합 뒤 ysna에서 `bash deploy/daon2-user/ysna-deploy.sh api`, `... web`, `... studio-v2-worker`를 하나씩. 각각 healthy·API live/ready 200 확인

- [ ] **Step 3: 합성 약관 준비** — 실제 개인정보 없는 합성 상해·질병 특약 약관에 다음 조항을 넣는다: 보험수익자 미지정 시 법정상속인, 주소·연락처 변경 시 지체 없이 통지, 타인의 사망을 지급사유로 하는 계약에서 피보험자 서면 동의가 없으면 무효, 1회 입원당 간병인 사용일수 한도 **120일**. 계약자 2명 이상 연대 의무 조항은 넣지 않는다

- [ ] **Step 4: 실서버 1차(어울이 직접)** — 합성 노트북 생성 → 합성 약관 소스 추가 → 노트북 승인 지식 범위에 "Insurance Policy Support" 지정 → 보험 약관 초안 작성(기준 약관 = 합성 약관) → 완료 후 점검 탭과 DOCX 확인. 완료 조건(설계서 §7): 실제 `ruleset_evaluate` 호출 이력, 일치·불일치·대응 조항 없음이 화면·DOCX에 보임, 인용이 초안 본문과 일치, 규칙 근거 표시. 생성 문장에 따라 예상과 다르면 실제 초안 문장 기준으로 판정이 맞는지 확인해 기록

- [ ] **Step 5: 정리** — 합성 노트북·소스·작성물·내려받은 파일과 노트북 승인 범위 지정을 지우고 DB에서 0행 확인. Daon2 데이터는 읽기만 했음을 확인

- [ ] **Step 6: 기록·병합** — WORK_STATUS(진행 로그·/goal 실행 기록 표에 WO-N10 행), 계획서 F5-04·F6-13 진행 표기, 설계서 §10 구현 기록. PR Broker로 병합
