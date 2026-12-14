import threading

import pytest

from daon2_user_api.studio_illustrations import (
    MAX_PARALLEL, STYLE_TEXT, DrawResult, apply_cap, apply_failure_policy, draw_all, draw_with_service,
    prompt_request, select_slides)
from daon2_user_api.studio_image_generation import ImageUnavailable
from daon2_user_api.studio_image_settings import ImageSettings
from daon2_user_api.studio_workspace import StudioError

SLIDES = [{"visual": "cover", "headline": "표지", "items": []}, {"visual": "cards", "headline": "내용", "items": []},
          {"visual": "section", "headline": "절", "items": []}]


class Fake:
    def __init__(self, verdicts=None, fail=None):
        self.verdicts = verdicts or []
        self.fail = fail
        self.draws = 0
        self.inspects = 0
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0

    def draw(self, prompt, *, aspect="16:9", timeout_s=120):
        with self.lock:
            self.draws += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            if self.fail:
                raise ImageUnavailable(self.fail)
            return b"png:" + prompt.encode()
        finally:
            with self.lock:
                self.active -= 1

    def inspect(self, png, question, *, timeout_s=60):
        with self.lock:
            self.inspects += 1
        return self.verdicts.pop(0) if self.verdicts else None


def _noop():
    return None


def test_select_slides_modes():
    assert select_slides(SLIDES, "cover_section", None) == [0, 2]
    assert select_slides(SLIDES, "all", None) == [0, 1, 2]
    assert select_slides(SLIDES, "pick", [2, 9, -1, 1, 2]) == [2, 1]


def test_prompt_forbids_text_numbers_logos_people():
    request = prompt_request(SLIDES, [0, 2], style="watercolor", custom="")
    assert "그림 안에 글자·숫자·로고·실존 인물 금지" in request.system
    assert "장의 주제를 상징하는 장면·사물" in request.system
    assert STYLE_TEXT["watercolor"] in request.system
    assert "[0] 표지" in request.user and "[2] 절" in request.user and "[1]" not in request.user
    assert "illustrations" in request.json_schema["properties"]
    assert "my own style" in prompt_request(SLIDES, [0], style="custom", custom="my own style").system


def test_draw_all_parallel_progress_counts():
    client, seen = Fake(), []
    result = draw_all(client, [(i, f"p{i}") for i in range(5)], inspect=False,
                      progress=lambda k, n: seen.append((k, n)), cancel_check=_noop)
    assert seen == [(i, 5) for i in range(1, 6)]
    assert result.calls == 5 and result.missing == [] and sorted(result.images) == [0, 1, 2, 3, 4]
    assert client.peak <= MAX_PARALLEL


