"""Reproduce the production incident over a real HTTP connection.

A heavy download is aborted mid-build by closing the client connection;
the server must terminate the build child, free the slot, clean the temp
file, and serve a light download immediately afterwards.
"""

import asyncio
from collections.abc import AsyncIterator
import contextlib
from pathlib import Path
import socket
import threading
import time
from types import SimpleNamespace
from uuid import UUID

from fastapi import FastAPI
from fastapi_keycloak_middleware import get_user
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
import uvicorn

from app.api import api_router
from app.core.database import db_manager as app_db_manager
from app.features.nat.dependencies import (
    get_assomi_file_storage_service,
    get_file_storage_service,
    get_manual_spin_file_storage_service,
)
from app.features.nat.services.persistence.file_storage import FileStorageService
from app.features.nat.services.results import execution
from app.features.nat.services.results.execution import (
    BuildBusyError,
    BuildCancelledError,
    BuildTimeoutError,
    BuildUnavailableError,
)
from app.main import (
    build_busy_handler,
    build_cancelled_handler,
    build_timeout_handler,
    build_unavailable_handler,
)
from tests.factories import (
    make_assomi_task,
    make_batch,
    make_intake,
    make_result_processing_task,
    make_task,
)
from tests.results_helpers import make_artifact_dirs, seed_pipeline

pytestmark = pytest.mark.integration

_HEAVY_ROWS = 60_000


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


async def _seed_heavy(session: AsyncSession, dirs: dict[str, Path]) -> UUID:
    application = dirs['uploads'] / 'application_heavy.csv'
    application.write_text('Дата;IP;Область\n01.01.2026;10.0.0.1;6\n', encoding='utf-8')
    aggregated = dirs['aggregated'] / 'aggregated_heavy.csv'
    aggregated.write_text('h;h\nrow;1\n', encoding='utf-8')
    spin = dirs['aggregated'] / 'spin_heavy.csv'
    with spin.open('w', encoding='utf-8', newline='') as handle:
        handle.write('h;h\n')
        for index in range(_HEAVY_ROWS):
            handle.write(
                f'login{index}@beltel.by;10.0.{index % 256}.{index % 251};'
                f'01.01.2026 00:00:00;Start;F063F9A0644E;6\n'
            )
    assomi = dirs['assomi'] / 'assomi_heavy.csv'
    assomi.write_text('login;address\nlogin@beltel.by;Minsk\n', encoding='utf-8')

    intake = await make_intake(session, file_name='application_heavy.csv')
    batch = await make_batch(session, intake)
    batch.file_name = str(application)
    await make_task(session, batch, status=30, nat_request_id=1)
    aggregation = await make_result_processing_task(
        session,
        batch,
        status='completed',
        output_files=[
            {
                'index': 1,
                'aggregated_path': str(aggregated),
                'spin_matched_path': str(spin),
            }
        ],
    )
    await make_assomi_task(
        session,
        batch,
        aggregation,
        status='completed',
        output_path=str(assomi),
    )
    await session.commit()
    return intake.id


@pytest.fixture
async def live_server(
    migrated_db: str,
    db_session: AsyncSession,
    tmp_path: Path,
) -> AsyncIterator[tuple[str, UUID, UUID]]:
    dirs = make_artifact_dirs(tmp_path)
    light = await seed_pipeline(db_session, dirs)
    heavy_id = await _seed_heavy(db_session, dirs)

    app_db_manager.init(database_url=migrated_db)
    app = FastAPI()
    app.include_router(api_router, prefix='/api')
    app.add_exception_handler(BuildBusyError, build_busy_handler)
    app.add_exception_handler(BuildCancelledError, build_cancelled_handler)
    app.add_exception_handler(BuildTimeoutError, build_timeout_handler)
    app.add_exception_handler(BuildUnavailableError, build_unavailable_handler)

    async def fake_user() -> object:
        return SimpleNamespace()

    app.dependency_overrides[get_user] = fake_user
    app.dependency_overrides[get_file_storage_service] = lambda: FileStorageService(
        base_dir=str(dirs['uploads']), use_date_subdirectory=False
    )
    app.dependency_overrides[get_manual_spin_file_storage_service] = lambda: (
        FileStorageService(
            base_dir=str(dirs['aggregated']), use_date_subdirectory=False
        )
    )
    app.dependency_overrides[get_assomi_file_storage_service] = lambda: (
        FileStorageService(base_dir=str(dirs['assomi']), use_date_subdirectory=False)
    )

    port = _free_port()
    config = uvicorn.Config(
        app, host='127.0.0.1', port=port, log_level='warning', lifespan='off'
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert server.started
    try:
        yield f'http://127.0.0.1:{port}', heavy_id, light.id
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        await app_db_manager.close()


async def test_disconnect_cancels_build_and_frees_slot(
    live_server: tuple[str, UUID, UUID],
) -> None:
    base_url, heavy_id, light_id = live_server
    before = set(execution.RESULTS_TEMP_DIR.glob('*'))

    async with httpx.AsyncClient(
        base_url=base_url, timeout=httpx.Timeout(10.0, read=120.0)
    ) as client:

        async def heavy_download() -> None:
            async with client.stream(
                'GET', f'/api/nat/intakes/{heavy_id}/results'
            ) as response:
                await response.aread()

        task = asyncio.create_task(heavy_download())
        deadline = time.monotonic() + 30
        while not execution._active_processes and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert execution._active_processes, 'build child never started'
        process = next(iter(execution._active_processes))
        await asyncio.sleep(2.0)

        # Abort the request exactly like a proxy/client timeout would.
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        deadline = time.monotonic() + 20
        while execution._active_processes and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        assert not execution._active_processes, 'orphan build still holds the slot'
        assert not process.is_alive(), 'build child was not terminated'

        # The incident regression: a light download must pass immediately.
        started = time.monotonic()
        response = await client.get(f'/api/nat/intakes/{light_id}/results')
        assert response.status_code == 200
        assert time.monotonic() - started < 20
        assert 'results.xlsx' in response.headers['content-disposition']

    assert set(execution.RESULTS_TEMP_DIR.glob('*')) == before
