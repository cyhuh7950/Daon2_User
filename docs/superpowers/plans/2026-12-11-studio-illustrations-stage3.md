# 스튜디오 삽화(디자인 3단계) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 사용자가 이미지 생성 모델을 연결하면 스튜디오 슬라이드·동영상을 「편집형 + 삽화」로 만들 수 있게 한다(글은 편집 가능, 그림은 삽화·배경).

**Architecture:** 공급자 연결에 `image_generation` 능력을 실제로 연다. 이미지 어댑터(Gemini `generateContent` + 시험용 가짜)를 `studio_image_generation.py`에 둔다. 슬라이드 생성기는 계획을 만든 뒤 그림 넣을 장을 고르고, LLM에게 장별 그림 설명을 받아 장별로 동시에 그린다. 필요하면 그림을 검사한 뒤 PPTX(표지·장 구분은 오른쪽 그림, 나머지는 옅은 배경)에 넣는다. 그림은 리비전 자산(`json` 한 묶음)으로 저장해 내보내기·편집 뒤 다시 그리기·동영상이 같은 그림을 쓴다. 그림이 실패해도 기본 방식으로 완성한다(사용자 설정이 「멈춤」이면 실패).

**Tech Stack:** Python 3 / FastAPI / Postgres(마이그레이션 0093), python-pptx 렌더러(`authoring/pptx_*`), Pillow, React(`packages/ui/src`), Node test.

**Spec:** `docs/superpowers/specs/2026-12-10-slide-video-design-design.md` (§3, §5.4~5.6, §5.8, §6, §8.1·8.4·8.6). 그림형은 4단계, 회사 양식은 5단계라 이번 범위가 아니다.

## Global Constraints

- 이미지 모델 연결은 사용자 선택이다. 연결하지 않은 사용자에게 연결을 강요하거나 매번 묻지 않는다(§2 실패 기준).
- 이미지 모델이 없으면 「기본」만 고를 수 있다. 「편집형 + 삽화」는 회색으로 두고, 이유는 ⓘ 「이미지 생성 모델 연결 필요」에 적는다(§3, PMO 디자인 표준 §8.1: 만든 기능은 늘 보이고, 못 쓸 때는 회색+ⓘ).
- 편집형 그림 요청에는 「그림 안에 글자·숫자·로고·실존 인물을 넣지 말 것」을 반드시 넣는다(§5.5).
- 그림 호출이 실패하거나 외부 전송이 막혀도 결과물은 완성한다. 단 사용자 설정 「그림 실패 시 = 실패로 표시하고 멈춤」이면 `ILLUSTRATION_FAILED`로 끝낸다(§2·§3).
- 「그림 없이 완성」이면 결과에 「n장은 그림 없이 만들었습니다」를 알린다(§3).
- 생성 전에 그림 수와 예상 호출 수를 보여 준다(§3·§6).
- 사용자 기본값: 표현 방식 기본, 화풍 깔끔한 일러스트, 그림 넣을 장 표지·장 구분만, 그림 실패 시 그림 없이 완성, 그림 검사 켬, 상한은 사용자 숫자이고 조직 관리자 최대값 이내(§3 표). 관리자 최대값의 기본은 20.
- 그림은 장별로 동시에 요청하고(동시 4개), 진행 문구는 「그림 k/n」으로 한다(§6).
- 생성 정보(공급자·모델·연결·화풍·요청 문구)를 `generated_with.illustration`에 남긴다(§5.8).
- 비밀값은 기존 자격 증명 저장소에만 둔다. 키를 로그나 출력에 남기지 않는다(§6).
- 화면 본문에 설명문을 쓰지 않는다. 설명은 ⓘ에, 상태는 짧은 말로 쓴다(PMO 디자인 표준 §7·§8).
- 새 화면 문구는 `studio-view-messages.ko.js`(또는 해당 화면의 messages 파일) 카탈로그 키로 넣는다.

## Review Focus

1. 이미지 모델 응답이 크다(base64 PNG 수 MB). 기존 2 MiB 응답 한도에 걸려 모든 그림이 실패하면 안 된다. 어댑터 응답 한도는 20 MiB(작업 2 시험).
2. 사용자가 슬라이드 헤드라인을 편집해 새 리비전이 생겨도 그림이 사라지면 안 된다. 그림 묶음을 새 리비전으로 옮긴다(작업 6 시험).
3. 외부 전송 정책이 이미지 공급자 주소를 막으면 재시도(dead letter)로 빠지지 않고, 그림 없이 완성하고 경고를 남긴다(작업 5 시험).
4. 동영상을 「이 슬라이드로 동영상 만들기」로 만들면 슬라이드의 그림을 다시 쓰고, 그림을 다시 그리지 않는다(호출 0, 작업 6 시험).
5. 카탈로그 새로고침이 이미지 모델의 `image_generation`을 `text_generation`으로 덮어쓰면 안 된다(작업 1 시험).

