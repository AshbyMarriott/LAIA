"""Shared wording for dates and times in assistant replies and notifications."""

from __future__ import annotations

from datetime import date, datetime


def format_day(day: date) -> str:
    return f"{day.strftime('%B')} {day.day}"


def format_clock(moment: datetime) -> str:
    hour = moment.strftime("%I").lstrip("0") or "12"
    return f"{hour}:{moment.strftime('%M %p')}"
