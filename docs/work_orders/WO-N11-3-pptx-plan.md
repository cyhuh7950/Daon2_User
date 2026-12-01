# WO-N11 ③ PPTX 만들기(디자인 품질) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 작성 문서를 PPTX로 낼 때 글자 나열이 아니라 발표 자료로 만든다. 내용 슬라이드마다 정보를 담은 시각 구성(카드·단계·비교·숫자 강조·표·차트·타임라인 등)을 두고, 학습 PPTX의 실제 구성 슬라이드(패턴 슬라이드)를 먼저 쓰며, 없으면 테마 색·글꼴로 내장 시각 구성 틀을 그린다.

**Architecture:** 템플릿을 만들 때(`template_maker`) 학습 PPTX·제공 템플릿의 구성 슬라이드를 기하 규칙으로 분류해 글자를 비운 패턴 슬라이드로 남긴다. 작성 작업자는 작성 끝에 모델로 슬라이드 구성(`document.slides`: 유형·헤드라인·항목·근거)을 만들고, 템플릿 슬롯 크기로 넘침을 재서 한 번 줄이거나 나눈 뒤 저장하고 자동 점검 결과를 점검 탭에 남긴다. 내보내기(API)는 같은 템플릿과 저장된 슬라이드로 결정적으로 렌더링한다(패턴 복제 → 채우기 → 내장 틀 → 패턴 원본 지우기). OfficeCLI(Apache-2.0)에서 슬라이드 복제·상속 해석·품질 점검 알고리즘을 파이썬으로 옮긴다.

**Tech Stack:** Python 3.14, python-pptx 1.0.2, lxml, Pillow 12.3.0(`ImageFont` 글자 폭), 글꼴 `fonts-nanum`(Debian 패키지, API 이미지), PostgreSQL, MinIO, React(작성 마법사 점검 탭)

**Spec:** `docs/work_orders/WO-N11-document-style.md` (§2 ③, §4.1, §5.1a의 "(③ 개정)" 두 줄, §5.3 A~G, §5.5 점검 탭, §7 ③, §8)

## Global Constraints

