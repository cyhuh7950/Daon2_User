# WO-N13 질문 답변 가능 여부 표준 흐름 구현 계획

> 작성일: 2026-12-02 · 작성: 어울(Claude) · 상태: **구현 완료(신산님 「3회로 구현 시작」), ysna 배포·커넥터 도구 추가 완료(2026-12-03), 유료 검수는 승인 대기**
> 근거: Daon2 [표준 호출 흐름](https://github.com/cyhuh7950/Daon2/blob/main/docs/design/ANSWERABILITY_CALL_FLOW_20261202.md) · [확정 검수 사례 30건](https://github.com/cyhuh7950/Daon2/blob/main/docs/design/ANSWERABILITY_ACCEPTANCE_CASES_20261202.md) · Daon2 WORK_STATUS 「사용자 앱 원문 질문 검수 — 호출 경로 미구현」(2026-12-02)
> 2026-12-03 신산님 결정 「이 브랜치로 맞추기」: 3회 방식 대신 [설계](WO-N13-answerability-flow-design.md)의 흐름을 쓴다. 이 계획과 다르면 설계가 앞선다.

**목표:** 노트북 질문 경로에서 사용자 앱이 원문 질문으로 용어와 사실을 뽑는다. 그다음 Daon2 `answerability_check`로 「답할 수 있음 / 필요한 사실 빠짐 / 승인 근거 없음」을 먼저 가르고, 필요할 때만 질문과 직접 관련된 규칙으로 좁혀 다시 판정한다. 마지막으로 확정 사례 30건을 실제 로그인 화면에서 검수한다.

**현재(origin/main `79970b0`, ysna 배포 `b7f73f0`):**
- `POST /api/v1/workspaces/{id}/questions`(`runtime.py:5080`) → 외부 근거(`runtime.py:5266-5292`) → 계획 LLM이 `judgment`를 고르면 `question_external_evidence.py` `_judgment`(564)가 실행된다.
- `_judgment`는 게시 규칙을 질문과 상관없이 최대 3개 고르고(`ruleset_list` → `ruleset_get`), LLM으로 사실을 뽑아 `ruleset_evaluate`를 부른다.
- 용어 추출, `answerability_check`, 후보 좁히기, 「사실을 더 알려 달라」 안내가 없다.

## Global Constraints

- **판정은 Daon2가 한다.** 사용자 앱은 상태를 바꾸거나 덮어쓰지 않는다. 「답할 수 있음」을 만들려고 규칙을 고르지 않는다.
- **첫 호출에는 `ruleset_ids`가 없다.** 좁히기는 「필요한 사실 빠짐」이고 후보 RuleSet이 2개 이상일 때만 한다. 원문 질문만으로 직접 관련된 규칙을 고를 수 있을 때만, 같은 사실로 한 번 더 부른다. 좁히기는 1회까지다.
- **애매하면 좁히지 않는다.** 이때는 1회차의 빠진 사실을 그대로 묻는다. 좁혀서 판정했으면 「판정하지 않은 다른 규칙 M개가 있다」는 사실을 답변에 남긴다.
- **승인 근거 없음이면 사실을 더 묻지 않는다.**
- **화면 표시:** 내부 키(개념 id·RuleSet id·UUID)를 화면에 보이지 않는다. 빠진 사실은 Daon2가 준 `name`으로 묻는다.
- **운영값은 설정이 정본이다.** 모델명과 Daon2 주소를 코드에 고정하지 않는다. 질문 모델은 기존 선택 메커니즘(`_resolve_selected`)을 쓴다.
- **호출 예산:** 질문당 기존 Daon2 호출 상한(`MAX_PLAN_CALLS = 8`) 안에서 처리한다.
- **기존 동작 유지:** 도구가 허용되지 않았거나 실패하면 기존 `_judgment`로 돌아간다(`MCP_TOOL_NOT_ALLOWED`는 이미 `DAON2_SKIP` 대상).
- **시험:** 관련 시험 파일과 기준선을 대조하고, 전체 시험은 프로젝트 관례 명령으로 실행한다.
- **배포:** ysna는 Git exact SHA로만 배포하고 서버를 직접 편집하지 않는다. 외부 유료 LLM 호출은 비용 승인 뒤에만 한다.

## 이 계획에서 정한 것(어울 판단, 승인 시 확정)

1. **흐름(Daon2 표준 흐름 §2를 질문 1개 안에서 수행):**
   - ① 용어·사실 추출: LLM이 원문 질문과 최근 대화에서 일상 용어(최대 20개)와 사람이 말한 사실 문장을 뽑는다.
   - ② 1회차: `answerability_check(terms, facts=[])`를 부른다.
   - ③ 사실 채우기: 1회차의 `missing_facts`의 `name` 목록에 대해, LLM이 ①의 사실 문장에서 값을 찾는다(기존 `build_facts_prompt`·`parse_facts` 재사용). 찾은 값이 있으면 같은 조건(`ruleset_ids` 없음)으로 다시 부른다. 이것은 표준 흐름 §2-4의 「사실을 받은 뒤 다시 부름」을 질문 안에서 한 것이다.
   - ④ 좁히기: 결과가 「필요한 사실 빠짐」이고 후보가 2개 이상이면, LLM이 원문 질문과 후보 `rulesets[].name`만 보고 직접 관련된 규칙을 고른다. 고를 수 없으면 「고를 수 없음」을 돌려준다. 골랐으면 `ruleset_ids`와 같은 사실로 2회차를 부른다.
   - Daon2 호출은 최대 3회(1회차, 사실 채운 재호출, 좁힌 2회차)다.
2. **답변:**
   - 「답할 수 있음」: 판정 근거(`rulesets`·`criteria`)를 기존 근거 청크로 답변 모델에 넘긴다.
   - 「필요한 사실 빠짐」: 답변 모델을 부르지 않는다. 「다음 사실을 알려 주시면 확인할 수 있습니다: 이름1, 이름2」 안내로 끝낸다(기존 `_complete_without_model` 근처에 새 분기). 좁혔으면 남은 규칙 고지도 붙인다.
   - 「승인 근거 없음」: 「승인된 근거가 없어 답변할 수 없습니다」로 끝내고 사실을 묻지 않는다.
3. **위치:** 새 모듈 `services/api/src/daon2_user_api/question_answerability.py`를 만든다. `_judgment` 진입부에서 도구가 허용돼 있으면 새 흐름을 쓰고, 아니면 기존 흐름을 쓴다. 다음 질문에서 사용자가 사실을 답하면 최근 대화로 다시 ①부터 시작한다(대화 이력 재사용, 별도 상태 저장 없음).
4. **검수용 기록:** 감사 이벤트 `question.answerability_flow`를 남긴다. 담는 것은 추출 용어, 사실 이름(값 제외), 호출별 후보 수, 상태, 좁히기 여부, 고른 규칙 이름, 최종 상태다. 사실 값은 화면의 「사용한 사실」로 확인한다.

## Review Focus

1. A01 「계약자」: 넓은 용어라도 무관한 규칙의 사실을 더 묻지 않는다. 좁히기로 질문 규칙만 판정하는지 본다. → `test_broad_term_narrows_to_question_rule_without_extra_facts`
2. A06 「주소」: 후보가 1개거나 바로 답할 수 있으면 다시 부르지 않는다. → `test_single_candidate_or_answerable_does_not_recall`
3. 애매한 질문: 고를 수 없으면 좁히지 않고 1회차의 빠진 사실을 묻는다. 「답할 수 있음」을 만들지 않는다. → `test_ambiguous_question_keeps_first_missing_facts`
4. 「승인 근거 없음」은 사실을 묻지 않고 재호출하지 않는다. → `test_no_basis_never_asks_facts`
5. 첫 호출 인자에 `ruleset_ids`가 없고, 좁히기는 1회까지다. 결론을 바꿀 수 있는 남은 규칙 고지가 빠지지 않는다. → `test_first_call_has_no_ruleset_ids_and_at_most_one_narrowing`, `test_narrowed_answer_mentions_unjudged_rules`

## Task

### Task 0: 사전 확인(읽기 전용)
- ysna 사용자 앱 DB에서 Daon2 커넥터의 `allowed_tools`와 OAuth `scope`를 확인한다. 값은 보이지 않고, `ruleset.evaluate`·`ontology.read` 포함 여부만 본다. Daon2 쪽에서 `answerability_check`는 `ruleset.evaluate`와 `ontology.read`를 요구한다.
- 확정 사례 30건의 원문 질문과 「사람이 말하는 사실 표현」 목록을 정답과 분리해 검수용 입력 파일로 만든다. 정답표는 따로 보관한다.

### Task 1: 허용 목록·계약
- `knowledge_connector_service.py` `KIND_TOOLS["daon2"]`에 `answerability_check`를 추가하고, `SLOW_TOOL_TIMEOUTS`도 검토한다.
- `MCP/contracts/daon2.v0.json` 가상 계약과 커넥터 도구 체크 UI·시험을 맞춘다.
- 시험: 허용 목록·검증(`verify`) 시험을 추가한다.

### Task 2: 흐름 모듈
- `question_answerability.py`에 용어·사실 추출 프롬프트, 1회차·사실 채우기·좁히기 로직, 호출 예산 반영을 넣는다.
- Review Focus 5개 시험과 함께 다음 시험을 추가한다: 판정 결과를 덮어쓰지 않는지, 내부 키가 출력 문구에 없는지, 도구 거절 시 기존 `_judgment`로 돌아가는지, 예산을 넘지 않는지.
- 시험 위치: `tests/test_question_answerability.py`. 가짜 커넥터는 `_ToolConnectors`를 쓴다.

### Task 3: 답변 분기·감사
- 「필요한 사실 빠짐」과 「승인 근거 없음」은 모델 없이 안내로 끝낸다. 「답할 수 있음」은 근거 청크로 넘긴다.
- 감사 이벤트 `question.answerability_flow`를 남긴다. 화면 출처 라벨은 기존 `규칙 판정 · ` 접두어를 재사용한다.
- 시험: 서비스 수준(`PlannedServiceTests` 방식) 시험과 웹 표시 시험을 추가한다.

### Task 4: 전체 시험·병합·ysna 배포(배포 승인 후)
- 관례 명령(`pytest … tests -rf`, `node --test scripts/tests/*.test.mjs`)을 기준선 실패와 대조한다.
- PR 병합 후 ysna에서 `bash deploy/daon2-user/ysna-deploy.sh api`(필요하면 `web`)를 exact SHA로 실행한다. live/ready 200을 확인하고, 이전 이미지 롤백 태그를 남긴다.
- 운영 설정 변경(승인 대상): Daon2 커넥터 `allowed_tools`에 `answerability_check`를 추가한다. Task 0에서 scope가 부족했으면 토큰 scope 보완도 함께 승인받는다.

### Task 5: 원문 질문 검수(비용 승인 후)
- ysna 사용자 앱에 정식 Identity 흐름으로 만든 `qa-` 계정과 `QA-` 노트북을 쓴다. 로그인은 작업자가 직접 한다.
- 실제 화면에서 30건 원문 질문을 보내고, 사례의 사실은 사람이 말하는 표현으로만 전달한다. 내부 속성명, 미리 만든 terms·facts, 정답 규칙 id는 입력하지 않는다.
- 사례마다 다음을 감사 이벤트와 화면에서 기록한다: 추출 용어·사실, 첫 호출 후보, 재호출 여부와 선택 규칙, 빠진 사실, 최종 판정과 근거.
- 채점은 결과가 나온 뒤 정답표로 한다.
  - 전체와 일상 용어 사례를 나눠 집계한다.
  - 오답은 「용어·사실 추출 / 규칙 선택 / 판정」 중 어디서 어긋났는지 구분한다.
  - 기준: 잘못 「답할 수 있음」 0건, 「답할 수 있음」 10건 중 8건 이상 적중.
- MCP 직접 호출 결과는 참고로만 따로 둔다. 시험 데이터를 정리한 뒤 DB 0행을 확인한다.
- Daon2 WORK_STATUS에 「사용자 앱 검수」로 기록한다. 1단계 판정기 검수와는 별도 항목이다.

## 승인이 필요한 결정

1. 위 「이 계획에서 정한 것」 1~4(특히 질문 안에서 최대 3회 호출, 사실 부족 시 모델 없이 안내).
2. Task 4의 ysna 배포와 커넥터 `allowed_tools` 변경(운영 설정).
3. Task 5의 유료 LLM 호출. 30건 × (계획·용어 추출·사실 채우기·좁히기·답변) 약 3~5회.

## 범위 밖

- 저작(authoring)·Studio의 판정 경로(`rule_consistency.py` 등) 변경.
- Daon2 판정기·MCP 도구 변경. Daon2의 의미 후보(`semantic_candidates`) 화면 활용은 별도로 정한다.
