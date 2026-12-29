from pathlib import Path
import zipfile

from openpyxl import load_workbook
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.unit_of_work.sqlalchemy import SQLAlchemyUnitOfWork
from app.features.nat.services.listing.result_processing_query_service import (
    ResultProcessingQueryService,
)
from app.features.nat.services.persistence.file_storage import FileStorageService
from app.features.nat.services.results.intake_results_service import (
    IntakeResultsService,
)
from app.features.nat.services.results.sheet_plan import ResultFileStorages
from tests.results_helpers import make_artifact_dirs, seed_pipeline

pytestmark = pytest.mark.integration


def _storages(dirs: dict[str, Path]) -> ResultFileStorages:
    return ResultFileStorages(
        nat_upload=FileStorageService(
            base_dir=str(dirs['uploads']), use_date_subdirectory=False
        ),
        spin=FileStorageService(
            base_dir=str(dirs['aggregated']), use_date_subdirectory=False
        ),
        assomi=FileStorageService(
            base_dir=str(dirs['assomi']), use_date_subdirectory=False
        ),
    )


async def test_resolve_download_valid_workbook_and_released_connection(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    dirs = make_artifact_dirs(tmp_path)
    intake = await seed_pipeline(db_session, dirs)
    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)
    async with SQLAlchemyUnitOfWork(factory) as uow:
        service = IntakeResultsService(
            uow=uow,
            nat_upload_storage=_storages(dirs).nat_upload,
            spin_storage=_storages(dirs).spin,
            assomi_storage=_storages(dirs).assomi,
            merge_stage_files=True,
        )
        result = await service.resolve_download(intake.id)
        # Early commit must return the connection to the pool before the build.
        assert db_engine.pool.checkedout() == 0

    assert result.status == 'ok'
    assert result.descriptor is not None
    workbook = load_workbook(result.descriptor.path, read_only=True)
    try:
        assert workbook.sheetnames == ['Заявка', 'NAT', 'SPIN', 'ASSOMI']
        assert sum(1 for _ in workbook['NAT'].iter_rows(values_only=True)) == 3
        assert sum(1 for _ in workbook['SPIN'].iter_rows(values_only=True)) == 2
    finally:
        workbook.close()
    result.descriptor.cleanup_path.unlink(missing_ok=True)


async def test_merged_parts_produce_single_stage_sheet(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    dirs = make_artifact_dirs(tmp_path)
    intake = await seed_pipeline(db_session, dirs, parts=2)
    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)
    async with SQLAlchemyUnitOfWork(factory) as uow:
        service = IntakeResultsService(
            uow=uow,
            nat_upload_storage=_storages(dirs).nat_upload,
            spin_storage=_storages(dirs).spin,
            assomi_storage=_storages(dirs).assomi,
            merge_stage_files=True,
        )
        result = await service.resolve_download(intake.id)

    assert result.status == 'ok'
    assert result.descriptor is not None
    workbook = load_workbook(result.descriptor.path, read_only=True)
    try:
        # part1: header + 2 rows; part2: 2 rows (header skipped) = 5
        assert sum(1 for _ in workbook['NAT'].iter_rows(values_only=True)) == 5
        # SPIN parts: header + 1 row each; merged = header + 2 rows = 3
        assert sum(1 for _ in workbook['SPIN'].iter_rows(values_only=True)) == 3
    finally:
        workbook.close()
    result.descriptor.cleanup_path.unlink(missing_ok=True)


async def test_zip_stage_download_releases_connection(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    dirs = make_artifact_dirs(tmp_path)
    intake = await seed_pipeline(db_session, dirs, parts=2)
    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)
    async with SQLAlchemyUnitOfWork(factory) as uow:
        batch = await uow.nat_batches.get_by_intake_id(intake.id)
        assert batch is not None
        task = await uow.nat_result_processing_tasks.get_by_batch_id(batch.id)
        assert task is not None
        service = ResultProcessingQueryService(
            uow=uow,
            file_storage=_storages(dirs).spin,
        )
        result = await service.resolve_aggregated_file(task.id)
        assert db_engine.pool.checkedout() == 0

    assert result.status == 'ok'
    assert result.descriptor is not None
    assert result.descriptor.cleanup_path is not None
    with zipfile.ZipFile(result.descriptor.cleanup_path) as archive:
        assert len(archive.namelist()) == 2
    result.descriptor.cleanup_path.unlink(missing_ok=True)


async def test_not_ready_pipeline_is_not_built(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    dirs = make_artifact_dirs(tmp_path)
    intake = await seed_pipeline(db_session, dirs, terminal=False)
    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)
    async with SQLAlchemyUnitOfWork(factory) as uow:
        service = IntakeResultsService(
            uow=uow,
            nat_upload_storage=_storages(dirs).nat_upload,
            spin_storage=_storages(dirs).spin,
            assomi_storage=_storages(dirs).assomi,
            merge_stage_files=True,
        )
        result = await service.resolve_download(intake.id)
    assert result.status == 'not_ready'
