from typing import Any

from pydantic import ValidationError
import pytest

from nat_task_status_worker.app.core.config import Settings

_BASE: dict[str, Any] = {
    'APP_HOST': '127.0.0.1',
    'APP_PORT': 8002,
    'APP_RELOAD': False,
    'LOG_LEVEL': 'INFO',
    'NAT_TASK_STATUS_WORKER_POLL_INTERVAL_SECONDS': 15,
    'NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL': False,
    # Neutralize conftest dummy env: init kwargs must fully define the case.
    'NAT_TASK_STATUS_WORKER_BATCH_LIMIT': None,
    'NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT': None,
    'NAT_TASK_STATUS_WORKER_POLL_LIMIT': None,
    'NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT': 5,
    'NAT_TASK_STATUS_WORKER_MAX_POLL_INTERVAL_SECONDS': 300,
    'NAT_WEBAPI_URL': 'http://nat.invalid/webapi',
    'NAT_USER': 'test',
    'NAT_PASSWORD': 'test',
    'NAT_WEBAPI_DATETIME_FORMAT': '%Y-%m-%d %H:%M:%S',
    'NAT_WEBAPI_HTTP_TIMEOUT_SECONDS': 120,
    'NAT_MISSING_FIELD_PLACEHOLDER': '0',
    'DB_URL': 'postgresql+asyncpg://test:test@127.0.0.1:1/test',
}


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **{**_BASE, **overrides})


def test_legacy_batch_limit_alone_is_accepted() -> None:
    settings = _settings(NAT_TASK_STATUS_WORKER_BATCH_LIMIT=2)
    assert settings.NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT is None
    assert settings.NAT_TASK_STATUS_WORKER_POLL_LIMIT is None
    assert settings.NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT == 5


def test_explicit_limits_do_not_require_batch_limit() -> None:
    settings = _settings(
        NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_POLL_LIMIT=10,
    )
    assert settings.NAT_TASK_STATUS_WORKER_BATCH_LIMIT is None


def test_missing_limits_without_batch_limit_rejected() -> None:
    with pytest.raises(ValidationError, match='BATCH_LIMIT'):
        _settings()


def test_partial_explicit_limits_still_require_batch_limit() -> None:
    with pytest.raises(ValidationError, match='BATCH_LIMIT'):
        _settings(NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT=1)


def test_process_all_does_not_require_batch_limit() -> None:
    settings = _settings(NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL=True)
    assert settings.NAT_TASK_STATUS_WORKER_BATCH_LIMIT is None


def test_backoff_ceiling_below_interval_rejected() -> None:
    with pytest.raises(ValidationError, match='MAX_POLL_INTERVAL_SECONDS'):
        _settings(
            NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
            NAT_TASK_STATUS_WORKER_MAX_POLL_INTERVAL_SECONDS=10,
        )


def test_backoff_ceiling_equal_interval_accepted() -> None:
    settings = _settings(
        NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1,
        NAT_TASK_STATUS_WORKER_MAX_POLL_INTERVAL_SECONDS=15,
    )
    assert settings.NAT_TASK_STATUS_WORKER_MAX_POLL_INTERVAL_SECONDS == 15


@pytest.mark.parametrize(
    ('field', 'value'),
    [
        ('NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT', 0),
        ('NAT_TASK_STATUS_WORKER_DISPATCH_LIMIT', 0),
        ('NAT_TASK_STATUS_WORKER_POLL_LIMIT', 0),
    ],
)
def test_non_positive_limits_rejected(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        _settings(NAT_TASK_STATUS_WORKER_BATCH_LIMIT=1, **{field: value})