- 원칙(§5.3): 내용 슬라이드마다 정보를 담은 시각 구성 하나 이상(예외: `table` 하나뿐인 슬라이드, `text` 인용). 제목은 결론을 말하는 헤드라인 문장. 같은 `visual`을 3장 넘게 연달아 쓰지 않는다. 한 덱 한 모티프. 꾸밈용 요소·지어낸 내용 없음
- 구성 유형(정확히): `cover`, `agenda`, `section`, `cards`(2~4), `icon_rows`(3~4), `steps`(3~6), `timeline`(3~6), `compare`(정확히 2), `grid`(정확히 4), `kpi`(1~4), `table`, `chart`(`bar`·`line`·`pie`), `requirements`, `text`
- 글자 예산(어울 판단, §6이 만드는 사람에게 맡김. 글자 수는 공백 포함): 헤드라인 40, `agenda` 항목 3~8개·각 30, `cards` 제목 20·설명 80, `icon_rows` 제목 20·설명 60, `steps` 제목 16·설명 50, `timeline` 제목 12·설명 40, `compare` 제목 20·설명 160, `grid` 제목 18·설명 60, `kpi` 값 8·라벨 20, `table` 열 ≤5·행 ≤8·칸 30, `chart` 범주 ≤8·계열 ≤3, `requirements` 슬라이드당 행 ≤10, `text` 200
- `document.slides` 한 장 모양(정확히): `{"visual": str, "headline": str, "items": [{"title": str, "text": str, "value": str|None}], "table": {"columns": [str], "rows": [[str]]}|None, "chart": {"kind": str, "categories": [str], "series": [{"name": str, "values": [number]}]}|None, "notes": str, "refs": [str], "continued": bool}`
- 새 사실 금지: 슬라이드 글자는 작성 본문 문장·근거 번호 안에서만 줄인다. `kpi` 값과 `chart` 값의 숫자는 그 슬라이드 `refs` 근거 글자나 본문 문단 글자에 그대로 있어야 한다(없으면 그 슬라이드를 `cards`로 바꾼다)
- 내장 틀 좌표(§5.3-B2, OfficeCLI 규칙, 슬라이드 크기에 비례): 가장자리 여백 1.27cm(457,200 EMU) 이상, 블록 간격 0.76cm(274,320 EMU) 하나로 통일, 카드 폭 = (슬라이드 폭 − 2×여백 − (N−1)×간격)/N, 제목 글자 ≥ 본문 2배, 본문 18pt 이상(라벨·출처·쪽 번호·`kpi` 라벨 예외, 최소 12pt), `kpi` 값 60~72pt, 단계·타임라인은 번호 도형 + 화살표 커넥터(`tailEnd type="triangle"`), 채움 밝기 30% 미만 위 글자는 `FFFFFF`. 색은 테마 `accent1~6`·`dk1/lt1`, 글꼴은 테마 `+mj-lt`·`+mn-lt`만. 제목 밑 장식 줄·왼쪽 색 띠 카드·이모지 금지
- 패턴 슬라이드(§5.3-B1): 유형마다 대표 1~2장. 모든 글자 런 비움, 노트·주석 지움, 차트(`graphicFrame` 차트) 뺌, 그림은 2.5cm×2.5cm(900,000 EMU) 이하만 남김. 도형·선·묶음·배경 유지. 템플릿 정보 `info`에 `"pattern_version": 1`, `"patterns": [{"slide": 1부터 번호, "type": 유형, "count": 학습 문서에서 그 유형 슬라이드 수}]`, `"removed_pictures": 개수`, `"kept_small_pictures": 개수`. 정보 직렬화 8KiB 이하(`INFO_MAX_BYTES`)
- 넘침(§5.3-D): 상속을 푼 실제 위치·크기·`bodyPr` 여백(기본 91,440/45,720 EMU)·글꼴 크기로 계산. 글꼴 파일이 있으면 Pillow로 폭을 재고, 없으면 한글·한자 1em·그 밖 0.55em에 10% 여유. 줄 높이 라틴 1.2·한글 1.32배. 높이 > 사용 높이×1.05면 넘침. 글자 크기는 틀 값 아래로 줄이지 않는다
- 자동 점검(§5.3-E) 코드(정확히): `overflow`, `off_slide`(0.5cm=180,000 EMU 초과), `occluded`(뒤 불투명 도형이 글 상자 20% 이상), `low_contrast`(채움 밝기 <0.30, 글자 밝기 <0.80), `uneven_gap`, `misaligned`, `placeholder_token`(`{{`, `xxxx`, `lorem`, 빈 `()`·`[]`), `old_text`, `order`(표지 → 목차 → 장 구분이 그 장 앞). 점검 결과는 `document.checks`의 `{"id": "slide_check", "title": "슬라이드 점검", "status": "done", "summary": {"slides": N, "issues": M}, "items": [{"slide": n, "code": str, "detail": str}]}`
- 틀 정리 표시: `{"id": "template_cleanup", "title": "틀에서 지운 문구", "status": "done", "summary": {"removed_texts": N, "removed_pictures": N, "kept_small_pictures": N}, "items": [str]}`
- 틀을 못 쓸 때(§5.3-G): 고정 Daon2 테마(지금 `build_pptx`의 색·글꼴)에 내장 틀로 그린다. 글자 나열로 돌아가지 않는다. `document.slides`가 없는 예전 문서만 지금 경로(`authored_slides` + `build_pptx`)를 쓴다(§3 기존 동작 유지)
- 템플릿 지우기(§5.1a ③ 개정): 지우면 행을 지우고(DELETE) 객체를 지운다(최선 노력). 노트북을 지우면 그 노트북 소스로 만든 작업공간 템플릿(`origin='generated'`, `source_version_id`가 그 노트북 소스 판)도 행·객체를 지운다
- OfficeCLI 옮김(§4.1): 옮긴 파일 머리 주석 `옮김: OfficeCLI v1.0.163 <원본 경로> (Apache-2.0), 바꾼 점: …`. `services/api/third_party/officecli/LICENSE`·`NOTICE`(OfficeCLI 저장소 원문 사본). 실행 파일은 이번 계획에서 내려받지 않는다
- 어울 판단: 템플릿을 object_records에 넣어 스냅샷·복원에 포함하는 일(§5.1a)은 이 계획에서 뺀다. L2-A 복구는 노트북 범위 선택 자료만 다루고 템플릿은 작업공간·조직 범위라 복구 설계를 바꿔야 한다. 설계서 §8에 결정 항목으로 올린다(작업 10 기록 때)
- 렌더 점검(§5.3-F)은 이번 계획에서 구현하지 않는다. 작업 9 시범은 신산님 승인(서버 구성요소·내려받기) 뒤에만 한다
- 시험 기준선: API 기존 실패 12건(notification_dispatch_runtime 1, recovery_postgres 2, tts_audio 6, question_answering_postgres 1, runtime_http 2)과 작업 폴더의 NextLauncherContractTests 1. Node는 main 기준선 대비 새 실패 0(작업 폴더 전용 `node_modules`). ysna DB 확인은 `psql -d daon2_user`

## Review Focus

