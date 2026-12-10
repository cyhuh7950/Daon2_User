# 스튜디오 슬라이드 디자인 1단계 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**목표:** 스튜디오 「슬라이드 자료」가 이미지 모델 없이 문서 작성 PPT의 디자인 엔진으로 그려진다. 화면에서도 그 그림이 보인다.

**구조:**
- 생성기가 글머리표 대신 문서 작성의 슬라이드 계획 형식(visual·headline·items·table·chart)을 만든다. 저장 형식은 `studio.slides.v2`다.
- PPTX는 `authoring.pptx_render.render_deck(None, ...)`로 만든다.
- 화면용 그림은 그 PPTX를 LibreOffice로 PDF로 바꾸고, pdftoppm으로 PNG로 만든다. 장마다 그린 PNG를 세로로 이어 붙여 하나의 PNG 자산으로 저장한다.
- v1(옛 4가지 배치) 결과물은 계속 읽고, 내보내고, 편집할 수 있다.

**기술:** Python 3.14·FastAPI·python-pptx·Pillow, LibreOffice(impress, headless)·poppler-utils(Debian 패키지), React(packages/ui)

**설계:** `docs/superpowers/specs/2026-12-10-slide-video-design-design.md` (§3 기본 방식, §5-1~3, §8-2·3)

## 전체 제약

- 표현 방식은 이번 단계에서 「기본」만 있다. 이미지 모델 코드는 넣지 않는다.
- 새 결과물만 `studio.slides.v2`로 저장한다. v1은 뷰어·내보내기·편집에서 계속 읽는다(설계 §8-2).
- 화면 뷰어는 렌더러가 만든 그림을 보여 준다. 웹에 배치 14종을 다시 그리지 않는다. 글도 텍스트로 함께 보여 준다(§8-3).
- 근거 규칙은 기존과 같다.
  - refs는 pack에 있는 번호만 남긴다.
  - kpi·chart의 숫자는 refs 근거 원문에 있는 숫자만 허용한다.
- 저장소 규칙:
  - main 직접 개발 금지(작업 폴더 `.worktrees/sv`, 브랜치 `claude/slide-video-design`)
  - Daon2·Daon2-RAG 수정 금지
  - 비밀값 출력 금지
- UI 문구는 l10n 사전을 쓴다(`studio-l10n` 시험: jsx에 한글 직접 쓰지 않음).
- 자산 크기 한도는 `MAX_ASSET_BYTES` 32 MiB다. 넘으면 그림 없이 저장한다.

## 주의할 실패 상황

1. LibreOffice가 없거나 변환이 멈추는 경우(로컬 Windows 시험 환경, 60초 넘김):
   - 생성은 성공해야 한다. 그림 자산 없이 저장한다.
   - 뷰어는 글 카드로 보여 준다.
   - 경고 `SLIDE_PREVIEW_UNAVAILABLE`을 남긴다.
2. 생성 두 건이 동시에 변환하는 경우: LibreOffice 프로필 폴더를 호출마다 따로 써서 서로 막지 않아야 한다.
3. 사용자가 v2 슬라이드 글을 고친 경우: 새 리비전에 새 그림이 붙어야 한다. 옛 그림이 보이면 안 된다.
4. v1 옛 결과물: 뷰어·PPTX 내보내기·편집 저장이 지금과 똑같이 동작해야 한다.
5. 컨테이너에 맑은 고딕 같은 글꼴이 없는 경우: 테마 글꼴이 나눔고딕으로 대체되어 한글이 □로 나오지 않아야 한다.

---

### 작업 1: v2 슬라이드 계획 요청·검증

**파일:**
- 만들기: `services/api/src/daon2_user_api/studio_slide_plan.py`
- 시험: `services/api/tests/test_studio_slide_plan.py`

**인터페이스:**
- 사용(기존): `authoring.slide_plan` 안의 `SLIDE_PLAN_SCHEMA`, `VISUALS`, `_shaped(raw, violations)`, `_budget_issues(number, slide)`, `_NON_CONTENT`, `_numbers(text)`. 밑줄 함수는 같은 패키지 내부 재사용으로 허용하고, import는 모듈 경로로 한다.
- 만듦:
  - `SCHEMA_NAME = "studio.slides.v2"`
  - `def plan_prompt(task: str) -> str`: 스튜디오용 지시문을 돌려준다. 문서 작성 지시문 1)~5)의 규칙(헤드라인은 주장, 글머리표 나열 금지, 같은 visual 3장 넘게 연속 금지, 새 사실 금지, 예산 준수)을 소스 근거(S번호) 기준으로 옮긴 것이다. `task`는 장 수·확정 구성 문구다.
  - `def validate_v2(data: Mapping, pack: ContextPack, *, min_slides: int = 2, max_slides: int = 20) -> tuple[dict, list[dict], list[str]]`: (body, warnings, used_refs)를 돌려준다. body는 `{"title": str, "slides": [{"visual","headline","items","table","chart","notes","refs"}]}`이다.

