# WO-N11 ⓪ 실제 PPTX·DOCX 받기 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 그림·차트·도형·번호·머리말·많은 슬라이드가 있는 실제 PPTX·DOCX를 노트북 소스로 받아, PDF처럼 본문 전체를 저장·색인하고 근거 보기와 문서 작성 기준 문서로 쓸 수 있게 한다.

**Architecture:** 업로드·처리 때 zip 수준 안전 검사(`office_package.py`) 뒤 python-pptx·python-docx로 글자 블록을 뽑는다(`read_pptx`·`read_docx`를 같은 이름·같은 블록 번호 규칙으로 다시 구현). 문서 이해는 PDF 글자층 경로와 같은 방식(서버가 슬라이드·절별 전체 글자를 저장, 모델은 앞부분으로 제목·요약만)으로 바꾸고, 슬라이드·절 단위로 색인해 새 근거 위치(`pptx_slide`·`docx_part`)로 연다. 예전 근거(`pptx_block`·`docx_block`)는 그대로 열린다.

**Tech Stack:** Python 3.14.3, FastAPI, python-pptx, python-docx(lxml), PostgreSQL, React(근거 보기 화면)

**Spec:** `docs/work_orders/WO-N11-document-style.md` (§3 제약, §5.0, §5.0a)

## Global Constraints

- 의존성 `python-pptx`·`python-docx`를 정확한 판으로 `services/api/pyproject.toml`과 `services/api/Dockerfile` 양쪽에 추가(Python 3.14·ARM64 휠 확인). lxml 파서의 외부 엔티티 해석이 꺼져 있음을 시험으로 확인
- 한도: 파일 25MiB(`DAON_SOURCE_UPLOAD_MAX_BYTES` 그대로), 압축 해제 총량 256MiB, zip 항목 4,000개, 항목별 압축률 100배, PPTX 300장, 본문 글자 합계 2,000,000자(PDF 글자층과 같음)
- 계속 거부: 매크로(`vbaProject.bin` 또는 macroEnabled 콘텐츠 형식), 암호화, `TargetMode="External"` 관계(하이퍼링크 관계는 허용하되 따라가지 않음), XML 안의 `<!DOCTYPE`, 본 파트(`ppt/presentation.xml`·`word/document.xml`) 없음
- 포함 개체(OLE)·글꼴 포함·그림·SmartArt는 해석하지 않고 건너뛴다
- 근거 위치 호환(필수): 기존 엄격 해석기가 받던 파일은 새 해석기도 같은 `block_id`·같은 `text`·같은 순서를 낸다(`s:N:sp:ID:p:N`, `s:N:tb:ID:r:R:c:C:p:P`, `p:N`, `t:N:r:R:c:C:p:P`)
- 슬라이드 번호는 숨김 슬라이드를 포함한 프레젠테이션 순서(PowerPoint 번호와 같게). 숨김 슬라이드는 블록을 내지 않는다
- 이미 저장된 소스·색인·근거(`pptx_block`·`docx_block`)는 다시 처리하지 않고 그대로 열린다
- 시험 기준선: API 기존 실패 13건(notification_dispatch_runtime 1, recovery_postgres 2, tts_audio 6, question_answering_postgres 1, runtime_http 2, test_runtime_process_lifecycle NextLauncherContractTests 1 — 마지막은 작업 폴더에 Next CLI가 없을 때)
- 보안 시험을 약하게 만들지 않는다. 한도가 바뀐 경계 시험은 새 한도로 다시 쓴다

## Review Focus

1. 예전에 받아 저장된 PPTX·DOCX의 근거를 다시 열 때 같은 블록이 나와야 한다 → Task 2·3의 v1 대조 시험(`test_new_reader_matches_v1_on_v1_fixtures`)
2. 숨김 슬라이드가 섞인 덱에서 근거의 슬라이드 번호가 PowerPoint 번호와 같아야 한다 → Task 2 `test_hidden_slide_keeps_numbering`
3. 외부 하이퍼링크가 있는 평범한 문서는 받아야 하고, 그 밖의 외부 관계(외부 그림·OLE 연결)는 거부 → Task 1 `test_external_hyperlink_allowed_other_external_rejected`
4. 300장·200만 자에 가까운 문서가 작업자 한 건 처리 안에서 끝나야 한다(메모리·시간) → Task 5 `test_large_office_document_completes`(생성 덱으로 시간·메모리 측정, 보고서에 수치)
5. 글자 없는 덱(그림만)은 PDF처럼 명확한 코드로 준비 실패 → Task 5 `test_office_without_text_is_rejected`(`OFFICE_TEXT_NOT_FOUND`)

