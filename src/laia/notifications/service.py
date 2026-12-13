"""Work out which notifications the phone should schedule next.

A notification's text is fixed when the phone schedules it, and iOS keeps at most 64 pending
per app, so the phone asks for the nearest ones at every sync and replaces what it had.
Reminder times come from the event (laia.services.reminders). Summaries and the times shown
in notification text use the phone's timezone, which may differ from an event's.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from laia.models.event import Event
from laia.notifications.schemas import ScheduledNotification
from laia.services.calendar import CalendarService
from laia.services.formatting import format_clock, format_day
from laia.services.reminders import MAX_TIMED_MINUTES, reminder_at

MAX_ITEMS = 64
# How far ahead to look. Anything later is picked up by a later sync.
SCHEDULE_WINDOW = timedelta(days=30)


def _local_dates(event: Event) -> tuple[date, date]:
    """An all-day event's first day and its exclusive end day, in its own timezone."""
    tz = ZoneInfo(event.timezone)
    return event.start_at.astimezone(tz).date(), event.end_at.astimezone(tz).date()


def _with_location(text: str, event: Event) -> str:
    return f"{text} · {event.location}" if event.location else text


class NotificationScheduler:
    def __init__(self, calendar: CalendarService) -> None:
        self._calendar = calendar

    async def schedule(
        self,
        *,
        zone: ZoneInfo,
        summary_time: time | None,
        limit: int,
        now: datetime,
    ) -> list[ScheduledNotification]:
        """The nearest `limit` reminders and summaries that fire after `now`, soonest first."""
        window_end = now + SCHEDULE_WINDOW
        # Reach back to cover today's summary, and forward far enough to find events whose
        # reminder falls inside the window although they start after it.
        events = await self._calendar.events_overlapping(
            now - timedelta(days=2),
            window_end + timedelta(minutes=MAX_TIMED_MINUTES) + timedelta(days=1),
        )
        items = [
            item
            for event in events
            if (item := self._reminder(event, zone=zone, now=now, window_end=window_end))
        ]
        if summary_time is not None:
            items.extend(
                self._summaries(
                    events, zone=zone, summary_time=summary_time, now=now, window_end=window_end
                )
            )
        items.sort(key=lambda item: (item.fire_at, item.id))
        return items[:limit]

    @staticmethod
    def _reminder(
        event: Event, *, zone: ZoneInfo, now: datetime, window_end: datetime
    ) -> ScheduledNotification | None:
        fire_at = reminder_at(
            start_at=event.start_at,
            timezone=event.timezone,
            all_day=event.all_day,
            minutes=event.reminder_minutes_before,
        )
        if fire_at is None or not now < fire_at < window_end:
            return None
        if event.all_day:
            # All-day reminders always fire on the day before, in the event's timezone.
            body = "Tomorrow, all day"
        else:
            start = event.start_at.astimezone(zone)
            if start.date() == fire_at.astimezone(zone).date():
                body = f"Starts at {format_clock(start)}"
            else:
                body = f"Starts {format_day(start.date())} at {format_clock(start)}"
        return ScheduledNotification(
            id=f"reminder:{event.id}",
            kind="reminder",
            fire_at=fire_at,
            title=event.title,
            body=_with_location(body, event),
            event_id=event.id,
        )

    @staticmethod
    def _summaries(
        events: list[Event],
        *,
        zone: ZoneInfo,
        summary_time: time,
        now: datetime,
        window_end: datetime,
    ) -> list[ScheduledNotification]:
        items: list[ScheduledNotification] = []
        day = now.astimezone(zone).date()
        while True:
            fire_at = datetime.combine(day, summary_time, tzinfo=zone)
            if fire_at >= window_end:
                return items
            if fire_at > now:
                summary = NotificationScheduler._summary(events, day, fire_at, zone)
                if summary is not None:
                    items.append(summary)
            day += timedelta(days=1)

    @staticmethod
    def _summary(
        events: list[Event], day: date, fire_at: datetime, zone: ZoneInfo
    ) -> ScheduledNotification | None:
        day_start = datetime.combine(day, time.min, tzinfo=zone)
        day_end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
        all_day: list[Event] = []
        timed: list[Event] = []
        for event in events:
            if event.all_day:
                # An all-day event counts on each of its own dates, wherever the phone is.
                first, end = _local_dates(event)
                if first <= day < end:
                    all_day.append(event)
            elif event.start_at < day_end and event.end_at > day_start:
                timed.append(event)
        count = len(all_day) + len(timed)
        if count == 0:
            return None

        title = f"Today: {count} event" if count == 1 else f"Today: {count} events"
        if timed:
            # events_overlapping returns events earliest first.
            first_event = timed[0]
            start = first_event.start_at.astimezone(zone)
            when = (
                format_clock(start)
                if start.date() == day
                else f"{format_clock(start)} on {format_day(start.date())}"
            )
            body = _with_location(f"First: {first_event.title} at {when}", first_event)
        else:
            first_event = all_day[0]
            body = "All-day events only"
        return ScheduledNotification(
            id=f"summary:{day.isoformat()}",
            kind="summary",
            fire_at=fire_at,
            title=title,
            body=body,
            event_id=first_event.id,
        )
