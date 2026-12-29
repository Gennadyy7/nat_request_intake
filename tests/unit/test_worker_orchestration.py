from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from nat_task_status_worker.app.core.config import settings
from nat_task_status_worker.app.features.task_status.nat_webapi_client import (
    NatWebApiPermanentError,
    NatWebApiSuccess,
    NatWebApiTransientError,
)
from nat_task_status_worker.app.features.task_status.schemas import (
    NatSendResponse,
    NatStatusResponse,
    NatWebApiFile,
)
from nat_task_status_worker.app.features.task_status.services import worker as wm


class FakeNatTasks:
    def __init__(
        self,
        *,
        in_flight: int = 0,
        dispatch: list[Any] | None = None,
        poll: list[Any] | None = None,
    ) -> None:
        self.in_flight = in_flight
        self.dispatch = list(dispatch or [])
        self.poll = list(poll or [])
        self.dispatch_calls: list[tuple[int | None, int | None]] = []
        self.poll_calls: list[int | None] = []
        self.updates: list[tuple[str, Any]] = []
        self.failures: list[tuple[str, Any]] = []

    async def count_in_flight(self) -> int:
        return self.in_flight

    async def claim_for_dispatch(
        self,
        limit: int | None,
        max_in_flight: int | None = None,
    ) -> list[Any]:
        self.dispatch_calls.append((limit, max_in_flight))
        taken = self.dispatch[:limit] if limit is not None else self.dispatch[:]
        del self.dispatch[: len(taken)]
        return taken

    async def claim_for_poll(self, limit: int | None) -> list[Any]:
        self.poll_calls.append(limit)
        taken = self.poll[:limit] if limit is not None else self.poll[:]
        del self.poll[: len(taken)]
        return taken

    async def update_after_send(
        self,
        task_id: Any,
        *,
        nat_request_id: int,
        status: int,
    ) -> None:
        self.updates.append(('send', (task_id, nat_request_id, status)))

    async def mark_send_permanent_failure(
        self,
        task_id: Any,
        *,
        error_message: str,
    ) -> None:
        self.failures.append(('send', (task_id, error_message)))

    async def update_after_poll(self, task_id: Any, **kwargs: Any) -> None:
        self.updates.append(('poll', (task_id, kwargs)))

    async def mark_poll_permanent_failure(
        self,
        task_id: Any,
        *,
        error_message: str,
    ) -> None:
        self.failures.append(('poll', (task_id, error_message)))


class FakeUow:
    def __init__(self, nat_tasks: FakeNatTasks) -> None:
        self.nat_tasks = nat_tasks
        self.commits = 0

    async def commit(self) -> None:
        self.commits += 1


class FakeNatClient:
    def __init__(
        self,
        *,
        send: list[Any] | None = None,
        status: list[Any] | None = None,
    ) -> None:
        self.send = list(send or [])
        self.status = list(status or [])
        self.send_calls: list[Any] = []
        self.status_calls: list[int] = []

    async def send_task(self, task: Any) -> Any:
        self.send_calls.append(task.id)
        return self.send.pop(0)

    async def get_task_status(self, nat_request_id: int) -> Any:
        self.status_calls.append(nat_request_id)
        return self.status.pop(0)


def _task(*, nat_request_id: int | None = None) -> Any:
    return SimpleNamespace(id=uuid4(), nat_request_id=nat_request_id)


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch) -> Any:
    def _wire(
        nat_tasks: FakeNatTasks,
        client: FakeNatClient,
        **settings_overrides: Any,
    ) -> tuple[wm.NatTaskStatusWorkerService, FakeUow]:
        uow = FakeUow(nat_tasks)

        @asynccontextmanager
        async def fake_uow() -> AsyncIterator[FakeUow]:
            yield uow

        monkeypatch.setattr(wm, 'unit_of_work', fake_uow)
        for key, value in settings_overrides.items():
            monkeypatch.setattr(settings, key, value)
        return wm.NatTaskStatusWorkerService(client), uow

    return _wire


async def test_separate_limits_and_cap_propagation(wired: Any) -> None:
    tasks = [_task() for _ in range(3)]
    polls = [_task(nat_request_id=i) for i in range(1, 4)]
    nat_tasks = FakeNatTasks(in_flight=2, dispatch=tasks, poll=polls)
    client = FakeNatClient(
        send=[NatWebApiSuccess(NatSendResponse(id=100, status=10))],
        status=[
            NatWebApiSuccess(NatStatusResponse(id=i, status=20)) for i in range(1, 4)
        ],
    )
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_POLL_LIMIT=3,
        NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT=5,
    )
    stats = await service.run_once()
    assert stats.dispatched == 1
    assert stats.polled == 3
    assert stats.in_flight == 2
    assert nat_tasks.dispatch_calls == [(1, 5)]
    # One claim per attempt; poll_limit bounds the number of attempts.
    assert nat_tasks.poll_calls == [1, 1, 1]


