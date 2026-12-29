"""Isolated-build guard tests. Spawn real child processes (no Docker needed)."""

import os
from pathlib import Path
import signal
import time

import pytest

from app.features.nat.services.results import execution
from app.features.nat.services.results.execution import (
    BuildBusyError,
    BuildTimeoutError,
    BuildUnavailableError,
    run_isolated_build,
    sweep_stale_results,
)
from app.features.nat.services.results.workbook import (
    SheetInput,
    build_workbook_to_temp,
)


def _child_pid() -> int:
    return os.getpid()


def _echo(value: int) -> int:
    return value


def _slow_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _boom() -> None:
    raise RuntimeError('child failed')


async def test_build_runs_in_separate_process() -> None:
    assert await run_isolated_build(_child_pid) != os.getpid()
    assert await run_isolated_build(_echo, 42) == 42


async def test_busy_slot_raises_after_queue_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        execution.settings, 'NAT_RESULTS_BUILD_QUEUE_TIMEOUT_SECONDS', 1
    )
    semaphore = execution._get_semaphore()
    await semaphore.acquire()
    try:
        with pytest.raises(BuildBusyError):
            await run_isolated_build(_echo, 1)
    finally:
        semaphore.release()


async def test_build_timeout_releases_semaphore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(execution.settings, 'NAT_RESULTS_BUILD_TIMEOUT_SECONDS', 1)
    try:
        with pytest.raises(BuildTimeoutError):
            await run_isolated_build(_slow_sleep, 2.0)
        assert execution._get_semaphore()._value == 1
    finally:
        execution._reset_executor()


async def test_child_failure_propagates() -> None:
    with pytest.raises(RuntimeError, match='child failed'):
        await run_isolated_build(_boom)


async def test_failed_workbook_build_leaves_no_temp_file() -> None:
    before = set(execution.RESULTS_TEMP_DIR.glob('*'))
    missing = Path(execution.RESULTS_TEMP_DIR) / 'definitely-missing.csv'
    with pytest.raises(FileNotFoundError):
        await run_isolated_build(
            build_workbook_to_temp,
            (SheetInput(title='NAT', source='csv', paths=(missing,)),),
        )
    assert set(execution.RESULTS_TEMP_DIR.glob('*')) == before


async def test_broken_pool_is_recovered() -> None:
    assert await run_isolated_build(_echo, 1) == 1
    executor = execution._get_executor()
    child_pids = list(executor._processes)
    assert child_pids
    os.kill(child_pids[0], signal.SIGTERM)
    with pytest.raises(BuildUnavailableError):
        await run_isolated_build(_echo, 2)
    assert await run_isolated_build(_echo, 3) == 3


def test_sweep_removes_only_stale_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execution, 'RESULTS_TEMP_DIR', tmp_path)
    stale = tmp_path / 'stale.xlsx'
    fresh = tmp_path / 'fresh.xlsx'
    stale.write_bytes(b'x')
    fresh.write_bytes(b'x')
    old = time.time() - 25 * 3600
    os.utime(stale, (old, old))
    assert sweep_stale_results() == 1
    assert not stale.exists()
    assert fresh.exists()