- [ ] **1단계: 실패하는 시험을 쓴다**

```python
def test_첫_장은_표지로_고정한다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cards", "가"), s("steps", "나")]}, pack(["S1"]))
    assert body["slides"][0]["visual"] == "cover"

def test_모르는_근거_번호는_버리고_모두_없으면_경고():
    body, warnings, used = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("cards", "가", refs=["S9"])]}, pack(["S1"]))
    assert body["slides"][1]["refs"] == [] and any(w["code"] == "UNVERIFIED_CLAIM" for w in warnings)

def test_kpi_숫자가_근거에_없으면_값을_지운다():
    slide = s("kpi", "가", items=[{"title": "참여", "text": "기관", "value": "37%"}], refs=["S1"])
    body, warnings, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), slide]}, pack(["S1"], text="참여율 12%"))
    assert body["slides"][1]["items"][0]["value"] in (None, "")

def test_정해진_구성이_아니면_cards로_바꾼다():
    body, _, _ = validate_v2({"title": "T", "slides": [s("cover", "표지"), s("bogus", "가", refs=["S1"])]}, pack(["S1"]))
    assert body["slides"][1]["visual"] == "cards"

def test_장_수가_하한보다_적으면_STUDIO_VALIDATION_FAILED():
    with pytest.raises(StudioError) as e:
        validate_v2({"title": "T", "slides": [s("cover", "표지")]}, pack(["S1"]))
    assert e.value.code == "STUDIO_VALIDATION_FAILED"
```

(`s()`·`pack()`는 시험 파일 안의 도우미다. pack은 `tests/test_report_generation.py`의 ContextPack 만드는 방식을 따른다.)

- [ ] **2단계: 실행해서 실패를 확인한다** — `cd services/api && PYTHONPATH=src .venv/Scripts/python.exe -m pytest tests/test_studio_slide_plan.py -q` → ImportError

- [ ] **3단계: `studio_slide_plan.py`를 구현한다**
  - 모양 맞추기는 `_shaped`로 한다.
  - 근거 정리는 `studio_validation.clean_refs`로 한다.
  - 문장 근거 검사는 `check_anchors(headline + items 글, refs, pack, w, path)`로 한다.
  - kpi·chart 숫자는 refs 원문의 `_numbers` 안에만 있어야 한다. 없으면 값을 None으로 바꾸고 경고 `UNVERIFIED_CLAIM`을 남긴다.
  - 크기 검사는 `ensure_size(body)`, 모두 근거 없음은 `fail_if_all_unreferenced`로 한다.

- [ ] **4단계: 시험 통과를 확인한다** — 같은 명령 → 5 passed

- [ ] **5단계: 커밋** — `feat(studio): v2 슬라이드 계획 요청·검증`

### 작업 2: PPTX와 화면 그림 렌더러

**파일:**
- 만들기: `services/api/src/daon2_user_api/studio_slide_render.py`
- 시험: `services/api/tests/test_studio_slide_render.py`

**인터페이스:**
- 사용: `authoring.pptx_render.render_deck(template, slides, *, title, closing_note) -> RenderResult`
- 만듦:
  - `def deck_pptx(body: Mapping) -> tuple[bytes, list[int]]`: (pptx, 넘친 장 번호)를 돌려준다. v2 body의 slides를 render_deck 입력으로 넘긴다. 키가 같으므로 그대로 넘긴다.
  - `def preview_strip(pptx: bytes, *, timeout_s: int = 60, width: int = 1280) -> bytes | None`: 장마다 PNG를 세로로 이어 붙인 PNG를 돌려준다. 변환할 수 없으면 None이다.
  - `def strip_frames(strip: bytes, count: int) -> list[bytes]`: 2단계 동영상에서 쓴다. 이번 단계는 시험만 한다.
  - `PREVIEW_KIND = "png"`

- [ ] **1단계: 실패하는 시험을 쓴다**

