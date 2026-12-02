# WO-N12 대형 제안서 작성(목차·쪽수 지정, PPT 장표 단위) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 작성자가 준 목차(목차 파일 → RFP 목차 → 기본 장 6개 순)와 항목별 쪽수를 그대로 지키는 100쪽(장) 넘는 제안서를 만든다. PPT는 잎 항목마다 장표 기획 → 장표 작성 → ③ 조립, 워드는 잎 항목마다 산문 → ④ 조립.

**Architecture:** 분석 단계가 목차를 뽑아 세션 `outline`·`outline_meta`에 두고, 확인 단계에서 작성자가 목차·쪽수·목표 분량을 고쳐 확정하면 서버가 쪽수를 나눠(`outline_pages.allocate`) 잎마다 작성 단위를 만든다. 작성 작업은 단위(워드: 잎의 부분, PPT: 잎 하나의 장표 묶음)마다 체크포인트로 저장하고, 근거 불일치는 멈추지 않고 `flagged`로 표시하며, 10분을 넘기면 잎 끝에서 다음 작업을 이어 건다. 작성 끝에 PPT는 표지·목차·장 구분 + 잎 장표를 나누지 않고 조립·점검하고, 워드는 목차 단계를 제목 1·2·3으로 그린다. `outline_meta`가 없는 예전 세션·문서는 지금 경로 그대로다.

**Tech Stack:** Python 3.14, FastAPI, python-pptx 1.0.2, python-docx 1.2.0, PostgreSQL(studio_v2_jobs·revisions, 구조 변경 없음), React(작성 마법사), Node `node --test`

**Spec:** `docs/work_orders/WO-N12-large-proposal.md` (§2, §3, §5.1~§5.5, §6, §8)

## Global Constraints

- 목차 우선순위(§3-1): 목차 파일(`outline_document`) → RFP 목차(제안서 작성 요령) → 기본 장 6개(모델이 하위 항목 제안). 학습 문서(기존 제안서)는 목차에 쓰지 않는다(§3-3)
- 목차 모양(정확히): 세션 `outline` = `[{key, level(1~3), title, pages|null, source: "file"|"rfp"|"default"|"user", rfp_ref?}]`. key는 `o<정수>`(세션 안에서 다시 쓰지 않음, `outline_meta.next_key`), title 1~120자, pages 정수 1~300 또는 null, 첫 항목 level 1, 앞 항목보다 2단계 이상 깊어지지 않음. 항목 최대 400개, 잎 최대 300개, 작성 단위 최대 400개(넘으면 `AUTHORING_OUTLINE_TOO_LARGE` 422)
- `outline_meta` 모양(정확히): `{"origin": "file"|"rfp"|"default", "page_limit": int|null, "excludes": {"cover": bool, "toc": bool, "divider": bool}, "rfp_outline": [{key, level, title, pages, score}], "warnings": [str], "next_key": int, "requirements_for": str|null}`. 경고 코드 `OUTLINE_FILE_UNUSABLE`, `RFP_OUTLINE_NOT_FOUND`
- 쪽 단위(§3-5): 워드 1쪽 = 1,500자(`agent.CHARS_PER_PAGE`), PPT 1쪽 = 슬라이드 1장. 판정: PPT ±0장, 워드 ±10%(글자 수 ÷ 1,500, 넘으면 점검 탭 경고만, 다시 쓰지 않음)
- 고정 쪽(§3-7, §5.2): PPT = 표지 1 + 목차 장수(`ceil(1단계 항목 수 / 8)`, 최소 1) + 1단계 항목 수(장 구분). 워드 = 표지 1 + 목차 `ceil(목차 줄 수 / 40)`. RFP 제외 규정(`excludes`)이 있는 것은 그리되 세지 않는다
- 쪽수 나누기(§5.1, §8): 정한 잎은 그대로 → 상위만 정하고 하위가 비면 상위 쪽수를 하위에 → 하위가 모두 정해졌거나 상위와 다르면 하위 합을 따른다 → 남은 쪽(본문 목표 − 정한 합)을 정하지 않은 항목에 배점 비율(없으면 같은 비율)로, 최소 1, 정수는 큰 나머지 순(같으면 앞 항목). 정한 합이 본문 목표보다 크면 목표 = 고정 쪽 + 정한 합(작성자 우선). 목표가 없으면 RFP `page_limit`, 그것도 없으면 정하지 않은 잎마다 PPT 3장·워드 2쪽
- 작성 단위 키: `f"{1단계 key}__u{int(잎 key[1:]) * 100 + 부분}"`(③·④의 `^(.+)__u\d+$` 장 묶기 그대로). 워드 부분 수 = `ceil(쪽수 × 1500 / 2400)`(최대 99), 부분 목표 글자 = 균등 분할 [150, 2400]. PPT는 잎당 단위 1개(`target_slides` = 잎 쪽수)
- 상위 항목은 본문을 쓰지 않는다. PPT는 1단계 항목만 장 구분 장표, 워드는 1단계 = 제목 1, 2단계 = 제목 2, 3단계 = 제목 3
- PPT 장표 기획 유형 = ③ `VISUALS`에서 `cover`·`agenda`·`section`·`requirements`를 뺀 것. 검사: 정확히 n장, 같은 유형 연속 3장 제한(`MAX_RUN`, 앞 잎 마지막 장 포함), 헤드라인 40자 이하·결론형(③ `_is_meta_headline` 아님)·덱 안 중복 금지. 장표 작성 묶음 = 같은 잎 3장(`SLIDE_BATCH`), 저장도 묶음마다
- 장수 고정: 이 경로는 "(계속)" 나누기(③ `_regroup`·`_split`·`_upgrade`)를 쓰지 않는다. 넘침은 글자 예산대로 줄이고 남으면 점검 코드 `slide_overflow`. 점검 위치 표기 `"Ⅲ-1 · 5/15"`(1단계 로마 숫자 Ⅰ~Ⅹ, 이후 숫자)
- 용어집(§5.2): 세션 `glossary` = `[{"term", "value"}]`, 먼저 정한 것 우선, JSON UTF-8 2,048바이트 이하. 장표 작성 프롬프트에 용어집과 사업 개요(사업명 + 요청 글 + 필수 요구사항 앞 12개, 1,500자 이하) 함께
- 근거 불일치(§3-8): 목차 세션의 단위·장표는 `needs_review`로 멈추지 않고 상태 `flagged`로 계속. 사용자 멈춤·작업 실패는 지금처럼 멈춤
- 진행 문구(정확히): `"Ⅲ-1 시스템 구성 방안 · 장표 5/15 · 전체 37/120 · 남은 약 12분"`(워드는 "장표" 대신 "부분"). 남은 시간 = 최근 10단위 평균 × 남은 수. 확인 단계 안내: `"장표 {N}장, 예상 모델 호출 약 {C}회, 예상 시간 약 {M}분"`(워드 "{N}쪽"). 호출 수 = PPT `잎 수 + 2 × Σ ceil(잎 장수 / 3)`, 워드 `2 × 단위 수`. 분 = `ceil(C × 20 / 60)`
- 목표 분량(§5.5, §8): 첫 화면 선택을 없애고 확인 단계로. 목차 세션 1~300(PPT "장", 워드 "쪽", 기본값 RFP `page_limit`), 그 밖 세션 1~70쪽. 생성 API `target_pages`(1~100)는 예전 화면 호환으로 계속 받는다
- 형식 하나(§8): 작성 한 번에 형식 하나(지금 규칙)
- 모델 호출은 지금 경로(`self._llm.generate`, StudioEgressGate)만. API 요청 안에서 모델을 부르지 않는다(모델 호출은 작업자에서만)
- 뒤 호환: 새 경로는 모두 `session.get("outline_meta")`로 가른다. 목차 템플릿은 `OUTLINE_TEMPLATES = {"rfp_response_proposal", "reference_proposal_draft"}`뿐(약관·계약서·범용 문서는 지금 그대로). 배포 전 세션·문서는 지금 화면·내보내기·멈춤 규칙 그대로
- 시험 기준선: API 기존 실패 12건(notification_dispatch_runtime 1, question_answering_postgres 1, recovery_postgres 2, runtime_http 2, tts_audio 6) + 작업 폴더 NextLauncherContractTests 1. UI는 main과 같은 기존 실패만(작업 폴더 전용 `node_modules`). API 시험 명령 `cd services/api && PYTHONPATH="src;tests" D:/Project/Daon2_User/services/api/.venv/Scripts/python.exe -m pytest …`. UI `node --test scripts/tests/<파일>`. 계약 다시 만들기 `node scripts/build-studio-v2-contract.mjs`
- ysna 배포는 매번 명시 승인, main 직접 개발 금지

