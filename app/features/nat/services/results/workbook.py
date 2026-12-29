"""Pure synchronous XLSX writer (runs in an isolated build process).

write_only mode streams rows to disk: peak memory is one row, not the whole
workbook. Stages exceeding the XLSX row limit are split into continuation
sheets. Inputs are picklable value objects; no domain/DB imports here.
"""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import Cell
from openpyxl.worksheet.worksheet import Worksheet

from app.features.nat.services.results.execution import new_results_temp_path
from app.features.nat.services.results.tabular_loader import (
    iter_application_rows,
    iter_csv_rows,
    iter_merged_parts,
    sanitize_sheet_title,
)

XLSX_MAX_ROWS_PER_SHEET = 1_048_576

SheetSource = Literal['inline', 'application', 'csv', 'merged']


@dataclass(frozen=True, slots=True)
class SheetInput:
    title: str
    source: SheetSource
    paths: tuple[Path, ...] = ()
    inline_rows: tuple[tuple[str, ...], ...] | None = None
    original_filename: str | None = None


def build_workbook_to_temp(sheets: Sequence[SheetInput]) -> Path:
    destination = new_results_temp_path('.xlsx')
    try:
        build_workbook_file(sheets, destination)
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination


def build_workbook_file(
    sheets: Sequence[SheetInput],
    destination: Path,
    max_rows_per_sheet: int = XLSX_MAX_ROWS_PER_SHEET,
) -> None:
    if not sheets:
        raise ValueError('At least one worksheet is required to build results XLSX')
    if max_rows_per_sheet < 1:
        raise ValueError('max_rows_per_sheet must be positive')

    workbook = Workbook(write_only=True)
    used_titles: set[str] = set()
    for sheet in sheets:
        base_title = sanitize_sheet_title(sheet.title, used_titles=used_titles)
        worksheet = workbook.create_sheet(title=base_title)
        rows_in_sheet = 0
        continuation = 1
        for row in _iter_sheet_rows(sheet):
            if rows_in_sheet >= max_rows_per_sheet:
                continuation += 1
                next_title = sanitize_sheet_title(
                    f'{sheet.title}_{continuation}',
                    used_titles=used_titles,
                )
                worksheet = workbook.create_sheet(title=next_title)
                rows_in_sheet = 0
            worksheet.append([_text_cell(worksheet, value) for value in row])
            rows_in_sheet += 1
    workbook.save(destination)


def _iter_sheet_rows(sheet: SheetInput) -> Iterator[list[str]]:
    if sheet.source == 'inline':
        for row in sheet.inline_rows or ():
            yield list(row)
        return
    if sheet.source == 'application':
        yield from iter_application_rows(
            sheet.paths[0],
            original_filename=sheet.original_filename or '',
        )
        return
    if sheet.source == 'merged':
        yield from iter_merged_parts(sheet.paths)
        return
    yield from iter_csv_rows(sheet.paths[0])


def _text_cell(worksheet: Worksheet, value: str) -> Cell:
    cell = WriteOnlyCell(worksheet, value=value)
    # Keep long numeric logins/IPs as text; Excel would reinterpret them otherwise.
    cell.number_format = '@'
    return cell
