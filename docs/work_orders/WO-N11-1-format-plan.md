# WO-N11 ① 출력 형식 정하기 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 문서 작성의 출력 형식을 신산님 원칙대로 하나로 정하고(사용자 지정 → 학습 문서 형식 → 섞이면 묻기), 정한 형식만 내려받게 하며, 작성 문서의 PDF 내려받기를 없앤다.

**Architecture:** 학습 문서는 템플릿마다 정해진 노트북 소스 입력(`reference_proposals`·`base_terms`, 그 밖 템플릿은 새 선택 입력 `style_references`)이다. 답변이 반영될 때 서버가 학습 문서의 파일 확장자로 형식 결정(`format_decision`)과 틀로 쓸 학습 문서(`style_source_version_id`)를 세션에 저장하고, 확인 단계는 형식 하나를 고르게 하며 섞이면 확정을 막는다. 내보내기는 세션의 `output_formats`만 허용한다. ③④가 `style_source_version_id`를 틀로 쓴다.

**Tech Stack:** Python 3.14, FastAPI, PostgreSQL(작성 세션 리비전), React(작성 마법사)

**Spec:** `docs/work_orders/WO-N11-document-style.md` (§5.0a, §5.1, §5.1a 중 노트북 문서 템플릿 입력, §5.5, §7 ①)

**개정(2026-12-01, 신산님 추가 지시):** 문서 템플릿이 제공되면 그 템플릿으로, 없으면 학습 문서로 템플릿을 만들어 쓴다. ①은 노트북 문서 템플릿 입력(`document_template`)과 그 형식 우선순위만 하고, 조직 등록 템플릿·학습 문서로 템플릿 만들기·저장은 ③-0에서 한다. 작업 1은 이미 완료(19ed7b3f), 작업 2·4에 반영

## Global Constraints

