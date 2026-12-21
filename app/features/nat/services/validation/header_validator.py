from collections import Counter
from dataclasses import dataclass

from app.features.nat.constants import (
    REQUIRED_COLUMNS,
    InputColumnName,
)


@dataclass(frozen=True, slots=True)
class HeaderFailure:
    missing: tuple[str, ...] = ()
    extra: tuple[str, ...] = ()
    duplicates: tuple[str, ...] = ()

    def as_details(self) -> dict[str, list[str]]:
        details: dict[str, list[str]] = {}
        if self.missing:
            details['missing'] = list(self.missing)
        if self.extra:
            details['extra'] = list(self.extra)
        if self.duplicates:
            details['duplicates'] = list(self.duplicates)
        return details


def validate_headers(headers: list[str]) -> HeaderFailure | None:
    required_names = frozenset(column.value for column in REQUIRED_COLUMNS)
    counts = Counter(headers)
    duplicates = tuple(sorted(name for name, count in counts.items() if count > 1))
    present = set(counts)
    missing = tuple(sorted(required_names - present))
    extra = tuple(sorted(present - required_names))
    if not missing and not extra and not duplicates:
        return None
    return HeaderFailure(missing=missing, extra=extra, duplicates=duplicates)


def get_row_value(row: dict[str, str], column: InputColumnName) -> str:
    return row.get(column.value, '')
