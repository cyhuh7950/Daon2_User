"""연결 시험에 통과한 조합(Key·주소·방식·모델)을 잠시 기억한다.

같은 조합으로 곧바로 저장하거나 내 계정 Key를 저장할 때 같은 시험을 다시 하지 않게 한다.
Key 원문은 남기지 않고, 프로세스마다 새로 만드는 비밀값으로 만든 지문만 남긴다.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable, Sequence

PROBE_MEMORY_TTL_SECONDS = 600  # 10분


class ProbeMemory:
    def __init__(self, *, ttl_seconds: float = PROBE_MEMORY_TTL_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl_seconds
        self._clock = clock
        self._salt = secrets.token_bytes(32)
        self._entries: dict[str, tuple[float, tuple[object, ...]]] = {}
        self._lock = threading.Lock()

    def _key(self, *, tenant_id: str, user_id: str, connection_id: str, base_url: str,
             adapter_type: str, model_ids: Sequence[str], credential: str | None) -> str:
        parts = [tenant_id, user_id, connection_id, base_url.rstrip("/"), adapter_type,
                 "\x1f".join(sorted(set(model_ids))), credential or ""]
        return hmac.new(self._salt, "\x1e".join(parts).encode("utf-8"), hashlib.sha256).hexdigest()

    def remember(self, *, models: Sequence[object], **fields) -> None:
        key = self._key(**fields)
        now = self._clock()
        with self._lock:
            self._entries = {k: v for k, v in self._entries.items() if v[0] > now}
            self._entries[key] = (now + self._ttl, tuple(models))

    def recall(self, **fields) -> tuple[object, ...] | None:
        key = self._key(**fields)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry[0] <= self._clock():
                return None
            return entry[1]
