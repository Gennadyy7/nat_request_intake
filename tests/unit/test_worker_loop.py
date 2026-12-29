from typing import Any

import pytest

from nat_task_status_worker.app import main as worker_main
from nat_task_status_worker.app.features.task_status.services.worker import (
    WorkerCycleStats,
)


class _StopLoopError(Exception):
    pass


class _ScriptedService:
    def __init__(self, script: list[WorkerCycleStats | None]) -> None:
        self._script = script
        self._index = 0

    async def run_once(self) -> WorkerCycleStats:
        item = self._script[self._index]
        self._index += 1
        if item is None:
            raise RuntimeError('cycle crashed')
        return item


async def test_worker_loop_applies_aimd_to_sleep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script: list[WorkerCycleStats | None] = [
        WorkerCycleStats(),
        WorkerCycleStats(dispatch_transient_errors=1),
        None,
        WorkerCycleStats(poll_transient_errors=2),
        WorkerCycleStats(),
    ]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) >= 5:
            raise _StopLoopError

    monkeypatch.setattr(worker_main.asyncio, 'sleep', fake_sleep)
    service: Any = _ScriptedService(script)
    with pytest.raises(_StopLoopError):
        await worker_main._worker_loop(service)
    # base=15 (conftest env): clean→15, transient→30, crash→60, transient→120, clean→105
    assert sleeps == [15, 30, 60, 120, 105]
