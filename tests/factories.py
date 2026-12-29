"""Deterministic domain factories for repository/worker tests."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.features.assomi.models import AssomiTask
from app.features.nat.models import (
    GLOBAL_PROCESSING_SINGLETON_ID,
    NatBatch,
    NatGlobalProcessing,
    NatIntake,
    NatResultProcessingTask,
    NatTask,
)

EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


async def make_intake(
    session: AsyncSession,
    *,
    source: str = 'nat',
    status: str = 'accepted',
    sender_email: str = 'user@example.com',
    file_name: str = 'upload.csv',
) -> NatIntake:
    intake = NatIntake(
        id=uuid4(),
        sender_email=sender_email,
        file_name=file_name,
        status=status,
        source=source,
    )
    session.add(intake)
    await session.flush()
    return intake


async def make_batch(
    session: AsyncSession,
    intake: NatIntake,
    *,
    processing_paused: bool = False,
    row_count: int = 1,
) -> NatBatch:
    batch = NatBatch(
        id=uuid4(),
        intake_id=intake.id,
        file_name='/app/backend/uploads/nat/upload.csv',
        row_count=row_count,
        processing_paused=processing_paused,
    )
    session.add(batch)
    await session.flush()
    return batch


async def make_task(
    session: AsyncSession,
    batch: NatBatch,
    *,
    task_id: UUID | None = None,
    status: int | None = None,
    nat_request_id: int | None = None,
    error_message: str | None = None,
    created_at: datetime = EPOCH,
    updated_at: datetime = EPOCH,
) -> NatTask:
    task = NatTask(
        id=task_id or uuid4(),
        batch_id=batch.id,
        datetime_from=EPOCH,
        datetime_to=EPOCH,
        src_xlated='1.1.1.1',
        src='10.0.0.1',
        dst='2.2.2.2',
        region='6',
        status=status,
        nat_request_id=nat_request_id,
        error_message=error_message,
        created_at=created_at,
        updated_at=updated_at,
    )
    session.add(task)
    await session.flush()
    return task


async def make_result_processing_task(
    session: AsyncSession,
    batch: NatBatch,
    *,
    status: str = 'completed',
    output_files: list[dict[str, object]] | None = None,
) -> NatResultProcessingTask:
    task = NatResultProcessingTask(
        id=uuid4(),
        nat_batch_id=batch.id,
        status=status,
        output_files=output_files if output_files is not None else [],
    )
    session.add(task)
    await session.flush()
    return task


async def make_assomi_task(
    session: AsyncSession,
    batch: NatBatch,
    aggregation_task: NatResultProcessingTask,
    *,
    status: str = 'completed',
    output_path: str | None = None,
) -> AssomiTask:
    task = AssomiTask(
        id=uuid4(),
        aggregation_task_id=aggregation_task.id,
        nat_batch_id=batch.id,
        status=status,
        output_path=output_path,
    )
    session.add(task)
    await session.flush()
    return task


async def make_global_processing(
    session: AsyncSession,
    *,
    processing_paused: bool,
) -> NatGlobalProcessing:
    state = NatGlobalProcessing(
        id=GLOBAL_PROCESSING_SINGLETON_ID,
        processing_paused=processing_paused,
    )
    session.add(state)
    await session.flush()
    return state
