# WO-N13 규칙 먼저 고르기 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

- 상태: **신산님 승인 대기**

**Goal:** 질문에 맞는 규칙을 먼저 고르고, 그 규칙의 조건만 하나씩 물어 사실을 읽는다.

**Architecture:** 새 파일 `question_rule_first.py`가 규칙 목록·고르기·조건 이름·사실 읽기를 맡는다. `question_answerability.py`의 `check_package`는 이것을 부르고 Daon2 판정 순서만 정한다. 화면과 DB는 바꾸지 않는다.

**Tech Stack:** Python, pytest(unittest 형식), Daon2 MCP. 새 라이브러리 없음.

**Spec:** `docs/work_orders/WO-N13-rule-first-design.md`

## Global Constraints

- 판정은 Daon2가 한다. 1회차에는 `ruleset_ids`를 주지 않는다.
- 사실을 지어내거나 `승인 근거 없음`을 `답할 수 있음`으로 올리지 않는다.
- 규칙 목록 패키지당 200개, 고르는 규칙 2개, 물을 조건 12개, 다시 하기 2번.
- 질문과 AI 원답은 감사에 남기지 않는다.
- 검수 30건과 X·Y 질문의 낱말을 시험·지시문·코드에 쓰지 않는다.
- 병합·배포·유료 호출·ysna 설정 읽기는 각각 별도 승인을 받는다.
- 작업 폴더 `D:/tmp/daon2-user-n13`, 브랜치 `claude/wo-n13-answerability`.

## Review Focus

1. AI 호출이 중간에 실패함 → 남은 조건을 「말하지 않음」으로 보지 않고 확인 실패. (작업 2)
2. 목록 페이지가 같은 cursor를 되풀이함 → 멈추고 확인 실패. (작업 1)
3. 규칙을 고른 뒤 판본이 바뀜 → 규칙 고르기부터 다시 한 번. (작업 3)
4. 조건 이름이 같은 속성이 둘임 → 속성 키로 구분하고 값을 섞지 않음. (작업 2)
5. 앞선 질문에 사실을 이어 답함 → 합친 메시지로 규칙을 고름. (작업 3)

시험 명령(각 작업에서 사용):

```bash
cd D:/tmp/daon2-user-n13/services/api
PYTHONIOENCODING=utf8 PYTHONPATH="src;tests" /d/Project/Daon2_User/services/api/.venv/Scripts/python.exe -m pytest -q <시험 파일>
```

---

### Task 0: 구현 전 확인(멈춤 지점)

**Files:** Modify: 설계안 6절·9절(확인한 값 기록)

- [ ] **Step 1:** 신산님 승인을 받아 ysna 연결 설정에서 `ontology_get_concept` 허용 여부를 읽는다. 비밀값은 출력하지 않는다.
- [ ] **Step 2:** 같은 승인으로 Daon2 승인 규칙 26개의 조건·예외 속성 수와, 이름이 없는 속성 수를 센다. 읽기만 한다.
- [ ] **Step 3:** `AskLlm`을 동시에 불러도 되는지 코드로 확인한다. `_ask_pre_call`이 비용 장부·전송 승인·감사를 동시에 안전하게 쓰는지 본다. 확신할 수 없으면 차례대로 부른다.
- [ ] **Step 4:** 값을 설계안에 적고 커밋한다.

멈춤: 허용되지 않았거나, 이름 없는 속성이 있거나, 고를 수 있는 규칙 하나에 속성이 12개를 넘으면 구현하지 않고 신산님께 묻는다.

### Task 1: 규칙 목록 읽기와 고르기

**Files:**
- Create: `services/api/src/daon2_user_api/question_rule_first.py`
- Test: `services/api/tests/test_question_rule_first.py`

**Interfaces:**
- Produces:
  - `Rule(ruleset_id: str, revision: int, name: str, purpose: str, package_id: str, package_version: int)` (frozen dataclass)
  - `Pick(kind: Literal["chosen", "none", "ambiguous"], rules: tuple[Rule, ...] = ())`
  - `list_rules(call: Call) -> list[Rule]`
  - `pick_rules(rules: Sequence[Rule], message: str, ask: AskLlm) -> Pick`
  - 못 읽으면 `ValueError`, 상한을 넘으면 `McpError("LIMIT_EXCEEDED")`. `Call`·`AskLlm`은 이 파일에 정의하고 `question_answerability.py`가 가져다 쓴다(서로 가져오는 일을 막음).

