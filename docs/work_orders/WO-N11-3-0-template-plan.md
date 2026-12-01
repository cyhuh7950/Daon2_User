# WO-N11 ③-0 문서 템플릿 준비 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 문서 작성에 쓸 문서 템플릿을 정한다 — 노트북 템플릿 → 조직 템플릿 → 같은 학습 문서로 전에 만든 템플릿 → 학습 문서로 새로 만들어 저장 → 고정 서식 순서. 템플릿 파일(.potx·.dotx) 업로드, 조직 템플릿 관리, 작업공간 템플릿 목록을 함께 만든다.

**Architecture:** 템플릿 파일은 새 표 `document_templates`(마이그레이션 0091)와 객체 저장소 새 영역 `template`에 둔다. 학습 문서에서 내용을 지운 템플릿을 만드는 순수 모듈(`template_maker.py`)이 python-pptx·python-docx로 슬라이드·본문·옛 글자·속성을 지우고 레이아웃·스타일 사용 정보를 남긴다. 확인 단계(API)는 쓸 템플릿을 미리 정해 보이고(`template_choice`), 작성 작업자는 생성 시작 때 "새로 만들기"면 템플릿을 만들어 저장한다. ③·④가 `template_choice`로 실제 틀을 쓴다.

**Tech Stack:** Python 3.14, python-pptx 1.0.2·python-docx 1.2.0·lxml(⓪에서 추가됨), PostgreSQL(RLS), MinIO 객체 저장소, FastAPI, React(설정 화면·작성 마법사)

**Spec:** `docs/work_orders/WO-N11-document-style.md` (§5.1a, §5.1의 템플릿 우선 줄, §5.3 2·3-1, §5.4 지우기 규칙, §5.5 관리 화면, §7 ③-0)

## Global Constraints

- 템플릿을 쓰는 순서(고른 출력 형식과 같은 형식만, §5.1a): ① 노트북 문서 템플릿(`document_template`) ② 조직 기본 템플릿(형식마다 하나) ③ 같은 학습 문서(원본 sha256이 같음)로 전에 만든 템플릿 ④ 학습 문서(`style_source_version_id`)로 새로 만들어 저장 ⑤ 고정 서식
- `template_choice` 모양(세션, 정확히): `{"origin": "notebook"|"org"|"saved"|"generate"|"none", "format": "pptx"|"docx", "template_id": str|None, "source_version_id": str|None, "name": str}`
- 출처 화면 이름(정확히): notebook "노트북 템플릿", org "조직 템플릿", saved·generate "학습 문서로 만든 템플릿", none "고정 서식"
- 만든 템플릿 이름(정확히): `"<학습 문서 파일 이름에서 확장자를 뺀 것> 기반 템플릿"`. 같은 이름이 있어도 그대로 저장(템플릿 id로 구분)
- 템플릿 파일: .pptx·.potx·.docx·.dotx, 25MiB 이하, ⓪의 `check_office_package` 안전 검사(매크로·외부 관계·DOCTYPE·한도) 통과. .potx·.dotx는 본 파트 콘텐츠 형식이 `application/vnd.openxmlformats-officedocument.presentationml.template.main+xml`·`application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml`. 만든 템플릿 파일은 .pptx·.docx로 저장(라이브러리 호환)
- 템플릿 만들기(학습 문서 → 템플릿, §5.3 2·3-1, §5.4)
  - PPTX: 슬라이드·발표자 노트·메모(comments)·사용자 지정 속성 지우기, 문서 속성(제목·작성자·회사·키워드·설명·마지막 수정자)은 빈 값. 마스터·레이아웃의 자리표시자가 아닌 글 상자 글자와 바닥글·날짜·슬라이드 번호 자리표시자의 고정 글자 지우기. 그림·도형·배경·테마는 유지
  - DOCX: 본문을 모두 지우고 마지막 `w:sectPr`만 남김. 머리말·꼬리말은 그림(`w:drawing`·`w:pict`)·필드(`w:fldSimple`·`w:fldChar`·`w:instrText`)가 든 런은 남기고 글자 런(`w:t`)은 지움. 메모·변경 내용 추적(`w:ins`·`w:del`)·사용자 지정 XML·사용자 지정 속성 지우기, 문서 속성 빈 값. 스타일·번호 정의(numbering)·쪽 설정 유지
  - 템플릿 정보 `info`: PPTX `{"layouts": [{"name", "used": 지우기 전 사용 횟수}]}`, DOCX `{"styles": [{"style_id", "name", "used"}]}`, 공통 `{"removed_texts": [최대 50개, 각 120자], "kept_pictures": 개수}`. 직렬화 8KiB 이하
