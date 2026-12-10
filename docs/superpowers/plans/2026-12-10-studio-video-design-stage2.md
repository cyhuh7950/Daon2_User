# 동영상 개요 디자인 2단계 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 동영상 개요가 스튜디오 슬라이드와 같은 디자인 체계·장면 그림으로 그려지고, 장면 전환·항목 등장·자막·높은 프레임으로 움직이며, 슬라이드 카드에서 그 슬라이드로 동영상을 만들 수 있다.

**Architecture:** 장면은 슬라이드 계획 형식(`visual·headline·items·table·chart`)에 내레이션을 더한 것이다. 장면 그림은 1단계 렌더러(`studio_slide_render.deck_pptx` → `preview_strip`)로 만든다. 항목 등장은 「앞 k개만 보이는」 변형 장을 같은 배치로 함께 그려 얻는다. ffmpeg는 그림 구간을 이어 붙이고 장면 사이에 서서히 바뀌는 전환을 넣는다. 자막은 Pillow로 그림에 직접 얹는다(ffmpeg 자막 필터·libass에 기대지 않는다).

**Tech Stack:** Python 3(services/api), python-pptx, LibreOffice+pdftoppm(1단계에서 이미지에 포함), Pillow, ffmpeg(imageio-ffmpeg), React(packages/ui), node --test, pytest.

**Spec:** `docs/superpowers/specs/2026-12-10-slide-video-design-design.md` (§3 설정표 「동영상 움직임」, §5-3·§5-7, §7 2단계, §8-1·§8-3). 1단계 계획: `docs/superpowers/plans/2026-12-10-studio-slides-design-stage1.md`.

## Global Constraints

- 동영상 움직임: 장면 전환·항목 등장·자막 **각각 켬·끔, 기본 모두 켬, 생성할 때마다** 고른다(설계 §3).
- 동영상은 슬라이드에서도, 따로도 만들 수 있다. 슬라이드 카드에 「이 슬라이드로 동영상 만들기」. 동영상 개요 단독 생성도 그대로 둔다(§8-1).
- 이미지 모델 없음(1~2단계). 고정 Daon2 테마(§8-5).
- 화면은 1280×720. 새 프레임 수 `FPS = 24`(지금 5).
- 장면 전환 400ms 서서히 바뀜, 항목 등장 250ms 서서히 바뀜.
- 그림 도구(soffice·pdftoppm)가 없거나 실패하면 지금의 Pillow 장면(`render_scene_png`)으로 그리고 경고 `VIDEO_DESIGN_UNAVAILABLE`을 남긴다. 결과물 전체를 실패시키지 않는다(§2 실패 기준과 같은 원칙).
- 옛 동영상 본문(v1, `scenes[].layout/title/bullets`)은 계속 재생·내려받기된다. 새 결과만 `schema: "studio.video.v2"`.
- 화면 글자는 한국어 문구 카탈로그(`packages/ui/src/studio-view-messages.ko.js`)로만 쓴다(studio-l10n 시험).
- 본문 설명문 금지, 도움말은 ⓘ(`InfoTip`)(PMO 디자인 표준 §8·§8.1).

## Review Focus

1. 내레이션 문장 수가 항목 수보다 적거나(예: 2문장·항목 4개) TTS가 문장 구간을 못 준 장면 → 항목이 장면 안에서 고르게 나뉘어 모두 나타나고, 장면 끝에는 모든 항목이 보인다. (작업 3 `test_reveal_times_*`)
2. 긴 동영상(장면 14개·약 7분)의 ysna(aarch64) 합성 시간이 `FFMPEG_TIMEOUT`(300초) 안 → 24fps·전환을 넣고도 시간 안에 끝난다. 넘으면 실패가 아니라 전환 없이 다시 합성한다. (작업 4 `test_compose_retries_without_transitions_on_timeout`, 작업 7 실측)
3. 항목이 없거나 등장 대상이 아닌 장면(cover·section·table·chart·text) → 변형 장 없이 한 장으로 그린다. (작업 2 `test_reveal_ignored_for_non_item_visuals`)
4. 자막 한 줄이 화면 폭을 넘는 긴 문장 → 두 줄까지 줄바꿈하고 넘치면 말줄임, 그림 아래쪽 띠 안에만 그린다. (작업 3 `test_subtitle_wraps_two_lines`)
5. 「이 슬라이드로 동영상 만들기」에서 슬라이드가 지워졌거나 완성 전이거나 v1 → 생성 시작 전에 `STUDIO_INPUT_INVALID`(400)로 막고 화면에 이유를 짧게 보인다. (작업 5 `test_from_slides_rejects_*`)

