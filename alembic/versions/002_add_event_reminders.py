"""Add a reminder setting to events.

Revision ID: 002_add_event_reminders
Revises: 001_create_events
Create Date: 2026-12-12

Existing events get the defaults new events get: 30 minutes before a timed event, and
12:00 PM the day before an all-day event (720 minutes before its midnight start).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "002_add_event_reminders"
down_revision: str | None = "001_create_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("events", sa.Column("reminder_minutes_before", sa.Integer(), nullable=True))
    op.execute("UPDATE events SET reminder_minutes_before = CASE WHEN all_day THEN 720 ELSE 30 END")
    op.create_check_constraint(
        "ck_events_reminder_range",
        "events",
        "reminder_minutes_before IS NULL OR reminder_minutes_before BETWEEN 0 AND 40320",
    )
    op.create_check_constraint(
        "ck_events_all_day_reminder_day_before",
        "events",
        "NOT all_day OR reminder_minutes_before IS NULL "
        "OR reminder_minutes_before BETWEEN 1 AND 1440",
    )


def downgrade() -> None:
    op.drop_constraint("ck_events_all_day_reminder_day_before", "events", type_="check")
    op.drop_constraint("ck_events_reminder_range", "events", type_="check")
    op.drop_column("events", "reminder_minutes_before")
