# 제안서 장표 2단계: 장표 고르기·쓰기·연결 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 목차 PPT 제안서를 만들 때 모델이 템플릿 장표를 고르고 칸마다 글을 쓰며, 저장·점검·내려받기까지 템플릿 장표로 이어지게 한다.

**Architecture:** 순수 함수(장표 목록 `sheet_catalog`, 프롬프트·검사 `sheet_story`, 저장 내용 → 덱 쪽 목록 `sheet_pages`)를 만들고, `pipeline`에서는 장표를 쓸 수 있을 때만 기획·작성·덱 조립을 새 함수로 보낸다. 장표를 쓸 수 없으면 지금 경로 그대로다.

**Tech Stack:** Python, python-pptx, React(packages/ui)

**Spec:** `docs/superpowers/specs/2026-12-14-proposal-template-sheets-design.md` §4.2~4.8

## Global Constraints

- 적용 대상은 `OUTLINE_TEMPLATES` 두 개의 목차 PPT뿐이다. 일반 PPT·워드·기존 세션의 시험은 고치지 않고 통과해야 한다.
- `sheet` 없는 장표가 하나라도 있는 세션은 지금 방식이다. DB 변경은 없다.
- 안내 문구, 옛 고객명·사업명·금액·날짜·인력 수가 결과에 남으면 실패다. 장수는 작성자가 정한 대로다.
- 합성 자료만 저장소에 넣는다(공개 저장소). 실제 템플릿·기존 제안서는 넣지 않는다.
- 화면 설명은 ⓘ에만 둔다.

## Review Focus

- 쓰는 도중(작업 사이)에 템플릿을 읽지 못하게 된 세션: 이미 쓴 장표는 남고 나머지는 지금 방식으로 쓴다.
- 실제 제안서를 템플릿으로 올린 경우: 로고·사진·바탕 글에 옛 고객이 남지 않는다.
- 모델이 없는 장표 번호나 없는 칸 번호, 열 수가 다른 표를 준 경우: 장수와 모양이 유지된다.
- 제안요청서가 아주 길 때: 그 잎의 요구 원문이 근거에 들어간다.
- 내려받을 때 템플릿 원본이 바뀌었거나 지워진 경우: 기본 서식으로 만들고 노트에 알린다.

### Task 1: 장표 목록 `authoring/sheet_catalog.py`

**Interfaces — Produces:**
- `read_book(content: bytes) -> SheetBook | None`; `SheetBook(content, sha256, sheets, choices: list[int], guide, matrix_rows: int)`
- `SheetBook.menu() -> str`(기획용 목록), `SheetBook.spec(index) -> dict`(작성용 칸 목록), `SheetBook.kind(index) -> "table"|"cards"`
- `view_of(sheet, headline, values, refs, notes) -> dict`(화면·문단·점검용 `slide_shape`)
- `pptx_template_source.load_sheets(context, choice, *, store, reader, action=None) -> bytes | None`

- [x] 시험: 조견표·표지·장 구분과 빈 곳 25% 넘는 장표는 `choices`에서 빠지고, 3가지보다 적으면 빈 곳 장표가 돌아온다
- [x] 시험: 안내용 양식이면 spec에 힌트가 있고, 실제 제안서면 힌트와 표 머리 글이 없다
- [x] 시험: 학습 문서로 만든 템플릿(`saved`)은 학습 문서 원본을, 조직·노트북은 원본을 읽는다. 실패는 None
- [x] 시험: 실제 제안서 템플릿으로 만든 덱에 로고·사진·바탕 글이 남지 않는다(`pptx_sheet_fill`)
- [x] 구현·통과·커밋

### Task 2: 기획·작성 프롬프트와 검사 `authoring/sheet_story.py`

**Interfaces — Produces:**
- `sheet_plan_prompt(...)`, `validate_sheet_plan(data, n, book, previous_sheets, used_headlines)`, `fallback_sheet_plan(...)`
- `sheet_write_prompt(rows, book, ..., evidence: Evidence, common: bool)`, `validate_sheets(data, rows, book, evidence, ...) -> Written(values, views, flags, violations)`
- `Evidence(rfp, past, knowledge)`(모두 `[(ref, 글)]`), `carried_facts(text, past, allowed) -> list[str]`, `is_past_proposal(title) -> bool`
- `content_kind(titles) -> "common"|"business"`

- [x] 시험: 없는 장표 번호·4장 연속·장수 다름이 위반이고, 장표가 3가지보다 적으면 연속 제한이 없다
- [x] 시험: 없는 칸은 버리고, `[확인 필요]` 칸은 비워 노트로 옮기고, 표 칸은 「-」가 된다
- [x] 시험: 실제로 넣어 보고 넘친 글·빠진 글이 위반으로 나온다
- [x] 시험: 안내 문구, 기존 제안서에만 있는 금액·날짜·기간·인력·기관명이 위반이고, 제안요청서에도 있으면 아니다
- [x] 시험: 공통이면 기존 제안서를 바탕으로, 업무면 제안요청서를 바탕으로 쓰라는 지시와 세 근거 블록이 들어간다
- [x] 구현·통과·커밋

### Task 3: 저장·덱·내려받기 `authoring/sheet_pages.py` + `pipeline.py` + `studio_v2_export.py`

**Interfaces — Produces:**
- `deck_pages(content) -> (pages, info, locations)`: 저장 내용 → `render_sheets` 입력
- 장표 행에 `sheet`, `values`를 더하고 `slide`에는 `view_of` 결과를 둔다. `document["sheet_deck"] = {"sha256", "cover"}`
- 제안요청서 근거는 잎마다 다시 고르고(`stable_ref_offset=0`) 근거 번호는 세션 내내 같다