- 저장소: 표 `document_templates`, 객체 키 `{tenant}/{workspace}/template/{object_id}`(조직 템플릿의 workspace 자리는 `org-templates`), 객체 영역 `template`을 `ObjectKeyPolicy`의 허용 영역에 추가. 읽을 때 sha256·크기를 확인
- 권한: 조직 템플릿 올리기·바꾸기·지우기·조직 기본으로 올리기는 시스템 관리자만(`settings.system_admin_user_ids`, 기존 `_admin()`와 같게, 아니면 403). 작업공간 템플릿 목록·내려받기는 작업공간 보기 권한, 이름 바꾸기·지우기는 편집 권한. 모든 쓰기는 감사 기록(`audit_store.append`)
- 템플릿 파일로 올린 노트북 소스(.potx·.dotx)는 글자 색인·질문 근거·문체 표본에 쓰지 않고 템플릿으로만 쓴다(글자가 없어도 준비 실패가 아니다). .pptx·.docx 소스는 지금처럼 처리하고 템플릿으로도 고를 수 있다
- 제공된 템플릿(노트북·조직)은 원본 그대로 저장하고, 쓸 때마다 옛 글자를 지우는 일(§5.1a)은 ③·④가 렌더링 직전에 `make_template`을 다시 불러 한다(이번 단계는 함수만 제공)
- 만들기·저장이 실패하면 작성은 멈추지 않는다: `template_choice.origin`을 `"none"`으로 두고 세션 경고 `TEMPLATE_UNAVAILABLE`을 남긴다
- 시험 기준선: API 기존 실패 12건(notification_dispatch_runtime 1, recovery_postgres 2, tts_audio 6, question_answering_postgres 1, runtime_http 2)과 Next CLI 없는 작업 폴더의 NextLauncherContractTests 1. Node는 main 기준선 대비 새 실패 0(작업 폴더 전용 `node_modules`; braces·iOS Podfile·테마 hydration·CRLF 체크아웃의 l10n 시험은 작업 폴더 환경 산물). ysna DB 확인은 반드시 `psql -d daon2_user`

## Review Focus

1. 학습 문서 머리말·마스터에 옛 고객명·사업명이 있으면 만든 템플릿에 남지 않는다(글자 런·자리표시자 아닌 글 상자) → Task 1 `test_generated_templates_contain_no_old_text`(템플릿 XML 전체에서 옛 문구 0회)
2. 매크로·외부 그림이 든 .potx·.dotx를 템플릿으로 올리면 거부(조직 템플릿 올리기도 같은 검사) → Task 2 `test_template_upload_rejects_macro_and_external`, Task 3 `test_org_template_upload_runs_package_check`
3. 같은 학습 문서로 두 번 작성하면 템플릿은 한 번만 만든다(동시에 두 작업이 만들어도 하나만 남음) → Task 3 `test_save_generated_is_idempotent_by_digest`, Task 4 `test_second_generation_reuses_saved_template`
4. 조직 기본 템플릿을 바꾸면 이전 기본은 기본이 아니게 되고, 지운 템플릿은 다음 작성에서 고르지 않는다(이미 고른 세션은 생성 때 다시 확인해 없으면 다음 순서) → Task 3 `test_one_org_default_per_format`, Task 4 `test_deleted_template_falls_back_at_generation`
5. 다른 작업공간의 작업공간 템플릿·다른 테넌트의 조직 템플릿은 목록·내려받기·선택 어디에서도 보이지 않는다 → Task 3 `test_templates_scoped_by_tenant_and_workspace`, Task 5 `test_template_routes_enforce_scope`

---

