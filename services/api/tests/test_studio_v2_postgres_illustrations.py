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
        if sql.lstrip().upper().startswith("DELETE") and "studio_v2_assets" in sql:
            raise PermissionError("permission denied for table studio_v2_assets")  # 실제 권한: daon_app은 SELECT·INSERT·UPDATE만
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


def _bundle_connection(current=2):
    connection = FakeConnection(current=current)
    connection.assets = [{"revision_no": current, "kind": "json", "content": FIVE_BUNDLE}]
    return connection


def _save_edit(connection, content, current):
    """편집 저장 트랜잭션처럼 current → current+1 리비전으로 잇는다(묶음은 _copy_lineage 안에서 다시 묶는다). 새 번호를 돌려준다."""
    PostgresStudioV2Repository(FakeStore(connection))._copy_lineage(connection, CTX, OID, current + 1, current, content)
    return current + 1


def _preview(monkeypatch, connection, content, number):
    """뒤에서 도는 미리보기 다시 그리기. 그때 넣은 그림({장: PNG})을 돌려준다."""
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
    try:
        PostgresStudioV2Repository(FakeStore(connection))._attach_edit_assets(CTX, OID, "slides", number)
    finally:
        connection.execute = original
    return seen[0]


def _preview_pictures(monkeypatch, content):
    """FIVE(리비전 2)를 content로 한 번 편집 저장하고, 새 리비전 미리보기에 넣은 그림을 돌려준다."""
    connection = _bundle_connection()
    number = _save_edit(connection, content, 2)
    pictures = _preview(monkeypatch, connection, content, number)
    assert not [sql for sql, _ in connection.calls if sql.lstrip().upper().startswith("DELETE")]
    return pictures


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

def test_delete_then_insert_across_two_edits_keeps_pictures_on_their_headlines():
    """A B C D E → 1차 편집 C 삭제 → 2차 편집 X 삽입(다시 5장). 사이에 뒤 단계(미리보기)가 돌지 않아도 X에는 그림이 없다."""
    import json as _json

    from daon2_user_api.studio_chat_edit import apply_changes
    from daon2_user_api.studio_illustrations import illustrations_for
    connection = _bundle_connection(current=2)
    first = apply_changes("slides", FIVE, [{"op": "delete", "id": "s3"}], {"S1"})
    number = _save_edit(connection, first, 2)
    meta = _json.loads([a for a in connection.assets if a["revision_no"] == number][0]["content"])["meta"]
    assert meta["slide_count"] == 4 and meta["headlines"]["2"] == "넷째"  # 저장 트랜잭션 안에서 지금 장으로 다시 묶었다
    second = apply_changes("slides", first, [{"op": "insert_after", "id": "s1", "content": _cards("X")}], {"S1"})
    assert [s["headline"] for s in second["body"]["slides"]] == ["표지", "X", "둘째", "넷째", "다섯째"]  # 다시 원래 장 수 5
    number = _save_edit(connection, second, number)
    blob = [a for a in connection.assets if a["revision_no"] == number][0]["content"]
    assert illustrations_for(blob, second["body"]["slides"]) == {0: b"P0", 3: b"P3", 4: b"P4"}  # X(1번)에는 그림 없음
    assert not [sql for sql, _ in connection.calls if sql.lstrip().upper().startswith("DELETE")]


def test_delete_and_insert_in_one_edit_at_same_count_follow_headlines(monkeypatch):
    from daon2_user_api.studio_chat_edit import apply_changes
    edited = apply_changes("slides", FIVE, [{"op": "insert_after", "id": "s1", "content": _cards("새 장")},
                                            {"op": "delete", "id": "s3"}], {"S1"})
    assert [s["headline"] for s in edited["body"]["slides"]] == ["표지", "새 장", "둘째", "넷째", "다섯째"]
    assert _preview_pictures(monkeypatch, edited) == {0: b"P0", 3: b"P3", 4: b"P4"}  # 셋째 그림은 짝이 없어 버림


def test_edit_with_no_picture_left_stores_no_bundle():
    connection = _bundle_connection(current=2)
    edited = {**FIVE, "body": {**FIVE["body"], "slides": [_cards("모두 새 제목")]}}
    number = _save_edit(connection, edited, 2)
    assert not [a for a in connection.assets if a["revision_no"] == number]  # 넣지 않는다(지우기도 없다)


def test_fake_connection_rejects_asset_delete_like_the_real_grant():
    import pytest
    with pytest.raises(PermissionError):
        FakeConnection().execute("DELETE FROM studio_v2_assets WHERE revision_no=%s", (3,))


def test_both_edit_paths_reach_the_bundle_rekey():
    """대화 편집·직접 편집 모두 저장 트랜잭션 안의 _copy_lineage에 새 내용을 넘겨 묶음을 다시 묶고, 커밋 뒤 미리보기만 다시 그린다."""
    import inspect

    from daon2_user_api.studio_v2_edit_turns import StudioV2EditTurnsMixin
    assert "_attach_edit_assets_soon(" in inspect.getsource(StudioV2EditTurnsMixin.apply_edit_turn)
    assert "_attach_edit_assets_soon(" in inspect.getsource(PostgresStudioV2Repository.save_user_edit)
    assert "_copy_lineage(connection, context, output_id, number, current, content)" in inspect.getsource(StudioV2EditTurnsMixin._apply_turn_content)
    assert "_copy_lineage(connection, context, output_id, number, current, new_content)" in inspect.getsource(PostgresStudioV2Repository.save_user_edit)
    assert "rekey_bundle(" in inspect.getsource(PostgresStudioV2Repository._carry_bundle)
    assert "rekey_bundle(" not in inspect.getsource(PostgresStudioV2Repository._attach_edit_assets)
