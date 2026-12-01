"""WO-N11 ③ 작업 8: 작성 문서 PPTX 내보내기가 저장된 slides·정한 템플릿을 쓴다(설계 §5.3-G)."""
from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

from pptx import Presentation

sys.path.insert(0, str(Path(__file__).parent))

from daon2_user_api.studio_v2_export import export_v2  # noqa: E402
from daon2_user_api.studio_v2_service import StudioV2Service  # noqa: E402
from test_pptx_layouts import spec  # noqa: E402
from test_pptx_patterns import add_cards  # noqa: E402
from test_pptx_render import template_with  # noqa: E402

ACCENT = "ABCDEF"


def _recolored(template: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(template)) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename.startswith("ppt/theme/theme"):
                text = data.decode("utf-8")
                text = re.sub(r"<a:accent1>.*?</a:accent1>", f'<a:accent1><a:srgbClr val="{ACCENT}"/></a:accent1>', text, flags=re.S)
                data = text.encode("utf-8")
            target.writestr(item, data)
    return out.getvalue()


def _output(slides=None, sections=True):  # type: ignore[no-untyped-def]
    document = {"title": "제안서", "notice": "AI 초안", "sections": [{"title": "1. 사업 이해", "paragraphs": [{"text": "현황을 정리한다.", "refs": []}]}] if sections else []}
    if slides is not None:
        document["slides"] = slides
    return {"output_id": "o1", "type_id": "authored_document", "title": "제안서", "evidence": [],
            "revision": {"revision_no": 1, "content": {"schema": "studio.authored_document.v1", "document": document, "body": {}}}}


def test_authored_pptx_uses_saved_slides_and_template() -> None:
    template = _recolored(template_with(add_cards))
    slides = [spec("cover"), spec("cards"), spec("steps")]
    result = export_v2("pptx", _output(slides), template_bytes=template)
    prs = Presentation(io.BytesIO(result.content))
    assert len(prs.slides) == 3
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        themes = "".join(archive.read(n).decode("utf-8") for n in archive.namelist() if n.startswith("ppt/theme/theme"))
    assert ACCENT in themes


def test_authored_pptx_template_unreadable_falls_back_to_visual() -> None:
    slides = [spec("cover"), spec("cards")]
    result = export_v2("pptx", _output(slides), template_bytes=None)
    prs = Presentation(io.BytesIO(result.content))
    assert len(prs.slides) == 2
    assert len(prs.slides[1].shapes) > 3  # 글머리표만이 아니라 도형 구성


def test_authored_pptx_without_slides_uses_old_path() -> None:
    result = export_v2("pptx", _output(None), template_bytes=b"ignored")
    prs = Presentation(io.BytesIO(result.content))
    assert len(prs.slides) >= 2  # 표지 + 섹션 슬라이드


