"""Reminder rules (laia.services.reminders) and reminder settings through the events API."""

from __future__ import annotations

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient

from laia.services.reminders import (
    ReminderError,
    all_day_minutes_for_clock,
    describe_reminder,
    reminder_at,
    validate_reminder,
)

CHICAGO = ZoneInfo("America/Chicago")


def test_timed_reminder_counts_back_in_real_time() -> None:
    start = datetime(2026, 7, 14, 14, 0, tzinfo=CHICAGO)
    fire = reminder_at(start_at=start, timezone="America/Chicago", all_day=False, minutes=30)
    assert fire == datetime(2026, 7, 14, 13, 30, tzinfo=CHICAGO)


def test_reminder_off_never_fires() -> None:
    start = datetime(2026, 7, 14, 14, 0, tzinfo=CHICAGO)
    assert reminder_at(start_at=start, timezone="America/Chicago", all_day=False, minutes=None) is None


def test_all_day_reminder_is_noon_the_day_before() -> None:
    start = datetime(2026, 7, 14, tzinfo=CHICAGO)
    fire = reminder_at(start_at=start, timezone="America/Chicago", all_day=True, minutes=720)
    assert fire == datetime(2026, 7, 13, 12, 0, tzinfo=CHICAGO)


def test_all_day_reminder_keeps_clock_time_across_dst() -> None:
    # Clocks go forward on March 8 2026, so 720 real minutes before midnight on March 9
    # would be 11:00 AM on March 8. The reminder stays at noon.
    start = datetime(2026, 3, 9, tzinfo=CHICAGO)
    fire = reminder_at(start_at=start, timezone="America/Chicago", all_day=True, minutes=720)
    assert fire is not None
    local = fire.astimezone(CHICAGO)
    assert (local.date().isoformat(), local.hour, local.minute) == ("2026-03-08", 12, 0)


def test_all_day_reminder_uses_the_event_timezone() -> None:
    # Stored as UTC; the day before is worked out in Tokyo.
    start = datetime(2026, 7, 13, 15, 0, tzinfo=UTC)  # July 14 00:00 in Tokyo
    fire = reminder_at(start_at=start, timezone="Asia/Tokyo", all_day=True, minutes=360)
    assert fire == datetime(2026, 7, 13, 18, 0, tzinfo=ZoneInfo("Asia/Tokyo"))


@pytest.mark.parametrize(
    ("clock", "minutes"),
    [(time(12, 0), 720), (time(18, 0), 360), (time(0, 0), 1440), (time(23, 59), 1)],
)
def test_all_day_minutes_for_clock(clock: time, minutes: int) -> None:
    assert all_day_minutes_for_clock(clock) == minutes


@pytest.mark.parametrize(
    ("minutes", "all_day", "text"),
    [
        (None, False, "off"),
        (0, False, "at the start"),
        (30, False, "30 minutes before"),
        (60, False, "1 hour before"),
        (90, False, "1 hour 30 minutes before"),
        (1440, False, "1 day before"),
        (2880, False, "2 days before"),
        (720, True, "12:00 PM the day before"),
        (360, True, "6:00 PM the day before"),
        (1440, True, "12:00 AM the day before"),
    ],
)
def test_describe_reminder(minutes: int | None, all_day: bool, text: str) -> None:
    assert describe_reminder(minutes, all_day=all_day) == text


@pytest.mark.parametrize(("minutes", "all_day"), [(0, True), (1441, True), (40321, False), (-1, False)])
def test_validate_reminder_rejects_out_of_range(minutes: int, all_day: bool) -> None:
    with pytest.raises(ReminderError):
        validate_reminder(minutes, all_day=all_day)


def _timed(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "title": "Dentist appointment",
        "start_at": "2026-07-14T14:00:00-05:00",
        "end_at": "2026-07-14T15:00:00-05:00",
        "timezone": "America/Chicago",
    }
    data.update(overrides)
    return data


def _all_day(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "title": "Mom's birthday",
        "start_at": "2026-08-01T00:00:00-05:00",
        "end_at": "2026-08-02T00:00:00-05:00",
        "timezone": "America/Chicago",
        "all_day": True,
    }
    data.update(overrides)
    return data


@pytest.mark.asyncio
async def test_create_applies_default_reminders(client: AsyncClient, api_headers: dict) -> None:
    timed = (await client.post("/api/events", json=_timed(), headers=api_headers)).json()
    assert timed["reminder_minutes_before"] == 30
    assert timed["reminder_at"] == "2026-07-14T18:30:00Z"

    all_day = (await client.post("/api/events", json=_all_day(), headers=api_headers)).json()
    assert all_day["reminder_minutes_before"] == 720
    assert datetime.fromisoformat(all_day["reminder_at"]) == datetime(
        2026, 7, 31, 12, 0, tzinfo=CHICAGO
    )