- 모든 작성 템플릿(내장 5종 + 조직 템플릿)의 출력 형식 선택지는 `["docx","pptx"]`. 템플릿 기본값은 지금처럼 `["docx"]`
- 출력 형식은 하나만: `output_formats`는 길이 1 목록(기존 저장 형태 호환). 확인 단계 저장·확정에서 길이가 1이 아니면 `AUTHORING_INPUT_INVALID`(422)
- 형식 결정 순서(§5.1): ① 사용자가 확인 단계에서 고른 형식 ①-1 노트북 문서 템플릿(`document_template`)의 형식(.pptx·.potx → pptx, .docx·.dotx → docx) ② 학습 문서 확장자가 모두 `.pptx`면 `pptx`, 모두 `.docx`면 `docx` ③ `.pptx`와 `.docx`가 섞이면 묻는다 ④ 학습 문서가 `.pdf`뿐이면 묻는다 ⑤ 학습 문서가 없거나 pptx·docx·pdf가 하나도 없으면 템플릿 기본값(묻지 않음). 확장자는 대소문자 무시, `.pptx`·`.docx`·`.pdf` 밖의 확장자(`.txt`·`.md`·`.xlsx` 등)는 판단에서 뺀다. PPTX·DOCX가 하나라도 있으면 PDF는 판단에서 뺀다(설계서에 없는 경우, 어울 판단: PDF는 내보낸 사본이라 원본 형식이 우선)
- 묻는 문구(정확히): 섞임 "학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?", PDF뿐 "학습 문서가 PDF뿐입니다. 어떤 형식으로 만들까요?"
- 묻는 경우 사용자가 형식을 고르기 전에는 확정할 수 없다: 서버 `AUTHORING_FORMAT_REQUIRED`(422), 화면은 확정 버튼 비활성 + 위 문구
- 틀로 쓸 학습 문서 `style_source_version_id` = 정한 형식과 같은 확장자의 학습 문서 중 사용자가 고른 순서의 첫 번째, 없으면 `null`. 확인 단계에서 같은 형식의 다른 학습 문서로 바꿀 수 있다(그 형식이 아닌 버전은 `AUTHORING_INPUT_INVALID`)
- 학습 문서 입력 이름: 제안서 2종 `reference_proposals`, 약관 `base_terms`, 그 밖(계약서·일반 문서·조직 템플릿) 새 선택 입력 `style_references`(kind `source_ref`, required false, `max_sources` 5, 질문 "양식으로 삼을 기존 문서를 선택해 주세요."). RFP 원문(`source_input`)은 학습 문서가 아니다
- 노트북 소스 학습 문서 경로(`notebook_references`)는 모든 작성 모드에서 켠다(지금은 에이전트 모드만)
- 노트북 문서 템플릿 입력 `document_template`: 모든 템플릿에 `notebook_references`일 때 `_inputs`가 붙이는 선택 입력(kind `source_ref`, required false, `max_sources` 1, 질문 "문서 템플릿 파일이 있으면 노트북에서 선택해 주세요."). ①에서는 이름이 .pptx·.docx인 노트북 소스만 받는다(.potx·.dotx 업로드는 ③-0). 확장자가 pptx·docx가 아니면 `AUTHORING_INPUT_INVALID`. 문서 템플릿은 학습 문서가 아니다(학습 문서 형식 판단·`style_source_version_id`에 넣지 않음). 같은 버전을 학습 문서와 템플릿에 함께 고르는 것은 허용한다
- 사용자가 확인 단계에서 템플릿과 다른 형식을 고르면 노트북 템플릿은 쓰지 않는다(`template_source_version_id = null`)
- `_inputs`는 템플릿이 같은 키(`style_references`·`document_template`)를 이미 정의했으면 붙이지 않는다
- 지식 서버 문서(`knowledge_ref`)는 학습 문서 형식 판단에 쓰지 않는다(원본 파일 없음)
- 작성 문서(`authored_document`) 내보내기: 세션의 `output_formats`에 든 형식만 허용, PDF는 항상 `EXPORT_FORMAT_UNSUPPORTED`(400). `output_formats`가 없는 예전 문서는 `output_choices` 안의 docx·pptx만 허용
- 이미 완료된 예전 작성 문서는 다시 처리하지 않는다(예전 `output_formats`에 두 형식이 있으면 둘 다 계속 받는다)
- 문구·주석 한국어. 화면 문구는 `packages/ui/src/authoring-messages.ko.js`, 오류 문구는 `packages/ui/src/studio-messages.ko.js`에 둔다
- 시험 기준선: API 기존 실패 12~13건(notification_dispatch_runtime 1, recovery_postgres 2, tts_audio 6, question_answering_postgres 1, runtime_http 2, NextLauncherContractTests 1). Node는 main 기준선 대비 새 실패 0 — 작업 폴더의 `node_modules`가 main 폴더를 통째로 가리키면 `@daon2-user/*`가 main 코드로 풀리므로, 화면 시험 전에 작업 폴더 전용 연결(외부 패키지는 main junction, `@daon2-user/*`만 작업 폴더)로 바꾼다

## Review Focus

1. 학습 문서를 고른 뒤 확인 단계에서 다른 형식을 고르면 틀 학습 문서도 그 형식으로 바뀌어야 한다(PPTX 학습 문서인데 DOCX를 고르면 같은 형식 학습 문서가 없으니 `null`) → Task 2 `test_user_choice_overrides_reference_and_moves_style_source`
2. 예전 세션(이 변경 전에 만든, `format_decision` 없는 세션)도 확인 단계에서 열리고 확정된다 → Task 2 `test_legacy_session_without_decision_still_confirms`
3. RFP 원문이 DOCX이고 참고 제안서가 PPTX면 PPTX로 정해진다(RFP는 학습 문서가 아님) → Task 2 `test_rfp_document_is_not_a_learning_document`
4. 노트북 문서 템플릿이 PPTX인데 학습 문서가 모두 DOCX → PPTX(템플릿이 학습 문서보다 우선), 확인 단계에서 DOCX를 고르면 템플릿은 쓰지 않음 → Task 2 `test_template_format_beats_learning_documents`
5. 이름이 `보고서.PPTX`처럼 대문자 확장자이거나 확장자가 없는 학습 문서 → 대문자는 pptx로, 확장자 없음은 판단에서 뺌 → Task 2 `test_extension_case_and_missing_extension`
6. 완료된 약관을 PPTX로 내려받으면 열리는 PPTX가 나와야 한다(약관·계약서는 지금까지 PPTX가 막혀 있었음) → Task 3 `test_terms_document_exports_pptx`

