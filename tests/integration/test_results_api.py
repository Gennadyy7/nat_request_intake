"""API-level results download tests without a Keycloak server.

A bare FastAPI app mounts the real api_router; auth and storage dependencies
are overridden, PostgreSQL and artifact files are real.
"""

from collections.abc import AsyncIterator
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi_keycloak_middleware import get_user
import httpx
from openpyxl import load_workbook
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import api_router
from app.core.database import db_manager as app_db_manager
from app.features.nat.dependencies import (
    get_assomi_file_storage_service,
    get_file_storage_service,
    get_manual_spin_file_storage_service,
)
from app.features.nat.services.persistence.file_storage import FileStorageService
from app.features.nat.services.results import execution
from app.features.nat.services.results.execution import BuildBusyError
from app.main import build_busy_handler
from tests.results_helpers import make_artifact_dirs, seed_pipeline

pytestmark = pytest.mark.integration


@pytest.fixture
async def api_client(
    migrated_db: str,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, Path]]]:
    dirs = make_artifact_dirs(tmp_path)
    app_db_manager.init(database_url=migrated_db)

    app = FastAPI()
    app.include_router(api_router, prefix='/api')
    app.add_exception_handler(BuildBusyError, build_busy_handler)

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

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url='http://testapi'
    ) as client:
        try:
            yield client, dirs
        finally:
            await app_db_manager.close()


async def test_results_download_200_and_temp_cleanup(
    api_client: tuple[httpx.AsyncClient, dict[str, Path]],
    db_session: AsyncSession,
) -> None:
    client, dirs = api_client
    intake = await seed_pipeline(db_session, dirs)
    before = set(execution.RESULTS_TEMP_DIR.glob('*'))

    response = await client.get(f'/api/nat/intakes/{intake.id}/results')

    assert response.status_code == 200
    assert 'intake_1_results.xlsx' in response.headers['content-disposition']
    workbook = load_workbook(BytesIO(response.content), read_only=True)
    try:
        assert workbook.sheetnames == ['Заявка', 'NAT', 'SPIN', 'ASSOMI']
    finally:
        workbook.close()
    # BackgroundTask must remove the temp artifact after the response.
    assert set(execution.RESULTS_TEMP_DIR.glob('*')) == before


async def test_results_download_404_unknown_intake(
    api_client: tuple[httpx.AsyncClient, dict[str, Path]],
) -> None:
    client, _ = api_client
    response = await client.get(f'/api/nat/intakes/{uuid4()}/results')
    assert response.status_code == 404


async def test_results_download_409_non_terminal(
    api_client: tuple[httpx.AsyncClient, dict[str, Path]],
    db_session: AsyncSession,
) -> None:
    client, dirs = api_client
    intake = await seed_pipeline(db_session, dirs, terminal=False)
    response = await client.get(f'/api/nat/intakes/{intake.id}/results')
    assert response.status_code == 409


async def test_results_download_404_empty_artifacts(
    api_client: tuple[httpx.AsyncClient, dict[str, Path]],
    db_session: AsyncSession,
) -> None:
    client, dirs = api_client
    intake = await seed_pipeline(db_session, dirs, readable_artifacts=False)
    response = await client.get(f'/api/nat/intakes/{intake.id}/results')
    assert response.status_code == 404


async def test_results_download_503_when_busy(
    api_client: tuple[httpx.AsyncClient, dict[str, Path]],
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, dirs = api_client
    intake = await seed_pipeline(db_session, dirs)
    monkeypatch.setattr(
        execution.settings, 'NAT_RESULTS_BUILD_QUEUE_TIMEOUT_SECONDS', 1
    )
    semaphore = execution._get_semaphore()
    await semaphore.acquire()
    try:
        response = await client.get(f'/api/nat/intakes/{intake.id}/results')
    finally:
        semaphore.release()
    assert response.status_code == 503
    assert response.headers['retry-after'] == '30'