---

### Task 1: 의존성과 zip 수준 안전 검사

**Files:**
- Create: `services/api/src/daon2_user_api/office_package.py`
- Modify: `services/api/pyproject.toml`, `services/api/Dockerfile`
- Test: `services/api/tests/test_office_package.py`

**Interfaces:**
- Produces: `OFFICE_MAX_BYTES = 25*1024*1024`, `OFFICE_MAX_UNCOMPRESSED = 256*1024*1024`, `OFFICE_MAX_MEMBERS = 4000`, `OFFICE_MAX_RATIO = 100`; `check_office_package(content: bytes, kind: str) -> zipfile.ZipFile` (kind ∈ {"pptx","docx"}; 통과하면 열린 ZipFile을 돌려주고, 아니면 `SourceRejected`(기존 `source_ingest.SourceRejected`, 코드 `CORRUPTED_SOURCE`·`UNSUPPORTED_FORMAT`·`SOURCE_ENCRYPTED`·`MACRO_NOT_ALLOWED`·`EXTERNAL_LINK_NOT_ALLOWED`·`LIMIT_EXCEEDED`))

- [ ] **Step 1: 실패하는 시험** — 코드로 만든 zip 바이트로:
  - `test_accepts_minimal_pptx_and_docx`
  - `test_member_count_limit_inclusive` (4000 통과, 4001 `LIMIT_EXCEEDED`)
  - `test_uncompressed_total_and_ratio_limits` (256MiB 경계, 압축률 100 통과·101 거부)
  - `test_macro_part_rejected` (`ppt/vbaProject.bin`, `word/vbaProject.bin`, macroEnabled 콘텐츠 형식 → `MACRO_NOT_ALLOWED`)
  - `test_external_hyperlink_allowed_other_external_rejected` (하이퍼링크 Type + External 통과, 그림 Type + External → `EXTERNAL_LINK_NOT_ALLOWED`)
  - `test_doctype_rejected` (어느 .xml·.rels에 `<!DOCTYPE` → `UNSUPPORTED_FORMAT`)
  - `test_encrypted_and_corrupt_rejected`, `test_missing_main_part_rejected`
  - `test_python_pptx_and_docx_do_not_resolve_entities` (라이브러리 파서 설정이 외부 엔티티를 풀지 않음)
- [ ] **Step 2: 실패 확인** — `pytest tests/test_office_package.py` → import 실패
- [ ] **Step 3: 구현** — 기존 `source_ingest._validate_ooxml`(암호화 플래그·CRC·압축률)과 겹치는 검사는 이 모듈로 모으고 `_validate_ooxml`은 이 함수를 부르게 한다. 의존성 두 개를 정확한 판으로 추가.
- [ ] **Step 4: 통과 확인**, 기존 `tests/test_source_ingest.py` 통과
- [ ] **Step 5: 커밋** — "WO-N11 ⓪ 작업 1: 오피스 파일 안전 검사와 의존성"

### Task 2: PPTX 글자 뽑기(새 `read_pptx`)

**Files:**
- Modify: `services/api/src/daon2_user_api/pptx_source.py` (본문 교체, 공개 이름 유지)
- Create: `services/api/tests/legacy_pptx_source_v1.py` (현재 `pptx_source.py` 그대로 복사한 대조용, 시험에서만 import)
- Test: `services/api/tests/test_pptx_source.py` (다시 씀), `services/api/tests/fixtures/office/` (코드로 생성하는 도우미는 시험 안에)