### Task 1: 학습 문서로 템플릿 만들기(순수 모듈)

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/template_maker.py`
- Test: `services/api/tests/test_template_maker.py`

**Interfaces:**
- Produces:
  - `TemplateResult` dataclass(frozen): `content: bytes`, `format: str`, `info: dict`
  - `make_template(content: bytes, fmt: str) -> TemplateResult` — `fmt`는 `"pptx"|"docx"`. 먼저 `check_office_package(content, fmt)`(거부는 `SourceRejected` 그대로), .potx·.dotx 본 파트 콘텐츠 형식이면 일반 형식으로 바꿔 연 뒤 Global Constraints 지우기 규칙 적용, .pptx·.docx 바이트를 돌려준다
  - `template_info_bytes(info: dict) -> int`(시험용 크기 확인)

- [ ] **Step 1: 실패하는 시험** (시험 픽스처는 python-pptx·python-docx로 시험 안에서 만든다)
  - `test_pptx_template_drops_slides_notes_comments_and_props`: 슬라이드 3장·노트·제목/작성자 속성이 있는 덱 → 결과를 python-pptx로 열면 슬라이드 0장, `core_properties.title == ""`, `author == ""`, 노트 파트 없음, 레이아웃 수는 원본과 같음
  - `test_pptx_master_fixed_text_removed_pictures_kept`: 마스터에 글 상자 "한빛공사 제안" + 로고 그림, 레이아웃 바닥글 자리표시자에 "2024 한빛" → 결과 마스터·레이아웃 XML에 두 문구 없음, 그림 개수 유지, `info["removed_texts"]`에 두 문구, `info["kept_pictures"] >= 1`
  - `test_pptx_layout_usage_recorded`: 슬라이드 3장이 레이아웃 A 2번·B 1번 → `info["layouts"]`에 `{"name": A, "used": 2}`·`{"name": B, "used": 1}`
  - `test_docx_template_keeps_section_styles_numbering`: 본문 문단·표·제목 1 스타일·번호 목록·여백 2cm → 결과 본문에 `w:p`·`w:tbl` 없음(마지막 `w:sectPr`만), 스타일 `Heading1` 있음, numbering 파트 있음, 여백 같음, `info["styles"]`에 `Heading1` `used >= 1`
  - `test_docx_header_text_removed_logo_and_page_field_kept`: 머리말 "한빛공사 사업" 글자 + 그림, 꼬리말 PAGE 필드 → 결과 머리말에 글자 없음·그림 있음, 꼬리말에 `PAGE` instrText 있음, `info["removed_texts"]`에 "한빛공사 사업"
  - `test_generated_templates_contain_no_old_text`: 위 두 픽스처 결과의 모든 XML 파트를 합친 글에 "한빛" 0회
  - `test_potx_dotx_input_accepted`: 본 파트 콘텐츠 형식을 template으로 바꾼 파일 → 만들기 성공, 결과 콘텐츠 형식은 일반 main
  - `test_macro_input_rejected`: `vbaProject.bin` 든 파일 → `SourceRejected("MACRO_NOT_ALLOWED")`
  - `test_info_size_capped`: 옛 문구 200개 → `removed_texts` 50개, `template_info_bytes(info) <= 8192`
- [ ] **Step 2: 실패 확인** — `PYTHONPATH="src;tests" .venv python -m pytest -q -p no:cacheprovider tests/test_template_maker.py`
- [ ] **Step 3: 구현** — python-pptx(`prs.part.drop_rel`·`sldIdLst`에서 지우기), python-docx, lxml로 파트 XML 손질
- [ ] **Step 4: 통과 확인** — 위 + `tests/test_office_package.py`
- [ ] **Step 5: 커밋** — "WO-N11 ③-0 작업 1: 학습 문서로 내용 없는 템플릿 만들기"

### Task 2: 템플릿 파일(.potx·.dotx) 노트북 업로드

**Files:**
- Modify: `services/api/src/daon2_user_api/source_ingest.py` (확장자·MIME 표, 서명 검사)
- Modify: `services/api/src/daon2_user_api/office_package.py` (템플릿 본 파트 콘텐츠 형식 허용)
- Modify: `services/api/src/daon2_user_api/document_processing.py`·`document_processing_postgres.py` (템플릿 소스는 색인 없이 준비, `text_source._make_ready`와 같은 전이)
- Modify: `services/api/src/daon2_user_api/studio_original_reader.py` (`read_pptx`, 템플릿 형식)
- Modify: `services/api/src/daon2_user_api/authoring/output_format.py`·`session.py` (`document_template`이 .potx·.dotx도 받음, 형식 판단 .potx→pptx, .dotx→docx)
- Modify: 질문·근거·문체 표본에서 템플릿 소스를 빼는 곳(`studio_source_reader`·`question_answering_postgres`의 소스 선택)
- Modify: `packages/ui/src/authoring-wizard.jsx`(문서 템플릿 질문 목록에 .potx·.dotx), `packages/ui/src/product-workspace-shell.jsx`(업로드 허용 확장자 안내)
- Test: `tests/test_source_ingest.py`, `tests/test_document_processing_worker.py`, `tests/test_authoring_output_format.py`, `tests/test_notebook_source_authoring.py`, Node 작성 마법사 시험

**Interfaces:**
- Produces: 소스 처리 결과 `source_format` `"pptx_template"|"docx_template"`(준비 완료, 색인 0행), `StudioOriginalReader.read_pptx(context, source_version_id, *, action, connection=None) -> bytes`(템플릿 형식 포함), `read_docx`도 .dotx 포함

- [ ] **Step 1: 실패하는 시험**
  - `test_potx_dotx_upload_accepted`: .potx·.dotx 등록 → 받음, MIME 표에 두 MIME
  - `test_template_upload_rejects_macro_and_external`: 매크로·외부 그림 든 .potx → `MACRO_NOT_ALLOWED`·`EXTERNAL_LINK_NOT_ALLOWED`
  - `test_template_source_ready_without_index`: .potx 처리 → 상태 ready, 색인 조각 0, `OFFICE_TEXT_NOT_FOUND` 아님
  - `test_template_source_not_in_question_or_style_sample`: 템플릿 소스는 질문 근거 소스·`StudioSourceReader` 학습 문서 표본에 나오지 않음
  - `test_document_template_accepts_potx_dotx`: `document_template`에 .potx → 형식 pptx로 결정, `.dotx` → docx
  - `test_read_pptx_original_scoped`: 다른 노트북 소스는 `read_pptx`가 거부(기존 `read_docx` 관례와 같은 오류)
  - Node: 문서 템플릿 질문 목록에 `.potx`·`.dotx` 소스가 나온다
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 위 + `tests/test_office_*.py tests/test_document_index_postgres.py tests/test_question_answering*.py`
- [ ] **Step 5: 커밋** — "WO-N11 ③-0 작업 2: 템플릿 파일(.potx·.dotx) 노트북 업로드"

### Task 3: 템플릿 저장소(표·객체 저장소)

**Files:**
- Create: `services/api/migrations/versions/0091_document_templates.py`, `0091_document_templates.sql`
- Create: `services/api/src/daon2_user_api/document_template_store.py`
- Modify: `services/api/src/daon2_user_api/object_queue.py` (`_ALLOWED_AREAS`에 `"template"`)
- Test: `services/api/tests/test_document_template_store.py`(기존 Postgres 시험 관례: 가짜 연결 또는 시험 DB가 있으면 그것)

**Interfaces:**
- Produces: 표 `document_templates(tenant_id, workspace_id, template_id, scope 'org'|'workspace', format 'pptx'|'docx', name, origin 'upload'|'generated', source_version_id NULL, source_sha256 NULL, object_key, sha256, byte_size, info_json jsonb, is_org_default bool, created_by, created_at, updated_at, deleted_at NULL)` + 부분 유일 색인: `(tenant_id, format) WHERE scope='org' AND is_org_default AND deleted_at IS NULL`, `(tenant_id, workspace_id, format, source_sha256) WHERE origin='generated' AND deleted_at IS NULL`. RLS·권한은 0076 관례(`OWNER TO daon_app`, ENABLE/FORCE RLS, `*_scope` 정책, `REVOKE ALL FROM PUBLIC`, 작업자 SELECT 정책)
- Produces: `DocumentTemplate` dataclass(id, scope, format, name, origin, source_version_id, source_sha256, sha256, byte_size, info, is_org_default, created_at) + `PostgresDocumentTemplateStore(cloud_store, object_storage)`:
  - `upload_org(tenant_id, actor_id, *, fmt, name, content) -> DocumentTemplate` — 안전 검사 뒤 저장, 그 형식 첫 템플릿이면 기본
  - `set_org_default(tenant_id, actor_id, template_id) -> DocumentTemplate` — 같은 형식 이전 기본 해제
  - `org_default(tenant_id, fmt) -> DocumentTemplate | None`
  - `save_generated(context: StudioContext, *, fmt, name, source_version_id, source_sha256, result: TemplateResult) -> DocumentTemplate` — 같은 (작업공간·형식·source_sha256)이 있으면 그것을 돌려줌(동시 저장은 유일 색인 충돌을 잡아 기존 것 반환)
  - `find_generated(context, fmt, source_sha256) -> DocumentTemplate | None`
  - `list_for_workspace(tenant_id, workspace_id) -> list[DocumentTemplate]`(조직 + 그 작업공간, 지운 것 제외)
  - `get(tenant_id, workspace_id, template_id) -> DocumentTemplate | None`, `read_bytes(tenant_id, workspace_id, template_id) -> bytes`(sha256·크기 확인, 어긋나면 `TEMPLATE_UNAVAILABLE`)
  - `rename(…, template_id, name)`, `delete(…, template_id)`(부드러운 지우기, 조직 기본이면 기본도 해제), `promote(tenant_id, actor_id, workspace_id, template_id) -> DocumentTemplate`(작업공간 템플릿을 조직 템플릿으로 복사해 기본으로)

- [ ] **Step 1: 실패하는 시험**
  - `test_migration_0091_creates_table_and_policies`: SQL에 표·두 부분 유일 색인·RLS 정책·`REVOKE ALL FROM PUBLIC`
  - `test_one_org_default_per_format`: pptx 두 개 올리고 둘째를 기본으로 → `org_default` 둘째, 첫째 `is_org_default False`
  - `test_save_generated_is_idempotent_by_digest`: 같은 digest 두 번(둘째는 유일 색인 충돌 흉내) → 같은 id, 객체 저장 1회
  - `test_read_bytes_checks_digest`: 저장된 sha256과 다른 바이트 → `TEMPLATE_UNAVAILABLE`
  - `test_templates_scoped_by_tenant_and_workspace`: 다른 작업공간의 작업공간 템플릿·다른 테넌트 조직 템플릿은 `list_for_workspace`·`get`에 없음
  - `test_delete_clears_default`: 기본 조직 템플릿을 지우면 `org_default` None
  - `test_org_template_upload_runs_package_check`: 매크로 든 파일 → `SourceRejected`
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 위 + `tests/test_object_queue*.py tests/test_migrations*.py`(있으면)
- [ ] **Step 5: 커밋** — "WO-N11 ③-0 작업 3: 문서 템플릿 저장소(0091·객체 저장소)"

### Task 4: 쓸 템플릿 정하기(확인 단계)와 생성 때 만들기

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/template_choice.py`
- Modify: `services/api/src/daon2_user_api/authoring/service.py` (세션 보기·확인 단계 `template_id`)
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`generate_units` 시작)
- Modify: `services/api/src/daon2_user_api/studio_v2_worker.py` (`StudioOriginalReader`·템플릿 저장소를 작성 파이프라인에 넘김)
- Modify: `services/api/src/daon2_user_api/studio_v2_routes.py` (확인 본문 `template_id`)
- Test: `services/api/tests/test_authoring_template_choice.py`