- [ ] **Step 1: 실패하는 시험을 쓴다**

| 시험 | 확인할 것 |
|---|---|
| `test_lists_every_page` | 2페이지를 모두 읽고 순서를 지킨다 |
| `test_repeated_cursor_fails` | 같은 cursor가 또 오면 `ValueError` |
| `test_201_rules_fail` | 201개면 `LIMIT_EXCEEDED`, 200개면 성공 |
| `test_unapproved_list_fails` | `provenance`가 승인이 아니거나 `published`가 참이 아니면 `ValueError` |
| `test_picks_one_or_two` | R1 또는 R1·R2면 `chosen` |
| `test_three_or_unsure_is_ambiguous` | 3개나 `sure:false`면 `ambiguous` |
| `test_sure_empty_is_none` | `{"sure":true,"rules":[]}`만 `none`. 빈 목록(규칙 0개)은 AI를 부르지 않고 `none` |
| `test_unreadable_pick_fails` | `None`, 깨진 글, 없는 번호는 `ValueError` |
| `test_prompt_has_names_and_purposes_only` | 지시 내용에 규칙 ID·조건·사실이 없다 |

- [ ] **Step 2:** 실행. 기대: 가져오기 오류로 실패.
- [ ] **Step 3: 구현.** 한 페이지 20개, 최대 11페이지. 지시문 `PICK_SYSTEM` 전문:

```text
You are a rule selector. Never answer the user and never ask the user anything. From the listed rules choose at most two that the question directly asks about.
Use only the question, the rule names and their purposes. A rule is directly asked about even when the user's situation may turn out not to meet it.
Sharing only a general word is not enough. If no rule deals with what is asked, set sure to true and return an empty list. If more than two match or you cannot tell, set sure to false.
Return one JSON object with exactly one key, "answer". Its value must be a string containing the choice as JSON, with no other words. Example: {"answer":"{\"sure\":true,\"rules\":[\"R1\"]}"}.
```

- [ ] **Step 4:** 실행. 기대: 모두 통과.
- [ ] **Step 5:** 커밋 `feat: WO-N13 규칙 목록을 읽고 질문에 맞는 규칙 고르기`.

### Task 2: 조건 하나씩 사실 읽기

**Files:**
- Modify: `question_rule_first.py`, `question_answerability.py`(값 검사 도우미 `_plain, _asked_part, _NEGATIONS, _OUTCOMES, _number_stated, _conditions, _converted, _kind` 등을 `question_rule_first.py`로 옮김. 뜻은 그대로)
- Test: `test_question_rule_first.py`

**Interfaces:**
- Consumes: 작업 1의 `Rule`, `Call`, `AskLlm`
- Produces:
  - `Condition(key: str, label: str | None, items: tuple[Mapping[str, Any], ...])`
  - `Reading(facts: dict[str, Any], results: dict[str, str], truncated: int)`; `results`는 조건 키별 `used / not_said / asked_only / <버린 이유>`
  - `read_conditions(call: Call, rules: Sequence[Rule]) -> list[Condition]`
  - `read_facts(conditions: Sequence[Condition], message: str, ask: AskLlm) -> Reading`

AI 답 형식: `{"status":"said|not_said|asked_only","value":…,"quote":"…"}`.  
`truncated`는 `}`로 끝나지 않아 읽지 못한 답의 수다. 이때도 확인 실패로 끝낸다.

- [ ] **Step 1: 지어낸 사실을 막는 시험부터 쓴다(모두 사실 0개여야 함)**