def test_service_export_loads_chosen_template(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    service = StudioV2Service.__new__(StudioV2Service)
    service._cloud_store = object()
    service._object_storage = object()
    output = _output([spec("cover")])
    output["revision"]["content"]["template_choice"] = {"format": "pptx", "origin": "saved", "template_id": "t1"}
    output["revision"]["content"]["output_formats"] = ["pptx"]
    spy = {}
    template = _recolored(template_with(add_cards))  # 한 번 만든 바이트(다시 만들면 저장 시각이 달라질 수 있다)
    import daon2_user_api.studio_v2_service as service_module
    real = service_module.export_v2

    def spy_export(format_name, out, **kwargs):  # type: ignore[no-untyped-def]
        spy.update(kwargs)
        return real(format_name, out, **kwargs)

    monkeypatch.setattr(service_module, "export_v2", spy_export)
    service.get_output = lambda context, output_id, revision: output  # type: ignore[method-assign]
    seen = {}

    def fake_load(context, choice, *, store, reader, action=None):  # type: ignore[no-untyped-def]
        seen["choice"] = choice
        seen["action"] = action
        return SimpleNamespace(content=template)

    monkeypatch.setattr("daon2_user_api.authoring.pptx_template_source.load_template", fake_load)
    result = service.export(SimpleNamespace(tenant_id="t", workspace_id="w"), "o1", "pptx", None)
    assert seen["choice"]["template_id"] == "t1"
    assert result.content[:2] == b"PK"
    from daon2_user_api.authorization import Action
    assert seen["action"] == Action.VIEW
    assert spy["template_bytes"] == template


def test_authored_pptx_render_failure_with_template_falls_back_to_fixed_theme(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import daon2_user_api.authoring.pptx_render as render_module
    real = render_module.render_deck
    calls = []

    def flaky(template, slides, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(template)
        if template is not None:
            raise ValueError("broken template")
        return real(template, slides, **kwargs)

    monkeypatch.setattr(render_module, "render_deck", flaky)
    result = export_v2("pptx", _output([spec("cover"), spec("cards")]), template_bytes=b"bad")
    assert calls == [b"bad", None]
    assert len(Presentation(io.BytesIO(result.content)).slides) == 2


def test_authored_pptx_render_failure_without_fallback_is_studio_error(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import pytest
    import daon2_user_api.authoring.pptx_render as render_module
    from daon2_user_api.studio_workspace import StudioError

    def broken(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ValueError("x")

    monkeypatch.setattr(render_module, "render_deck", broken)
    with pytest.raises(StudioError):
        export_v2("pptx", _output([spec("cover")]), template_bytes=None)


def test_load_template_passes_action_to_notebook_reader() -> None:
    from daon2_user_api.authoring.pptx_template_source import load_template
    from daon2_user_api.authorization import Action
    seen = {}

    class Reader:
        def read_named(self, context, version, fmt, *, action):  # type: ignore[no-untyped-def]
            seen["action"] = action
            return (template_with(add_cards), "t.pptx")

    context = SimpleNamespace(tenant_id="t", workspace_id="w")
    choice = {"format": "pptx", "origin": "notebook", "source_version_id": "sv"}
    assert load_template(context, choice, store=None, reader=Reader(), action=Action.VIEW) is not None
    assert seen["action"] == Action.VIEW
    load_template(context, choice, store=None, reader=Reader())
    assert seen["action"] == Action.GENERATE


MISSING = "선택한 문서 템플릿을 찾지 못해 기본 서식으로 만들었습니다."


def _last_notes(content: bytes) -> str:
    return Presentation(io.BytesIO(content)).slides[-1].notes_slide.notes_text_frame.text


def _chosen(origin: str):  # type: ignore[no-untyped-def]
    output = _output([spec("cover"), spec("cards")])
    output["revision"]["content"]["template_choice"] = {"format": "pptx", "origin": origin, "template_id": "t1",
                                                        "source_version_id": "sv1"}
    return output


def test_missing_chosen_template_notice_in_last_notes(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """§5.3-G: template_choice가 틀을 가리키는데 읽지 못해 고정 테마로 그리면 마지막 슬라이드 노트 끝에 안내."""
    for origin in ("saved", "org", "notebook"):
        notes = _last_notes(export_v2("pptx", _chosen(origin), template_bytes=None).content)
        assert notes.endswith(MISSING), origin
    assert MISSING not in _last_notes(export_v2("pptx", _chosen("saved"), template_bytes=template_with(add_cards)).content)
    assert MISSING not in _last_notes(export_v2("pptx", _chosen("none"), template_bytes=None).content)
    assert MISSING not in _last_notes(export_v2("pptx", _output([spec("cover")]), template_bytes=None).content)
    # 읽은 틀로 그리다 실패해 고정 테마로 그린 경우도 안내
    import daon2_user_api.authoring.pptx_render as render_module
    real = render_module.render_deck

    def flaky(template, slides, **kwargs):  # type: ignore[no-untyped-def]
        if template is not None:
            raise ValueError("broken template")
        return real(template, slides, **kwargs)

    monkeypatch.setattr(render_module, "render_deck", flaky)
    assert _last_notes(export_v2("pptx", _chosen("saved"), template_bytes=b"bad").content).endswith(MISSING)
