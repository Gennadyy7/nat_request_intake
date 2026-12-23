from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field

from app.features.assomi.constants import AssomiTaskStatus
from app.features.nat.constants import IntakeSource


def derive_assomi_counters(
    *,
    total_lines: int | None,
    login_row_count: int | None,
    unique_login_count: int | None,
    unique_local_count: int | None,
) -> tuple[int | None, int | None, int | None]:
    """Вычисляемые счётчики ASSOMI.

    (parse_dropped_count, duplicate_login_rows, domain_collapsed_count):
    parse_dropped_count = T - L; duplicate_login_rows = L - F;
    domain_collapsed_count = F - C. None, если любой операнд None.
    """
    parse_dropped_count = (
        None
        if total_lines is None or login_row_count is None
        else total_lines - login_row_count
    )
    duplicate_login_rows = (
        None
        if login_row_count is None or unique_login_count is None
        else login_row_count - unique_login_count
    )
    domain_collapsed_count = (
        None
        if unique_login_count is None or unique_local_count is None
        else unique_login_count - unique_local_count
    )
    return parse_dropped_count, duplicate_login_rows, domain_collapsed_count


class AssomiTaskListItem(BaseModel):
    id: UUID
    aggregation_task_id: UUID
    batch_id: UUID
    intake_number: int = Field(ge=1)
    sender_email: EmailStr
    status: AssomiTaskStatus
    found_count: int | None = None
    missing_count: int | None = None
    total_lines: int | None = None
    login_row_count: int | None = None
    unique_login_count: int | None = None
    unique_local_count: int | None = None
    parse_dropped_count: int | None = None
    duplicate_login_rows: int | None = None
    domain_collapsed_count: int | None = None
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class AssomiTaskDetail(AssomiTaskListItem):
    pass


class ManualAssomiEnrichResponse(BaseModel):
    intake_id: UUID
    intake_number: int = Field(ge=1)
    batch_id: UUID
    result_processing_id: UUID
    assomi_task_id: UUID
    source: Literal[IntakeSource.MANUAL_ASSOMI] = IntakeSource.MANUAL_ASSOMI
    status: Literal['accepted_for_assomi_enrichment'] = 'accepted_for_assomi_enrichment'
    file_name: str