```python
def test_deck_pptx는_장_수만큼_슬라이드를_만든다():
    pptx, overflow = deck_pptx(BODY_3)  # cover·cards·steps
    assert len(Presentation(io.BytesIO(pptx)).slides) == 3 and overflow == []

def test_soffice가_없으면_None(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert preview_strip(deck_pptx(BODY_3)[0]) is None

def test_변환이_시간을_넘기면_None(monkeypatch):
    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert preview_strip(b"pptx") is None

def test_strip_frames는_같은_높이로_자른다():
    strip = make_strip(3, 1280, 720)
    frames = strip_frames(strip, 3)
    assert [Image.open(io.BytesIO(f)).size for f in frames] == [(1280, 720)] * 3

@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice 없음")
def test_실제_변환은_장_수만큼_높이를_가진다():
    img = Image.open(io.BytesIO(preview_strip(deck_pptx(BODY_3)[0])))
    assert img.width == 1280 and img.height == 720 * 3
```

- [ ] **2단계: 실패를 확인한다** — `pytest tests/test_studio_slide_render.py -q` → ImportError

- [ ] **3단계: 구현한다**
  - LibreOffice 호출: `soffice --headless -env:UserInstallation=file:///<임시폴더>/lo --convert-to pdf --outdir <임시폴더> deck.pptx`. 호출마다 새 임시폴더를 쓰고, 끝나면 지운다.
  - PNG 변환: `pdftoppm -png -scale-to-x 1280 -scale-to-y -1`
  - 이어 붙이기는 Pillow로 한다.
  - 둘 중 하나라도 없거나, 시간을 넘기거나, 0이 아닌 종료 코드면 None을 돌려준다.
  - 결과가 32 MiB를 넘으면 None을 돌려준다.

- [ ] **4단계: 통과를 확인한다** — 4 passed, 1 skipped(로컬 Windows에 soffice가 없으면)

- [ ] **5단계: 커밋** — `feat(studio): 슬라이드 PPTX·화면 그림 렌더러`

### 작업 3: 생성기가 v2를 만든다

**파일:**
- 수정: `services/api/src/daon2_user_api/studio_generators.py` (`SlidesGenerator.generate`·`_from_confirmed`, `_Base._finish`)
- 수정: `services/api/src/daon2_user_api/studio_v2_postgres.py:560` (자산 kind 허용에 `"png"` 추가)
- 시험: `services/api/tests/test_studio_slides_v2_generator.py`

**인터페이스:**
- 사용: 작업 1의 `plan_prompt`, `validate_v2`, `SCHEMA_NAME`. 작업 2의 `deck_pptx`, `preview_strip`, `PREVIEW_KIND`. `authoring.slide_plan.fit_plan(slides, None, shorten=...)`.
- 만듦:
  - `_Base._finish(..., schema: str | None = None, assets: Sequence[Mapping] = ())`: schema를 주면 봉투의 schema로 쓴다. assets는 GenerationResult에 실어 보낸다.
  - 슬라이드 생성 결과: `content.schema == "studio.slides.v2"`, 자산 1개 `{"kind": "png", "content_type": "image/png", "content": strip}`. 그림이 없으면 자산 0개와 경고 `{"code": "SLIDE_PREVIEW_UNAVAILABLE", "path": ""}`.

- [ ] **1단계: 실패하는 시험을 쓴다** (가짜 LLM은 `test_report_generation.py`의 FakeLLM 방식을 쓴다)

```python
def test_슬라이드_생성은_v2와_그림_자산을_낸다(monkeypatch):
    monkeypatch.setattr(render, "preview_strip", lambda pptx, **k: PNG)
    result = SlidesGenerator(llm=fake(PLAN_3), knowledge=kb()).generate(ctx())
    assert result.content["schema"] == "studio.slides.v2" and result.assets[0]["kind"] == "png"

def test_그림이_없어도_생성은_성공하고_경고를_남긴다(monkeypatch):
    monkeypatch.setattr(render, "preview_strip", lambda pptx, **k: None)
    result = SlidesGenerator(llm=fake(PLAN_3), knowledge=kb()).generate(ctx())
    assert result.assets == () and any(w["code"] == "SLIDE_PREVIEW_UNAVAILABLE" for w in result.warnings)

def test_확정한_구성은_순서와_제목을_지킨다(monkeypatch):
    ...confirmed_outline 3장 → body["slides"]의 headline이 확정한 제목 순서와 같다

def test_구성_검토는_예전처럼_outline_review를_낸다():
    ...confirm_outline=yes → body["outline_review"] 존재, slides == []
```

- [ ] **2단계: 실패를 확인한다**

