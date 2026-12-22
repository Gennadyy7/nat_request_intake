from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.features.nat.constants import NatResultProcessingStatus


def derive_spin_counters(
    *,
    total_lines: int,
    total_to_match: int | None,
    matched_unique_count: int | None,
    written_count: int | None,
) -> tuple[int | None, int | None]:
    """Вычисляемые счётчики: (parse_dropped_count, skipped_incomplete_count).

    parse_dropped_count = R - P; skipped_incomplete_count = M_uniq - W.
    None, если любой операнд None.
    """
    parse_dropped_count = (
        None if total_to_match is None else total_lines - total_to_match
    )
    skipped_incomplete_count = (
        None
        if matched_unique_count is None or written_count is None
        else matched_unique_count - written_count
    )
    return parse_dropped_count, skipped_incomplete_count


class NatResultProcessingListItem(BaseModel):
    id: UUID
    batch_id: UUID
    intake_number: int = Field(ge=1)
    sender_email: EmailStr
    status: NatResultProcessingStatus
    total_lines: int = Field(ge=0)
    total_to_match: int | None = None
    unique_input_count: int | None = None
    matched_count: int | None = None
    matched_unique_count: int | None = None
    written_count: int | None = None
    parse_dropped_count: int | None = None
    skipped_incomplete_count: int | None = None
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class NatResultProcessingDetail(NatResultProcessingListItem):
    pass