**Interfaces:**
- Consumes: Task 1 `make_template`, Task 2 `read_pptx`·`read_docx`, Task 3 저장소, ①의 `template_source_version_id`·`style_source_version_id`·`output_formats`
- Produces:
  - `choose(session: Mapping, *, fmt: str, org_default: DocumentTemplate | None, saved: DocumentTemplate | None, learning_name: str | None) -> dict` — Global Constraints 순서의 `template_choice`(순수 함수)
  - 세션 보기 키 `template_choice`, `template_options`(같은 형식의 고를 수 있는 템플릿 목록 `[{"template_id", "name", "origin"}]`). 확인 요청 `template_id`(목록에 있는 것만, 아니면 `AUTHORING_INPUT_INVALID`)를 받으면 `origin`은 그 템플릿의 출처, 확정 때 세션에 저장
  - `generate_units` 시작: `template_choice.origin == "generate"`면 학습 문서 원본을 읽어 `make_template` → `save_generated` → `template_choice`를 `{"origin": "saved", "template_id": …}`로 갱신(진행 문구 `ctx.progress(5, "템플릿 준비")`). `org`·`saved`면 템플릿이 아직 있는지 확인하고 없으면 다음 순서로 다시 정함. 실패하면 `origin "none"`·경고 `TEMPLATE_UNAVAILABLE`, 작성 계속

