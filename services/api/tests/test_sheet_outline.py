"""제안서 목차: 공통/업무 구분, 요구사항 대응표 항목, 템플릿 장표 수(설계 2026-12-14 §4.5~4.7)."""
from __future__ import annotations

import copy
import hashlib
from types import SimpleNamespace

import pytest

from daon2_user_api.authoring import session as S
from daon2_user_api.authoring.templates import AuthoringError
from daon2_user_api.authoring.outline import for_format, outline_labels, requirement_leaves, validate_outline
from daon2_user_api.authoring.outline_pages import fixed_pages, outline_units
from daon2_user_api.authoring.pptx_template_source import load_sheets
from daon2_user_api.authoring.sheet_evidence import with_kinds
from daon2_user_api.authoring.sheet_outline import add_matrix, template_books
from pptx_sheet_fixture import template
from test_sheet_pipeline import OUTLINE, REQUIREMENTS, generate, session_of

NONE = {"cover": False, "toc": False, "divider": False}


def test_validate_keeps_kind_and_matrix_only_where_they_belong():
    rows = [{**OUTLINE[0]}, OUTLINE[1], {**OUTLINE[2], "content_kind": "common"}, OUTLINE[3]]
    cleaned, _ = validate_outline(rows, next_key=1)
    assert cleaned[0]["fill"] == "matrix" and cleaned[2]["content_kind"] == "common" and "content_kind" not in cleaned[3]
    under = [OUTLINE[0], {**OUTLINE[2]}]  # 대응표 아래로 들여쓰면 보통 항목이 된다
    assert "fill" not in validate_outline(under, next_key=1)[0][0]
    twice = [OUTLINE[0], {**OUTLINE[0], "key": "o8"}]
    assert [row.get("fill") for row in validate_outline(twice, next_key=1)[0]] == ["matrix", None]
    for bad in ({"content_kind": "x"}, {"fill": "x"}):
        with pytest.raises(AuthoringError):
            validate_outline([{**OUTLINE[1], **bad}], next_key=1)


def test_matrix_item_has_no_chapter_number_or_divider():
    assert outline_labels(OUTLINE)["o9"] == "0" and outline_labels(OUTLINE)["o1"] == "Ⅰ"
    assert fixed_pages(OUTLINE, "pptx", NONE)["divider"] == 1
    assert [leaf["key"] for leaf in requirement_leaves(OUTLINE)] == ["o2", "o3"]
    assert [row["key"] for row in for_format(OUTLINE, "docx")] == ["o1", "o2", "o3"] and for_format(OUTLINE, "pptx") == OUTLINE


def test_kinds_are_filled_from_the_titles():
    kinds = {row["key"]: row.get("content_kind") for row in with_kinds([*OUTLINE, {"key": "o7", "level": 2, "title": "검색", "content_kind": "common"}])}
    assert kinds == {"o9": None, "o1": "business", "o2": "business", "o3": "common", "o7": "common"}


def test_changing_the_kind_rewrites_only_that_leaf():
    content, _, _ = generate(session_of(outline=with_kinds(OUTLINE)))
    paused = {**content, "state": "paused"}
    change = copy.deepcopy(content["outline"])
    assert S.outline_tree_impact(paused, change) == []
    change[3]["content_kind"] = "business"
    affected = S.outline_tree_impact(paused, change)
    assert [unit["outline_key"] for unit in content["units"] if unit["key"] in affected] == ["o3"]


def test_old_units_without_a_kind_stay():
    alloc = {"o9": 1, "o2": 3, "o3": 1}
    old = outline_units(OUTLINE, alloc, fmt="pptx")
    for unit in old:
        unit["status"] = "done"
    assert all(unit["status"] == "done" for unit in outline_units(with_kinds(OUTLINE), alloc, fmt="pptx", previous_units=old))


def test_matrix_item_is_proposed_first_with_enough_pages():
    many = [{"id": f"SFR-{i:03d}", "text": f"요구 {i}", "mandatory": True, "category": ""} for i in range(1, 41)]
    from daon2_user_api.authoring.sheet_catalog import read_book
    book = read_book(template())
    rows, next_key = add_matrix(OUTLINE[1:], 10, many, book)
    assert rows[0]["fill"] == "matrix" and rows[0]["key"] == "o10" and rows[0]["pages"] > 1 and next_key == 11
    assert add_matrix(OUTLINE[1:], 10, [], book)[0] == OUTLINE[1:]
    assert add_matrix(OUTLINE[1:], 10, many, None)[0] == OUTLINE[1:]


def test_books_follow_the_option_ids_and_the_first_is_the_default():
    org = SimpleNamespace(id="dt-a", scope="org", format="pptx", name="조직", source_version_id=None, source_sha256=None)
    plain = SimpleNamespace(id="dt-b", scope="org", format="pptx", name="빈", source_version_id=None, source_sha256=None)
    files = {"dt-a": template(), "dt-b": template("cover", "section")}
    store = SimpleNamespace(list_for_workspace=lambda *_: [plain, org], org_default=lambda *_: org, get=lambda _t, _w, i: {"dt-a": org, "dt-b": plain}[i],
                            read_bytes=lambda _t, _w, i: files[i])
    context = SimpleNamespace(tenant_id="t", workspace_id="w")
    reader = SimpleNamespace(read_named=lambda _c, version, fmt, action=None: (template(), "제안서.pptx"))
    counts, first = template_books(context, {}, store=store, reader=reader)
    assert counts["dt-a"] > 0 and "dt-b" not in counts and first is not None
    counts, _ = template_books(context, {"style_source_version_id": "v1"}, store=store, reader=reader)
    assert counts["generate:v1"] > 0
    assert template_books(context, {}, store=None, reader=None) == ({}, None)


def test_saved_template_uses_the_document_it_was_made_from():
    files = {"old": b"A", "new": b"B"}
    saved = SimpleNamespace(source_version_id="old", source_sha256=hashlib.sha256(b"A").hexdigest())
    store = SimpleNamespace(get=lambda *_: saved)
    reader = SimpleNamespace(read_named=lambda _c, version, fmt, action=None: (files[version], "x"))
    context = SimpleNamespace(tenant_id="t", workspace_id="w")
    choice = {"format": "pptx", "origin": "saved", "template_id": "dt", "source_version_id": "new"}
    assert load_sheets(context, choice, store=store, reader=reader) == b"A"
    assert load_sheets(context, {**choice, "source_version_id": None}, store=store, reader=reader) == b"A"
    assert load_sheets(context, {**choice, "template_id": None}, store=store, reader=reader) == b"B"


def test_analysis_records_sheets_and_proposes_the_matrix():
    import test_authoring_outline_analyze as A
    org = SimpleNamespace(id="dt-a", scope="org", format="pptx", name="조직", source_version_id=None, source_sha256=None)
    store = SimpleNamespace(list_for_workspace=lambda *_: [org], org_default=lambda *_: org, read_bytes=lambda *_: template())
    made = A.AuthoringPipeline(A.REGISTRY, A.Reader(), A.LLM(), None, lambda *_: {}, templates=store)
    found = made.analyze(A._job([]), {**A._collected(outline="outline-v1"), "requirements": copy.deepcopy(REQUIREMENTS)})
    assert found["outline"][0]["fill"] == "matrix" and found["outline_meta"]["template_sheets"]["dt-a"] > 0
    assert all(row.get("content_kind") for row in found["outline"][1:])
    assert found["outline_meta"]["next_key"] > int(found["outline"][0]["key"][1:])
