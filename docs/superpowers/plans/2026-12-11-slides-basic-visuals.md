# 슬라이드 기본형 보강과 그림 사용 설정 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 이미지 모델 없이 그린 스튜디오 슬라이드·동영상이 아이콘·도식·숫자 그림·짧은 이름표로 뜻을 전하게 하고, 그림 모델 사용 여부와 그릴 모델을 사용자 설정에서 고르게 한다.

**Architecture:** 공유 디자인 엔진(`authoring/pptx_layouts.py`)에 새 그리기 블록 모듈 두 개(도식, 숫자 그림)와 아이콘 모듈을 붙여 `_BLOCKS`에 등록한다. 문서 작성 계획 형식(`slide_plan.VISUALS`, `slide_shape`)은 건드리지 않고, 스튜디오 계획·검증(`studio_slide_plan.py`)과 스튜디오 렌더 입구(`studio_slide_render.py`)에서만 새 배치·`icon`·`center`·`axes`·「설명은 노트로」를 쓴다. 그림 사용(`expression`)과 그림 모델은 `user_studio_image_preferences`에 저장하고, 생성 접수 때 서버가 요청 설정에 채운다.

**Tech Stack:** Python 3.12, python-pptx, Pillow(이미 사용), PostgreSQL(alembic SQL 이관), React(packages/ui, apps/web), node:test, pytest, sharp(개발용 아이콘 변환 스크립트에서만, 이미 node_modules에 있음).

**Spec:** `docs/superpowers/specs/2026-12-11-slides-basic-visuals-design.md`(상위: `docs/superpowers/specs/2026-12-10-slide-video-design-design.md`)

## Global Constraints

- Task 1~11 동안 문서 작성 PPT 결과는 그대로: `authoring/slide_plan.py`의 `VISUALS`·`SLIDE_PLAN_SCHEMA`·`slide_shape`·`_item`·`BUDGET_TEXT`는 바꾸지 않는다. `pptx_layouts.VISUALS`(slide_plan이 가져다 씀)도 바꾸지 않는다. 기존 시험 `tests/test_pptx_layouts.py`·`test_pptx_render.py`·`test_slide_plan.py`·`test_authoring_*`는 수정 없이 통과. 문서 작성 적용은 Task 12에서 한다(2026-12-11 범위 변경).
- 새 배치·아이콘·숫자 그림은 16:9, 4:3, A4 세로(7560259×10692079) 세 쪽 크기 모두에서 시험한다(문서 작성 템플릿이 A4 세로).
- 새 블록은 `_dry_run`에서 실제로 쓸 높이를 돌려주고, 높이 계산은 내림(`//`)으로 한다. 반올림이 쌓여 1 EMU만 넘어도 넘침으로 잡혀 장이 쪼개진다.
- 빈 장식 금지: 아이콘을 못 찾으면 빈 원을 남기지 않는다(번호 원으로 대신하거나 장식을 뺀다). 글 없는 상자·빈 칸이 화면에 남으면 안 된다.
- 표지·장 구분 틀 장 경로(`pptx_frames.py`, used "frame:cover"/"frame:section")는 건드리지 않는다.
- 파이썬으로 파일을 고쳐 쓸 때 줄바꿈을 바꾸지 않는다(바이트 모드). 전체 시험에서 원래 실패 6개(notification_dispatch, question_answering_postgres, recovery_postgres 2개, runtime_http document_readiness, runtime_process_lifecycle Next launcher)는 새 실패로 세지 않는다.
- 기존 14배치 모양 불변. 바뀌는 곳은 두 가지뿐: icon_rows·cards·steps 항목에 `icon`이 있을 때 아이콘, kpi 숫자가 조건에 맞을 때 숫자 그림.
- 원문에 없는 숫자를 그림으로 넣지 않는다. 막대·도넛·funnel 숫자는 `_check_numbers`를 통과한 값만. 계산값(배수·차이·비율)은 저장하지 않고 그릴 때 계산.
- 아이콘은 Lucide(ISC). 저장소에는 고른 150~250개와 LICENSE만. 맞는 아이콘이 없거나 이름이 목록에 없으면 번호 원.
- 장에는 헤드라인과 이름표만, 설명(`text`)은 발표자 노트로(스튜디오 렌더에서만). 예외: compare·table·text·agenda·cover·section·chart. 저장본(`studio.slides.v2`)은 바꾸지 않는다.
- 지시문 권장: 헤드라인 24자, 이름표 12자. 검증에서 자르는 한도는 지금 값 그대로.
- 새 데이터: 슬라이드 `center`(8자, cycle·hub), `axes`(matrix 필수, `[가로, 세로]` 각 12자). 항목 `icon`(선택). hierarchy 첫 항목=위 상자, before_after 첫 항목=전·둘째=후, funnel·pyramid 위층부터.
- 항목 수: cycle 3~6, funnel 3~5, pyramid 3~5, hierarchy 위 1 + 아래 2~5, hub 둘레 3~6, matrix 정확히 4, before_after 정확히 2.
- 설정 선택지 화면 이름 「기본형」/「기본형 + 그림」, 코드 값 `basic`/`editable`, 기본 `basic`. 설정 행이 없으면 `basic`.
- 창이 보낸 `settings.expression`은 거절하지 않고 무시한다(서버가 사용자 설정으로 덮어씀).
- 고른 그림 모델을 쓸 수 없으면 Workspace 기본 모델로 대신하지 않는다. 그림 없이 처리, 사유 「그림 모델 없음」, 실패 시 동작은 사용자 설정.
- 그림 지시문을 쓰는 글 모델은 기본 글 모델 그대로(바꾸지 않음).
- 화면: 본문 설명문 금지, 설명은 ⓘ(InfoTip). 새 시스템 패키지 금지.
- 성능: 10장 화면 그림 변환 시간이 지금의 2배 이하(로컬은 비율, ysna 실제 시간은 배포 뒤).
- DB 이관 번호 0096. 1~3단계 한 번에 배포.