- [ ] **Step 1: 실패하는 시험**
  - `test_choice_order`: 노트북 템플릿(같은 형식) 있음 → `notebook`; 없고 조직 기본 있음 → `org`; 없고 저장 템플릿 있음 → `saved`; 없고 학습 문서 있음 → `generate`(이름 "보고서 기반 템플릿"); 아무것도 없음 → `none`
  - `test_notebook_template_of_other_format_skipped`: 노트북 템플릿 pptx인데 형식 docx → 다음 순서
  - `test_review_shows_choice_and_options`: 확인 단계 세션 보기에 `template_choice`·`template_options`
  - `test_review_accepts_template_id_from_options_only`: 목록 밖 id → `AUTHORING_INPUT_INVALID`
  - `test_generation_creates_and_saves_template`: `generate` 세션 생성 → 저장소에 템플릿 1개, 세션 `origin "saved"`
  - `test_second_generation_reuses_saved_template`: 같은 학습 문서로 두 번째 세션 → 확인 단계에서 `saved`, 만들기 0회
  - `test_deleted_template_falls_back_at_generation`: 확인 때 `org`였는데 생성 전에 지워짐 → 생성 때 다음 순서로
  - `test_template_failure_does_not_stop_generation`: `make_template`이 예외 → `origin "none"`, 경고 `TEMPLATE_UNAVAILABLE`, 소목차 작성은 진행
  - `test_legacy_session_without_choice`: `template_choice` 없는 예전 세션 → 생성 때 만들지 않고 그대로 작성
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 위 + `tests/test_authoring_*.py tests/test_notebook_source_authoring.py`
- [ ] **Step 5: 커밋** — "WO-N11 ③-0 작업 4: 쓸 템플릿 정하기와 생성 때 학습 문서로 템플릿 만들기"