async def test_legacy_fallback_when_explicit_limits_unset(wired: Any) -> None:
    nat_tasks = FakeNatTasks(dispatch=[_task()], poll=[_task(nat_request_id=7)])
    client = FakeNatClient(
        send=[NatWebApiSuccess(NatSendResponse(id=100, status=10))],
        status=[NatWebApiSuccess(NatStatusResponse(id=7, status=20))],
    )
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT=None,
        NAT_TASK_STATUS_WORKER_POLL_LIMIT=None,
    )
    await service.run_once()
    assert nat_tasks.dispatch_calls == [(1, 5)]
    assert nat_tasks.poll_calls == [1]


async def test_process_all_removes_per_cycle_limits_but_not_cap(wired: Any) -> None:
    nat_tasks = FakeNatTasks(dispatch=[_task(), _task()], poll=[])
    client = FakeNatClient(
        send=[
            NatWebApiSuccess(NatSendResponse(id=100, status=10)),
            NatWebApiSuccess(NatSendResponse(id=101, status=10)),
        ],
    )
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=True,
        NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT=2,
    )
    stats = await service.run_once()
    assert stats.dispatched == 2
    # Claims stay single-row; the cap travels with every claim, the third
    # claim returns empty and stops the phase.
    assert nat_tasks.dispatch_calls == [(1, 2), (1, 2), (1, 2)]
    assert nat_tasks.poll_calls == [1]


async def test_transient_dispatch_leaves_state_untouched(wired: Any) -> None:
    task = _task()
    nat_tasks = FakeNatTasks(dispatch=[task])
    client = FakeNatClient(send=[NatWebApiTransientError(message='timeout')])
    service, uow = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
    )
    stats = await service.run_once()
    assert stats.dispatch_transient_errors == 1
    assert stats.dispatched == 0
    assert nat_tasks.updates == []
    assert nat_tasks.failures == []
    assert uow.commits == 0


async def test_permanent_dispatch_marks_failure(wired: Any) -> None:
    task = _task()
    nat_tasks = FakeNatTasks(dispatch=[task])
    client = FakeNatClient(
        send=[NatWebApiPermanentError(message='bad request', http_status=400)],
    )
    service, uow = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
    )
    stats = await service.run_once()
    assert stats.dispatch_permanent_errors == 1
    assert nat_tasks.failures == [('send', (task.id, 'bad request'))]
    assert uow.commits == 1


async def test_poll_success_extracts_first_file(wired: Any) -> None:
    task = _task(nat_request_id=42)
    nat_tasks = FakeNatTasks(poll=[task])
    payload = NatStatusResponse(
        id=42,
        status=30,
        progress='100.00',
        count_of_lines='10',
        files=[
            NatWebApiFile(id=1, file='http://nat/file1', file_size='10', type='csv'),
            NatWebApiFile(id=2, file='http://nat/file2'),
        ],
    )
    client = FakeNatClient(status=[NatWebApiSuccess(payload)])
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
    )
    stats = await service.run_once()
    assert stats.polled == 1
    kind, (task_id, kwargs) = nat_tasks.updates[0]
    assert kind == 'poll'
    assert task_id == task.id
    assert kwargs['status'] == 30
    assert kwargs['nat_file_id'] == 1
    assert kwargs['file_url'] == 'http://nat/file1'


async def test_transient_dispatch_not_retried_within_cycle(wired: Any) -> None:
    task = _task()
    # Row stays claimable after a transient failure: the fake returns it again.
    nat_tasks = FakeNatTasks(dispatch=[task, task])
    client = FakeNatClient(
        send=[
            NatWebApiTransientError(message='timeout'),
            NatWebApiTransientError(message='must not be consumed'),
        ],
    )
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT=3,
    )
    stats = await service.run_once()
    assert stats.dispatch_transient_errors == 1
    assert len(client.send_calls) == 1
    assert len(nat_tasks.dispatch_calls) == 2


async def test_poll_each_task_at_most_once_per_cycle(wired: Any) -> None:
    task = _task(nat_request_id=9)
    nat_tasks = FakeNatTasks(poll=[task, task, task])
    client = FakeNatClient(
        status=[NatWebApiSuccess(NatStatusResponse(id=9, status=20))],
    )
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_POLL_LIMIT=5,
    )
    stats = await service.run_once()
    assert stats.polled == 1
    assert client.status_calls == [9]
    assert len(nat_tasks.poll_calls) == 2


async def test_poll_without_request_id_is_permanent(wired: Any) -> None:
    task = _task(nat_request_id=None)
    nat_tasks = FakeNatTasks(poll=[task])
    client = FakeNatClient()
    service, _ = wired(
        nat_tasks,
        client,
        NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=False,
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
    )
    stats = await service.run_once()
    assert stats.poll_permanent_errors == 1
    assert client.status_calls == []
    assert nat_tasks.failures[0][0] == 'poll'