## File Structure

| 파일 | 책임 |
|---|---|
| `services/api/migrations/versions/0093_studio_illustrations.(py|sql|_downgrade.sql)` | 기존 이미지 모델 능력 보정, 사용자 그림 설정 표, 조직 그림 정책 표 |
| `services/api/src/daon2_user_api/provider_catalog.py`, `provider_connection_adapters.py`, `provider_connection_admin.py`, `workspace_model_defaults.py` | `image_generation` 감지·관리자 보정·기본 모델 선택·resolve |
| `services/api/src/daon2_user_api/studio_image_generation.py` (새 파일) | `ImageClient` 규약, Gemini 어댑터, 가짜 어댑터, 연결 해석·외부 전송 확인 |
| `services/api/src/daon2_user_api/studio_image_settings.py` (새 파일) | 사용자 그림 설정·조직 최대값 읽기/쓰기와 검증 |
| `services/api/src/daon2_user_api/studio_illustrations.py` (새 파일) | 그림 넣을 장 고르기, 그림 설명 요청, 동시 그리기·검사·재시도, 그림 묶음 자산 만들기·읽기 |
| `services/api/src/daon2_user_api/authoring/pptx_layouts.py`, `authoring/pptx_render.py` | 장 사양의 `illustration`(PNG bytes)을 표지·장 구분 오른쪽 그림, 나머지 옅은 배경으로 넣기 |
| `studio_v2_types.py`, `studio_v2_routes.py`, `studio_generators.py`, `studio_video.py`, `studio_v2_postgres.py`, `studio_v2_worker.py`, `studio_slide_render.py`, 내보내기 경로 | 설정 스키마·`/types` 덧씌움·생성 연결·자산 저장/이월 |
| `runtime.py` | 그림 설정 API 경로 |
| `packages/ui/src/studio-dialogs.jsx`, `studio-panel.jsx`, `studio-panel-model.js`, outline review 컴포넌트, `studio-viewers.jsx`, 설정 화면, 관리자 화면, `provider-settings-workspace.jsx`, messages 파일 | 화면 |

---

### Task 1: `image_generation` 능력 열기

**Files:**
- Create: `services/api/migrations/versions/0093_studio_illustrations.py`, `.sql`, `_downgrade.sql` (이 작업에서는 능력 보정 UPDATE만 넣고, 작업 3이 같은 파일에 표를 더한다)
- Modify: `provider_catalog.py`, `provider_connection_adapters.py:752`, `provider_connection_admin.py:290`, `workspace_model_defaults.py:30-39`, 준비 검사 허용 리비전 목록(0092를 허용하는 곳과 같은 곳)에 0093
- Modify: `packages/ui/src/provider-settings-workspace.jsx` (기본 모델 선택에 「이미지 생성」 칸)
- Test: `services/api/tests/test_provider_catalog.py`, `test_provider_connection_adapters.py`, `test_workspace_model_defaults.py`, `test_provider_connection_admin.py`, Node `provider-settings-workspace` 시험

**Interfaces:**
- Produces: `provider_catalog.image_capabilities(model_id: str) -> tuple[str, ...]`. 모델 이름이 `gemini-*-image*`, `*-image-preview`, `imagen-*`이면 `("image_generation",)`, 아니면 `()`. 앞의 `models/` 접두사는 무시한다.
- Produces: `workspace_model_defaults`의 활성 능력에 `"image_generation"` 추가(공급자 집합은 `text_generation`과 같다. Gemini가 CUSTOM으로 연결되기 때문이다). `resolve(context, "image_generation", connection_id=..., model_id=...)`가 `ResolvedModel`을 낸다.
- Produces: 관리자 `PATCH .../capabilities`가 `image_generation`을 받는다(`_ADMIN_CAPABILITIES`에 추가). 사람이 고친 값은 `override_applied`로 새로고침에서 지켜진다.

