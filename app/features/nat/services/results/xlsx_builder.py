from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path

from app.features.nat.services.results.execution import (
    new_results_temp_path,
    run_isolated_build,
)
from app.features.nat.services.results.workbook import SheetInput, build_workbook_file


async def build_results_xlsx_file(
    *,
    sheets: Sequence[SheetInput],
    should_cancel: Callable[[], Awaitable[bool]] | None = None,
) -> Path:
    if not sheets:
        raise ValueError('At least one worksheet is required to build results XLSX')
    destination = new_results_temp_path('.xlsx')
    try:
        await run_isolated_build(
            build_workbook_file,
            should_cancel,
            tuple(sheets),
            destination,
        )
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination
