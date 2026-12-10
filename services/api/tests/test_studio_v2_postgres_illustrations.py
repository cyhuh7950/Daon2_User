"""삽화 그림 묶음 자산(디자인 3단계 작업 6): 저장 종류 json, 편집 리비전 이월, 슬라이드에서 만든 동영상·내보내기가 읽는 묶음."""
from __future__ import annotations

import contextlib
from datetime import datetime, timezone

from daon2_user_api import studio_user_edit
from daon2_user_api.studio_illustrations import bundle_meta, pack_illustrations
from daon2_user_api.studio_v2_postgres import PostgresStudioV2Repository
from test_studio_slides_v2_compat import V2_BODY
from test_studio_v2_generation import CTX

OID = "sv2-" + "a" * 32
NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)
CONTENT = {"schema": "studio.slides.v2", "language": "ko", "body": V2_BODY, "warnings": []}
BUNDLE = pack_illustrations({0: b"\x89PNG-cover"}, bundle_meta(V2_BODY["slides"], style="clean"))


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
        if sql.startswith("DELETE FROM studio_v2_assets") and "kind='json'" in sql:
            self.assets = [a for a in self.assets if not (a["revision_no"] == params[-1] and a["kind"] == "json")]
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


# ---------------------------------------------------------------- 장 구성이 바뀐 편집(검토 1차 지적 1)

def _cards(headline):
    return {"visual": "cards", "headline": headline, "items": [{"title": "가", "text": "하나", "value": None},
                                                               {"title": "나", "text": "둘", "value": None}],
            "table": None, "chart": None, "notes": "", "refs": ["S1"]}


FIVE = {"schema": "studio.slides.v2", "language": "ko", "warnings": [], "body": {"title": "발표", "slides": [
    {**V2_BODY["slides"][0], "headline": "표지"}, _cards("둘째"), _cards("셋째"), _cards("넷째"), _cards("다섯째")]}}
FIVE_BUNDLE = pack_illustrations({0: b"P0", 2: b"P2", 3: b"P3", 4: b"P4"}, bundle_meta(FIVE["body"]["slides"]))


def _preview_pictures(monkeypatch, content, connection=None, number=3):
    """편집 리비전 number의 미리보기를 다시 그린다. 그때 넣은 그림({장: PNG})을 돌려준다."""
    if connection is None:
        connection = FakeConnection(current=number)
        connection.assets = [{"revision_no": number, "kind": "json", "content": FIVE_BUNDLE}]
    original = connection.execute

    def execute(sql, params=()):
        if sql.startswith("SELECT content_json FROM studio_v2_revisions"):
            connection.calls.append((sql, tuple(params)))
            return _Rows((content,))
        return original(sql, params)
    connection.execute = execute
    seen = []
    monkeypatch.setattr(studio_user_edit, "edit_assets",
                        lambda type_id, c, illustrations=None: seen.append(illustrations) or ())
    PostgresStudioV2Repository(FakeStore(connection))._attach_edit_assets(CTX, OID, "slides", number)
    connection.execute = original
    return seen[0]


def _carry(connection, number):
    """편집 저장 때 _copy_lineage처럼 묶음을 다음 리비전으로 그대로 옮긴다."""
    connection.assets += [{**a, "revision_no": number + 1} for a in connection.assets if a["revision_no"] == number and a["kind"] == "json"]


def test_chat_edit_delete_moves_pictures_with_their_slides(monkeypatch):
    from daon2_user_api.studio_chat_edit import apply_changes
    edited = apply_changes("slides", FIVE, [{"op": "delete", "id": "s3"}], {"S1"})
    assert [s["headline"] for s in edited["body"]["slides"]] == ["표지", "둘째", "넷째", "다섯째"]
    assert _preview_pictures(monkeypatch, edited) == {0: b"P0", 2: b"P3", 3: b"P4"}  # 옛 4·5번 그림이 새 3·4번으로


def test_chat_edit_insert_keeps_pictures_on_their_headlines(monkeypatch):
    from daon2_user_api.studio_chat_edit import apply_changes
    edited = apply_changes("slides", FIVE, [{"op": "insert_after", "id": "s1", "content": _cards("새 장")}], {"S1"})
    assert [s["headline"] for s in edited["body"]["slides"]] == ["표지", "새 장", "둘째", "셋째", "넷째", "다섯째"]
    assert _preview_pictures(monkeypatch, edited) == {0: b"P0", 3: b"P2", 4: b"P3", 5: b"P4"}