## Review Focus

1. 아이콘 이름이 목록에 없거나 대소문자·공백이 다른 값(`"Users "`, `"사람"`)이 오면 번호 원으로 그리고 렌더가 실패하지 않아야 한다 → Task 2 `test_unknown_icon_falls_back_to_number_circle`.
2. kpi 값 「120가구」「340명」처럼 단위가 다르거나 한쪽이 0이면 배수를 표시하지 않고 막대만 또는 카드로 → Task 4 `test_ratio_label_none_for_unit_mismatch_or_zero`.
3. matrix에 `axes`가 없거나 항목이 3개면 grid(또는 cards)로 바꿔 빈 축 없이 그린다 → Task 5 `test_matrix_without_axes_becomes_grid`.
4. 새 배치에 글이 많아 영역을 넘치면 `_draw`가 False를 돌려 넘침 목록에 들어가야 한다(조용히 잘린 채 성공 아님) → Task 3 `test_diagram_overflow_reported`.
5. 사용자가 그림 모델로 고른 연결이 지워진 뒤 생성하면 409가 아니라 그림 없는 결과 + 「그림 모델 없음」 → Task 9 `test_chosen_image_model_missing_marks_missing`.

---

## File Structure

| 파일 | 책임 |
|---|---|
| `scripts/dev/build-lucide-icons.mjs` (새) | 내려받은 lucide-static SVG에서 목록의 아이콘만 흰색 512px PNG(투명 배경)로 변환해 `third_party/lucide/png/`에 쓴다. 개발 때만 실행 |
| `services/api/third_party/lucide/` (새) | `LICENSE`, `png/<name>.png`, `catalog.json`(`{name: [한국어 낱말…]}`) |
| `services/api/src/daon2_user_api/authoring/icons.py` (새) | 목록 읽기, 이름 확인, 색 입힌 PNG 만들기, 지시문용 목록 글 |
| `services/api/src/daon2_user_api/authoring/pptx_diagrams.py` (새) | 도식 7종 그리기 블록 |
| `services/api/src/daon2_user_api/authoring/pptx_figures.py` (새) | kpi 숫자 그림 판정·계산값·막대·도넛 그리기 |
| `authoring/pptx_layouts.py` | `_items`에 icon 통과, 아이콘 원 그리기, `_BLOCKS`·`REVEAL_VISUALS` 등록, kpi가 숫자 그림 호출 |
| `studio_slide_plan.py` | 스튜디오 배치 목록·지시문·icon/center/axes 받기·항목 수 검사·funnel 숫자 검사 |
| `studio_slide_render.py` | 「설명은 노트로」 사본 만들기 |
| `migrations/versions/0096_studio_image_expression.{py,sql,_downgrade.sql}` (새) | 열 3개 |
| `studio_image_settings.py`, `runtime.py`(설정 API), `packages/contracts/openapi/v1/openapi.json` | 설정 저장·조회, 그림 모델 후보 |
| `studio_image_generation.py`, `studio_illustrations.py`, `studio_generators.py`, `studio_v2_routes.py` | 고른 모델로 그리기, 접수 때 설정 채우기 |
| `apps/web/components/studio-image-preferences.jsx`, `apps/web/lib/studio-image-preference-api.js` | 설정 화면 |
| `packages/ui/src/studio-dialogs.jsx`, `studio-v2-api.js`, `studio-messages.ko.js` | 만들기 창 정리 |

---

### Task 1: 아이콘 자산과 아이콘 모듈

**Files:**
- Create: `scripts/dev/build-lucide-icons.mjs`, `services/api/third_party/lucide/LICENSE`, `services/api/third_party/lucide/catalog.json`, `services/api/third_party/lucide/png/*.png`
- Create: `services/api/src/daon2_user_api/authoring/icons.py`
- Test: `services/api/tests/test_authoring_icons.py`

**Interfaces:**
- Produces:
  - `icons.normalize(name: object) -> str | None` — 소문자·앞뒤 공백 제거 후 목록에 있으면 이름, 아니면 None
  - `icons.icon_png(name: str, color: str, px: int = 256) -> bytes | None` — 흰색 원본의 알파를 쓰고 RGB를 `color`(6자리 hex)로 채운 PNG. 없는 이름이면 None. `functools.lru_cache`
  - `icons.prompt_catalog() -> str` — `"users(이웃·사람·주민), wallet(돈·비용·절약), …"` 한 줄
  - `icons.ICON_NAMES: tuple[str, ...]`

- [ ] **Step 1: 목록과 자산 만들기**
  - 아이콘 고르기: 공공·지역·교육·복지·업무·돈·시간·자연·건강·안전·소통·데이터 분야에서 150~250개. `catalog.json`은 `{"users": ["이웃", "사람", "주민", "회원"], …}` 형식, 낱말 2~5개.
  - 샘플에 쓴 9개(users, graduation-cap, wallet, sprout, droplets, wheat, hand-heart, recycle, trending-up)는 반드시 포함.
  - `build-lucide-icons.mjs <lucide-static icons 폴더>`: catalog 이름마다 SVG를 읽어 `currentColor`→`#FFFFFF`, `stroke-width`→`1.75`, sharp로 512px PNG. 원본 폴더는 스크래치(`icons-dl/package/icons`)에 이미 있음.
  - `LICENSE`는 lucide-static 패키지의 LICENSE 그대로.

- [ ] **Step 2: 실패하는 시험 쓰기**

```python
def test_catalog_and_pngs_match():
    assert 150 <= len(icons.ICON_NAMES) <= 250
    for name in icons.ICON_NAMES:
        assert (ICON_DIR / "png" / f"{name}.png").is_file()

def test_normalize():
    assert icons.normalize(" Users ") == "users"
    assert icons.normalize("사람") is None and icons.normalize(None) is None and icons.normalize("") is None

def test_icon_png_recolors():
    png = icons.icon_png("users", "3B6FD8", px=64)
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    opaque = [p for p in image.getdata() if p[3] > 200]
    assert opaque and all(p[:3] == (0x3B, 0x6F, 0xD8) for p in opaque)
    assert icons.icon_png("no-such-icon", "FFFFFF") is None

def test_prompt_catalog_lists_every_icon():
    text = icons.prompt_catalog()
    assert all(f"{name}(" in text for name in icons.ICON_NAMES)
```

