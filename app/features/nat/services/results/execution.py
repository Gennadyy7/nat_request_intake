"""Isolated execution of heavy result-artifact builds (XLSX, multi-part ZIP).

A single spawned worker process keeps build memory and CPU out of the API
event loop; an OOM-killed child cannot take the API down (BrokenProcessPool
is recovered by recreating the pool). A semaphore bounds concurrent builds;
waiters past the queue timeout get a busy error (503 upstream).

Trade-off: stdlib cannot kill a running pool task, so on build timeout the
child finishes its current job (bounded by max_workers=1) while the next
build queues behind it; memory never multiplies.
"""

import asyncio
import atexit
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import functools
import multiprocessing
import os
from pathlib import Path
import tempfile
import time

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

RESULTS_TEMP_DIR = Path(tempfile.gettempdir()) / 'nat-request-intake-results'
_SWEEP_MAX_AGE_SECONDS = 24 * 3600
_executor: ProcessPoolExecutor | None = None
# asyncio.Semaphore binds to the loop of first use; keep one per running loop
# (single stable loop under uvicorn, fresh loops in tests/embedded use).
_build_gate: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _build_gate
    loop = asyncio.get_running_loop()
    if _build_gate is None or _build_gate[0] is not loop:
        _build_gate = (loop, asyncio.Semaphore(1))
    return _build_gate[1]


class BuildBusyError(Exception):
    """Another build holds the single build slot past the queue timeout."""


class BuildTimeoutError(Exception):
    """The build exceeded its time budget."""


class BuildUnavailableError(Exception):
    """The build worker process died (e.g. OOM); pool was recreated."""


def new_results_temp_path(suffix: str) -> Path:
    RESULTS_TEMP_DIR.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(suffix=suffix, dir=RESULTS_TEMP_DIR)
    os.close(fd)
    return Path(name)


def sweep_stale_results() -> int:
    if not RESULTS_TEMP_DIR.is_dir():
        return 0
    removed = 0
    now = time.time()
    for entry in RESULTS_TEMP_DIR.iterdir():
        try:
            if entry.is_file() and now - entry.stat().st_mtime > _SWEEP_MAX_AGE_SECONDS:
                entry.unlink(missing_ok=True)
                removed += 1
        except OSError:
            logger.warning('Failed to sweep stale result artifact: {}', entry)
    return removed


def _get_executor() -> ProcessPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ProcessPoolExecutor(
            max_workers=1,
            mp_context=multiprocessing.get_context('spawn'),
        )
        atexit.register(_reset_executor)
    return _executor


def _reset_executor() -> None:
    global _executor
    if _executor is not None:
        _executor.shutdown(wait=False, cancel_futures=True)
    _executor = None


async def shutdown_build_executor() -> None:
    _reset_executor()


async def run_isolated_build[**P, T](
    fn: Callable[P, T],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> T:
    semaphore = _get_semaphore()
    try:
        await asyncio.wait_for(
            semaphore.acquire(),
            timeout=settings.NAT_RESULTS_BUILD_QUEUE_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        raise BuildBusyError('Result build slot is busy') from None
    try:
        loop = asyncio.get_running_loop()
        job = functools.partial(fn, *args, **kwargs)
        try:
            return await asyncio.wait_for(
                loop.run_in_executor(_get_executor(), job),
                timeout=settings.NAT_RESULTS_BUILD_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            raise BuildTimeoutError('Result build exceeded time budget') from None
        except BrokenProcessPool:
            _reset_executor()
            raise BuildUnavailableError('Result build worker died') from None
    finally:
        semaphore.release()
