"""연결 시험에 통과한 조합을 잠시 기억해, 같은 조합의 저장에서 다시 시험하지 않게 한다."""
from __future__ import annotations

from daon2_user_api.provider_probe_memory import ProbeMemory


def _remember(memory: ProbeMemory, **overrides) -> None:
    fields = dict(tenant_id="t", user_id="u", connection_id="c", base_url="https://x/v1",
                  adapter_type="openai_compatible", model_ids=("m1", "m2"), credential="key-1")
    fields.update(overrides)
    memory.remember(**fields, models=("M1", "M2"))


def _recall(memory: ProbeMemory, **overrides):
    fields = dict(tenant_id="t", user_id="u", connection_id="c", base_url="https://x/v1",
                  adapter_type="openai_compatible", model_ids=("m2", "m1"), credential="key-1")
    fields.update(overrides)
    return memory.recall(**fields)


def test_same_combination_is_recalled_regardless_of_model_order() -> None:
    memory = ProbeMemory(ttl_seconds=600, clock=lambda: 0.0)
    _remember(memory)
    assert _recall(memory) == ("M1", "M2")


def test_any_change_needs_a_new_test() -> None:
    memory = ProbeMemory(ttl_seconds=600, clock=lambda: 0.0)
    _remember(memory)
    assert _recall(memory, credential="key-2") is None
    assert _recall(memory, base_url="https://y/v1") is None
    assert _recall(memory, model_ids=("m1",)) is None
    assert _recall(memory, model_ids=("m1", "m2", "m3")) is None
    assert _recall(memory, user_id="other") is None
    assert _recall(memory, tenant_id="other") is None
    assert _recall(memory, connection_id="other") is None
    assert _recall(memory, adapter_type="anthropic_compatible") is None


def test_result_expires_after_ttl() -> None:
    now = [0.0]
    memory = ProbeMemory(ttl_seconds=600, clock=lambda: now[0])
    _remember(memory)
    now[0] = 599.0
    assert _recall(memory) == ("M1", "M2")
    now[0] = 601.0
    assert _recall(memory) is None


def test_key_text_is_not_kept() -> None:
    memory = ProbeMemory(ttl_seconds=600, clock=lambda: 0.0)
    _remember(memory, credential="very-secret-key-text")
    assert "very-secret-key-text" not in repr(memory.__dict__)