- [ ] **Step 3: 실패 확인** — Run: `cd services/api && .venv/Scripts/python -m pytest tests/test_authoring_icons.py -q` Expected: FAIL(`ModuleNotFoundError: icons`)
- [ ] **Step 4: `icons.py` 구현.** 경로는 `Path(__file__).resolve().parents[3] / "third_party" / "lucide"`. Docker 이미지에 이 폴더가 들어가는지 `services/api/Dockerfile`의 COPY를 확인하고, 빠져 있으면 COPY 한 줄을 더한다(officecli와 같은 방식).
- [ ] **Step 5: 통과 확인** — 같은 명령, Expected: 4 passed
- [ ] **Step 6: Commit** — `feat(slides): Lucide 아이콘 목록과 아이콘 모듈`

---

### Task 2: 엔진 — 항목 아이콘

**Files:**
- Modify: `authoring/pptx_layouts.py` (`_items` 358행, `_circle_rows` 528행, `_cards` 505행, `_flow_rows` 556행)
- Test: `services/api/tests/test_pptx_icons.py`

**Interfaces:**
- Consumes: `icons.normalize`, `icons.icon_png`
- Produces: `_items(spec)` 결과 항목에 `"icon": str | None` 키. `_icon_disc(ctx, x, y, d, name, fill) -> bool`(그렸으면 True; 이름이 없으면 그리지 않고 False → 호출부가 `_circle` 번호 원)

- [ ] **Step 1: 실패하는 시험**

```python
def _render(spec):  # 기존 test_pptx_layouts의 렌더 도우미와 같은 방식(빈 WIDE 덱 + draw)
    ...

def test_icon_rows_draw_icon_pictures():
    slide = _render({"visual": "icon_rows", "headline": "세 가지", "items": [
        {"title": "이웃", "text": "", "value": "", "icon": "users"},
        {"title": "배움", "text": "", "value": "", "icon": "graduation-cap"},
        {"title": "절약", "text": "", "value": "", "icon": "wallet"}]})
    assert sum(1 for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE) == 3

def test_unknown_icon_falls_back_to_number_circle():
    slide = _render({"visual": "icon_rows", "headline": "세 가지", "items": [
        {"title": "a", "text": "", "value": "", "icon": "Users "},
        {"title": "b", "text": "", "value": "", "icon": "사람"},
        {"title": "c", "text": "", "value": "", "icon": None}]})
    pictures = [s for s in slide.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
    numbers = [s for s in slide.shapes if s.has_text_frame and s.text_frame.text in {"2", "3"}]
    assert len(pictures) == 1 and len(numbers) == 2

def test_items_without_icon_render_exactly_as_before():
    # icon 키가 없는 사양은 도형 수·위치가 바뀌지 않는다(문서 작성 보호)
    spec = {"visual": "cards", "headline": "h", "items": [{"title": "t", "text": "x", "value": ""}] * 3}
    assert _shape_boxes(_render(spec)) == _shape_boxes(_render_baseline(spec))  # baseline = git main 엔진 결과를 시험 자료로 저장
```

  `_render_baseline`은 이 작업 시작 전에 icon_rows·cards·steps 각 1장의 도형 상자 목록을 `tests/fixtures/pptx_layout_baseline.json`으로 저장해 두고 비교한다.

- [ ] **Step 2: 실패 확인** — Run: `.venv/Scripts/python -m pytest tests/test_pptx_icons.py -q` Expected: FAIL(그림 0개)
- [ ] **Step 3: 구현.** 아이콘은 채운 원(`accent1`, cards는 accent 순환 accent1·accent3·accent5) 위 흰 아이콘 그림(원 지름의 55%). icon_rows·cards는 원 지름을 `ctx.circle`의 1.6배까지 키워도 되지만 `_dry_run` 높이 계산에 포함. steps는 번호 원 자리에 아이콘 원, 번호는 원 오른쪽 위 작은 원(지름 40%)으로. reveal 숨김 대상이 되도록 `_tag` 경유.
- [ ] **Step 4: 통과 확인** — `pytest tests/test_pptx_icons.py tests/test_pptx_layouts.py tests/test_pptx_render.py -q` Expected: all passed
- [ ] **Step 5: Commit** — `feat(slides): 항목 아이콘(icon_rows·cards·steps)`

---

### Task 3: 엔진 — 도식 7종

**Files:**
- Create: `authoring/pptx_diagrams.py`
- Modify: `authoring/pptx_layouts.py` (`_BLOCKS` 889행, `REVEAL_VISUALS` 896행)
- Test: `services/api/tests/test_pptx_diagrams.py`

**Interfaces:**
- Consumes: `pptx_layouts` 내부 도우미(`_Ctx`, `_items`, `_text`, `_box`, `_icon_disc`, `_circle`, `GAP`, `PAD`)와 Task 2의 icon
- Produces:
  - `pptx_diagrams.DIAGRAM_VISUALS = ("cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after")`
  - `pptx_diagrams.BLOCKS: dict[str, Callable[[_Ctx, dict, int, int, int, int], int]]` — `_BLOCKS`와 같은 서명(필요 높이 반환)
  - `pptx_layouts.REVEAL_VISUALS`에 7종 추가(`pptx_layouts.VISUALS`는 그대로)

순환 참조를 피하려고 `pptx_diagrams`는 `pptx_layouts`를 함수 안에서 가져오거나, `pptx_layouts` 끝에서 `_BLOCKS.update(pptx_diagrams.BLOCKS)`를 한다(구현자 선택).