- [ ] **3단계: 구현한다**
  - `generate`는 `plan_prompt` + `SLIDE_PLAN_SCHEMA`로 묻고, `validate_v2`로 검증한다.
  - 넘침은 `fit_plan(slides, None, shorten=lambda p: self._ask_prompt(p))`로 한 번 줄인다.
  - 그다음 `deck_pptx` → `preview_strip`을 거쳐 `_finish(schema=SCHEMA_NAME, assets=...)`로 끝낸다.
  - `_from_confirmed`도 같은 흐름이다. 확정한 제목을 headline으로 고정한다.
  - 진행률 문구: 「슬라이드 디자인」(85%), 「화면 그림 만들기」(90%). l10n 대상이 아닌 서버 문구라 그대로 쓴다.
  - `studio_v2_postgres` 자산 kind 허용을 `{"mp3", "wav", "mp4", "png"}`로 바꾼다. DB CHECK에는 이미 png가 있다.

- [ ] **4단계: 통과를 확인한다.** 기존 `tests/test_studio_v2_generation.py`, `test_studio_v2_outline_confirm.py`도 함께 돌린다. 이 둘이 v1 모양을 단언하던 부분은 v2 모양으로 고치고, 고친 줄은 커밋 메시지에 적는다.

- [ ] **5단계: 커밋** — `feat(studio): 슬라이드 생성기를 디자인 엔진(v2)으로 전환`

### 작업 4: 내보내기·편집·스키마 시험의 v1/v2 분기

**파일:**
- 수정: `services/api/src/daon2_user_api/studio_v2_export.py` (`_slides_pptx_renderer`, 125행 글 내보내기)
- 수정: `services/api/src/daon2_user_api/studio_user_edit.py` (`_slides`)
- 수정: `services/api/src/daon2_user_api/studio_v2_service.py` (`save_user_edit`: v2 슬라이드면 그림을 다시 만들어 자산으로 붙임)
- 시험: `services/api/tests/test_studio_slides_v2_compat.py`

**인터페이스:**
- 사용: 작업 2의 `deck_pptx`, `preview_strip`
- 만듦: `def is_v2(content: Mapping) -> bool`(`studio_slide_plan.py`에 추가). `content.get("schema") == "studio.slides.v2"`인지 본다.

- [ ] **1단계: 실패하는 시험을 쓴다**

```python
def test_v2_PPTX_내보내기는_디자인_엔진을_쓴다(): ...render_deck이 호출되고 build_pptx는 호출되지 않음
def test_v1_PPTX_내보내기는_예전_그대로(): ...build_pptx 결과와 바이트가 같음
def test_v2_글_내보내기에_헤드라인과_항목이_나온다(): ...md 안에 headline·items[].title
def test_v2_편집은_visual을_지키고_글만_고친다(): ...visual 바꿔 보내도 원래 목록 안 값만 허용, 모르는 refs 제거
def test_v2_편집_저장은_새_그림_자산을_붙인다(): ...add_revision의 assets에 kind png
def test_v1_편집은_예전_그대로(): ...기존 _slides 결과와 같음
```

- [ ] **2단계: 실패를 확인한다**

- [ ] **3단계: 구현한다.** 분기는 모두 `is_v2(content)` 하나로 한다. `save_user_edit`는 v2이고 그림이 만들어진 경우에만 assets를 넘긴다. 실패하면 그림 없이 저장한다.

- [ ] **4단계: 통과를 확인한다.** F8-01 묶음(생성·검증 9개 파일 + `test_studio_user_edit.py`)도 다시 돌린다. 166+44건 기준으로 새로 생긴 실패가 없어야 한다.

- [ ] **5단계: 커밋** — `feat(studio): v2 슬라이드 내보내기·편집, v1 호환 유지`

### 작업 5: 그림 제공 경로(API·BFF·UI 클라이언트)

**파일:**
- 수정: `services/api/src/daon2_user_api/studio_v2_routes.py` (`GET .../outputs/{output_id}/slides-preview` → `_serve_media(..., service.get_slides_preview, "image/png")`)
- 수정: `services/api/src/daon2_user_api/studio_v2_service.py` (`get_slides_preview` = `get_asset(context, output_id, "png")`)
- 수정: `apps/web/lib/bff-api-proxy.js` (audio·video와 같은 방식으로 `slides-preview` GET 허용)
- 수정: `packages/ui/src/studio-v2-api.js` (`loadSlidesPreview(outputId) -> Promise<Blob>`)
- 시험: `services/api/tests/test_studio_v2_routes_slides_preview.py`, `scripts/tests/bff-studio-media.test.mjs`(기존 audio·video 시험 파일이 있으면 거기에 추가)

- [ ] **1단계: 실패하는 시험을 쓴다**
  - API: 그림이 있으면 200 `image/png`, 없으면 404 `RESOURCE_UNAVAILABLE`, 남의 결과물이면 404
  - BFF: GET만 허용, POST는 405