- [ ] **Step 1: 실패하는 시험 쓰기**
  - `test_image_capabilities_detects_gemini_image_models`: `image_capabilities("models/gemini-3-pro-image") == ("image_generation",)`, `image_capabilities("gemini-2.5-flash-image") == ("image_generation",)`, `image_capabilities("imagen-4.0-generate-001") == ("image_generation",)`, `image_capabilities("gemini-2.5-flash") == ()`.
  - `test_listed_unprobed_image_model_saved_with_image_generation`: `verify_models_or_listed`에서 챗 확인이 `PROVIDER_PROBE_RESPONSE_INVALID`로 실패하고 목록에는 있는 `gemini-3-pro-image`가 `reported_capabilities == ("image_generation",)`로 저장된다.
  - `test_openai_compatible_catalog_does_not_label_image_model_as_text`: `_from_openai_compatible`가 `gemini-3-pro-image`에 `("image_generation",)`을 준다(`text_generation` 아님). Review Focus 5.
  - `test_admin_can_set_image_generation_capability`: 관리자 보정이 `image_generation`을 받아 `effective_capabilities`에 쓰고 `override_applied=True`.
  - `test_resolve_image_generation_default`: 워크스페이스 기본 모델을 `image_generation`으로 저장할 수 있고, `resolve`가 그 연결의 키로 `ResolvedModel`을 낸다(개인 연결이면 사용자 키).
  - 마이그레이션 시험(기존 마이그레이션 시험 방식): 0093 UPDATE는 `cardinality(effective_capabilities)=0`이고 이름이 위 규칙에 맞는 행만 `{image_generation}`으로 바꾸고, `override_applied` 행은 건드리지 않는다.
- [ ] **Step 2: 시험이 실패하는지 확인**
  - Run: `cd services/api && PYTHONPATH="src;tests" .venv/Scripts/python.exe -m pytest -q -p no:cacheprovider -k "image_capabilities or image_generation" tests`
  - Expected: FAIL. 함수가 없거나 능력이 다르다.
- [ ] **Step 3: 구현**
  - 감지는 `image_capabilities` 하나로 하고, `verify_models_or_listed`와 `_from_openai_compatible`(그리고 `from_verified_text_models`) 두 곳에서 쓴다.
  - 화면: 기본 모델 칸에 「이미지 생성」을 더한다. 선택지는 「연결 안 함」과 `effective_capabilities`에 `image_generation`이 있는 모델들이고, 기본은 「연결 안 함」이다. 채팅 모델 선택지에는 섞지 않는다.
- [ ] **Step 4: 시험 통과 확인.** Step 2 명령과 Node 시험 `node --test scripts/tests/<provider-settings 관련 시험>`이 모두 PASS.
- [ ] **Step 5: 커밋.** `feat(provider): image_generation 능력 감지·관리자 보정·기본 모델 선택`

### Task 2: 이미지 어댑터 (Gemini + 가짜)

**Files:**
- Create: `services/api/src/daon2_user_api/studio_image_generation.py`
- Test: `services/api/tests/test_studio_image_generation.py`

**Interfaces:**
- Consumes: 작업 1의 `resolve(context, "image_generation", ...)`, `StudioEgressGate.authorize(context, model, size_bytes)`.
- Produces:
  - `class ImageClient(Protocol)`. 메서드 두 개:
    - `draw(prompt: str, *, aspect: str = "16:9", timeout_s: int = 120) -> bytes`: PNG를 낸다.
    - `inspect(png: bytes, question: str, *, timeout_s: int = 60) -> Mapping[str, Any] | None`: JSON을 내고, 검사를 못 하는 공급자면 `None`.
  - `class ImageUnavailable(Exception)`: `code: str`. 연결 없음, 외부 전송 거부, 공급자 오류, 응답 이상을 모두 이것으로 올린다.
  - `class StudioImageService`. 생성자는 `(resolver, gate, *, transport=None, fake=False)`. 메서드 두 개:
    - `available(context) -> tuple[bool, bool]`: (그리기 가능, 검사 가능).
    - `client(context) -> ImageClient`: 연결이 없거나 거부되면 `ImageUnavailable`.
  - `GeminiImageClient`: 연결 `base_url`의 호스트가 `generativelanguage.googleapis.com`일 때 쓴다.
    - 주소: `https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent`. 모델 이름의 `models/` 접두사는 뺀다.
    - 헤더: `x-goog-api-key`.
    - 본문: `{"contents":[{"parts":[{"text": prompt}]}], "generationConfig":{"responseModalities":["IMAGE"],"imageConfig":{"aspectRatio": aspect}}}`.
    - 응답의 `candidates[0].content.parts[*].inlineData.data`(base64)를 PNG로 바꾼다. Pillow로 열어 PNG로 다시 저장한다.
    - `inspect`는 같은 엔드포인트에 `inlineData` 이미지와 질문을 보내고, `responseMimeType: application/json`으로 받는다.
  - 기타 공급자: 지원하지 않으면 `ImageUnavailable("IMAGE_PROVIDER_UNSUPPORTED")`.
  - `FakeImageClient`: Pillow로 요청 문구의 해시 색 그라데이션과 도형을 그린다. 글자는 넣지 않는다. 결과는 결정적이다. `inspect`는 `{"has_text": false, "has_numbers_or_logos": false}`. 환경변수 `DAON_STUDIO_FAKE_IMAGE=1`이면 `available`이 (True, True)이고 연결 없이 가짜를 쓴다.
  - HTTP 응답 한도 `MAX_IMAGE_RESPONSE_BYTES = 20 * 1024 * 1024`. 리다이렉트는 따르지 않는다. 기존 `UrlLibDocumentUnderstandingTransport`를 쓰지 않고 이 파일 안에 작은 전송 함수를 둔다(헤더와 한도가 달라서다).

