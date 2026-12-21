import csv
import io
from pathlib import PurePath

from openpyxl import load_workbook

from app.core.config import settings
from app.core.logging import get_logger
from app.features.nat.constants import AllowedFileExtension, InputColumnName
from app.features.nat.domain.parsed_file import ParsedFile, ParsedRow
from app.features.nat.services.parsing.text_reader import (
    detect_delimiter,
    iter_decoded_texts,
)
from app.features.nat.services.validation.header_validator import validate_headers

logger = get_logger(__name__)


def parse_file_content(
    content: bytes,
    extension: AllowedFileExtension,
) -> ParsedFile:
    if extension == AllowedFileExtension.XLSX:
        return _parse_xlsx(content)
    return _parse_text_content(content)


def _parse_text_content(content: bytes) -> ParsedFile:
    """Parse delimited text, anchoring the encoding choice on the header row.

    text_reader ranks encodings by plausibility; the expected column names give a
    deterministic answer for NAT uploads. The first candidate that produces
    exactly the expected headers wins. When none does, the best-ranked parse is
    returned, so rejection details stay unchanged.
    """
    best_parsed: ParsedFile | None = None
    tried_encodings: list[str] = []

    for decoded in iter_decoded_texts(content):
        parsed = _parse_delimited_text(decoded.text)
        tried_encodings.append(decoded.encoding)
        if validate_headers(parsed.headers) is None:
            logger.debug('Upload decoded: encoding={}', decoded.encoding)
            return parsed
        if best_parsed is None:
            best_parsed = parsed

    assert best_parsed is not None
    logger.warning(
        'Upload headers do not match the expected columns: encodings={}',
        tried_encodings,
    )
    return best_parsed


def _parse_delimited_text(text: str) -> ParsedFile:
    delimiter = settings.NAT_INPUT_FIELD_SEPARATOR
    if settings.NAT_INPUT_DELIMITER_AUTODETECT:
        delimiter = detect_delimiter(text, preferred=delimiter)
    return _parse_delimited(text, delimiter)


def _trim_trailing_empty(values: list[str]) -> list[str]:
    end = len(values)
    while end > 0 and not values[end - 1]:
        end -= 1
    return values[:end]


def _normalize_row_values(headers: list[str], values: list[str]) -> list[str]:
    """Normalize a row to match the header length without losing significant values.

    - Trailing empty cells are stripped (Excel artifact);
    - If only the last column is missing and it is "Region" (Область),
      pad it with an empty string (commonly caused by a missing trailing `;`);
    - Leave everything else unchanged so the validator can report
      the length mismatch.
    """
    if len(values) > len(headers):
        extra = values[len(headers) :]
        if all(not cell.strip() for cell in extra):
            return values[: len(headers)]
        return values

    if (
        len(values) == len(headers) - 1
        and headers
        and headers[-1] == InputColumnName.REGION.value
    ):
        return [*values, '']

    return values


def _build_parsed_row(headers: list[str], row_values: list[str]) -> ParsedRow:
    return ParsedRow(
        values={
            headers[index]: row_values[index].strip() if index < len(row_values) else ''
            for index in range(len(headers))
        },
        raw_field_count=len(row_values),
    )


def _parse_delimited(content: str, delimiter: str) -> ParsedFile:
    reader = csv.reader(io.StringIO(content), delimiter=delimiter)
    table = [row for row in reader if any(cell.strip() for cell in row)]
    if not table:
        return ParsedFile(headers=[], rows=[])

    headers = [cell.strip() for cell in table[0]]
    while headers and not headers[-1]:
        headers.pop()

    rows = [
        _build_parsed_row(headers, _normalize_row_values(headers, row_values))
        for row_values in table[1:]
    ]
    return ParsedFile(headers=headers, rows=rows)


def _parse_xlsx(content: bytes) -> ParsedFile:
    workbook = load_workbook(
        filename=io.BytesIO(content), read_only=True, data_only=True
    )
    try:
        sheet = workbook.active
        if sheet is None:
            return ParsedFile(headers=[], rows=[])

        row_iter = sheet.iter_rows(values_only=True)
        header_row = next(row_iter, None)
        if header_row is None:
            return ParsedFile(headers=[], rows=[])

        headers = _trim_trailing_empty([_cell_to_str(value) for value in header_row])
        rows: list[ParsedRow] = []
        for data_row in row_iter:
            if data_row is None or not any(
                value is not None and str(value).strip() for value in data_row
            ):
                continue
            row_values = _trim_trailing_empty(
                [_cell_to_str(value) for value in data_row]
            )
            # In xlsx, column positions are fixed: missing cells on the right
            # represent empty values rather than a "short" row.
            if len(row_values) < len(headers):
                row_values.extend([''] * (len(headers) - len(row_values)))
            rows.append(_build_parsed_row(headers, row_values))

        return ParsedFile(headers=headers, rows=rows)
    finally:
        workbook.close()


def _cell_to_str(value: object) -> str:
    if value is None:
        return ''
    return str(value).strip()


def resolve_extension(filename: str) -> AllowedFileExtension | None:
    suffix = PurePath(filename).suffix.lower()
    try:
        return AllowedFileExtension(suffix)
    except ValueError:
        return None