## 이 계획에서 정한 것(어울 판단, §6·§7·§8 위임 항목)

- **긴 작업 저장 = DB 변경 없음.** 목차·쪽수·장표·용어집·진행은 세션 JSON(리비전), 이어 걸기는 기존 `studio_v2_jobs`에 행 추가. 이유: 단위마다 저장하는 체크포인트(`authoring_merge`)와 작업 행 취소(`cancel_requested`, queued 취소)가 이미 있어 새 열이 필요 없고, 마이그레이션 없이 되돌릴 수 있다
- **이어 걸기:** 잎(워드는 단위) 끝에서 작업 경과 600초(`CHAIN_SECONDS`) 이상이고 남은 단위가 있으면 지금 작업을 끝내고 같은 거래에서 다음 작업을 넣는다. 출력 상태는 `queued`로 두어 화면은 계속 "작성 중"
- **취소 전파:** 이어 걸기 거래가 지금 작업 행을 잠그고 `cancel_requested`면 다음 작업을 넣지 않고 취소로 끝낸다. 대기 중인 이어 건 작업은 기존 `request_cancel`이 지운다
- **워드 고정 쪽에 장 구분 페이지를 세지 않는다.** 장 구분 페이지는 틀(divider 패턴)을 읽어야 알 수 있는데 확인 단계는 틀을 읽지 않는다. 워드 판정은 ±10%라 영향이 작다
- **기본 장 6개일 때 하위 항목만 제안하고 쪽수는 비운다.** 형식(장·쪽)이 확인 단계에서 정해지므로 쪽수는 나누기 규칙이 채워 미리보기로 보인다
- **요구사항·배점 연결은 첫 작성 작업 시작 때 모델 1회**(API는 모델을 부르지 않음). 목차 서명(`outline_signature`)이 바뀌면 다시 한다. 모델 실패 때 낱말 겹침(`rfp.overlap` ≥ 0.12)으로 대신
- **사업 개요는 서버가 만든다**(모델 호출 없음)
- **덱·문서 조립은 작성 끝(`_finish_units`)에서 한다.** 내보내기는 완료 리비전의 `document.slides`를 그린다. 장표 하나를 다시 쓰면 다시 열기 → 다시 쓰기 → 이어 쓰기 끝에 다시 조립되어 내보내기에 반영된다
- **장표 직접 고치기는 이번 범위 밖**(장표는 다시 쓰기·잎 다시 기획만, 워드 단위는 지금처럼 고치기·다시 쓰기)
- **목차 세션이 아닌 템플릿의 근거 불일치 멈춤은 그대로**(약관·계약서는 법률 근거 대조가 멈춤에 기대고 있음)

## Review Focus

- 목차 파일 제목 앞에 "Ⅲ.", "1.1", "가." 번호가 붙어 있고 모델이 번호를 떼거나 붙여 돌려줌: 번호를 뗀 공백 정규화 비교로 원문 대조가 통과해야 한다 → 작업 2 `test_extracted_titles_match_source_without_numbering`
- 정한 쪽수 합이 목표보다 큼(목표 50, 잎 합 60): 목표를 고정 쪽 + 60으로 바꾸고 정한 값은 그대로 → 작업 1 `test_specified_pages_over_target_raise_target`
- 상위 항목 쪽수가 하위 항목 수보다 작음(상위 2쪽, 하위 3개 미지정): 하위 각 1쪽, 상위 = 3 → 작업 1 `test_parent_pages_fewer_than_children`
- 이어 건 작업 사이에 취소: 다음 작업이 생기지 않고 출력은 취소 → 작업 9 `test_cancel_between_chained_jobs_stops_chain`
- 1단계 항목 9개 이상: 목차 장표 2장, 고정 쪽 계산과 조립 결과 장수가 같다 → 작업 1 `test_fixed_pages_agenda_two_slides`, 작업 8 `test_agenda_spans_two_slides_and_count_matches`

---

