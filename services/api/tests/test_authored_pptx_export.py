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
    service.get_output = lambda context, output_id, revision: output  # type: ignore[method-assign]
    seen = {}

    def fake_load(context, choice, *, store, reader):  # type: ignore[no-untyped-def]
        seen["choice"] = choice
        return SimpleNamespace(content=None)

    monkeypatch.setattr("daon2_user_api.authoring.pptx_template_source.load_template", fake_load)
    result = service.export(SimpleNamespace(tenant_id="t", workspace_id="w"), "o1", "pptx", None)
    assert seen["choice"]["template_id"] == "t1"
    assert result.content[:2] == b"PK"
