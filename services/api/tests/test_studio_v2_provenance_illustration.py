"""provenance의 삽화 정보: generated_with.illustration 중 공급자·모델·화풍만 내보낸다(연결 이름·그림 설명은 내보내지 않는다)."""
from __future__ import annotations

from test_studio_v2_generation import CTX
from test_studio_v2_postgres_illustrations import NOW, FakeStore, _repo, _Rows


class _Conn:
    def __init__(self, generated_with):
        self.generated_with = generated_with

    def execute(self, sql, params=()):
        if sql.startswith("SELECT output_id,type_id"):
            return _Rows(("sv2", "slides", None, "발표", "completed", None, {}, ["sv-1"], 2, CTX.actor_id, NOW, NOW))
        if sql.startswith("SELECT generated_with FROM studio_v2_revisions"):
            return _Rows((self.generated_with,))
        if sql.startswith("SELECT length(instruction)"):
            return _Rows((False,))
        return _Rows()


def _provenance(generated_with):
    return _repo(_Conn(generated_with)).provenance(CTX, "sv2-" + "a" * 32)


def test_illustration_subset_only_without_connection_or_prompts():
    prov = _provenance({"provider": "text-p", "model": "text-m", "connection": "text-c", "prompt_version": "v1",
                        "illustration": {"provider": "img-p", "model": "img-m", "connection": "secret-conn", "style": "clean", "prompts": ["비밀 설명"]}})
    assert prov["illustration"] == {"provider": "img-p", "model": "img-m", "style": "clean"}
    assert "generated_with" not in prov
    text = repr(prov)
    assert "secret-conn" not in text and "비밀 설명" not in text and "text-m" not in text


def test_absent_without_illustration():
    for generated_with in ({}, {"provider": "p"}, {"illustration": None}, {"illustration": "x"}, {"illustration": {"connection": "c", "prompts": ["a"]}}, None):
        assert "illustration" not in _provenance(generated_with)
