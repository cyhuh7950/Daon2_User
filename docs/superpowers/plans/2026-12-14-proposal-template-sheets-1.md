# 제안서 템플릿 장표 1단계(읽기·채우기) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 모델 없이, 템플릿 PPTX의 모든 장표에서 칸을 읽고 글만 바꿔 채운 덱을 만든다.

**Architecture:** `pptx_sheets.py`가 원본 PPTX의 장마다 칸·묶음·표·그림 자리를 읽어 `Sheet`로 돌려준다. `pptx_sheet_fill.py`가 `clone_slide`로 복제한 장에 칸 번호별 글을 넣고, 남는 묶음·표 행·그림 자리를 정리한다. `pptx_sheet_deck.py`가 표지·목차·장 구분·대응표와 본문 장을 이어 덱을 만든다. 기존 렌더 경로(`render_deck`, 8유형)는 건드리지 않는다.

**Tech Stack:** Python, python-pptx, lxml, pytest

**Spec:** `docs/superpowers/specs/2026-12-14-proposal-template-sheets-design.md` (§6의 1·2번 = 이 계획. 3~5번은 채운 그림을 신산님이 본 뒤 다음 계획)

## Global Constraints

- 저장소가 공개다. 실제 템플릿·기존 제안서·고객 이름을 시험 자료나 코드에 넣지 않는다. 시험은 코드로 만든 합성 PPTX를 쓴다.
- 일반 PPT와 8유형 경로의 기존 시험을 고치지 않는다.
- 새 패키지 설치, DB 변경, 모델 호출 없음.
- 결과에 안내 문구(「…입력하세요」, 「OO」)·빈 카드·빈 표·그림 자리 테두리가 남으면 실패.
- 글은 칸을 넘지 않는다. 글자는 1pt까지만 줄이고, 그래도 넘치면 줄·문장을 통째로 빼서 돌려준다.

## Review Focus

- 본문 장이 하나뿐인 템플릿: 되풀이로 공통 틀을 찾을 수 없어도 위·아래 띠로 찾는다.
- 글 상자가 그룹 도형 안에 있는 템플릿: 칸을 잃거나 다른 칸에 넣지 않는다.
- 묶음에 항목을 하나도 주지 않은 경우: 묶음 전체와 그 소제목이 함께 사라진다.
- 칸 번호가 틀리거나 빠진 입력: 오류 없이 무시하고, 빠진 칸의 안내 문구는 남기지 않는다.
- 세로 병합·가로 병합 칸이 있는 표: 행을 지우거나 늘려 파일을 깨지 않는다(늘리지 않고 채우기만).

---

### Task 1: 장표와 칸 읽기

**Files:** Create `services/api/src/daon2_user_api/authoring/pptx_sheets.py`; Test `services/api/tests/test_pptx_sheets.py`, `services/api/tests/pptx_sheet_fixture.py`

**Interfaces (Produces):**
- `Cell(id: str, role: str, body: int, size_pt: float, limit: int, lines: int, bullets: bool, hint: str)` — `body`는 슬라이드 XML에서 `txBody` 요소의 문서 순서 번호(복제해도 같다). `role`은 `chapter_no, chapter_title, agency, proposer, page_no, section_title, requirement, key_message, headline, heading, text, fixed, picture`
- `Block(id, axis: "x"|"y", items: list[Item])`, `Item(shapes: list[int], cells: list[Cell], blocks: list[Block])` — `shapes`는 `spTree` 자식 순서 번호
- `SheetTable(id, shape: int, columns: list[str], limits: list[int], rows: int, max_rows: int, period: list[int])` — `period`는 일정 막대 열
- `PictureSlot(shapes: list[int])`
- `Sheet(index, kind: "cover"|"section"|"matrix"|"body", cells, blocks, tables, pictures, guide: bool)`
- `read_sheets(prs) -> list[Sheet]`

- [x] 합성 템플릿(표지, 장 구분, 공통 틀이 같은 본문 4장: 가로 카드 3개, 4층×4칸, 표+일정 막대, 그림 자리 2개)을 만드는 fixture 작성
- [x] 실패하는 시험: 공통 틀 역할, 카드 3묶음, 4층 안의 4칸 중첩 묶음, 일정 열, 그림 자리, 떨어진 소제목 두 개를 묶음으로 보지 않음, 본문 한 장짜리 템플릿, 안내용/실제 제안서 판정, 복제 뒤 칸 번호 일치
- [x] 구현: 같은 크기·같은 간격으로 줄지어 선 도형을 모으고, 축·개수·간격이 같은 줄끼리 한 묶음으로 합친다. 묶음 사이 빈 간격이 묶음 길이의 60%를 넘으면 묶음이 아니다
- [x] 시험 통과 확인, 커밋

