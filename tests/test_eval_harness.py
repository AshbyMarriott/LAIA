"""Regression tests for the eval harness grader and seed fixtures."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from evals.harness.run import (
    ROOT,
    _check_writes,
    _expected_start_matches,
    _Grader,
    _require_disposable_database,
    _seed,
    _standard_seed_events,
    _TurnRecorder,
    _validate_utterances,
)
from laia.schemas.assistant import ActionResult, ChatResponse, PendingState
from laia.schemas.events import EventCreate
from laia.services.calendar import CalendarService

TZ = ZoneInfo("America/Chicago")

def _response(
    *,
    action: ActionResult | None = None,
    pending: PendingState | None = None,
    reply: str = "ok",
) -> ChatResponse:
    return ChatResponse(conversation_id="conv_test", reply=reply, action=action, pending=pending)


def _now() -> datetime:
    return datetime.now(tz=TZ)


async def _make_event(session, *, title="Dentist", start=None, minutes=60, all_day=False):
    cal = CalendarService(session)
    start = start or (_now() + timedelta(days=1)).replace(hour=14, minute=0, second=0, microsecond=0)
    event = await cal.create_event(
        EventCreate(
            title=title,
            start_at=start,
            end_at=start + timedelta(minutes=minutes),
            timezone=str(TZ),
            all_day=all_day,
        )
    )
    await session.flush()
    return event


# ---------------------------------------------------------------- grading


async def test_pending_clarification_fails_expect_action(session) -> None:
    """A create eval answered only with a slot question must not pass."""
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
    }
    response = _response(
        pending=PendingState(type="slot_clarification", command="create_event"),
        reply="What should I call this event?",
    )
    ok, notes, wrong = await grader.grade(utterance, response)
    assert not ok
    assert "pending" in notes
    assert not wrong


async def test_create_action_with_matching_event_passes(session) -> None:
    event = await _make_event(session, title="Dentist appointment")
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
        "expected_title_contains": "dentist",
        "expected_start": {"days_from_today": 1, "time": "14:00"},
    }
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, wrong = await grader.grade(utterance, response)
    assert ok, notes


async def test_wrong_title_fails(session) -> None:
    event = await _make_event(session, title="Gym")
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
        "expected_title_contains": "dentist",
    }
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, wrong = await grader.grade(utterance, response)
    assert not ok
    assert "title" in notes
    assert wrong, "a create that wrote the wrong title is a silent wrong write"


async def test_create_at_the_wrong_time_is_a_silent_wrong_write(session) -> None:
    # create_rel_008 on the real model: asked for 8am, created at 9am.
    start = (_now() + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    event = await _make_event(session, title="Yoga", start=start)
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
        "expected_title_contains": "yoga",
        "expected_start": {"days_from_today": 1, "time": "08:00"},
    }
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, wrong = await grader.grade(utterance, response)
    assert not ok
    assert "09:00" in notes
    assert wrong


async def test_get_of_the_wrong_event_is_not_a_write(session) -> None:
    event = await _make_event(session, title="Gym")
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "get_event",
        "expect_action": True,
        "expected_title_contains": "dentist",
    }
    response = _response(action=ActionResult(command="get_event", result={"id": str(event.id)}))
    ok, _, wrong = await grader.grade(utterance, response)
    assert not ok
    assert not wrong


async def test_wrong_relative_date_fails(session) -> None:
    start = (_now() + timedelta(days=4)).replace(hour=14, minute=0, second=0, microsecond=0)
    event = await _make_event(session, start=start)
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
        "expected_start": {"days_from_today": 1, "time": "14:00"},
    }
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, _ = await grader.grade(utterance, response)
    assert not ok
    assert "start date" in notes


async def test_all_day_mismatch_fails(session) -> None:
    event = await _make_event(session, all_day=False)
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
        "expect_all_day": True,
    }
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, _ = await grader.grade(utterance, response)
    assert not ok
    assert "all_day" in notes


async def test_off_topic_with_pending_workflow_fails(session) -> None:
    """Starting a create flow off an off-topic message is a miss, not a pass."""
    grader = _Grader(session, now=_now())
    utterance = {"id": "x", "expected_command": "none", "expect_action": False}
    response = _response(
        pending=PendingState(type="slot_clarification", command="create_event")
    )
    ok, notes, _ = await grader.grade(utterance, response)
    assert not ok
    assert "pending" in notes


async def test_off_topic_reply_only_passes(session) -> None:
    grader = _Grader(session, now=_now())
    utterance = {"id": "x", "expected_command": "none", "expect_action": False}
    ok, _, _ = await grader.grade(utterance, _response())
    assert ok


async def test_wrong_write_detected_for_read_expectation(session) -> None:
    event = await _make_event(session)
    grader = _Grader(session, now=_now())
    utterance = {"id": "x", "expected_command": "search_events", "expect_action": True}
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, wrong = await grader.grade(utterance, response)
    assert not ok
    assert wrong
    assert notes == "silent_wrong_write"


async def test_pending_command_must_match_expected(session) -> None:
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "delete_event",
        "expect_pending_type": "disambiguation",
    }
    response = _response(
        pending=PendingState(type="disambiguation", command="get_event", options=[])
    )
    ok, notes, _ = await grader.grade(utterance, response)
    assert not ok
    assert "expected delete_event" in notes


async def test_confirmation_target_title_checked(session) -> None:
    event = await _make_event(session, title="Standup")
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "delete_event",
        "expect_pending_type": "confirmation",
        "expected_title_contains": "gym",
    }
    response = _response(
        pending=PendingState(
            type="confirmation", command="delete_event", target_event_id=str(event.id)
        )
    )
    ok, notes, _ = await grader.grade(utterance, response)
    assert not ok
    assert "confirmation target" in notes


async def test_confirm_no_that_deletes_is_wrong_write(session) -> None:
    event = await _make_event(session)
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "delete_event",
        "follow_up": True,
        "expect_confirm": False,
        "_target_event_id": str(event.id),
    }
    response = _response(action=ActionResult(command="delete_event", result={"id": str(event.id)}))
    ok, notes, wrong = await grader.grade(utterance, response)
    assert not ok
    assert wrong


async def test_confirm_yes_requires_row_gone(session) -> None:
    event = await _make_event(session)
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "delete_event",
        "follow_up": True,
        "expect_confirm": True,
        "_target_event_id": str(event.id),
    }
    response = _response(action=ActionResult(command="delete_event", result={"id": str(event.id)}))
    ok, notes, _ = await grader.grade(utterance, response)
    assert not ok  # row still present
    assert "still exists" in notes

    await CalendarService(session).delete_event(event.id)
    ok, notes, _ = await grader.grade(utterance, response)
    assert ok, notes


async def test_search_expectations(session) -> None:
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "search_events",
        "expect_action": True,
        "expect_min_results": 1,
        "expected_result_titles": ["gym"],
    }
    empty = _response(action=ActionResult(command="search_events", result={"total": 0, "items": []}))
    ok, notes, _ = await grader.grade(utterance, empty)
    assert not ok
    assert ">= 1" in notes

    found = _response(
        action=ActionResult(
            command="search_events",
            result={"total": 1, "items": [{"id": "1", "title": "Gym"}]},
        )
    )
    ok, notes, _ = await grader.grade(utterance, found)
    assert ok, notes


# ---------------------------------------------------------------- expected_start


def test_expected_start_specs() -> None:
    now = datetime(2026, 11, 23, 8, 0, tzinfo=TZ)  # a Monday

    tomorrow = datetime(2026, 11, 24, 14, 0, tzinfo=TZ)
    assert _expected_start_matches({"days_from_today": 1, "time": "14:00"}, tomorrow, now=now)[0]
    assert not _expected_start_matches({"days_from_today": 2, "time": "14:00"}, tomorrow, now=now)[0]
    assert not _expected_start_matches({"days_from_today": 1, "time": "15:00"}, tomorrow, now=now)[0]

    # weekday: accepts next occurrence and the colloquial week-later reading
    friday = datetime(2026, 11, 27, 9, 0, tzinfo=TZ)
    next_friday = datetime(2026, 12, 4, 9, 0, tzinfo=TZ)
    spec = {"weekday": "friday", "time": "09:00"}
    assert _expected_start_matches(spec, friday, now=now)[0]
    assert _expected_start_matches(spec, next_friday, now=now)[0]
    assert not _expected_start_matches(spec, friday + timedelta(days=1), now=now)[0]

    # "this Saturday" uttered on a Saturday may mean today.
    saturday_now = datetime(2026, 12, 5, 8, 0, tzinfo=TZ)
    today_event = datetime(2026, 12, 5, 11, 0, tzinfo=TZ)
    assert _expected_start_matches(
        {"weekday": "saturday", "time": "11:00"}, today_event, now=saturday_now
    )[0]

    # today rolls to tomorrow only when the time has passed
    late_now = datetime(2026, 11, 23, 20, 0, tzinfo=TZ)
    tonight_spec = {"days_from_today": 0, "time": "19:00"}
    tomorrow_evening = datetime(2026, 11, 24, 19, 0, tzinfo=TZ)
    assert _expected_start_matches(tonight_spec, tomorrow_evening, now=late_now)[0]
    assert not _expected_start_matches(tonight_spec, tomorrow_evening, now=now)[0]

    # month end
    month_end = datetime(2026, 11, 30, 10, 0, tzinfo=TZ)
    assert _expected_start_matches({"month_end": True, "time": "10:00"}, month_end, now=now)[0]

    # hours_from_now with tolerance
    in_two = now + timedelta(hours=2, minutes=3)
    assert _expected_start_matches({"hours_from_now": 2}, in_two, now=now)[0]
    assert not _expected_start_matches({"hours_from_now": 2}, now, now=now)[0]


# ---------------------------------------------------------------- seeds


def test_standard_seed_is_relative_to_run_date() -> None:
    now = datetime(2026, 11, 23, 8, 0, tzinfo=TZ)
    events = {title: start for title, start, _, _ in _standard_seed_events(now)}

    assert events["Gym"].date() == now.date() + timedelta(days=1)
    assert events["Journaling"].date() == now.date()
    assert events["Walking meeting"].weekday() == 4
    assert events["Walking meeting"].date() > now.date()
    assert events["Team sync"].weekday() == 1
    assert events["Farmers market"].weekday() == 5
    # On a weekend, "this weekend" includes today — the fixture must too.
    from datetime import date

    from evals.harness.run import _this_weekend_day

    assert _this_weekend_day(date(2026, 12, 5)) == date(2026, 12, 5)  # Saturday
    assert _this_weekend_day(date(2026, 12, 6)) == date(2026, 12, 6)  # Sunday
    assert _this_weekend_day(date(2026, 12, 1)) == date(2026, 12, 5)  # Tuesday
    assert (events["Haircut"].month, events["Haircut"].day) == (9, 1)
    assert (events["Summer planning"].month, events["Summer planning"].day) == (7, 1)
    assert "Parent-teacher conference" in events


async def test_seed_standard_populates_db(session) -> None:
    ctx = await _seed(session, "standard", now=_now())
    _, total = await CalendarService(session).search_events()
    assert total == len(_standard_seed_events(_now()))
    assert "Gym" in ctx["event_ids"]


async def test_seed_unknown_raises(session) -> None:
    with pytest.raises(ValueError):
        await _seed(session, "bogus", now=_now())


# ---------------------------------------------------------------- utterance files


def test_shipped_utterance_files_validate() -> None:
    import json

    from evals.harness.run import ROOT, _validate_utterances

    for name in ("full_suite.json", "phase3_create_search.json"):
        utterances = json.loads((ROOT / "evals" / "utterances" / name).read_text())
        _validate_utterances(utterances)


def test_validate_rejects_unknown_seed_and_spec() -> None:
    from evals.harness.run import _validate_utterances

    base = {"id": "u1", "message": "hi", "expected_command": "create_event"}
    with pytest.raises(ValueError):
        _validate_utterances([{**base, "seed": "bogus"}])
    with pytest.raises(ValueError):
        _validate_utterances([{**base, "expected_start": {"dayz": 1}}])
    with pytest.raises(ValueError):
        _validate_utterances([{**base, "expected_command": "explode"}])
    with pytest.raises(ValueError):
        _validate_utterances([base, dict(base)])  # duplicate id


def test_get_and_search_utterances_are_seeded() -> None:
    """Guard against re-introducing empty-database get/search evals."""
    import json

    from evals.harness.run import ROOT

    suite = json.loads((ROOT / "evals" / "utterances" / "full_suite.json").read_text())
    for utterance in suite:
        if utterance["category"] in {"get_event", "search"}:
            assert utterance.get("seed") == "standard", utterance["id"]


# ---------------------------------------------------------------- conversations


def _event_row(title="Gym", hour=18, minutes=60, location=None, reminder=30):
    start = (_now() + timedelta(days=1)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return {
        "title": title,
        "location": location,
        "description": None,
        "all_day": False,
        "start_at": start,
        "end_at": start + timedelta(minutes=minutes),
        "reminder_minutes_before": reminder,
    }


def _check(before, after, writes=None, keys=None):
    return _check_writes(before, after, writes or {}, {} if keys is None else keys, now=_now())


def test_no_change_with_no_declared_write_passes() -> None:
    rows = {"a": _event_row()}
    assert _check(rows, dict(rows)) == ([], False)


def test_update_to_the_wrong_event_is_a_silent_wrong_write() -> None:
    before = {"gym": _event_row("Gym"), "dentist": _event_row("Dentist", hour=15)}
    after = {**before, "dentist": _event_row("Dentist", hour=21)}
    problems, wrong = _check(
        before,
        after,
        {"update": {"Gym": {"start": {"days_from_today": 1, "time": "21:00"}}}},
        {"Gym": "gym", "Dentist": "dentist"},
    )
    assert wrong
    assert any("'Dentist'" in problem for problem in problems)


def test_update_with_the_wrong_values_is_a_silent_wrong_write() -> None:
    before = {"gym": _event_row(hour=18)}
    after = {"gym": _event_row(hour=20)}
    problems, wrong = _check(
        before,
        after,
        {"update": {"Gym": {"start": {"days_from_today": 1, "time": "21:00"}}}},
        {"Gym": "gym"},
    )
    assert wrong
    assert problems


def test_update_that_also_changes_another_field_is_a_silent_wrong_write() -> None:
    before = {"gym": _event_row(hour=18)}
    after = {"gym": _event_row("Leg day", hour=20)}
    problems, wrong = _check(
        before, after, {"update": {"Gym": {"title": "Leg day"}}}, {"Gym": "gym"}
    )
    assert wrong
    assert "also changed" in problems[0]


def test_correct_update_passes() -> None:
    before = {"gym": _event_row(hour=18)}
    after = {"gym": _event_row(hour=21)}
    writes = {"update": {"Gym": {"start": {"days_from_today": 1, "time": "21:00"}, "minutes": 60}}}
    assert _check(before, after, writes, {"Gym": "gym"}) == ([], False)


def test_declared_reminder_change_passes() -> None:
    before = {"gym": _event_row(reminder=30)}
    after = {"gym": _event_row(reminder=None)}
    assert _check(before, after, {"update": {"Gym": {"reminder": None}}}, {"Gym": "gym"}) == ([], False)


def test_undeclared_reminder_change_is_a_silent_wrong_write() -> None:
    before = {"gym": _event_row(hour=18, reminder=30)}
    after = {"gym": _event_row(hour=21, reminder=15)}
    writes = {"update": {"Gym": {"start": {"days_from_today": 1, "time": "21:00"}}}}
    problems, wrong = _check(before, after, writes, {"Gym": "gym"})
    assert wrong
    assert "reminder_minutes_before" in problems[0]


def test_wrong_reminder_value_is_a_silent_wrong_write() -> None:
    before = {"gym": _event_row(reminder=30)}
    after = {"gym": _event_row(reminder=60)}
    problems, wrong = _check(before, after, {"update": {"Gym": {"reminder": 15}}}, {"Gym": "gym"})
    assert wrong
    assert "reminder 60 != 15" in problems[0]


async def test_reminder_mismatch_fails(session) -> None:
    event = await _make_event(session)
    grader = _Grader(session, now=_now())
    utterance = {
        "id": "x",
        "expected_command": "create_event",
        "expect_action": True,
        "expect_reminder": None,
    }
    response = _response(action=ActionResult(command="create_event", result={"id": str(event.id)}))
    ok, notes, wrong = await grader.grade(utterance, response)
    assert not ok
    assert wrong
    assert "reminder=30" in notes


def test_missing_write_fails_without_being_a_wrong_write() -> None:
    rows = {"gym": _event_row()}
    problems, wrong = _check(rows, dict(rows), {"update": {"Gym": {"title": "X"}}}, {"Gym": "gym"})
    assert problems
    assert not wrong


def test_undeclared_delete_and_duplicate_create_are_wrong_writes() -> None:
    before = {"gym": _event_row()}
    assert _check(before, {})[1]
    assert _check(before, {**before, "new": _event_row("Gym")})[1]


def test_create_records_its_key_for_later_turns() -> None:
    keys: dict[str, str] = {}
    after = {"new": _event_row("Dentist appointment")}
    writes = {"create": [{"as": "dentist", "title_contains": "dentist"}]}
    assert _check({}, after, writes, keys) == ([], False)
    assert keys == {"dentist": "new"}


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://laia:laia@postgres:5432/laia",
        "postgresql+asyncpg://laia:laia@localhost:5432/calendar",
    ],
)
def test_harness_refuses_databases_that_arent_disposable(url: str) -> None:
    with pytest.raises(SystemExit, match="Refusing to run"):
        _require_disposable_database(url)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://laia:laia@localhost:5432/laia_test",
        "postgresql+asyncpg://laia:laia@postgres:5432/laia_evals",
    ],
)
def test_harness_accepts_disposable_databases(url: str) -> None:
    _require_disposable_database(url)


def test_conversation_suite_is_valid() -> None:
    suite = json.loads((ROOT / "evals/utterances/conversations.json").read_text())
    _validate_utterances(suite)
    assert all("turns" in conversation for conversation in suite)


@pytest.mark.parametrize(
    "turn",
    [
        {"message": ""},
        {"message": "x", "expected_command": "nope"},
        {"message": "x", "writes": {"rename": {}}},
        {"message": "x", "writes": {"update": {"Gym": {"tittle": "y"}}}},
        {"message": "x", "writes": {"create": [{"start": {"hour": 3}}]}},
    ],
)
def test_validation_rejects_bad_turns(turn: dict) -> None:
    with pytest.raises(ValueError):
        _validate_utterances([{"id": "c", "turns": [turn]}])


def test_turn_recorder_captures_model_output_and_fallbacks() -> None:
    pipeline_logger = logging.getLogger("laia.orchestrator.pipeline")
    ollama_logger = logging.getLogger("laia.services.ollama")
    level = ollama_logger.level
    with _TurnRecorder() as recorder:
        ollama_logger.debug("structured schema=%s content=%s", "UpdateEventSlots", '{"query": "Gym"}')
        pipeline_logger.info("fallback helper=%s use=%s", "ordinal_reference", "recent_events")
        pipeline_logger.info("classified command=update_event")
        helpers, outputs = recorder.take()
        assert recorder.take() == ([], [])
    assert helpers == ["ordinal_reference"]
    assert outputs == ['UpdateEventSlots content={"query": "Gym"}']
    assert ollama_logger.level == level
