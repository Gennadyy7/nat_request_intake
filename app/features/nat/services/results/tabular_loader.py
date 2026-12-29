"""Streaming row loaders for result artifacts.

Rows are yielded one at a time so workbook builds never hold a whole stage
in memory. Encoding is detected from a prefix sample; the delimiter is
sniffed from the head of the decoded stream.
"""

from collections.abc import Iterator, Sequence
import csv
from pathlib import Path

from openpyxl import load_workbook

from app.features.nat.constants import AllowedFileExtension
from app.features.nat.services.parsing.file_parser import resolve_extension
from app.features.nat.services.parsing.text_reader import (
    detect_delimiter,
    detect_encoding,
)

CSV_DELIMITER = ';'
EXCEL_MAX_SHEET_NAME_LENGTH = 31
_ENCODING_SAMPLE_BYTES = 65536
_SNIFF_CHARS = 65536


def iter_csv_rows(path: Path) -> Iterator[list[str]]:
    with path.open('rb') as raw:
        sample = raw.read(_ENCODING_SAMPLE_BYTES)
    encoding = detect_encoding(sample)
    with path.open('r', encoding=encoding, newline='') as handle:
        head = handle.read(_SNIFF_CHARS)
        delimiter = detect_delimiter(head, preferred=CSV_DELIMITER)
        handle.seek(0)
        for row in csv.reader(handle, delimiter=delimiter):
            yield [str(cell) for cell in row]


def iter_application_rows(path: Path, *, original_filename: str) -> Iterator[list[str]]:
    extension = resolve_extension(original_filename)
    if extension == AllowedFileExtension.XLSX:
        yield from _iter_xlsx_rows(path)
        return
    yield from iter_csv_rows(path)


def iter_merged_parts(paths: Sequence[Path]) -> Iterator[list[str]]:
    # Preserves the historical merge semantics: the first non-empty part keeps
    # its first row, every later part drops its first row (assumed header).
    header_taken = False
    for path in paths:
        rows = iter_csv_rows(path)
        first = next(rows, None)
        if first is None:
            continue
        if not header_taken:
            header_taken = True
            yield first
        yield from rows


def sanitize_sheet_title(title: str, *, used_titles: set[str]) -> str:
    normalized = title[:EXCEL_MAX_SHEET_NAME_LENGTH]
    if normalized not in used_titles:
        used_titles.add(normalized)
        return normalized

    suffix_index = 2
    while True:
        suffix = f'_{suffix_index}'
        base_length = EXCEL_MAX_SHEET_NAME_LENGTH - len(suffix)
        candidate = f'{title[:base_length]}{suffix}'
        if candidate not in used_titles:
            used_titles.add(candidate)
            return candidate
        suffix_index += 1


def _iter_xlsx_rows(path: Path) -> Iterator[list[str]]:
    workbook = load_workbook(filename=path, read_only=True, data_only=True)
    try:
        sheet = workbook.active
        if sheet is None:
            return
        for data_row in sheet.iter_rows(values_only=True):
            if data_row is None:
                continue
            yield [_cell_to_str(value) for value in data_row]
    finally:
        workbook.close()


def _cell_to_str(value: object) -> str:
    if value is None:
        return ''
    return str(value).strip()
