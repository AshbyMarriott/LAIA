"""Unit tests for deterministic message parsing."""

from __future__ import annotations

import pytest

from laia.orchestrator.message_text import (
    clean_title,
    ordinal_reference,
    parse_rename,
    points_at_something,
    quoted_phrases,
    recover_title,
)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ('Add "Abu Dhabi" tomorrow', ["Abu Dhabi"]),
        ("Add “Abu Dhabi” tomorrow", ["Abu Dhabi"]),
        ("Add ‘Abu Dhabi’ tomorrow", ["Abu Dhabi"]),
        ("Add 'Abu Dhabi' tomorrow", ["Abu Dhabi"]),
        ("Rename “A” to “B”", ["A", "B"]),
        ("Mom's birthday and Dad's party", []),
        ("Mom’s birthday", []),
    ],
)
def test_quoted_phrases(message: str, expected: list[str]) -> None:
    assert quoted_phrases(message) == expected


@pytest.mark.parametrize(
    ("message", "target", "new_title", "quoted"),
    [
        ("Rename dentist to Orthodontist", "dentist", "Orthodontist", False),
        ("Rename it to “Abu Dhabi Gran Prix”", None, "Abu Dhabi Gran Prix", True),
        ("Rename to Cleaning.", None, "Cleaning", False),
        ("Please retitle standup as Daily sync", "standup", "Daily sync", False),
        (
            "Change the title of you already know the title! to “Abu Dhabi Gran Prix”",
            "you already know the title!",
            "Abu Dhabi Gran Prix",
            True,
        ),
        ("Rename “Trip to NYC” to “Flight to NYC”", "Trip to NYC", "Flight to NYC", True),
        ("Change the title to Cleaning", None, "Cleaning", False),
        ("Set the name of the dentist visit to Checkup", "the dentist visit", "Checkup", False),
        ("Change my dentist's title to Checkup", "my dentist", "Checkup", False),
        ("Update this event's name to Checkup", None, "Checkup", False),
        ("Rename that event to Checkup", None, "Checkup", False),
    ],
)
def test_parse_rename(message: str, target: str | None, new_title: str, quoted: bool) -> None:
    parsed = parse_rename(message)
    assert parsed is not None
    assert parsed.target == target
    assert parsed.new_title == new_title
    assert parsed.quoted is quoted


@pytest.mark.parametrize(
    ("message", "target", "new_title"),
    [
        ('Rename " " to Cleaning', None, "Cleaning"),
        ('Rename " " to "Cleaning"', None, "Cleaning"),
        ('Rename "Dentist" and " " to "Cleaning"', 'Dentist and', "Cleaning"),
    ],
)
def test_parse_rename_survives_blank_quotes(
    message: str, target: str | None, new_title: str
) -> None:
    parsed = parse_rename(message)
    assert parsed is not None
    assert parsed.target == target
    assert parsed.new_title == new_title


def test_parse_rename_rejects_blank_new_title() -> None:
    assert parse_rename('Rename dentist to " "') is None


@pytest.mark.parametrize(
    "message",
    [
        "Move dentist to Friday",
        "Change the location to Main St",
        "Change the dentist time to 3pm",
        "Add location 123 Main St to my dentist appointment",
        "What is the title of my dentist appointment?",
    ],
)
def test_parse_rename_ignores_other_updates(message: str) -> None:
    assert parse_rename(message) is None


@pytest.mark.parametrize(
    ("message", "expressions", "expected"),
    [
        ("Add F1 Qual at 9 am today", ["today", "9am"], "F1 Qual"),
        ("Add F1 Qual at 9 am today", [], "F1 Qual"),
        ("Add “Abu Dhabi Gran Prix” tomorrow", ["tomorrow"], "Abu Dhabi Gran Prix"),
        ("Schedule a call with the bank next Tuesday at 2pm", ["next Tuesday"], "call with the bank"),
        ("Book something called Workshop next week", ["next week"], "Workshop"),
        ("Put flight to NYC on my calendar for July 14", ["July 14"], "flight to NYC"),
        ("Remind me to take medicine in two hours", ["in two hours"], "take medicine"),
        ("Can you please add lunch with Pat on Friday?", ["Friday"], "lunch with Pat"),
    ],
)
def test_recover_title(message: str, expressions: list[str], expected: str) -> None:
    assert recover_title(message, expressions) == expected


@pytest.mark.parametrize(
    "message",
    [
        "Create event for next Monday",
        "Put a reminder for next Wednesday",
        "Schedule an appointment on July 20",
        "Create a meeting tomorrow",
        "Add something at 3pm",
        "Add tomorrow at 3pm",
    ],
)
def test_recover_title_refuses_messages_without_a_name(message: str) -> None:
    assert recover_title(message, []) is None


@pytest.mark.parametrize(
    "message",
    [
        "Rename it to Cleaning",
        "Delete it",
        "Set its location to Main St",
        "Delete that",
        "Delete that one",
        "Move this to Friday",
        "Cancel this event",
        "Move that appointment to Friday",
    ],
)
def test_points_at_something(message: str) -> None:
    assert points_at_something(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "Move the thing that starts at 3",
        "Show me this Friday",
        "Delete that dentist",
        "Delete my dentist appointment",
        "Hit the gym",
    ],
)
def test_points_at_something_ignores_other_uses(message: str) -> None:
    assert points_at_something(message) is False


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Delete the first one", 0),
        ("the second event", 1),
        ("Delete the last one", -1),
        ("third", 2),
        ("Show first aid class", None),
        ("Delete the last week of camp", None),
        ("Delete it", None),
    ],
)
def test_ordinal_reference(message: str, expected: int | None) -> None:
    assert ordinal_reference(message) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ('"Abu Dhabi"', "Abu Dhabi"),
        ("“Abu Dhabi”", "Abu Dhabi"),
        ("Mom's birthday", "Mom's birthday"),
        (" Dentist ", "Dentist"),
    ],
)
def test_clean_title(title: str, expected: str) -> None:
    assert clean_title(title) == expected


def test_recover_title_refuses_long_prose() -> None:
    message = "Add " + " ".join(f"word{i}" for i in range(20)) + " tomorrow"
    assert recover_title(message, ["tomorrow"]) is None
