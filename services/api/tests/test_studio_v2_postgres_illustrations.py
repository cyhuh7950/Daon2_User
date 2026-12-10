"""삽화 그림 묶음 자산(디자인 3단계 작업 6): 저장 종류 json, 편집 리비전 이월, 슬라이드에서 만든 동영상·내보내기가 읽는 묶음."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone

from daon2_user_api import studio_user_edit
from daon2_user_api.studio_illustrations import pack_illustrations
from daon2_user_api.studio_v2_postgres import PostgresStudioV2Repository
from test_studio_slides_v2_compat import V2_BODY
from test_studio_v2_generation import CTX

OID = "sv2-" + "a" * 32
NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)
CONTENT = {"schema": "studio.slides.v2", "language": "ko", "body": V2_BODY, "warnings": []}
BUNDLE = pack_illustrations({0: b"\x89PNG-cover"}, {"style": "clean"})


class _Rows:
    def __init__(self, row=None, rows=()):
        self._row, self._rows = row, list(rows)

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows


class FakeConnection:
    """SQL 머리말로 답하는 가짜 연결. 자산 표는 목록으로 흉내 낸다."""

    def __init__(self, current=2):
        self.current = current
        self.calls: list[tuple[str, tuple]] = []
        self.assets = [{"revision_no": current, "kind": "json", "content": BUNDLE}, {"revision_no": current, "kind": "png", "content": b"P"}]

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        if sql.startswith("SELECT output_id,type_id"):
            return _Rows(("sv2", "slides", None, "발표", "completed", None, {}, ["sv-1"], self.current, CTX.actor_id, NOW, NOW))
        if sql.startswith("SELECT content_json FROM studio_v2_revisions"):
            return _Rows((CONTENT,))
        if sql.startswith("SELECT ref_id FROM studio_v2_evidence"):
            return _Rows(rows=[("S1",)])
        if sql.startswith("UPDATE studio_v2_outputs SET current_revision"):
            self.current += 1
            return _Rows((self.current,))
        if sql.startswith("INSERT INTO studio_v2_assets") and " SELECT " in sql:
            asset_id, number, _key, _t, _w, _o, source = params
            for row in [a for a in self.assets if a["revision_no"] == source and a["kind"] == "json"][:1]:
                self.assets.append({**row, "revision_no": number})
            return _Rows()
        if sql.startswith("INSERT INTO studio_v2_assets"):
            self.assets.append({"revision_no": params[4], "kind": params[5], "content": params[-1]})
            return _Rows()
        if sql.startswith("SELECT content FROM studio_v2_assets"):
            found = [a for a in self.assets if a["revision_no"] == params[-1] and a["kind"] == "json"]
            return _Rows((found[0]["content"],) if found else None)
        return _Rows()


class FakeStore:
    def __init__(self, connection):
        self.connection = connection

    @contextlib.contextmanager
    def _transaction(self, context):
        yield self.connection


def _repo(connection):
    repo = PostgresStudioV2Repository(FakeStore(connection))
    repo._attach_edit_assets_soon = lambda *args: None  # 뒤 그림 그리기는 따로 시험한다
    return repo


def test_add_revision_accepts_json_bundle_asset():
    connection = FakeConnection()
    number = _repo(connection).add_revision(CTX, OID, "generated", CONTENT, assets=[
        {"kind": "json", "content_type": "application/json", "content": BUNDLE}])
    assert number == 3
    assert {"revision_no": 3, "kind": "json", "content": BUNDLE} in connection.assets


def test_edit_revision_carries_illustration_bundle():
    connection = FakeConnection(current=2)
    number = _repo(connection).save_user_edit(CTX, OID, {"body": V2_BODY})
    assert number == 3
    carried = [a for a in connection.assets if a["revision_no"] == 3 and a["kind"] == "json"]
    assert carried == [{"revision_no": 3, "kind": "json", "content": BUNDLE}]  # 같은 그림 묶음
    assert not [a for a in connection.assets if a["revision_no"] == 3 and a["kind"] == "png"]  # 화면 그림은 다시 그린다


def test_edit_preview_is_redrawn_with_the_carried_pictures(monkeypatch):
    connection = FakeConnection(current=3)
    connection.assets.append({"revision_no": 3, "kind": "json", "content": BUNDLE})
    seen = []
    monkeypatch.setattr(studio_user_edit, "edit_assets",
                        lambda type_id, content, illustrations=None: seen.append(illustrations) or (
                            {"kind": "png", "content_type": "image/png", "content": b"NEW"},))
    PostgresStudioV2Repository(FakeStore(connection))._attach_edit_assets(CTX, OID, "slides", 3)
    assert seen == [{0: b"\x89PNG-cover"}]
    assert {"revision_no": 3, "kind": "png", "content": b"NEW"} in connection.assets


def test_export_pptx_fills_pictures_from_the_revision_bundle(monkeypatch):
    from daon2_user_api import studio_slide_render
    from daon2_user_api.studio_v2_service import StudioV2Service
    service = StudioV2Service.__new__(StudioV2Service)
    output = {"output_id": OID, "type_id": "slides", "title": "발표", "status": "completed", "evidence": [],
              "revision": {"revision_no": 4, "content": CONTENT}}
    service.get_output = lambda ctx, oid, rev: output
    asked = []
    service.illustration_bundle = lambda ctx, oid, number: asked.append(number) or BUNDLE
    seen = []
    original = studio_slide_render.deck_pptx
    monkeypatch.setattr(studio_slide_render, "deck_pptx", lambda body, illustrations=None: seen.append(illustrations) or original(body))
    service.export(CTX, OID, "pptx", 4)
    assert asked == [4] and seen == [{0: b"\x89PNG-cover"}]