### Task 5: API와 화면(조직 템플릿·작업공간 템플릿 목록·확인 단계)

**Files:**
- Create: `services/api/src/daon2_user_api/document_template_routes.py` (`runtime.py`에서 등록, `authoring_template_routes.py` 관례)
- Create: `apps/web/lib/document-templates-api.js`, BFF 경로(기존 `bff-api-proxy` 관례)
- Create: `packages/ui/src/document-templates-pane.jsx`
- Modify: `apps/web/app/settings/…`(설정에 "문서 템플릿" 화면), `packages/ui/src/authoring-wizard.jsx`(확인 단계 "사용할 템플릿"), `packages/ui/src/authoring-messages.ko.js`, `packages/ui/src/studio-messages.ko.js`
- Modify: `packages/contracts/openapi/v1/openapi.json`(새 경로)
- Modify: `docs/manual/daon-user-manual/index.md`·`apps/web/public/manual/daon-user-manual.md` 2-7(템플릿 순서·관리, 3~4줄) — 설명서 PDF는 `scripts/build-daon-manuals.py all`로 다시 만든다
- Test: `services/api/tests/test_document_template_routes.py`, `scripts/tests/document-templates-pane.test.mjs`, 작성 마법사 Node 시험

**Interfaces:**
- Consumes: Task 3 저장소, Task 4 세션 키
- Produces (경로, 응답은 `{"data", "meta": {"trace_id"}}`):
  - `GET /api/v1/admin/document-templates`(조직 템플릿 목록), `POST /api/v1/admin/document-templates`(본문 = 파일 바이트, 헤더 `Content-Type`·`X-Template-Filename`, 형식은 확장자로), `POST /api/v1/admin/document-templates/{id}/default`, `DELETE /api/v1/admin/document-templates/{id}`
  - `GET /api/v1/workspaces/{ws}/document-templates`(조직 + 작업공간), `GET /api/v1/workspaces/{ws}/document-templates/{id}/content`(내려받기, 파일 이름 `<name>.pptx|.docx`), `PATCH /api/v1/workspaces/{ws}/document-templates/{id}`(`{"name"}` 1~80자), `DELETE /api/v1/workspaces/{ws}/document-templates/{id}`, `POST /api/v1/workspaces/{ws}/document-templates/{id}/promote`(관리자)
  - 화면 문구(정확히): 화면 제목 "문서 템플릿", 조직 절 "조직 템플릿", 작업공간 절 "작업공간 템플릿", 기본 표시 "기본", 버튼 "올리기"·"기본으로"·"내려받기"·"이름 바꾸기"·"지우기"·"조직 기본으로 올리기", 확인 단계 줄 "사용할 템플릿: {name} ({origin})"

