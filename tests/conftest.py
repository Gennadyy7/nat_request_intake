"""Shared test fixtures.

Integration tests run against a disposable PostgreSQL container (same image
as docker-compose) migrated with the intake SSOT alembic schema. Unit tests
need neither Docker nor network. Dummy env is installed at conftest import
time so module-level Settings singletons can be imported by test modules.
"""

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PG_IMAGE = 'postgres:17-alpine'


def _install_dummy_env() -> None:
    tmp = Path(tempfile.gettempdir())
    dummy = {
        'APP_HOST': '127.0.0.1',
        'APP_PORT': '8000',
        'APP_RELOAD': 'false',
        'CSP_ENABLED': 'true',
        'DOCS_ENABLED': 'true',
        'KEYCLOAK_URL': 'http://keycloak.invalid',
        'KEYCLOAK_REALM': 'test',
        'KEYCLOAK_CLIENT_ID': 'test',
        'KEYCLOAK_CLIENT_SECRET': 'test',
        'NAT_BATCH_NOTIFY_WORKER_KEYCLOAK_CLIENT_ID': 'test',
        'NAT_BATCH_NOTIFY_WORKER_KEYCLOAK_CLIENT_SECRET': 'test',
        'BATCH_MATCH_SPIN_URL': 'http://spin.invalid/aggregation/match-spin',
        'BATCH_NOTIFY_HTTP_TIMEOUT_SECONDS': '30',
        'KEYCLOAK_SWAGGER_CLIENT_ID': 'test',
        'KEYCLOAK_SWAGGER_BASE_URL': 'http://keycloak.invalid',
        'LOG_LEVEL': 'INFO',
        'ADMIN_ROLES': 'admin',
        'EMAIL_POLLER_CLIENT_ID': 'test',
        'API_PAGINATION_DEFAULT_LIMIT': '20',
        'API_PAGINATION_MAX_LIMIT': '100',
        'NAT_MAX_BATCH_ROWS': '500',
        'NAT_MAX_DATE_RANGE_SECONDS': '2592000',
        'NAT_WEB_INTAKE_ENFORCE_MAX_DATE_RANGE': 'true',
        'NAT_WEB_INTAKE_ENFORCE_PAST_DATE_RANGE': 'true',
        'NAT_IDEMPOTENCY_WINDOW_MINUTES': '5',
        'NAT_TASK_DISPLAY_DATETIME_FORMAT': '%d.%m.%Y %H:%M:%S',
        'NAT_INPUT_FIELD_SEPARATOR': ';',
        'NAT_MISSING_FIELD_PLACEHOLDER': '0',
        'NAT_UPLOAD_BASE_DIR': str(tmp / 'nat-test-uploads'),
        'SPIN_AGGREGATED_BASE_DIR': str(tmp / 'nat-test-aggregated'),
        'ASSOMI_BASE_DIR': str(tmp / 'nat-test-assomi'),
        'NAT_RESULT_XLSX_MERGE_STAGE_FILES': 'true',
        'NAT_UPLOAD_DATE_TIMEZONE': 'UTC',
        'NAT_DATE_VALIDATION_TIMEZONE': 'Europe/Minsk',
        'NAT_CIDR_ALLOWED_FIELDS': 'internal_ip',
        'NAT_CIDR_EXPANSION_FIELDS': 'internal_ip',
        'NAT_DATE_INPUT_FORMATS': '%d.%m.%Y %H:%M:%S',
        'NAT_BELTELECOM_INTERNAL_NETWORKS': '10.0.0.0/8',
        'DB_URL': 'postgresql+asyncpg://test:test@127.0.0.1:1/test',
        'NAT_TASK_STATUS_WORKER_APP_HOST': '127.0.0.1',
        'NAT_TASK_STATUS_WORKER_APP_PORT': '8002',
        'NAT_TASK_STATUS_WORKER_APP_RELOAD': 'false',
        'NAT_TASK_STATUS_WORKER_POLL_INTERVAL_SECONDS': '15',
        'NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL': 'false',
        'NAT_TASK_STATUS_WORKER_BATCH_LIMIT': '1',
        'NAT_WEBAPI_URL': 'http://nat.invalid/webapi',
        'NAT_USER': 'test',
        'NAT_PASSWORD': 'test',
        'NAT_WEBAPI_DATETIME_FORMAT': '%Y-%m-%d %H:%M:%S',
        'NAT_WEBAPI_HTTP_TIMEOUT_SECONDS': '120',
    }
    for key, value in dummy.items():
        os.environ.setdefault(key, value)


_install_dummy_env()


def _run(
    cmd: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
        cwd=cwd,
        env=env,
    )


@pytest.fixture(scope='session')
def pg_url() -> str:
    if shutil.which('docker') is None:
        pytest.skip('docker CLI is not available')
    name = f'nat-intake-test-pg-{uuid4().hex[:12]}'
    started = _run(
        [
            'docker',
            'run',
            '-d',
            '--rm',
            '--name',
            name,
            '-e',
            'POSTGRES_USER=test',
            '-e',
            'POSTGRES_PASSWORD=test',
            '-e',
            'POSTGRES_DB=test',
            '-p',
            '127.0.0.1::5432',
            PG_IMAGE,
        ]
    )
    if started.returncode != 0:
        pytest.skip(f'cannot start PostgreSQL container: {started.stderr.strip()}')
    try:
        port_out = _run(['docker', 'port', name, '5432'])
        if port_out.returncode != 0:
            pytest.skip(f'cannot resolve container port: {port_out.stderr.strip()}')
        port = port_out.stdout.strip().splitlines()[0].rsplit(':', maxsplit=1)[1]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            ready = _run(
                ['docker', 'exec', name, 'pg_isready', '-U', 'test', '-d', 'test']
            )
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            pytest.skip('PostgreSQL container did not become ready in 60s')
        # Docker Desktop's published-port proxy can lag behind container
        # readiness; verify the host-side TCP path before handing out the URL.
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', int(port)), timeout=2):
                    break
            except OSError:
                time.sleep(0.5)
        else:
            pytest.skip('PostgreSQL published port not reachable from host in 60s')
        # Disposable local container: skip the flaky asyncpg SSL-upgrade path.
        yield f'postgresql+asyncpg://test:test@127.0.0.1:{port}/test?ssl=disable'
    finally:
        _run(['docker', 'stop', name])


@pytest.fixture(scope='session')
def migrated_db(pg_url: str) -> str:
    env = {**os.environ, 'DB_URL': pg_url}
    result = _run(
        [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
        cwd=REPO_ROOT,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f'alembic upgrade head failed:\n{result.stdout}\n{result.stderr}'
        )
    return pg_url


@pytest.fixture
async def db_engine(migrated_db: str) -> AsyncEngine:
    engine = create_async_engine(migrated_db)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncSession:
    async with db_engine.begin() as conn:
        names = await conn.run_sync(
            lambda sync_conn: [
                table
                for table in inspect(sync_conn).get_table_names()
                if table != 'alembic_version'
            ]
        )
        await conn.execute(
            text(f'TRUNCATE TABLE {", ".join(names)} RESTART IDENTITY CASCADE')
        )
    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session