### Task 2: 칸 채우기와 남는 칸 정리

**Files:** Create `services/api/src/daon2_user_api/authoring/pptx_sheet_fill.py`; Test `services/api/tests/test_pptx_sheet_fill.py`

**Interfaces:**
- Consumes: Task 1의 `Sheet`, `pptx_clone.clone_slide`, `pptx_fill._put_text`
- Produces: `fill_sheet(slide, sheet, values: Mapping[str, Any]) -> FillResult`; `FillResult(dropped: list[str], shrunk: list[str], overflow: list[str], blank_ratio: float)`. `values["cells"]: {칸 번호: str}`(줄바꿈 = 새 문단), `values["tables"]: {표 번호: {"columns": [...], "rows": [[...]], "bars": [[시작, 끝] | None]}}`

- [x] 실패하는 시험: 글만 바뀌고 서식 유지, 카드 3→2, 층 4→3, 층 안 칸 4→3, 표 행 줄이기·늘리기, 일정 막대 칠하기, 그림 자리와 소제목 제거 뒤 남은 묶음 늘리기(최대 1.6배, 그림은 비율 유지), 넘치는 글은 1pt 줄인 뒤 줄째 빼서 `dropped`로, 안내 문구가 남지 않음, 잘못된 칸 번호 무시, 병합 표
- [x] 구현, 시험 통과 확인, 커밋

### Task 3: 서버가 채우는 장표와 덱 만들기

**Files:** Create `services/api/src/daon2_user_api/authoring/pptx_sheet_deck.py`; Test `services/api/tests/test_pptx_sheet_deck.py`

**Interfaces:**
- Produces: `render_sheets(template: bytes, pages: list[dict], *, title, agency, proposer, closing_note="") -> SheetDeck(content: bytes, issues: list[dict])`. `pages[i]["kind"]`는 `cover, toc, section, matrix, body`; 본문은 `{"sheet", "chapter", "chapter_title", "section_title", "requirement", "values", "notes", "refs"}`

- [x] 실패하는 시험: 장수 = `pages` 수, 쪽 번호 「Ⅲ-2」 형식, 요구 번호가 없으면 알약 제거, 표지·장 구분 안내 문구 0건, 목차는 본문 장 틀만 남겨 만듦, 대응표 행 채우기, 원본 장이 남지 않음, 노트에 근거 번호
- [x] 구현, 시험 통과 확인, 커밋

### Task 4: 실제 템플릿 확인(저장소 밖)

- [x] 스크래치에서 실제 템플릿 10장을 긴 글·짧은 글·항목을 줄인 글로 채우고 LibreOffice로 그려 눈으로 확인한다. 넘침·빈 틀·안내 문구 0건
- [x] 나온 문제는 합성 시험으로 먼저 재현한 뒤 고친다
- [x] `tests/test_pptx_*.py`, `test_authored_pptx_export.py` 전체 통과
- [ ] 그림을 신산님께 보인다

## 진행하며 정한 것

- Ruling: 안내용 양식은 「장 절반 이상에 안내 문구가 있는가」로 가른다(설계서는 본문 칸 절반). 실제 템플릿은 예시 문장이 많아 칸 기준으로는 가르기 어렵다. 틀리면 원래 글이 칸 설명으로 모델에 가거나 빠진다.
- Ruling: 남은 묶음은 원래 간격으로 두지 않고 원래 폭·높이를 채우게 넓힌다. 빈 곳이 덜 생긴다. 틀리면 카드가 템플릿보다 넓어 보인다.
- Ruling: 서버가 채우는 제목·기관명 칸은 글자를 60%까지 줄인다. 모델에 다시 쓰게 할 수 없는 글이다. 본문 칸은 1pt 그대로다.
- Ruling: 표가 자리보다 높으면 긴 칸의 뒤쪽 줄, 그다음 마지막 행을 통째로 빼서 노트로 보낸다.
- Ruling: 한 문장이 칸보다 길면 자르지 않고 `overflow`로 알린다. 다음 계획에서 이 칸을 다시 쓰게 한다.
- 남긴 것: 그림 자리가 큰 장표(화면 시안)는 채운 뒤 29%가 비어 설계 §4.4대로 다음 계획의 장표 고르기에서 뺀다. 새 검토자의 전체 검토는 제안서 생성에 연결한 뒤 브랜치 끝에서 한다.