| 시험 | 질문 | 조건 | AI 답 |
|---|---|---|---|
| `test_quote_must_be_written` | 회의실을 쓰나요? | 예약 여부 | true, 인용 「예약했으면」 |
| `test_asked_part_is_not_a_fact` | 예약을 했나요? | 예약 여부 | true, 인용 「예약을 했나요」 |
| `test_denied_is_not_true` | 예약을 안 했으면 쓸 수 있나요? | 예약 여부 | true, 인용 「예약을 안 했으면」 |
| `test_false_needs_denial` | 예약했으면 쓸 수 있나요? | 예약 여부 | false, 인용 「예약했으면」 |
| `test_other_unit_number` | 3개월 빌리면 되나요? | 대여 일수 | 3, 인용 「3개월」 |
| `test_outcome_is_not_a_fact` | 늦으면 불이익이 있나요? | 불이익 | true, 인용 「늦으면」 |
| `test_asked_only_is_not_a_fact` | 무효 사유가 되나요? | 무효 사유 여부 | asked_only |

- [ ] **Step 2: 나머지 시험을 쓴다**

| 시험 | 확인할 것 |
|---|---|
| `test_true_forms_are_the_same` | true·"true"·"예"가 같은 인용에서 모두 True |
| `test_words_may_differ_from_label` | 「비번을 새로 정했으면」 → 「비밀번호 변경 여부」=True |
| `test_same_number_goes_to_one_condition` | 두 조건이 같은 자리의 숫자를 쓰면 비교 1회. 고른 하나만 남음 |
| `test_unknown_number_owner_drops_both` | 비교 답이 `unknown`이거나 없는 번호면 둘 다 버림 |
| `test_two_numbers_do_not_collide` | 「2명이 2시간」처럼 자리가 다르면 비교하지 않음 |
| `test_exceptions_are_read` | `unless` 속성도 조건에 들어감 |
| `test_name_lookup` | `ontology_get_concept`을 속성마다 한 번 부르고 `label`을 씀 |
| `test_unnamed_condition_is_not_asked` | 이름이 없거나 `NOT_FOUND`면 묻지 않음 |
| `test_same_name_keeps_keys_apart` | 이름이 같은 두 속성의 값을 섞지 않음 |
| `test_rule_revision_must_match` | 목록과 규칙의 판본이 다르면 `Stale` |
| `test_13_conditions_fail` | 13개면 `LIMIT_EXCEEDED`, 12개면 통과 |
| `test_ask_failure_fails` | 한 조건이라도 `None`·깨진 답이면 `ValueError` |
| `test_wrong_kind_is_dropped` | 규칙이 받을 수 없는 값은 버림 |
| `test_one_condition_per_call` | 지시 내용마다 조건 이름이 하나 |

- [ ] **Step 3:** 실행. 기대: 새 시험 실패.
- [ ] **Step 4: 구현.** 숫자 겹침은 질문 속 **글자 위치**로 본다. 인용이 질문에 두 번 나와 위치를 모르면 겹친 것으로 본다. `Stale`은 `question_answerability._Stale`을 옮겨 이름을 바꾼 것이다. 지시문 `FACT_SYSTEM` 전문:

```text
You read one fact. Never answer the user and never ask the user anything. Decide whether the message itself gives the value of the one listed condition.
status is "said" when the user states or supposes it, also in other words with the same meaning; "asked_only" when the message only asks about it; otherwise "not_said". Never guess and never infer it from common knowledge. A number belongs to the condition only when the message says that number about exactly this condition.
value is true or false for yes/no, a number for numbers, otherwise the listed value or short text copied from the message. quote is the part of the message that states it, copied exactly, without the asked part.
Return one JSON object with exactly one key, "answer". Its value must be a string containing the result as JSON, with no other words. Examples:
condition "주차 시간 (숫자)" and message "경차를 4시간 세우면 요금이 얼마인가요?" give {"answer":"{\"status\":\"said\",\"value\":4,\"quote\":\"4시간 세우면\"}"};
condition "주차 등록 여부 (예/아니오)" and the same message give {"answer":"{\"status\":\"not_said\"}"}.
```

`OWNER_SYSTEM`은 두 조건 이름과 인용 숫자를 주고 `{"owner":"F1|F2|unknown"}`만 받는다.

- [ ] **Step 5:** 실행. 기대: 모두 통과. `test_question_answerability.py`도 통과.
- [ ] **Step 6:** 커밋 `feat: WO-N13 고른 규칙의 조건을 하나씩 읽기`.

### Task 3: 판정 순서 바꾸기