def test_inspect_failure_redraws_once_then_missing():
    flagged = {"has_text": True, "has_numbers_or_logos": False}
    client = Fake([flagged, flagged])
    result = draw_all(client, [(3, "p")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert result.missing == [3] and result.calls == 4 and client.draws == 2 and client.inspects == 2


def test_inspect_redraw_then_pass_and_none_passes():
    client = Fake([{"has_text": False, "has_numbers_or_logos": True}, {"has_text": False, "has_numbers_or_logos": False}])
    result = draw_all(client, [(1, "p")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert list(result.images) == [1] and result.calls == 4
    result = draw_all(Fake(), [(1, "p")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert list(result.images) == [1] and result.calls == 2


def test_single_draw_unavailable_only_that_slide_missing():
    result = draw_all(Fake(fail="IMAGE_PROVIDER_ERROR"), [(0, "a"), (1, "b")], inspect=False,
                      progress=lambda k, n: None, cancel_check=_noop)
    assert result.missing == [0, 1] and result.last_error == "IMAGE_PROVIDER_ERROR" and result.calls == 2


def test_failure_policy_skip_warns_count_and_stop_raises():
    result = DrawResult(missing=[1, 2], last_error="IMAGE_PROVIDER_ERROR")
    assert apply_failure_policy(result, 3, "skip") == [
        {"code": "ILLUSTRATIONS_MISSING", "path": "", "count": 2, "reason": "IMAGE_PROVIDER_ERROR"}]
    assert apply_failure_policy(DrawResult(), 3, "skip") == []
    assert apply_failure_policy(DrawResult(), 3, "stop") == []
    with pytest.raises(StudioError) as caught:
        apply_failure_policy(result, 3, "stop")
    assert caught.value.code == "ILLUSTRATION_FAILED" and caught.value.status == 502


def test_egress_block_becomes_missing_not_retry():
    class Service:
        calls = 0

        def client(self, context):
            self.calls += 1
            raise ImageUnavailable("EGRESS_DESTINATION_DENIED")

    service = Service()
    result = draw_with_service(service, object(), [(0, "a"), (2, "b")], inspect=True,
                               progress=lambda k, n: None, cancel_check=_noop)
    assert result.missing == [0, 2] and result.images == {} and result.calls == 0
    assert result.last_error == "EGRESS_DESTINATION_DENIED" and service.calls == 1
    none = draw_with_service(None, object(), [(1, "a")], inspect=False, progress=lambda k, n: None, cancel_check=_noop)
    assert none.missing == [1] and none.last_error == "IMAGE_MODEL_UNAVAILABLE"


def test_cancel_check_stops_drawing():
    client, count = Fake(), []

    def cancel():
        count.append(1)
        if len(count) > 2:
            raise RuntimeError("CANCELLED")

    with pytest.raises(RuntimeError, match="CANCELLED"):
        draw_all(client, [(i, "p") for i in range(10)], inspect=False, progress=lambda k, n: None, cancel_check=cancel)
    assert client.draws < 10


def test_apply_cap_choices():
    settings = ImageSettings("skip", True, 2, 4)
    assert apply_cap([5, 6, 7, 8, 9], "first_n", settings) == [5, 6]
    assert apply_cap([5, 6, 7, 8, 9], "proceed", settings) == [5, 6, 7, 8]
    assert apply_cap([5, 6, 7, 8, 9], "pick", settings, [9, 1, 7, 6, 5, 8]) == [9, 7, 6, 5]


# ---------------------------------------------------------------- 그림 묶음(작업 6)

def test_pack_and_unpack_round_trip_drops_out_of_range():
    import json as _json

    from daon2_user_api.studio_illustrations import pack_illustrations, unpack_illustrations
    blob = pack_illustrations({0: b"a", 2: b"bb", 7: b"c"}, {"style": "clean"})
    data = _json.loads(blob)
    assert data["version"] == 1 and set(data["images"]) == {"0", "2", "7"} and data["meta"] == {"style": "clean"}
    assert unpack_illustrations(blob, 3) == {0: b"a", 2: b"bb"}
    assert unpack_illustrations(None, 3) == {} and unpack_illustrations(b"not json", 3) == {}
    assert unpack_illustrations(b'{"version":2,"images":{"0":"YQ=="}}', 3) == {}


def test_bundle_over_32mib_trimmed_with_warning():
    from daon2_user_api.studio_illustrations import BUNDLE_MAX_BYTES, bundle_asset, unpack_illustrations
    assert BUNDLE_MAX_BYTES == 32 * 1024 * 1024
    big = 11 * 1024 * 1024  # base64로 약 14.7 MiB: 셋이면 32 MiB를 넘고 둘이면 들어간다
    images = {0: b"\x01" * big, 3: b"\x02" * big, 5: b"\x03" * big}
    warnings = [{"code": "ILLUSTRATIONS_MISSING", "path": "", "count": 2, "reason": "IMAGE_PROVIDER_ERROR"},
                {"code": "SOURCE_TRUNCATED", "path": ""}]
    kept, asset, merged = bundle_asset(images, {"style": "clean"}, warnings)
    assert sorted(kept) == [0, 3]  # 뒤에서부터 뺀다
    assert asset["kind"] == "json" and asset["content_type"] == "application/json"
    assert len(asset["content"]) <= BUNDLE_MAX_BYTES and sorted(unpack_illustrations(asset["content"], 6)) == [0, 3]
    missing = [w for w in merged if w["code"] == "ILLUSTRATIONS_MISSING"]
    assert len(missing) == 1 and missing[0]["count"] == 3  # 한 경고로 합친다
    assert warnings[0]["count"] == 2  # 받은 목록은 바꾸지 않는다
    # 경고가 없던 경우에는 새로 붙는다
    _, _, fresh = bundle_asset(images, {}, [])
    assert fresh == [{"code": "ILLUSTRATIONS_MISSING", "path": "", "count": 1, "reason": "ILLUSTRATION_BUNDLE_TOO_LARGE"}]


def test_bundle_without_images_has_no_asset():
    from daon2_user_api.studio_illustrations import bundle_asset
    assert bundle_asset({}, {}, []) == ({}, None, [])


def test_illustrations_for_maps_by_position_or_headline():
    from daon2_user_api.studio_illustrations import bundle_meta, illustrations_for, pack_illustrations
    old = [{"headline": "가"}, {"headline": "나"}, {"headline": "다"}]
    blob = pack_illustrations({0: b"A", 2: b"C"}, bundle_meta(old))
    assert illustrations_for(blob, [{"headline": "가"}, {"headline": "바뀐 나"}, {"headline": "바뀐 다"}]) == {0: b"A", 2: b"C"}
    assert illustrations_for(blob, [{"headline": "다"}, {"headline": "가"}]) == {0: b"C", 1: b"A"}
    assert illustrations_for(blob, [{"headline": "없음"}, {"headline": "가"}, {"headline": "가"}, {"headline": "x"}]) == {1: b"A"}
    legacy = pack_illustrations({0: b"A"}, {"style": "clean"})  # 장 수·헤드라인 기록이 없는 묶음
    assert illustrations_for(legacy, old) == {} and illustrations_for(None, old) == {}


def test_generator_bundle_meta_records_count_and_headlines():
    import json as _json

    from daon2_user_api.studio_generators import _Base
    _, (asset,), _ = _Base._bundle({1: b"x"}, {"provider": "FAKE", "model": "m", "style": "clean"}, [],
                                    [{"headline": "표지"}, {"headline": "둘째"}])
    meta = _json.loads(asset["content"])["meta"]
    assert meta["slide_count"] == 2 and meta["headlines"] == {"0": "표지", "1": "둘째"} and meta["provider"] == "FAKE"


def test_illustrations_for_same_count_prefers_headlines_then_reworded_positions():
    from daon2_user_api.studio_illustrations import bundle_meta, illustrations_for, pack_illustrations
    old = [{"headline": h} for h in ("가", "나", "다", "라")]
    blob = pack_illustrations({1: b"B", 2: b"C", 3: b"D"}, bundle_meta(old))
    # 같은 장 수, 순서만 바뀜: 헤드라인을 따른다
    assert illustrations_for(blob, [{"headline": h} for h in ("가", "라", "나", "다")]) == {1: b"D", 2: b"B", 3: b"C"}
    # 같은 장 수, 다 삭제·새 장 삽입: 다 그림은 짝이 없고 그 자리(나)는 원래 장이라 채우지 않는다
    assert illustrations_for(blob, [{"headline": h} for h in ("가", "새", "나", "라")]) == {2: b"B", 3: b"D"}
    # 제목만 고침: 원래에 없던 헤드라인 자리는 자리로 잇는다
    assert illustrations_for(blob, [{"headline": h} for h in ("가", "나", "다 고침", "라")]) == {1: b"B", 2: b"C", 3: b"D"}


def test_rekey_bundle_records_current_slides():
    import json as _json

    from daon2_user_api.studio_illustrations import bundle_meta, pack_illustrations, rekey_bundle
    blob = pack_illustrations({0: b"A", 2: b"C"}, bundle_meta([{"headline": "가"}, {"headline": "나"}, {"headline": "다"}], style="clean"))
    images, asset = rekey_bundle(blob, [{"headline": "다"}, {"headline": "가"}])
    meta = _json.loads(asset["content"])["meta"]
    assert images == {0: b"C", 1: b"A"} and meta == {"style": "clean", "slide_count": 2, "headlines": {"0": "다", "1": "가"}}
    assert rekey_bundle(blob, [{"headline": "없음"}]) == ({}, None)


def _big_png(w=2000, h=1000):
    import io
    from PIL import Image
    out = io.BytesIO()
    Image.effect_noise((w, h), 80).convert("RGB").save(out, format="PNG")
    return out.getvalue()


class _InspectRaises(Fake):
    def __init__(self, exc, png=b"png:x"):
        super().__init__()
        self.exc, self.png = exc, png

    def draw(self, prompt, *, aspect="16:9", timeout_s=120):
        return self.png

    def inspect(self, png, question, *, timeout_s=60):
        raise self.exc


@pytest.mark.parametrize("exc", [ImageUnavailable("EGRESS_MAX_BYTES_EXCEEDED"), ValueError("secret-key-123")])
def test_inspect_failure_keeps_picture(exc):
    result = draw_all(_InspectRaises(exc), [(0, "a")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert result.images == {0: b"png:x"} and result.missing == []


def test_inspect_receives_downscaled_image_but_original_is_kept():
    import io
    from PIL import Image
    big = _big_png()
    seen = []

    class C(_InspectRaises):
        def inspect(self, png, question, *, timeout_s=60):
            seen.append(png)
            return None

    result = draw_all(C(None, big), [(0, "a")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert result.images == {0: big}
    assert max(Image.open(io.BytesIO(seen[0])).size) <= 768 and len(seen[0]) < len(big)


def test_small_or_unreadable_image_sent_as_is():
    from daon2_user_api.studio_illustrations import inspect_copy
    assert inspect_copy(b"not an image") == b"not an image"
    small = _big_png(100, 50)
    assert inspect_copy(small) == small


def test_generic_draw_exception_only_that_slide_missing(caplog):
    class C(Fake):
        def draw(self, prompt, *, aspect="16:9", timeout_s=120):
            if prompt.startswith("bad"):
                raise ValueError("secret-key-123")
            return b"png"

    with caplog.at_level("DEBUG"):
        result = draw_all(C(), [(0, "ok"), (1, "bad"), (2, "ok")], inspect=False,
                          progress=lambda k, n: None, cancel_check=_noop)
    assert sorted(result.images) == [0, 2] and result.missing == [1] and result.last_error == "IMAGE_PROVIDER_ERROR"
    assert "secret-key-123" not in caplog.text


def test_service_client_generic_exception_returns_all_missing(caplog):
    class Service:
        def client(self, context):
            raise RuntimeError("secret-key-123")

    with caplog.at_level("DEBUG"):
        result = draw_with_service(Service(), object(), [(0, "a"), (1, "b")], inspect=True,
                                   progress=lambda k, n: None, cancel_check=_noop)
    assert result.missing == [0, 1] and result.last_error == "IMAGE_PROVIDER_ERROR" and result.calls == 0
    assert "secret-key-123" not in caplog.text


def test_cancellation_still_propagates():
    from daon2_user_api.studio_v2_generation import StudioCancelled

    def cancel():
        raise StudioCancelled()

    with pytest.raises(StudioCancelled):
        draw_all(Fake(), [(0, "a")], inspect=False, progress=lambda k, n: None, cancel_check=cancel)


# ---- 실제 화면 시험(2026-12-14): 배경 그림에 영어 글자가 들어가고, 정책 때문에 검사를 건너뛴 것이 보이지 않았다

def test_글자_금지_문구가_그리는_요청마다_들어간다():
    from daon2_user_api.studio_illustrations import NO_TEXT
    prompts = []

    class Recorder(Fake):
        def draw(self, prompt, *, aspect="16:9", timeout_s=120):
            prompts.append(prompt)
            return super().draw(prompt)

    draw_all(Recorder([{"has_text": True}, None]), [(0, "A circular flow diagram")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert len(prompts) == 2 and all(p.endswith(NO_TEXT) and "letters" in p for p in prompts)


def test_그림_설명은_도표가_아니라_장면을_청한다():
    system = prompt_request(SLIDES, [0], style="clean", custom="").system
    assert "diagram" in system and "signs" in system


def test_검사를_못_한_장수를_알린다():
    from daon2_user_api.studio_illustrations import inspection_warnings
    ok = {"has_text": False, "has_numbers_or_logos": False}
    result = draw_all(Fake([ok]), [(0, "a")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert result.uninspected == 0 and inspection_warnings(result) == []
    result = draw_all(Fake(), [(0, "a"), (1, "b")], inspect=True, progress=lambda k, n: None, cancel_check=_noop)
    assert inspection_warnings(result) == [{"code": "ILLUSTRATIONS_UNINSPECTED", "path": "", "count": 2}]
    result = draw_all(Fake(), [(0, "a")], inspect=False, progress=lambda k, n: None, cancel_check=_noop)
    assert inspection_warnings(result) == []  # 사용자가 끈 검사는 알리지 않는다


def test_그림_설명_요청에는_항목_이름을_넘기지_않는다():
    user = prompt_request([{"headline": "안전을 쌓습니다", "items": [{"title": "온도 기록"}]}], [0], style="clean", custom="").user
    assert user == "[0] 안전을 쌓습니다"
