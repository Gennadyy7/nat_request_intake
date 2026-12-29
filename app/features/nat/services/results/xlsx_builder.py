from collections.abc import Sequence
from pathlib import Path

from app.features.nat.services.results.execution import run_isolated_build
from app.features.nat.services.results.workbook import (
    SheetInput,
    build_workbook_to_temp,
)


async def build_results_xlsx_file(*, sheets: Sequence[SheetInput]) -> Path:
    if not sheets:
        raise ValueError('At least one worksheet is required to build results XLSX')
    return await run_isolated_build(build_workbook_to_temp, tuple(sheets))