---

## File Structure

- Create `services/api/src/daon2_user_api/studio_video_plan.py` — 동영상 장면 계획: 프롬프트, 검증(슬라이드 계획 + narration/speech), 확정 목록·슬라이드에서 장면 만들기, v1 호환 키(title·bullets) 채우기.
- Modify `services/api/src/daon2_user_api/authoring/pptx_layouts.py` — `draw(..., reveal=None)`: 앞 `reveal`개 항목만 그리고 배치는 전체 기준.
- Modify `services/api/src/daon2_user_api/authoring/pptx_render.py`, `studio_slide_render.py` — `reveal` 전달, 장별 PNG 목록 함수.
- Create `services/api/src/daon2_user_api/studio_video_frames.py` — 장면별 그림 구간(Frame) 만들기, 등장 시각 계산, 자막 얹기.
- Modify `services/api/src/daon2_user_api/studio_video.py` — `compose_mp4`를 구간·전환 입력으로, 생성기 v2 흐름.
- Modify `services/api/src/daon2_user_api/studio_v2_types.py`, `studio_v2_service.py`(또는 routes) , `studio_v2_worker.py` — 설정·슬라이드 읽기 주입.
- Modify `packages/ui/src/studio-dialogs.jsx`, `studio-panel.jsx`, `studio-viewers.jsx`, `studio-view-messages.ko.js`.

---

### Task 1: 동영상 장면 계획(studio_video_plan)

**Files:**
- Create: `services/api/src/daon2_user_api/studio_video_plan.py`
- Test: `services/api/tests/test_studio_video_plan.py`

**Interfaces:**
- Consumes: `studio_slide_plan.validate_v2(data, pack, *, min_slides, max_slides, headline_max)`, `studio_slide_plan.plan_prompt(task)`, `authoring.slide_plan.SLIDE_PLAN_SCHEMA`(슬라이드 생성기가 쓰는 것), `studio_validation.text_field`.
- Produces:
  - `SCHEMA_NAME = "studio.video.v2"`
  - `VIDEO_PLAN_SCHEMA: dict` — 슬라이드 계획 스키마의 slide 항목에 `narration: string`, `speech: string`을 더한 것(required에 `narration` 추가).
  - `plan_prompt(lo: int, hi: int, span: str) -> str` — `studio_slide_plan.plan_prompt` 문장 + 지금 동영상 프롬프트의 내레이션·speech 규칙(숫자 원문/읽는 형태) + 「첫 장면은 표지, 마지막 장면은 정리」.
  - `validate_video_plan(data, pack, *, max_scenes: int) -> tuple[dict, list[dict], list[str]]` — body `{title, scenes:[scene]}`. scene = 슬라이드 계획 키 + `narration`(600자 이내, 비면 headline+항목으로 대신하고 `NARRATION_FALLBACK` 경고) + `speech`(있을 때만) + 호환 키 `title`(=headline)·`bullets`(=항목의 `title text` 결합, 최대 4개). 장면 2개 미만이면 `STUDIO_VALIDATION_FAILED`.
  - `scenes_from_confirmed(confirmed: Mapping) -> tuple[dict, list[dict], list[str]]` — 확정 장면(title·bullets·narration_summary) → 첫 장면 `cover`, 나머지는 bullets가 있으면 `cards`(항목 `{"title": "", "text": bullet}`), 없으면 `text`.
  - `scenes_from_slides(slides_body: Mapping) -> tuple[dict, list[dict], list[str]]` — 슬라이드 v2 본문의 각 장을 장면으로. narration = 그 장 `notes`, 비면 headline+항목 글로 대신하고 `NARRATION_FALLBACK`. refs는 그대로. LLM을 부르지 않는다.