- 4:3(9,144,000×6,858,000) 학습 PPTX와 16:9(12,192,000×6,858,000) 학습 PPTX: 내장 틀 좌표와 패턴 재배치가 슬라이드 크기에 맞아야 한다 → 작업 5 `test_builtin_layouts_scale_to_4_3_and_16_9`
- 띄어쓰기 없는 긴 한글 낱말·영문 URL이 좁은 카드에 들어감: 글자 단위로 줄바꿈해 높이를 재고 넘침으로 잡아야 한다 → 작업 2 `test_measure_breaks_long_korean_word_by_char`
- 항목 수가 패턴 용량보다 많거나 적음(카드 3장 패턴에 항목 2개·5개): 남는 묶음을 지우고 재배치하거나 더 큰 틀로 바꿔야 한다 → 작업 4 `test_fill_removes_extra_groups_and_respaces`, `test_fill_falls_back_when_items_exceed_pattern`
- 마스터 배경이 어두운 틀: 내장 틀 글자가 흰색 계열이 되고 `low_contrast`가 0이어야 한다 → 작업 5 `test_dark_master_background_uses_light_text`
- 빈 레이아웃·제목만 레이아웃이 없는 틀: 내장 틀은 가장 적은 자리표시자 레이아웃을 쓰고 남은 자리표시자를 지워야 한다 → 작업 5 `test_builtin_without_blank_layout_removes_unused_placeholders`

---

### Task 1: 템플릿 완전 지우기와 노트북 지우기 연쇄

**Files:**
- Modify: `services/api/src/daon2_user_api/document_template_store.py` (`delete` 391~403행)
- Modify: `services/api/src/daon2_user_api/notebook_deletion.py` (`PostgresNotebookDeletionStore.delete_scoped` 123~159행)
- Test: `services/api/tests/test_document_template_store.py`, `services/api/tests/test_notebook_deletion_worker.py`

**Interfaces:**
- Produces: `PostgresDocumentTemplateStore.delete(...)`는 같은 서명, 행 DELETE 후 커밋 뒤 `_discard(object_key)`. `delete_scoped`는 `delete_notebook_scope` 호출 전에 같은 거래에서 `DELETE FROM document_templates WHERE tenant_id=%s AND workspace_id=%s AND origin='generated' AND source_version_id IN (SELECT source_version_id FROM source_versions WHERE … notebook_id=%s) RETURNING object_key`의 키를 `object_keys`에 더한다(실제 소스 판 표·열 이름은 `delete_notebook_scope` 정의 `migrations/versions/0023_notebook_deletion.py`에서 확인)

- [ ] **Step 1: 실패 시험** — `test_delete_removes_row_and_object`(지운 뒤 `deleted_at` 행이 아니라 행 자체가 없고 객체 저장소 `delete`가 그 키로 불림), `test_notebook_deletion_removes_generated_templates`(그 노트북 소스로 만든 템플릿 행·객체가 지워지고 다른 노트북·조직 템플릿은 남음)
- [ ] **Step 2: 실패 확인** — `.venv/Scripts/python.exe -m pytest services/api/tests/test_document_template_store.py services/api/tests/test_notebook_deletion_worker.py -q` → 새 시험 FAIL
- [ ] **Step 3: 구현** — 위 Interfaces대로. 부분 유일 색인과 `deleted_at` 열은 그대로 둔다(이미 지운 예전 행 호환). 이미 고른 세션은 `template_choice.prepare`의 `_exists`가 False → 다음 순서(기존 동작)
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 1: 템플릿 완전 지우기·노트북 지우기 연쇄`

### Task 2: 상속 해석과 글자 측정(OfficeCLI 옮김)

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/pptx_geometry.py`, `services/api/src/daon2_user_api/authoring/text_fit.py`
- Create: `services/api/third_party/officecli/LICENSE`, `services/api/third_party/officecli/NOTICE`
- Modify: `services/api/Dockerfile` (apt 목록에 `fonts-nanum`)
- Test: `services/api/tests/test_pptx_geometry.py`, `services/api/tests/test_text_fit.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) Frame(x: int, y: int, w: int, h: int, inset_l: int, inset_t: int, inset_r: int, inset_b: int)` (EMU)
  - `resolve_frame(shape) -> Frame | None` — 도형에 `xfrm`이 없으면 레이아웃 → 마스터 자리표시자에서 짝(idx 일치 → 같은 계열 type: title=ctrTitle, body=subTitle=obj → idx만 있으면 body)을 찾아 위치를 물려받는다. `bodyPr` 여백도 같은 순서로 물려받고 없으면 기본값(OfficeCLI `SlideComposition.cs`)
  - `resolve_font_pt(shape, paragraph_index: int = 0) -> float` — 런 → 문단 → 도형 lstStyle → 레이아웃 ph → 마스터 ph → 마스터 txStyles → presentation defaultTextStyle 순, 없으면 제목 44·부제 32·본문 24(OfficeCLI `PowerPointHandler.StyleList.cs`)
  - `resolve_font_name(shape, theme) -> str` — `+mj-lt`·`+mn-lt`를 테마 글꼴로, 한글은 `ea` 글꼴 우선
  - `theme_colors(prs) -> dict[str, str]` (`accent1`…`lt1` → `RRGGBB`), `luminance(rgb: str) -> float`
  - `measure_height(text: str, *, font_name: str, size_pt: float, width_emu: int) -> int` (EMU), `fits(text: str, frame: Frame, *, font_name: str, size_pt: float) -> bool`, `font_file(font_name: str) -> str | None` (`/usr/share/fonts`에서 이름으로 찾고, 한글 글꼴이 없으면 `NanumGothic`)
