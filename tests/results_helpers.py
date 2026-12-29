"""Seed a terminal NAT pipeline with real CSV artifacts for results tests."""

from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.features.nat.models import NatIntake
from tests.factories import (
    make_assomi_task,
    make_batch,
    make_intake,
    make_result_processing_task,
    make_task,
)

ARTIFACT_DIRS = ('uploads', 'aggregated', 'assomi')


def make_artifact_dirs(tmp_path: Path) -> dict[str, Path]:
    dirs = {name: tmp_path / name for name in ARTIFACT_DIRS}
    for directory in dirs.values():
        directory.mkdir()
    return dirs


def write_artifacts(dirs: dict[str, Path], *, parts: int = 1) -> dict[str, Any]:
    application = dirs['uploads'] / 'application.csv'
    application.write_text('Дата;IP;Область\n01.01.2026;10.0.0.1;6\n', encoding='utf-8')

    output_files: list[dict[str, object]] = []
    for index in range(1, parts + 1):
        aggregated = dirs['aggregated'] / f'aggregated_{index}.csv'
        aggregated.write_text(
            f'h;h\nrow{index}a;1\nrow{index}b;2\n',
            encoding='utf-8',
        )
        spin = dirs['aggregated'] / f'spin_{index}.csv'
        spin.write_text(
            f'h;h\nlogin{index}@beltel.by;10.0.0.1;01.01.2026 00:00:00;Start;AA;6\n',
            encoding='utf-8',
        )
        output_files.append(
            {
                'index': index,
                'aggregated_path': str(aggregated),
                'spin_matched_path': str(spin),
            }
        )

    assomi = dirs['assomi'] / 'assomi.csv'
    assomi.write_text('login;address\nlogin1@beltel.by;Minsk\n', encoding='utf-8')
    return {
        'application': application,
        'output_files': output_files,
        'assomi': assomi,
    }


async def seed_pipeline(
    session: AsyncSession,
    dirs: dict[str, Path],
    *,
    parts: int = 1,
    terminal: bool = True,
    readable_artifacts: bool = True,
) -> NatIntake:
    artifacts = write_artifacts(dirs, parts=parts)
    intake = await make_intake(session)
    batch = await make_batch(
        session,
        intake,
        row_count=1,
    )
    batch.file_name = (
        str(artifacts['application'])
        if readable_artifacts
        else str(dirs['uploads'] / 'missing.csv')
    )
    await make_task(session, batch, status=30 if terminal else 20, nat_request_id=1)
    aggregation = await make_result_processing_task(
        session,
        batch,
        status='completed' if terminal else 'matching_spin',
        output_files=artifacts['output_files'] if readable_artifacts else [],
    )
    if terminal and readable_artifacts:
        await make_assomi_task(
            session,
            batch,
            aggregation,
            status='completed',
            output_path=str(artifacts['assomi']),
        )
    await session.commit()
    return intake