- [ ] **Step 1: 실패 시험 작성** — `test_validate_video_plan_keeps_plan_and_adds_compat_keys`(cards 장면 → `title == headline`, `bullets == ["빠른 착수 2주 안에 시작합니다", ...]`, `narration` 보존), `test_validate_video_plan_falls_back_narration`(narration 빈 장면 → 경고 `NARRATION_FALLBACK`, narration에 headline 포함), `test_scenes_from_confirmed_maps_cover_cards_text`, `test_scenes_from_slides_uses_notes_as_narration`, `test_scenes_from_slides_fallback_when_notes_empty`. 소스 묶음(ContextPack)은 `tests/test_studio_slide_plan.py`의 도우미를 그대로 쓴다.
- [ ] **Step 2: 실행해 실패 확인** — Run: `PYTHONPATH="src;tests" .venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/test_studio_video_plan.py` Expected: ImportError(모듈 없음).
- [ ] **Step 3: `studio_video_plan.py` 구현** — 검증은 `validate_v2`(min_slides=2, max_slides=max_scenes)를 먼저 돌리고, 같은 순서로 남은 장에 narration·speech를 붙인다(`validate_v2`가 장을 뺄 수 있으므로 headline으로 원래 장을 짝짓는다).
- [ ] **Step 4: 실행해 통과 확인** — 같은 명령, Expected: 5 passed.
- [ ] **Step 5: 커밋** — `feat(video): 동영상 장면을 슬라이드 계획 형식으로(studio_video_plan)`

### Task 2: 항목 등장용 부분 그리기(reveal)

**Files:**
- Modify: `services/api/src/daon2_user_api/authoring/pptx_layouts.py`, `authoring/pptx_render.py`, `studio_slide_render.py`
- Test: `services/api/tests/test_pptx_layouts.py`, `services/api/tests/test_studio_slide_render.py`

**Interfaces:**
- Produces:
  - `draw(slide, slide_spec, *, theme, dark, size, template_title=False, shrink_title=False, reveal: int | None = None) -> bool` — `reveal`이 정수면 항목 `i >= reveal`의 도형(글·상자·원·선)을 그리지 않는다. 배치(칸 수·크기·위치·본문 글자 크기)는 항목 전체 기준으로 정한다. 제목은 늘 그린다.
  - `REVEAL_VISUALS = frozenset({"agenda", "cards", "icon_rows", "steps", "timeline", "compare", "grid", "kpi"})` — 이 밖의 유형은 `reveal`을 무시한다.
  - `render_deck(..., shrink_title=False)`의 slide spec에 내부 키 `reveal`(int)이 있으면 `draw(..., reveal=...)`로 넘긴다.
  - `studio_slide_render.slide_pngs(pptx: bytes, *, timeout_s: int = 120, width: int = 1280) -> list[bytes] | None` — `preview_strip`과 같은 변환으로 장별 PNG 목록. `preview_strip`은 이것을 이어 붙이도록 바꾼다.
- 구현 방향: 각 블록이 항목 i를 그리기 직전에 `ctx.item = i`를 정하고, `_text`·`_box`·`_circle`(및 연결선 그리는 함수)이 `ctx.reveal is not None and ctx.item is not None and ctx.item >= ctx.reveal`이면 그리지 않는다(`ctx.dry`와 같은 자리에서). 블록이 끝나면 `ctx.item = None`.

- [ ] **Step 1: 실패 시험 작성**
  - `test_reveal_keeps_positions_of_shown_items(visual)` — `REVEAL_VISUALS` 각각: `reveal=2`로 그린 도형들의 (left, top, width, height) 집합이 전체를 그린 것의 부분집합이고, 전체보다 도형 수가 적다.
  - `test_reveal_zero_draws_only_headline` — cards `reveal=0` → 글 상자는 제목 하나뿐.
  - `test_reveal_ignored_for_non_item_visuals` — table·chart·text·cover에 `reveal=0`을 줘도 도형 수가 전체와 같다.
  - `test_slide_pngs_returns_one_png_per_slide`(soffice 없으면 skip, 기존 미리보기 시험과 같은 skip 조건).
- [ ] **Step 2: 실행해 실패 확인** — `pytest tests/test_pptx_layouts.py -k reveal` Expected: TypeError(unexpected keyword `reveal`).
- [ ] **Step 3: 구현** (위 구현 방향).
- [ ] **Step 4: 통과 확인** — `pytest tests/test_pptx_layouts.py tests/test_studio_slide_render.py tests/test_slide_plan.py` Expected: 모두 통과(기존 포함).
- [ ] **Step 5: 커밋** — `feat(slides): 항목 등장용 부분 그리기(reveal)와 장별 PNG`

