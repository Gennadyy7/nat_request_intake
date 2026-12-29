"""Isolated-build guard tests. Spawn real child processes (no Docker needed)."""

import asyncio
import os
from pathlib import Path
import signal
import time

import pytest

from app.features.nat.services.results import execution
from app.features.nat.services.results.execution import (
    BuildBusyError,
    BuildCancelledError,
    BuildTimeoutError,
    BuildUnavailableError,
    run_isolated_build,
    sweep_stale_results,
)
from app.features.nat.services.results.workbook import SheetInput
from app.features.nat.services.results.xlsx_builder import build_results_xlsx_file


def _child_pid() -> int:
    return os.getpid()


def _echo(value: int) -> int:
    return value


def _slow_sleep(seconds: float) -> None:
    time.sleep(seconds)


def _boom() -> None:
    raise RuntimeError('child failed')


async def test_build_runs_in_separate_process() -> None:
    assert await run_isolated_build(_child_pid, None) != os.getpid()
    assert await run_isolated_build(_echo, None, 42) == 42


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
            await run_isolated_build(_echo, None, 1)
    finally:
        semaphore.release()


async def test_timeout_terminates_child_and_frees_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(execution.settings, 'NAT_RESULTS_BUILD_TIMEOUT_SECONDS', 1)
    task = asyncio.create_task(run_isolated_build(_slow_sleep, None, 30.0))
    deadline = time.monotonic() + 10
    while not execution._active_processes and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert execution._active_processes
    process = next(iter(execution._active_processes))
    with pytest.raises(BuildTimeoutError):
        await task
    assert execution._get_semaphore()._value == 1
    assert execution._active_processes == set()
    assert not process.is_alive(), 'child must be terminated, not orphaned'
    # No orphan may queue ahead of the next build: it must run immediately.
    started = time.monotonic()
    assert await run_isolated_build(_echo, None, 1) == 1
    assert time.monotonic() - started < 5


async def test_cancel_probe_terminates_child_and_frees_slot() -> None:
    calls = 0

    async def probe() -> bool:
        nonlocal calls
        calls += 1
        return calls > 1

    with pytest.raises(BuildCancelledError):
        await run_isolated_build(_slow_sleep, probe, 30.0)
    assert execution._get_semaphore()._value == 1
    assert execution._active_processes == set()
    started = time.monotonic()
    assert await run_isolated_build(_echo, None, 2) == 2
    assert time.monotonic() - started < 5


async def test_child_failure_propagates() -> None:
    with pytest.raises(RuntimeError, match='child failed'):
        await run_isolated_build(_boom, None)
    assert execution._active_processes == set()


async def test_failed_workbook_build_leaves_no_temp_file() -> None:
    before = set(execution.RESULTS_TEMP_DIR.glob('*'))
    missing = Path(execution.RESULTS_TEMP_DIR) / 'definitely-missing.csv'
    with pytest.raises(FileNotFoundError):
        await build_results_xlsx_file(
            sheets=(SheetInput(title='NAT', source='csv', paths=(missing,)),),
        )
    assert set(execution.RESULTS_TEMP_DIR.glob('*')) == before


async def test_child_death_surfaces_as_unavailable() -> None:
    task = asyncio.create_task(run_isolated_build(_slow_sleep, None, 30.0))
    while not execution._active_processes:
        await asyncio.sleep(0.05)
    process = next(iter(execution._active_processes))
    assert process.pid is not None
    os.kill(process.pid, signal.SIGTERM)
    with pytest.raises(BuildUnavailableError):
        await task
    assert execution._active_processes == set()
    assert await run_isolated_build(_echo, None, 3) == 3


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