모양(샘플 `docs/superpowers/specs/assets/2026-12-11-basic-visuals-sample.png` 오른쪽 3·4번이 기준):
- cycle: 원 둘레에 항목 수만큼 아이콘 원(아이콘 없으면 번호), 마디 사이 진행 방향 삼각형, 가운데 `center`(없으면 비움), 이름표는 마디 바깥쪽.
- funnel: 위가 넓은 사다리꼴 층(`MSO_SHAPE.TRAPEZOID` 180° 회전), 층 안 `value`, 오른쪽 이름표. 색은 lt2→accent1 단계.
- pyramid: 아래가 넓은 층, 층 안 이름표.
- hierarchy: 위 상자 1개, 아래 상자 n개, 꺾인 연결선.
- hub: 가운데 큰 원에 `center`, 둘레 아이콘 원 + 이름표, 잇는 선.
- matrix: 2×2 칸, 왼쪽 세로축 이름·아래 가로축 이름(`axes`).
- before_after: 왼쪽 전(옅은 채움), 오른쪽 후(accent 채움), 가운데 화살표.

- [ ] **Step 1: 실패하는 시험**

```python
@pytest.mark.parametrize("visual,count", [("cycle", 5), ("funnel", 3), ("pyramid", 4), ("hierarchy", 4),
                                          ("hub", 5), ("matrix", 4), ("before_after", 2)])
def test_diagram_draws_every_label(visual, count):
    spec = {"visual": visual, "headline": "제목", "center": "1년", "axes": ["비용", "효과"],
            "items": [{"title": f"항목{i}", "text": "", "value": str(100 * (count - i)), "icon": "users"} for i in range(count)]}
    slide, fits = _render(spec)
    text = " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)
    assert fits and all(f"항목{i}" in text for i in range(count))

def test_cycle_and_hub_show_center():
    ...  # "1년"이 글 상자에 있다

def test_matrix_shows_axes():
    ...  # "비용", "효과"가 있다

def test_reveal_hides_later_nodes():
    slide, _ = _render(cycle_spec_5, reveal=2)
    text = ...
    assert "항목0" in text and "항목1" in text and "항목2" not in text

def test_diagram_overflow_reported():
    spec = {"visual": "hierarchy", "headline": "h", "items": [{"title": "가" * 60, "text": "", "value": ""}] * 6}
    _, fits = _render(spec)
    assert fits is False
```

- [ ] **Step 2: 실패 확인** — `pytest tests/test_pptx_diagrams.py -q` Expected: FAIL(`ModuleNotFoundError`)
- [ ] **Step 3: 7종 구현** — 모두 반환값은 실제로 쓴 높이(넘침 판정에 쓰임). 글자 크기는 `ctx.body`·`ctx.label_pt`를 따른다. 항목마다 `ctx.part = index`로 reveal 단위를 표시.
- [ ] **Step 4: 통과 확인** — `pytest tests/test_pptx_diagrams.py tests/test_pptx_layouts.py tests/test_pptx_checks.py -q` Expected: all passed
- [ ] **Step 5: Commit** — `feat(slides): 도식 7종(순환·깔때기·피라미드·계층도·허브·2×2·전후)`

---

### Task 4: 엔진 — kpi 숫자 그림

**Files:**
- Create: `authoring/pptx_figures.py`
- Modify: `authoring/pptx_layouts.py` (`_kpi` 657행 앞에서 분기)
- Test: `services/api/tests/test_pptx_figures.py`

**Interfaces:**
- Produces:
  - `parse_value(text: str) -> tuple[float, str] | None` — `"120가구"`→`(120.0, "가구")`, `"87%"`→`(87.0, "%")`, `"1,200명"`→`(1200.0, "명")`, 숫자 없으면 None
  - `figure_kind(items: list[dict]) -> Literal["donut", "bars"] | None`
  - `ratio_label(first: tuple[float, str], last: tuple[float, str]) -> str | None` — 같은 단위·0 아님: `%`는 차이 `"+12%p"`, 그 밖은 배수 `"×2.8"`(소수 첫째 자리, 1.0 미만이면 None 대신 `"×0.5"`); 단위 다르거나 first 0이면 None
  - `draw_figure(ctx, items, kind, x, y, w, h) -> int`

판정 규칙(설계 3.2):
- donut: % 값이 정확히 1개이고 0~100. 다른 항목은 옆에 기존 숫자 카드로.
- bars: 2개 이상, 모두 같은 단위, 모든 항목 title에 시점 낱말 — 정규식 `(19|20)\d{2}|\d{1,2}월|분기|상반기|하반기|전|후|이전|이후|도입 ?(전|후)|첫해|올해|작년|지난해`.
- 그 밖: None(기존 카드).

- [ ] **Step 1: 실패하는 시험**

```python
def test_parse_value():
    assert parse_value("120가구") == (120.0, "가구") and parse_value("87%") == (87.0, "%")
    assert parse_value("1,200명") == (1200.0, "명") and parse_value("많음") is None

def test_figure_kind():
    bars = [{"title": "2024년 참여 가구", "value": "120가구"}, {"title": "2026년 참여 가구", "value": "340가구"}]
    assert figure_kind(bars) == "bars"
    assert figure_kind([{"title": "만족도", "value": "87%"}]) == "donut"
    assert figure_kind([{"title": "참여", "value": "120가구"}, {"title": "예산", "value": "3억원"}]) is None

def test_ratio_label():
    assert ratio_label((120, "가구"), (340, "가구")) == "×2.8"
    assert ratio_label((75, "%"), (87, "%")) == "+12%p"

def test_ratio_label_none_for_unit_mismatch_or_zero():
    assert ratio_label((120, "가구"), (340, "명")) is None
    assert ratio_label((0, "가구"), (340, "가구")) is None

def test_kpi_sample_slide_draws_bars_and_donut():
    # tests/fixtures/slides_basic_visuals_sample.json 1번 장(kpi: 120가구·340가구·87%)
    slide, fits = _render(sample["slides"][0])
    assert fits and "×2.8" in _all_text(slide) and _has_chart_or_donut(slide)
```

  1번 장은 시점 항목 2개 + % 1개다. 규칙: 시점 항목 2개 이상이면 막대, 남은 % 1개는 도넛으로 막대 옆에 놓는다(샘플과 같음).

