# WO-N11 ④ DOCX 만들기(디자인 품질·패턴 재사용형) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 작성 문서를 DOCX로 낼 때 학습 DOCX·템플릿의 스타일·번호·머리말을 그대로 쓰고, 제안서·일반 문서·보고서는 표지·장 구분·제목 띠·요약 상자·숫자 강조 행·디자인된 표를 학습 문서 모양으로 복제해 채운다(약관·계약서는 스타일 충실형).

**Architecture:** 템플릿을 만들 때(`template_maker._make_docx`) 본문을 지우기 전에 DOCX 패턴 블록을 찾아 글자를 비우고 북마크 `daon_pattern_<type>_<n>`으로 표시해 남긴다. 작성 작업자는 작성 끝에 모델로 장별 요약·블록(`document.docx_plan`)을 만들고 렌더·자동 점검 결과를 저장한다. 내보내기(API)는 같은 템플릿과 저장된 구성으로 결정적으로 렌더링한다(스타일 매핑 → 표지 복제 → 목차 → 장마다 장 구분·제목 띠·요약 상자·본문·블록 → 부록 → 패턴 원본 지움). ③의 템플릿 읽기·근거 검사·옛 글자 금지어·점검 화면을 공통으로 쓴다.

**Tech Stack:** Python 3.14, python-docx 1.2.0, lxml, Pillow(③ `text_fit`), PostgreSQL, MinIO, React(점검 탭)

**Spec:** `docs/work_orders/WO-N11-document-style.md` (§2 ④, §4.2, §5.1a, §5.4 A~F, §5.5, §5.6, §7 ④)

## Global Constraints