- [ ] **Step 1: 실패하는 시험**
  - `test_admin_routes_require_system_admin`: 관리자 아님 → 403
  - `test_org_upload_and_default_routes`: 올리기 201, 둘째를 기본으로 → 목록에서 `is_org_default`
  - `test_template_routes_enforce_scope`: 다른 작업공간 id로 내려받기·이름 바꾸기 → 404
  - `test_download_returns_file_with_name`: 내려받기 응답 `Content-Disposition`에 `<name>.pptx`
  - `test_writes_are_audited`: 올리기·지우기·이름 바꾸기·올리기(promote)마다 감사 기록 1건
  - Node `문서 템플릿 화면`: 조직·작업공간 절, 기본 표시, 관리자 아니면 조직 쓰기 버튼 없음
  - Node `확인 단계 사용할 템플릿`: "사용할 템플릿: 보고서 기반 템플릿 (학습 문서로 만든 템플릿)", 같은 형식 선택 목록에서 바꾸면 `onConfirm`에 `templateId`
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 위 + `tests/test_authoring_template_routes.py tests/test_runtime_http.py`(기준선 2건 외 새 실패 0), `scripts/tests/*authoring*`·`studio-l10n`
- [ ] **Step 5: 커밋** — "WO-N11 ③-0 작업 5: 문서 템플릿 API·설정 화면·확인 단계 표시"

### Task 6: 전체 시험·배포·실서버 1차·기록

- [ ] **Step 1: 전체 시험** — API 전체(기준선만), Node 전체(main 기준선 대비 새 실패 0)
- [ ] **Step 2: 병합·배포** — PR Broker 병합. ysna 배포 승인 받은 뒤 마이그레이션 0091 적용(기존 배포 스크립트 절차), `api`·`document-worker`·`studio-v2-worker`·`web`. 이전 이미지 롤백 태그, 0091 되돌리기 방법 안내
- [ ] **Step 3: 실서버 1차(어울 직접)** — 합성 문서(브라우저 안 생성기, 개인정보 없음): ① 마스터에 옛 회사명 글 상자·로고, 머리말에 옛 사업명이 있는 학습 문서로 작성 → 확인 단계 "학습 문서로 만든 템플릿", 생성 뒤 작업공간 템플릿 목록에 1개, 내려받은 템플릿에 옛 문구 0 ② 같은 학습 문서로 두 번째 작성 → 다시 만들지 않음 ③ 조직 템플릿 올리기·기본 → 다음 작성에서 "조직 템플릿" ④ .potx 노트북 템플릿 → "노트북 템플릿"이 우선 ⑤ 매크로 든 .potx 거부
- [ ] **Step 4: 정리** — 합성 노트북·작업공간 템플릿·조직 템플릿 삭제, `psql -d daon2_user`로 내용 행 0(시스템 기록 제외) 확인
- [ ] **Step 5: 기록** — WORK_STATUS, 설계서 §10 구현 기록. PR Broker 병합