- [ ] **Step 1: 실패하는 시험 쓰기**(가짜 전송으로)
  - `test_gemini_draw_posts_generate_content_with_goog_key`: 주소·헤더(`x-goog-api-key`, `Authorization` 없음)·본문의 `responseModalities == ["IMAGE"]`와 `aspectRatio == "16:9"`를 단언한다. 응답 base64가 PNG bytes로 돌아온다.
  - `test_gemini_large_response_under_20mib_ok_and_over_rejected`: 응답 3 MiB는 성공하고, 21 MiB는 `ImageUnavailable("IMAGE_RESPONSE_TOO_LARGE")`. Review Focus 1.
  - `test_gemini_no_image_part_raises`: 글만 온 응답은 `ImageUnavailable("IMAGE_RESPONSE_INVALID")`.
  - `test_egress_denied_raises_image_unavailable_with_reason`: 게이트가 `EGRESS_DESTINATION_DENIED`를 내면 `client()`가 같은 코드의 `ImageUnavailable`을 올린다.
  - `test_no_image_default_means_unavailable`: 워크스페이스 기본 이미지 모델이 없으면 `available() == (False, False)`.
  - `test_fake_client_deterministic_png`: 같은 문구는 같은 bytes이고, PNG 크기는 1376×768이다.
- [ ] **Step 2: 실패 확인.** Run `pytest -q tests/test_studio_image_generation.py`. Expected: FAIL(모듈 없음).
- [ ] **Step 3: 구현.** 키는 `ResolvedModel.credential_text()`로만 얻고, 로그·예외 메시지에 넣지 않는다.
- [ ] **Step 4: 통과 확인.** 같은 명령이 PASS.
- [ ] **Step 5: 커밋.** `feat(studio): 이미지 생성 어댑터(Gemini generateContent·시험용 가짜)`

### Task 3: 사용자 그림 설정과 조직 최대값

**Files:**
- Modify: `0093_studio_illustrations.*` (표 두 개 추가)
- Create: `services/api/src/daon2_user_api/studio_image_settings.py`
- Modify: `runtime.py` (경로), 설정 화면 UI, 관리자 화면 UI, messages
- Test: `services/api/tests/test_studio_image_settings.py`, 해당 Node 화면 시험

**Interfaces:**
- 표 `user_studio_image_preferences`:
  - 열: `tenant_id`, `actor_id`, `on_failure text CHECK in ('skip','stop') default 'skip'`, `inspect boolean default true`, `max_images int CHECK 1..200 default 10`, `updated_at`.
  - PK: (tenant_id, actor_id).
- 표 `studio_image_policy`:
  - 열: `tenant_id PK`, `max_images int CHECK 1..200 default 20`, `updated_at`, `updated_by`.
- Produces: `studio_image_settings.effective(store, *, tenant_id, actor_id) -> ImageSettings`. `ImageSettings`는 `on_failure: str, inspect: bool, max_images: int, org_max: int`이다. `max_images`는 `min(사용자 값, org_max)`이고, 행이 없으면 기본값을 쓴다.
- 경로:
  - `GET/PUT /api/v1/preferences/studio-image`: 본문 `{on_failure, inspect, max_images}`. 모르는 키는 400이다. `max_images`가 org_max를 넘으면 `STUDIO_IMAGE_LIMIT_EXCEEDED` 400을 낸다.
  - `GET/PATCH /api/v1/admin/studio-image-policy`: 본문 `{max_images}`. 관리자 권한 확인 방식은 `system_provider_health_settings` 경로와 같다.
- 화면:
  - 사용자 「설정」에 「그림」 묶음을 둔다. 항목은 그림 실패 시(그림 없이 완성/실패로 멈춤), 그림 검사(켬/끔, ⓘ 「검사할 때마다 호출 비용이 듭니다」), 한 번에 그릴 그림 상한(숫자, 최대 org_max, ⓘ 「조직 최대 n장」)이다.
  - 관리자 화면에 「그림 상한(조직 최대)」 숫자 하나를 둔다.

- [ ] **Step 1: 실패하는 시험 쓰기**
  - `test_effective_defaults_without_rows`: `ImageSettings("skip", True, 10, 20)`.
  - `test_user_max_clamped_to_org_max`: org 5, user 10이면 `max_images == 5`.
  - `test_put_rejects_unknown_key_and_over_org_max`: 400 코드 두 가지를 단언한다.
  - `test_admin_patch_requires_admin`: 일반 사용자는 403이다.
  - 마이그레이션 시험: 표·CHECK·기본값이 있다.