---

### Task 1: 학습 문서 입력과 템플릿 출력 형식

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/session.py` (`REFERENCE_INPUTS`, `_inputs`, `new_session`, `reference_versions`)
- Modify: `services/api/src/daon2_user_api/authoring/template_data/contract_draft.py`, `insurance_terms_draft.py` (`output.formats`)
- Modify: `services/api/src/daon2_user_api/authoring/org_templates.py` (조직 템플릿 출력 형식)
- Test: `services/api/tests/test_authoring_templates.py`, `services/api/tests/test_authoring_session.py`(없으면 기존 세션 시험 파일)

**Interfaces:**
- Produces: `reference_input_key(template: AuthoringTemplate) -> str` — `REFERENCE_INPUTS.get(template.template_id, "style_references")`. `style_references` 입력은 `REFERENCE_INPUTS`에 없는 템플릿에서 `notebook_references`일 때 `_inputs`가 끝에 붙인다(템플릿 데이터에는 넣지 않음). `reference_versions(template, session)`은 `reference_input_key`로 찾는다
- Produces: `new_session(...)`이 모드와 관계없이 `session["notebook_references"] = True`(인자 `notebook_references=True`일 때)

- [ ] **Step 1: 실패하는 시험**
  - `test_all_builtin_templates_offer_docx_and_pptx`: 내장 5종 `template.output["formats"] == ["docx","pptx"]`, `default == ["docx"]`
  - `test_org_template_formats_widened`: `formats: ["docx"]`로 등록한 조직 템플릿도 세션의 `output_choices == ["docx","pptx"]`
  - `test_style_references_input_offered_for_contract_and_general`: 계약서·일반 문서 세션의 선택 질문에 `key == "style_references"`, `kind == "source_ref"`, `max_sources == 5`, 질문 문구 정확히
  - `test_reference_templates_do_not_get_style_references`: 제안서 2종·약관 세션에는 `style_references`가 없다
  - `test_style_references_become_reference_versions`: 계약서 세션에 `style_references` 버전 2개 답변 → `reference_versions` 두 개, `generation_versions`에 포함
  - `test_notebook_references_in_legacy_mode`: `new_session(..., mode="legacy", notebook_references=True)` → `notebook_references` True
- [ ] **Step 2: 실패 확인** — `PYTHONPATH="src;tests" .venv python -m pytest -q -p no:cacheprovider tests/test_authoring_templates.py tests/<세션 시험>`
- [ ] **Step 3: 구현** — 템플릿 데이터 두 곳 `formats`를 `["docx","pptx"]`로. 조직 템플릿은 등록 정의를 바꾸지 말고 `AuthoringTemplate` 생성 때(`templates.py` 검증 뒤) 출력 선택지를 `["docx","pptx"]`로 맞춘다(기본값은 정의 그대로, 정의 기본값이 pptx만이면 그대로 둔다)
- [ ] **Step 4: 통과 확인** — 위 명령 + `tests/test_authoring_*.py tests/test_rule_consistency.py` 전부
- [ ] **Step 5: 커밋** — "WO-N11 ① 작업 1: 학습 문서 입력(style_references)과 출력 형식 docx·pptx"

### Task 2: 형식 결정과 확인 단계

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/output_format.py`
- Modify: `services/api/src/daon2_user_api/authoring/service.py` (`answers`, `review`, `_view`)
- Modify: `services/api/src/daon2_user_api/studio_v2_postgres.py` (파일 이름 조회 메서드 추가)
- Modify: `services/api/src/daon2_user_api/studio_v2_routes.py` (확인 단계 본문에 `style_source_version_id`, 공개 오류 코드에 `AUTHORING_FORMAT_REQUIRED`)
- Test: `services/api/tests/test_authoring_output_format.py`, 기존 작성 서비스·라우트 시험 파일

