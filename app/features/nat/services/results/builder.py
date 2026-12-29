from collections.abc import Awaitable, Callable
from pathlib import Path

from app.features.assomi.models import AssomiTask
from app.features.nat.models import NatBatch, NatIntake, NatResultProcessingTask
from app.features.nat.services.results.errors import IntakeResultsEmptyError
from app.features.nat.services.results.sheet_plan import (
    ResultFileStorages,
    SheetKind,
    SheetSpec,
    build_rejection_metadata_rows,
    build_sheet_plan,
)
from app.features.nat.services.results.workbook import SheetInput
from app.features.nat.services.results.xlsx_builder import build_results_xlsx_file


async def build_intake_results_xlsx_path(
    *,
    intake: NatIntake,
    batch: NatBatch | None,
    assomi_task: AssomiTask | None,
    aggregation_task: NatResultProcessingTask | None,
    storages: ResultFileStorages,
    merge_stage_files: bool,
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
) -> Path:
    sheet_specs = build_sheet_plan(
        intake=intake,
        batch=batch,
        assomi_task=assomi_task,
        aggregation_task=aggregation_task,
        storages=storages,
        merge_stage_files=merge_stage_files,
    )
    if not sheet_specs:
        raise IntakeResultsEmptyError(
            'No readable pipeline artifacts available for intake results workbook'
        )
    sheets = tuple(_to_sheet_input(spec, intake) for spec in sheet_specs)
    return await build_results_xlsx_file(sheets=sheets, should_cancel=should_cancel)


def _to_sheet_input(spec: SheetSpec, intake: NatIntake) -> SheetInput:
    if spec.kind == SheetKind.REJECTION_METADATA:
        rows = build_rejection_metadata_rows(intake=intake)
        return SheetInput(
            title=spec.title,
            source='inline',
            inline_rows=tuple(tuple(row) for row in rows),
        )
    if spec.kind == SheetKind.APPLICATION:
        return SheetInput(
            title=spec.title,
            source='application',
            paths=spec.paths,
            original_filename=intake.file_name,
        )
    if len(spec.paths) == 1:
        return SheetInput(title=spec.title, source='csv', paths=spec.paths)
    return SheetInput(title=spec.title, source='merged', paths=spec.paths)
