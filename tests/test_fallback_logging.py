"""Tests that fallback helpers log when they change an outcome, and stay quiet otherwise."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from laia.orchestrator.pipeline import Orchestrator
from laia.schemas.assistant import CommandName
from laia.schemas.events import EventCreate
from laia.services.calendar import CalendarService
from laia.services.conversation import ConversationStore
from tests.fakes import (
    FakeOllama,
    classify,
    create_slots,
    delete_slots,
    search_slots,
    update_slots,
)

LOGGER = "laia.orchestrator.pipeline"
TZ = "America/Chicago"


@pytest.fixture
def store() -> ConversationStore:
    return ConversationStore(ttl_minutes=15)


@pytest.fixture(autouse=True)
def capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)


async def _add_event(session: AsyncSession, title: str, *, days_from_now: int = 1) -> None:
    start = datetime.now(tz=UTC) + timedelta(days=days_from_now)
    await CalendarService(session).create_event(
        EventCreate(title=title, start_at=start, end_at=start + timedelta(hours=1), timezone=TZ)
    )


def _orch(session: AsyncSession, store: ConversationStore, *responses) -> Orchestrator:
    return Orchestrator(session, ollama=FakeOllama(list(responses)), store=store)  # type: ignore[arg-type]


def _fallbacks(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("fallback ")
    ]


async def test_recover_title_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(date_expression="tomorrow", time_expression="9am"),
    )
    await orch.handle(message="Add F1 Qual tomorrow at 9am")
    assert _fallbacks(caplog) == ["fallback helper=recover_title use=create_title"]


async def test_clean_title_is_logged_on_create(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(title='"Dentist"', date_expression="tomorrow", time_expression="9am"),
    )
    await orch.handle(message="Add dentist tomorrow at 9am")
    assert _fallbacks(caplog) == ["fallback helper=clean_title use=create_title"]


async def test_clean_title_is_logged_on_update(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist", title='"Checkup"'),
        update_slots(),
    )
    await orch.handle(message="Update the dentist event name")
    assert _fallbacks(caplog) == ["fallback helper=clean_title use=update_title"]


async def test_parse_rename_title_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist"),
        update_slots(),
    )
    await orch.handle(message="Rename dentist to Checkup")
    assert _fallbacks(caplog) == ["fallback helper=parse_rename use=update_title"]


async def test_parse_rename_target_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.UPDATE_EVENT),
        update_slots(title="Checkup"),
        update_slots(title="Checkup"),
    )
    await orch.handle(message="Rename dentist to Checkup")
    assert _fallbacks(caplog) == ["fallback helper=parse_rename use=update_target"]


async def test_quoted_phrases_lookup_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Team lunch")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    await orch.handle(message="Delete the “Team lunch” event")
    assert _fallbacks(caplog) == ["fallback helper=quoted_phrases use=lookup_query"]


async def test_quoted_phrases_which_event_reply_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Team lunch")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots())
    first = await orch.handle(message="Delete something")
    caplog.clear()
    await orch.handle(message="“Team lunch”", conversation_id=first.conversation_id)
    assert _fallbacks(caplog) == ["fallback helper=quoted_phrases use=which_event_reply"]


async def test_is_reference_only_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Team lunch")
    orch = _orch(session, store, classify(CommandName.DELETE_EVENT), delete_slots(query="that event"))
    await orch.handle(message="Delete something")
    assert _fallbacks(caplog) == ["fallback helper=is_reference_only use=discard_query"]


async def test_points_at_something_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Team lunch")
    orch = _orch(
        session,
        store,
        classify(CommandName.SEARCH_EVENTS),
        search_slots(query="lunch"),
        classify(CommandName.DELETE_EVENT),
        delete_slots(),
    )
    first = await orch.handle(message="Find lunch")
    await orch.handle(message="Delete it", conversation_id=first.conversation_id)
    assert _fallbacks(caplog) == ["fallback helper=points_at_something use=recent_events"]


async def test_ordinal_reference_is_logged(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Team lunch A", days_from_now=1)
    await _add_event(session, "Team lunch B", days_from_now=2)
    orch = _orch(
        session,
        store,
        classify(CommandName.SEARCH_EVENTS),
        search_slots(query="lunch"),
        classify(CommandName.DELETE_EVENT),
        delete_slots(),
    )
    first = await orch.handle(message="Find lunch")
    await orch.handle(message="Delete the second one", conversation_id=first.conversation_id)
    assert _fallbacks(caplog) == ["fallback helper=ordinal_reference use=recent_events"]


async def test_nothing_logged_when_model_output_is_complete(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    await _add_event(session, "Dentist")
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(title="F1 Qual", date_expression="tomorrow", time_expression="9am"),
        classify(CommandName.UPDATE_EVENT),
        update_slots(query="dentist", title="Checkup"),
        update_slots(title="Checkup"),
        classify(CommandName.DELETE_EVENT),
        delete_slots(query="checkup"),
    )
    first = await orch.handle(message="Add F1 Qual tomorrow at 9am")
    cid = first.conversation_id
    await orch.handle(message='Rename dentist to "Checkup"', conversation_id=cid)
    await orch.handle(message="Delete checkup", conversation_id=cid)
    assert _fallbacks(caplog) == []


async def test_logs_do_not_include_user_text(
    session: AsyncSession, store: ConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    orch = _orch(
        session,
        store,
        classify(CommandName.CREATE_EVENT),
        create_slots(date_expression="tomorrow", time_expression="9am"),
    )
    await orch.handle(message="Add Secret Surgery tomorrow at 9am")
    assert all("Secret Surgery" not in line for line in _fallbacks(caplog))


async def test_blank_quotes_in_rename_do_not_crash_the_turn(
    session: AsyncSession, store: ConversationStore
) -> None:
    await _add_event(session, "Dentist")
    orch = _orch(session, store, classify(CommandName.UPDATE_EVENT), update_slots())
    response = await orch.handle(message='Rename " " to Cleaning')
    assert "went wrong" not in response.reply
    assert response.pending is not None
    assert response.pending.type == "slot_clarification"