- 문서 유형(§5.4): 약관·계약서(template.style이 `terms`·`contract`)가 아니면 모두 시각 블록을 넣는다(제안서·일반 문서·보고서). 약관·계약서는 스타일 충실형(요약 상자·숫자 강조 행·블록 없음, 표는 원문에 표가 있을 때만)
- 문서 구성 순서: 표지 → 목차 → 장마다 [장 구분 페이지(divider 패턴이 있을 때) 또는 장 제목(제목 띠 패턴이 있으면 그 모양, 없으면 제목 1 스타일)] → 장 요약 상자(1~3문장) → 소목차(제목 2)·문단(본문 스타일, 근거 번호 윗첨자 지금처럼) → 블록(after_unit 뒤) → 부록(요구사항 대응표·점검·근거, 지금 내용)
- `document.docx_plan` 모양(정확히): `{"chapters": [{"chapter_key": str, "summary": [str], "refs": [str], "blocks": [{"after_unit": str, "type": "callout"|"kpi_row"|"table", "text": str|None, "items": [{"value": str, "label": str}]|None, "table": {"columns": [str], "rows": [[str]]}|None, "refs": [str]}]}]}`. 요약 1~3문장, 블록 장마다 0~2개, 같은 블록 유형 연속 3장 제한
- 새 사실 금지: summary·블록 글은 그 장 본문 문장·근거 번호 안에서만 고르고 줄인다. kpi_row 값과 table 칸의 숫자는 근거 글자나 본문에 그대로 있어야 한다(③ `slide_plan._unsupported_numbers` 규칙 재사용). 표 예산: 열 ≤5, 행 ≤8, 칸 30자
- 모델 실패·쓸 수 없음: 서버가 장마다 첫 소목차의 첫 문장들로 요약 상자만 만든다(블록 없음), 세션 경고 `DOCX_PLAN_FALLBACK`, 로그 `AUTHORING_DOCX_PLAN_FALLBACK reason=call_failed|unusable`. 호출 실패 1회 재시도·응답 이상 1회 다시 묻기(총 3회, ③과 같음)
- 패턴 유형(정확히): `cover`, `divider`, `title_band`, `callout`, `kpi_row`, `table`. 북마크 이름 `daon_pattern_<type>_<n>`(n은 1부터), 표지 칸 역할 북마크 `daon_pattern_cover_<role>`(role: `title`·`subtitle`·`author`·`date`). 유형마다 대표 1개(cover·divider·title_band) 또는 모양이 다르면 2개까지(callout·kpi_row·table)
- 패턴 찾기 규칙: cover = 문서 첫 블록부터 첫 쪽 나누기(`w:br w:type="page"`·`w:pageBreakBefore`)·섹션 나누기(문단 안 `w:sectPr`) 전까지. divider = 쪽 나누기 바로 뒤 짧은 블록(제목 1 문단 1개 + 짧은 문단 0~2개) 다음 다시 쪽 나누기. title_band = 칸 하나 표 안에 제목 1~2줄(짧은 글, 본문보다 큰 글꼴 또는 굵게). callout = 칸 하나 표(title_band 아님) 또는 같은 `w:pBdr`·`w:shd`를 가진 연속 문단 묶음. kpi_row = 한 행 2~4칸 표에서 칸마다 큰 숫자(본문 1.5배 이상) + 짧은 설명. table = 머리 행이 있는 표 중 가장 많이 쓰인 모양(표 스타일·머리 행 서식·열 수)
- 패턴 정리: 모든 글자 런·표 칸·글 상자(`w:txbxContent`) 글자를 비우고, 메모·변경 추적·하이퍼링크를 지우고, 차트·SmartArt·OLE·도형 단계도(DrawingML 도형 묶음)는 뺀다. 그림은 2.5cm×2.5cm(900,000 EMU) 이하만 남긴다 — 단 cover 패턴의 큰 그림은 남기고 `kept_cover_pictures`로 센다(신산님 결정). 표지 역할이 없는 줄(문서번호·보안 등급 등)은 줄째 지운다. cover·divider가 별도 구역이면 그 구역 설정(`w:sectPr`, titlePg·쪽 번호 다시 시작·여백)을 패턴에 함께 남긴다
- 템플릿 정보 `info`: `"docx_pattern_version": 1`, `"patterns": [{"type", "count"}]`, 기존 `styles`·`removed_texts`·`kept_pictures`, 더해 `"removed_pictures"`, `"kept_small_pictures"`, `"kept_cover_pictures"`. 직렬화 8KiB 이하(`INFO_MAX_BYTES`)
- 스타일 매핑(§5.4-C2): 표지 제목·부제, 제목 1·2·3, 본문, 글머리표 목록, 번호 목록, 표, 캡션, 목차 제목을 틀에서 실제 쓰인 스타일(이름·outline 수준·사용 빈도, 별칭 "heading 1"/"제목 1"/"Heading1", "Title"/"제목", "List Bullet"/"글머리 기호", "TOC Heading"/"목차 제목")로 찾고, 없으면 기본 스타일
- 번호(§5.4-F): 제목 스타일(basedOn까지)에 자동 번호(`w:numPr`)가 걸려 있으면 제목 글자 앞 번호(`^\s*(제\s*\d+\s*[장조절]|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+\.|\d+(\.\d+)*\.?|[가-하]\.|\(\d+\))\s*`)를 떼고 넣는다. 판단 기준은 실제로 쓰는 템플릿
- 장·소목차: 장 제목은 세션 `plan.sections`(완료 리비전 내용에 있음), 소목차는 unit(키 `<장키>__uN`, ③ 서버 구성 장 묶기와 같음). 약관은 장이 있으면 장 = 제목 1·조 = 제목 2, 없으면 조 = 제목 1
- 목차: `w:updateFields`는 켜지 않는다. 제목 1·2 기준 TOC 필드(`TOC \o "1-2" \h \z \u`)를 두고 필드 결과 자리에 쪽 번호 없는 목차 문단을 미리 채운다
- 내장 블록(패턴 없을 때·틀 없을 때, 신산님 결정): 요약 상자 = 칸 하나 표, 옅은 음영(테마 lt2 또는 F2F4F8) + 위 테두리(테마 accent1, 12pt 이하), 왼쪽 색 띠 금지. 숫자 강조 행 = 한 행 표(칸 2~4), 값은 본문 스타일 크기의 2배 굵게, 라벨은 본문 크기. 내장 표 = 틀 표 스타일(사용 빈도 1위) → 없으면 머리 행 음영 표. 글자 크기는 본문 스타일 기준(줄이지 않음). 표 열 폭 = 글자 길이 비율·최소 폭(본문 폭의 12% 또는 3자)·본문 폭 안
- 표지 채우기: title = 문서 제목, subtitle = 사업명(③ `slide_plan` 표지 사업명 규칙: 원문에 있는 이름, 지시어 제외), author = §5.6 작성 주체(없으면 줄째 지움), date = 작성 완료일(`YYYY년 M월 D일`). 표지 글 상자 넘침은 ③ `text_fit`으로 재 docx_check에 남긴다(글자 크기 유지)
- 머리말·꼬리말: 템플릿의 그림·쪽 번호 필드는 그대로, 글자를 새로 넣지 않는다. 문서 속성 제목 = 문서 제목, 작성자·회사 비움
- 자동 점검 코드(정확히): `old_text`, `placeholder_token`(`{{`, `xxxx`, `lorem`, `[작성 필요]`, `[확인 필요]`), `pattern_leftover`, `empty_block`, `table_too_wide`, `cover_overflow`, `direct_format`(참고, 직접 서식 문단이 본문의 30% 초과). 결과 `{"id": "docx_check", "title": "문서 점검", "status": "done", "summary": {"blocks": N, "issues": M}, "items": [{"location": str, "code": str, "detail": str}]}`, location은 "표지"·"목차"·"N장"·"부록". 틀 정리는 ③ `template_cleanup`에 `kept_cover_pictures` 요약을 더한다
- 새 경로 표지: `document.docx_render = 1`. 이 값이 없는 예전 문서만 지금 경로(`build_docx`). 틀을 골랐는데 못 읽으면 고정 서식 위 내장 디자인 + 마지막 문단 안내 "선택한 문서 템플릿을 찾지 못해 기본 서식으로 만들었습니다."(③과 같은 문구)
- 결정성: 같은 입력 → 같은 바이트(문서 속성 날짜 고정·zip 시각 고정, ③ `pptx_render`와 같게)
- 시험 기준선: API 기존 실패 12건(notification_dispatch_runtime 1, recovery_postgres 2, tts_audio 6, question_answering_postgres 1, runtime_http 2) + 작업 폴더 NextLauncherContractTests 1. Node는 main 대비 새 실패 0(작업 폴더 전용 `node_modules`). 시험 명령 `cd services/api && PYTHONPATH="src;tests" <venv python> -m pytest …`. ysna DB 확인은 `psql -d daon2_user`

