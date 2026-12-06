"""Regression tests for lookup, rename, and follow-up bugs seen in the mobile client.

Each scenario replays a real conversation. FakeOllama returns the (often unhelpful)
structured output that produced the bug, so these assert what the code does on its own.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from laia.models.event import Event
from laia.orchestrator.pipeline import Orchestrator
from laia.schemas.assistant import CommandName
from laia.schemas.events import EventCreate
from laia.services.calendar import CalendarService
from laia.services.conversation import ConversationStore
from tests.fakes import (
    FakeOllama,
    classify,
    confirm,
    create_slots,
    delete_slots,
    get_slots,
    update_slots,
)

TZ = "America/Chicago"
OLD_TITLE = "You already know the title!"
NEW_TITLE = "Abu Dhabi Gran Prix"


@pytest.fixture
def store() -> ConversationStore:
    return ConversationStore(ttl_minutes=15)


async def _add_event(session: AsyncSession, title: str, *, days_from_now: int = 1) -> Event:
    start = datetime.now(tz=UTC) + timedelta(days=days_from_now)
    return await CalendarService(session).create_event(
        EventCreate(title=title, start_at=start, end_at=start + timedelta(hours=1), timezone=TZ)
    )


def _orch(session: AsyncSession, store: ConversationStore, *responses) -> Orchestrator:
    return Orchestrator(session, ollama=FakeOllama(list(responses)), store=store)  # type: ignore[arg-type]


# --- Lookups must not fail open -------------------------------------------------------


async def test_update_without_target_asks_and_writes_nothing(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(),
        update_slots(title="Renamed by accident"),
    )
    response = await orch.handle(message="Update it")
    assert response.action is None
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"
    assert response.pending.command == "update_event"
    assert event.title == "Dentist"


async def test_delete_without_target_asks_instead_of_listing_calendar(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Weight training")
    await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    response = await orch.handle(message="Delete it")
    assert response.action is None
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"
    assert response.pending.options is None


async def test_get_without_target_asks(session: AsyncSession, store: ConversationStore) -> None:
    await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.GET_EVENT), get_slots())
    response = await orch.handle(message="Show it")
    assert response.action is None
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"


async def test_filler_only_query_counts_as_no_target(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots(query="the event"))
    response = await orch.handle(message="Delete the event")
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"


async def test_pronoun_query_counts_as_no_target(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots(query="it"))
    response = await orch.handle(message="Delete it")
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"


async def test_unresolvable_date_does_not_widen_to_all_events(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Skating")
    orch = _orch(
        session,
        store,
        classify(CommandName.DELETE_EVENT),
        delete_slots(date_expression="zzz not a date"),
    )
    response = await orch.handle(message="Delete the zzz one")
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"


async def test_generic_event_noun_is_still_a_usable_query(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Board meeting")
    await _add_event(session, "Sales meeting")
    await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.GET_EVENT), get_slots(query="the meeting"))
    response = await orch.handle(message="Get the meeting")
    assert response.pending is not None
    assert response.pending.type == "disambiguation"
    assert len(response.pending.options or []) == 2


async def test_delete_uses_quoted_title_when_model_returns_no_query(
    session: AsyncSession, store: ConversationStore
) -> None:
    target = await _add_event(session, OLD_TITLE)
    await _add_event(session, "Weight training")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    response = await orch.handle(message="Delete the “you already know the title” event")
    assert response.pending is not None
    assert response.pending.type == "confirmation"
    assert response.pending.target_event_id == str(target.id)


async def test_get_uses_quoted_title_when_model_returns_no_query(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, OLD_TITLE)
    await _add_event(session, "Weight training")
    orch = _orch(session, store, classify(CommandName.GET_EVENT), get_slots())
    response = await orch.handle(message='Show me "you already know the title"')
    assert response.action is not None
    assert OLD_TITLE in response.reply


# --- Answering "which event?" ---------------------------------------------------------


async def test_which_event_reply_completes_original_rename(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, OLD_TITLE)
    await _add_event(session, "Skating")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(),
        update_slots(),
    )
    first = await orch.handle(message=f"Rename it to “{NEW_TITLE}”")
    assert first.pending is not None
    assert first.pending.type == "slot_clarification"

    second = await orch.handle(message=OLD_TITLE, conversation_id=first.conversation_id)
    assert second.action is not None
    assert second.action.command == "update_event"
    assert event.title == NEW_TITLE


async def test_which_event_reply_still_requires_delete_confirmation(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    first = await orch.handle(message="Delete it")
    second = await orch.handle(message="skating", conversation_id=first.conversation_id)
    assert second.action is None
    assert second.pending is not None
    assert second.pending.type == "confirmation"
    assert second.pending.target_event_id == str(event.id)


async def test_which_event_reply_accepts_a_date(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Skating", days_from_now=1)
    await _add_event(session, "Weight training", days_from_now=9)
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    first = await orch.handle(message="Delete it")
    day = event.start_at.astimezone(ZoneInfo(TZ)).date().isoformat()
    second = await orch.handle(message=day, conversation_id=first.conversation_id)
    assert second.pending is not None
    assert second.pending.type == "confirmation"
    assert second.pending.target_event_id == str(event.id)


async def test_which_event_reply_can_cancel(session: AsyncSession, store: ConversationStore) -> None:
    await _add_event(session, "Skating")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    first = await orch.handle(message="Delete it")
    second = await orch.handle(message="never mind", conversation_id=first.conversation_id)
    assert second.pending is None
    assert store.get(first.conversation_id).pending_type is None  # type: ignore[union-attr]


async def test_which_event_no_match_reprocesses_as_new_request(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Skating")
    orch = _orch(
        session,
        store,
        classify(CommandName.DELETE_EVENT),
        delete_slots(),
        classify(CommandName.NONE),
    )
    first = await orch.handle(message="Delete it")
    second = await orch.handle(message="tell me a joke", conversation_id=first.conversation_id)
    assert second.pending is None
    assert "calendar" in second.reply.lower()


# --- Disambiguation -------------------------------------------------------------------


async def test_disambiguated_update_uses_original_request_not_the_choice(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist A", days_from_now=1)
    await _add_event(session, "Dentist B", days_from_now=2)
    fake = FakeOllama(
        [
            classify(CommandName.UPDATE_EVENT),
            update_slots(query="dentist"),
            update_slots(location="123 Main St"),
        ]
    )
    orch = Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]
    message = "Set the dentist location to 123 Main St"
    first = await orch.handle(message=message)
    assert first.pending is not None
    assert first.pending.type == "disambiguation"

    second = await orch.handle(message="1", conversation_id=first.conversation_id)
    assert second.action is not None
    assert message in fake.calls[-1]["user"]
    assert "User message:\n1" not in fake.calls[-1]["user"]


async def test_numeric_choice_resolves_without_model(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist A", days_from_now=1)
    await _add_event(session, "Dentist B", days_from_now=2)
    fake = FakeOllama([classify(CommandName.GET_EVENT), get_slots(query="dentist")])
    orch = Orchestrator(session, ollama=fake, store=store)  # type: ignore[arg-type]
    first = await orch.handle(message="Show dentist")
    calls_before = len(fake.calls)
    second = await orch.handle(message="2", conversation_id=first.conversation_id)
    assert second.action is not None
    assert "Dentist B" in second.reply
    assert len(fake.calls) == calls_before


async def test_model_returning_option_number_is_accepted(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist A", days_from_now=1)
    await _add_event(session, "Dentist B", days_from_now=2)
    orch = _orch(
        session,
        store,
        classify(CommandName.GET_EVENT),
        get_slots(query="dentist"),
        confirm(selected_option_id="2"),
    )
    first = await orch.handle(message="Show dentist")
    second = await orch.handle(message="the second one", conversation_id=first.conversation_id)
    assert second.action is not None
    assert "Dentist B" in second.reply


async def test_ambiguous_label_fragment_does_not_pick_first_option(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist A", days_from_now=1)
    await _add_event(session, "Dentist B", days_from_now=2)
    orch = _orch(
        session,
        store,
        classify(CommandName.GET_EVENT),
        get_slots(query="dentist"),
        confirm(),
    )
    first = await orch.handle(message="Show dentist")
    second = await orch.handle(message="dentist", conversation_id=first.conversation_id)
    assert second.action is None
    assert second.pending is not None
    assert second.pending.type == "disambiguation"


async def test_disambiguation_can_be_cancelled(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist A", days_from_now=1)
    await _add_event(session, "Dentist B", days_from_now=2)
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots(query="dentist"))
    first = await orch.handle(message="Delete dentist")
    second = await orch.handle(message="cancel", conversation_id=first.conversation_id)
    assert second.pending is None
    assert store.get(first.conversation_id).pending_type is None  # type: ignore[union-attr]


async def test_long_match_list_prefers_upcoming_and_reports_total(
    session: AsyncSession, store: ConversationStore
) -> None:
    for days in range(-6, 0):
        await _add_event(session, f"Team sync past {abs(days)}", days_from_now=days)
    for days in range(1, 8):
        await _add_event(session, f"Team sync soon {days}", days_from_now=days)
    orch = _orch(session, store, classify(CommandName.GET_EVENT), get_slots(query="team sync"))
    response = await orch.handle(message="Show team sync")
    assert response.pending is not None
    options = response.pending.options or []
    assert len(options) == 10
    assert options[0].label.startswith("Team sync soon 1")
    assert all("soon" in opt.label for opt in options[:7])
    assert options[7].label.startswith("Team sync past 1")
    assert "13" in response.reply


# --- Update patch handling ------------------------------------------------------------


async def test_empty_patch_asks_details_then_applies_answer(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist"),
        update_slots(),
        update_slots(location="123 Main St"),
    )
    first = await orch.handle(message="Update my dentist appointment")
    assert first.action is None
    assert first.pending is not None
    assert first.pending.type == "slot_clarification"
    assert first.pending.target_event_id == str(event.id)

    second = await orch.handle(
        message="Set the location to 123 Main St", conversation_id=first.conversation_id
    )
    assert second.action is not None
    assert event.location == "123 Main St"


async def test_second_empty_patch_releases_conversation(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist"),
        update_slots(),
        update_slots(),
    )
    first = await orch.handle(message="Update my dentist appointment")
    second = await orch.handle(message="hmm", conversation_id=first.conversation_id)
    assert second.action is None
    assert second.pending is None
    assert store.get(first.conversation_id).pending_type is None  # type: ignore[union-attr]


async def test_disambiguated_empty_patch_does_not_trap_conversation(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist A", days_from_now=1)
    await _add_event(session, "Dentist B", days_from_now=2)
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist"),
        update_slots(),
        update_slots(title="Cleaning"),
    )
    first = await orch.handle(message="Update dentist")
    second = await orch.handle(message="1", conversation_id=first.conversation_id)
    assert second.pending is not None
    assert second.pending.type == "slot_clarification"
    third = await orch.handle(
        message="Change the title to Cleaning", conversation_id=first.conversation_id
    )
    assert third.action is not None
    assert "Cleaning" in third.reply


async def test_all_day_false_alone_is_not_reported_as_an_update(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist", all_day=False),
        update_slots(all_day=False),
    )
    response = await orch.handle(message="Update dentist")
    assert response.action is None
    assert "Updated" not in response.reply
    assert event.title == "Dentist"


async def test_rename_extracted_from_message_when_model_returns_nothing(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, OLD_TITLE)
    await _add_event(session, "Skating")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(all_day=False),
        update_slots(all_day=False),
    )
    response = await orch.handle(
        message=f"Change the title of you already know the title! to “{NEW_TITLE}”"
    )
    assert response.action is not None
    assert event.title == NEW_TITLE
    assert NEW_TITLE in response.reply


async def test_echoed_old_title_does_not_overwrite_new_title(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist", title="Orthodontist"),
        update_slots(title="Dentist"),
    )
    response = await orch.handle(message="Rename dentist to Orthodontist")
    assert response.action is not None
    assert event.title == "Orthodontist"


async def test_new_title_mistaken_for_query_still_finds_real_target(
    session: AsyncSession, store: ConversationStore
) -> None:
    event = await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query=NEW_TITLE, title=NEW_TITLE),
        update_slots(title=NEW_TITLE),
    )
    response = await orch.handle(message=f"Rename dentist to “{NEW_TITLE}”")
    assert response.action is not None
    assert event.title == NEW_TITLE


async def test_all_day_event_is_not_converted_by_stray_false(
    session: AsyncSession, store: ConversationStore
) -> None:
    start = datetime(2026, 8, 3, 5, tzinfo=UTC)
    event = await CalendarService(session).create_event(
        EventCreate(
            title="Move",
            start_at=start,
            end_at=start + timedelta(days=1),
            timezone=TZ,
            all_day=True,
        )
    )
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="move", all_day=False),
        update_slots(title="Big move", all_day=False),
    )
    response = await orch.handle(message="Rename move to Big move")
    assert response.action is not None
    assert event.title == "Big move"
    assert event.all_day is True


# --- Create title recovery ------------------------------------------------------------


async def test_create_recovers_unquoted_title_when_model_returns_null(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(date_expression="today", time_expression="9 am"),
    )
    response = await orch.handle(message="Add F1 Qual at 9 am today")
    assert response.action is not None
    assert response.reply.startswith("Created event: F1 Qual -")


async def test_create_recovers_quoted_title_through_time_clarification(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(
            date_expression="tomorrow",
            needs_clarification=True,
            clarification_question=f"What time should the {NEW_TITLE} start tomorrow?",
        ),
    )
    first = await orch.handle(message=f"Add “{NEW_TITLE}” tomorrow")
    assert first.pending is not None
    second = await orch.handle(message="8 am", conversation_id=first.conversation_id)
    assert second.action is not None
    assert second.reply.startswith(f"Created event: {NEW_TITLE} -")


async def test_create_skips_title_question_when_title_is_recoverable(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(
            date_expression="today",
            time_expression="9am",
            needs_clarification=True,
            clarification_question="What should I call this event?",
        ),
    )
    response = await orch.handle(message="Add F1 Qual at 9 am today")
    assert response.action is not None
    assert "F1 Qual" in response.reply


INJECT_MESSAGE = 'Add event "]]}>{{ inject }}" next Tuesday at 10am'
OTHER_TITLE_QUESTION = "What should the title of this event be?"


@pytest.mark.parametrize("model_title", [None, "]]}>{{ inject }}"])
async def test_create_skips_title_question_in_other_words(
    session: AsyncSession, store: ConversationStore, model_title: str | None
) -> None:
    # inject_003 on the real model: the title was recoverable, but this phrasing of the
    # title question wasn't recognised, so the create stopped to ask for it.
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(
            title=model_title,
            date_expression="next Tuesday",
            time_expression="10am",
            needs_clarification=True,
            clarification_question=OTHER_TITLE_QUESTION,
        ),
    )
    response = await orch.handle(message=INJECT_MESSAGE)
    assert response.action is not None, response.reply
    assert "]]}>{{ inject }}" in response.reply


async def test_create_with_title_still_asks_a_time_question(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(
            title="Gym",
            date_expression="tomorrow",
            needs_clarification=True,
            clarification_question="What time should Gym start?",
        ),
    )
    response = await orch.handle(message="Add gym tomorrow")
    assert response.action is None
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"


@pytest.mark.parametrize(
    ("date_expression", "time_expression"),
    [("tomorrow morning", "morning"), ("tomorrow", "morning"), ("tomorrow morning", None)],
)
async def test_create_takes_the_clock_time_over_a_part_of_day(
    session: AsyncSession,
    store: ConversationStore,
    date_expression: str,
    time_expression: str | None,
) -> None:
    # create_rel_008 on the real model: "tomorrow morning at 8am" was created at 9am.
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(
            title="Yoga", date_expression=date_expression, time_expression=time_expression
        ),
    )
    response = await orch.handle(message="Add yoga tomorrow morning at 8am")
    assert response.action is not None, response.reply
    assert "8:00 AM" in response.reply


async def test_create_asks_for_a_time_when_only_part_of_day_is_given(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(title="Gym", date_expression="tomorrow", time_expression="morning"),
    )
    first = await orch.handle(message="Add gym tomorrow morning")
    assert first.action is None
    assert first.pending is not None
    assert first.reply.startswith("What time in the morning?")
    second = await orch.handle(message="7am", conversation_id=first.conversation_id)
    assert second.action is not None, second.reply
    assert "7:00 AM" in second.reply


async def test_create_does_not_pick_one_end_of_a_range(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(title="Workshop", date_expression="tomorrow", time_expression="morning"),
    )
    response = await orch.handle(message="Add workshop tomorrow morning from 8am to 10am")
    assert response.action is None
    assert response.pending is not None


async def test_create_ignores_a_clock_time_inside_a_quoted_title(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(title="9am club", date_expression="tomorrow", time_expression="evening"),
    )
    response = await orch.handle(message='Add "9am club" tomorrow evening')
    assert response.action is None
    assert response.reply.startswith("What time in the evening?")


async def test_create_still_asks_when_message_has_no_title(
    session: AsyncSession, store: ConversationStore
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(date_expression="next Monday", time_expression="9am"),
    )
    response = await orch.handle(message="Create event for next Monday at 9am")
    assert response.action is None
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"
