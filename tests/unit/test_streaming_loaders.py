from pathlib import Path

from openpyxl import Workbook

from app.features.nat.services.parsing.text_reader import decode_text, detect_encoding
from app.features.nat.services.results.tabular_loader import (
    iter_application_rows,
    iter_csv_rows,
    iter_merged_parts,
)

_SAMPLE_TEXT = 'Дата;Внутренний IP;Область\n01.01.2026;10.0.0.1;6\n'


def test_detect_encoding_matches_decode_text_ranking() -> None:
    samples = [
        _SAMPLE_TEXT.encode('utf-8'),
        _SAMPLE_TEXT.encode('utf-8-sig'),
        _SAMPLE_TEXT.encode('cp1251'),
        _SAMPLE_TEXT.encode('cp866'),
        _SAMPLE_TEXT.encode('utf-16'),
        b'',
    ]
    for sample in samples:
        assert detect_encoding(sample) == decode_text(sample).encoding


def test_detect_encoding_tolerates_truncated_utf8_tail() -> None:
    truncated = _SAMPLE_TEXT.encode('utf-8')[:-1]
    # utf-8-sig ranks first and decodes BOM-less UTF-8 identically.
    assert detect_encoding(truncated) in {'utf-8', 'utf-8-sig'}


def test_iter_csv_rows_cp1251(tmp_path: Path) -> None:
    path = tmp_path / 'cp1251.csv'
    path.write_bytes(_SAMPLE_TEXT.encode('cp1251'))
    rows = list(iter_csv_rows(path))
    assert rows[0] == ['Дата', 'Внутренний IP', 'Область']
    assert rows[1] == ['01.01.2026', '10.0.0.1', '6']


def test_iter_csv_rows_strips_bom_and_detects_comma(tmp_path: Path) -> None:
    path = tmp_path / 'comma.csv'
    path.write_bytes('a,b,c\n1,2,3\n'.encode('utf-8-sig'))
    rows = list(iter_csv_rows(path))
    assert rows == [['a', 'b', 'c'], ['1', '2', '3']]


def test_iter_csv_rows_empty_file(tmp_path: Path) -> None:
    path = tmp_path / 'empty.csv'
    path.write_bytes(b'')
    assert list(iter_csv_rows(path)) == []


def test_iter_merged_parts_skips_later_headers(tmp_path: Path) -> None:
    part1 = tmp_path / 'part1.csv'
    part2 = tmp_path / 'part2.csv'
    empty = tmp_path / 'empty.csv'
    part1.write_text('h1;h2\na;b\nc;d\n', encoding='utf-8')
    part2.write_text('h1;h2\ne;f\n', encoding='utf-8')
    empty.write_bytes(b'')
    rows = list(iter_merged_parts([part1, empty, part2]))
    assert rows == [['h1', 'h2'], ['a', 'b'], ['c', 'd'], ['e', 'f']]


def test_iter_application_rows_xlsx(tmp_path: Path) -> None:
    path = tmp_path / 'app.xlsx'
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(['login', 'ip'])
    sheet.append(['user@beltel.by', '10.0.0.1'])
    workbook.save(path)
    rows = list(iter_application_rows(path, original_filename='app.xlsx'))
    assert rows == [['login', 'ip'], ['user@beltel.by', '10.0.0.1']]


def test_iter_application_rows_csv_fallback(tmp_path: Path) -> None:
    path = tmp_path / 'app.csv'
    path.write_text('a;b\n1;2\n', encoding='utf-8')
    rows = list(iter_application_rows(path, original_filename='app.csv'))
    assert rows == [['a', 'b'], ['1', '2']]
