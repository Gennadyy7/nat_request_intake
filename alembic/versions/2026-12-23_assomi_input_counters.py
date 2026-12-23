"""assomi input counters

Revision ID: b7e3c1a9d2f4
Revises: ec401b45afa2
Create Date: 2026-12-23 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b7e3c1a9d2f4'
down_revision: str | Sequence[str] | None = 'ec401b45afa2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FOUND_COMMENT_OLD = 'Number of unique logins found in ASSOMI response'
_MISSING_COMMENT_OLD = 'Number of unique logins missing from ASSOMI response'
_FOUND_COMMENT_NEW = (
    'Number of unique login local parts found in ASSOMI response '
    '(local-part level, not rows); '
    'found_count + missing_count = unique_local_count'
)
_MISSING_COMMENT_NEW = (
    'Number of unique login local parts missing from ASSOMI response '
    '(local-part level, not rows); '
    'found_count + missing_count = unique_local_count'
)


def upgrade() -> None:
    """Add ASSOMI input counters T/L/F/C and clarify found/missing semantics."""
    op.add_column(
        'assomi_tasks',
        sa.Column(
            'total_lines',
            sa.Integer(),
            nullable=True,
            comment=(
                'T: non-empty CSV rows read from all spin_matched files '
                '(uploaded file rows for manual ASSOMI); T >= L >= F >= C'
            ),
        ),
    )
    op.add_column(
        'assomi_tasks',
        sa.Column(
            'login_row_count',
            sa.Integer(),
            nullable=True,
            comment='L: rows with non-empty login column among T (duplicates counted)',
        ),
    )
    op.add_column(
        'assomi_tasks',
        sa.Column(
            'unique_login_count',
            sa.Integer(),
            nullable=True,
            comment='F: distinct full login strings among L',
        ),
    )
    op.add_column(
        'assomi_tasks',
        sa.Column(
            'unique_local_count',
            sa.Integer(),
            nullable=True,
            comment=(
                'C: distinct login local parts sent to ASSOMI; '
                'found_count + missing_count = C; equals ASSOMI CSV data row count'
            ),
        ),
    )
    op.alter_column(
        'assomi_tasks',
        'found_count',
        existing_type=sa.Integer(),
        existing_nullable=True,
        comment=_FOUND_COMMENT_NEW,
    )
    op.alter_column(
        'assomi_tasks',
        'missing_count',
        existing_type=sa.Integer(),
        existing_nullable=True,
        comment=_MISSING_COMMENT_NEW,
    )


def downgrade() -> None:
    """Drop ASSOMI input counters and restore previous found/missing comments."""
    op.alter_column(
        'assomi_tasks',
        'found_count',
        existing_type=sa.Integer(),
        existing_nullable=True,
        comment=_FOUND_COMMENT_OLD,
    )
    op.alter_column(
        'assomi_tasks',
        'missing_count',
        existing_type=sa.Integer(),
        existing_nullable=True,
        comment=_MISSING_COMMENT_OLD,
    )
    op.drop_column('assomi_tasks', 'unique_local_count')
    op.drop_column('assomi_tasks', 'unique_login_count')
    op.drop_column('assomi_tasks', 'login_row_count')
    op.drop_column('assomi_tasks', 'total_lines')