**Interfaces:**
- Consumes: Task 1 `reference_input_key`, `reference_versions`
- Produces (`output_format.py`):
  - `reference_files(versions: Sequence[str], filenames: Mapping[str, str]) -> list[dict]` — 사용자가 고른 순서대로 `{"source_version_id", "format"}`, `format`은 `"pptx"|"docx"|"pdf"`(그 밖·확장자 없음·이름 모름은 빼고)
  - `decide(template_default: Sequence[str], files: Sequence[Mapping], template_file: Mapping | None = None) -> dict` — `{"reason": "document_template"|"pptx"|"docx"|"mixed"|"pdf_only"|"template", "needs_choice": bool, "chosen": False}`. `template_file`(`{"source_version_id", "format"}`)이 있으면 `reason "document_template"`, 묻지 않음. (`"template"`은 기존대로 '템플릿 기본값'의 뜻)
  - `style_source(files: Sequence[Mapping], fmt: str) -> str | None`
  - `apply_decision(session: dict, template: AuthoringTemplate, files: Sequence[Mapping], template_file: Mapping | None = None) -> dict` — 세션에 `format_decision`, `reference_files`(최대 15개), `output_formats`(정해지면 `[fmt]`, 묻는 경우 템플릿 기본값 유지), `style_source_version_id`, `template_source_version_id`(템플릿 형식이 정한 형식과 같을 때만)를 넣은 복사본. 사용자가 이미 고른 세션(`format_decision.chosen`)이면 형식은 유지하고 `style_source_version_id`만 다시 계산
  - `FORMAT_QUESTIONS = {"mixed": "학습 문서에 PPTX와 DOCX가 함께 있습니다. 어떤 형식으로 만들까요?", "pdf_only": "학습 문서가 PDF뿐입니다. 어떤 형식으로 만들까요?"}`
- Produces (studio): `source_version_filenames(context: StudioContext, version_ids: Sequence[str]) -> dict[str, str]` — 같은 작업공간·노트북 범위의 `source_versions.canonical_json->>'filename'`
- Produces (세션 보기 `_view`): 키 `format_decision`, `style_source_version_id`, `template_source_version_id`, `reference_files`, `format_question`(묻는 경우 위 문구, 아니면 `null`)
- Produces (`session.py`): `document_template` 입력 주입, 같은 키 중복 가드, `template_version(session) -> str | None`
- Produces (확인 API): `review(..., output_formats, style_source_version_id: str | None = None, confirm)`. `output_formats`를 보내면 `format_decision.chosen = True`이고 `style_source_version_id`는 보낸 값(같은 형식 학습 문서여야 함) 또는 `style_source(files, fmt)`

