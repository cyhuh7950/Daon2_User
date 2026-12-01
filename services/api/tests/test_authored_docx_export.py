"""WO-N11 ④ 작업 7: 작성 문서 DOCX 내보내기가 저장된 문서 구성(docx_plan·docx_cover)·정한 틀을 쓴다(설계 §5.4)."""
from __future__ import annotations

import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).parent))

from daon2_user_api.authoring.docx_render import render_document  # noqa: E402
from daon2_user_api.authoring.pptx_template_source import TEMPLATE_MISSING_NOTE  # noqa: E402
from daon2_user_api.studio_v2_export import _docx_renderer, export_v2  # noqa: E402
from daon2_user_api.studio_v2_service import StudioV2Service  # noqa: E402
from daon2_user_api.studio_workspace import StudioError  # noqa: E402
from test_docx_render import CHAPTERS, COVER, EVIDENCE, NOTICE, PLAN, body, document, learning_template, text_of  # noqa: E402

SAVED = {"format": "docx", "origin": "saved", "template_id": "t1"}


def _output(*, render=True, plan=PLAN, choice=None, style="proposal"):  # type: ignore[no-untyped-def]
    doc = document(style)
    if render:
        doc.update({"docx_render": 1, "docx_cover": dict(COVER)})
        if plan is not None:
            doc["docx_plan"] = copy.deepcopy(plan)
    content = {"schema": "studio.authored_document.v1", "document": doc, "body": {}, "output_formats": ["docx"],
               "plan": {"sections": [{"key": key, "title": title} for key, title in CHAPTERS.items()]}}
    if choice is not None:
        content["template_choice"] = choice
    # DB 순서가 달라도 내보내기는 작성 단계와 같은 근거 순서(부록 B)를 쓴다
    return {"output_id": "o1", "type_id": "authored_document", "title": "제안서", "evidence": list(reversed(EVIDENCE)),
            "revision": {"revision_no": 1, "content": content}}


def _expected(template=None, *, missing=False, plan=PLAN, style="proposal"):  # type: ignore[no-untyped-def]
    return render_document(template.content if template else None, document(style), plan, style=style, notice=NOTICE,
                           missing_template=missing, info=template.info if template else None, chapters=CHAPTERS,
                           cover=COVER, evidence=EVIDENCE).content


def _paragraph_texts(content: bytes) -> list[str]:
    return [text_of(child) for child in body(SimpleNamespace(content=content)) if child.tag == qn("w:p")]


def test_authored_docx_uses_saved_plan_and_template() -> None:
    template = learning_template()
    result = export_v2("docx", _output(choice=SAVED), template_bytes=template.content, template_info=template.info)
    assert result.ascii_filename.endswith(".docx")
    assert result.content == _expected(template)  # 작성 단계(점검)와 같은 입력 → 같은 바이트
    # 틀 없이(고정 서식)·약관(구성 없음)도 저장한 구성 그대로
    assert export_v2("docx", _output()).content == _expected()
    assert export_v2("docx", _output(plan=None, style="terms")).content == _expected(plan=None, style="terms")


def test_authored_docx_without_docx_render_uses_old_path() -> None:
    output = _output(render=False)
    result = export_v2("docx", output, template_bytes=learning_template().content, template_info=learning_template().info)
    assert result.content == _docx_renderer("제안서", output).content


def test_authored_docx_template_unreadable_notice() -> None:
    for origin in ("saved", "org", "notebook"):
        texts = _paragraph_texts(export_v2("docx", _output(choice={**SAVED, "origin": origin}), template_bytes=None).content)
        assert texts[-1] == TEMPLATE_MISSING_NOTE, origin
    assert export_v2("docx", _output(choice=SAVED), template_bytes=None).content == _expected(missing=True)
    template = learning_template()
    for content in (export_v2("docx", _output(choice=SAVED), template_bytes=template.content, template_info=template.info).content,
                    export_v2("docx", _output(choice={"format": "docx", "origin": "none"}), template_bytes=None).content,
                    export_v2("docx", _output(), template_bytes=None).content):
        assert TEMPLATE_MISSING_NOTE not in "".join(_paragraph_texts(content))