- [ ] **Step 2: 실패 확인** — `pytest tests/test_pptx_figures.py -q` Expected: FAIL
- [ ] **Step 3: 구현.** 막대는 `MSO_SHAPE.RECTANGLE` 도형(높이 = 값/최댓값), 처음 막대 lt2 계열·마지막 accent1, 위에 값, 아래에 시점 이름표, 처음→끝 화살표와 배수 표식(accent3 둥근 상자). 도넛은 python-pptx `XL_CHART_TYPE.DOUGHNUT` 차트(숫자 편집 가능), 가운데 값·이름표 글 상자. 차트가 LibreOffice 변환에서 안 보이면 `MSO_SHAPE.BLOCK_ARC` 두 개로 바꾼다(변환 결과 PNG로 확인).
- [ ] **Step 4: 통과 확인** — `pytest tests/test_pptx_figures.py tests/test_pptx_layouts.py -q` Expected: all passed
- [ ] **Step 5: Commit** — `feat(slides): kpi 숫자 그림(막대·배수·도넛)`

---

### Task 5: 스튜디오 계획 — 지시문과 검증

**Files:**
- Modify: `studio_slide_plan.py`
- Test: `services/api/tests/test_studio_slide_plan.py`(기존 파일에 추가)

**Interfaces:**
- Consumes: `pptx_diagrams.DIAGRAM_VISUALS`, `icons.normalize`, `icons.prompt_catalog`
- Produces:
  - `STUDIO_VISUALS`에 7종 추가(요구사항 제외는 그대로)
  - `DIAGRAM_ITEMS: dict[str, tuple[int, int]] = {"cycle": (3, 6), "funnel": (3, 5), "pyramid": (3, 5), "hierarchy": (3, 6), "hub": (3, 6), "matrix": (4, 4), "before_after": (2, 2)}`
  - 저장 슬라이드: 항목에 `icon`(str|None), 슬라이드에 `center`(cycle·hub일 때만, 8자), `axes`(matrix일 때만, 2개×12자)

- [ ] **Step 1: 실패하는 시험**

```python
def test_prompt_lists_new_visuals_and_icons():
    text = plan_prompt("6장")
    assert all(v in text for v in ("cycle", "funnel", "pyramid", "hierarchy", "hub", "matrix", "before_after"))
    assert "users(" in text and "24자" in text and "12자" in text

def test_validate_keeps_icon_center_axes():
    body, _, _ = validate_v2(_data([_cover(), {"visual": "cycle", "center": "1년", "items": [
        {"title": "씨앗", "text": "", "value": None, "icon": "sprout"}, ...]}]), pack)
    slide = body["slides"][1]
    assert slide["center"] == "1년" and slide["items"][0]["icon"] == "sprout"

def test_unknown_icon_saved_as_none(): ...  # icon "사람" → None

def test_matrix_without_axes_becomes_grid(): ...  # axes 없음 → visual "grid", axes 키 없음

def test_hub_without_center_becomes_cards(): ...  # hub인데 center 없음 → "cards"

def test_diagram_item_count_out_of_range_becomes_cards(): ...  # cycle 항목 2개 → "steps"; before_after 3개 → "compare"; 그 밖 → "cards"

def test_funnel_value_not_in_source_is_removed(): ...  # 원문에 없는 "999" → value None, UNVERIFIED_CLAIM 경고

def test_old_body_without_new_keys_still_valid(): ...  # 기존 고정 자료(test_studio_slides_v2_compat) 그대로 통과
```

- [ ] **Step 2: 실패 확인** — `pytest tests/test_studio_slide_plan.py -q` Expected: 새 시험 FAIL
- [ ] **Step 3: 구현**
  - `plan_prompt`: 2)의 배치 목록에 7종, 고르는 규칙 「다시 처음으로 돌아오는 흐름은 cycle, 수가 줄어드는 단계는 funnel, 층이 있는 기반은 pyramid, 위아래 조직·분류는 hierarchy(첫 항목이 위), 가운데 하나와 둘레는 hub(center 필수), 두 기준 네 칸은 matrix(axes 필수), 바뀌기 전·후는 before_after(첫 항목이 전)」. 항목마다 아이콘 목록에서 `icon` 하나(없으면 null). 헤드라인 24자·이름표 12자 권장, 설명은 notes로 가니 한 문장.
  - 스튜디오 전용 요청 스키마: `P.SLIDE_PLAN_SCHEMA`를 복사해 visual enum을 `STUDIO_VISUALS`로, 항목에 `icon`, 슬라이드에 `center`·`axes`(선택). `P.SLIDE_PLAN_SCHEMA` 자체는 바꾸지 않는다. 스키마를 넘기는 곳(`studio_generators`의 슬라이드 요청)이 새 스키마를 쓰게 한다.
  - `validate_v2`: `P._shaped`가 버리는 `icon`·`center`·`axes`를 원본 `raw` 슬라이드에서 같은 순번으로 읽어 붙인다(`_shaped`는 표지 표 분리 때 한 장이 두 장이 되므로 번호(number)로 원본을 찾는다). 항목 수가 범위를 벗어나면 규칙대로 바꾼다. `_check_numbers`의 kpi 값 검사를 funnel 값에도 적용.
- [ ] **Step 4: 통과 확인** — `pytest tests/test_studio_slide_plan.py tests/test_studio_slides_v2_generator.py tests/test_studio_slides_v2_compat.py tests/test_slide_plan.py -q` Expected: all passed
- [ ] **Step 5: Commit** — `feat(studio): 슬라이드 계획에 도식·아이콘·center·axes`

---