def test_user_edit_reworded_headline_with_same_count_keeps_picture(monkeypatch):
    slides = [dict(s) for s in FIVE["body"]["slides"]]
    slides[2]["headline"] = "셋째를 고친 제목"
    edited = {**FIVE, "body": {**FIVE["body"], "slides": slides}}
    assert _preview_pictures(monkeypatch, edited) == {0: b"P0", 2: b"P2", 3: b"P3", 4: b"P4"}


def test_unmatched_pictures_are_dropped_when_the_count_changes(monkeypatch):
    slides = [dict(s) for s in FIVE["body"]["slides"]][:4]
    slides[2]["headline"] = "다른 제목"  # 셋째 그림의 짝이 없다
    edited = {**FIVE, "body": {**FIVE["body"], "slides": slides}}
    assert _preview_pictures(monkeypatch, edited) == {0: b"P0", 3: b"P3"}


# ---------------------------------------------------------------- 여러 번 편집(검토 2차 지적)

def test_delete_then_insert_across_two_edits_keeps_pictures_on_their_headlines(monkeypatch):
    import json as _json

    from daon2_user_api.studio_chat_edit import apply_changes
    connection = FakeConnection(current=3)
    connection.assets = [{"revision_no": 3, "kind": "json", "content": FIVE_BUNDLE}]
    first = apply_changes("slides", FIVE, [{"op": "delete", "id": "s3"}], {"S1"})
    assert _preview_pictures(monkeypatch, first, connection, 3) == {0: b"P0", 2: b"P3", 3: b"P4"}
    meta = _json.loads([a for a in connection.assets if a["kind"] == "json"][0]["content"])["meta"]
    assert meta["slide_count"] == 4 and meta["headlines"]["2"] == "넷째"  # 이 리비전 묶음을 지금 장으로 다시 묶었다
    _carry(connection, 3)
    second = apply_changes("slides", first, [{"op": "insert_after", "id": "s1", "content": _cards("새 장")}], {"S1"})
    assert [s["headline"] for s in second["body"]["slides"]] == ["표지", "새 장", "둘째", "넷째", "다섯째"]  # 다시 원래 장 수 5
    assert _preview_pictures(monkeypatch, second, connection, 4) == {0: b"P0", 3: b"P3", 4: b"P4"}


def test_delete_and_insert_in_one_edit_at_same_count_follow_headlines(monkeypatch):
    from daon2_user_api.studio_chat_edit import apply_changes
    edited = apply_changes("slides", FIVE, [{"op": "insert_after", "id": "s1", "content": _cards("새 장")},
                                            {"op": "delete", "id": "s3"}], {"S1"})
    assert [s["headline"] for s in edited["body"]["slides"]] == ["표지", "새 장", "둘째", "넷째", "다섯째"]
    assert _preview_pictures(monkeypatch, edited) == {0: b"P0", 3: b"P3", 4: b"P4"}  # 셋째 그림은 짝이 없어 버림


def test_rekey_removes_bundle_when_no_picture_is_left(monkeypatch):
    connection = FakeConnection(current=3)
    connection.assets = [{"revision_no": 3, "kind": "json", "content": FIVE_BUNDLE}]
    slides = [_cards("모두 새 제목")]
    edited = {**FIVE, "body": {**FIVE["body"], "slides": slides}}
    assert _preview_pictures(monkeypatch, edited, connection, 3) == {}
    assert not [a for a in connection.assets if a["kind"] == "json"]


def test_both_edit_paths_reach_the_bundle_rekey():
    """대화 편집(apply_edit_turn)·직접 편집(save_user_edit) 모두 커밋 뒤 _attach_edit_assets(묶음 다시 묶기)로 간다."""
    import inspect

    from daon2_user_api.studio_v2_edit_turns import StudioV2EditTurnsMixin
    assert "_attach_edit_assets_soon(" in inspect.getsource(StudioV2EditTurnsMixin.apply_edit_turn)
    assert "_attach_edit_assets_soon(" in inspect.getsource(PostgresStudioV2Repository.save_user_edit)
    assert "rekey_bundle(" in inspect.getsource(PostgresStudioV2Repository._attach_edit_assets)
