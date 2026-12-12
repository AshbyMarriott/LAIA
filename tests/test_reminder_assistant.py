"""Setting reminders through the calendar assistant."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from laia.models.event import Event
from laia.orchestrator.pipeline import Orchestrator
from laia.schemas.assistant import CommandName
from laia.schemas.events import EventCreate
from laia.services.calendar import CalendarService
from laia.services.conversation import ConversationStore
from tests.fakes import FakeOllama, classify, create_slots, get_slots, update_slots

CHICAGO = ZoneInfo("America/Chicago")


@pytest.fixture
def store() -> ConversationStore:
    return ConversationStore(ttl_minutes=15)


async def _created(session: AsyncSession, event_id: str) -> Event:
    return await CalendarService(session).get_event(uuid.UUID(event_id))


async def _seed_dentist(session: AsyncSession, **extra: object) -> Event:
    event = await CalendarService(session).create_event(
        EventCreate.model_validate(
            {
                "title": "Dentist",
                "start_at": datetime(2027, 3, 10, 14, 0, tzinfo=CHICAGO),
                "end_at": datetime(2027, 3, 10, 15, 0, tzinfo=CHICAGO),
                "timezone": "America/Chicago",
                **extra,
            }
        )
    )
    await session.commit()
    return event


async def _seed_birthday(session: AsyncSession) -> Event:
    event = await CalendarService(session).create_event(
        EventCreate(
            title="Mom's birthday",
            start_at=datetime(2027, 8, 1, tzinfo=CHICAGO),
            end_at=datetime(2027, 8, 2, tzinfo=CHICAGO),
            timezone="America/Chicago",
            all_day=True,
        )
    )
    await session.commit()
    return event


async def _create(
    session: AsyncSession, store: ConversationStore, message: str, **slots: object
) -> tuple[str, Event | None]:
    fake = FakeOllama([classify(CommandName.CREATE_EVENT), create_slots(**slots)])
    orch = Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]
    response = await orch.handle(message=message)
    if response.action is None:
        return response.reply, None
    return response.reply, await _created(session, response.action.result["id"])


TIMED = {"title": "Dentist", "date_expression": "March 10 2027", "time_expression": "2pm"}
ALL_DAY = {"title": "Mom's birthday", "date_expression": "August 1 2027", "all_day": True}


@pytest.mark.asyncio
async def test_create_shows_default_reminder(session: AsyncSession, store: ConversationStore) -> None:
    reply, event = await _create(session, store, "Add dentist March 10 2027 at 2pm", **TIMED)
    assert event is not None and event.reminder_minutes_before == 30
    assert "with a reminder 30 minutes before." in reply


@pytest.mark.asyncio
async def test_create_with_custom_reminder(session: AsyncSession, store: ConversationStore) -> None:
    reply, event = await _create(
        session, store, "Add dentist ... remind me an hour before", **TIMED, reminder_minutes_before=60
    )
    assert event is not None and event.reminder_minutes_before == 60
    assert "with a reminder 1 hour before." in reply


@pytest.mark.asyncio
async def test_create_with_no_reminder(session: AsyncSession, store: ConversationStore) -> None:
    reply, event = await _create(session, store, "... no reminder", **TIMED, reminder_off=True)
    assert event is not None and event.reminder_minutes_before is None
    assert "with no reminder." in reply


@pytest.mark.asyncio
async def test_create_with_clock_time_reminder(session: AsyncSession, store: ConversationStore) -> None:
    reply, event = await _create(
        session, store, "... remind me at 1:15pm", **TIMED, reminder_time_expression="1:15pm"
    )
    assert event is not None and event.reminder_minutes_before == 45


@pytest.mark.asyncio
async def test_create_all_day_with_day_before_time(
    session: AsyncSession, store: ConversationStore
) -> None:
    reply, event = await _create(
        session, store, "... remind me at 6pm the day before", **ALL_DAY,
        reminder_time_expression="6pm the day before",
    )
    assert event is not None and event.reminder_minutes_before == 360
    assert "with a reminder 6:00 PM the day before." in reply


@pytest.mark.asyncio
async def test_create_all_day_a_day_before_keeps_default(
    session: AsyncSession, store: ConversationStore
) -> None:
    _, event = await _create(
        session, store, "... remind me a day before", **ALL_DAY, reminder_minutes_before=1440
    )
    assert event is not None and event.reminder_minutes_before == 720


@pytest.mark.asyncio
async def test_create_all_day_with_unfit_reminder_still_creates(
    session: AsyncSession, store: ConversationStore
) -> None:
    reply, event = await _create(
        session, store, "... remind me 2 hours before", **ALL_DAY, reminder_minutes_before=120
    )
    assert event is not None and event.reminder_minutes_before == 720
    assert "with a reminder 12:00 PM the day before." in reply
    assert "couldn't set the reminder" in reply
    assert "day before" in reply


@pytest.mark.asyncio
async def test_create_reminder_survives_a_time_clarification(
    session: AsyncSession, store: ConversationStore
) -> None:
    fake = FakeOllama(
        [
            classify(CommandName.CREATE_EVENT),
            create_slots(
                title="Dentist",
                date_expression="March 10 2027",
                needs_clarification=True,
                clarification_question="What time should the dentist appointment start?",
                reminder_minutes_before=60,
            ),
        ]
    )
    orch = Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]
    first = await orch.handle(message="Add dentist March 10 2027, remind me an hour before")
    assert first.pending is not None
    second = await orch.handle(message="2pm", conversation_id=first.conversation_id)
    assert second.action is not None
    event = await _created(session, second.action.result["id"])
    assert event.reminder_minutes_before == 60


async def _update(
    session: AsyncSession, store: ConversationStore, message: str, **slots: object
) -> tuple[str, FakeOllama]:
    fake = FakeOllama(
        [
            classify(CommandName.UPDATE_EVENT),
            update_slots(query="dentist" if "Dentist" in message else "birthday", **slots),
            update_slots(**slots),
        ]
    )
    orch = Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]
    response = await orch.handle(message=message)
    return response.reply, fake


@pytest.mark.asyncio
async def test_update_only_the_reminder(session: AsyncSession, store: ConversationStore) -> None:
    event = await _seed_dentist(session)
    reply, _ = await _update(
        session, store, "Remind me 2 hours before my Dentist appointment", reminder_minutes_before=120
    )
    await session.refresh(event)
    assert event.reminder_minutes_before == 120
    assert event.start_at == datetime(2027, 3, 10, 14, 0, tzinfo=CHICAGO)
    assert "with a reminder 2 hours before." in reply


@pytest.mark.asyncio
async def test_update_turns_reminder_off(session: AsyncSession, store: ConversationStore) -> None:
    event = await _seed_dentist(session)
    reply, _ = await _update(
        session, store, "Turn off the reminder for my Dentist appointment", reminder_off=True
    )
    await session.refresh(event)
    assert event.reminder_minutes_before is None
    assert "with no reminder." in reply


@pytest.mark.asyncio
async def test_update_reminder_by_clock_time(session: AsyncSession, store: ConversationStore) -> None:
    event = await _seed_dentist(session)
    await _update(
        session, store, "Remind me at 1pm for my Dentist appointment", reminder_time_expression="1pm"
    )
    await session.refresh(event)
    assert event.reminder_minutes_before == 60


@pytest.mark.asyncio
async def test_update_all_day_reminder_the_night_before(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _seed_birthday(session)
    reply, _ = await _update(
        session,
        store,
        "Remind me at 8pm the night before Mom's birthday",
        reminder_time_expression="8pm the night before",
    )
    await session.refresh(event)
    assert event.reminder_minutes_before == 240
    assert "with a reminder 8:00 PM the day before." in reply


@pytest.mark.asyncio
async def test_update_reminder_after_the_start_changes_nothing(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _seed_dentist(session)
    reply, _ = await _update(
        session, store, "Remind me at 3pm for my Dentist appointment", reminder_time_expression="3pm"
    )
    await session.refresh(event)
    assert event.reminder_minutes_before == 30
    assert "didn't change the reminder" in reply
    assert "after the event starts" in reply


@pytest.mark.asyncio
async def test_update_all_day_with_unfit_reminder_changes_nothing(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _seed_birthday(session)
    reply, _ = await _update(
        session, store, "Remind me 2 hours before Mom's birthday", reminder_minutes_before=120
    )
    await session.refresh(event)
    assert event.reminder_minutes_before == 720
    assert "didn't change the reminder" in reply


@pytest.mark.asyncio
async def test_update_reminder_already_set(session: AsyncSession, store: ConversationStore) -> None:
    await _seed_dentist(session)
    reply, _ = await _update(
        session, store, "Remind me 30 minutes before my Dentist appointment", reminder_minutes_before=30
    )
    assert "already 30 minutes before" in reply


@pytest.mark.asyncio
async def test_move_and_change_reminder_together(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _seed_dentist(session)
    reply, _ = await _update(
        session,
        store,
        "Move my Dentist appointment to 4pm and remind me 15 minutes before",
        new_time_expression="4pm",
        reminder_minutes_before=15,
    )
    await session.refresh(event)
    assert event.start_at == datetime(2027, 3, 10, 16, 0, tzinfo=CHICAGO)
    assert event.reminder_minutes_before == 15
    assert "with a reminder 15 minutes before." in reply


@pytest.mark.asyncio
async def test_other_changes_leave_reminder_out_of_the_reply(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _seed_dentist(session)
    reply, _ = await _update(session, store, "Move my Dentist appointment to 4pm", new_time_expression="4pm")
    assert "reminder" not in reply


@pytest.mark.asyncio
async def test_patch_prompt_shows_reminder_in_words(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _seed_dentist(session, reminder_minutes_before=90)
    _, fake = await _update(
        session, store, "Remind me 2 hours before my Dentist appointment", reminder_minutes_before=120
    )
    patch_call = fake.calls[-1]
    context = json.loads(patch_call["user"].split("Context JSON:\n", 1)[1])
    assert context["current_event"]["reminder"] == "1 hour 30 minutes before"
    assert "reminder_minutes_before" not in context["current_event"]
    assert "reminder_at" not in context["current_event"]


@pytest.mark.asyncio
async def test_event_details_show_reminder(session: AsyncSession, store: ConversationStore) -> None:
    await _seed_birthday(session)
    fake = FakeOllama([classify(CommandName.GET_EVENT), get_slots(query="birthday")])
    orch = Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]
    response = await orch.handle(message="Show Mom's birthday")
    assert "Reminder: 12:00 PM the day before" in response.reply