### Task 1: 목차 모양·번호·쪽수 나누기·작성 단위·예상

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/outline.py`, `services/api/src/daon2_user_api/authoring/outline_pages.py`
- Modify: `services/api/src/daon2_user_api/authoring/agent.py` (`_scale`를 `scale_units` 이름으로도 내보냄)
- Test: `services/api/tests/test_authoring_outline.py`, `services/api/tests/test_authoring_outline_pages.py`

**Interfaces:**
- Produces (`outline.py`):
  - 상수 `OUTLINE_TEMPLATES`, `MAX_LEVEL = 3`, `MAX_ITEMS = 400`, `MAX_LEAVES = 300`, `TITLE_MAX = 120`, `PAGES_MAX = 300`, `SOURCES = ("file", "rfp", "default", "user")`
  - `validate_outline(items: Sequence[Mapping], *, previous: Sequence[Mapping] = (), next_key: int) -> tuple[list[dict], int]` — Global Constraints 규칙, key 없는 항목에 `o<next_key>`, 새 항목·제목이 바뀐 항목은 source `"user"`, 잘못이면 `AuthoringError("AUTHORING_INPUT_INVALID", 422)`, 개수 초과는 `AUTHORING_OUTLINE_TOO_LARGE`. (정리된 목차, 다음 next_key)
  - `leaves(outline) -> list[dict]`, `ancestors(outline, key) -> list[dict]`, `outline_labels(outline) -> dict[str, str]`(`"Ⅲ"`, `"Ⅲ-1"`, `"Ⅲ-1-2"`), `outline_signature(outline) -> str`(잎 key·단계·제목의 sha256)
  - `plan_from_outline(outline, requirement_map: Mapping[str, list[str]] | None = None) -> list[dict]` — 1단계 항목마다 `{"key", "title", "purpose": "", "knowledge_refs": [], "requirement_ids": 하위 잎 연결의 합}`
- Produces (`outline_pages.py`):
  - 상수 `FORMAT_UNIT = {"pptx": "장", "docx": "쪽"}`, `AGENDA_PER_SLIDE = 8`, `TOC_LINES_PER_PAGE = 40`, `DEFAULT_LEAF_PAGES = {"pptx": 3, "docx": 2}`, `SLIDE_BATCH = 3`, `SECONDS_PER_CALL = 20`, `MAX_OUTLINE_UNITS = 400`
  - `fixed_pages(outline, fmt: str, excludes: Mapping[str, bool]) -> dict[str, int]` — `{"cover", "toc", "divider"}`(제외된 것 0, 워드 divider 0)
  - `allocate(outline, *, fmt: str, target: int | None, scores: Mapping[str, float], excludes: Mapping[str, bool], page_limit: int | None = None) -> tuple[dict[str, int], int]` — (잎 key → 쪽수, 실제 목표). scores는 항목 key → 배점(항목 `rfp_ref`가 가리키는 `rfp_outline` 항목 점수를 호출부가 풀어 줌)
  - `outline_units(outline, alloc, *, fmt: str, previous_units: Sequence[Mapping] = ()) -> list[dict]` — 단위 = `agent._unit` 모양 + `"outline_key"`, `"part"`, `"parts"`, `"requirement_ids": []`, PPT는 `"target_slides"`, `"storyline": []`, `"slides": []`. `section_key`·`section_title` = 1단계 항목. previous_units 중 같은 잎·제목·쪽수인 단위는 그대로 둔다. 400개 초과 `AUTHORING_OUTLINE_TOO_LARGE`
  - `estimate(outline, alloc, *, fmt: str, excludes: Mapping[str, bool]) -> dict` — `{"pages", "units", "calls", "minutes"}`(Global Constraints 식)
- [ ] **Step 1: 실패 시험** — `test_validate_assigns_keys_and_marks_user`, `test_validate_rejects_level_jump_empty_title_zero_pages`(1→3 단계, 빈 제목, pages 0 → 422), `test_validate_too_many_items`(401개·잎 301개 → `AUTHORING_OUTLINE_TOO_LARGE`), `test_labels_roman_and_numbers`(`labels["o5"] == "Ⅲ-1"`), `test_plan_from_outline_unions_leaf_requirements`, `test_fixed_pages_ppt_and_docx`(1단계 3개 PPT → `{"cover": 1, "toc": 1, "divider": 3}`), `test_fixed_pages_agenda_two_slides`(1단계 9개 → toc 2), `test_fixed_pages_excluded`(excludes cover·toc → 0), `test_allocate_specified_kept_rest_by_score`(목표 20, 고정 5, 잎 A=5 정함, B·C 배점 30·10 → B 8·C 2), `test_allocate_equal_without_scores`, `test_parent_pages_split_to_children`, `test_parent_pages_fewer_than_children`, `test_children_sum_wins_over_parent`, `test_specified_pages_over_target_raise_target`, `test_allocate_without_target_uses_page_limit_then_default`, `test_docx_units_split_long_leaf`(4쪽 → 3부분 × 2,000자, 키 `o1__u201`…), `test_ppt_one_unit_per_leaf_with_target_slides`, `test_units_keep_unchanged_previous`, `test_estimate_ppt_and_docx`(PPT 잎 2개 × 4장 → calls 2 + 2×(2+2) = 10, minutes 4)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline.py tests/test_authoring_outline_pages.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces. 정수 나누기는 큰 나머지 방식 하나(`_split_int(total, weights, minimum=1)`)로 모든 단계에 쓴다
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 1: 목차 모양·쪽수 나누기·작성 단위`