**Files:**
- Modify: `question_answerability.py`(`check_package`), `tests/test_question_answerability.py`
- 지움: `_properties`, `parse_quoted_facts`, `_read_again`, `QUOTED_FACTS_SYSTEM`, `CHOOSE_SYSTEM`, `parse_choice`, `message_words`, `_condition_part`, `_yes_no`와 이것만 확인하는 시험. `Extraction.search`는 앱의 다른 곳에서 쓰지 않으면 지운다.

**Interfaces:**
- Consumes: 작업 1·2의 함수
- Produces: `check_package(call, make, extraction, message, ask) -> Verdict`(모양 그대로)

- [ ] **Step 1: 실패하는 시험을 쓴다**

| 고르기 | 1회차 | 기대 |
|---|---|---|
| R1 | 답할 수 있음(R1 포함) | 답함, 판정 1회 |
| R1 | 답할 수 있음(R2만) | R1로 2회차 |
| R1 | 사실 부족(R1·R2) | R1로 2회차, 못 본 규칙 1개 알림 |
| R1 | 사실 부족(R1만) | 묻고 끝, 판정 1회 |
| R1 | 사실 부족(R2만) | R1로 2회차 |
| R1 | 승인 근거 없음 | 그대로, 판정 1회 |
| R1 | 기준만 있음 | 관련 기준만 남김 |
| 없음 | 규칙으로 답할 수 있음 / 사실 부족 | 승인 근거 없음, 사실 읽기 0회 |
| 없음 | 기준만 있음 | 관련 기준만 남김 |
| 모호 | 답할 수 있음(규칙 있음) | 확인 실패 |
| 모호 | 사실 부족 / 승인 근거 없음 | Daon2 결과 그대로 |

더할 시험: 용어가 없고 규칙을 골랐으면 조건 이름을 용어로 씀 / 용어도 규칙도 없으면 확인 실패(`no_terms`) / 1회차에 `ruleset_ids`가 없음 / 말한 조건 이름이 용어에 들어감 / 판본이 바뀌면 고르기부터 한 번만 다시 / 이어 답한 메시지 전체로 고르기 / 여러 패키지에서 한 곳이 「없음」이어도 다른 곳의 결과를 씀 / 토큰 거절은 연결 확인 안내로 올림 / 감사에 규칙 이름·조건별 결과·AI 호출 수·잘린 답 수가 있고 질문·값·인용·ID는 없음.

- [ ] **Step 2:** 실행. 기대: 새 시험 실패.
- [ ] **Step 3: 구현.** 2회차는 지금 `_recheck`로 판본까지 확인한다. 2회차 결과가 `승인 근거 없음`이면 그대로 쓴다.
- [ ] **Step 4:** 두 시험 파일과 `test_question_answering_service.py`, `test_question_external_evidence.py` 실행. 기대: 새 실패 0.
- [ ] **Step 5:** 전체 시험을 백그라운드로 돌려 기준선 13건과 비교. 기대: 새 실패 0.
- [ ] **Step 6:** 커밋 `feat: WO-N13 규칙을 먼저 고르는 판정 순서로 바꿈`.

### Task 4: 로컬 AI 시험(멈춤 지점)

**Files:** Modify: `docs/work_orders/WO-N13-answerability-acceptance.md`

- [ ] **Step 1:** 보험과 다른 업무(도서관·회의실·차량)로 새 질문 24개를 만든다. 기대 결과를 먼저 적는다. 구성: 사실을 다 말함 8, 말하지 않음 8, 묻기만 함 4, 맞는 규칙 없음 4. 「말하지 않음」에는 다른 조건의 숫자가 든 질문 4개를 넣는다.
- [ ] **Step 2:** 로컬 AI로 질문마다 5번 돌린다(120회). 결과와 흔들림을 적는다. 무료다.
- [ ] **Step 3:** 설계 4~8절을 코드와 한 줄씩 견준다.
- [ ] **Step 4:** 결과를 커밋·푸시하고 보고한다.

멈춤: 지어낸 사실로 「답할 수 있음」이 1번이라도 나오면 병합·배포를 청하지 않는다. 지시문을 이 24개에 맞춰 고쳤다면 새 질문으로 다시 시험한다.

### 그다음(각각 별도 승인)

병합 → ysna 배포 → 유료 재검수(확정 30건 + 처음 보는 질문 6건) → 문서 기록.
