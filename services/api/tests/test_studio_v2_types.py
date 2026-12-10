import unittest

from daon2_user_api.studio_v2_types import STUDIO_V2_TYPES, available_types, is_available, validate_settings


class StudioV2TypesTests(unittest.TestCase):
    def test_design_types_exist(self):
        for type_id in ("report", "data_table", "mind_map", "flashcards", "quiz", "slides", "infographic",
                        "audio_overview", "video_overview", "memo", "authored_document"):
            self.assertIn(type_id, STUDIO_V2_TYPES)
        self.assertEqual(STUDIO_V2_TYPES["report"].presets, ("summary", "briefing", "blog", "study_guide", "custom"))
        self.assertEqual(STUDIO_V2_TYPES["slides"].export_formats, ("pptx", "pdf"))

    def test_export_formats_have_no_duplicates(self):
        for spec in STUDIO_V2_TYPES.values():
            self.assertEqual(len(spec.export_formats), len(set(spec.export_formats)))

    def test_later_phase_types_are_unavailable_with_reason(self):
        by_id = {item["type_id"]: item for item in available_types()}
        for type_id in ("audio_overview", "video_overview", "authored_document"):
            self.assertFalse(by_id[type_id]["available"])
            self.assertEqual(by_id[type_id]["reason"], "STUDIO_TYPE_UNAVAILABLE")
        for type_id in ("report", "data_table", "mind_map", "flashcards", "quiz", "slides", "infographic", "memo"):
            self.assertTrue(by_id[type_id]["available"])
            self.assertNotIn("reason", by_id[type_id])
        self.assertTrue(is_available("audio_overview", tts_enabled=True))

    def test_web_page_is_listed_last_among_tiles_with_page_request_schema(self):
        items = available_types()
        by_id = {item["type_id"]: item for item in items}
        self.assertIn("web_page", by_id)
        self.assertTrue(by_id["web_page"]["available"])
        self.assertEqual(by_id["web_page"]["export_formats"], ["html"])
        self.assertEqual(by_id["web_page"]["settings_schema"]["properties"]["page_request"]["maxLength"], 2000)
        ids = [item["type_id"] for item in items]
        self.assertEqual(ids[ids.index("web_page") - 1], "data_table")

    def test_web_page_requires_page_request_at_create(self):
        for settings in ({}, {"page_request": ""}, {"page_request": "   "}):
            with self.assertRaises(ValueError):
                validate_settings("web_page", None, settings)
        self.assertEqual(validate_settings("web_page", None, {"page_request": " 안내 페이지 "}), (None, {"page_request": " 안내 페이지 "}))

    def test_validate_settings_defaults_and_rejections(self):
        self.assertEqual(validate_settings("report", None, {}), ("summary", {}))
        self.assertEqual(validate_settings("quiz", None, {"count": 10, "focus": "핵심"}), (None, {"count": 10, "focus": "핵심"}))
        for bad in (("report", "unknown", {}), ("report", "custom", {}), ("quiz", None, {"count": 99}),
                    ("quiz", None, {"count": True}), ("memo", "summary", {}), ("quiz", None, {"nope": 1}),
                    ("nope", None, {}), ("report", None, {"focus": "x" * 501})):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "STUDIO_INPUT_INVALID"):
                    validate_settings(*bad)
        self.assertEqual(validate_settings("report", "custom", {"custom_instruction": "표로"})[0], "custom")

    def test_video_settings_schema_has_motion_toggles(self):
        props = STUDIO_V2_TYPES["video_overview"].settings_schema["properties"]
        for key in ("scene_transition", "item_reveal", "subtitles"):
            self.assertEqual(props[key], {"type": "string", "enum": ["on", "off"]})
        self.assertEqual(props["from_slides_output_id"], {"type": "string", "maxLength": 256, "hidden": True})
        self.assertEqual(props["from_slides_revision"], {"type": "integer", "minimum": 1, "maximum": 1_000_000, "hidden": True})
        settings = {"scene_transition": "off", "item_reveal": "on", "subtitles": "off", "from_slides_output_id": "sv2-abc"}
        self.assertEqual(validate_settings("video_overview", None, settings)[1], settings)
        for bad in ({"subtitles": "maybe"}, {"from_slides_output_id": "x" * 257}):
            with self.assertRaises(ValueError):
                validate_settings("video_overview", None, bad)

    def test_slides_schema_accepts_illustration_settings(self):
        for type_id in ("slides", "video_overview"):
            props = STUDIO_V2_TYPES[type_id].settings_schema["properties"]
            self.assertEqual(props["expression"]["enum"], ["basic", "editable"])
            self.assertEqual(props["art_style"]["enum"], ["clean", "watercolor", "whiteboard", "brand", "custom"])
            self.assertEqual(props["art_style_custom"]["maxLength"], 200)
            self.assertEqual(props["illustrate"]["enum"], ["cover_section", "all", "pick"])
            settings = {"expression": "editable", "art_style": "custom", "art_style_custom": "연필 스케치", "illustrate": "pick"}
            self.assertEqual(validate_settings(type_id, None, settings)[1], settings)
        for bad in ({"expression": "fancy"}, {"art_style": "oil"}, {"illustrate": "some"}):
            with self.assertRaises(ValueError):
                validate_settings("slides", None, bad)

    def test_art_style_custom_over_200_rejected(self):
        validate_settings("slides", None, {"art_style": "custom", "art_style_custom": "가" * 200})
        with self.assertRaisesRegex(ValueError, "STUDIO_INPUT_INVALID"):
            validate_settings("slides", None, {"art_style": "custom", "art_style_custom": "가" * 201})

    def test_art_style_custom_dropped_unless_art_style_custom(self):
        _, clean = validate_settings("slides", None, {"art_style": "clean", "art_style_custom": "무시"})
        self.assertEqual(clean, {"art_style": "clean"})

    def test_from_slides_video_drops_illustration_settings(self):
        settings = {"from_slides_output_id": "sv2-abc", "expression": "editable", "art_style": "watercolor", "illustrate": "all", "subtitles": "on"}
        self.assertEqual(validate_settings("video_overview", None, settings)[1], {"from_slides_output_id": "sv2-abc", "subtitles": "on"})
        self.assertEqual(validate_settings("video_overview", None, {"expression": "editable"})[1], {"expression": "editable"})