### Task 2: 목차 파일 입력과 목차 읽기(파일·RFP·기본)

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/session.py` (`OUTLINE_DOCUMENT`, `_inputs`, `INJECTED_INPUTS`, `outline_version`, `generation_versions`, `apply_answers` 역할 충돌)
- Modify: `services/api/src/daon2_user_api/authoring/outline.py` (읽기 프롬프트·검사·RFP 구간·기본 목차)
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`_analyze_units`: 목차 템플릿이면 목차 단계)
- Test: `services/api/tests/test_authoring_outline.py`, `services/api/tests/test_authoring_outline_analyze.py`, `services/api/tests/test_notebook_source_authoring.py`

**Interfaces:**
- Consumes: 작업 1 `validate_outline`·`plan_from_outline`
- Produces:
  - `session.OUTLINE_DOCUMENT = {"key": "outline_document", "question": "목차 파일이 있으면 노트북에서 선택해 주세요.", "kind": "source_ref", "required": False, "max_sources": 1}` — `notebook_references`이고 템플릿이 `OUTLINE_TEMPLATES`일 때 `document_template`처럼 붙인다(질문 수 한도에 세지 않음, 건너뛰어도 미결 항목 아님). `outline_version(session) -> str | None`. `generation_versions`에 포함. RFP·학습 문서와 같은 판이면 `AUTHORING_SOURCE_ROLE_CONFLICT` 422
  - `OUTLINE_EXTRACT_SCHEMA = {"items": [{"level": int, "title": str, "pages": int|null, "score": number|null}], "page_limit": int|null, "excludes": {"cover", "toc", "divider": bool}, "rule_quote": str}`
  - `outline_extract_prompt(text: str, *, origin: str) -> StudioPrompt` — `prompt_version="authoring-outline-extract-v1"`, `schema_name="authoring_outline_extract"`, `max_output_tokens=6000`, 본문은 이스케이프된 데이터 블록. "항목을 더하거나 빼지 말고 원문 제목 그대로, 번호는 떼고"
  - `validate_extracted(data: Mapping, source_text: str, *, origin: str) -> tuple[list[dict], dict] | None` — 제목은 번호(`^\s*([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.|\d+(\.\d+)*\.?|[가-하]\.|\(\d+\))\s*`)를 떼고 공백 정규화해 원문(같게 정규화)에 있어야 한다. 원문에 없는 항목이 30% 넘거나 남은 항목이 0이면 None. 단계는 1~3으로 자르고 2단계 이상 건너뛰면 한 단계로. pages·page_limit은 정수(page_limit은 원문에 그 숫자가 있을 때만). excludes는 `rule_quote`가 원문에 그대로 있고 `(표지|목차|간지|장\s*구분).{0,20}(제외|포함하지|산입하지)`에 맞을 때만 참. 반환 meta `{"page_limit", "excludes", "scores": {key: score}}`
  - `rfp_outline_window(sources: Sequence[SourceText], budget_chars: int) -> str | None` — 제목·첫 줄이 `제안서\s*(작성\s*)?(요령|지침|목차|구성)|작성\s*지침|목차\s*구성`인 구간부터 예산의 절반, `배점|평가\s*항목` 구간을 나머지 절반
  - `outline_from_requirements(requirements) -> tuple[list[dict], list[dict]]` — category `제안서 목차`·`proposal sections` 행을 1단계 항목(source `rfp`)으로 바꾸고 요구사항 목록에서는 뺀다(기존 RFP "제안서 목차" 범주 추출과 RFP 목차 뽑기를 하나로)
  - `default_outline(template, outline_data: Mapping) -> list[dict]` — 템플릿 절 = 1단계, 지금 `OUTLINE_SCHEMA` 응답의 subsections = 2단계, source `default`, pages null
  - `_analyze_units`(목차 템플릿): 요구사항 스캔 뒤 진행률 50 "목차 읽기" → 목차 파일이 있으면 읽어(`require_body=True`) 뽑기, 못 쓰면 경고 `OUTLINE_FILE_UNUSABLE` → RFP 구간 뽑기(목차 파일을 썼어도 `rfp_outline`·`page_limit`·`excludes`·배점용으로 한 번) → 없으면 `outline_from_requirements` → 없으면 경고 `RFP_OUTLINE_NOT_FOUND`와 기본 목차(지금 목차 설계 호출). 세션에 `outline`, `outline_meta`(Global Constraints 모양, `requirements_for` null), `plan.sections = plan_from_outline(outline)`, `units = []`(확정 때 만든다). 목차 템플릿이 아니면 지금 그대로
- [ ] **Step 1: 실패 시험** — `test_outline_document_injected_for_proposal_templates_only`, `test_outline_document_skip_is_not_open_item`, `test_outline_document_same_as_rfp_conflicts`, `test_generation_versions_include_outline_document`, `test_extracted_titles_match_source_without_numbering`, `test_extracted_items_not_in_source_make_it_unusable`, `test_excludes_only_with_quoted_rule`, `test_page_limit_must_appear_in_text`, `test_rfp_window_finds_writing_guide_and_scores`, `test_proposal_sections_requirements_become_outline`, `test_analyze_uses_file_outline_and_rfp_meta`(목차 파일 → origin file, rfp_outline·page_limit 채움, 모델 호출은 읽기 2회), `test_analyze_unusable_file_falls_back_to_rfp_with_warning`, `test_analyze_default_outline_when_rfp_has_none`, `test_analyze_terms_template_unchanged`(outline 키 없음)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline.py tests/test_authoring_outline_analyze.py tests/test_notebook_source_authoring.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces. 가짜 모델은 `test_authoring_agent.py`의 `LLM` 도우미처럼 `prompt.schema_name`으로 답을 고른다
- [ ] **Step 4: 통과 확인** — 같은 명령과 `pytest tests -q -k authoring` PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 2: 목차 파일 입력·목차 읽기`

### Task 3: 확인 단계 확정(목차·목표 분량)과 세션 보기

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/service.py` (`review`, `_view`)
- Modify: `services/api/src/daon2_user_api/studio_v2_routes.py` (`ReviewBody`)
- Modify: `scripts/build-studio-v2-contract.mjs` (`StudioV2AuthoringReviewRequest`) + 만든 `packages/contracts/openapi/v1/…`
- Modify: `apps/web/lib/studio-v2-api.js` (`reviewAuthoringSession`에 `outline`, `targetPages`)
- Test: `services/api/tests/test_authoring_outline_review.py`, `services/api/tests/test_studio_v2_contract.py`

**Interfaces:**
- Consumes: 작업 1 `validate_outline`·`allocate`·`outline_units`·`plan_from_outline`·`estimate`
- Produces:
  - `ReviewBody.outline: list[dict] | None = Field(None, max_length=400)`, `ReviewBody.target_pages: int | None = Field(None, ge=1, le=300)`
  - `AuthoringService.review(..., outline=None, target_pages=None)` — 목차 세션: 보낸 목차(없으면 저장된 것)를 `validate_outline(previous=저장된 목차)`로 정리, 확정이면 고른 형식으로 `allocate`(scores는 `rfp_ref`·rfp 항목 점수) → `outline`, `outline_alloc`, `target_pages`(실제 목표), `units = outline_units(...)`, `plan.sections = plan_from_outline(outline)`(남은 요구사항을 첫 장에 몰지 않는다), `reconcile_units` 쓰지 않음. 확정 아님: 목차·목표만 저장. 목차 세션이 아니면: `target_pages`는 1~70만 받고 확정 때 `scale_units(units, target)`. `outline_meta`가 없는 세션에 `outline`을 보내면 422
  - `_view` 키에 `"outline"`, `"outline_meta"`, `"outline_alloc"`, `"progress"` 더하고, 목차가 있으면 `"outline_estimate"`(저장된 목표·형식으로 `allocate` + `estimate`, 형식 미정이면 `pptx`)
- [ ] **Step 1: 실패 시험** — `test_review_confirms_outline_and_builds_ppt_units`(목표 20, 1단계 3개 → 잎 장수 합 15), `test_review_confirms_outline_docx_units`, `test_review_rejects_bad_outline`, `test_review_draft_outline_saved_without_confirm`, `test_review_target_defaults_to_rfp_page_limit`, `test_review_outline_too_large`, `test_view_has_outline_and_estimate`, `test_non_outline_review_target_scales_units`, `test_old_session_review_unchanged`(outline_meta 없음 → plan_sections 지금처럼), `test_outline_on_non_outline_session_rejected`, 계약 시험(만든 OpenAPI와 스크립트 일치)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline_review.py tests/test_studio_v2_contract.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces, `node scripts/build-studio-v2-contract.mjs`
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS, `node --test scripts/tests/studio-v2-api.test.mjs`(있으면) PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 3: 확인 단계 목차·목표 분량 확정`

### Task 4: 요구사항·배점 연결과 목차 점검

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/outline.py` (요구사항 연결 프롬프트·검사·대체)
- Create: `services/api/src/daon2_user_api/authoring/outline_checks.py`
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`generate_units` 시작 때 연결, `_write_unit` 요구사항, `ruleset`, `_finish_units` 점검 추가)
- Test: `services/api/tests/test_authoring_outline_requirements.py`

**Interfaces:**
- Consumes: 작업 1 `leaves`·`outline_labels`·`outline_signature`·`plan_from_outline`
- Produces:
  - `requirement_map_prompt(requirements, leaves, labels) -> StudioPrompt` — `prompt_version="authoring-outline-requirements-v1"`, `schema_name="authoring_outline_requirements"`, 응답 `{"rows": [{"requirement_id": str, "leaf_key": str}]}`
  - `validate_requirement_map(data, requirements, leaves) -> tuple[dict[str, list[str]], list[str]]` — 있는 요구사항 id·잎 key만 받음. (잎 → id 목록, 연결 못 한 id)
  - `lexical_requirement_map(requirements, leaves) -> tuple[dict[str, list[str]], list[str]]` — `rfp.overlap(요구사항, 잎 제목·상위 제목)` 최고값 ≥ 0.12
  - 파이프라인: 목차 세션의 `generate_units` 시작 때 `outline_meta.requirements_for != outline_signature(outline)`이면 모델 1회(실패면 낱말 대체) → `outline_requirements`, `unmapped_requirements`, 단위 `requirement_ids`, `plan.sections = plan_from_outline(outline, map)`, `requirements_for` 갱신을 체크포인트로 저장. `_write_unit`은 단위에 `requirement_ids`가 있으면 그것을 쓴다. 목차 세션은 `assign_requirements_to_plan`을 부르지 않는다
  - `outline_ruleset_draft(outline, sections) -> list[dict]` — rs-proposal-sections 대조용: 1단계 묶음마다 `{"id", "title": 1단계 제목 + " / " + 하위 제목들, "text": 하위 본문 20,000자 이하}`, 100개 이하. 목차 세션의 `ruleset()`은 이 초안을 보내고 결과에 `"basis": "outline"`(실패 규칙은 참고 표시, 목차는 바꾸지 않음)
  - `outline_checks.rfp_missing_check(outline, rfp_outline) -> dict` — `{"id": "outline_rfp_missing", "title": "RFP 목차 대비 빠진 항목", "status": "done", "summary": {"missing": N}, "items": [{"label", "title"}]}`(작성자 목차의 `rfp_ref` 또는 `rfp.overlap` ≥ 0.5로 대응 못 한 RFP 항목, 목차 origin이 rfp이면 0건)
  - `outline_checks.unmapped_check(requirements, unmapped) -> dict` — `{"id": "outline_requirements", "title": "목차에 연결하지 못한 요구사항", "status": "done", "summary": {"unmapped": N}, "items": [{"id", "text"}]}`
- [ ] **Step 1: 실패 시험** — `test_requirement_map_accepts_only_known_leaves`, `test_requirement_map_falls_back_to_overlap_when_model_fails`, `test_mapping_runs_once_per_outline_signature`(두 번째 작업에서 모델 호출 없음), `test_unit_prompt_uses_leaf_requirements`, `test_ruleset_draft_groups_by_level_one_under_100`, `test_rfp_missing_check_lists_uncovered_rfp_items`, `test_unmapped_check`, `test_coverage_works_with_outline_units`(대응표 `section_key`가 단위 키)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline_requirements.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령과 `pytest tests -q -k authoring` PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 4: 요구사항·배점 목차 연결과 목차 점검`

### Task 5: 워드 — 잎 산문·목차 제목 렌더·쪽수 점검

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`_write_unit` 목차 단위 프롬프트·출력 토큰, `_finish_units` 문서에 목차·쪽수 점검)
- Modify: `services/api/src/daon2_user_api/authoring/docx_render.py` (`render_document`: 문서에 `outline`이 있으면 2·3단계 제목)
- Modify: `services/api/src/daon2_user_api/authoring/outline_checks.py`
- Test: `services/api/tests/test_authoring_outline_docx.py`, `services/api/tests/test_docx_render.py`

