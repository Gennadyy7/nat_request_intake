import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException, Response, status
from sqlalchemy import text
import uvicorn

from nat_task_status_worker.app.core.config import settings
from nat_task_status_worker.app.core.database import db_manager, init_db
from nat_task_status_worker.app.core.logging import get_logger, setup_logging
from nat_task_status_worker.app.features.task_status.backoff import BackoffController
from nat_task_status_worker.app.features.task_status.nat_webapi_client import (
    NatWebApiClient,
)
from nat_task_status_worker.app.features.task_status.services.worker import (
    NatTaskStatusWorkerService,
)

setup_logging()
logger = get_logger(__name__)


async def _worker_loop(worker_service: NatTaskStatusWorkerService) -> None:
    controller = BackoffController(
        base_seconds=float(settings.NAT_TASK_STATUS_WORKER_POLL_INTERVAL_SECONDS),
        ceiling_seconds=float(
            settings.NAT_TASK_STATUS_WORKER_MAX_POLL_INTERVAL_SECONDS
        ),
    )
    while True:
        try:
            stats = await worker_service.run_once()
        except Exception:
            logger.exception('NAT task status worker cycle failed')
            controller.on_cycle(transient_errors=1)
        else:
            controller.on_cycle(
                transient_errors=(
                    stats.dispatch_transient_errors + stats.poll_transient_errors
                )
            )
        logger.debug('NAT worker next cycle interval: {}s', controller.current_seconds)
        await asyncio.sleep(controller.current_seconds)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info('NAT task status worker starting up')
    init_db()

    if not settings.NAT_TASK_STATUS_WORKER_PROCESS_ALL_NON_TERMINAL:
        poll_limit = (
            settings.NAT_TASK_STATUS_WORKER_POLL_LIMIT
            if settings.NAT_TASK_STATUS_WORKER_POLL_LIMIT is not None
            else settings.NAT_TASK_STATUS_WORKER_BATCH_LIMIT
        )
        if (
            poll_limit is not None
            and poll_limit < settings.NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT
        ):
            logger.warning(
                'NAT worker poll limit ({}) is below MAX_IN_FLIGHT ({}): '
                'polling all in-flight tasks will take more than one cycle',
                poll_limit,
                settings.NAT_TASK_STATUS_WORKER_MAX_IN_FLIGHT,
            )

    nat_client = NatWebApiClient()
    worker_service = NatTaskStatusWorkerService(nat_client)
    worker_task = asyncio.create_task(_worker_loop(worker_service))

    try:
        yield
    finally:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        await nat_client.aclose()
        await db_manager.close()
        logger.info('NAT task status worker shutting down')


app = FastAPI(
    lifespan=lifespan,
    title='NAT Task Status Worker',
    description='Background worker for NAT task dispatch and status polling',
    version='0.1.0',
)


@app.get('/')
async def root_redirect() -> Response:
    return Response(status_code=status.HTTP_404_NOT_FOUND)


@app.get('/health')
async def health_check() -> dict[str, str]:
    logger.debug('Health check requested')
    try:
        async with db_manager.get_session() as session:
            await session.execute(text('SELECT 1'))
    except Exception as exc:
        logger.error('Health check failed: {}', exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Service unavailable',
        ) from exc
    return {'status': 'ok'}


def main() -> None:
    logger.info(
        'Starting NAT task status worker on {}:{}',
        settings.APP_HOST,
        settings.APP_PORT,
    )
    uvicorn.run(
        'nat_task_status_worker.app.main:app',
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=settings.APP_RELOAD,
        log_level=settings.LOG_LEVEL.lower(),
    )


if __name__ == '__main__':
    main()