### Task 3: 장면 그림 구간(studio_video_frames)

**Files:**
- Create: `services/api/src/daon2_user_api/studio_video_frames.py`
- Test: `services/api/tests/test_studio_video_frames.py`

**Interfaces:**
- Consumes: Task 1 scene dict, Task 2 `render_deck`의 `reveal` 키·`slide_pngs`, `studio_video.render_scene_png`(대체 그림), `studio_infographic._font`·`wrap`.
- Produces:
  - `@dataclass(frozen=True) class Motion: transitions: bool = True; reveal: bool = True; subtitles: bool = True` 와 `Motion.from_settings(settings: Mapping) -> Motion`(설정 키 `scene_transition`·`item_reveal`·`subtitles`, 값 `"on"|"off"`, 없으면 on).
  - `@dataclass(frozen=True) class Frame: png: bytes; start_ms: int; end_ms: int; transition: str` — `transition`은 `"scene"`(400ms 서서히), `"item"`(250ms 서서히), `"cut"`(바로).
  - `reveal_times(n_items: int, sentence_spans: Sequence[tuple[int, int]], scene_span: Mapping[str, int]) -> list[int]` — 항목 i(0부터)가 나타나는 시각 목록. 항목 0은 장면 시작. 나머지는 문장 m개일 때 문장 `floor(i*m/n)`의 시작 시각, 문장 구간이 없거나 m < 2이면 장면 길이를 n등분. 시각은 늘 증가하고 장면 끝 - 500ms를 넘지 않는다.
  - `build_frames(scenes: Sequence[dict], scene_spans, sentence_spans, cues_by_scene, motion: Motion) -> tuple[list[Frame], list[dict]]` — (구간 목록, 경고). 덱 하나에 「장면별 등장 단계 변형 장」을 모두 넣어 `slide_pngs` 한 번으로 그린다. 등장은 `motion.reveal`이고 visual이 `REVEAL_VISUALS`이며 항목이 2개 이상일 때만. 자막이 켜져 있으면 구간을 자막 경계에서 더 나누고 각 구간 그림 아래 띠에 그 시각의 자막을 얹는다. 그림 도구가 없으면 장면마다 `render_scene_png`(v1 키 title·bullets 사용) 한 장, 경고 `VIDEO_DESIGN_UNAVAILABLE`.
  - `overlay_subtitle(png: bytes, text: str) -> bytes` — 아래쪽 띠(높이 120px, 반투명 어두운 바탕, 흰 글자 32px), 두 줄까지 줄바꿈, 넘치면 말줄임.

- [ ] **Step 1: 실패 시험 작성** — `test_reveal_times_follow_sentence_starts`(항목 3·문장 3 → 각 문장 시작), `test_reveal_times_spread_when_fewer_sentences`(항목 4·문장 1 → 장면을 4등분, 증가·끝-500ms 이하), `test_build_frames_reveal_and_scene_transitions`(가짜 `slide_pngs`를 monkeypatch: cards 3항목+cover 2장면 → 구간 4개, 전환 순서 `["cut","scene","item","item"]`, 구간이 빈틈없이 이어짐), `test_build_frames_reveal_off_one_frame_per_scene`, `test_subtitle_splits_frames_at_cue_boundaries`, `test_subtitle_wraps_two_lines`(아주 긴 문장 → 예외 없이 PNG, 크기 1280×720 유지), `test_build_frames_falls_back_without_render_tools`(`slide_pngs`가 None → 장면당 한 구간, 경고 `VIDEO_DESIGN_UNAVAILABLE`).
- [ ] **Step 2: 실패 확인** — `pytest tests/test_studio_video_frames.py` Expected: ImportError.
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령, Expected: 7 passed.
- [ ] **Step 5: 커밋** — `feat(video): 장면 그림 구간·항목 등장 시각·자막 얹기`