- [ ] **Step 2: 실패 확인.** `pytest -q tests/test_studio_image_settings.py` → FAIL.
- [ ] **Step 3: 구현.**
- [ ] **Step 4: 통과 확인.** 같은 명령과 화면 Node 시험이 PASS.
- [ ] **Step 5: 커밋.** `feat(settings): 사용자 그림 설정·조직 그림 상한`

### Task 4: 스튜디오 설정 스키마·가능 여부·만들기 창

**Files:**
- Modify: `studio_v2_types.py` (slides·video_overview), `studio_v2_routes.py` (`/types` 덧씌움), `studio-dialogs.jsx`, `studio-panel.jsx`, `studio-panel-model.js`, messages
- Test: `test_studio_v2_types.py`, `test_studio_v2_routes.py`(있는 것), Node `studio-dialogs`/`studio-panel-react` 시험

**Interfaces:**
- 설정 키(slides, video_overview 공통):
  - `expression`: `basic|editable`, 기본 `basic`.
  - `art_style`: `clean|watercolor|whiteboard|brand|custom`, 기본 `clean`.
  - `art_style_custom`: 문자열, 최대 200자, `art_style=custom`일 때만 쓴다.
  - `illustrate`: `cover_section|all|pick`, 기본 `cover_section`.
  - `from_slides_output_id`가 있는 동영상에는 넣지 않는다. 클라이언트가 보내도 서버가 지운다. 슬라이드의 그림을 다시 쓰기 때문이다.
- `/types` 응답에 `illustration: {available: bool, inspect_available: bool, max_images: int}`를 더한다. 계산은 작업 2 `available()`와 작업 3 `effective()`로 한다.
- `editable`인데 `available`이 아니면 enqueue를 `STUDIO_IMAGE_MODEL_REQUIRED` 409로 거부한다.
- 만들기 창:
  - 「표현 방식」: 기본 / 편집형 + 삽화. 못 쓰면 회색이고 ⓘ 「이미지 생성 모델 연결 필요」.
  - 「편집형」일 때만 다음을 보인다:
    - 「화풍」: 깔끔한 일러스트 / 수채화 / 화이트보드 / 테마 색. `brand`는 회사 양식이 5단계라 지금은 「테마 색」으로 표시한다.
    - 「직접 입력」 칸.
    - 「그림 넣을 장」: 표지·장 구분만 / 모든 장 / 장마다 고르기.
    - 짧은 상태 「그림 최대 n장 · 호출 최대 m회」.
  - 「장마다 고르기」를 고르면 「만들기 전에 구성 확인」을 켜고 회색으로 고정한다. 이유는 ⓘ에 적는다.
- 그림 수·호출 수 계산은 `studio-panel-model.js`의 `illustrationEstimate({illustrate, length, maxImages, inspect}) -> {images, calls}`.
  - `images = min(maxImages, illustrate === "all" || illustrate === "pick" ? LENGTH_SLIDES[length] : 1 + sectionGuess)`.
  - `LENGTH_SLIDES = {short:6, normal:10, long:16}`(서버 `SlidesGenerator.LENGTHS`와 같은 값, 장 구분은 최대 장 수의 1/3로 어림).
  - `calls = images * (inspect ? 2 : 1)`. 실패 시 다시 그리기는 최대 1회 더해질 수 있어서 ⓘ에 적는다.
- 마지막 선택 기억: 새로 만들 때 패널 목록에서 같은 유형의 가장 최근 산출물 `settings`의 `expression`·`art_style`·`art_style_custom`·`illustrate`로 채운다. 다시 만들기 채움도 같은 키를 쓴다.

- [ ] **Step 1: 실패하는 시험 쓰기**
  - Python:
    - `test_slides_schema_accepts_illustration_settings`.
    - `test_art_style_custom_over_200_rejected`.
    - `test_types_overlay_reports_illustration_availability`(가짜 서비스로 available True/False).
    - `test_enqueue_editable_without_image_model_409`.
    - `test_from_slides_video_drops_illustration_settings`.
  - Node:
    - `illustrationEstimate` 값 단언(`{illustrate:"all", length:"long", maxImages:10, inspect:true}` → `{images:10, calls:20}`).
    - 이미지 모델이 없을 때 「편집형 + 삽화」가 disabled이고 ⓘ가 있다.
    - 「장마다 고르기」 선택 시 구성 확인 체크가 켜지고 disabled다.
    - 지난 산출물 설정으로 채워진다.
- [ ] **Step 2: 실패 확인.** Python과 Node 명령 모두 FAIL.
- [ ] **Step 3: 구현.**
- [ ] **Step 4: 통과 확인.**
- [ ] **Step 5: 커밋.** `feat(studio): 표현 방식·화풍·그림 넣을 장 설정과 만들기 창`