@pytest.mark.asyncio
async def test_create_with_null_turns_reminder_off(client: AsyncClient, api_headers: dict) -> None:
    body = (
        await client.post(
            "/api/events", json=_timed(reminder_minutes_before=None), headers=api_headers
        )
    ).json()
    assert body["reminder_minutes_before"] is None
    assert body["reminder_at"] is None


@pytest.mark.asyncio
async def test_create_with_custom_reminder(client: AsyncClient, api_headers: dict) -> None:
    body = (
        await client.post(
            "/api/events", json=_timed(reminder_minutes_before=120), headers=api_headers
        )
    ).json()
    assert body["reminder_minutes_before"] == 120


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [_all_day(reminder_minutes_before=0), _all_day(reminder_minutes_before=2880), _timed(reminder_minutes_before=40321)],
)
async def test_create_rejects_reminder_out_of_range(
    client: AsyncClient, api_headers: dict, payload: dict[str, object]
) -> None:
    response = await client.post("/api/events", json=payload, headers=api_headers)
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_patch_changes_and_clears_reminder(client: AsyncClient, api_headers: dict) -> None:
    event_id = (await client.post("/api/events", json=_timed(), headers=api_headers)).json()["id"]

    changed = await client.patch(
        f"/api/events/{event_id}", json={"reminder_minutes_before": 60}, headers=api_headers
    )
    assert changed.json()["reminder_minutes_before"] == 60

    untouched = await client.patch(
        f"/api/events/{event_id}", json={"title": "Orthodontist"}, headers=api_headers
    )
    assert untouched.json()["reminder_minutes_before"] == 60

    cleared = await client.patch(
        f"/api/events/{event_id}", json={"reminder_minutes_before": None}, headers=api_headers
    )
    assert cleared.json()["reminder_minutes_before"] is None


@pytest.mark.asyncio
async def test_switching_to_all_day_resets_reminder(client: AsyncClient, api_headers: dict) -> None:
    event_id = (
        await client.post("/api/events", json=_timed(reminder_minutes_before=45), headers=api_headers)
    ).json()["id"]
    body = (
        await client.patch(f"/api/events/{event_id}", json={"all_day": True}, headers=api_headers)
    ).json()
    assert body["all_day"] is True
    assert body["reminder_minutes_before"] == 720


@pytest.mark.asyncio
async def test_switching_to_timed_resets_reminder(client: AsyncClient, api_headers: dict) -> None:
    event_id = (await client.post("/api/events", json=_all_day(), headers=api_headers)).json()["id"]
    body = (
        await client.patch(
            f"/api/events/{event_id}",
            json={
                "all_day": False,
                "start_at": "2026-08-01T10:00:00-05:00",
                "end_at": "2026-08-01T11:00:00-05:00",
            },
            headers=api_headers,
        )
    ).json()
    assert body["reminder_minutes_before"] == 30


@pytest.mark.asyncio
async def test_switching_type_keeps_reminder_off(client: AsyncClient, api_headers: dict) -> None:
    event_id = (
        await client.post(
            "/api/events", json=_timed(reminder_minutes_before=None), headers=api_headers
        )
    ).json()["id"]
    body = (
        await client.patch(f"/api/events/{event_id}", json={"all_day": True}, headers=api_headers)
    ).json()
    assert body["reminder_minutes_before"] is None


@pytest.mark.asyncio
async def test_switching_type_with_explicit_reminder_uses_it(
    client: AsyncClient, api_headers: dict
) -> None:
    event_id = (await client.post("/api/events", json=_timed(), headers=api_headers)).json()["id"]
    body = (
        await client.patch(
            f"/api/events/{event_id}",
            json={"all_day": True, "reminder_minutes_before": 360},
            headers=api_headers,
        )
    ).json()
    assert body["reminder_minutes_before"] == 360


@pytest.mark.asyncio
async def test_patch_rejects_reminder_that_does_not_fit(
    client: AsyncClient, api_headers: dict
) -> None:
    event_id = (await client.post("/api/events", json=_all_day(), headers=api_headers)).json()["id"]
    response = await client.patch(
        f"/api/events/{event_id}", json={"reminder_minutes_before": 2880}, headers=api_headers
    )
    assert response.status_code == 422
    still = (await client.get(f"/api/events/{event_id}", headers=api_headers)).json()
    assert still["reminder_minutes_before"] == 720