## Review Focus

- 한글 문서에서 바꾼 학습 DOCX(스타일 없이 직접 서식 제목·1칸 표 제목 띠, 구역 여러 개): 제목 띠는 title_band, 직접 서식 제목은 그 서식을 본뜬 문단, 요약 상자로 잘못 분류하지 않음 → 작업 1 `test_hwp_style_title_band_not_callout`, 작업 2 `test_direct_format_heading_is_imitated`
- 표지가 별도 구역(첫 쪽 다른 머리말, 쪽 번호 1부터 다시)인 학습 DOCX: 결과 표지도 같은 구역 설정, 본문 쪽 번호가 1부터 → 작업 1 `test_cover_section_properties_kept`, 작업 4 `test_rendered_cover_keeps_title_page_section`
- 자동 번호 제목 스타일 + 본문 제목 글자에 "1.1 " 번호: 결과에 번호가 두 번 나오지 않음 → 작업 2 `test_heading_number_text_stripped_when_style_numbered`
- 학습 DOCX에 표·상자가 하나도 없음(패턴 0): 모든 블록이 내장 블록으로, 글자 나열 아님 → 작업 4 `test_render_without_patterns_uses_builtin_blocks`
- 긴 사업명이 표지 고정 글 상자를 넘침: 글자 크기 유지, docx_check `cover_overflow` → 작업 5 `test_detects_cover_overflow`

---

