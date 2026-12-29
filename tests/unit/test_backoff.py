import pytest

from nat_task_status_worker.app.features.task_status.backoff import BackoffController


def test_initial_interval_is_base() -> None:
    controller = BackoffController(base_seconds=15, ceiling_seconds=300)
    assert controller.current_seconds == 15


def test_multiplicative_increase_up_to_ceiling() -> None:
    controller = BackoffController(base_seconds=15, ceiling_seconds=300)
    intervals = [controller.on_cycle(transient_errors=1) for _ in range(6)]
    assert intervals == [30, 60, 120, 240, 300, 300]


def test_additive_decrease_down_to_base() -> None:
    controller = BackoffController(base_seconds=15, ceiling_seconds=300)
    for _ in range(5):
        controller.on_cycle(transient_errors=1)
    assert controller.current_seconds == 300
    intervals = [controller.on_cycle(transient_errors=0) for _ in range(21)]
    assert intervals == [max(15, 300 - 15 * i) for i in range(1, 22)]


def test_mixed_sequence() -> None:
    controller = BackoffController(base_seconds=10, ceiling_seconds=100)
    assert controller.on_cycle(transient_errors=2) == 20
    assert controller.on_cycle(transient_errors=0) == 10
    assert controller.on_cycle(transient_errors=1) == 20
    assert controller.on_cycle(transient_errors=1) == 40
    assert controller.on_cycle(transient_errors=0) == 30


def test_invalid_bounds_rejected() -> None:
    with pytest.raises(ValueError, match='base_seconds'):
        BackoffController(base_seconds=0, ceiling_seconds=100)
    with pytest.raises(ValueError, match='ceiling_seconds'):
        BackoffController(base_seconds=10, ceiling_seconds=5)