**Interfaces:**
- Consumes: `check_office_package`
- Produces: `read_pptx(content: bytes) -> PptxDocument` (`PptxDocument(source_sha256: str, blocks: tuple[Mapping], native_json: str)`, 블록 키 `block_id, ordinal, slide, object_id, block_type, text, table` + 새 키 `kind` ∈ {"shape","table","notes","chart_title"}); `encode_pptx_block`/`decode_pptx_block`/`read_pptx_block_view`는 이름 유지, 블록 번호 정규식에 노트 `s:N:nt:ID:p:K` 추가, 한도 slide ≤ 300·para ≤ 10000·row/col ≤ 1000·start<end ≤ 20000; `pptx_slide_blocks(document: PptxDocument, slide: int) -> list[Mapping]`; `native_json`은 `serialization_version="pptx-structure-v2"`(크기 한도 없음, 모델에 보내지 않음)

- [ ] **Step 1: 실패하는 시험**
  - `test_new_reader_matches_v1_on_v1_fixtures`: 기존 시험이 만들던 v1 통과 덱 전부를 `legacy_pptx_source_v1.read_pptx`와 새 `read_pptx`로 읽어 `block_id`·`text`·`slide`·`object_id`·`block_type`·`table`·순서가 같음
  - `test_accepts_real_like_deck`: 30장, 그림, 묶음 도형(안쪽 글자 `s:N:sp:<안쪽 id>:p:K`), 병합 셀 표(시작 셀만), 글머리표·번호, 슬라이드 노트(`kind="notes"`), 차트 제목(`kind="chart_title"`) → 기대 블록
  - `test_hidden_slide_keeps_numbering`: 3장 중 2번 숨김 → 블록은 1·3번 슬라이드 번호
  - `test_slide_and_text_limits`: 300장 통과·301장 `LIMIT_EXCEEDED`, 글자 합계 2,000,000 통과·초과 거부
  - `test_old_locators_still_decode_and_view`: v1 형식 로케이터가 `read_pptx_block_view`로 열림
  - 기존 시험 중 이제 받는 내용(16장 초과·글머리표·묶음·병합·숨김·노트·하이퍼링크)을 거부로 단언하던 시험은 받음으로 다시 쓰고, 보안 경계 시험은 Task 1 한도로 옮긴다
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현** — `check_office_package` 뒤 python-pptx `Presentation`. 슬라이드 순서 = `sldIdLst`, 숨김(`show="0"`)은 건너뛰되 번호 유지. 도형 순회는 v1과 같은 순서(`spTree` 문서 순서), 묶음은 깊이 우선. 문단 번호는 txBody의 모든 `a:p`(빈 문단 포함, v1과 같게). 표는 `gridSpan`/`hMerge`/`vMerge` 이어진 칸 건너뜀. SmartArt·그림·OLE는 건너뜀.
- [ ] **Step 4: 통과 확인** — `pytest tests/test_pptx_source.py`
- [ ] **Step 5: 커밋** — "WO-N11 ⓪ 작업 2: 실제 PPTX 글자 뽑기"

### Task 3: DOCX 글자 뽑기(새 `read_docx`)

**Files:**
- Modify: `services/api/src/daon2_user_api/docx_source.py`
- Create: `services/api/tests/legacy_docx_source_v1.py` (대조용 복사)
- Test: `services/api/tests/test_docx_source.py` (다시 씀)

**Interfaces:**
- Consumes: `check_office_package`
- Produces: `read_docx(content: bytes) -> DocxDocument` (기존 필드·블록 키 유지 + `kind` ∈ {"body","table","header","footer","footnote"}); 머리말 `hd:S:p:N`, 꼬리말 `ft:S:p:N`(S = 절 번호), 각주 `fn:N:p:K` 블록 번호 추가; `docx_parts(document: DocxDocument) -> list[tuple[int, list[Mapping]]]` (본문을 제목 1 수준(`outline_level == 0`) 문단에서 끊고, 없으면 3,000자 근처 문단 경계에서 끊은 부분 목록, 부분 번호 1부터; 머리말·꼬리말·각주는 마지막 부분 뒤 별도 부분)

