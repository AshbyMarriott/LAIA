"""Unit tests for create-slot clarification title vs time detection."""

from __future__ import annotations

import pytest

from laia.orchestrator.pipeline import _asks_for_title, _is_title_clarification
from laia.schemas.assistant import CreateEventSlots


def test_is_title_clarification_for_call_this_event_question() -> None:
    slots = CreateEventSlots(
        title=None,
        date_expression="July 14 2026",
        time_expression="2pm",
        clarification_question="What should I call this event?",
    )
    assert _is_title_clarification(slots) is True


def test_is_title_clarification_false_for_start_end_time_question() -> None:
    slots = CreateEventSlots(
        title=None,
        date_expression="07/17",
        end_date_expression="07/20",
        time_expression=None,
        needs_clarification=True,
        clarification_question="What time would you like to start and end?",
    )
    assert _is_title_clarification(slots) is False


def test_is_title_clarification_when_title_only_missing_slot() -> None:
    slots = CreateEventSlots(
        title=None,
        date_expression="July 14 2026",
        time_expression="2pm",
        clarification_question=None,
    )
    assert _is_title_clarification(slots) is True


def test_is_title_clarification_false_when_title_already_set() -> None:
    slots = CreateEventSlots(
        title="Camping",
        date_expression="July 14 2026",
        clarification_question="What should I call this event?",
    )
    assert _is_title_clarification(slots) is False


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What should I call this event?", True),
        ("What should the title of this event be?", True),
        ("What would you like to name it?", True),
        ("What should this be titled?", True),
        ("What's the name and start time?", False),
        ("What time should it start?", False),
        ("Which day did you mean?", False),
        (None, False),
    ],
)
def test_asks_for_title(question: str | None, expected: bool) -> None:
    assert _asks_for_title(question) is expected


def test_is_title_clarification_for_title_question_in_other_words() -> None:
    slots = CreateEventSlots(
        title=None,
        date_expression="next Tuesday",
        clarification_question="What should the title of this event be?",
    )
    assert _is_title_clarification(slots) is True
