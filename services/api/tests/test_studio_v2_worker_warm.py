"""작업 서버 시작 때 장표 글자 예산을 미리 재기 시작한다(WO-N12 후속3)."""

from __future__ import annotations

from types import SimpleNamespace

from daon2_user_api import studio_v2_worker


def test_main_starts_capacity_warm_up_before_taking_jobs(monkeypatch):
    order = []
    settings = SimpleNamespace(enabled=True, database_dsn="x", user_concurrency=1, global_concurrency=1, worker_id="w",
                               lease_seconds=60, poll_seconds=1)
    monkeypatch.setattr(studio_v2_worker.StudioV2WorkerSettings, "from_env", staticmethod(lambda: settings))
    monkeypatch.setattr(studio_v2_worker, "PostgresCloudStore", lambda dsn: SimpleNamespace(close=lambda: order.append("close")))
    monkeypatch.setattr(studio_v2_worker, "PostgresStudioV2Queue", lambda *a, **k: object())
    monkeypatch.setattr(studio_v2_worker, "PostgresStudioV2Repository", lambda *a, **k: object())
    monkeypatch.setattr(studio_v2_worker, "_registry", lambda store: SimpleNamespace(overview=lambda: None))
    monkeypatch.setattr(studio_v2_worker, "start_warm", lambda stop=None: order.append(("warm", stop)))
    monkeypatch.setattr(studio_v2_worker.signal, "signal", lambda *a: None)  # 시험 프로세스의 실제 신호 처리기를 바꾸지 않는다

    class Worker:
        def __init__(self, *a, **k):
            pass

        def run_forever(self, stop, poll_seconds):
            order.append(("run", stop))

    monkeypatch.setattr(studio_v2_worker, "StudioV2Worker", Worker)
    studio_v2_worker.main()
    assert [step[0] if isinstance(step, tuple) else step for step in order] == ["warm", "run", "close"]
    assert order[0][1] is order[1][1]  # 같은 멈춤 신호로 함께 멈춘다


def test_disabled_worker_does_not_warm(monkeypatch):
    monkeypatch.setattr(studio_v2_worker.StudioV2WorkerSettings, "from_env", staticmethod(lambda: SimpleNamespace(enabled=False)))
    monkeypatch.setattr(studio_v2_worker, "start_warm", lambda stop=None: (_ for _ in ()).throw(AssertionError("warm")))
    studio_v2_worker.main()