- [ ] **Step 1: 실패하는 시험**
  - `test_new_reader_matches_v1_on_v1_fixtures` (Task 2와 같은 방식)
  - `test_accepts_real_like_docx`: 그림, 자동 번호 문단(번호 글자 없이 본문만), 머리말 로고+글자(`kind="header"`), 각주, 숨김 글자(`w:vanish` 런 제외), 병합 셀 표
  - `test_docx_parts_split_by_heading_then_size`
  - `test_text_limit` (2,000,000자 경계)
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현** — python-docx `Document`. 본문 순서·`p:N`/`t:N` 번호 규칙은 v1과 같게(대조 시험이 기준). 번호 글자 계산은 하지 않는다.
- [ ] **Step 4: 통과 확인**
- [ ] **Step 5: 커밋** — "WO-N11 ⓪ 작업 3: 실제 DOCX 글자 뽑기"

### Task 4: 업로드·처리에서 새 해석기 쓰기

**Files:**
- Modify: `services/api/src/daon2_user_api/source_ingest.py:132-171`, `services/api/src/daon2_user_api/document_processing_postgres.py:287-401`
- Test: `services/api/tests/test_source_ingest.py`, `services/api/tests/test_document_processing_postgres.py`(있으면, 없으면 처리 로드 시험이 있는 파일)

**Interfaces:**
- Consumes: `check_office_package`, `read_pptx`, `read_docx`

- [ ] **Step 1: 실패하는 시험** — `test_real_like_pptx_and_docx_upload_accepted`(Task 2·3 생성 문서), `test_macro_external_doctype_upload_rejected_with_code`, 처리 로드에서 같은 문서가 `SOURCE_OBJECT_NOT_READY` 없이 읽힘
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현** — 업로드·처리 로드 모두 `check_office_package` + `read_*`. 거부 코드는 소스 상태에 기존처럼 남긴다.
- [ ] **Step 4: 통과 확인**
- [ ] **Step 5: 커밋** — "WO-N11 ⓪ 작업 4: 업로드·처리에서 실제 오피스 문서 받기"

### Task 5: 글자층 이해·색인·근거 보기

**Files:**
- Create: `services/api/src/daon2_user_api/office_text_understanding.py`
- Modify: `services/api/src/daon2_user_api/document_processing.py:275-310,345-390` (pptx·docx 분기), `services/api/src/daon2_user_api/document_processing_postgres.py:753-928` (`complete` 검증), `services/api/src/daon2_user_api/document_index_postgres.py` (`index_result`, `search`), `services/api/src/daon2_user_api/question_answering_postgres.py:1106-1170` (근거 보기), 근거 보기 화면(`packages/ui/src/product-studio-pane.jsx`·`product-workspace-shell.jsx`·`notebook-context-adapter.js` 중 `pptx_block`을 그리는 곳)
- Delete: `services/api/src/daon2_user_api/docx_document_understanding.py`, `pptx_document_understanding.py`와 그 시험(더 이상 쓰지 않음; 다른 import가 없음을 확인)
- Test: `services/api/tests/test_office_text_understanding.py`, `tests/test_document_index_postgres.py`, 근거 보기 시험이 있는 파일, `scripts/tests/`의 근거 보기 화면 시험

**Interfaces:**
- Consumes: `read_pptx`, `pptx_slide_blocks`, `read_docx`, `docx_parts`, PDF 글자층의 공통 도우미(`pdf_text_understanding`의 `_ask`·`_understood`·`_grounded`·`_lead_lines`를 공유 함수로 옮기거나 같은 모듈에서 재사용)
- Produces: `OfficeTextDocumentAdapter(transport).understand(document, selection, context, *, authorize_egress: Callable[[int], None]) -> DocumentUnderstandingResult`. 결과: `ParserValidation(full, full, "", pages, page_texts, "office_text_layer")` (PPTX: 글자 있는 슬라이드마다 `(슬라이드 번호, 글자)`, DOCX: `docx_parts`마다 `(부분 번호, 글자)`), lineage `source_format` = `"pptx_text"`·`"docx_text"`, 글자 없으면 `DocumentUnderstandingError("OFFICE_TEXT_NOT_FOUND", status=422)`. 새 근거 위치 종류 `pptx_slide`(값 `{"slide": N}`)·`docx_part`(값 `{"part": N}`).

