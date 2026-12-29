from pathlib import Path

from openpyxl import load_workbook
import pytest

from app.features.nat.services.results.workbook import (
    SheetInput,
    build_workbook_file,
)


def _csv_sheet(tmp_path: Path, title: str, rows: int) -> SheetInput:
    path = tmp_path / f'{title}.csv'
    path.write_text(
        ''.join(
            f'login{i};10.0.0.{i % 256};01.01.2026 00:00:00;Start;AA;6\n'
            for i in range(rows)
        ),
        encoding='utf-8',
    )
    return SheetInput(title=title, source='csv', paths=(path,))


def _sheet_row_counts(path: Path) -> dict[str, int]:
    workbook = load_workbook(path, read_only=True)
    try:
        return {
            sheet.title: sum(1 for _ in sheet.iter_rows(values_only=True))
            for sheet in workbook.worksheets
        }
    finally:
        workbook.close()


def test_continuation_sheets_split_at_limit(tmp_path: Path) -> None:
    destination = tmp_path / 'out.xlsx'
    build_workbook_file(
        [_csv_sheet(tmp_path, 'SPIN', 25)],
        destination,
        max_rows_per_sheet=10,
    )
    assert _sheet_row_counts(destination) == {'SPIN': 10, 'SPIN_2': 10, 'SPIN_3': 5}


def test_text_format_preserved_for_long_digits(tmp_path: Path) -> None:
    path = tmp_path / 'long.csv'
    path.write_text(
        '220101630290003@beltel.by;12345678901234567890\n', encoding='utf-8'
    )
    destination = tmp_path / 'out.xlsx'
    build_workbook_file(
        [SheetInput(title='NAT', source='csv', paths=(path,))], destination
    )
    workbook = load_workbook(destination)
    try:
        sheet = workbook['NAT']
        login = sheet.cell(row=1, column=1)
        digits = sheet.cell(row=1, column=2)
        assert login.value == '220101630290003@beltel.by'
        assert digits.value == '12345678901234567890'
        assert digits.data_type == 's'
        assert login.number_format == '@'
        assert digits.number_format == '@'
    finally:
        workbook.close()


def test_empty_source_yields_single_empty_sheet(tmp_path: Path) -> None:
    path = tmp_path / 'empty.csv'
    path.write_bytes(b'')
    destination = tmp_path / 'out.xlsx'
    build_workbook_file(
        [SheetInput(title='NAT', source='csv', paths=(path,))], destination
    )
    assert _sheet_row_counts(destination) == {'NAT': 0}


def test_duplicate_titles_get_suffixes(tmp_path: Path) -> None:
    destination = tmp_path / 'out.xlsx'
    build_workbook_file(
        [_csv_sheet(tmp_path, 'SPIN', 1), _csv_sheet(tmp_path, 'SPIN', 1)],
        destination,
    )
    # _csv_sheet writes the same file name twice; titles still must not collide.
    assert set(_sheet_row_counts(destination)) == {'SPIN', 'SPIN_2'}


def test_inline_rows_and_sheet_order(tmp_path: Path) -> None:
    destination = tmp_path / 'out.xlsx'
    build_workbook_file(
        [
            SheetInput(
                title='Заявка',
                source='inline',
                inline_rows=(('Поле', 'Значение'), ('Номер', '1')),
            ),
            _csv_sheet(tmp_path, 'NAT', 2),
        ],
        destination,
    )
    workbook = load_workbook(destination, read_only=True)
    try:
        assert workbook.sheetnames == ['Заявка', 'NAT']
        assert list(workbook['Заявка'].iter_rows(values_only=True)) == [
            ('Поле', 'Значение'),
            ('Номер', '1'),
        ]
    finally:
        workbook.close()


def test_invalid_arguments_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match='At least one worksheet'):
        build_workbook_file([], tmp_path / 'out.xlsx')
    with pytest.raises(ValueError, match='max_rows_per_sheet'):
        build_workbook_file(
            [_csv_sheet(tmp_path, 'NAT', 1)],
            tmp_path / 'out.xlsx',
            max_rows_per_sheet=0,
        )