def test_authored_docx_render_failure_falls_back(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import daon2_user_api.authoring.docx_render as render_module
    real = render_module.render_document
    calls = []

    def flaky(template, doc, plan, **options):  # type: ignore[no-untyped-def]
        calls.append((template, options.get("info") is not None, options.get("missing_template")))
        if template is not None:
            raise ValueError("broken template")
        return real(template, doc, plan, **options)

    monkeypatch.setattr(render_module, "render_document", flaky)
    template = learning_template()
    result = export_v2("docx", _output(choice=SAVED), template_bytes=template.content, template_info=template.info)
    assert calls == [(template.content, True, False), (None, False, True)]
    assert result.content == _expected(missing=True)  # 고정 서식 + 안내(작성 단계 대체와 같게)

    def broken(*args, **kwargs):  # type: ignore[no-untyped-def]
        raise ValueError("x")

    monkeypatch.setattr(render_module, "render_document", broken)
    for template_bytes in (template.content, None):
        with pytest.raises(StudioError) as caught:
            export_v2("docx", _output(choice=SAVED), template_bytes=template_bytes, template_info=template.info)
        assert caught.value.code == "STUDIO_SERVICE_UNAVAILABLE" and caught.value.status == 503


def _service(monkeypatch, output):  # type: ignore[no-untyped-def]
    service = StudioV2Service.__new__(StudioV2Service)
    service._cloud_store = object()
    service._object_storage = object()
    service.get_output = lambda context, output_id, revision: output  # type: ignore[method-assign]
    import daon2_user_api.studio_v2_service as service_module
    real = service_module.export_v2
    spy: dict = {}

    def spy_export(format_name, out, **kwargs):  # type: ignore[no-untyped-def]
        spy.update(kwargs)
        return real(format_name, out, **kwargs)

    monkeypatch.setattr(service_module, "export_v2", spy_export)
    seen: dict = {}
    template = learning_template()

    def fake_load(context, choice, *, store, reader, action=None):  # type: ignore[no-untyped-def]
        seen.update(choice=choice, action=action)
        return SimpleNamespace(content=template.content, info=template.info)

    monkeypatch.setattr("daon2_user_api.authoring.pptx_template_source.load_template", fake_load)
    return service, spy, seen


def test_export_reads_docx_template_with_view_action(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from daon2_user_api.authorization import Action
    context = SimpleNamespace(tenant_id="t", workspace_id="w")
    service, spy, seen = _service(monkeypatch, _output(choice=SAVED))
    result = service.export(context, "o1", "docx", None)
    assert seen == {"choice": SAVED, "action": Action.VIEW}
    template = learning_template()
    assert spy["template_bytes"] == template.content and spy["template_info"] == template.info
    assert result.content == _expected(template)
    # docx_render가 없는 예전 문서는 틀을 읽지 않는다(지금 경로)
    service, spy, seen = _service(monkeypatch, _output(render=False, choice=SAVED))
    service.export(context, "o1", "docx", None)
    assert seen == {} and spy["template_bytes"] is None


def test_authored_docx_fixed_format_mark_ignores_template() -> None:
    """작성 단계가 고정 서식으로 대체해 점검했으면(docx_fixed_format) 내보내기도 틀을 읽어도 같은 고정 서식으로 그린다."""
    template = learning_template()
    output = _output(choice=SAVED)
    output["revision"]["content"]["document"]["docx_fixed_format"] = True
    result = export_v2("docx", output, template_bytes=template.content, template_info=template.info)
    assert result.content == _expected(missing=True)


OFFICE_EVIDENCE = [{"ref_id": "S1", "source_name": "제안요청서.docx", "locator_kind": "docx_part", "locator_value": '{"part":1}'},
                   {"ref_id": "S2", "source_name": "발표.pptx", "locator_kind": "pptx_slide", "locator_value": '{"slide":4}'},
                   {"ref_id": "S3", "source_name": "깨진.docx", "locator_kind": "docx_part", "locator_value": '{"part":'},
                   {"ref_id": "S4", "source_name": "요구서.pdf", "locator_kind": "page", "locator_value": 7}]


def test_evidence_where_office_labels() -> None:
    """④ 품질 3: 부록 B 위치 칸은 화면과 같게 docx_part → "부분 N", pptx_slide → "슬라이드 N"(JSON이 깨졌으면 원래 글자)."""
    from daon2_user_api.authoring.export import _where
    from daon2_user_api.studio_v2_export import _where as v2_where

    assert [_where(e) for e in OFFICE_EVIDENCE] == ["부분 1", "슬라이드 4", '{"part":', "7쪽"]
    assert [v2_where(e) for e in OFFICE_EVIDENCE] == [_where(e) for e in OFFICE_EVIDENCE]  # 쪽·오피스 위치는 같은 함수


def test_appendix_b_office_locations_in_old_and_new_docx() -> None:
    """예전 경로(build_docx)·새 경로(render_document) 모두 부록 B 위치가 "부분 N"·"슬라이드 N"이고, 새 경로는 결정적이다."""
    import io

    from docx import Document

    def cells(content: bytes) -> list[str]:
        return [cell.text for table in Document(io.BytesIO(content)).tables for row in table.rows for cell in row.cells]

    for render in (False, True):
        output = _output(render=render)
        output["evidence"] = copy.deepcopy(OFFICE_EVIDENCE)
        first = export_v2("docx", output).content
        assert {"부분 1", "슬라이드 4", "7쪽"} <= set(cells(first)), render
        assert not any('"part":1' in cell or '"slide"' in cell for cell in cells(first))
        if render:
            assert export_v2("docx", copy.deepcopy(output)).content == first


def test_evidence_where_matches_screen_number_range() -> None:
    """검토 수정 3: 빈 위치 값은 빈 글, 번호는 화면처럼 정규형·양의 정수·상한(pptx_slide 300, docx_part 20000) 안만."""
    from daon2_user_api.authoring.export import _where

    def where(kind, value):  # type: ignore[no-untyped-def]
        return _where({"locator_kind": kind, "locator_value": value})

    assert where("docx_part", "") == "" and where("pptx_slide", None) == ""
    assert where("docx_part", '{"part":0}') == '{"part":0}' and where("docx_part", '{"part":20000}') == "부분 20000"
    assert where("docx_part", '{"part":20001}') == '{"part":20001}'
    assert where("pptx_slide", '{"slide":300}') == "슬라이드 300" and where("pptx_slide", '{"slide":301}') == '{"slide":301}'
    assert where("pptx_slide", '{"slide": 3}') == '{"slide": 3}' and where("pptx_slide", '{"slide":true}') == '{"slide":true}'