### Task 5: 삽화 만들기 (장 고르기·설명·그리기·검사·실패 처리)

**Files:**
- Create: `services/api/src/daon2_user_api/studio_illustrations.py`
- Test: `services/api/tests/test_studio_illustrations.py`

**Interfaces:**
- Consumes: 작업 2 `StudioImageService`/`ImageClient`/`ImageUnavailable`, 작업 3 `ImageSettings`.
- Produces:
  - `select_slides(slides: Sequence[Mapping], mode: str, picked: Sequence[int] | None) -> list[int]`.
    - `cover_section`: visual이 `cover`·`section`인 장.
    - `all`: 모든 장.
    - `pick`: `picked` 그대로. 범위 밖 번호는 버린다.
  - `prompt_request(slides, indexes, *, style: str, custom: str) -> StudioPrompt`.
    - LLM 스키마: `{"illustrations":[{"index": int, "prompt": str}]}`. prompt는 영어 400자 이내다.
    - 지시문에 고정할 것:
      - 「그림 안에 글자·숫자·로고·실존 인물 금지」
      - 「장의 주제를 상징하는 장면·사물」
      - 화풍 문구. 화풍 문구는 `STYLE_TEXT = {"clean": "clean flat vector illustration, soft colors", "watercolor": "soft watercolor illustration", "whiteboard": "hand-drawn whiteboard marker sketch", "brand": "flat illustration using navy #1F3A5F and teal #2A9D8F palette"}`이고, `custom`은 사용자 문구를 그대로 쓴다.
  - `draw_all(client: ImageClient, items: list[tuple[int, str]], *, inspect: bool, progress: Callable[[int, int], None], cancel_check) -> DrawResult`.
    - `DrawResult`는 `images: dict[int, bytes]`, `missing: list[int]`, `calls: int`, `last_error: str | None`.
    - 동시 `MAX_PARALLEL = 4`, 장마다 `timeout_s=120`.
    - 매 그림 뒤에 `progress(k, n)`을 부른다. 생성기가 이것을 「그림 k/n」 진행으로 바꾼다.
    - 검사: `inspect` 결과의 `has_text` 또는 `has_numbers_or_logos`가 참이면 한 번 다시 그린다. 그래도 실패하면 그 장은 missing이다. 검사가 `None`(못 함)이면 통과로 본다.
  - `apply_failure_policy(result: DrawResult, total: int, on_failure: str) -> list[dict]`.
    - missing이 있고 `on_failure == "stop"`이면 `StudioError("ILLUSTRATION_FAILED", 502)`를 올린다. 이 코드는 재시도하지 않는다. `studio_v2_worker.RETRYABLE`에 넣지 않는다.
    - `skip`이면 `[{"code": "ILLUSTRATIONS_MISSING", "path": "", "count": len(missing)}]`(missing이 없으면 빈 목록).
  - 상한: 고른 장 수가 `ImageSettings.max_images`를 넘을 때 동작.
    - 구성 확인을 거치지 않았으면 생성기는 구성 확인 상태로 멈춘다(작업 6). §8.6 「넘칠 때만 묻는다」.
    - 구성 확인 화면에서 고른 선택(`앞의 n장만`/`직접 고르기`/`그대로 진행`)을 따른다. `그대로 진행`은 org_max까지만 허용한다.

- [ ] **Step 1: 실패하는 시험 쓰기**(가짜 ImageClient로)
  - `test_select_slides_modes`: cover/section 선택, all, pick 범위 밖 제거.
  - `test_prompt_forbids_text_numbers_logos_people`: 지시문에 금지 문구와 화풍 문구가 있다.
  - `test_draw_all_parallel_progress_counts`: 5장이면 progress가 (1,5)…(5,5)를 모두 받고 `calls == 5`.
  - `test_inspect_failure_redraws_once_then_missing`: 첫 검사 has_text=True, 다시 그린 것도 True면 missing [i], calls 4(그리기 2·검사 2).
  - `test_failure_policy_skip_warns_count_and_stop_raises`.
  - `test_egress_block_becomes_missing_not_retry`: `client()`가 `ImageUnavailable("EGRESS_DESTINATION_DENIED")`이면 모든 장이 missing이고 `last_error`가 그 코드다. 예외가 생성기 밖으로 새지 않는다. Review Focus 3.
  - `test_cancel_check_stops_drawing`.
- [ ] **Step 2: 실패 확인.** `pytest -q tests/test_studio_illustrations.py` → FAIL.
- [ ] **Step 3: 구현.**
- [ ] **Step 4: 통과 확인.**
- [ ] **Step 5: 커밋.** `feat(studio): 삽화 장 고르기·그림 설명·동시 그리기·검사·실패 처리`

