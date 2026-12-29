"""Decoding and delimiter detection for delimited text uploads."""

import codecs
from collections import Counter
from collections.abc import Iterator
import csv
from dataclasses import dataclass
import io
from typing import Final

_BOM_UTF32 = (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)
_BOM_UTF16 = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)

# Strict Unicode codecs are self-validating: a successful decode is trustworthy.
_UNICODE_ENCODINGS: Final[tuple[str, ...]] = ('utf-8-sig', 'utf-8')

# Single-byte code pages map almost every byte, so "first codec that does not
# raise" is meaningless here: cp1251 silently swallows cp866 bytes and turns the
# Cyrillic header row into mojibake. Candidates are ranked by plausibility.
# Order matters: on equal scores the earlier codec wins, so cp1251 keeps its
# historical priority.
_LEGACY_ENCODINGS: Final[tuple[str, ...]] = ('cp1251', 'cp866')

# Ranking inspects a prefix only: result artifacts can be hundreds of megabytes.
_SCORE_SAMPLE_BYTES: Final[int] = 4096

_CYRILLIC_FIRST: Final[int] = 0x0410
_CYRILLIC_LAST: Final[int] = 0x044F
_CYRILLIC_YO_CODES: Final[tuple[int, ...]] = (0x0401, 0x0451)

# Symbols that show up only when a single-byte code page was guessed wrong:
# cp866 read as cp1251 produces NBSP and soft hyphens, cp1251 read as cp866
# produces box-drawing and block characters.
_NBSP_CODE: Final[int] = 0x00A0
_SOFT_HYPHEN_CODE: Final[int] = 0x00AD
_C1_FIRST: Final[int] = 0x0080
_C1_LAST: Final[int] = 0x009F
_PSEUDOGRAPHICS_FIRST: Final[int] = 0x2500
_PSEUDOGRAPHICS_LAST: Final[int] = 0x259F
_MOJIBAKE_PENALTY: Final[int] = 3

_DELIMITER_CANDIDATES = (';', ',', '\t', '|')
_MAX_SNIFF_LINES = 20


class TextDecodeError(Exception):
    """Raised when uploaded bytes cannot be decoded into text."""


@dataclass(frozen=True, slots=True)
class DecodedText:
    text: str
    encoding: str


def decode_text(content: bytes) -> DecodedText:
    """Decode bytes using the most plausible encoding.

    Supported: UTF-8 (with or without BOM), UTF-16/UTF-32 with BOM, cp1251, cp866.
    """
    for decoded in iter_decoded_texts(content):
        return decoded
    raise TextDecodeError('Unable to decode file content')


def detect_encoding(content: bytes) -> str:
    """Encoding name for streaming decoding, ranked like iter_decoded_texts.

    Accepts a prefix sample: unicode validity is checked with an incremental
    decoder so a sample cut mid-character does not reject UTF-8.
    """
    if not content:
        return 'utf-8'
    if content.startswith(_BOM_UTF32):
        return 'utf-32'
    if content.startswith(_BOM_UTF16):
        return 'utf-16'
    for encoding in _UNICODE_ENCODINGS:
        decoder = codecs.getincrementaldecoder(encoding)()
        try:
            decoder.decode(content, final=False)
        except UnicodeDecodeError:
            continue
        return encoding
    sample = content[:_SCORE_SAMPLE_BYTES]
    ranked: list[tuple[int, int, str]] = []
    for order, encoding in enumerate(_LEGACY_ENCODINGS):
        try:
            decoded_sample = sample.decode(encoding)
        except UnicodeDecodeError:
            continue
        ranked.append((-_score_sample(decoded_sample), order, encoding))
    ranked.sort()
    if ranked:
        return ranked[0][2]
    raise TextDecodeError('Unable to decode file content')


def iter_decoded_texts(content: bytes) -> Iterator[DecodedText]:
    """Yield decoding candidates, best guess first.

    Unicode codecs are self-validating and short-circuit the search. Legacy
    single-byte code pages are ranked by how much the decoded sample looks like
    plain Cyrillic text; all of them are yielded so that a caller with domain
    knowledge (the expected header row) can override the ranking.
    """
    if not content:
        yield DecodedText(text='', encoding='utf-8')
        return

    if content.startswith(_BOM_UTF32):
        yield _decode_bom(content, 'utf-32')
        return

    if content.startswith(_BOM_UTF16):
        yield _decode_bom(content, 'utf-16')
        return

    for encoding in _UNICODE_ENCODINGS:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        yield DecodedText(text=text, encoding=encoding)
        return

    yield from _iter_legacy_decodings(content)


def _decode_bom(content: bytes, encoding: str) -> DecodedText:
    try:
        return DecodedText(text=content.decode(encoding), encoding=encoding)
    except UnicodeDecodeError as exc:
        raise TextDecodeError(f'Unable to decode {encoding} content') from exc


def _iter_legacy_decodings(content: bytes) -> Iterator[DecodedText]:
    sample = content[:_SCORE_SAMPLE_BYTES]
    ranked: list[tuple[int, int, str]] = []
    for order, encoding in enumerate(_LEGACY_ENCODINGS):
        try:
            decoded_sample = sample.decode(encoding)
        except UnicodeDecodeError:
            continue
        # Ascending sort on (-score, order) keeps the declared order on ties.
        ranked.append((-_score_sample(decoded_sample), order, encoding))
    ranked.sort()

    decoded_any = False
    for _, _, encoding in ranked:
        try:
            text = content.decode(encoding)
        except UnicodeDecodeError:
            continue
        decoded_any = True
        yield DecodedText(text=text, encoding=encoding)

    if not decoded_any:
        raise TextDecodeError('Unable to decode file content')


def _score_sample(sample: str) -> int:
    """Score how much a decoded sample looks like plain Russian text."""
    score = 0
    for character in sample:
        code = ord(character)
        if _CYRILLIC_FIRST <= code <= _CYRILLIC_LAST or code in _CYRILLIC_YO_CODES:
            score += 1
        elif _is_mojibake_marker(code):
            score -= _MOJIBAKE_PENALTY
    return score


def _is_mojibake_marker(code: int) -> bool:
    return (
        code in (_NBSP_CODE, _SOFT_HYPHEN_CODE)
        or _C1_FIRST <= code <= _C1_LAST
        or _PSEUDOGRAPHICS_FIRST <= code <= _PSEUDOGRAPHICS_LAST
    )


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