- [x] 시험: 가짜 모델로 처음부터 끝까지 만들면 모든 본문이 고른 장표이고 장수가 배정과 같다
- [x] 시험: 넘침·빠진 글·대응표에서 빠진 요구가 위치와 함께 점검에 나온다
- [x] 시험: 내려받은 파일이 템플릿 장표이고, 원본이 바뀌면(sha 다름) 기본 서식 + 안내다
- [x] 시험: 앞서 만든(`sheet` 없는) 세션은 지금 방식이다
- [x] 구현·통과·커밋

### Task 4: 공통·업무 구분, 대응표 항목, 화면

- 목차 항목에 `content_kind`(잎), `fill: "matrix"`(대응표)를 더한다. `validate_outline`이 보존하고, 잎의 값이 바뀌면 그 잎만 다시 쓴다.
- 대응표 항목은 맨 앞, 번호 「0」, 장 구분 쪽을 세지 않는다(`outline_labels`·`fixed_pages`·화면 `fixedPages`).
- 화면: 목차 표에 「공통 / 업무」 선택, 템플릿 이름 옆 「장표 n장」, 점검·표시 문구.

- [x] 서버·화면 시험(값 공유) → 구현 → 통과 → 커밋

### Task 5: 전체 확인

- [x] API 전체 시험, UI 시험
- [x] 실제 모델로 합성 제안요청서·기존 제안서에서 제안서를 만들어 그림으로 확인
- [x] 새 검토자의 브랜치 전체 검토 → 지적 수정

## 진행하며 정한 것

- Ruling: 공통·업무 제안은 모델이 아니라 설계 §4.6의 낱말 규칙으로 한다 — 목록이 이미 정해져 있고 작성자가 바꿀 수 있으며, 분석 단계의 모델 호출이 늘지 않는다 — 틀리면 작성자가 항목마다 한 번 고른다.
- Ruling: 장표는 한 번에 한 장씩 쓴다(처음엔 2장) — 실제 모델(solar-pro4)이 둘을 맡기면 한 장만 돌려주는 일이 잦았다 — 틀리면 호출 수만 늘어난다.
- Ruling: 공통·업무 값은 장표로 쓸 템플릿이 있을 때만 채운다 — 템플릿이 없는 기존 흐름의 값과 시험을 바꾸지 않는다 — 틀리면 템플릿 없는 제안서에는 구분이 보이지 않는다.
- Ruling: 템플릿 선택지 옆 장표 수는 본문으로 쓸 장표만 센다 — 표지·목차·장 구분은 서버가 쓴다 — 틀리면 숫자만 바꾸면 된다.
- Ruling: 「요구사항 대응표」는 워드로 낼 때 뺀다 — 워드에는 이미 대응표 점검이 있고 조견표 장표가 없다 — 틀리면 워드에 표 하나가 빠진다.
- Ruling: 저장 템플릿(`saved`)은 그것을 만든 문서의 원본을 sha로 확인해 읽는다 — 만든 템플릿에는 본문 장이 없다 — 틀리면 지금 방식으로 돌아간다.
- Ruling: 장표 수가 모자라면 대응표는 작은 요구 묶음을 한 표에 모은다 — 실제 모델 시험에서 요구 17개가 5장을 차지했다 — 틀리면 표 제목이 여러 구분을 함께 적는다.
- Ruling: 일정 막대 장표로는 자동으로 옮기지 않고, 회사 소개 장표는 제안사를 설명하는 항목에서만 고른다 — 실제 모델이 추진 배경에 연혁 장표를 골라 없는 연혁을 지어냈고, 빈 장이 모두 일정 장표로 바뀌었다 — 틀리면 고를 수 있는 장표가 줄어든다.
- Ruling: 안내 문구가 아닌 긴 예시 문장은 앞부분만 모델에 보이고, 15자가 넘는 예시를 옮기면 다시 쓰게 한다 — 실제 모델이 예시를 그대로 베꼈다 — 틀리면 템플릿 문장을 일부러 쓰려 할 때 작성자가 고쳐야 한다.
- Ruling: 실제 제안서를 템플릿으로 쓰면 널리 쓰는 낱말(구분·문제점·KPI 등)로만 된 이름표와 표 머리 글만 남기고 나머지 되풀이되는 글은 지운다 — 독립 검토에서 옛 사업 이름이 남았다 — 틀리면 남겨도 될 이름표가 비어 작성자가 채운다.
- Ruling: 안내용 양식의 예시 차트는 복제하지 않는다 — 예시 숫자가 사실처럼 보인다 — 틀리면 차트 자리가 빈다.
- Ruling: 조견표 장이 없는 템플릿은 목차와 같은 모양으로 요구사항 대응표를 만든다 — 빈 장이 남았다 — 틀리면 표 대신 목록으로 보인다.
- Ruling: 장표 정보 없이 기획된 앞 세션은 앞 방식으로 이어 쓴다 — 이어 쓰기가 오류로 멈췄다 — 틀리면 그 세션만 기본 디자인이다.
- Ruling: 한 장에서 템플릿과 같은 이름표가 6칸 이상이면 옮겨 쓴 것으로 보고 다시 쓴다 — 실제 모델이 예시 구조도를 통째로 옮겼다 — 틀리면 호출이 최대 두 번 늘고 점검 표시가 하나 붙는다.

## 미룬 것

- 본문이 약 220~270장을 넘으면 저장 상한(2MiB)에 걸린다. 장표 글이 두 번 저장되기 때문이다.
