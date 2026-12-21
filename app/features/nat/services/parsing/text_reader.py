"""Decoding and delimiter detection for delimited text uploads."""

import codecs
from collections import Counter
import csv
from dataclasses import dataclass
import io

_BOM_UTF32 = (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)
_BOM_UTF16 = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)

# cp1251 идёт последним: он не бросает UnicodeDecodeError
# и «съел» бы битый UTF-8.
_FALLBACK_ENCODINGS = ('utf-8-sig', 'utf-8', 'cp1251')
_DELIMITER_CANDIDATES = (';', ',', '\t', '|')
_MAX_SNIFF_LINES = 20


class TextDecodeError(Exception):
    """Raised when uploaded bytes cannot be decoded into text."""


@dataclass(frozen=True, slots=True)
class DecodedText:
    text: str
    encoding: str


def decode_text(content: bytes) -> DecodedText:
    """Декодирует содержимое, поддерживая UTF-8, UTF-16 и cp1251."""
    if not content:
        return DecodedText(text='', encoding='utf-8')
    if content.startswith(_BOM_UTF32):
        return DecodedText(text=content.decode('utf-32'), encoding='utf-32')
    if content.startswith(_BOM_UTF16):
        return DecodedText(text=content.decode('utf-16'), encoding='utf-16')
    for encoding in _FALLBACK_ENCODINGS:
        try:
            return DecodedText(text=content.decode(encoding), encoding=encoding)
        except UnicodeDecodeError:
            continue
    raise TextDecodeError('Unable to decode file content')


def detect_delimiter(text: str, *, preferred: str) -> str:
    """Выбирает разделитель по стабильности числа колонок."""
    lines = [line for line in text.splitlines() if line.strip()][:_MAX_SNIFF_LINES]
    if not lines:
        return preferred

    candidates = tuple(dict.fromkeys((preferred, *_DELIMITER_CANDIDATES)))
    best_delimiter = preferred
    best_score: tuple[float, bool] | None = None
    for delimiter in candidates:
        counts = [_count_fields(line, delimiter) for line in lines]
        fields, hits = Counter(counts).most_common(1)[0]
        if fields < 2:
            continue
        score = (hits / len(counts), delimiter == preferred)
        if best_score is None or score > best_score:
            best_score = score
            best_delimiter = delimiter
    return best_delimiter


def _count_fields(line: str, delimiter: str) -> int:
    try:
        return len(next(csv.reader(io.StringIO(line), delimiter=delimiter)))
    except (csv.Error, StopIteration):
        return 0