### Task 6: 렌더러·생성기·자산 연결

**Files:**
- Modify: `authoring/pptx_layouts.py` (`_cover`, `_section`, 공통 배경), `authoring/pptx_render.py`, `studio_slide_render.py`, `studio_generators.py` (`SlidesGenerator`), `studio_video.py` (`VideoOverviewGenerator`), `studio_video_frames.py`, `studio_v2_postgres.py` (`add_revision` 허용 kind에 `json`, `_attach_edit_assets` 이월, `slides_for_video`), 내보내기(PPTX) 경로, `studio_v2_worker.py` (서비스 주입), outline review UI
- Test: `test_pptx_layouts.py`, `test_studio_v2_generation.py`, `test_studio_video.py`, `test_studio_v2_postgres*.py`, Node outline review 시험

**Interfaces:**
- 장 사양에 선택 키 `illustration: bytes` 추가. 저장 본문(content_json)에는 넣지 않고, 렌더 직전에 그림 묶음에서 채운다.
  - `_cover`·`_section`: 글 폭을 `ctx.w * 0.55`로 줄이고, 오른쪽 `ctx.w * 0.40` 영역에 그림을 비율 유지(넘치면 자름)로 넣는다.
  - 그 밖의 장: 그림을 슬라이드 전체 배경으로 맨 뒤에 넣고 `<a:alphaModFix amt="12000"/>`로 옅게 한다.
  - 넘침 검사는 줄어든 글 폭으로 한다.
- 그림 묶음 자산(`studio_illustrations.py`):
  - `pack_illustrations(images: dict[int, bytes], meta: dict) -> bytes`: JSON `{"version":1,"images":{"<index>": "<base64>"},"meta":meta}`.
  - `unpack_illustrations(blob: bytes | None, slide_count: int) -> dict[int, bytes]`: 장 수 범위 밖 번호는 버린다.
  - 자산 kind `json`, content_type `application/json`. `add_revision` 허용 kind에 `json`을 더한다(DB CHECK에 이미 있음). 32 MiB를 넘으면 그림을 뒤에서부터 빼서 맞추고, 뺀 수만큼 `ILLUSTRATIONS_MISSING`에 더한다.
- `SlidesGenerator`(`editable`일 때만 동작):
  - 순서: `fit_plan` 뒤에 `select_slides`, 그다음 상한 확인. 넘치고 구성 확인 전이면 `_outline_review` 봉투에 `illustration_choice` 필드를 더하고 멈춘다.
  - 이어서 진행: 그림 설명(`prompt_request`, LLM 1회), `ctx.progress(86~89, "그림 k/n")`, `draw_all`, `apply_failure_policy` 순서다. 그다음 장 사양에 그림을 채워 `deck_pptx`·`preview_strip`을 만든다.
  - 자산에 그림 묶음을 더한다.
  - `generated_with["illustration"] = {provider, model, connection, style, prompts: [최대 40개, 각 400자]}`.
- 구성 확인 화면(UI):
  - `illustrate=pick`이면 장마다 「그림」 체크를 둔다. 확정하면 confirmed_outline 항목에 `illustrate: true`.
  - `illustration_choice`가 있으면 「그림 n장 > 상한 m장」과 세 가지 선택지(앞의 m장만 / 직접 고르기 / 그대로 진행, 마지막은 조직 최대 이내일 때만 켬)를 보인다.
- 편집 뒤 다시 그리기(`_attach_edit_assets`): 이전 리비전의 `json` 그림 묶음을 새 리비전으로 복사하고, 그 그림으로 미리보기를 다시 그린다. Review Focus 2.
- PPTX 내보내기·`slides_for_video`·`VideoOverviewGenerator`:
  - 고정된 리비전의 그림 묶음을 읽어 장 사양에 채운다.
  - 슬라이드에서 만든 동영상은 그림을 다시 그리지 않는다. Review Focus 4.
- 단독 동영상:
  - `editable`이면 장면에 같은 방식으로 그림을 그린다(장면 = 슬라이드 계획 형식).
  - 그림 묶음을 동영상 리비전 자산으로 저장한다. 동영상 리비전은 mp4와 json 둘을 갖는다.

