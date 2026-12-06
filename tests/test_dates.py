"""Unit tests for deterministic date resolution."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from laia.services.dates import DateResolutionError, resolve_event_bounds, resolve_range

TZ = "America/Chicago"
NOW = datetime(2026, 7, 9, 10, 0, tzinfo=ZoneInfo(TZ))


def test_resolve_absolute_with_time() -> None:
    result = resolve_event_bounds(
        date_expression="July 14 2026",
        time_expression="2pm",
        timezone=TZ,
        now=NOW,
    )
    assert result.all_day is False
    assert result.start_at.hour == 14
    assert result.end_at.hour == 15


def test_resolve_relative_tomorrow() -> None:
    result = resolve_event_bounds(
        date_expression="tomorrow",
        time_expression="9am",
        duration_minutes=30,
        timezone=TZ,
        now=NOW,
    )
    assert result.start_at.date().isoformat() == "2026-07-10"
    assert result.start_at.hour == 9
    assert (result.end_at - result.start_at).total_seconds() == 1800


def test_missing_time_raises() -> None:
    with pytest.raises(DateResolutionError, match="Time is missing"):
        resolve_event_bounds(
            date_expression="next Tuesday",
            timezone=TZ,
            now=NOW,
        )


def test_all_day_bounds() -> None:
    result = resolve_event_bounds(
        date_expression="August 1 2026",
        all_day=True,
        timezone=TZ,
        now=NOW,
    )
    assert result.all_day is True
    assert result.start_at.isoformat().startswith("2026-08-01T00:00:00")
    assert result.end_at.isoformat().startswith("2026-08-02T00:00:00")


def test_all_day_multi_day_span_in_single_date_field() -> None:
    result = resolve_event_bounds(
        date_expression="07/17 through 07/20",
        all_day=True,
        timezone=TZ,
        now=NOW,
    )
    assert result.all_day is True
    assert result.start_at.date().isoformat() == "2026-07-17"
    assert result.end_at.date().isoformat() == "2026-07-21"


def test_all_day_phrase_in_time_expression() -> None:
    result = resolve_event_bounds(
        date_expression="07/17 through 07/20",
        time_expression="All day",
        timezone=TZ,
        now=NOW,
    )
    assert result.all_day is True
    assert result.start_at.date().isoformat() == "2026-07-17"
    assert result.end_at.date().isoformat() == "2026-07-21"


def test_timed_multi_day_span_fields() -> None:
    result = resolve_event_bounds(
        date_expression="07/17 through 07/20",
        time_expression="3pm to 1pm",
        timezone=TZ,
        now=NOW,
    )
    assert result.all_day is False
    assert result.start_at.isoformat().startswith("2026-07-17T15:00:00")
    assert result.end_at.isoformat().startswith("2026-07-20T13:00:00")


def test_in_two_hours() -> None:
    result = resolve_event_bounds(
        date_expression="today",
        time_expression="in two hours",
        duration_minutes=60,
        timezone=TZ,
        now=NOW,
    )
    assert result.start_at.hour == 12


def test_search_range() -> None:
    start, end = resolve_range(
        start_date_expression="tomorrow",
        end_date_expression="next Monday",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None
    assert end is not None
    assert end >= start
    assert start.isoformat().startswith("2026-07-10T00:00:00")
    assert end.date().isoformat() == "2026-07-13"
    assert end.hour == 23 and end.minute == 59


def test_search_range_same_day_is_full_local_day() -> None:
    start, end = resolve_range(
        start_date_expression="July 14",
        end_date_expression="July 14",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.isoformat().startswith("2026-07-14T00:00:00")
    assert end.date().isoformat() == "2026-07-14"
    assert end.hour == 23 and end.minute == 59
    assert end > start


def test_search_range_end_only_includes_that_day() -> None:
    start, end = resolve_range(
        start_date_expression=None,
        end_date_expression="Friday",
        timezone=TZ,
        now=NOW,
    )
    assert start is None
    assert end is not None
    assert end.date().isoformat() == "2026-07-10"
    assert end.hour == 23 and end.minute == 59


def test_search_range_start_only_is_start_of_day() -> None:
    start, end = resolve_range(
        start_date_expression="tomorrow",
        end_date_expression=None,
        timezone=TZ,
        now=NOW,
    )
    assert end is None
    assert start is not None
    assert start.isoformat().startswith("2026-07-10T00:00:00")


def test_search_range_next_week_is_rolling_window() -> None:
    start, end = resolve_range(
        start_date_expression="next week",
        end_date_expression="next week",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.isoformat().startswith("2026-07-09T00:00:00")
    assert end.date().isoformat() == "2026-07-15"
    assert end.hour == 23 and end.minute == 59


def test_search_range_this_week_is_monday_through_sunday() -> None:
    start, end = resolve_range(
        start_date_expression="this week",
        end_date_expression="this week",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.isoformat().startswith("2026-07-06T00:00:00")
    assert end.date().isoformat() == "2026-07-12"


def test_search_range_this_month_is_full_calendar_month() -> None:
    start, end = resolve_range(
        start_date_expression="this month",
        end_date_expression="this month",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.isoformat().startswith("2026-07-01T00:00:00")
    assert end.date().isoformat() == "2026-07-31"
    assert end.hour == 23 and end.minute == 59


def test_search_range_next_month_is_full_next_calendar_month() -> None:
    start, end = resolve_range(
        start_date_expression="next month",
        end_date_expression="next month",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.isoformat().startswith("2026-08-01T00:00:00")
    assert end.date().isoformat() == "2026-08-31"


def test_search_range_this_weekend() -> None:
    # NOW is Thursday July 9 2026 -> weekend is Sat July 11 / Sun July 12.
    start, end = resolve_range(
        start_date_expression="this weekend",
        end_date_expression="this weekend",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.isoformat().startswith("2026-07-11T00:00:00")
    assert end.date().isoformat() == "2026-07-12"
    assert end.hour == 23 and end.minute == 59


def test_search_range_weekend_on_sunday_still_includes_today() -> None:
    sunday = datetime(2026, 7, 12, 9, 0, tzinfo=ZoneInfo(TZ))
    start, end = resolve_range(
        start_date_expression="this weekend",
        end_date_expression="this weekend",
        timezone=TZ,
        now=sunday,
    )
    assert start is not None and end is not None
    assert start.date().isoformat() == "2026-07-11"
    assert end.date().isoformat() == "2026-07-12"


def test_search_range_next_weekend() -> None:
    start, end = resolve_range(
        start_date_expression="next weekend",
        end_date_expression="next weekend",
        timezone=TZ,
        now=NOW,
    )
    assert start is not None and end is not None
    assert start.date().isoformat() == "2026-07-18"
    assert end.date().isoformat() == "2026-07-19"


def test_end_of_the_month_with_time() -> None:
    bounds = resolve_event_bounds(
        date_expression="at the end of the month",
        time_expression="10am",
        timezone=TZ,
        now=NOW,
    )
    assert bounds.start_at.isoformat().startswith("2026-07-31T10:00:00")
    assert bounds.end_at.isoformat().startswith("2026-07-31T11:00:00")


def test_end_of_month_all_day() -> None:
    bounds = resolve_event_bounds(
        date_expression="end of the month",
        all_day=True,
        timezone=TZ,
        now=NOW,
    )
    assert bounds.all_day is True
    assert bounds.start_at.date().isoformat() == "2026-07-31"


def test_time_only_expression_with_aware_now() -> None:
    # Regression: dateparser returns None for bare times when RELATIVE_BASE is
    # timezone-aware; ensure time-only resolution works with an aware `now`.
    bounds = resolve_event_bounds(
        date_expression=None,
        time_expression="2pm",
        timezone=TZ,
        now=NOW,
    )
    assert bounds.start_at.isoformat().startswith("2026-07-09T14:00:00")


# Saturday evening, when the first real full-suite run found these phrasings unparsed.
SATURDAY_EVENING = datetime(2026, 12, 5, 20, 12, tzinfo=ZoneInfo(TZ))


@pytest.mark.parametrize(
    ("date_expression", "time_expression", "expected"),
    [
        ("next week on Monday", "11am", "2026-12-07T11:00:00"),
        ("next week Monday", "11am", "2026-12-07T11:00:00"),
        ("next week's Tuesday", "10am", "2026-12-08T10:00:00"),
        ("Monday next week", "11am", "2026-12-07T11:00:00"),
        ("on Friday of next week", "9:30am", "2026-12-11T09:30:00"),
        ("Saturday next week", "noon", "2026-12-12T12:00:00"),
        ("next week on Monday at 11am", None, "2026-12-07T11:00:00"),
    ],
)
def test_weekday_of_next_week(
    date_expression: str, time_expression: str | None, expected: str
) -> None:
    bounds = resolve_event_bounds(
        date_expression=date_expression if time_expression else None,
        time_expression=time_expression or date_expression,
        timezone=TZ,
        now=SATURDAY_EVENING,
    )
    assert bounds.start_at.isoformat().startswith(expected)


def test_weekday_of_next_week_skips_the_current_week() -> None:
    monday = datetime(2026, 12, 7, 9, 0, tzinfo=ZoneInfo(TZ))
    bounds = resolve_event_bounds(
        date_expression="next week on Wednesday", time_expression="2pm", timezone=TZ, now=monday
    )
    assert bounds.start_at.isoformat().startswith("2026-12-16T14:00:00")


def test_weekday_of_next_week_all_day_and_search() -> None:
    bounds = resolve_event_bounds(
        date_expression="Monday next week", all_day=True, timezone=TZ, now=SATURDAY_EVENING
    )
    assert bounds.start_at.date().isoformat() == "2026-12-07"
    start, end = resolve_range(
        start_date_expression="next week on Monday",
        end_date_expression="next week on Monday",
        timezone=TZ,
        now=SATURDAY_EVENING,
    )
    assert start is not None and end is not None
    assert start.date().isoformat() == end.date().isoformat() == "2026-12-07"


@pytest.mark.parametrize(
    ("date_expression", "time_expression", "expected"),
    [
        ("later today", "7pm", "2026-12-05T19:00:00"),
        ("later today", "19:00", "2026-12-05T19:00:00"),
        ("Later on today", "9pm", "2026-12-05T21:00:00"),
        ("later tonight", "10pm", "2026-12-05T22:00:00"),
        ("later this evening", "9pm", "2026-12-05T21:00:00"),
    ],
)
def test_later_today(date_expression: str, time_expression: str, expected: str) -> None:
    bounds = resolve_event_bounds(
        date_expression=date_expression,
        time_expression=time_expression,
        timezone=TZ,
        now=SATURDAY_EVENING,
    )
    assert bounds.start_at.isoformat().startswith(expected)


def test_next_week_alone_is_unchanged() -> None:
    # Only "next week" plus a weekday is a single day; the bare phrase keeps dateparser's reading.
    bounds = resolve_event_bounds(
        date_expression="next week", time_expression="11am", timezone=TZ, now=SATURDAY_EVENING
    )
    assert bounds.start_at.isoformat().startswith("2026-12-12T11:00:00")


@pytest.mark.parametrize(
    ("date_expression", "time_expression", "question"),
    [
        ("tomorrow", "morning", "What time in the morning?"),
        ("today", "this evening", "What time in the evening?"),
        ("Friday", "afternoon", "What time in the afternoon?"),
        ("today", "tonight", "What time tonight?"),
        (None, "tomorrow morning", "What time in the morning?"),
    ],
)
def test_part_of_day_without_a_clock_time_asks(
    date_expression: str | None, time_expression: str, question: str
) -> None:
    # dateparser would quietly pick 9:00 for "morning"; create_rel_008 wrote that.
    with pytest.raises(DateResolutionError, match=question):
        resolve_event_bounds(
            date_expression=date_expression,
            time_expression=time_expression,
            timezone=TZ,
            now=SATURDAY_EVENING,
        )


def test_part_of_day_end_time_asks() -> None:
    with pytest.raises(DateResolutionError, match="What time in the evening?"):
        resolve_event_bounds(
            date_expression="tomorrow",
            time_expression="2pm",
            end_time_expression="evening",
            timezone=TZ,
            now=SATURDAY_EVENING,
        )


@pytest.mark.parametrize(
    ("date_expression", "time_expression", "expected"),
    [
        ("tomorrow morning", "8am", "2026-12-06T08:00:00"),
        ("tomorrow", "8 in the morning", "2026-12-06T08:00:00"),
        ("tomorrow", "noon", "2026-12-06T12:00:00"),
        ("tonight", "9pm", "2026-12-05T21:00:00"),
    ],
)
def test_part_of_day_with_a_clock_time_resolves(
    date_expression: str, time_expression: str, expected: str
) -> None:
    bounds = resolve_event_bounds(
        date_expression=date_expression,
        time_expression=time_expression,
        timezone=TZ,
        now=SATURDAY_EVENING,
    )
    assert bounds.start_at.isoformat().startswith(expected)


def test_part_of_day_does_not_affect_all_day() -> None:
    bounds = resolve_event_bounds(
        date_expression="tomorrow morning", all_day=True, timezone=TZ, now=SATURDAY_EVENING
    )
    assert bounds.start_at.date().isoformat() == "2026-12-06"