**Interfaces:**
- Consumes: 작업 1 `outline_units`·`ancestors`·`outline_labels`, 작업 4 연결
- Produces:
  - 목차 단위 프롬프트: `[절]` = 상위 경로 `"Ⅲ. 기술 부문 > Ⅲ-1 시스템 구성"`, `[작성할 소목차]` = 잎 제목, 부분이 여럿이면 목적에 `"(2/3부분, 앞부분에 이어 씁니다. 제목을 다시 쓰지 마세요)"`. 출력 토큰 `min(3600, max(400, target_chars * 2))`(목차 단위만, 다른 단위는 지금 1800)
  - 문서 섹션에 `"outline_key"`, `"part"`, 문서에 `"outline": [{"key", "level", "title"}]`(목차 세션만)
  - `docx_render.outline_headings(outline, section, previous_key: str | None) -> list[tuple[int, str]]` — 잎의 첫 부분 앞에서 바뀐 2단계 상위(제목 2)·잎(2단계 잎은 제목 2, 3단계 잎은 제목 3). 1단계 잎은 장 제목만. `render_document`의 목차(TOC) 줄에 2단계 제목 포함. 문서에 `outline`이 없으면 지금 그대로(같은 바이트)
  - `outline_checks.docx_length_check(document, alloc: Mapping[str, int], labels) -> dict` — `{"id": "docx_length", "title": "쪽수 점검", "status": "done", "summary": {"target_pages", "actual_pages", "issues"}, "items": [{"location", "target_pages", "actual_pages"}]}`, 잎과 전체에서 |실제 − 목표| / 목표 > 0.10인 것만. 다시 쓰지 않음
- [ ] **Step 1: 실패 시험** — `test_docx_leaf_prompt_has_path_and_part`, `test_docx_outline_unit_output_tokens_raised`, `test_document_sections_carry_outline_key`, `test_render_outline_headings_levels`(제목 1 → 제목 2 → 제목 3 순, 부분 2에는 제목 없음), `test_render_without_outline_same_bytes`, `test_docx_length_check_warns_beyond_10_percent`(목표 10쪽, 실제 16,800자 → 경고 / 15,600자 → 없음), `test_docx_outline_pipeline_completes_100_page_outline`(가짜 모델, 잎 40개 × 2.5쪽, 단위 수·완료)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline_docx.py tests/test_docx_render.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령과 `pytest tests -q -k "docx or authoring"` PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 5: 워드 잎 산문·목차 제목·쪽수 점검`

### Task 6: 근거 불일치 표시(flagged)와 확인 필요 목록

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`_write_unit` 상태, `generate_units` 멈춤 조건, 앞 단위 요약에 flagged 포함)
- Modify: `services/api/src/daon2_user_api/authoring/session.py` (`resume`, `edit_unit`, `redo_unit`이 flagged 처리)
- Modify: `services/api/src/daon2_user_api/authoring/outline_checks.py`
- Test: `services/api/tests/test_authoring_flagged.py`

**Interfaces:**
- Consumes: 작업 1 `outline_labels`
- Produces:
  - 단위 상태 `"flagged"`: 목차 세션에서 `_write_unit`이 지금 `needs_review`를 낼 자리에 `flagged`(warnings 그대로). `generate_units`는 flagged에 멈추지 않는다. `resume`은 flagged를 그대로 둔다(막지 않음). `edit_unit`이 근거 경고 문단을 고치면 `done`·잠금(지금 규칙)
  - `outline_checks.flagged_check(session) -> dict` — `{"id": "flagged_review", "title": "확인 필요 장표", "status": "done", "summary": {"items": N}, "items": [{"location", "unit_key", "slide_no": int|None, "title", "codes": [str]}]}`. 워드 위치 `"Ⅲ-1 시스템 구성"`, 장표 위치 `"Ⅲ-1 · 5/15"`(장표 항목은 작업 7의 `unit["slides"][i]["flags"]`에서). `_finish_units`가 목차 세션에서 추가
- [ ] **Step 1: 실패 시험** — `test_grounding_mismatch_flags_and_continues`(단위 2개, 첫째 불일치 → flagged, 둘째 작성, 세션 completed, 멈춤 없음), `test_old_session_mismatch_still_pauses`(outline_meta 없음 → needs_review 멈춤), `test_terms_session_mismatch_still_pauses`, `test_resume_keeps_flagged`, `test_edit_flagged_unit_clears_flag`, `test_flagged_check_lists_location`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_flagged.py tests/test_authoring_agent.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 6: 근거 불일치 표시·확인 필요 목록`