- [ ] **Step 1: 실패하는 시험** (`test_authoring_output_format.py`, 순수 함수 + 서비스)
  - `test_all_pptx_references_choose_pptx`: 파일 `a.pptx`·`b.pptx` → `output_formats == ["pptx"]`, `needs_choice False`, `style_source_version_id == "sv-a"`
  - `test_all_docx_references_choose_docx`
  - `test_mixed_references_need_choice`: `a.pptx`·`b.docx` → `needs_choice True`, `reason "mixed"`, `format_question`이 섞임 문구 정확히, `output_formats == ["docx"]`(템플릿 기본값 유지)
  - `test_pdf_only_needs_choice`: `a.pdf` → `reason "pdf_only"`, PDF뿐 문구
  - `test_no_references_use_template_default`: 학습 문서 없음 → `reason "template"`, `needs_choice False`, `style_source_version_id is None`
  - `test_pdf_and_pptx_choose_pptx`: `a.pdf`·`b.pptx` → `pptx`(PDF는 PPTX·DOCX와 섞여도 판단에서 뺀다; 묻는 것은 PDF뿐일 때만)
  - `test_extension_case_and_missing_extension`: `보고서.PPTX` → pptx, `memo`(확장자 없음)·`표.xlsx`는 빠짐
  - `test_rfp_document_is_not_a_learning_document`: RFP 대응 제안서에서 `rfp_document` = `rfp.docx`, `reference_proposals` = `old.pptx` → `pptx`
  - `test_user_choice_overrides_reference_and_moves_style_source`: PPTX 학습 문서 세션 확인 단계에서 `output_formats=["docx"]` → `output_formats ["docx"]`, `chosen True`, `style_source_version_id None`; 학습 문서가 `a.pptx`·`b.docx`면 `"sv-b"`
  - `test_review_rejects_two_formats`: `output_formats=["docx","pptx"]` → `AUTHORING_INPUT_INVALID`
  - `test_confirm_blocked_until_format_chosen`: 섞임 세션에서 `confirm=True`, `output_formats` 없음 → `AUTHORING_FORMAT_REQUIRED`(422); 같은 요청에 `output_formats=["pptx"]`면 확정
  - `test_style_source_must_match_format`: `style_source_version_id`가 다른 형식 학습 문서면 `AUTHORING_INPUT_INVALID`
  - `test_decision_recomputed_when_references_answered`: 수집 단계에서 학습 문서를 답하는 `answers` 호출 뒤 세션에 `format_decision` 저장(가짜 studio의 `source_version_filenames`)
  - `test_template_format_beats_learning_documents`: `document_template` = `t.pptx`, 학습 문서 `a.docx` → `output_formats ["pptx"]`, `reason "document_template"`, `template_source_version_id "sv-t"`, `style_source_version_id None`; 확인 단계 `output_formats=["docx"]` → `template_source_version_id None`, `style_source_version_id "sv-a"`
  - `test_document_template_input_offered_and_validated`: 모든 내장 템플릿 세션의 선택 질문에 `document_template`(문구 정확히, `max_sources` 1); `memo.txt`를 고르면 `AUTHORING_INPUT_INVALID`
  - `test_injected_inputs_not_duplicated`: 조직 템플릿이 `style_references`를 직접 정의하면 하나만 있다(작업 1 검토 지적)
  - `test_legacy_session_without_decision_still_confirms`: `format_decision`·`reference_files` 없는 예전 세션에서 `confirm=True`, `output_formats` 없음 → 확정(묻지 않음)
  - `test_source_version_filenames_scoped_to_notebook` (Postgres 시험 관례가 있으면 그 파일에): 다른 노트북·작업공간 버전은 결과에 없다
  - 라우트: `test_review_route_accepts_style_source_version_id`, `AUTHORING_FORMAT_REQUIRED`가 공개 오류 코드로 그대로 나간다
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현** — `answers()`에서 `apply_answers` 뒤, 학습 문서 버전(`reference_versions`)의 파일 이름을 `source_version_filenames`로 읽어 `apply_decision`을 `mutate` 안에서 적용한다. `review()`는 길이 1 검사, 고른 형식 반영, 확정 때 `needs_choice and not chosen`이면 `AUTHORING_FORMAT_REQUIRED`. `format_decision`이 없는 세션은 예전 동작(묻지 않음)
- [ ] **Step 4: 통과 확인** — 새 파일 + `tests/test_authoring_*.py tests/test_studio_v2_*.py`
- [ ] **Step 5: 커밋** — "WO-N11 ① 작업 2: 학습 문서로 출력 형식 정하기와 확인 단계"