### Task 1: DOCX 패턴 찾기·보존

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/docx_patterns.py`
- Modify: `services/api/src/daon2_user_api/authoring/template_maker.py` (`_make_docx` 640행 부근: 본문 지우기 전에 패턴 분류·보존)
- Modify: `services/api/src/daon2_user_api/authoring/template_choice.py` (`_stale`: DOCX도 `info.get("docx_pattern_version") != 1`이면 다시 만듦)
- Test: `services/api/tests/test_docx_patterns.py`, `services/api/tests/test_template_maker.py`, `services/api/tests/test_authoring_template_choice.py`

**Interfaces:**
- Produces:
  - `DOCX_PATTERN_TYPES = ("cover", "divider", "title_band", "callout", "kpi_row", "table")`
  - `@dataclass(frozen=True) Block(start: int, end: int, kind: str)` — 본문 자식 인덱스 [start, end)
  - `find_blocks(body) -> list[Block]` — Global Constraints 찾기 규칙
  - `pattern_blocks(body) -> list[tuple[str, int, list]]` — 템플릿 본문의 (유형, n, 요소 목록)을 북마크로 읽음(다시 분류하지 않음)
  - `cover_roles(elements) -> dict[str, Any]` — 역할 북마크로 표지 칸 찾기
  - `_make_docx`는 지우기 전에 `find_blocks`로 분류해 대표를 고르고, 정리(Global Constraints 패턴 정리)한 뒤 본문 끝(`w:sectPr` 앞)에 북마크로 감싸 남긴다. 이미 북마크가 있는 본문(다시 정리)은 그 블록을 그대로 두고 정리만 다시 한다
- [ ] **Step 1: 실패 시험** — python-docx로 시험 안에서 만든 합성 학습 DOCX(표지 별도 구역 + 장 구분 페이지 + 1칸 제목 띠 + 1칸 요약 상자 + 3칸 숫자 행 + 머리 행 표 + 도형 단계도 + 큰 표지 그림 + 표 안 큰 사진 + 옛 회사명): `test_find_blocks_each_type`, `test_hwp_style_title_band_not_callout`, `test_make_template_keeps_patterns_without_text`(본문의 `w:t` 모두 빈 글자, 글 상자 포함, 메모·하이퍼링크 없음, 도형 단계도 없음), `test_cover_big_picture_kept_and_counted`, `test_non_cover_big_picture_removed`, `test_cover_roles_bookmarked`, `test_cover_section_properties_kept`, `test_info_has_docx_pattern_version`, `test_reclean_keeps_bookmarked_patterns`, `test_saved_docx_template_without_pattern_version_is_rebuilt`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_docx_patterns.py tests/test_template_maker.py tests/test_authoring_template_choice.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS(기존 DOCX 템플릿 시험의 "본문 0" 기대는 "패턴 블록 외 본문 0"으로 고침)
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 1: DOCX 패턴 찾기·보존`

### Task 2: 템플릿 읽기 공통화·스타일 매핑·번호

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/pptx_template_source.py` (`load_template`·`points_to_template`를 형식 공통으로: choice.format이 `pptx`·`docx`)
- Create: `services/api/src/daon2_user_api/authoring/docx_styles.py`
- Test: `services/api/tests/test_slide_plan.py`(load_template 기존 시험 유지), `services/api/tests/test_docx_styles.py`

**Interfaces:**
- Produces:
  - `load_template(context, choice, *, store, reader, action=None) -> TemplateResult | None` — 같은 서명, choice.format에 따라 `make_template(bytes, fmt)`로 다시 정리
  - `@dataclass(frozen=True) StyleMap(title: str|None, subtitle: str|None, h1: str, h2: str, h3: str|None, body: str, bullet: str|None, number: str|None, table: str|None, caption: str|None, toc_heading: str|None, numbered_headings: frozenset[str])` — 스타일 id
  - `style_map(doc) -> StyleMap` — Global Constraints 별칭·사용 빈도, `numbered_headings`는 basedOn까지 numPr가 걸린 제목 스타일
  - `strip_heading_number(text: str) -> str` — Global Constraints 정규식
  - `direct_heading_format(doc) -> dict | None` — 학습 문서 장 제목이 직접 서식이면 그 문단·런 서식(글꼴 크기·굵게·색·정렬·앞뒤 간격)
- [ ] **Step 1: 실패 시험** — `test_load_template_docx_recleans`, `test_style_map_korean_and_english_names`, `test_style_map_falls_back_to_defaults`, `test_heading_number_text_stripped_when_style_numbered`, `test_direct_format_heading_is_imitated`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_docx_styles.py tests/test_slide_plan.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 2: 템플릿 읽기 공통화·스타일 매핑·번호`

