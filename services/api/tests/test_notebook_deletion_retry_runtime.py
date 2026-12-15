"""서버가 켜져 있는 동안 끝나지 않은 노트북 삭제를 주기적으로 이어 간다."""
import asyncio
import dataclasses

from daon2_user_api import runtime
from daon2_user_api.runtime import RuntimeSettings, build_dependencies, create_app


def test_server_resumes_unfinished_deletions_at_start_and_periodically(tmp_path, monkeypatch):
    asyncio.run(_run(tmp_path, monkeypatch))


async def _run(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "_NOTEBOOK_DELETION_RETRY_INTERVAL_SECONDS", 0.02, raising=False)
    calls = []

    class Worker:
        def resume_due(self, stop=None):
            calls.append(stop)
            if len(calls) == 1:
                raise RuntimeError("DB가 잠깐 끊겨도 다음 주기에 다시 한다")
            return 0

    dependencies = dataclasses.replace(build_dependencies(RuntimeSettings.for_test(
        database_path=tmp_path / "runtime.sqlite3", policy_version="identity-policy-v1",
    )), notebook_deletion_worker=Worker())
    app = create_app(dependencies)
    async with app.router.lifespan_context(app):
        async def twice():
            while len(calls) < 2:
                await asyncio.sleep(0.01)
        await asyncio.wait_for(twice(), timeout=3.0)
    assert calls[0] is not None and calls[0].is_set()  # 종료 신호를 받는다
    after = len(calls)
    await asyncio.sleep(0.1)
    assert len(calls) == after  # 종료한 뒤에는 더 돌지 않는다