- [ ] **Step 1: 실패 시험** — `test_resolve_frame_inherits_layout_placeholder`(xfrm 없는 제목 자리표시자가 레이아웃 값), `test_resolve_frame_falls_back_to_master`, `test_resolve_font_pt_chain`(런 18pt > lstStyle 20pt > 마스터 txStyles 24pt 순서 각각), `test_measure_breaks_long_korean_word_by_char`(띄어쓰기 없는 한글 40자가 폭 2cm에서 여러 줄), `test_fits_uses_fallback_metric_without_font`(글꼴 파일 없음 → 한글 1em·라틴 0.55em·10% 여유), `test_luminance_bounds`(`000000`→0, `FFFFFF`→1)
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_pptx_geometry.py services/api/tests/test_text_fit.py -q` → ImportError
- [ ] **Step 3: 구현** — 위 서명. 옮긴 파일 머리 주석과 third_party 사본(Global Constraints). 줄바꿈: 공백 단위로 나누고 한 낱말이 폭보다 길면 글자 단위
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 2: PPTX 상속 해석·글자 측정(OfficeCLI 옮김)`

### Task 3: 패턴 분류와 패턴 슬라이드 보존

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/pptx_patterns.py`
- Modify: `services/api/src/daon2_user_api/authoring/template_maker.py` (`_make_pptx` 355~415행)
- Modify: `services/api/src/daon2_user_api/document_template_store.py` (`upload_org`: `info_json`에 `make_template(content, fmt).info`, 실패하면 `{}`)
- Modify: `services/api/src/daon2_user_api/authoring/template_choice.py` (`_from_learning`·`prepare`: 저장 템플릿 `info.get("pattern_version") != 1`인 PPTX는 지우고 다시 만든다)
- Test: `services/api/tests/test_pptx_patterns.py`, `services/api/tests/test_template_maker.py`, `services/api/tests/test_authoring_template_choice.py`

**Interfaces:**
- Consumes: 작업 2 `resolve_frame`, `resolve_font_pt`
- Produces:
  - `PATTERN_TYPES = ("cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi", "table")`
  - `classify_slide(slide) -> str | None` — 규칙(§5.3-B1): 같은 크기(±10%) 글 상자·도형 N개가 가로 한 줄 → `cards`(2~4), 세로 한 줄이고 각 줄 앞에 작은 도형 → `icon_rows`(3~4), 화살표·갈매기형(`rightArrow`·`chevron`·`homePlate`)이나 커넥터로 이어진 N개 → `steps`(3~6), 가로선 위 점·날짜 N개 → `timeline`, 큰 상자 2개가 슬라이드 폭 절반씩 → `compare`, 2×2 → `grid`, 본문 2배 이상 큰 숫자 글 상자 1~4개 → `kpi`, 본문 영역 절반 이상 표 → `table`, 그 밖 None
  - `@dataclass(frozen=True) Slot(role: str, order: int, group: int | None, frame: Frame, font_pt: float, font_name: str)` — role은 `title`·`item_title`·`item_text`·`value`·`label`
  - `slots_of(slide) -> list[Slot]` — 읽는 순서(위→아래, 왼→오른), 반복 묶음마다 `group` 번호
  - `_make_pptx`는 슬라이드를 모두 지우기 전에 분류해 유형마다 대표 1~2장(같은 유형 중 레이아웃 사용 빈도가 높은 것 → 앞 번호)을 남기고, 남긴 슬라이드에 Global Constraints의 패턴 정리(글자·노트·주석·차트·큰 그림)를 한다. 남긴 슬라이드의 글자도 `removed_texts`에 넣는다
- [ ] **Step 1: 실패 시험** — 합성 PPTX(python-pptx로 시험 안에서 생성: 카드 3개, 갈매기형 4단계, 2×2, 큰 숫자 3개, 표, 제목+본문, 사진 큰 그림, 차트)로 `test_classify_each_pattern`(유형 정확히), `test_text_only_slide_is_not_pattern`, `test_make_template_keeps_patterns_without_text`(남은 슬라이드 수 = 유형 수, 모든 `a:t` 빈 글자, 노트 없음, 차트 파트 없음, 큰 그림 없음·작은 그림 유지), `test_info_has_pattern_version_and_types`, `test_upload_org_stores_info`, `test_saved_template_without_pattern_version_is_rebuilt`
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_pptx_patterns.py services/api/tests/test_template_maker.py services/api/tests/test_authoring_template_choice.py -q` → 새 시험 FAIL
- [ ] **Step 3: 구현** — 위 Interfaces. 기존 `test_template_maker.py`의 "슬라이드 0장" 기대는 "패턴이 아닌 슬라이드 0장"으로 고친다(설계 개정)
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 3: 패턴 분류·패턴 슬라이드 보존`

### Task 4: 슬라이드 복제와 패턴 채우기

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/pptx_clone.py`, `services/api/src/daon2_user_api/authoring/pptx_fill.py`
- Test: `services/api/tests/test_pptx_clone.py`, `services/api/tests/test_pptx_fill.py`

