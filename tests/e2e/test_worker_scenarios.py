"""End-to-end worker cycles against real PostgreSQL and a scripted NAT stub.

The real NAT WebAPI is never contacted: httpx.MockTransport answers locally.
"""

from collections.abc import AsyncIterator
from datetime import timedelta
from urllib.parse import parse_qsl

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.features.nat.constants import NatTaskStatus
from app.features.nat.models import NatTask
from app.features.nat.repositories import NatTaskRepository
from nat_task_status_worker.app.core.config import settings
from nat_task_status_worker.app.core.database import db_manager, init_db
from nat_task_status_worker.app.features.task_status.nat_webapi_client import (
    NatWebApiClient,
)
from nat_task_status_worker.app.features.task_status.services.worker import (
    NatTaskStatusWorkerService,
)
from tests.factories import EPOCH, make_batch, make_intake, make_task

pytestmark = pytest.mark.integration


class NatStub:
    def __init__(self, *, complete_after_polls: int = 2) -> None:
        self.complete_after_polls = complete_after_polls
        self.next_id = 1000
        self.polls_seen: dict[int, int] = {}
        self.send_calls = 0
        self.status_calls = 0
        self.polled_ids: list[int] = []
        self.fail_send_with_429 = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = dict(parse_qsl(request.content.decode()))
        action = form['ACTION']
        if action == 'send':
            self.send_calls += 1
            if self.fail_send_with_429:
                return httpx.Response(429, json={'error': 'too many requests'})
            request_id = self.next_id
            self.next_id += 1
            self.polls_seen[request_id] = 0
            return httpx.Response(200, json={'id': request_id, 'status': 10})
        if action == 'status':
            self.status_calls += 1
            request_id = int(form['id'])
            self.polled_ids.append(request_id)
            seen = self.polls_seen.get(request_id, 0) + 1
            self.polls_seen[request_id] = seen
            if seen >= self.complete_after_polls:
                return httpx.Response(
                    200,
                    json={
                        'id': request_id,
                        'status': 30,
                        'progress': '100.00',
                        'count_of_lines': '1',
                        'files': [
                            {
                                'id': 1,
                                'file': f'http://nat.invalid/files/{request_id}',
                                'file_size': '10',
                                'type': 'csv',
                            }
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={'id': request_id, 'status': 20, 'progress': '50.00'},
            )
        return httpx.Response(400, json={'error': 'unknown action'})


@pytest.fixture
async def worker_env(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    monkeypatch.setattr(settings, 'db_url_env', migrated_db)
    init_db()
    try:
        yield
    finally:
        await db_manager.close()


def _service(stub: NatStub) -> NatTaskStatusWorkerService:
    client = NatWebApiClient(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(stub.handler))
    )
    return NatTaskStatusWorkerService(client)


async def _in_flight(db_session: AsyncSession) -> int:
    return await NatTaskRepository(db_session).count_in_flight()


async def test_in_flight_never_exceeds_cap(
    db_session: AsyncSession,
    worker_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, 'NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL', False
    )
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT', 2)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_POLL_LIMIT', 10)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT', 3)

    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake, row_count=10)
    for index in range(10):
        await make_task(db_session, batch, created_at=EPOCH + timedelta(minutes=index))
    await db_session.commit()

    stub = NatStub(complete_after_polls=2)
    service = _service(stub)
    for _ in range(15):
        await service.run_once()
        assert await _in_flight(db_session) <= 3

    statuses = (await db_session.execute(select(NatTask.status))).scalars().all()
    assert all(status == NatTaskStatus.COMPLETED for status in statuses)
    assert stub.send_calls == 10
    file_urls = (await db_session.execute(select(NatTask.file_url))).scalars().all()
    assert all(
        url is not None and url.startswith('http://nat.invalid/') for url in file_urls
    )


async def test_poll_covers_all_in_flight_without_starvation(
    db_session: AsyncSession,
    worker_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, 'NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL', False
    )
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT', 1)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_POLL_LIMIT', 2)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT', 5)

    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake, row_count=5)
    request_ids = list(range(1, 6))
    for index, request_id in enumerate(request_ids):
        await make_task(
            db_session,
            batch,
            status=NatTaskStatus.IN_PROGRESS,
            nat_request_id=request_id,
            created_at=EPOCH + timedelta(minutes=index),
            updated_at=EPOCH + timedelta(minutes=index),
        )
    await db_session.commit()

    stub = NatStub(complete_after_polls=100)
    for request_id in request_ids:
        stub.polls_seen[request_id] = 0
    service = _service(stub)
    for _ in range(3):
        await service.run_once()

    assert set(stub.polled_ids) == set(request_ids)


async def test_paused_batch_still_polled_but_not_dispatched(
    db_session: AsyncSession,
    worker_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, 'NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL', False
    )
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT', 5)
    # POLL_LIMIT > in-flight: the phase must still poll the single task once.
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_POLL_LIMIT', 5)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT', 5)

    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake, processing_paused=True)
    await make_task(
        db_session,
        batch,
        status=NatTaskStatus.IN_PROGRESS,
        nat_request_id=1,
    )
    await make_task(db_session, batch)
    await db_session.commit()

    stub = NatStub(complete_after_polls=100)
    stub.polls_seen[1] = 0
    stats = await _service(stub).run_once()

    assert stats.dispatched == 0
    assert stats.polled == 1
    assert stub.send_calls == 0
    assert stub.status_calls == 1
    assert stub.polled_ids == [1]


async def test_429_is_transient_and_leaves_task_untouched(
    db_session: AsyncSession,
    worker_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, 'NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL', False
    )
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_BATCH_LIMIT', 1)
    # Limit > 1: the guard must stop the phase after the first failed attempt
    # instead of re-sending the same claimable task within the cycle.
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT', 3)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_POLL_LIMIT', None)
    monkeypatch.setattr(settings, 'NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT', 5)

    intake = await make_intake(db_session)
    batch = await make_batch(db_session, intake)
    task = await make_task(db_session, batch)
    await db_session.commit()

    stub = NatStub()
    stub.fail_send_with_429 = True
    stats = await _service(stub).run_once()

    assert stats.dispatch_transient_errors == 1
    assert stats.dispatched == 0
    assert stub.send_calls == 1
    refreshed = await db_session.get(NatTask, task.id)
    assert refreshed is not None
    assert refreshed.status is None
    assert refreshed.nat_request_id is None
    assert refreshed.error_message is None