### Task 6: 스튜디오 렌더 — 설명은 노트로

**Files:**
- Modify: `studio_slide_render.py`
- Test: `services/api/tests/test_studio_slide_render.py`

**Interfaces:**
- Produces: `labels_only(slides: Sequence[Mapping]) -> list[dict]` — 사본에서 `LABEL_ONLY_VISUALS`의 항목 `text`를 비우고, 비운 설명을 항목 순서대로 `"· {title}: {text}"` 줄로 `notes` 끝에 붙인다(기존 notes가 있으면 빈 줄 뒤). `LABEL_ONLY_VISUALS = {"cards", "icon_rows", "steps", "timeline", "grid", "kpi", *DIAGRAM_VISUALS}`. `deck_pptx`가 `with_illustrations` 전에 호출. 동영상 장면도 `deck_pptx`를 쓰므로 따로 고치지 않는다.

- [ ] **Step 1: 실패하는 시험**

```python
def test_deck_moves_item_text_to_notes():
    body = json.loads(FIXTURE.read_text(encoding="utf-8"))  # slides_basic_visuals_sample.json
    pptx, _ = deck_pptx(body)
    prs = Presentation(io.BytesIO(pptx))
    slide = prs.slides[1]  # icon_rows
    shown = " ".join(s.text_frame.text for s in slide.shapes if s.has_text_frame)
    notes = slide.notes_slide.notes_text_frame.text
    assert "함께 물을 주고" not in shown and "함께 물을 주고" in notes

def test_compare_keeps_text_on_slide(): ...
def test_labels_only_does_not_mutate_input(): ...
```

- [ ] **Step 2: 실패 확인** — `pytest tests/test_studio_slide_render.py -q` Expected: FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `pytest tests/test_studio_slide_render.py tests/test_studio_video*.py -q` Expected: all passed
- [ ] **Step 5: Commit** — `feat(studio): 장에는 이름표, 설명은 발표자 노트로`

---

### Task 7: 견본 덱 비교와 시간 비율

**Files:**
- Create: `scripts/dev/render_basic_visuals_sample.py`
- Modify: `services/api/tests/fixtures/slides_basic_visuals_sample.json`(아이콘·center를 채운 「목표 사양」 판을 `slides_basic_visuals_target.json`으로 새로 둠)

- [ ] **Step 1:** `slides_basic_visuals_target.json` 작성 — 샘플 원문 4장을 새 형식으로: 1번 kpi(그대로), 2번 icon_rows(icon users·graduation-cap·wallet), 3번 cycle(center "1년", 아이콘 sprout·droplets·wheat·hand-heart·recycle), 4번 funnel(500·200·150).
- [ ] **Step 2:** 스크립트: 사양 → `deck_pptx` → LibreOffice(`soffice.com --headless`, `impress_png_Export` 1600×900)로 장별 PNG → 지금 엔진 결과(`git stash` 금지: 기준 PNG는 `docs/superpowers/specs/assets/2026-12-11-basic-visuals-sample.png` 왼쪽을 쓴다)와 나란히 붙인 비교 그림을 스크래치에 쓴다. 같은 덱 10장(4장 반복+표지)의 변환 시간을 main 엔진 대비 비율로 출력.
- [ ] **Step 3:** 실행하고 비교 그림을 눈으로 확인. 샘플보다 눈에 띄게 못한 장이 있으면 Task 2~4의 그리기를 고치고 해당 시험을 다시 돌린다. 시간 비율 ≤ 2.0 확인. Expected: 비교 그림 4장, `ratio <= 2.0`
- [ ] **Step 4: Commit** — `chore(slides): 기본형 보강 견본 비교 스크립트`

---

### Task 8: 설정 저장 — 0096·API

**Files:**
- Create: `services/api/migrations/versions/0096_studio_image_expression.py`, `.sql`, `_downgrade.sql`
- Modify: `studio_image_settings.py`, `runtime.py`(1698행 `StudioImagePreferenceBody`, 6520~6542행), `packages/contracts/openapi/v1/openapi.json`
- Test: `services/api/tests/test_studio_image_settings.py`, 이관 시험(기존 이관 시험 방식을 따름)

**Interfaces:**
- Produces:
  - SQL: `ALTER TABLE user_studio_image_preferences ADD COLUMN expression text NOT NULL DEFAULT 'basic' CHECK (expression IN ('basic','editable')), ADD COLUMN image_connection_id text, ADD COLUMN image_model_id text, ADD CONSTRAINT …_image_model_pair CHECK ((image_connection_id IS NULL) = (image_model_id IS NULL))`
  - `UserImagePreference`·`ImageSettings`에 `expression: str`, `image_connection_id: str | None`, `image_model_id: str | None`(기본 `"basic"`, None, None)
  - `put_user(..., expression, image_connection_id, image_model_id)`
  - GET `/api/v1/preferences/studio-image` 응답 `data`에 `expression`, `image_model: {connection_id, model_id} | null`, `image_models: [{connection_id, model_id, label}]`(label = `"{display_name} · {model_id}"`). 후보는 `workspace_model_defaults`의 `_snapshot` 조건(활성·검증·허용·개인 자격증명)과 같은 조건에 `'image_generation' = ANY(m.effective_capabilities)`를 더한 조회
  - PUT 본문: 기존 3개 + `expression: Literal["basic","editable"]`, `image_model: {connection_id: str, model_id: str} | None`. 후보에 없는 모델이면 400 `STUDIO_IMAGE_MODEL_INVALID`
  - 기존 PUT 본문(새 키 없음)은 422가 아니라 기존 값 유지로 받는다(새 키는 선택)