- [ ] **Step 1: 실패하는 시험**
  - `test_office_text_layer_stores_full_text`(PPTX·DOCX: page_texts 전체, 모델 응답 실패해도 본문 저장·`ready`)
  - `test_sent_bytes_capped_and_egress_authorized`(앞 32KiB, PDF와 같은 가림 규칙)
  - `test_office_without_text_is_rejected`(`OFFICE_TEXT_NOT_FOUND`)
  - `test_processing_routes_office_to_text_layer_with_any_text_model`(Ollama 전용 제한 없음)
  - `test_complete_accepts_office_text_layer_and_still_accepts_old_block_results`
  - `test_index_office_pages_as_slide_or_part_chunks` + `test_search_returns_office_chunks`
  - `test_viewer_opens_pptx_slide_and_docx_part`(그 슬라이드·부분의 블록 전부 JSON) + `test_viewer_still_opens_old_pptx_block_and_docx_block`
  - 화면 시험: 근거 보기 패널이 `pptx_slide`·`docx_part`를 `pptx_block`처럼 블록 목록으로 그림
  - `test_large_office_document_completes`: 300장·약 150만 자 생성 덱을 이해·색인까지 돌려 걸린 시간·최대 메모리를 보고서에 적는다(작업자 lease 600초·`studio-v2-worker` 768MiB 기준 안)
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현** — `_execute`의 pptx·docx 분기를 PDF 글자층 분기와 같은 모양(`resolve("text_generation")`, 보내는 바이트로 egress 판정)으로 바꾼다. 근거 보기 결과 크기는 256KiB 이하(넘으면 앞쪽 블록만 + `truncated: true`).
- [ ] **Step 4: 통과 확인**
- [ ] **Step 5: 커밋** — "WO-N11 ⓪ 작업 5: 오피스 글자층 이해·색인·근거 보기"

### Task 6: 문서 작성에서 오피스 기준 문서 읽기

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_source_reader.py:59-191`
- Test: `services/api/tests/test_notebook_source_authoring.py`, `tests/test_studio_source_reader.py`(있으면)

**Interfaces:**
- Consumes: Task 5의 `parser_validation`(`office_text_layer`)·근거 위치 종류
- Produces: `StudioSourceReader.read`가 `office_text_layer` 소스에 대해 `locator_kind` = `pptx_slide`·`docx_part`, `locator_value` = Task 5 값인 섹션을 낸다; `read_section`이 두 종류를 연다

- [ ] **Step 1: 실패하는 시험** — `test_pptx_reference_reads_full_text_by_slide`(이제 `AUTHORING_REFERENCE_UNAVAILABLE` 아님), `test_docx_reference_reads_parts`, `test_old_docx_fallback_still_works`(기존 `test_docx_reference_reads_real_original_and_reopens_its_locator` 유지)
- [ ] **Step 2: 실패 확인**
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인**
- [ ] **Step 5: 커밋** — "WO-N11 ⓪ 작업 6: 오피스 기준 문서를 작성에 쓰기"

### Task 7: 전체 시험·배포·실서버 1차·기록

- [ ] **Step 1: 전체 시험** — API 전체(기존 실패 13건만), Node `node --test scripts/tests/*.test.mjs`(기준선 대비 새 실패 0)
- [ ] **Step 2: 병합·배포** — PR Broker 병합. ysna 배포 승인 받은 뒤 `api`, `document-worker`, `studio-v2-worker`, `web`을 하나씩(의존성 추가로 이미지 다시 빌드). 이전 이미지 롤백 태그.
- [ ] **Step 3: 실서버 1차(어울이 직접)** — 스크래치에서 python-pptx·python-docx로 만든 합성 문서(개인정보 없음): 40장 PPTX(그림·묶음·병합 표·노트·숨김 1장)와 DOCX(그림·번호·머리말 로고와 글자·각주). 업로드 → 준비 완료 → 질문 근거가 슬라이드·부분으로 열림 → 기준 문서로 약관·제안서 작성 시작이 실패하지 않음. 매크로·외부 그림 연결·DTD 파일은 거부 코드 확인. 예전 PPTX 근거가 있으면 다시 열림.
- [ ] **Step 4: 정리** — 합성 노트북·소스 삭제, DB 0행 확인
- [ ] **Step 5: 기록** — WORK_STATUS, 작업계획 F-항목 비고, 설계서 §10 구현 기록. PR Broker 병합
