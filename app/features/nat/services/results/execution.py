"""Isolated execution of heavy result-artifact builds (XLSX, multi-part ZIP).

Each build runs in a one-shot spawned process; the parent owns the destination
file and the slot (semaphore). On budget timeout or client disconnect the child
is terminated, so an abandoned build never blocks the slot for other requests.
A child that dies on its own (e.g. OOM) surfaces as BuildUnavailableError and
cannot take the API process down.
"""

import asyncio
import atexit
from collections.abc import Awaitable, Callable
import multiprocessing
from multiprocessing.process import BaseProcess
import os
from pathlib import Path
import tempfile
import time
from typing import Protocol, cast

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

RESULTS_TEMP_DIR = Path(tempfile.gettempdir()) / 'nat-request-intake-results'
_SWEEP_MAX_AGE_SECONDS = 24 * 3600
_POLL_SECONDS = 0.5
# asyncio.Semaphore binds to the loop of first use; keep one per running loop
# (single stable loop under uvicorn, fresh loops in tests/embedded use).
_build_gate: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None
_active_processes: set[BaseProcess] = set()


def _get_semaphore() -> asyncio.Semaphore:
    global _build_gate
    loop = asyncio.get_running_loop()
    if _build_gate is None or _build_gate[0] is not loop:
        _build_gate = (loop, asyncio.Semaphore(1))
    return _build_gate[1]


class BuildBusyError(Exception):
    """Another build holds the single build slot past the queue timeout."""


class BuildTimeoutError(Exception):
    """The build exceeded its time budget; the child was terminated."""


class BuildCancelledError(Exception):
    """The client disconnected; the child was terminated."""


class BuildUnavailableError(Exception):
    """The build worker process died on its own (e.g. OOM)."""


class BuildExecutionError(Exception):
    """The build failed in the child and the exception could not be transferred."""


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


class _BuildTarget(Protocol):
    def __call__(self, *args: object, **kwargs: object) -> object: ...


# typeshed aliases multiprocessing.connection.Connection to Any; use a
# structural protocol instead to keep strict typing.
class _SendConn(Protocol):
    def send(self, obj: object) -> None: ...
    def close(self) -> None: ...


def _child_main(
    send_conn: _SendConn,
    fn: _BuildTarget,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> None:
    try:
        result = fn(*args, **kwargs)
        send_conn.send(('ok', result))
    except BaseException as exc:
        try:
            send_conn.send(('err', exc))
        except Exception:
            send_conn.send(('err_repr', repr(exc)))
    finally:
        send_conn.close()


def _terminate_sync(process: BaseProcess) -> None:
    if process.is_alive():
        process.terminate()
        process.join(timeout=5)
        if process.is_alive():
            process.kill()
            process.join(timeout=5)
    else:
        process.join(timeout=1)


def _terminate_all_sync() -> None:
    for process in list(_active_processes):
        _terminate_sync(process)
    _active_processes.clear()


async def shutdown_build_executor() -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, _terminate_all_sync)


atexit.register(_terminate_all_sync)


async def run_isolated_build[**P, T](
    fn: Callable[P, T],
    should_cancel: Callable[[], Awaitable[bool]] | None,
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

    loop = asyncio.get_running_loop()
    ctx = multiprocessing.get_context('spawn')
    recv_conn, send_conn = ctx.Pipe(duplex=False)
    process = ctx.Process(
        target=_child_main,
        args=(send_conn, fn, args, kwargs),
        daemon=True,
    )
    try:
        process.start()
        send_conn.close()
        _active_processes.add(process)
        deadline = loop.time() + settings.NAT_RESULTS_BUILD_TIMEOUT_SECONDS
        while True:
            if should_cancel is not None and await should_cancel():
                raise BuildCancelledError('Client disconnected during result build')
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise BuildTimeoutError('Result build exceeded time budget')
            has_data = await loop.run_in_executor(
                None, recv_conn.poll, min(_POLL_SECONDS, remaining)
            )
            if has_data:
                payload: object = recv_conn.recv()
                break
            if not process.is_alive():
                raise BuildUnavailableError('Result build worker died')
        if isinstance(payload, tuple) and len(payload) == 2:
            kind, value = payload
            if kind == 'ok':
                return cast(T, value)
            if kind == 'err' and isinstance(value, BaseException):
                raise value
        raise BuildExecutionError(str(payload))
    finally:
        _active_processes.discard(process)
        await loop.run_in_executor(None, _terminate_sync, process)
        recv_conn.close()
        semaphore.release()
