"""Tests for how update requests resolve dates and times."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from laia.models.event import Event
from laia.orchestrator.pipeline import Orchestrator, _resolve_update_bounds
from laia.schemas.assistant import CommandName
from laia.schemas.events import EventCreate
from laia.services.calendar import CalendarService
from laia.services.conversation import ConversationStore
from laia.services.dates import is_bare_weekday, names_calendar_date
from tests.fakes import FakeOllama, classify, update_slots

TZ = "America/Chicago"
ZONE = ZoneInfo(TZ)


async def _add_event(session: AsyncSession, title: str, *, days_from_now: int) -> Event:
    start = datetime.now(tz=UTC).replace(microsecond=0) + timedelta(days=days_from_now)
    return await CalendarService(session).create_event(
        EventCreate(title=title, start_at=start, end_at=start + timedelta(hours=1), timezone=TZ)
    )


def _orch(session: AsyncSession, fake: FakeOllama) -> Orchestrator:
    store = ConversationStore(ttl_minutes=15)
    return Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]


def _bounds(start: datetime, end: datetime, now: datetime, **changes: str):
    fields = {
        "new_date_expression": None,
        "new_time_expression": None,
        "new_end_date_expression": None,
        "new_end_time_expression": None,
        **changes,
    }
    return _resolve_update_bounds(
        SimpleNamespace(start_at=start, end_at=end),  # type: ignore[arg-type]
        tz_name=TZ,
        all_day=False,
        duration_minutes=None,
        default_duration_minutes=60,
        now=now,
        **fields,
    )


NOW = datetime(2026, 12, 5, 19, 0, tzinfo=ZONE)
START = datetime(2026, 12, 20, 18, 0, tzinfo=ZONE)
END = datetime(2026, 12, 22, 18, 0, tzinfo=ZONE)


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("tomorrow", datetime(2026, 12, 6, 18, 0, tzinfo=ZONE)),
        ("today", datetime(2026, 12, 5, 18, 0, tzinfo=ZONE)),
        ("Friday", datetime(2026, 12, 11, 18, 0, tzinfo=ZONE)),
        ("in two days", datetime(2026, 12, 7, 18, 0, tzinfo=ZONE)),
    ],
)
def test_relative_new_dates_count_from_today(expression: str, expected: datetime) -> None:
    assert _bounds(START, END, NOW, new_date_expression=expression).start_at == expected


def test_calendar_date_stays_in_the_year_of_a_past_event() -> None:
    start = datetime(2026, 7, 17, 18, 0, tzinfo=ZONE)
    bounds = _bounds(start, start + timedelta(hours=1), NOW, new_date_expression="July 20")
    assert bounds.start_at == datetime(2026, 7, 20, 18, 0, tzinfo=ZONE)


def test_bare_weekday_for_a_new_end_counts_from_the_event() -> None:
    bounds = _bounds(START, END, NOW, new_end_date_expression="Wednesday")
    assert bounds.end_at.date() == datetime(2026, 12, 23).date()


def test_tomorrow_for_a_new_end_counts_from_today() -> None:
    start = datetime(2026, 12, 4, 18, 0, tzinfo=ZONE)
    bounds = _bounds(start, start + timedelta(hours=1), NOW, new_end_date_expression="tomorrow")
    assert bounds.end_at.date() == datetime(2026, 12, 6).date()


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("July 20", True),
        ("20 Dec", True),
        ("2026-12-06", True),
        ("12/25", True),
        ("tomorrow", False),
        ("Friday", False),
        ("next week", False),
        ("in two days", False),
    ],
)
def test_names_calendar_date(expression: str, expected: bool) -> None:
    assert names_calendar_date(expression) is expected


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("Monday", True), ("on friday", True), ("next Monday", False), ("tomorrow", False)],
)
def test_is_bare_weekday(expression: str, expected: bool) -> None:
    assert is_bare_weekday(expression) is expected


@pytest.mark.parametrize(
    "patch",
    [
        {"new_end_time_expression": "9 pm"},
        {"new_end_time_expression": "9:00 PM"},
        {"new_time_expression": "9pm", "new_end_time_expression": "9pm"},
    ],
)
async def test_same_time_in_start_and_end_moves_the_event(
    session: AsyncSession, patch: dict[str, str]
) -> None:
    event = await _add_event(session, "Gym", days_from_now=1)
    local_start = event.start_at.astimezone(ZONE)
    fake = FakeOllama(
        [
            classify(CommandName.UPDATE_EVENT),
            update_slots(query="Gym", new_time_expression="9pm"),
            update_slots(**patch),
        ]
    )
    response = await _orch(session, fake).handle(message="Move Gym to 9pm")
    assert response.action is not None
    updated = await CalendarService(session).get_event(event.id)
    start = updated.start_at.astimezone(ZONE)
    assert (start.date(), start.hour) == (local_start.date(), 21)
    assert updated.end_at - updated.start_at == timedelta(hours=1)


async def test_different_start_and_end_times_are_both_kept(session: AsyncSession) -> None:
    event = await _add_event(session, "Gym", days_from_now=1)
    fake = FakeOllama(
        [
            classify(CommandName.UPDATE_EVENT),
            update_slots(query="Gym", new_time_expression="7pm", new_end_time_expression="9pm"),
            update_slots(new_time_expression="7pm", new_end_time_expression="9pm"),
        ]
    )
    await _orch(session, fake).handle(message="Make Gym 7pm to 9pm")
    updated = await CalendarService(session).get_event(event.id)
    assert updated.end_at - updated.start_at == timedelta(hours=2)


async def test_end_before_start_gets_a_plain_message(session: AsyncSession) -> None:
    event = await _add_event(session, "Gym", days_from_now=1)
    fake = FakeOllama(
        [
            classify(CommandName.UPDATE_EVENT),
            update_slots(query="Gym", new_time_expression="9pm", new_end_time_expression="8pm"),
            update_slots(new_time_expression="9pm", new_end_time_expression="8pm"),
        ]
    )
    response = await _orch(session, fake).handle(message="Make Gym 9pm to 8pm")
    assert response.pending is not None
    assert "end_at" not in response.reply
    assert "start_at" not in response.reply
    assert (await CalendarService(session).get_event(event.id)).start_at == event.start_at