### Task 7: PPT 장표 기획·장표 작성·장표 다시 쓰기

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/storyline.py`
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`generate_units`: PPT 목차 단위는 `_write_outline_slides`)
- Modify: `services/api/src/daon2_user_api/authoring/session.py` (`redo_slide`, `replan_unit`, `resume`의 실패 장표)
- Modify: `services/api/src/daon2_user_api/authoring/service.py` (`control`: `redo` + slide_no, `replan`)
- Modify: `services/api/src/daon2_user_api/studio_v2_routes.py` (`ControlBody`), `scripts/build-studio-v2-contract.mjs`, `apps/web/lib/studio-v2-api.js` (`controlAuthoringSession`의 `slideNo`)
- Test: `services/api/tests/test_authoring_storyline.py`

**Interfaces:**
- Consumes: ③ `slide_plan`의 `VISUALS`·`SLIDE_TYPES`·`HEADLINE_MAX`·`MAX_RUN`·`slide_shape`·`_budget_issues`·`_unsupported_numbers`·`_drop_pending`·`_coerce`·`_clip`·`_is_meta_headline`·`_numbers`, `_business_name`, `check_anchors`, 작업 1 `SLIDE_BATCH`·`outline_labels`, 작업 6 flagged
- Produces (`storyline.py`):
  - `STORYLINE_TYPES`, `STORYLINE_SCHEMA = {"slides": [{"slide_no": int, "headline": str, "type": str, "purpose": str, "needs": str}]}`
  - `storyline_prompt(unit, *, label: str, overview: str, glossary: list[dict], previous_types: list[str], used_headlines: list[str], style_profile, pattern_counts: Mapping[str, int], violations: Sequence[str] = ()) -> StudioPrompt` — `prompt_version="authoring-storyline-v1"`, `schema_name="authoring_storyline"`
  - `validate_storyline(data, n: int, *, previous_types, used_headlines) -> tuple[list[dict], list[str]]` — 행 `{"slide_no", "headline", "type", "purpose", "needs", "status": "pending", "slide": None, "flags": []}`
  - `fallback_storyline(unit, n: int, previous_types) -> list[dict]` — 유형 cards·steps·compare·grid를 돌려 연속 3장 제한을 지키고, 헤드라인은 잎 제목·목적에서, flags `["STORYLINE_FALLBACK"]`
  - `SLIDE_WRITE_SCHEMA = {"slides": [③ 한 장 모양 + "slide_no"], "terms": [{"term", "value"}]}`, `slide_write_prompt(rows, *, unit, label, overview, glossary, evidence_block: str, violations: Sequence[str] = ()) -> StudioPrompt` — `prompt_version="authoring-slide-write-v1"`, `schema_name="authoring_slide_write"`, ③ `BUDGET_TEXT` 포함
  - `validate_written(data, rows, evidence_texts: Mapping[str, str], body_numbers: set[str]) -> tuple[dict[int, dict], dict[int, list[str]], list[str]]` — (장표 번호 → ③ 한 장, 번호 → 표시 코드, 다시 물을 위반). visual은 기획 유형, 헤드라인은 기획 헤드라인. 코드: `UNKNOWN_REF`(알 수 없는 번호만 버림), `NO_EVIDENCE`(근거 번호 0), `UNSUPPORTED_NUMBER`(③ 규칙대로 cards로), `ANCHOR_MISMATCH`(항목 글을 그 장표 근거 구간에 `check_anchors`), `slide_overflow`(예산 넘친 글을 `_clip`). 항목 수가 유형 범위 밖이면 `_coerce`(나누지 않음)
  - `merge_glossary(glossary, terms) -> list[dict]`, `slide_paragraphs(slides: list[dict]) -> list[dict]`(헤드라인·"제목: 설명" 문단과 refs — 기존 대응표·근거 무결성 점검용), `business_overview(session) -> str`
- Produces (파이프라인·세션):
  - `_write_outline_slides(ctx, current, template, unit, pack, reference_sources, ref_offset) -> dict` — 기획이 비었으면 기획(위반 있으면 1회 다시 묻기, 그래도 안 되면 `fallback_storyline`), 대기 장표를 3장씩: 자료 계획·수집(`_gather_unit`, 질문 = 잎 제목 + 헤드라인·needs) → 작성(위반 1회 다시 묻기) → 검사 → 묶음마다 체크포인트(`slides`, `glossary`, 단위 `paragraphs = slide_paragraphs`). 장표 상태 `done`/`flagged`, 묶음 호출 실패는 그 장표 `failed`로 두고 다음 묶음 계속. 단위 상태 = 실패 장표가 있으면 `failed`, 표시가 있으면 `flagged`, 아니면 `done`. 패턴 유형 수는 ③ `_compose_slides`와 같이 `load_template` 정보에서
  - `session.redo_slide(session, key, slide_no) -> dict`(멈춤 상태, 잠기지 않은 단위, 그 장표만 대기), `session.replan_unit(session, key) -> dict`(기획·장표 비움). `resume`은 실패 장표를 대기로
  - `ControlBody.action` 패턴에 `replan`, `ControlBody.slide_no: int | None = Field(None, ge=1, le=300)`. `control("redo", unit_key, slide_no)` → `redo_slide`, slide_no 없으면 지금 `redo_unit`
- [ ] **Step 1: 실패 시험** — `test_storyline_exact_count_and_runs`(4장 요청에 5장 → 위반, 앞 잎 마지막 2장 cards + cards 시작 → 위반), `test_storyline_rejects_meta_and_duplicate_headlines`, `test_storyline_fallback_after_reask_flags`, `test_slide_write_keeps_planned_headline_and_type`, `test_slide_write_no_split_clips_and_flags_overflow`, `test_slide_write_unsupported_number_becomes_cards_and_flags`, `test_slide_write_anchor_mismatch_flags`, `test_glossary_first_wins_and_2kb_limit`, `test_business_overview_limit`, `test_outline_pptx_generation_saves_each_batch`(잎 7장 → 체크포인트 3번, 둘째 잎 프롬프트에 첫 잎 용어집), `test_failed_batch_marks_slides_failed_and_pauses_after`, `test_redo_slide_rewrites_only_that_slide`, `test_replan_unit_clears_storyline`, `test_control_redo_with_slide_no_and_replan`, 계약 시험
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_storyline.py tests/test_studio_v2_contract.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces, `node scripts/build-studio-v2-contract.mjs`
- [ ] **Step 4: 통과 확인** — 같은 명령과 `pytest tests/test_slide_plan.py -q` PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 7: PPT 장표 기획·장표 작성`

### Task 8: PPT 덱 조립(장수 고정)·장표 점검 위치

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/storyline.py` (`assemble_deck`)
- Modify: `services/api/src/daon2_user_api/authoring/slide_plan.py` (`fit_plan`·`fit_and_check`에 `split`)
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`_finish_units`: 목차 PPT 세션은 `_compose_outline_deck`)
- Test: `services/api/tests/test_authoring_outline_deck.py`, `services/api/tests/test_slide_plan.py`

**Interfaces:**
- Consumes: 작업 1 `fixed_pages`·`outline_labels`, 작업 7 단위 `slides`, ③ `render_checked`·`slide_check`·`cleanup_check`·`old_text_banned`·`load_template`
- Produces:
  - `assemble_deck(outline, units, *, title: str, business: str) -> tuple[list[dict], list[str]]` — (③ 한 장 목록, 장마다 위치 `"표지"`·`"목차"`·`"Ⅲ"`·`"Ⅲ-1 · 5/15"`). 순서: 표지(헤드라인 = 사업명, 없으면 문서 제목) → 목차(`agenda`, 1단계 제목 8개씩. 1단계가 3개 미만이면 2단계 제목까지 8개 안에서, 그래도 3개 미만이면 `text`) → 1단계마다 장 구분(`section`) → 그 아래 잎 장표 순. 장 수 = 고정 쪽(제외 포함 전부 그림) + 잎 장표
  - `fit_plan(..., split: bool = True)`, `fit_and_check(..., split: bool = True)` — split False면 줄이기(모델 1회)·내장 틀 바꾸기만, `_relieve`·`_break_runs`를 쓰지 않아 장 수가 그대로. 기본값은 지금 동작
  - `_compose_outline_deck(ctx, session, template, document, pack, knowledge, reference_sources) -> tuple[list[dict] | None, list[dict], list[str]]` — 틀 → 고정 Daon2 테마 순(서버 구성 대체 없음), 둘 다 실패면 `(None, [], [])` + 세션 경고 `SLIDE_COMPOSE_UNAVAILABLE`. 남은 `overflow` 점검은 코드 `slide_overflow`로, 모든 `slide_check` 항목에 `"location"`. 작성 장표의 `slide_overflow` 표시도 같은 목록에. 조립 장 수가 `sum(alloc) + 센 고정 쪽 + 제외된 고정 쪽`과 다르면 경고 `SLIDE_COUNT_MISMATCH`. `document["slides"]`, `document["outline"]` 저장
- [ ] **Step 1: 실패 시험** — `test_assemble_deck_order_cover_agenda_dividers_leaves`, `test_deck_length_equals_target_when_counted`(목표 20, 1단계 3개 → 1 + 1 + 3 + 15 = 20), `test_excluded_cover_toc_not_counted`(excludes cover·toc, 목표 20 → 잎 17장, 덱 1 + 1 + 3 + 17 = 22장), `test_agenda_spans_two_slides_and_count_matches`, `test_outline_fit_never_splits_and_marks_slide_overflow`(넘치는 표 장표 → 장 수 그대로, 코드 slide_overflow), `test_fit_plan_default_still_splits`, `test_slide_check_items_have_outline_location`, `test_old_pptx_session_uses_compose_slides`, `test_outline_deck_renders_120_slides`(가짜 장표 120장, python-pptx로 다시 열어 120장)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline_deck.py tests/test_slide_plan.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령과 `pytest tests/test_authoring_pipeline_slides.py -q` PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 8: PPT 덱 조립·장수 고정`