- [ ] **Step 1: 실패하는 시험** — `test_user_without_row_is_basic`, `test_put_and_get_expression_and_model`, `test_put_rejects_model_not_in_candidates`, `test_put_without_new_keys_keeps_previous_expression`, `test_candidates_only_image_generation_models`, 이관 up/down 시험
- [ ] **Step 2: 실패 확인** — `pytest tests/test_studio_image_settings.py -q` Expected: FAIL
- [ ] **Step 3: 구현**(참조 저장소 `ReferenceStudioImageSettingsStore`도 같이)
- [ ] **Step 4: 통과 확인** — `pytest tests/test_studio_image_settings.py tests/test_studio_v2_illustration_routes.py -q` + `node --test scripts/tests/openapi*.test.mjs`(있으면) Expected: all passed
- [ ] **Step 5: Commit** — `feat(studio): 그림 사용·그림 모델 사용자 설정(0096)`

---

### Task 9: 생성 경로 — 설정 채우기와 고른 모델로 그리기

**Files:**
- Modify: `studio_v2_routes.py`(170~195행, 233·317행), `studio_generators.py`(84~125행), `studio_illustrations.py`(204행 `draw_with_service`), `studio_image_generation.py`(`available`·`client`)
- Test: `services/api/tests/test_studio_v2_illustration_routes.py`, `test_studio_image_generation.py`, `test_studio_v2_generation.py`

**Interfaces:**
- Consumes: Task 8의 `effective(...)` 결과(`expression`, `image_connection_id`, `image_model_id`)
- Produces:
  - `StudioImageService.available(context, *, connection_id=None, model_id=None)`, `.client(context, *, connection_id=None, model_id=None)` — 둘 다 주면 `resolver.resolve(..., connection_id=, model_id=)`; 해석 실패는 `ImageUnavailable("IMAGE_MODEL_UNAVAILABLE")`(대체 모델 없음)
  - 접수(create·regenerate): `settings = {**body.settings, "expression": prefs.expression}`. 슬라이드에서 만드는 동영상(`from_slides_output_id`)은 지금처럼 그림을 다시 그리지 않는다
  - `_require_image_model` 제거: 그림 모델이 없어도 접수하고, 생성에서 실패 정책으로 처리
  - `/types`의 `illustration`에 `expression`(사용자 설정) 추가
  - `IllustrationPlan`에 `model: tuple[str, str] | None`, `draw_with_service(..., model=plan.model)`
  - 그림 없음 경고 사유 코드 `IMAGE_MODEL_UNAVAILABLE` → 화면 문구 「그림 모델 없음」(기존 경고 문구 표에 없으면 추가)

- [ ] **Step 1: 실패하는 시험**

```python
def test_create_uses_user_expression_not_request(...):
    # 사용자 설정 basic, 요청 settings.expression="editable" → 저장된 작업 settings.expression == "basic", 202
def test_create_with_editable_pref_fills_editable(...): ...
def test_chosen_image_model_missing_marks_missing(...):
    # 설정 editable + 지워진 연결 → 409 아님(202), 결과 경고에 IMAGE_MODEL_UNAVAILABLE, 그림 0장, on_failure=skip이면 완료
def test_client_uses_chosen_model(...):  # resolver가 connection_id·model_id로 불렸는지
def test_types_illustration_reports_expression(...): ...
```

- [ ] **Step 2: 실패 확인** — `pytest tests/test_studio_v2_illustration_routes.py tests/test_studio_image_generation.py -q` Expected: FAIL
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `pytest tests/test_studio_v2_*.py tests/test_studio_image_*.py -q` Expected: all passed
- [ ] **Step 5: Commit** — `feat(studio): 생성 때 사용자 그림 설정과 고른 그림 모델 사용`

---

### Task 10: 화면 — 설정 창과 만들기 창

**Files:**
- Modify: `apps/web/components/studio-image-preferences.jsx`, `apps/web/lib/studio-image-preference-api.js`, `packages/ui/src/studio-dialogs.jsx`(89~160행), `packages/ui/src/studio-v2-api.js`(93행 `validIllustration`), `packages/ui/src/studio-messages.ko.js`
- Test: `scripts/tests/screen-settings-web.test.mjs`, `scripts/tests/studio-v2-api.test.mjs`, `scripts/tests/studio-illustration-notice.test.mjs`(또는 만들기 창 시험이 있는 파일)

**Interfaces:**
- Consumes: Task 8 API, Task 9의 `illustration.expression`

설정 창(「그림」 묶음 맨 위, 설계 4절 그림대로):
- 「표현」 select: 기본형 / 기본형 + 그림, ⓘ「기본형 + 그림은 그림 모델 호출 비용이 듭니다」
- 「그림 모델」 select: `image_models` 목록, 「기본형 + 그림」일 때만 활성, 빈 값 = 「Workspace 기본 모델」. 목록이 비면 「기본형 + 그림」 비활성 + 상태 말 「그림 모델 없음」 + ⓘ「LLM 설정에서 이미지 생성 모델을 연결해야 합니다」
- 바꾸면 바로 저장(기존 항목과 같은 방식)

만들기 창:
- 「표현 방식」 fieldset 삭제, `expression` state 삭제, 보내는 settings에 `expression`을 넣지 않음
- `illustration.available && illustration.expression === "editable"`일 때만 화풍·그림 넣을 장·견적 표시
- `validIllustration`의 정확한 키 목록에 `expression` 추가
- 쓰지 않게 된 `studio.dialog.expression*` 문구 삭제

- [ ] **Step 1: 실패하는 시험** — 설정 창: 「표현」·「그림 모델」 선택과 저장 본문, 목록 빈 경우 비활성. 만들기 창: 표현 방식 라디오 없음, expression=editable일 때만 화풍 보임, 보낸 settings에 expression 없음. API 검증: expression 없는 illustration은 무효
- [ ] **Step 2: 실패 확인** — `node --test scripts/tests/screen-settings-web.test.mjs scripts/tests/studio-v2-api.test.mjs` Expected: FAIL
- [ ] **Step 3: 구현** — 작업 폴더의 node_modules가 main을 보는 문제(메모: 작업 폴더 Node 시험이 main을 봄)가 있으면 `@daon2-user/*` 연결을 이 작업 폴더로 바꿔 시험한다
- [ ] **Step 4: 통과 확인** — `npm test` 전체(브랜치 전과 실패 목록 비교: main에서도 실패하는 것만 남아야 함) Expected: 새 실패 0
- [ ] **Step 5: Commit** — `feat(ui): 그림 사용·그림 모델 설정, 만들기 창 표현 방식 칸 제거`

