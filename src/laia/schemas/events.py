"""Pydantic schemas for the events API."""

from __future__ import annotations

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from laia.services.reminders import MAX_TIMED_MINUTES
from laia.services.reminders import reminder_at as compute_reminder_at


def _validate_iana_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Invalid IANA timezone: {value}") from exc
    return value


class EventCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=500)
    description: str | None = None
    location: str | None = Field(default=None, max_length=500)
    start_at: datetime
    end_at: datetime
    timezone: str
    all_day: bool = False
    # Leave unset for the default reminder; null turns the reminder off.
    # See laia.services.reminders for what the number means on an all-day event.
    reminder_minutes_before: int | None = Field(default=None, ge=0, le=MAX_TIMED_MINUTES)

    @field_validator("timezone")
    @classmethod
    def timezone_must_be_iana(cls, value: str) -> str:
        return _validate_iana_timezone(value)

    @model_validator(mode="after")
    def end_after_start(self) -> EventCreate:
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be greater than start_at")
        return self


class EventUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    description: str | None = None
    location: str | None = Field(default=None, max_length=500)
    start_at: datetime | None = None
    end_at: datetime | None = None
    timezone: str | None = None
    all_day: bool | None = None
    # Leave unset to keep the reminder; null turns the reminder off.
    # See laia.services.reminders for what the number means on an all-day event.
    reminder_minutes_before: int | None = Field(default=None, ge=0, le=MAX_TIMED_MINUTES)

    @field_validator("timezone")
    @classmethod
    def timezone_must_be_iana(cls, value: str | None) -> str | None:
        if value is None:
            return value
        return _validate_iana_timezone(value)


class EventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    description: str | None
    location: str | None
    start_at: datetime
    end_at: datetime
    timezone: str
    all_day: bool
    reminder_minutes_before: int | None
    created_at: datetime
    updated_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def reminder_at(self) -> datetime | None:
        """When the reminder fires, or null when it is off."""
        return compute_reminder_at(
            start_at=self.start_at,
            timezone=self.timezone,
            all_day=self.all_day,
            minutes=self.reminder_minutes_before,
        )


class EventList(BaseModel):
    items: list[EventRead]
    total: int