### Task 9: 오래 걸리는 작성 — 진행 문구·남은 시간·작업 이어 걸기·취소 전파

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_v2_generation.py` (`GenerationResult.next_step`)
- Modify: `services/api/src/daon2_user_api/studio_v2_queue.py` (`chain`)
- Modify: `services/api/src/daon2_user_api/studio_v2_worker.py` (`_process`)
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`__init__`의 `clock`, `generate_units` 이어 걸기·진행)
- Modify: `services/api/src/daon2_user_api/authoring/outline_pages.py` (`progress_text`)
- Test: `services/api/tests/test_authoring_long_run.py`, `services/api/tests/test_studio_v2_worker_chain.py`, `services/api/tests/test_studio_v2_postgres_integration.py`(DB 있을 때)

**Interfaces:**
- Produces:
  - `GenerationResult.next_step: str | None = None`
  - `PostgresStudioV2Queue.chain(job, worker_id, *, settings: Mapping[str, object]) -> bool` — 한 거래: 출력 행·작업 행 잠금(`FOR UPDATE`) → `cancel_requested`면 작업 `cancelled`·출력 동기화 후 False → 아니면 작업 `completed`, 같은 `request_json`에 settings만 바꾼 새 작업(`job_id = opaque("svj", job.job_id, "chain")`, state queued) 넣기, 출력 `status='queued'`, True
  - 작업자: `add_revision` 뒤 `result.next_step`이 있으면 `finish` 대신 `chain`, 제목 갱신 건너뜀
  - `AuthoringPipeline(..., clock: Callable[[], float] = time.monotonic)`, `CHAIN_SECONDS = 600`. `generate_units`(목차 세션)는 잎(워드는 단위) 끝마다 경과를 보고, 넘고 대기 단위가 남았고 멈춤 요청이 없으면 `GenerationResult(content={**current, "language": "ko", "warnings": []}, generated_with=…, next_step="generate")`(상태 generating 유지)
  - `progress_text(label: str, title: str, done_in_unit: int, unit_total: int, done: int, total: int, eta_minutes: int | None, *, fmt: str) -> str` — Global Constraints 문구(남은 시간 없으면 뒷부분 생략)
  - 세션 `progress = {"text", "done", "total", "eta_minutes", "recent_seconds": [최근 10개]}` — 체크포인트마다 함께 저장, `ctx.progress(5 + 85 * done // total, text)`
- [ ] **Step 1: 실패 시험** — `test_long_run_chains_after_limit_and_next_job_continues`(가짜 시계, 첫 작업 잎 2개 뒤 next_step, 둘째 작업이 남은 잎부터), `test_no_chain_when_finished_or_paused`, `test_progress_text_and_eta`(`"Ⅲ-1 시스템 구성 방안 · 장표 5/15 · 전체 37/120 · 남은 약 12분"`), `test_progress_saved_with_checkpoint`, `test_worker_chain_enqueues_next_job_and_keeps_output_queued`(`test_studio_research.py`의 FakeQueue 방식), `test_cancel_between_chained_jobs_stops_chain`(chain이 False → 새 작업 SQL 없음, 작업 cancelled), `test_queue_chain_sql`(가짜 연결에 `INSERT INTO studio_v2_jobs`와 출력 `status='queued'`), DB 통합 `test_chained_authoring_job_runs_and_cancel_clears_queue`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_long_run.py tests/test_studio_v2_worker_chain.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령, `pytest tests/test_studio_v2_queue_chat_edit.py tests/test_studio_research.py -q` PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 9: 진행 문구·작업 이어 걸기·취소 전파`

### Task 10: 멈춘 상태에서 목차 바꾸기

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/session.py` (`outline_tree_impact`, `apply_outline_tree`)
- Modify: `services/api/src/daon2_user_api/authoring/service.py` (`outline`)
- Modify: `services/api/src/daon2_user_api/studio_v2_routes.py` (`OutlineBody`), `scripts/build-studio-v2-contract.mjs`, `apps/web/lib/studio-v2-api.js` (`updateAuthoringOutline`의 `outline`)
- Test: `services/api/tests/test_authoring_outline_review.py`

**Interfaces:**
- Consumes: 작업 1 `validate_outline`·`allocate`·`outline_units`·`plan_from_outline`
- Produces:
  - `outline_tree_impact(session, outline) -> list[str]` — 이미 쓴(대기 아님) 잠기지 않은 단위 중 잎이 지워졌거나 제목·쪽수·1단계 상위가 바뀐 단위 키
  - `apply_outline_tree(session, outline) -> dict` — 멈춤 상태만. 정리 → 저장된 형식·목표로 `allocate` → `outline_units(previous_units=…)`(바뀌지 않은 잎·잠긴 단위는 내용 유지, 바뀐 PPT 잎은 기획부터), `plan.sections` 다시, `outline_meta.requirements_for = None`(다음 작업이 다시 연결)
  - `OutlineBody.units: list[dict] | None = Field(None, max_length=60)`, `OutlineBody.outline: list[dict] | None = Field(None, max_length=400)` — 둘 중 정확히 하나(아니면 422). `outline`은 목차 세션만, `units`는 지금 동작
- [ ] **Step 1: 실패 시험** — `test_outline_change_while_paused_resets_only_changed_leaves`, `test_outline_change_keeps_locked_unit`, `test_outline_add_leaf_creates_pending_unit_and_remaps`, `test_outline_change_requires_paused`, `test_outline_body_requires_exactly_one`, `test_old_units_outline_change_unchanged`, 계약 시험
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authoring_outline_review.py tests/test_authoring_agent.py tests/test_studio_v2_contract.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces, `node scripts/build-studio-v2-contract.mjs`
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 10: 멈춘 상태 목차 바꾸기`

### Task 11: 화면 — 확인 단계 목차 편집 칸·목표 분량·예상

**Files:**
- Create: `packages/ui/src/authoring-outline.js` (순수 함수), `packages/ui/src/authoring-outline.jsx` (`OutlineEditor`)
- Modify: `packages/ui/src/authoring-wizard.jsx` (`Review`, 시작 화면 목표 분량 선택 없앰), `packages/ui/src/authoring-messages.ko.js`
- Test: `scripts/tests/authoring-outline.test.mjs`, `scripts/tests/authoring-wizard-react.test.mjs`

**Interfaces:**
- Consumes: 작업 3 세션 보기(`outline`, `outline_meta`, `outline_alloc`, `outline_estimate`), `reviewAuthoringSession({outline, targetPages})`
- Produces:
  - `authoring-outline.js`: `moveItem(outline, index, delta)`(하위째 이동), `indent(outline, index)`/`outdent(outline, index)`(1~3단계, 앞 항목보다 2단계 깊어지지 않게), `addAfter(outline, index)`(같은 단계, key 없음, source `user`), `removeItem(outline, index)`(하위째), `renameItem`, `setPages`, `outlineTotals(outline, target, fmt, meta) -> {sum, target, unit, fixed}`, `estimateOutline(outline, target, fmt, meta) -> {pages, calls, minutes}`(서버 `allocate`·`estimate`와 같은 식, 시험 값 공유)
  - `OutlineEditor({ outline, meta, fmt, target, onChange, onTarget })` — 표: 단계 들여쓰기 제목 입력, 쪽수 입력(비우면 나누기 미리보기를 흐리게), 출처 표시(목차 파일/RFP/기본/작성자), 위·아래·들여쓰기·내어쓰기·아래에 추가·삭제 버튼. 위에 합계/목표(`"합계 {sum}장 / 목표 {target}장"`, 워드 "쪽"), 목표 입력(1~300, 기본값 `meta.page_limit` → `session.target_pages` → 합계), 예상 문구. 창 안 스크롤(`max-height` + `overflow:auto`, 페이지 전체 스크롤 없음). 목차 경고(`OUTLINE_FILE_UNUSABLE`, `RFP_OUTLINE_NOT_FOUND`) 안내
  - `Review`: 목차 세션이면 계획 목록 대신 `OutlineEditor`, 확정 때 `{ outline, targetPages, … }`. 목차 세션이 아니면 계획 목록 + 목표 입력(1~70쪽). 시작 화면의 목표 분량 선택·안내는 없앰
- [ ] **Step 1: 실패 시험** — 도우미 시험 `moveItem 하위째`, `indent 한도`, `removeItem 하위째`, `outlineTotals 고정 쪽 포함`, `estimateOutline 서버 예와 같음`(작업 1 `test_estimate_ppt_and_docx` 값). 마법사 시험 `목차 편집 칸: 출처·합계/목표·버튼`, `확정 때 outline·targetPages 보냄`, `RFP 쪽수 제한이 목표 기본값`, `예상 문구(PPT 장·워드 쪽)`, `예전 세션은 예전 계획 목록`, `시작 화면에 목표 분량 선택 없음`, `목차 세션이 아니면 목표 1~70`
- [ ] **Step 2: 실패 확인** — `node --test scripts/tests/authoring-outline.test.mjs scripts/tests/authoring-wizard-react.test.mjs`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS, UI 전체 시험 main과 같은 기존 실패만
- [ ] **Step 5: 커밋** — `WO-N12 작업 11: 확인 단계 목차 편집 칸·목표 분량`

### Task 12: 화면 — 작성 중 목차 트리·다시 쓰기·점검 탭, 설명서

**Files:**
- Modify: `packages/ui/src/authoring-wizard.jsx` (`UnitProgress` 목차 세션 트리, `Result` 점검 탭), `packages/ui/src/authoring-outline.jsx`, `packages/ui/src/authoring-messages.ko.js`
- Modify: `docs/manual/daon-user-manual/index.md` 2-7 + `scripts/build-daon-manuals.py all`
- Test: `scripts/tests/authoring-wizard-react.test.mjs`

**Interfaces:**
- Consumes: 작업 6~10 세션 필드(`progress`, 단위 `outline_key`·`slides`·상태 `flagged`), `controlAuthoringSession({action: "redo", unitKey, slideNo})`·`{action: "replan"}`, `updateAuthoringOutline({outline})`
- Produces:
  - 목차 세션 `UnitProgress`: `progress.text` 표시, 1·2단계로 묶은 트리에서 잎마다 상태(대기·작성 중·완료·확인 필요 = `flagged`), PPT 잎은 장표 목록(번호·헤드라인·상태), 멈춤 상태에서 장표 "다시 쓰기"·잎 "다시 기획"·워드 단위 고치기·다시 쓰기, 목차 바꾸기(`OutlineEditor` 재사용 → 영향 미리보기 → 적용). 예전 세션은 지금 목록
  - `UNIT_LABEL.flagged`, `SLIDE_CODES`에 `slide_overflow`, `slide_check` 항목에 `location`이 있으면 번호 대신 위치
  - 점검 탭: `flagged_review`(위치·코드 목록, "다시 열기 뒤 다시 쓰기" 안내), `outline_rfp_missing`, `outline_requirements`, `docx_length`(목표/실제 쪽), rs-proposal-sections `basis: "outline"`이면 "목차 기준 참고" 표시
  - 설명서 2-7: 목차 파일 고르기, 확인 단계 목차 편집·쪽수·목표 분량(PPT 장·워드 쪽), 표지·목차·장 구분이 장수에 포함되는 규칙, 확인 필요 장표, 멈춤·이어 쓰기·장표 다시 쓰기 단락
- [ ] **Step 1: 실패 시험** — `목차 트리 진행 문구와 잎 상태`, `PPT 잎 장표 목록과 다시 쓰기(slideNo)`, `잎 다시 기획`, `멈춤 상태 목차 바꾸기 보냄`, `점검 탭 flagged_review·outline_rfp_missing·outline_requirements·docx_length`, `slide_overflow 위치 표시`, `예전 세션 진행 목록 그대로`
- [ ] **Step 2: 실패 확인** — `node --test scripts/tests/authoring-wizard-react.test.mjs`
- [ ] **Step 3: 구현** — 위 Interfaces, `python scripts/build-daon-manuals.py all`
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N12 작업 12: 작성 중 목차 트리·점검 탭·설명서`

### Task 13: 전체 시험·배포·실서버 1차·기록(메인이 직접)

- [ ] **Step 1: 전체 시험** — API 전체(기준선 12건 + NextLauncherContractTests 1만), UI 전체(main과 같은 기존 실패만)
- [ ] **Step 2: 병합·배포** — PR Broker 병합. ysna 배포 승인(서버·커밋·영향·확인·되돌리기) 뒤 `api`·`studio-v2-worker`·`web`(필요하면 `document-worker`·`studio-worker`), 이전 이미지 롤백 태그. DB 구조 변경 없음
- [ ] **Step 3: 실서버 1차** — 합성 RFP(제안서 작성 요령 Ⅰ~Ⅴ 3단계 목차, 배점표, "표지·목차는 쪽수에서 제외", 쪽수 제한 120장)와 합성 목차 XLSX를 브라우저 안에서 만들어 올림. ① 목차 파일 → 확인 단계에 출처 "목차 파일", RFP 대비 빠진 항목 점검. ② 목차 파일 없이 RFP 목차 → 목표 기본값 120, 잎 쪽수 일부 지정 → PPT 작성: 진행 문구·남은 시간, 이어 건 작업 생김(`studio_v2_jobs` 행), 멈춤·이어 쓰기, 장표 하나 다시 쓰기, 덱 장수 = 목표(제외 규정 반영), "(계속)" 없음, `slide_check` 위치 표기, 확인 필요 장표 목록. ③ 같은 목차로 워드 100쪽: 글자 수 ÷ 1,500이 ±10% 안 또는 `docx_length` 경고, 제목 1·2·3. ④ 다른 작성 하나를 시작해 작성 중 취소 → 이어 건 작업까지 멈춤. ⑤ 배포 전 완료 문서 내보내기 그대로
- [ ] **Step 4: 정리** — 합성 노트북·소스·작성 결과 삭제, 내용 행 0 확인(`psql -d daon2_user`)
- [ ] **Step 5: 기록** — WORK_STATUS, 설계서 §10(위 "이 계획에서 정한 것" 포함). PR Broker 병합