- [ ] **Step 1: 실패하는 시험 쓰기**
  - `test_cover_with_illustration_has_picture_and_narrower_title`: 표지 슬라이드 XML에 `p:pic`이 하나 있고, 제목 상자 폭이 `ctx.w*0.55` 이하다.
  - `test_content_slide_illustration_is_faded_background`: 맨 뒤 도형이 `p:pic`이고 `alphaModFix amt="12000"`이 있다.
  - `test_slides_editable_draws_selected_and_stores_bundle`: 가짜 이미지 서비스로 표지·장 구분 수만큼 그리고, 자산에 `json` 묶음과 `generated_with.illustration`이 있다.
  - `test_slides_basic_makes_no_image_calls`: 가짜 서비스 호출 0.
  - `test_over_cap_pauses_for_outline_review_with_choice`: 고른 장 12, 상한 10이면 outline_review에 `illustration_choice: {"wanted": 12, "max": 10, "org_max": 20}`.
  - `test_missing_illustrations_warns_and_still_completes`: 전부 실패해도 완성되고 `ILLUSTRATIONS_MISSING count == n`.
  - `test_edit_revision_carries_illustration_bundle`: 편집 리비전에 같은 json 자산이 있다. Review Focus 2.
  - `test_video_from_slides_reuses_bundle_no_draw`: 슬라이드에서 만든 동영상은 가짜 서비스 호출 0이고, 장면 그림에 그림이 들어간다. Review Focus 4.
  - `test_bundle_over_32mib_trimmed_with_warning`.
  - Node: pick 체크 확정 시 confirmed_outline 항목 `illustrate: true`, 상한 초과 선택지 3개와 「그대로 진행」 disabled 조건.
- [ ] **Step 2: 실패 확인.**
- [ ] **Step 3: 구현.** 실제 soffice 변환에서 `alphaModFix`가 PNG에 반영되는지 컨테이너(WSL docker 또는 ysna)에서 한 번 확인한다. 반영되지 않으면 Pillow로 그림 자체를 옅게 만든 뒤 넣고, 그 결정을 ledger에 Ruling으로 남긴다.
- [ ] **Step 4: 통과 확인.** 관련 Python·Node 시험 PASS.
- [ ] **Step 5: 커밋.** `feat(studio): 삽화를 슬라이드·동영상에 넣고 그림 묶음을 저장·이월`

### Task 7: 결과 화면 알림

**Files:**
- Modify: `studio-viewers.jsx`, messages
- Test: Node `studio-viewers` 시험

**Interfaces:**
- `ILLUSTRATIONS_MISSING` 경고가 있으면 결과 머리에 짧은 상태 「그림 없음 n장」과 ⓘ를 둔다.
  - ⓘ 문구: 「n장은 그림 없이 만들었습니다」 + 원인 코드가 있으면 짧은 이유(외부 전송 정책/연결 오류/검사 실패).
  - 원인 코드는 경고의 `reason` 필드다. 작업 5의 경고에 `reason: last_error`를 더한다.
- `generated_with.illustration`이 있으면 「프롬프트 및 소스 보기」에 그림 공급자·모델·화풍을 보인다.

- [ ] **Step 1: 실패하는 시험.** 경고 count 3이면 「그림 없음 3장」과 ⓘ 문구, 경고가 없으면 표시가 없다.
- [ ] **Step 2: 실패 확인.**
- [ ] **Step 3: 구현.**
- [ ] **Step 4: 통과 확인.**
- [ ] **Step 5: 커밋.** `feat(ui): 그림 없이 만든 장 수 알림`

### Task 8: 전체 시험·배포·실서버 확인

- [ ] API 전체 시험을 돌린다. 알려진 실패 5건(+작업 폴더 node_modules 없을 때 next-launcher) 외에 새 실패가 없어야 한다. Node 관련 시험도 돌린다.
- [ ] 병합·ysna 배포는 신산님 승인 뒤에 한다. 서비스는 api, studio-v2-worker, web이고 마이그레이션 0093이 있다. 배포 직전 롤백 태그를 남긴다. 0093 되돌리기 SQL이 있는지 확인한다.
- [ ] 실서버 확인(내가 직접):
  1. 관리자 화면에서 신산님 Gemini 그림 모델에 `image_generation`이 보이는지 본다. 워크스페이스 기본 「이미지 생성」에 그 모델을 고른다.
  2. 시험 노트북에서 슬라이드를 「편집형 + 삽화」, 표지·장 구분만으로 만든다. 그림이 들어갔는지, 그림 안에 글자가 없는지 보고, PPTX를 내려받아 그림과 글 편집 가능 여부를 확인한다.
  3. 헤드라인을 편집해도 그림이 남는지 본다.
  4. 「이 슬라이드로 동영상 만들기」 결과 장면에 그림이 있는지, 그림 호출이 0인지 본다.
  5. 상한을 2로 줄이고 「모든 장」으로 만들어 구성 확인의 상한 선택이 뜨는지 본다.
  6. 그림 모델 기본을 「연결 안 함」으로 되돌려 「편집형」이 회색+ⓘ인지 본다. 끝나면 신산님 원래 설정으로 복원한다.
  7. 시험 노트북을 삭제하고 WORK_STATUS에 기록한다.