if __name__ == "__main__":
    unittest.main()


def test_confirmed_outline_keeps_illustration_marks_and_choice():
    import json as _json

    import pytest as _pytest

    from daon2_user_api.studio_v2_types import OutlineInvalid, parse_confirmed_outline
    raw = _json.dumps({"title": "t", "illustration_choice": "first_n",
                       "slides": [{"title": "a", "points": [], "illustrate": True}, {"title": "b", "points": [], "illustrate": False}]})
    parsed = parse_confirmed_outline("slides", raw)
    assert parsed["illustration_choice"] == "first_n"
    assert parsed["slides"] == [{"title": "a", "points": [], "illustrate": True}, {"title": "b", "points": []}]
    scenes = parse_confirmed_outline("video_overview", _json.dumps({"scenes": [{"title": "s", "illustrate": True}]}))
    assert scenes["scenes"][0]["illustrate"] is True and "illustration_choice" not in scenes
    for bad in ({"slides": [{"title": "a", "illustrate": "yes"}]}, {"illustration_choice": "all", "slides": [{"title": "a"}]}):
        with _pytest.raises(OutlineInvalid):
            parse_confirmed_outline("slides", _json.dumps(bad))


def test_registry_attach_images_reaches_slides_and_video_generators():
    from daon2_user_api.studio_v2_generation import GeneratorRegistry

    class Gen:
        def __init__(self, type_id):
            self.type_id, self.got = type_id, None

        def set_images(self, service, store):
            self.got = (service, store)
    registry = GeneratorRegistry()
    slides, video = Gen("slides"), Gen("video_overview")
    registry.register(slides)
    registry.register(video)
    registry.attach_images("svc", "store")
    assert slides.got == video.got == ("svc", "store")