### Task 3: DOCX 블록 복제·채우기

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/docx_fill.py`
- Test: `services/api/tests/test_docx_fill.py`

**Interfaces:**
- Consumes: 작업 1 `pattern_blocks`·`cover_roles`
- Produces:
  - `clone_block(doc, elements: list, anchor) -> list` — 깊은 복사해 anchor 앞에 넣음. 그림 `wp:docPr id`·북마크 id 유일하게, 번호 목록 다시 시작은 새 `w:num`(같은 abstractNum), 관계(그림)는 같은 파트 공유, 복제본의 패턴 북마크는 지움
  - `fill_cover(elements, *, title: str, subtitle: str|None, author: str|None, date: str) -> None` — 역할 자리에 첫 런 글자, 나머지 런 비움, 값 없는 역할 줄은 줄째 지움
  - `fill_callout(elements, text: str) -> None`, `fill_kpi_row(elements, items: list[dict]) -> bool`(칸 수와 항목 수가 다르면 칸을 지우거나 같은 서식으로 늘림, 2~4 밖이면 False), `fill_table(elements, columns, rows) -> bool`(머리 행·본문 행 서식 복제로 행 맞춤, 열 수가 다르면 열 서식 반복·축소, 열 폭 비례), `fill_band(elements, text: str) -> None`, `fill_divider(elements, title: str, subtitle: str|None) -> None`
  - 채우지 않은 글자 런은 모두 빈 글자
- [ ] **Step 1: 실패 시험** — 작업 1 합성 템플릿으로 `test_clone_block_ids_unique_and_rels_valid`(저장·다시 열기, docPr·북마크 id 중복 없음), `test_fill_cover_roles_and_drop_empty_role_line`, `test_fill_table_more_rows_and_fewer_columns_keeps_header_format`, `test_fill_kpi_row_count_change`, `test_fill_clears_unfilled_runs`, `test_clone_restarts_numbering`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_docx_fill.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 3: DOCX 블록 복제·채우기`

### Task 4: 내장 블록과 DOCX 문서 렌더러

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/docx_layouts.py`, `services/api/src/daon2_user_api/authoring/docx_render.py`
- Test: `services/api/tests/test_docx_render.py`

**Interfaces:**
- Consumes: 작업 1~3
- Produces:
  - `add_builtin_callout(doc, anchor, text, *, theme) -> None`, `add_builtin_kpi_row(doc, anchor, items, *, theme) -> None`, `add_builtin_table(doc, anchor, columns, rows, *, style_map) -> None`, `add_builtin_cover(doc, anchor, *, title, subtitle, author, date, theme) -> None` (Global Constraints 내장 블록)
  - `@dataclass(frozen=True) DocxRenderResult(content: bytes, used: list[str], located: list[tuple[str, int]])` — used는 블록마다 `"pattern:<t>"`·`"builtin:<t>"`, located는 (location, 본문 자식 인덱스) 점검용
  - `render_document(template: bytes | None, document: Mapping, plan: Mapping | None, *, style: str, notice: str, missing_template: bool = False) -> DocxRenderResult` — Global Constraints 문서 구성 순서·스타일 매핑·번호·목차·표지 채우기. template이 None이면 고정 서식(지금 `studio_v2_ooxml.STYLES`·`NUMBERING` 기반 빈 문서) 위 내장 블록. `style`이 terms·contract면 블록·요약 없이 스타일 충실형. missing_template이면 마지막 문단에 안내 문구. 장 제목은 divider 패턴 → title_band 패턴 → 작업 2 `direct_heading_format` 서식 문단 → 제목 1 스타일 순. 끝에 패턴 원본 블록을 지운다. 결정적
- [ ] **Step 1: 실패 시험** — `test_render_proposal_order_with_patterns`(표지 → 목차 → 장 구분/제목 띠 → 요약 → 소목차 → 블록 → 부록 순서, used에 pattern:cover·pattern:callout·pattern:table), `test_render_without_patterns_uses_builtin_blocks`, `test_render_without_template_uses_fixed_style_with_builtin`, `test_render_terms_style_faithful_no_blocks`, `test_rendered_cover_keeps_title_page_section`, `test_toc_field_prefilled_without_update_fields`, `test_pattern_originals_removed`, `test_render_is_deterministic`, `test_missing_template_notice`, `test_no_left_stripe_in_builtin_callout`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_docx_render.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS. 합성 덱 두 벌(패턴 있는 학습 틀, 틀 없음)을 LibreOffice로 PDF·PNG로 그려 그림 경로를 보고에 남긴다
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 4: 내장 블록·DOCX 렌더러`