### Task 4: 구간 합성(compose_mp4 v2)

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_video.py`
- Test: `services/api/tests/test_studio_video.py`(있는 파일에 추가)

**Interfaces:**
- Consumes: Task 3 `Frame`.
- Produces: `compose_mp4(frames: Sequence[Frame], wav: bytes, chapters, *, ffmpeg=None, timeout=FFMPEG_TIMEOUT, runner=subprocess.run, transitions: bool = True) -> bytes`. `FPS = 24`. 전환이 있으면 각 구간을 `-loop 1 -t <길이+전환>` 입력으로 넣고 `xfade=transition=fade:duration=<0.4|0.25>:offset=<앞 구간 끝-전환>`을 이어 건다. 전환이 없거나 모든 구간이 `cut`이면 지금의 concat 방식. 시간 초과면 `transitions=False`로 한 번 다시 합성하고, 그래도 실패하면 `VIDEO_ENCODE_FAILED`. 오디오 길이와 영상 길이는 마지막 구간 끝으로 맞춘다(`-shortest` 유지).
- 옛 호출부(장면 PNG+spans)는 생성기만 쓰므로 함께 바꾼다.

- [ ] **Step 1: 실패 시험 작성** — `test_compose_builds_xfade_graph_for_transitions`(가짜 runner가 받은 명령에 `xfade` 2회, `fps=24` 포함, offset 값이 구간 끝-전환), `test_compose_uses_concat_when_transitions_off`, `test_compose_retries_without_transitions_on_timeout`(첫 호출 TimeoutExpired → 두 번째 명령에 xfade 없음, 결과 반환), `test_compose_real_ffmpeg_small`(ffmpeg 있으면: 1초짜리 구간 3개·전환으로 실제 mp4, 길이 3초±0.3, 없으면 skip).
- [ ] **Step 2: 실패 확인** — `pytest tests/test_studio_video.py -k compose` Expected: 시그니처 불일치로 실패.
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 명령 Expected: 통과.
- [ ] **Step 5: 커밋** — `feat(video): 장면 전환을 넣는 구간 합성, 24fps`

### Task 5: 생성기·설정·슬라이드에서 만들기(서버)

**Files:**
- Modify: `services/api/src/daon2_user_api/studio_video.py`(생성기), `studio_v2_types.py`, `studio_v2_service.py`, `studio_v2_worker.py`
- Test: `services/api/tests/test_studio_video.py`, `services/api/tests/test_studio_v2_types.py`(또는 설정 스키마 시험이 있는 파일), 서비스 시험 파일

**Interfaces:**
- Consumes: Task 1~4.
- Produces:
  - `video_overview` 설정 스키마에 `scene_transition`·`item_reveal`·`subtitles`(`{"type":"string","enum":["on","off"]}`)와 `from_slides_output_id`(`{"type":"string","maxLength":256,"hidden":True}`) 추가.
  - `VideoOverviewGenerator(..., slides_loader: Callable[[StudioContext, str], Mapping | None] | None = None)` — `from_slides_output_id`가 있으면 `slides_loader`로 슬라이드 v2 본문을 읽어 `scenes_from_slides`, 없으면 확정 목록이면 `scenes_from_confirmed`, 아니면 LLM(`plan_prompt`·`VIDEO_PLAN_SCHEMA`·`validate_video_plan`). 「장면 목록 확인」(confirm_outline)은 슬라이드에서 만들 때는 쓰지 않는다.
  - 본문: `schema: "studio.video.v2"`, `scenes[]`(Task 1 장면 + `start_ms`·`end_ms`·`cues`), `chapters`, `duration_ms`, `video: {width, height, fps: 24, burned_subtitles: bool, transitions: bool, item_reveal: bool}`, `from_slides_output_id`(있을 때). 진행 문구에 「장면 그림 k/n」.
  - 작업자: `slides_loader`는 같은 노트북의 산출물 최신 리비전 본문을 읽는 함수(서비스의 산출물 읽기와 같은 권한 경로).
  - 서비스(산출물 만들기): `from_slides_output_id`가 있으면 그 산출물이 같은 노트북·`type_id == "slides"`·완성·본문 `schema == "studio.slides.v2"`인지 확인하고 아니면 `STUDIO_INPUT_INVALID`(400). 소스 선택은 그 슬라이드의 `source_version_ids`를 그대로 쓴다.

- [ ] **Step 1: 실패 시험 작성** — `test_video_generator_v2_body_and_assets`(가짜 LLM·TTS·composer: 본문 schema v2, `video.fps == 24`, 장면에 visual·headline·title·bullets·cues), `test_video_generator_motion_off_settings`(세 설정 off → composer에 transitions=False, 구간이 장면 수와 같음, `burned_subtitles is False`), `test_video_generator_from_slides_uses_notes_without_llm`(가짜 LLM 호출 0회), `test_from_slides_rejects_missing_incomplete_or_v1`(세 경우 모두 400), `test_video_settings_schema_has_motion_toggles`.
- [ ] **Step 2: 실패 확인** — 해당 시험 실행, Expected: 실패.
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `pytest tests/ -k "video or studio_v2_types or studio_slides"` Expected: 통과. 이어서 API 전체 시험(배경 실행, 기존 실패 5건 외 없음).
- [ ] **Step 5: 커밋** — `feat(video): 동영상 생성기 v2(디자인 장면·움직임 설정·슬라이드에서 만들기)`

### Task 6: 화면(대화상자·카드 메뉴·뷰어)

**Files:**
- Modify: `packages/ui/src/studio-dialogs.jsx`, `studio-panel.jsx`, `studio-viewers.jsx`, `studio-view-messages.ko.js`
- Test: `scripts/tests/` 의 스튜디오 대화상자·패널·뷰어 시험 파일(예: `studio-dialogs*.test.mjs`, `studio-panel*.test.mjs`, `studio-viewers*.test.mjs` 중 있는 것), `studio-l10n.test.mjs`

**Interfaces:**
- Consumes: Task 5 설정 키·본문 키.
- Produces:
  - 동영상 만들기 대화상자: 「움직임」 묶음에 체크 3개(장면 전환·항목 등장·자막, 기본 모두 체크) → 설정 `scene_transition`·`item_reveal`·`subtitles`에 `"on"|"off"`. 묶음 제목 옆 ⓘ에 설명.
  - 완성된 슬라이드 v2 카드 메뉴에 「이 슬라이드로 동영상 만들기」. 누르면 동영상 대화상자를 엽니다(길이·장면 목록 확인 칸은 숨김, 음성·움직임만), 만들기 요청에 `from_slides_output_id`. 동영상을 만들 수 없는 환경(유형 비활성)이면 메뉴 항목을 보이되 회색 + ⓘ 이유.
  - 400 `STUDIO_INPUT_INVALID`이면 「슬라이드를 다시 확인」 짧은 문구.
  - 뷰어: `body.video.burned_subtitles === true`이면 `<track>`에 `default`를 넣지 않는다(두 번 보이지 않게). v1 본문은 지금처럼.
  - 새 문구는 모두 카탈로그 키로.

- [ ] **Step 1: 실패 시험 작성** — 대화상자 체크 3개 기본 on·끄면 `"off"`로 전송, 카드 메뉴 항목이 v2 완성 슬라이드에만 보이고 요청에 `from_slides_output_id`, 뷰어 burned일 때 track에 default 없음.
- [ ] **Step 2: 실패 확인** — `node --test <해당 시험 파일>` Expected: 실패.
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — 같은 시험 + `node --test scripts/tests/studio-l10n.test.mjs`(기존 authoring-wizard 1건 실패는 main에서도 실패) Expected: 새 실패 없음.
- [ ] **Step 5: 커밋** — `feat(ui): 동영상 움직임 설정, 슬라이드에서 동영상 만들기, 자막 중복 방지`

### Task 7: 실서버 1차 시험(병합·배포 승인 뒤)

배포는 신산님 승인 뒤에만 한다(서버·커밋·영향·확인·롤백을 적어 요청). 대상: api·studio-v2-worker·web. 배포 직전 `docker tag ... rollback-<old7>-before-<new7>`.

- [ ] **Step 1:** 배포된 studio-v2-worker 컨테이너에서 장면 14개짜리 견본으로 `build_frames`+`compose_mp4`를 돌려 합성 시간 측정(목표 300초 안, 넘으면 전환 없는 재합성으로 끝나는지 확인). 결과 mp4 길이·크기 기록.
- [ ] **Step 2:** 실제 화면에서 시험 노트북으로 동영상 개요 생성(움직임 모두 켬) → 재생해 장면 전환·항목 등장·자막 확인. 이어서 같은 노트북 슬라이드에서 「이 슬라이드로 동영상 만들기」 → 생성·재생 확인.
- [ ] **Step 3:** 시험 노트북 삭제. WORK_STATUS에 결과·미실행 항목 기록. 신산님 시청 평가 요청.
