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
