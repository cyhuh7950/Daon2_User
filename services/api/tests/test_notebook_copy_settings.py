"""노트북 복사: 슬라이드에서 만든 동영상의 설정(from_slides_output_id)을 복사본의 슬라이드 id로 바꾼다."""
from __future__ import annotations

from daon2_user_api.notebook_copy import _sha, copied_output_id, copied_settings


def test_copied_output_id_matches_copy_rule():
    assert copied_output_id("notebook-new", "sv2-slide") == "sv2-" + _sha("copy|notebook-new|sv2-slide")[:32]


def test_from_slides_id_is_remapped_and_revision_dropped_when_slide_copied():
    settings = {"voice_a": "v1", "from_slides_output_id": "sv2-slide", "from_slides_revision": 3, "subtitles": "off"}
    out = copied_settings(settings, "notebook-new", {"sv2-slide", "sv2-other"})
    assert out == {"voice_a": "v1", "from_slides_output_id": copied_output_id("notebook-new", "sv2-slide"), "subtitles": "off"}
    assert settings["from_slides_output_id"] == "sv2-slide"  # 원본 설정은 바꾸지 않는다


def test_from_slides_keys_dropped_when_slide_not_copied():
    settings = {"voice_a": "v1", "from_slides_output_id": "sv2-slide", "from_slides_revision": 3}
    assert copied_settings(settings, "notebook-new", {"sv2-other"}) == {"voice_a": "v1"}


def test_other_settings_untouched():
    assert copied_settings({"length": "short"}, "notebook-new", set()) == {"length": "short"}
    assert copied_settings(None, "notebook-new", set()) is None
