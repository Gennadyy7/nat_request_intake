from datetime import datetime

from app.features.assomi.constants import AssomiTaskStatus
from app.features.assomi.schemas import derive_assomi_counters
from app.features.email.constants import EmailReplyStatus
from app.features.nat.constants import (
    IntakeSource,
    IntakeStatus,
    NatResultProcessingStatus,
    ValidationErrorCode,
    is_file_level_intake_rejection,
)
from app.features.nat.repository_records import (
    NatIntakeListRecord,
    NatIntakeMonitoringListRecord,
)
from app.features.nat.schemas.intake_monitoring import (
    IntakeAssomiStats,
    IntakeFileRowStats,
    IntakeNatTaskStats,
    IntakeResultProcessingStats,
    NatIntakeMonitoringListItem,
    derive_nat_stage_status,
)
from app.features.nat.schemas.result_processing import derive_spin_counters
from app.features.nat.services.listing.intake_mapping import to_intake_list_item


def to_monitoring_list_item(
    record: NatIntakeMonitoringListRecord,
) -> NatIntakeMonitoringListItem:
    base = to_intake_list_item(
        _to_list_record(record),
    )
    return NatIntakeMonitoringListItem(
        **base.model_dump(),
        rows=_build_row_stats(record),
        tasks=_build_task_stats(record),
        email_reply_status=_parse_reply_status(record.email_reply_status),
        result_email_status=_parse_result_email_status(record.result_emailed_at),
        result_processing=_build_result_processing_stats(record),
        assomi=_build_assomi_stats(record),
    )


def _to_list_record(record: NatIntakeMonitoringListRecord) -> NatIntakeListRecord:
    return NatIntakeListRecord(
        intake=record.intake,
        batch_id=record.batch_id,
        processing_paused=record.processing_paused,
        single_stage_only=record.single_stage_only,
        is_email_intake=record.is_email_intake,
    )


def _is_manual_bypass_source(source: str) -> bool:
    return source in {
        IntakeSource.MANUAL_SPIN.value,
        IntakeSource.MANUAL_ASSOMI.value,
    }


def _build_row_stats(
    record: NatIntakeMonitoringListRecord,
) -> IntakeFileRowStats | None:
    if _is_manual_bypass_source(record.intake.source):
        return None
    if record.batch_id is not None:
        assert record.batch_row_count is not None
        total = record.batch_row_count
        rejected = record.rejected_row_count
        return IntakeFileRowStats(
            total=total,
            rejected=rejected,
            passed=total - rejected,
        )

    intake = record.intake
    if (
        intake.status == IntakeStatus.REJECTED.value
        and intake.error_code == ValidationErrorCode.NO_VALID_ROWS.value
    ):
        rejected = record.rejected_row_count
        return IntakeFileRowStats(
            total=rejected,
            rejected=rejected,
            passed=0,
        )

    if intake.status == IntakeStatus.REJECTED.value and is_file_level_intake_rejection(
        intake.error_code
    ):
        return None

    return None


def _build_task_stats(
    record: NatIntakeMonitoringListRecord,
) -> IntakeNatTaskStats | None:
    if _is_manual_bypass_source(record.intake.source):
        return None
    if record.tasks_total is None:
        return None

    total = record.tasks_total
    pending_dispatch = record.tasks_pending_dispatch or 0
    in_progress = record.tasks_in_progress or 0
    completed = record.tasks_completed or 0
    failed = total - pending_dispatch - in_progress - completed
    return IntakeNatTaskStats(
        status=derive_nat_stage_status(
            total=total,
            pending_dispatch=pending_dispatch,
            in_progress=in_progress,
            completed=completed,
            failed=failed,
        ),
        total=total,
        pending_dispatch=pending_dispatch,
        in_progress=in_progress,
        completed=completed,
        failed=failed,
    )


def _build_result_processing_stats(
    record: NatIntakeMonitoringListRecord,
) -> IntakeResultProcessingStats | None:
    if record.intake.source == IntakeSource.MANUAL_ASSOMI.value:
        return None
    if record.result_processing_status is None:
        return None

    total_lines = record.result_processing_total_lines or 0
    parse_dropped_count, skipped_incomplete_count = derive_spin_counters(
        total_lines=total_lines,
        total_to_match=record.result_processing_total_to_match,
        matched_unique_count=record.result_processing_matched_unique_count,
        written_count=record.result_processing_written_count,
    )
    return IntakeResultProcessingStats(
        status=NatResultProcessingStatus(record.result_processing_status),
        total_lines=total_lines,
        total_to_match=record.result_processing_total_to_match,
        unique_input_count=record.result_processing_unique_input_count,
        matched_count=record.result_processing_matched_count,
        matched_unique_count=record.result_processing_matched_unique_count,
        written_count=record.result_processing_written_count,
        parse_dropped_count=parse_dropped_count,
        skipped_incomplete_count=skipped_incomplete_count,
        error_message=record.result_processing_error_message,
        completed_at=record.result_processing_completed_at,
    )


def _build_assomi_stats(
    record: NatIntakeMonitoringListRecord,
) -> IntakeAssomiStats | None:
    if record.assomi_status is None:
        return None
    parse_dropped_count, duplicate_login_rows, domain_collapsed_count = (
        derive_assomi_counters(
            total_lines=record.assomi_total_lines,
            login_row_count=record.assomi_login_row_count,
            unique_login_count=record.assomi_unique_login_count,
            unique_local_count=record.assomi_unique_local_count,
        )
    )
    return IntakeAssomiStats(
        status=AssomiTaskStatus(record.assomi_status),
        found_count=record.assomi_found_count,
        missing_count=record.assomi_missing_count,
        total_lines=record.assomi_total_lines,
        login_row_count=record.assomi_login_row_count,
        unique_login_count=record.assomi_unique_login_count,
        unique_local_count=record.assomi_unique_local_count,
        parse_dropped_count=parse_dropped_count,
        duplicate_login_rows=duplicate_login_rows,
        domain_collapsed_count=domain_collapsed_count,
        spin_written_matches_input=_spin_written_matches_input(record),
        error_message=record.assomi_error_message,
        completed_at=record.assomi_completed_at,
    )


def _spin_written_matches_input(
    record: NatIntakeMonitoringListRecord,
) -> bool | None:
    """Cross-stage check verifying W (SPIN written_count) == T (ASSOMI total_lines).

    Returns None for manual_assomi (no actual SPIN stage occurred) or when
    either operand is unknown. False indicates that files changed between
    stages (manual intervention, force-restart, or partial file loss).
    """
    if record.intake.source == IntakeSource.MANUAL_ASSOMI.value:
        return None
    if (
        record.assomi_total_lines is None
        or record.result_processing_written_count is None
    ):
        return None
    return record.assomi_total_lines == record.result_processing_written_count


def _parse_reply_status(value: str | None) -> EmailReplyStatus | None:
    if value is None:
        return None
    return EmailReplyStatus(value)


def _parse_result_email_status(
    result_emailed_at: datetime | None,
) -> EmailReplyStatus | None:
    if result_emailed_at is None:
        return None
    return EmailReplyStatus.SENT
