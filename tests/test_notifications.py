"""Notification schedule: reminders and morning summaries for the phone."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from laia.notifications.schemas import ScheduledNotification
from laia.notifications.service import NotificationScheduler
from laia.schemas.events import EventCreate
from laia.services.calendar import CalendarService

CHICAGO = ZoneInfo("America/Chicago")
NEW_YORK = ZoneInfo("America/New_York")
# Saturday December 12 2026, 7:00 AM in Chicago.
NOW = datetime(2026, 12, 12, 7, 0, tzinfo=CHICAGO)
EIGHT = time(8, 0)


async def _timed(
    calendar: CalendarService,
    title: str,
    start: datetime,
    minutes: int = 60,
    **extra: object,
):
    return await calendar.create_event(
        EventCreate.model_validate(
            {
                "title": title,
                "start_at": start,
                "end_at": start + timedelta(minutes=minutes),
                "timezone": "America/Chicago",
                **extra,
            }
        )
    )


async def _all_day(calendar: CalendarService, title: str, first: datetime, days: int = 1, **extra: object):
    return await calendar.create_event(
        EventCreate.model_validate(
            {
                "title": title,
                "start_at": first,
                "end_at": first + timedelta(days=days),
                "timezone": "America/Chicago",
                "all_day": True,
                **extra,
            }
        )
    )


async def _schedule(
    session: AsyncSession,
    *,
    zone: ZoneInfo = CHICAGO,
    summary_time: time | None = EIGHT,
    limit: int = 60,
    now: datetime = NOW,
) -> list[ScheduledNotification]:
    scheduler = NotificationScheduler(CalendarService(session))
    return await scheduler.schedule(zone=zone, summary_time=summary_time, limit=limit, now=now)


def _ids(items: list[ScheduledNotification]) -> list[str]:
    return [item.id for item in items]


@pytest.mark.asyncio
async def test_reminder_text_and_tap_target(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    event = await _timed(
        calendar, "Dentist", datetime(2026, 12, 14, 14, 0, tzinfo=CHICAGO), location="123 Main St"
    )

    items = await _schedule(session, summary_time=None)

    assert len(items) == 1
    item = items[0]
    assert item.id == f"reminder:{event.id}"
    assert item.kind == "reminder"
    assert item.fire_at == datetime(2026, 12, 14, 13, 30, tzinfo=CHICAGO)
    assert item.title == "Dentist"
    assert item.body == "Starts at 2:00 PM · 123 Main St"
    assert item.event_id == event.id


@pytest.mark.asyncio
async def test_reminder_a_day_ahead_names_the_day(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _timed(
        calendar, "Flight", datetime(2026, 12, 15, 9, 0, tzinfo=CHICAGO), reminder_minutes_before=1440
    )
    items = await _schedule(session, summary_time=None)
    assert items[0].body == "Starts December 15 at 9:00 AM"


@pytest.mark.asyncio
async def test_reminder_times_use_the_phone_timezone(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _timed(calendar, "Call", datetime(2026, 12, 14, 14, 0, tzinfo=CHICAGO))
    items = await _schedule(session, zone=NEW_YORK, summary_time=None)
    assert items[0].body == "Starts at 3:00 PM"


@pytest.mark.asyncio
async def test_all_day_reminder(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _all_day(calendar, "Mom's birthday", datetime(2026, 12, 20, tzinfo=CHICAGO))
    items = await _schedule(session, summary_time=None)
    assert items[0].fire_at == datetime(2026, 12, 19, 12, 0, tzinfo=CHICAGO)
    assert items[0].body == "Tomorrow, all day"


@pytest.mark.asyncio
async def test_skips_past_and_disabled_reminders(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    # Reminder at 6:50 AM has already fired; the event itself is still ahead.
    await _timed(calendar, "Standup", datetime(2026, 12, 12, 7, 20, tzinfo=CHICAGO))
    await _timed(
        calendar,
        "Quiet",
        datetime(2026, 12, 14, 9, 0, tzinfo=CHICAGO),
        reminder_minutes_before=None,
    )
    assert await _schedule(session, summary_time=None) == []


@pytest.mark.asyncio
async def test_reminder_beyond_the_window_waits_for_a_later_sync(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _timed(calendar, "Far off", datetime(2027, 2, 1, 9, 0, tzinfo=CHICAGO))
    assert await _schedule(session, summary_time=None) == []


@pytest.mark.asyncio
async def test_early_reminder_for_an_event_after_the_window(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    # Starts 40 days out, but its 4-week reminder falls 12 days out.
    await _timed(
        calendar,
        "Passport renewal",
        datetime(2027, 1, 21, 9, 0, tzinfo=CHICAGO),
        reminder_minutes_before=40320,
    )
    items = await _schedule(session, summary_time=None)
    assert [item.title for item in items] == ["Passport renewal"]


@pytest.mark.asyncio
async def test_summary_counts_the_day_and_names_the_first_timed_event(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    lunch = await _timed(
        calendar, "Lunch", datetime(2026, 12, 14, 12, 0, tzinfo=CHICAGO), location="Cafe"
    )
    await _timed(calendar, "Gym", datetime(2026, 12, 14, 18, 0, tzinfo=CHICAGO))
    await _all_day(calendar, "Holiday", datetime(2026, 12, 14, tzinfo=CHICAGO))

    items = [item for item in await _schedule(session) if item.kind == "summary"]

    assert _ids(items) == ["summary:2026-12-14"]
    summary = items[0]
    assert summary.fire_at == datetime(2026, 12, 14, 8, 0, tzinfo=CHICAGO)
    assert summary.title == "Today: 3 events"
    assert summary.body == "First: Lunch at 12:00 PM · Cafe"
    assert summary.event_id == lunch.id


@pytest.mark.asyncio
async def test_multi_day_all_day_event_counts_on_every_day(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    trip = await _all_day(calendar, "Trip", datetime(2026, 12, 14, tzinfo=CHICAGO), days=3)

    items = [item for item in await _schedule(session) if item.kind == "summary"]

    assert _ids(items) == ["summary:2026-12-14", "summary:2026-12-15", "summary:2026-12-16"]
    assert {item.title for item in items} == {"Today: 1 event"}
    assert {item.body for item in items} == {"All-day events only"}
    assert {item.event_id for item in items} == {trip.id}


@pytest.mark.asyncio
async def test_all_day_event_keeps_its_date_in_another_timezone(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _all_day(calendar, "Holiday", datetime(2026, 12, 14, tzinfo=CHICAGO))
    tokyo = ZoneInfo("Asia/Tokyo")
    items = [
        item
        for item in await _schedule(session, zone=tokyo, now=NOW.astimezone(tokyo))
        if item.kind == "summary"
    ]
    assert _ids(items) == ["summary:2026-12-14"]


@pytest.mark.asyncio
async def test_todays_summary_only_if_its_time_is_still_ahead(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _timed(calendar, "Brunch", datetime(2026, 12, 12, 11, 0, tzinfo=CHICAGO))

    at_seven = await _schedule(session)
    at_nine = await _schedule(session, now=NOW.replace(hour=9))

    assert "summary:2026-12-12" in _ids(at_seven)
    assert "summary:2026-12-12" not in _ids(at_nine)


@pytest.mark.asyncio
async def test_no_summary_on_empty_days_or_when_off(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _timed(calendar, "Lunch", datetime(2026, 12, 14, 12, 0, tzinfo=CHICAGO))

    assert [i.id for i in await _schedule(session) if i.kind == "summary"] == [
        "summary:2026-12-14"
    ]
    assert [i for i in await _schedule(session, summary_time=None) if i.kind == "summary"] == []


@pytest.mark.asyncio
async def test_event_carried_over_from_the_day_before(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    await _timed(
        calendar,
        "Night shift",
        datetime(2026, 12, 13, 22, 0, tzinfo=CHICAGO),
        minutes=600,
        reminder_minutes_before=None,
    )
    items = await _schedule(session)
    summary = next(item for item in items if item.id == "summary:2026-12-14")
    assert summary.body == "First: Night shift at 10:00 PM on December 13"


@pytest.mark.asyncio
async def test_items_are_soonest_first_and_capped(session: AsyncSession) -> None:
    calendar = CalendarService(session)
    for day in range(13, 23):
        await _timed(calendar, f"Event {day}", datetime(2026, 12, day, 10, 0, tzinfo=CHICAGO))

    items = await _schedule(session, limit=5)

    assert len(items) == 5
    assert [item.fire_at for item in items] == sorted(item.fire_at for item in items)
    assert _ids(items)[:2] == ["summary:2026-12-13", f"reminder:{items[1].event_id}"]
    assert items[1].title == "Event 13"


@pytest.mark.asyncio
async def test_schedule_endpoint(client: AsyncClient, api_headers: dict) -> None:
    day = datetime.now(tz=CHICAGO).date() + timedelta(days=2)
    start = datetime.combine(day, time(10, 0), tzinfo=CHICAGO)
    await client.post(
        "/api/events",
        json={
            "title": "Dentist",
            "start_at": start.isoformat(),
            "end_at": (start + timedelta(hours=1)).isoformat(),
            "timezone": "America/Chicago",
        },
        headers=api_headers,
    )

    response = await client.get(
        "/api/notifications/schedule",
        params={"tz": "America/Chicago", "summary_time": "08:00"},
        headers=api_headers,
    )

    assert response.status_code == 200
    body = response.json()
    kinds = sorted(item["kind"] for item in body["items"])
    assert kinds == ["reminder", "summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "params",
    [{"tz": "Mars/Base"}, {"tz": "America/Chicago", "limit": 65}, {"tz": "UTC", "summary_time": "8am"}],
)
async def test_schedule_endpoint_rejects_bad_input(
    client: AsyncClient, api_headers: dict, params: dict[str, object]
) -> None:
    response = await client.get("/api/notifications/schedule", params=params, headers=api_headers)
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_schedule_endpoint_requires_api_key(client: AsyncClient) -> None:
    response = await client.get("/api/notifications/schedule", params={"tz": "UTC"})
    assert response.status_code == 401
