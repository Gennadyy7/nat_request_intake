from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.features.nat.services.results import intake_results_service as irs
from app.features.nat.services.results.errors import IntakeResultsEmptyError
from app.features.nat.services.results.intake_results_service import (
    IntakeResultsService,
)


class FakeUow:
    def __init__(
        self,
        *,
        intake: Any,
        batch: Any,
        assomi: Any,
        aggregation: Any,
        tasks: list[Any],
    ) -> None:
        self.commits = 0
        self.nat_intakes = SimpleNamespace(get_by_id=self._get(intake))
        self.nat_batches = SimpleNamespace(get_by_intake_id=self._get(batch))
        self.assomi_tasks = SimpleNamespace(get_by_nat_batch_id=self._get(assomi))
        self.nat_result_processing_tasks = SimpleNamespace(
            get_by_batch_id=self._get(aggregation)
        )
        self.nat_tasks = SimpleNamespace(list_by_batch_id=self._get_list(tasks))

    @staticmethod
    def _get(value: Any) -> Any:
        async def get_by_id(_id: Any) -> Any:
            return value

        return get_by_id

    @staticmethod
    def _get_list(values: list[Any]) -> Any:
        async def list_by_batch_id(_id: Any) -> list[Any]:
            return values

        return list_by_batch_id

    async def commit(self) -> None:
        self.commits += 1


def _service(uow: FakeUow) -> IntakeResultsService:
    storage = SimpleNamespace()
    return IntakeResultsService(
        uow=uow,
        nat_upload_storage=storage,
        spin_storage=storage,
        assomi_storage=storage,
        merge_stage_files=True,
    )


def _terminal_context() -> dict[str, Any]:
    batch_id = uuid4()
    return {
        'intake': SimpleNamespace(
            id=uuid4(), number=1, status='accepted', source='nat', file_name='a.csv'
        ),
        'batch': SimpleNamespace(id=batch_id, single_stage_only=False),
        'assomi': SimpleNamespace(status='completed', output_path='/data/assomi/a.csv'),
        'aggregation': SimpleNamespace(status='completed', output_files=[]),
        'tasks': [SimpleNamespace(status=30, error_message=None)],
    }


async def test_commit_releases_connection_before_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = FakeUow(**_terminal_context())
    seen_commits: list[int] = []

    async def fake_build(**_kwargs: Any) -> Path:
        seen_commits.append(uow.commits)
        return Path('result.xlsx')

    monkeypatch.setattr(irs, 'build_intake_results_xlsx_path', fake_build)
    result = await _service(uow).resolve_download(uuid4())
    assert result.status == 'ok'
    assert seen_commits == [1]
    assert result.descriptor is not None
    assert result.descriptor.download_filename == 'intake_1_results.xlsx'


async def test_not_ready_skips_build(monkeypatch: pytest.MonkeyPatch) -> None:
    context = _terminal_context()
    context['assomi'] = None
    context['aggregation'] = SimpleNamespace(status='matching_spin', output_files=[])
    context['tasks'] = [SimpleNamespace(status=20, error_message=None)]
    uow = FakeUow(**context)

    async def fake_build(**_kwargs: Any) -> Path:
        raise AssertionError('build must not run for non-terminal pipeline')

    monkeypatch.setattr(irs, 'build_intake_results_xlsx_path', fake_build)
    result = await _service(uow).resolve_download(uuid4())
    assert result.status == 'not_ready'
    assert uow.commits == 0


async def test_intake_not_found() -> None:
    uow = FakeUow(intake=None, batch=None, assomi=None, aggregation=None, tasks=[])
    result = await _service(uow).resolve_download(uuid4())
    assert result.status == 'intake_not_found'


async def test_empty_artifacts_map_to_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    uow = FakeUow(**_terminal_context())

    async def fake_build(**_kwargs: Any) -> Path:
        raise IntakeResultsEmptyError('no artifacts')

    monkeypatch.setattr(irs, 'build_intake_results_xlsx_path', fake_build)
    result = await _service(uow).resolve_download(uuid4())
    assert result.status == 'empty'
    assert uow.commits == 1


async def test_should_cancel_probe_is_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow = FakeUow(**_terminal_context())
    seen: dict[str, Any] = {}

    async def fake_build(**kwargs: Any) -> Path:
        seen['probe'] = kwargs.get('should_cancel')
        return Path('result.xlsx')

    async def probe() -> bool:
        return False

    monkeypatch.setattr(irs, 'build_intake_results_xlsx_path', fake_build)
    await _service(uow).resolve_download(uuid4(), should_cancel=probe)
    assert seen['probe'] is probe
