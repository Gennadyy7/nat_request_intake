from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.features.nat.constants import NatTaskStatus
from app.features.nat.repositories import NatTaskRepository
from tests.factories import (
    EPOCH,
    make_batch,
    make_global_processing,
    make_intake,
    make_task,
)

pytestmark = pytest.mark.integration


async def test_dispatch_gate_blocks_at_cap(db_session: AsyncSession) -> None:
    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake)
    await make_task(
        db_session, batch, status=NatTaskStatus.IN_PROGRESS, nat_request_id=1
    )
    await make_task(db_session, batch, status=NatTaskStatus.QUEUED, nat_request_id=2)
    pending = await make_task(db_session, batch)
    await db_session.commit()
    repo = NatTaskRepository(db_session)

    assert await repo.claim_for_dispatch(10, max_in_flight=2) == []
    claimed = await repo.claim_for_dispatch(10, max_in_flight=3)
    assert [task.id for task in claimed] == [pending.id]
    assert len(await repo.claim_for_dispatch(10)) == 1


async def test_dispatch_fifo_and_filters(db_session: AsyncSession) -> None:
    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake)
    older = await make_task(db_session, batch, created_at=EPOCH)
    newer = await make_task(db_session, batch, created_at=EPOCH + timedelta(hours=1))
    await make_task(db_session, batch, error_message='failed earlier')
    paused_intake = await make_intake(db_session, file_name='paused.csv')
    paused_batch = await make_batch(db_session, paused_intake, processing_paused=True)
    await make_task(db_session, paused_batch)
    manual_intake = await make_intake(db_session, source='manual_spin')
    manual_batch = await make_batch(db_session, manual_intake)
    await make_task(db_session, manual_batch)
    await db_session.commit()
    repo = NatTaskRepository(db_session)

    claimed = await repo.claim_for_dispatch(1)
    assert [task.id for task in claimed] == [older.id]
    claimed = await repo.claim_for_dispatch(10)
    assert {task.id for task in claimed} == {older.id, newer.id}

    await make_global_processing(db_session, processing_paused=True)
    await db_session.commit()
    assert await repo.claim_for_dispatch(10) == []


async def test_count_in_flight_statuses(db_session: AsyncSession) -> None:
    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake)
    for status in (
        NatTaskStatus.QUEUED,
        NatTaskStatus.LAUNCHED,
        NatTaskStatus.IN_PROGRESS,
        NatTaskStatus.COMPLETED,
        NatTaskStatus.CANCELLED,
        NatTaskStatus.LOCAL_ABANDONED,
        None,
    ):
        await make_task(db_session, batch, status=status)
    await db_session.commit()
    repo = NatTaskRepository(db_session)

    assert await repo.count_in_flight() == 3


async def test_poll_orders_by_least_recently_updated(db_session: AsyncSession) -> None:
    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake)
    first = await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=1,
        created_at=EPOCH,
        updated_at=EPOCH + timedelta(hours=3),
    )
    second = await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=2,
        created_at=EPOCH + timedelta(hours=1),
        updated_at=EPOCH + timedelta(hours=1),
    )
    third = await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=3,
        created_at=EPOCH + timedelta(hours=2),
        updated_at=EPOCH + timedelta(hours=2),
    )
    await db_session.commit()
    repo = NatTaskRepository(db_session)

    claimed = await repo.claim_for_poll(10)
    assert [task.id for task in claimed] == [second.id, third.id, first.id]
    assert [task.id for task in await repo.claim_for_poll(1)] == [second.id]


async def test_poll_tie_breaks_by_created_at(db_session: AsyncSession) -> None:
    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake)
    older = await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=1,
        created_at=EPOCH,
        updated_at=EPOCH,
    )
    newer = await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=2,
        created_at=EPOCH + timedelta(hours=1),
        updated_at=EPOCH,
    )
    await db_session.commit()
    repo = NatTaskRepository(db_session)

    claimed = await repo.claim_for_poll(10)
    assert [task.id for task in claimed] == [older.id, newer.id]


async def test_poll_continues_while_paused(db_session: AsyncSession) -> None:
    # Documented domain semantics (NatBatch/NatGlobalProcessing comments):
    # pause stops dispatch but polling of already sent tasks continues.
    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake, processing_paused=True)
    in_flight = await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=1,
    )
    await make_task(db_session, batch)
    await make_global_processing(db_session, processing_paused=True)
    await db_session.commit()
    repo = NatTaskRepository(db_session)

    assert await repo.claim_for_dispatch(10) == []
    claimed = await repo.claim_for_poll(10)
    assert [task.id for task in claimed] == [in_flight.id]


async def test_skip_locked_prevents_double_claim(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    # FOR UPDATE without OF also locks joined parent rows, so concurrent
    # claims within one batch serialize (pre-existing behavior, single
    # worker instance in prod). SKIP LOCKED is verified across batches.
    intake_a = await make_intake(db_session, file_name='a.csv')
    batch_a = await make_batch(db_session, intake_a)
    task_a = await make_task(db_session, batch_a, created_at=EPOCH)
    intake_b = await make_intake(db_session, file_name='b.csv')
    batch_b = await make_batch(db_session, intake_b)
    task_b = await make_task(db_session, batch_b, created_at=EPOCH)
    await db_session.commit()

    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)

    async with factory() as s1, factory() as s2:
        repo1 = NatTaskRepository(s1)
        repo2 = NatTaskRepository(s2)
        claimed1 = await repo1.claim_for_dispatch(1)
        claimed2 = await repo2.claim_for_dispatch(1)
        assert [task.id for task in claimed1] == [task_a.id]
        assert [task.id for task in claimed2] == [task_b.id]
        await s1.rollback()
        await s2.rollback()