**Interfaces:**
- Consumes: 작업 3 `slots_of`, `Slot`; 작업 2 `fits`
- Produces:
  - `clone_slide(prs, source_slide) -> slide` — 같은 파일 안 복제(OfficeCLI `Mutations.cs` CloneSlide): 도형 id 새로 매김·커넥터 `stCxn`/`endCxn` id 고침, 그림·미디어 관계는 같은 파트 공유, 차트·포함 개체 파트는 깊은 복사, 바뀐 rId를 XML에 다시 씀, 레이아웃 관계 유지, 노트는 만들지 않음
  - `fill_pattern(slide, slide_spec: dict) -> bool` — 슬롯에 헤드라인·항목을 넣는다(슬롯 서식 유지, 첫 런에 넣고 나머지 런 지움). 항목이 적으면 남는 `group` 묶음 도형을 지우고 남은 묶음을 같은 간격으로 다시 배치. 항목이 패턴 묶음 수보다 많으면 False(호출 쪽이 다른 패턴·내장 틀로). 채우지 않은 글자 런은 모두 빈 글자
- [ ] **Step 1: 실패 시험** — `test_clone_slide_ids_unique_and_rels_valid`(복제 뒤 저장·다시 열기, 슬라이드 안 `cNvPr id` 중복 없음, 모든 `r:embed`·`r:id`가 관계에 있음), `test_clone_deep_copies_chart_part`, `test_fill_sets_text_keeps_format`(글꼴 크기·색 유지), `test_fill_removes_extra_groups_and_respaces`(3묶음 패턴에 항목 2개 → 묶음 2개, 간격 같음), `test_fill_falls_back_when_items_exceed_pattern`(항목 5개 → False), `test_fill_clears_unfilled_runs`
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_pptx_clone.py services/api/tests/test_pptx_fill.py -q` → ImportError
- [ ] **Step 3: 구현** — 위 서명, 옮긴 파일 머리 주석
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 4: 슬라이드 복제·패턴 채우기`