### Task 5: DOCX 자동 점검

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/docx_checks.py`
- Test: `services/api/tests/test_docx_checks.py`

**Interfaces:**
- Consumes: 작업 4 `DocxRenderResult.located`, ③ `text_fit.fits`, ③ `slide_plan.old_text_banned`
- Produces: `check_docx(content: bytes, *, banned_texts: list[str], located: list[tuple[str, int]]) -> list[dict]` — 항목 `{"location", "code", "detail"}`(Global Constraints 코드), `docx_check(issues, blocks: int) -> dict`, ③ `cleanup_check`에 `kept_cover_pictures` 요약 더하기
- [ ] **Step 1: 실패 시험** — 코드마다 일부러 틀린 문서로 `test_detects_<code>`(7개), 작업 4 렌더 결과는 `test_rendered_document_has_no_issues`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_docx_checks.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 5: DOCX 자동 점검`

### Task 6: 문서 구성 단계(작성 작업자)

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/docx_plan.py`
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`_finish_units`의 PPTX 분기 옆에 `output_formats == ["docx"]` 분기)
- Test: `services/api/tests/test_docx_plan.py`, `services/api/tests/test_authoring_pipeline_slides.py`

**Interfaces:**
- Consumes: 작업 2 `load_template`, 작업 4 `render_document`, 작업 5 `check_docx`·`docx_check`, ③ `slide_plan`의 `_refs`·`_unescaped`·`_unsupported_numbers`·`style_profile._clean`
- Produces:
  - `docx_plan_prompt(document: Mapping, *, chapters: list[dict], style_profile: Mapping | None) -> StudioPrompt` — `prompt_version="authoring-docx-plan-v1"`, `schema_name="authoring_docx_plan"`, 본문은 이스케이프된 데이터 블록(③과 같음)
  - `validate_docx_plan(data: Mapping, document: Mapping, chapters: list[dict], evidence_texts: Mapping[str, str]) -> tuple[dict, list[str]]` — 근거 번호 정규화·숫자 검사·예산·연속 3장·요약 1~3문장
  - `fallback_docx_plan(document: Mapping, chapters: list[dict]) -> dict` — 장마다 요약만
  - `chapters_of(session: Mapping, document: Mapping) -> list[dict]` — `plan.sections`와 unit 키로 장 묶기(③ 서버 구성과 같은 규칙)
  - 파이프라인: 약관·계약서가 아니면 진행률 95 "문서 구성" → 모델(재시도 규칙) → 검증 → `render_document` → `check_docx` → `document["docx_plan"]`, `document["docx_render"] = 1`, checks에 `docx_check`·`template_cleanup`. 약관·계약서는 plan 없이 render·check만 하고 `docx_render = 1`. 렌더 실패는 고정 서식으로, 그것도 실패면 docx_render 없이 저장(예전 경로) + 경고
- [ ] **Step 1: 실패 시험** — `test_validate_docx_plan_rejects_unsupported_numbers`, `test_validate_docx_plan_block_limits`, `test_docx_plan_prompt_escapes_body`, `test_chapters_from_plan_sections`, `test_pipeline_docx_stores_plan_render_and_checks`, `test_pipeline_terms_docx_style_faithful`, `test_pipeline_docx_plan_fallback_warning`, `test_pipeline_pptx_unchanged`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_docx_plan.py tests/test_authoring_pipeline_slides.py -q`
- [ ] **Step 3: 구현** — 위 Interfaces
- [ ] **Step 4: 통과 확인** — 같은 명령과 `pytest tests -q -k authoring` PASS
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 6: 문서 구성 단계`

### Task 7: 내보내기 연결·점검 탭·설명서

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_v2_export.py` (작성 문서 전용 DOCX 렌더러 `_authored_docx_renderer(stem, output, template_bytes=None)` 등록, `export_v2`가 DOCX에도 template_bytes 전달)
- Modify: `services/api/src/daon2_user_api/studio_v2_service.py` (`export`: 작성 문서 DOCX이고 `docx_render`가 있으면 `load_template(..., action=Action.VIEW)`)
- Modify: `packages/ui/src/authoring-wizard.jsx`, `packages/ui/src/authoring-messages.ko.js` (점검 탭 `docx_check` "문서 점검: 문제 N건" + 위치별 목록, `template_cleanup`의 `kept_cover_pictures` 안내 "표지에 큰 그림을 남겼습니다. 옛 고객 사진인지 확인하세요")
- Modify: `docs/manual/daon-user-manual/index.md` 2-7 + `scripts/build-daon-manuals.py all`
- Test: `services/api/tests/test_authored_docx_export.py`, `scripts/tests/authoring-wizard-react.test.mjs`

