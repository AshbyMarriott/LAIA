"""Event reminder rules: defaults, limits, when a reminder fires, and how it reads.

`reminder_minutes_before` is NULL when the reminder is off. Otherwise it counts back from the
event's start:

- Timed events count back in real time, so "30 minutes before" is always 30 minutes.
- All-day events fire on the day before, at a clock time in the event's own timezone. The value
  counts back from the event's local midnight start, so 720 is 12:00 PM the day before and 1440
  is midnight at the start of the day before. Counting in clock time keeps the reminder at noon
  across a daylight-saving change.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from laia.services.formatting import format_clock

DEFAULT_TIMED_MINUTES = 30
DEFAULT_ALL_DAY_MINUTES = 720  # 12:00 PM the day before
MAX_TIMED_MINUTES = 40320  # 4 weeks
MIN_ALL_DAY_MINUTES = 1  # 11:59 PM the day before
MAX_ALL_DAY_MINUTES = 1440  # midnight at the start of the day before


class ReminderError(ValueError):
    """A reminder setting that doesn't fit the event."""


def default_reminder(all_day: bool) -> int:
    return DEFAULT_ALL_DAY_MINUTES if all_day else DEFAULT_TIMED_MINUTES


def validate_reminder(minutes: int | None, *, all_day: bool) -> int | None:
    if minutes is None:
        return None
    if all_day:
        if not MIN_ALL_DAY_MINUTES <= minutes <= MAX_ALL_DAY_MINUTES:
            raise ReminderError(
                "An all-day event's reminder must fall on the day before: "
                f"reminder_minutes_before must be {MIN_ALL_DAY_MINUTES} to {MAX_ALL_DAY_MINUTES}"
            )
        return minutes
    if not 0 <= minutes <= MAX_TIMED_MINUTES:
        raise ReminderError(f"reminder_minutes_before must be 0 to {MAX_TIMED_MINUTES} (4 weeks)")
    return minutes


def all_day_minutes_for_clock(clock: time) -> int:
    """Minutes before an all-day event's midnight start for a clock time on the day before."""
    return 1440 - (clock.hour * 60 + clock.minute)


def reminder_at(
    *,
    start_at: datetime,
    timezone: str,
    all_day: bool,
    minutes: int | None,
) -> datetime | None:
    """When the reminder fires, or None when it is off."""
    if minutes is None:
        return None
    if not all_day:
        return start_at - timedelta(minutes=minutes)
    tz = ZoneInfo(timezone)
    local_start = start_at.astimezone(tz) if start_at.tzinfo else start_at.replace(tzinfo=tz)
    day_before = local_start.date() - timedelta(days=1)
    minutes_after_midnight = 1440 - minutes
    clock = time(hour=minutes_after_midnight // 60, minute=minutes_after_midnight % 60)
    return datetime.combine(day_before, clock, tzinfo=tz)


def _plural(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


def describe_reminder(minutes: int | None, *, all_day: bool) -> str:
    """Plain wording for a reminder setting: "30 minutes before", "12:00 PM the day before"."""
    if minutes is None:
        return "off"
    if all_day:
        minutes_after_midnight = 1440 - minutes
        clock = datetime.combine(
            datetime.min.date(),
            time(hour=minutes_after_midnight // 60, minute=minutes_after_midnight % 60),
        )
        return f"{format_clock(clock)} the day before"
    if minutes == 0:
        return "at the start"
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    if days:
        parts.append(_plural(days, "day"))
    if hours:
        parts.append(_plural(hours, "hour"))
    if mins:
        parts.append(_plural(mins, "minute"))
    return " ".join(parts) + " before"


# A clock time in a reminder phrase: "6pm", "6:30 p.m.", "18:00", "noon", "midnight".
_CLOCK = re.compile(
    r"\b(?:(?P<noon>noon|midday)|(?P<midnight>midnight)|"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<meridiem>[ap])\.?\s*m\b\.?|"
    r"(?P<hour24>\d{2}):(?P<minute24>\d{2}))",
    re.IGNORECASE,
)
_DAY_BEFORE = re.compile(
    r"\b(?:day|night|evening|morning|afternoon)\s+before\b|\bprevious\s+(?:day|night|evening)\b",
    re.IGNORECASE,
)


def parse_reminder_clock(expression: str) -> tuple[time, bool]:
    """The clock time in a reminder phrase, and whether it names the day before.

    Only unambiguous times count: "6" or "6:30" could be morning or evening.
    """
    match = _CLOCK.search(expression)
    if match is None:
        raise ReminderError(
            f'I couldn\'t tell what time "{expression}" means. Give a time like "6 PM".'
        )
    if match["noon"]:
        clock = time(12, 0)
    elif match["midnight"]:
        clock = time(0, 0)
    elif match["hour24"]:
        hour, minute = int(match["hour24"]), int(match["minute24"])
        if hour > 23 or minute > 59:
            raise ReminderError(f'"{match.group(0)}" isn\'t a time of day.')
        clock = time(hour, minute)
    else:
        hour, minute = int(match["hour"]), int(match["minute"] or 0)
        if not 1 <= hour <= 12 or minute > 59:
            raise ReminderError(f'"{match.group(0)}" isn\'t a time of day.')
        hour %= 12
        if match["meridiem"].lower() == "p":
            hour += 12
        clock = time(hour, minute)
    return clock, bool(_DAY_BEFORE.search(expression))


def resolve_reminder(
    *,
    minutes: int | None,
    time_expression: str | None,
    off: bool,
    all_day: bool,
    start_at: datetime,
    timezone: str,
) -> int | None:
    """Turn what the user asked for into reminder_minutes_before for this event.

    The model gives either an amount of notice in minutes or a clock time phrase; dates and
    times are worked out here. Raises ReminderError, with wording for the user, when the
    request doesn't fit the event.
    """
    if off:
        return None
    if time_expression:
        clock, day_before = parse_reminder_clock(time_expression)
        if all_day:
            return all_day_minutes_for_clock(clock)
        tz = ZoneInfo(timezone)
        local_start = start_at.astimezone(tz)
        day = local_start.date() - timedelta(days=1 if day_before else 0)
        fire = datetime.combine(day, clock, tzinfo=tz)
        if fire > local_start:
            raise ReminderError(
                f"{format_clock(fire)} is after the event starts, so it can't be the reminder time."
            )
        return int((start_at - fire).total_seconds() // 60)
    if minutes is None:
        raise ValueError("resolve_reminder needs minutes, a time expression or off")
    if all_day:
        if minutes == 1440:
            # "A day before" an all-day event: the usual time on the day before.
            return DEFAULT_ALL_DAY_MINUTES
        raise ReminderError(
            "Reminders for all-day events go off the day before, at a time you choose, "
            'like "6 PM the day before".'
        )
    if minutes < 0:
        raise ReminderError("A reminder has to come before the event starts.")
    if minutes > MAX_TIMED_MINUTES:
        raise ReminderError("I can set a reminder up to 4 weeks before an event.")
    return minutes