---

### Task 11: 전체 확인

- [ ] **Step 1:** `cd services/api && .venv/Scripts/python -m pytest -q` 전체, `npm test` 전체. main과 실패 목록 비교. Expected: 이 브랜치만의 새 실패 0
- [ ] **Step 2:** Task 7 스크립트를 다시 돌려 최종 비교 그림 확인
- [ ] **Step 3:** `WORK_STATUS.md`에 진행 기록(정본 형식), 커밋

---

### Task 12: 문서 작성(제안서) PPT에 적용 (2026-12-11 범위 변경, 신산님 확인 뒤)

> **하지 않음(2026-12-14, 신산님 결정).** 일반 PPT만 도식·아이콘·숫자 그림으로 표현한다. 제안서는 템플릿과 기존 제안서를 우선해 최대한 비슷하게 쓴다. 공통 내용(품질 관리 등)은 디자인도 내용도 기존 제안서를 참조하고, 업무 내용은 디자인만 기존 제안서·템플릿에 맞추고 내용은 제안요청서 요구를 쓴다. 이 계획은 1~11단계로 끝나고, 제안서는 별도 설계로 진행한다. 아래는 기록으로만 남긴다.

**Files:**
- Modify: `authoring/slide_plan.py`(`SLIDE_TYPES` 62행, `_ALTERNATIVES`·`_UPGRADE` 77~82행, `_ITEM_SCHEMA` 134행, `SLIDE_PLAN_SCHEMA`, `_item` 176행, `slide_shape` 237행, `BUDGET_TEXT` 109행, `slide_plan_prompt`, `_split`), `authoring/pptx_layouts.py`(`VISUALS`)
- Test: `services/api/tests/test_slide_plan.py`, `test_authoring_pipeline_slides.py`, `test_authoring_slide_capacity.py`

**Interfaces:**
- Consumes: Task 3 `DIAGRAM_VISUALS`·도식 블록, Task 1 `icons`, Task 4 숫자 그림, Task 5의 icon/center/axes 검사 규칙(스튜디오와 같은 함수를 공유하도록 옮긴다)
- Produces: 문서 작성 계획 형식에 항목 `icon`, 슬라이드 `center`·`axes`. `slide_shape`가 이 키를 통과시킨다(없으면 키 없음 → 기존 저장본 그대로)

- [ ] **Step 1: 실패하는 시험**
  - `test_slide_shape_keeps_icon_center_axes`
  - `test_split_cycle_over_capacity`: 6개 넘는 cycle → 나누지 않고 steps로 바꾼 뒤 나눔
  - `test_alternatives_cover_new_visuals`: 새 7종 모두 `_ALTERNATIVES`·`_UPGRADE`에 있음
  - `test_new_visuals_render_on_a4_portrait_template`: `t.pptx`(아래)로 새 7종 각 1장이 빈 틀 없이 들어감
  - `test_old_plan_without_icon_renders_same`: icon 없는 기존 계획은 도형 상자가 Task 2 기준값과 같음
- [ ] **Step 2: 실패 확인** — `pytest tests/test_slide_plan.py tests/test_authoring_pipeline_slides.py -q` Expected: FAIL
- [ ] **Step 3: 구현**
  - `SLIDE_TYPES`에 7종(항목 수는 Global Constraints, 글자 예산은 이름표 12자·설명 60자)
  - `_ALTERNATIVES`: cycle→steps, funnel→steps, pyramid→icon_rows, hierarchy→cards, hub→icon_rows, matrix→grid, before_after→compare
  - `_UPGRADE`: 모두 cards
  - 지시문에 도식 고르는 규칙과 아이콘 목록 추가: 내용의 관계를 보고 고른다(순환→cycle, 단계·흐름→steps, 줄어드는 단계→funnel, 비교→before_after·matrix, 구성·계층→hierarchy·pyramid, 가운데와 둘레→hub). 장의 주인공은 도식·아이콘·숫자 그림이고 글은 짧은 낱말(신산님 원칙 12-11). pptx-fit-2의 개조식 지시문 위에 덧붙인다
  - 제안서 장 위 글 기준은 이 계획에서 정하지 않는다. 다른 세션 브랜치 claude/pptx-fit-2(개조식 40자 안팎, 원문·근거 번호는 노트, [자료 없음] 표시 유지)가 slide_plan.py에서 구현한다. Task 12는 그 브랜치가 main에 병합된 뒤 시작하고, 시작 전에 신산님께 최종 기준을 확인한다(12-11에 「글 유지」 답 뒤 변경 전달을 받음). 이 계획은 도식·아이콘·숫자 그림만 더한다
- [ ] **Step 4: 재현 도구로 눈 확인** — 실제 제안서 템플릿과 실서버 세션 슬라이드로 다시 그려 PDF→PNG 묶음으로 본다. 도구는 다른 세션 스크래치(`C:\Users\cyhuh\AppData\Local\Temp\claude\e098e817cfdc3414\1d8c4041-bb5c-4187-8525-f88b6641272d\scratchpad\pptx`: t.pptx, session.json, repro.py, sheet.py)에 있다. 읽기만 하고, 쓰는 결과는 이 작업 공간에 둔다. 빈 틀·잘림 0, 장 수가 지금(24장)보다 늘지 않음.
- [ ] **Step 5: Commit** — `feat(authoring): 제안서 PPT에 도식·아이콘·숫자 그림`

ysna 배포·실제 화면 시험은 이 계획 밖이다. 병합·배포는 신산님 승인 뒤 따로 진행한다(서버·커밋·영향·확인·롤백, 배포 직전 docker 롤백 태그).