**Interfaces:**
- Consumes: 작업 2 `load_template`, 작업 4 `render_document`
- Produces: `docx_render`가 있는 작성 문서 DOCX는 `render_document(template_bytes, document, document.get("docx_plan"), style=…, notice=…, missing_template=points_to_template(choice) and template_bytes is None)`, 렌더 실패는 고정 서식으로 한 번 더, 그것도 실패면 `StudioError("STUDIO_SERVICE_UNAVAILABLE", 503)`. 없으면 지금 `_docx_renderer`
- [ ] **Step 1: 실패 시험** — `test_authored_docx_uses_saved_plan_and_template`, `test_authored_docx_without_docx_render_uses_old_path`, `test_authored_docx_template_unreadable_notice`, `test_authored_docx_render_failure_falls_back`, `test_export_reads_docx_template_with_view_action`, 마법사 시험 `docx_check·kept_cover_pictures 표시`
- [ ] **Step 2: 실패 확인** — `pytest tests/test_authored_docx_export.py -q`, UI 시험
- [ ] **Step 3: 구현** — 위 Interfaces. 설명서 2-7에 "워드 문서는 학습 문서의 표지·요약 상자·표 모양을 따라 만들고, 약관·계약서는 스타일만 따릅니다. 목차 쪽 번호는 Word에서 필드 업데이트로 채웁니다" 단락
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ④ 작업 7: DOCX 내보내기 연결·점검 탭·설명서`

### Task 8: 전체 시험·배포·실서버 1차·기록(메인이 직접)

- [ ] **Step 1: 전체 시험** — API 전체(기준선만), Node 전체(main 기준선 대비 새 실패 0)
- [ ] **Step 2: 병합·배포** — PR Broker 병합. ysna 배포 승인(서버·커밋·영향·확인·되돌리기) 뒤 `api`·`document-worker`·`studio-v2-worker`·`studio-worker`·`web`, 롤백 태그. DB 구조 변경 없음
- [ ] **Step 3: 실서버 1차** — 합성 학습 DOCX(표지 별도 구역·장 구분·제목 띠·요약 상자·숫자 행·디자인된 표·머리말 로고·쪽 번호·옛 회사명, 로컬 생성기 + 로컬 파일 서버로 올림)와 RFP로 제안서 DOCX: 표지·제목 띠·상자·표가 학습 모양, 옛 글자 0, 스타일·쪽 설정 유지, docx_check 0건, LibreOffice로 열어 그림 확인. 합성 약관 DOCX로 약관 초안: 조 번호 체계, 블록 없음. 틀 없는 제안서: 내장 디자인
- [ ] **Step 4: 정리** — 합성 노트북·템플릿 삭제, 내용 행 0 확인
- [ ] **Step 5: 기록** — WORK_STATUS, 설계서 §10. PR Broker 병합