### Task 5: 내장 시각 구성 틀과 덱 렌더러

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/pptx_layouts.py`, `services/api/src/daon2_user_api/authoring/pptx_render.py`
- Test: `services/api/tests/test_pptx_layouts.py`, `services/api/tests/test_pptx_render.py`

**Interfaces:**
- Consumes: 작업 2~4 전부
- Produces:
  - `draw(slide, slide_spec: dict, *, theme: dict[str, str], dark: bool, size: tuple[int, int]) -> None` — 유형마다 하나의 그리기 함수(`cover`·`agenda`·`section`·`cards`·`icon_rows`·`steps`·`timeline`·`compare`·`grid`·`kpi`·`table`·`chart`·`requirements`·`text`). 좌표·글자 규칙은 Global Constraints. 덱 모티프는 강조색 번호 원(`ellipse`, `accent1`)으로 고정. `chart`는 python-pptx `add_chart`(막대 `COLUMN_CLUSTERED`·선 `LINE`·원 `PIE`), 색은 테마
  - `pick_layout(prs, visual: str)` — `cover`는 ctrTitle 레이아웃, `section`은 Section Header(이름·type `secHead`), 그 밖은 빈 레이아웃 → 제목만 → 자리표시자가 가장 적은 레이아웃. 쓰지 않는 자리표시자는 지운다
  - `@dataclass(frozen=True) RenderResult(content: bytes, used: list[str])` — `used[i]`는 i번째 슬라이드에 쓴 것(`"pattern:<type>"`·`"builtin:<type>"`·`"layout:<type>"`)
  - `render_deck(template: bytes | None, slides: list[dict], *, title: str, closing_note: str) -> RenderResult` — template은 `make_template`을 거친 PPTX(없으면 고정 Daon2 테마의 빈 덱). 템플릿에 남은 슬라이드를 `classify_slide`로 다시 분류해(정보 불필요) 슬라이드마다 맞는 패턴을 복제해 `fill_pattern`, 실패하면 `draw`. `notes`와 `refs`를 발표자 노트에, 마지막 노트에 `closing_note`. 끝에 패턴 원본 슬라이드를 지운다. 결정적(같은 입력 → 같은 바이트, 시각·난수 없음)
- [ ] **Step 1: 실패 시험** — `test_each_builtin_type_draws_visual`(유형마다 글 상자 외 도형·표·차트가 하나 이상, `text` 제외), `test_builtin_layouts_scale_to_4_3_and_16_9`(여백 ≥457,200, 카드 간격 모두 274,320, 슬라이드 밖 없음), `test_dark_master_background_uses_light_text`, `test_builtin_without_blank_layout_removes_unused_placeholders`, `test_render_prefers_pattern_then_builtin`(`used`에 `pattern:cards`와 패턴 없는 `builtin:steps`), `test_render_removes_pattern_originals`(결과 슬라이드 수 = slides 수), `test_render_without_template_uses_fixed_theme_visuals`, `test_render_is_deterministic`, `test_no_title_underline_or_left_stripe`(제목 아래 높이 < 0.2cm 가로 막대 없음, 카드 왼쪽 좁은 색 띠 없음)
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_pptx_layouts.py services/api/tests/test_pptx_render.py -q` → ImportError
- [ ] **Step 3: 구현** — 위 서명
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 5: 내장 시각 구성 틀·덱 렌더러`

### Task 6: 자동 점검

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/pptx_checks.py`
- Test: `services/api/tests/test_pptx_checks.py`

**Interfaces:**
- Consumes: 작업 2 `resolve_frame`·`resolve_font_pt`·`fits`·`luminance`·`theme_colors`
- Produces: `check_deck(content: bytes, *, banned_texts: list[str], visuals: list[str]) -> list[dict]` — 항목 `{"slide": 1부터, "code": Global Constraints 코드, "detail": str}`. `old_text`는 `banned_texts`(템플릿 `removed_texts` + 학습 문서 파일 이름에서 뽑은 `style_profile.banned_terms`)의 4자 이상 문구가 슬라이드·노트에 있으면. `order`는 `visuals` 순서로 판단. `uneven_gap`은 같은 줄 반복 요소 간격 차이 > 0.1cm, `misaligned`는 같은 줄 반복 요소 위쪽 차이 > 0.1cm(OfficeCLI `view issues`의 넘침·밖·가림·저대비 옮김, 상속을 먼저 푼다)
- [ ] **Step 1: 실패 시험** — 코드마다 하나씩 일부러 틀린 덱으로 `test_detects_<code>`(9개), 작업 5 렌더 결과 덱은 `test_rendered_deck_has_no_issues`(빈 목록)
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_pptx_checks.py -q` → ImportError
- [ ] **Step 3: 구현** — 위 서명
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 6: 슬라이드 자동 점검`

### Task 7: 슬라이드 구성 단계(작성 작업자)

**Files:**
- Create: `services/api/src/daon2_user_api/authoring/slide_plan.py`, `services/api/src/daon2_user_api/authoring/pptx_template_source.py`
- Modify: `services/api/src/daon2_user_api/authoring/pipeline.py` (`_finish_units` 825~859행: 점검 뒤, `final` 만들기 전)
- Test: `services/api/tests/test_slide_plan.py`, `services/api/tests/test_authoring_pipeline_slides.py`

