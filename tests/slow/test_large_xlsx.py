"""Reproducibility of the problem-1 fix at production scale.

1.2M rows previously guaranteed ValueError (XLSX row limit) after wasting
gigabytes of RAM; now the build must stream into continuation sheets.
"""

from pathlib import Path
import time

from openpyxl import load_workbook
import pytest

from app.features.nat.services.results.execution import run_isolated_build
from app.features.nat.services.results.workbook import (
    XLSX_MAX_ROWS_PER_SHEET,
    SheetInput,
    build_workbook_to_temp,
)

pytestmark = pytest.mark.slow

_TOTAL_ROWS = 1_200_000


async def test_1_2m_rows_builds_continuation_sheets(tmp_path: Path) -> None:
    source = tmp_path / 'heavy.csv'
    with source.open('w', encoding='utf-8', newline='') as handle:
        for index in range(_TOTAL_ROWS):
            handle.write(
                f'login{index}@beltel.by;10.0.{index % 256}.{index % 251};'
                f'01.01.2026 00:00:00;Start;F063F9A0644E;6\n'
            )

    started = time.monotonic()
    destination = None
    try:
        destination = await run_isolated_build(
            build_workbook_to_temp,
            (SheetInput(title='SPIN', source='csv', paths=(source,)),),
        )
        elapsed = time.monotonic() - started
        workbook = load_workbook(destination, read_only=True)
        try:
            counts = {
                sheet.title: sum(1 for _ in sheet.iter_rows(values_only=True))
                for sheet in workbook.worksheets
            }
        finally:
            workbook.close()
        assert counts == {
            'SPIN': XLSX_MAX_ROWS_PER_SHEET,
            'SPIN_2': _TOTAL_ROWS - XLSX_MAX_ROWS_PER_SHEET,
        }
        # Generous budget: the point is completion without ValueError/OOM,
        # not a specific speed (et_xmlfile backend, no lxml).
        assert elapsed < 600
    finally:
        if destination is not None:
            destination.unlink(missing_ok=True)
