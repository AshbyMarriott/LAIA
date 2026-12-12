"""Response models for the notification schedule."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ScheduledNotification(BaseModel):
    # "reminder:<event id>" or "summary:<YYYY-MM-DD>"; stable across syncs.
    id: str
    kind: Literal["reminder", "summary"]
    fire_at: datetime
    title: str
    body: str
    # The event a tap opens: the reminder's event, or the summary's first event.
    event_id: uuid.UUID


class NotificationSchedule(BaseModel):
    items: list[ScheduledNotification]
    generated_at: datetime