**Interfaces:**
- Consumes: 작업 3 `slots_of`·`info.patterns`, 작업 5 `render_deck`, 작업 6 `check_deck`, 작업 2 `fits`
- Produces:
  - `load_template(context, choice: Mapping, *, store, reader) -> bytes | None` (`pptx_template_source.py`) — `origin` `org`·`saved`는 `store.read_bytes(tenant, workspace, template_id)`, `notebook`은 `reader.read_named(context, source_version_id, "pptx", action=Action.GENERATE)[0]`, `none`·실패는 None. 돌려주기 전에 `make_template(bytes, "pptx").content`로 다시 정리(§5.1a 쓸 때마다 지우기)
  - `SLIDE_TYPES: dict[str, dict]` — Global Constraints 예산
  - `slide_plan_prompt(document: Mapping, *, style_profile: Mapping | None, pattern_types: list[str]) -> StudioPrompt` — 먼저 제목 순서, 슬라이드마다 `document.slides` 모양, 예산·새 사실 금지·연속 3장 제한·헤드라인 문장을 시스템 지시로. `prompt_version="authoring-slide-plan-v1"`, `schema_name="authoring_slide_plan"`, `max_output_tokens=6000`
  - `validate_plan(data: Mapping, document: Mapping, evidence_texts: Mapping[str, str]) -> tuple[list[dict], list[str]]` — (고친 슬라이드, 위반 목록). 숫자 검사·예산·연속 반복·유형 항목 수
  - `fit_plan(slides: list[dict], template: bytes | None) -> tuple[list[dict], list[tuple[int, str]]]` — 슬롯(패턴) 또는 내장 틀 칸 크기로 넘치는 (슬라이드 번호, 슬롯) 목록. 줄이기 프롬프트 `shorten_prompt(items) -> StudioPrompt`(`authoring-slide-shorten-v1`)는 한 번만, 남은 넘침은 같은 유형 "(계속)" 슬라이드로 나누고(`continued: true`), 그래도 넘치면 더 큰 유형(`cards`→`compare`→`text`)
  - 슬라이드 통계: `style_profile.stats`에 슬라이드 통계가 없으면(②에서 PPTX가 아닌 표본) 학습 PPTX 섹션으로 `style_stats(sections, slides=True)`를 그 자리에서 다시 계산해 프롬프트에 넣는다. 학습 문서 구성 유형 빈도는 템플릿 `info.patterns[].count`
  - `_finish_units`: `session["output_formats"] == ["pptx"]`일 때만 진행률 95 "슬라이드 구성" → 모델 → `validate_plan`(위반 있으면 한 번 다시 요청, 그래도 있으면 서버 규칙으로 고친 결과) → `fit_plan` → `render_deck` → `check_deck` → 최대 2회 고쳐 다시 점검 → `final["document"]["slides"]`, `checks`에 `slide_check`·`template_cleanup`. 모델 실패(`StudioError`)면 `authored_slides` 문장으로 `cards`·`text` 슬라이드를 서버가 만든다(글자 나열 금지 유지)
- [ ] **Step 1: 실패 시험** — `test_validate_plan_rejects_number_not_in_evidence`(`kpi` "98%"가 근거에 없음 → `cards`), `test_validate_plan_limits_consecutive_visuals`(같은 유형 4장 연속 → 위반), `test_validate_plan_item_counts`(`compare` 3항목 → 위반), `test_fit_plan_shortens_once_then_splits`(가짜 모델: 줄이기 1회 호출, 남은 넘침은 "(계속)"), `test_pipeline_pptx_stores_slides_and_checks`(가짜 LLM·가짜 템플릿 저장소로 `document.slides`·`slide_check`·`template_cleanup` 저장, 모든 내용 슬라이드 `visual` ≠ 글머리표), `test_pipeline_docx_has_no_slides`, `test_slide_plan_model_failure_falls_back_to_visual_slides`, `test_load_template_recleans_provided_template`
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_slide_plan.py services/api/tests/test_authoring_pipeline_slides.py -q` → ImportError
- [ ] **Step 3: 구현** — 위 서명. 작업자 생성자(`studio_v2_worker.py` 309행 부근)는 이미 `templates`·`original_reader`를 넘긴다
- [ ] **Step 4: 통과 확인** — 같은 명령과 기존 작성 시험 `pytest services/api/tests -q -k "authoring"` PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 7: 슬라이드 구성 단계`

