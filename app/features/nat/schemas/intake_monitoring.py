from datetime import datetime

from pydantic import BaseModel, Field

from app.features.assomi.constants import AssomiTaskStatus
from app.features.email.constants import EmailReplyStatus
from app.features.nat.constants import (
    NatResultProcessingStatus,
    NatStageStatus,
)
from app.features.nat.schemas.intake_list import NatIntakeListItem
from app.features.nat.schemas.pagination import PaginationMeta


class IntakeFileRowStats(BaseModel):
    total: int = Field(ge=0)
    rejected: int = Field(ge=0)
    passed: int = Field(ge=0)


class IntakeNatTaskStats(BaseModel):
    status: NatStageStatus
    total: int = Field(ge=0)
    pending_dispatch: int = Field(ge=0)
    in_progress: int = Field(ge=0)
    completed: int = Field(ge=0)
    failed: int = Field(ge=0)


def derive_nat_stage_status(
    *,
    total: int,
    pending_dispatch: int,
    in_progress: int,
    completed: int,
    failed: int,
) -> NatStageStatus:
    """Machine status of a NAT stage derived from task counters (source of truth: nat_tasks).

    pending — nothing has been dispatched to NAT yet; in_progress — the stage is
    underway (there are tasks in progress or pending dispatch); completed / failed /
    partially_failed — terminal outcomes. Paused state is not encoded here: it is
    available at the application level (processing_paused / global_processing_paused).
    """
    if pending_dispatch == total:
        return NatStageStatus.PENDING
    if pending_dispatch + in_progress > 0:
        return NatStageStatus.IN_PROGRESS
    if completed == total:
        return NatStageStatus.COMPLETED
    if failed == total:
        return NatStageStatus.FAILED
    return NatStageStatus.PARTIALLY_FAILED


class IntakeResultProcessingStats(BaseModel):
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
    completed_at: datetime | None = None


class IntakeAssomiStats(BaseModel):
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
    spin_written_matches_input: bool | None = None
    error_message: str | None = None
    completed_at: datetime | None = None


class NatIntakeMonitoringListItem(NatIntakeListItem):
    rows: IntakeFileRowStats | None = None
    tasks: IntakeNatTaskStats | None = None
    email_reply_status: EmailReplyStatus | None = None
    result_email_status: EmailReplyStatus | None = None
    result_processing: IntakeResultProcessingStats | None = None
    assomi: IntakeAssomiStats | None = None


class NatIntakeMonitoringListResponse(BaseModel):
    data: list[NatIntakeMonitoringListItem]
    meta: PaginationMeta
    global_processing_paused: bool