### Task 3: 정한 형식만 내려받기, 작성 문서 PDF 없애기

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_v2_types.py:70` (`authored_document` 내보내기 형식에서 `pdf` 빼기)
- Modify: `services/api/src/daon2_user_api/studio_v2_service.py:99-107` (`export`)
- Test: 기존 작성 문서 내보내기 시험 파일(`tests/test_studio_v2_export*.py` 등)

**Interfaces:**
- Consumes: Task 2의 세션 `output_formats`
- Produces: `export()` 규칙 — 작성 문서는 `content["output_formats"]`(없으면 `output_choices`) 안의 형식만, `pdf`는 항상 `EXPORT_FORMAT_UNSUPPORTED`(400). 다른 산출물 종류의 PDF 내보내기는 그대로

- [ ] **Step 1: 실패하는 시험**
  - `test_authored_document_exports_only_chosen_format`: `output_formats ["pptx"]` 문서 → pptx 200, docx·pdf 400 `EXPORT_FORMAT_UNSUPPORTED`
  - `test_authored_document_pdf_always_rejected`: `output_formats ["docx"]` 문서 pdf → 400
  - `test_old_document_with_two_formats_exports_both`: 예전 `output_formats ["docx","pptx"]` → 둘 다 200
  - `test_old_document_without_output_formats_uses_choices`: `output_formats` 없음, `output_choices ["docx"]` → docx 200, pptx 400
  - `test_terms_document_exports_pptx`: 약관 형태(`style "terms"`, 조 제목) 완료 문서를 `output_formats ["pptx"]`로 내보내면 python-pptx로 열리고 슬라이드에 조 제목이 있다
  - `test_other_types_keep_pdf_export`: 기존에 PDF를 내보내던 다른 산출물 종류 하나가 그대로 200
  - 기존 시험 중 작성 문서 PDF 내보내기를 기대하던 것은 이번 결정(신산님 2026-12-01 PDF 없앰)에 맞춰 400 기대로 고친다 — 시험 이름에 남겨 의도를 보인다
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 내보내기·작성 관련 시험 파일 전부
- [ ] **Step 5: 커밋** — "WO-N11 ① 작업 3: 작성 문서는 정한 형식만 내려받기, PDF 없앰"

### Task 4: 화면(확인·완료 단계)과 설명서

**Files:**
- Modify: `packages/ui/src/authoring-wizard.jsx` (`Review`: 형식 단일 선택·기본값·질문 문구·틀 학습 문서 바꾸기, `Result`: 다운로드 버튼)
- Modify: `packages/ui/src/authoring-messages.ko.js`, `packages/ui/src/studio-messages.ko.js`(`AUTHORING_FORMAT_REQUIRED` 문구)
- Modify: 작성 문서 PDF 내보내기를 부르는 다른 화면이 있으면 그곳(`packages/ui/src/studio-panel.jsx` 등, `authored_document`·`"pdf"`로 찾는다)
- Modify: 확인 요청을 보내는 클라이언트(`apps/web/lib/`의 작성 세션 API, 데스크톱 브리지에 같은 함수가 있으면 함께)에 `styleSourceVersionId`
- Modify: `docs/manual/daon-user-manual/index.md` 2-7 문서 작성(학습 문서 형식 원칙 3줄), `apps/web/public/manual/daon-user-manual.md` 같은 내용. 설명서 PDF는 기존 생성 방식(WO-UM1)이 있으면 다시 만들고, 못 만들면 보고서에 적는다
- Test: `scripts/tests/`의 작성 마법사 시험 파일(없으면 `authoring-wizard.test.mjs` 새로)

**Interfaces:**
- Consumes: Task 2 세션 보기 키(`format_decision`, `format_question`, `style_source_version_id`, `reference_files`), 확인 요청 `output_formats`(길이 1)·`style_source_version_id`

- [ ] **Step 1: 실패하는 시험**
  - `확인 단계 형식은 하나만 고른다`: 라디오 2개(DOCX·PPTX), 하나를 고르면 다른 하나 해제, `onConfirm`에 `outputFormats` 길이 1
  - `학습 문서로 정한 형식이 미리 선택된다`: `format_decision.reason "pptx"` 세션 → PPTX 선택됨
  - `섞이면 질문을 보이고 고르기 전에는 확정할 수 없다`: `needs_choice True`, `chosen False` → 섞임 문구가 보이고 확정 버튼 비활성, 라디오를 고르면 활성
  - `사용할 모양 표시`: 노트북 템플릿이 쓰이면 "문서 템플릿: <파일 이름>", 아니면 학습 문서로 정함 — 같은 형식 학습 문서가 2개면 선택 목록(파일 이름)이 보이고 바꾼 값이 `onConfirm`의 `styleSourceVersionId`로 간다, 1개면 "학습 문서 <파일 이름>으로 템플릿을 만듭니다.", 0개면 "이 형식의 템플릿·학습 문서가 없어 기본 서식으로 만듭니다." (조직 템플릿·저장 템플릿 표시는 ③-0)
  - `완료 화면은 고른 형식 버튼 하나만`: `output_formats ["pptx"]` → "PPTX 내려받기" 하나, PDF 버튼 없음
  - `예전 문서는 저장된 형식 모두`: `output_formats ["docx","pptx"]` → 버튼 2개, PDF 없음
- [ ] **Step 2: 실패 확인** — `node --test scripts/tests/<파일>.test.mjs`(작업 폴더 전용 연결로)
- [ ] **Step 3: 구현** — 문구는 Global Constraints의 질문 문구 그대로. 설명서 2-7: "학습 문서(참고 제안서·기준 약관·양식 문서)가 모두 PPTX면 PPTX, 모두 DOCX면 DOCX로 만듭니다. 두 형식이 섞이거나 PDF뿐이면 확인 단계에서 형식을 고릅니다. 작성 문서는 PDF로 내려받지 않습니다(필요하면 내려받은 PPTX·DOCX를 PDF로 바꿉니다)."
- [ ] **Step 4: 통과 확인** — 바꾼 화면 시험 + 관련 시험 파일(`scripts/tests/*authoring*`, `*studio*`)
- [ ] **Step 5: 커밋** — "WO-N11 ① 작업 4: 확인 단계 형식 하나 고르기와 완료 화면 다운로드"

### Task 5: 전체 시험·배포·실서버 1차·기록

- [ ] **Step 1: 전체 시험** — API 전체(기준선만 실패), Node 전체(main 기준선 대비 새 실패 0, 작업 폴더 전용 연결)
- [ ] **Step 2: 병합·배포** — PR Broker 병합. ysna 배포 승인 받은 뒤 `api`·`studio-v2-worker`·`web`(작성 세션·내보내기·화면). 이전 이미지 롤백 태그
- [ ] **Step 3: 실서버 1차(어울 직접)** — 합성 문서(브라우저 안 생성기, 개인정보 없음)로 노트북 하나에 PPTX 학습 문서·DOCX 학습 문서를 올린다. ① 참고 제안서 PPTX만 → 확인 단계 PPTX 선택됨 ② 약관 기준 DOCX → DOCX ③ 일반 문서에 양식 PPTX·DOCX 둘 → 섞임 문구·확정 막힘·고르면 확정 ④ PPTX 학습 문서인데 DOCX를 고르면 그대로 ⑤ 완료 화면 버튼 하나, PDF 내보내기 요청 400. 작성 생성(모델 호출)은 한 건만 끝까지
- [ ] **Step 4: 정리** — 합성 노트북 삭제, 관련 행 0
- [ ] **Step 5: 기록** — WORK_STATUS, 설계서 §10 구현 기록. PR Broker 병합