### Task 8: 내보내기 연결과 점검 탭

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_v2_export.py` (`export_v2` 667~679행, `_authored_pptx_renderer` 594~597행)
- Modify: `services/api/src/daon2_user_api/studio_v2_service.py` (`export` 99~127행)
- Modify: `packages/ui/src/authoring-wizard.jsx` (점검 탭 330행 부근), `packages/ui/src/authoring-messages.ko.js`
- Modify: 사용자 설명서 2-7 원본(`docs/` 아래 설명서 원본, ①·② 때 고친 파일)
- Test: `services/api/tests/test_studio_v2_export.py`, `packages/ui` 기존 작성 마법사 시험 파일

**Interfaces:**
- Consumes: 작업 7 `load_template`, 작업 5 `render_deck`
- Produces: `export_v2(format_name, output, *, include_sources=True, template_bytes: bytes | None = None)`. 작성 문서 PPTX 렌더러는 `document.slides`가 있으면 `render_deck(template_bytes, slides, title=…, closing_note=CLOSING_NOTE)`, 없으면 지금 경로. `StudioV2Service.export`는 작성 문서 PPTX일 때 `content["template_choice"]`로 `load_template`(저장소는 `PostgresDocumentTemplateStore(self._cloud_store, self._object_storage)`, 리더는 `StudioOriginalReader`) 결과를 넘긴다. 읽기 실패는 None(고정 테마 내장 틀)
- 점검 탭: `slide_check` → "슬라이드 점검: 문제 N건" + 슬라이드 번호별 목록(코드는 한글 이름으로), `template_cleanup` → "틀에서 지운 문구 N개 · 뺀 그림 N개 · 남긴 작은 그림 N개(고객 로고인지 확인하세요)" + 지운 문구 목록. 문구는 모두 `authoring-messages.ko.js`
- [ ] **Step 1: 실패 시험** — `test_authored_pptx_uses_saved_slides_and_template`(템플릿의 테마 색이 결과에 있음, 슬라이드 수 = slides), `test_authored_pptx_without_slides_uses_old_path`, `test_authored_pptx_template_unreadable_falls_back_to_visual`, 마법사 시험 `slide_check·template_cleanup 점검 표시`
- [ ] **Step 2: 실패 확인** — `pytest services/api/tests/test_studio_v2_export.py -q`와 UI 시험 명령 → 새 시험 FAIL
- [ ] **Step 3: 구현** — 위 Interfaces. 설명서 2-7에 "PPTX는 학습 문서의 슬라이드 구성을 따라 시각 자료로 만들고, 점검 탭의 슬라이드 점검·틀에서 지운 문구를 확인" 한 단락
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS
- [ ] **Step 5: 커밋** — `WO-N11 ③ 작업 8: 내보내기 연결·점검 탭`

### Task 9: 렌더 점검 시범(신산님 승인 뒤, 메인이 직접)

- [ ] **Step 1: 승인 요청** — 무엇을 내려받는지(LibreOffice Debian 패키지, OfficeCLI linux-arm64 v1.0.163 34,939,443B·sha256 확인), 어디서 돌리는지(ysna 임시 컨테이너, 네트워크 차단, 끝나면 지움), 비교 항목을 신산님께 묻는다. 승인이 없으면 이 작업은 건너뛰고 기록한다
- [ ] **Step 2: 시범** — 작업 5 렌더 결과 덱 3벌(4:3·16:9·어두운 배경)을 두 엔진으로 PNG로 만들어 비교: 한글 글꼴, 표·차트·도형 정확도, 시간·메모리, 네트워크 차단 동작. 결과를 설계서 §8 렌더 엔진 결정 줄에 적고 신산님께 고르시게 한다(구현은 다음 계획)

### Task 10: 전체 시험·배포·실서버 1차·기록

- [ ] **Step 1: 전체 시험** — API 전체(기준선만), Node 전체(main 기준선 대비 새 실패 0)
- [ ] **Step 2: 병합·배포** — PR Broker 병합. ysna 배포 승인(서버·커밋·영향·확인·되돌리기) 뒤 `api`·`document-worker`·`studio-v2-worker`·`studio-worker`·`web`. 이전 이미지 롤백 태그. DB 구조 변경 없음
- [ ] **Step 3: 실서버 1차(어울 직접)** — 브라우저 안 합성 학습 PPTX(16:9, 마스터 로고·배경, 카드 3개·갈매기형 4단계·2×2·큰 숫자·표 슬라이드, 옛 회사명): 제안서 PPTX 작성 → 모든 내용 슬라이드에 시각 구성, 학습 패턴 재사용(`used`)과 없는 유형의 내장 틀, 테마·로고 유지, 옛 글자·노트·속성 0, `slide_check` 0건, 같은 유형 3장 넘게 연속 없음, 제목만 읽어도 흐름이 섬. 내려받은 PPTX를 python-pptx로 다시 열어 확인하고 슬라이드 몇 장을 그림으로 보여 드릴 수 있으면 함께 보고. 템플릿 지우기 → 행·객체 없음, 노트북 지우기 → 만든 템플릿도 없음(`psql -d daon2_user`)
- [ ] **Step 4: 정리** — 합성 노트북·템플릿 삭제, 내용 행 0 확인
- [ ] **Step 5: 기록** — WORK_STATUS, 설계서 §10. PR Broker 병합