- [ ] **2단계: 실패를 확인한다**
- [ ] **3단계: 구현한다**
- [ ] **4단계: 통과를 확인한다**
- [ ] **5단계: 커밋** — `feat(studio): 슬라이드 화면 그림 제공 경로`

### 작업 6: 뷰어·편집 화면

**파일:**
- 수정: `packages/ui/src/studio-viewers.jsx` (`SlidesViewer`)
- 수정: `packages/ui/src/studio-editor.jsx` (v2 편집 칸)
- 수정: `packages/ui/src/studio-l10n.js` (새 문구)
- 시험: `scripts/tests/studio-slides-v2-react.test.mjs`

**인터페이스:**
- 사용: 작업 5의 `loadSlidesPreview`
- 동작:
  - v2이고 그림이 있으면, 이어 붙인 PNG에서 현재 장을 잘라 보여 준다. 높이는 `naturalHeight / slides.length`이고, CSS `object-position`으로 자른다.
  - 그림 아래에 headline과 items 글을 보여 준다.
  - 발표자 노트를 펼칠 수 있다. 근거 번호를 누르면 근거가 열린다(기존 동작).
  - 그림이 없거나 불러오지 못하면 글 카드만 보여 준다.
  - v1은 지금 뷰어 그대로다.
  - 편집 화면(v2): headline·items(title·text·value)·notes 칸. visual은 고를 수만 있고 목록 밖 값은 없다.

- [ ] **1단계: 실패하는 시험을 쓴다**

```js
test("v2 슬라이드는 그림의 현재 장을 보여 주고 다음 장으로 넘긴다", ...)
test("그림을 불러오지 못하면 글 카드로 보여 준다", ...)
test("v1 슬라이드는 예전 뷰어 그대로다", ...)
test("v2 편집 화면은 헤드라인과 항목 글을 고쳐 저장한다", ...)
```

- [ ] **2단계: 실패를 확인한다** — `node --test scripts/tests/studio-slides-v2-react.test.mjs`
- [ ] **3단계: 구현한다.** 문구는 모두 l10n 키로 쓴다.
- [ ] **4단계: 통과를 확인한다.** studio·authoring UI 묶음도 다시 돌린다. 기존 실패 11건 외에 새로 생긴 실패가 없어야 한다.
- [ ] **5단계: 커밋** — `feat(studio): 슬라이드 뷰어가 디자인 그림을 보여 줌`

### 작업 7: API 이미지에 LibreOffice·poppler 추가

**파일:**
- 수정: `services/api/Dockerfile` (apt에 `libreoffice-impress-nogui poppler-utils` 추가. `fonts-nanum`은 이미 있음)
- 수정: `docs/DEVELOPMENT_ENVIRONMENT.md` (API 이미지 의존성 한 줄)

- [ ] **1단계: 로컬 WSL 또는 docker로 빌드한다.**
  - 측정할 것: 이미지 크기 증가, 10장 덱 `preview_strip` 시간
  - 확인할 것: 한글이 □로 나오지 않음. 작업 2의 skip 시험을 컨테이너 안에서 실행해 통과시킨다.
- [ ] **2단계: 측정값을 계획 비고와 WORK_STATUS에 적는다.** 이미지 크기 증가가 600 MiB를 넘거나 10장이 60초를 넘기면 멈추고 신산님께 보고한다.
- [ ] **3단계: 커밋** — `build(api): 슬라이드 화면 그림용 LibreOffice·poppler`

### 작업 8: 전체 검토와 ysna 평가 준비

- [ ] 브랜치 전체를 새 검토자에게 검토받고, Critical·Important만 고친다.
- [ ] 병합은 신산님 승인을 받는다. ysna 배포는 서버·커밋·영향(api·web 이미지 다시 빌드)·확인·롤백 태그를 적어 승인받는다.
- [ ] 배포 뒤 내가 직접 할 일:
  - 합성 자료로 슬라이드 1건을 생성한다.
  - 화면 그림, PPTX 내려받기, v1 옛 결과물 열기를 확인한다.
  - 신산님께 비교 평가를 요청한다.
  - 평가가 끝나면 시험 노트북을 지운다.

## 비고: 작업 7 측정

- 2026-12-10 슬라이드 디자인 1단계 작업 7 측정(로컬 WSL docker, amd64, 4 CPU): API 이미지 542MB→830MB(+약 274MiB, 기준 600MiB 이내). 10장 덱 PPTX 0.19초, 화면 그림(1280×7200 PNG 352KB) 1.86초·재실행 1.42초(기준 60초 이내). 한글 정상 표시(□ 없음), 실제 변환 시험 컨테이너 안 6건 통과. ysna(aarch64) 실측은 배포 뒤 확인(미실행).
