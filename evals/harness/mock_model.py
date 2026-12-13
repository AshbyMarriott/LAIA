"""Deterministic heuristic model for `--mock` harness runs.

This is NOT a measure of model accuracy. It exists so the eval harness itself
(seeding, conversation priming, grading, reporting) can be exercised end-to-end
in CI without a live Ollama server. The heuristics are tuned to the utterance
styles used in `evals/utterances/*.json`.
"""

from __future__ import annotations

import re
from typing import Any, TypeVar

from pydantic import BaseModel

from laia.schemas.assistant import (
    ClassificationResult,
    CommandName,
    ConfirmationReply,
    CreateEventSlots,
    DeleteEventSlots,
    GetEventSlots,
    SearchEventsSlots,
    UpdateEventSlots,
)
from laia.schemas.single_call import SingleCallResult

T = TypeVar("T", bound=BaseModel)

_QUOTED = re.compile(r"\"([^\"]+)\"|'([^']+)'|“([^”]+)”")

_OFF_TOPIC_HINTS = (
    "capital of",
    "joke",
    "poem",
    "cook",
    "recipe",
    "weather",
    "news",
    "song",
)
_UNCLEAR_HINTS = (
    "calendar thing",
    "fix my schedule",
    "help with events",
    "something about",
)

_DELETE_VERBS = re.compile(r"\b(delete|cancel|remove)\b", re.IGNORECASE)
_UPDATE_VERBS = re.compile(
    r"\b(move|change|rename|reschedule|push|shift|delay|update|postpone)\b",
    re.IGNORECASE,
)
_CREATE_VERBS = re.compile(
    r"\b(create|schedule|add|book|put|mark|remind)\b", re.IGNORECASE
)
_SEARCH_HINTS = re.compile(
    r"\b(find|search|list)\b|show (?:me |my calendar|events|all events)|"
    r"what(?:'s| is)? (?:on|do i have)|what events|what about",
    re.IGNORECASE,
)
_GET_HINTS = re.compile(
    r"\bdetails?\b|tell me about|\bopen\b|what is the location|what's the time|"
    r"get (?:my|the|event)|show the |show (?:my )?(?!me\b|calendar|events|all events)"
    r"[\w' -]*?(?:appointment|event|meeting|flight|session)\b",
    re.IGNORECASE,
)

_TIME_RE = re.compile(
    r"\b(\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?))|\b(noon|midnight)\b",
    re.IGNORECASE,
)
_DATE_PATTERNS = [
    r"day after tomorrow",
    r"tomorrow(?: morning| afternoon| evening)?",
    r"later today",
    r"today",
    r"tonight",
    r"next week(?: on)? (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)",
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday) next week",
    r"(?:this|next) (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|weekend|month)",
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)",
    r"in (?:one|two|three|four|five|\d+) (?:day|days|week|weeks)",
    r"in (?:one|two|three|four|five|\d+) (?:hour|hours|minute|minutes)",
    r"(?:at the |the )?end of the month",
    r"(?:january|february|march|april|may|june|july|august|september|october|november|december)"
    r"\s+\d{1,2}(?:st|nd|rd|th)?(?:,?\s+\d{4})?",
    r"\d{4}-\d{2}-\d{2}",
]
_DATE_RE = re.compile("|".join(f"(?:{p})" for p in _DATE_PATTERNS), re.IGNORECASE)
_ALL_DAY_RE = re.compile(r"all[- ]?day|whole day|entire day", re.IGNORECASE)

# Keywords the eval fixtures use as event topics.
_TOPIC_WORDS = (
    "dentist",
    "gym",
    "standup",
    "lunch",
    "haircut",
    "board meeting",
    "flight",
    "interview",
    "coffee",
    "walking meeting",
    "parent-teacher",
    "yoga",
    "appointment",
    "meeting",
    "leg day",
)


_REMINDER_CHANGE = re.compile(
    r"^remind me (?!to\b)|\breminder (?:for|on)\b|\bno reminder for\b|\bturn off the reminder\b"
    r"|\bset the reminder\b",
    re.IGNORECASE,
)
# A reminder clause at the end of a create request, removed before reading the event's own
# date, time and title.
_REMINDER_CLAUSE = re.compile(
    r",?\s*(?:and\s+)?(?:remind me\b(?! to\b)|no reminder\b|don't remind me\b).*$",
    re.IGNORECASE,
)
_REMINDER_NOTICE = re.compile(
    r"\b(an?|one|two|\d+)\s+(minute|minutes|hour|hours|day|days)\s+before\b", re.IGNORECASE
)
_REMINDER_CLOCK = re.compile(
    r"\bremind me at\s+((?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon)"
    r"(?:\s+the\s+(?:day|night)\s+before)?)",
    re.IGNORECASE,
)
_UNIT_MINUTES = {"minute": 1, "hour": 60, "day": 1440}


def _is_reminder_change(lowered: str) -> bool:
    """A request to change an existing event's reminder, not to create an event."""
    if re.match(r"(?:please\s+)?remind me to\b", lowered):
        return False
    if _CREATE_VERBS.match(lowered) and not lowered.startswith("remind me"):
        return False
    return bool(_REMINDER_CHANGE.search(lowered))


def _reminder_slots(message: str) -> dict[str, Any]:
    lowered = message.lower()
    if "remind" not in lowered or re.match(r"(?:please\s+)?remind me to\b", lowered):
        return {}
    if re.search(r"\bno reminder\b|don't remind|do not remind|turn off the reminder", lowered):
        return {"reminder_off": True}
    clock = _REMINDER_CLOCK.search(message)
    if clock:
        return {"reminder_time_expression": clock.group(1)}
    notice = _REMINDER_NOTICE.search(message)
    if notice:
        raw = notice.group(1).lower()
        amount = 1 if raw in {"a", "an", "one"} else (2 if raw == "two" else int(raw))
        unit = notice.group(2).lower().rstrip("s")
        return {"reminder_minutes_before": amount * _UNIT_MINUTES[unit]}
    return {}


def _message_from_prompt(user: str) -> str:
    body = user.rsplit("User message:", 1)[-1]
    return body.split("Context JSON:", 1)[0].strip()


def _strip_quotes(text: str) -> str:
    return _QUOTED.sub(" ", text)


def _first_quoted(text: str) -> str | None:
    match = _QUOTED.search(text)
    if not match:
        return None
    return next(group for group in match.groups() if group)


def _classify(message: str) -> CommandName:
    lowered = _strip_quotes(message).lower()

    if any(hint in lowered for hint in _UNCLEAR_HINTS):
        return CommandName.UNCLEAR
    if any(hint in lowered for hint in _OFF_TOPIC_HINTS):
        return CommandName.NONE
    if _is_reminder_change(lowered.strip()):
        return CommandName.UPDATE_EVENT

    field_update = re.search(
        r"\b(?:add|change|set) (?:the )?(?:location|description)\b|\bend at\b"
        r"|make .* \d+ (?:minutes|hours)",
        lowered,
    )

    classes = set()
    if _DELETE_VERBS.search(lowered):
        classes.add("delete")
    if _UPDATE_VERBS.search(lowered) or field_update:
        classes.add("update")
    if _GET_HINTS.search(lowered):
        classes.add("get")
    elif _SEARCH_HINTS.search(lowered):
        classes.add("search")
    if _CREATE_VERBS.search(lowered):
        classes.add("create")

    # Two distinct calendar actions joined by a conjunction.
    if re.search(r"\band(?: also)?\b", lowered) and len(classes) >= 2:
        return CommandName.MULTI_INTENT
    if field_update:
        return CommandName.UPDATE_EVENT
    # A leading create verb wins over verbs embedded in titles ("oil change").
    if _CREATE_VERBS.match(lowered.strip()):
        return CommandName.CREATE_EVENT
    if "delete" in classes:
        return CommandName.DELETE_EVENT
    if "update" in classes:
        return CommandName.UPDATE_EVENT
    if "get" in classes:
        return CommandName.GET_EVENT
    if "search" in classes:
        return CommandName.SEARCH_EVENTS
    if "create" in classes:
        return CommandName.CREATE_EVENT
    if "calendar" in lowered or "event" in lowered or "schedule" in lowered:
        return CommandName.UNCLEAR
    return CommandName.NONE


_DURATION_FROM_NOW = re.compile(
    r"in (?:one|two|three|four|five|\d+) (?:hour|hours|minute|minutes)", re.IGNORECASE
)


def _extract_date(message: str) -> str | None:
    text = _ALL_DAY_RE.sub(" ", message)
    text = _DURATION_FROM_NOW.sub(" ", text)  # goes to time_expression instead
    match = _DATE_RE.search(text)
    if not match:
        return None
    return match.group(0)


def _extract_time(message: str) -> str | None:
    duration = _DURATION_FROM_NOW.search(message)
    if duration:
        return duration.group(0)
    match = _TIME_RE.search(message)
    if not match:
        return None
    return match.group(0)


_TITLE_CUT = re.compile(
    r"\b(?:on|at|tomorrow|today|tonight|next|this|in|from|for next|later|all[- ]day)\b",
    re.IGNORECASE,
)
_LEAD_VERB = re.compile(
    r"^(?:please\s+)?(?:create|schedule|add|book|put|mark|remind me to)\s+",
    re.IGNORECASE,
)
_LEAD_NOISE = re.compile(
    r"^(?:an? |the )?(?:event |all-day |appointment )?(?:called |titled |named |for )?",
    re.IGNORECASE,
)


def _extract_title(message: str) -> str | None:
    quoted = _first_quoted(message)
    if quoted:
        return quoted.strip()
    text = re.sub(
        r"\s+as (?:an )?all[- ]?day(?: event)?|\ball[- ]?day\s*", " ", message.strip(),
        flags=re.IGNORECASE,
    )
    text = _LEAD_VERB.sub("", text.strip())
    cut = _TITLE_CUT.search(text)
    if cut:
        text = text[: cut.start()]
    text = _LEAD_NOISE.sub("", text.strip())
    text = re.sub(r"\b(?:on my calendar|as|an?|the)\s*$", "", text.strip(), flags=re.IGNORECASE)
    text = text.strip(" ,.")
    if text.lower() in {"something", "event", "an event"}:
        return None
    return text or None


def _topic_query(message: str) -> str | None:
    lowered = message.lower()
    for topic in _TOPIC_WORDS:
        if topic in lowered:
            return topic
    return None


def _create_slots(message: str) -> CreateEventSlots:
    reminder = _reminder_slots(message)
    if reminder or re.search(r"no reminder|don't remind me", message, re.IGNORECASE):
        message = _REMINDER_CLAUSE.sub("", message)
    all_day = bool(_ALL_DAY_RE.search(message)) or bool(
        re.search(r"birthday|holiday|thanksgiving", message, re.IGNORECASE)
    )
    title = _extract_title(message)
    date_expression = _extract_date(message)
    time_expression = _extract_time(message)
    needs_time = not all_day and not time_expression
    missing = not title or (not date_expression and not time_expression) or needs_time
    return CreateEventSlots(
        title=title,
        date_expression=date_expression,
        time_expression=time_expression,
        all_day=all_day or None,
        needs_clarification=missing,
        clarification_question=(
            None
            if not missing
            else ("What should I call this event?" if not title else "What time should it start?")
        ),
        **reminder,
    )


def _search_slots(message: str) -> SearchEventsSlots:
    date_expression = _extract_date(message)
    lowered = message.lower()
    month = re.search(
        r"\b(?:in|for)\s+(january|february|march|april|may|june|july|august|september|october"
        r"|november|december)\b",
        lowered,
    )
    if not date_expression and month:
        date_expression = f"{month.group(1)} 1"
    return SearchEventsSlots(
        query=_topic_query(_strip_quotes(message)),
        start_date_expression=date_expression,
        end_date_expression=date_expression,
    )


def _get_slots(message: str) -> GetEventSlots:
    return GetEventSlots(
        query=_topic_query(message) or _first_quoted(message),
        date_expression=_extract_date(message),
    )


_SHIFT_RE = re.compile(
    r"(?:by\s+)?(an?|\d+)\s*(hour|hours|minute|minutes)\s*(later|earlier)?|"
    r"(later|earlier)\s+by\s+(an?|\d+)\s*(hour|hours|minute|minutes)",
    re.IGNORECASE,
)


def _update_slots(message: str) -> UpdateEventSlots:
    lowered = message.lower()
    slots: dict[str, Any] = {"query": _topic_query(message)}

    reminder = _reminder_slots(message)
    if reminder:
        return UpdateEventSlots(**slots, **reminder)

    rename = re.search(r"rename\s+(?:the\s+)?(\w[\w ]*?)\s+to\s+(.+)$", message, re.IGNORECASE)
    if rename:
        slots["query"] = rename.group(1).strip()
        slots["title"] = rename.group(2).strip()
        return UpdateEventSlots(**slots)

    location = re.search(r"(?:add|change|set)\s+(?:the\s+)?location\s+(?:to\s+)?(.+?)(?:\s+(?:to|of|for)\s+my?\b.*)?$", message, re.IGNORECASE)
    if location:
        slots["location"] = location.group(1).strip()
        return UpdateEventSlots(**slots)

    description = re.search(r"description\s+to\s+(.+)$", message, re.IGNORECASE)
    if description:
        slots["description"] = description.group(1).strip()
        return UpdateEventSlots(**slots)

    if re.search(r"\b(later|earlier|back|delay|push|shift)\b", lowered):
        amount = re.search(r"(an?|one|two|\d+)\s*(hour|minute)", lowered)
        if amount:
            raw = amount.group(1)
            value = 1 if raw in {"a", "an", "one"} else (2 if raw == "two" else int(raw))
            minutes = value * 60 if amount.group(2) == "hour" else value
            if re.search(r"\bearlier\b", lowered):
                minutes = -minutes
            slots["relative_shift_minutes"] = minutes
            return UpdateEventSlots(**slots)

    duration = re.search(r"(\d+)\s*minutes?\s*(?:long)?", lowered)
    if duration and re.search(r"\bmake\b|\blong\b", lowered):
        slots["duration_minutes"] = int(duration.group(1))
        slots["new_time_expression"] = None

    end_time = re.search(r"\bend at\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm))", lowered)
    if end_time:
        slots["new_end_time_expression"] = end_time.group(1)
        return UpdateEventSlots(**slots)

    day_and_time = re.search(
        r"to\s+(tomorrow|today)\s+at\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm))", lowered
    )
    if day_and_time:
        slots["new_date_expression"] = day_and_time.group(1)
        slots["new_time_expression"] = day_and_time.group(2)
        return UpdateEventSlots(**slots)

    target_time = re.search(r"to\s+((?:\d{1,2}(?::\d{2})?\s*(?:am|pm))|noon|midnight)", lowered)
    if target_time:
        slots["new_time_expression"] = target_time.group(1)
        return UpdateEventSlots(**slots)

    target_date = re.search(
        r"to\s+(tomorrow|today|(?:next |this )?"
        r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))",
        lowered,
    )
    if target_date:
        slots["new_date_expression"] = target_date.group(1)
        return UpdateEventSlots(**slots)

    return UpdateEventSlots(**slots)


def _delete_slots(message: str) -> DeleteEventSlots:
    return DeleteEventSlots(
        query=_topic_query(message) or _first_quoted(message),
        date_expression=_extract_date(message),
    )


_YES_RE = re.compile(r"^\s*(yes|yep|yeah|sure|ok(ay)?|confirm|do it|yes please)\b", re.IGNORECASE)
_NO_RE = re.compile(r"^\s*(no|nope|cancel|stop|don't|do not|never mind)\b", re.IGNORECASE)


def _confirmation(message: str) -> ConfirmationReply:
    if _YES_RE.search(message):
        return ConfirmationReply(confirmed=True)
    if _NO_RE.search(message):
        return ConfirmationReply(confirmed=False)
    return ConfirmationReply(needs_clarification=True)


class MockOllamaClient:
    """Drop-in replacement for OllamaClient with deterministic heuristics."""

    model = "mock"

    async def structured(
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        model: str | None = None,
        temperature: float = 0.0,
    ) -> T:
        message = _message_from_prompt(user)
        if schema is ClassificationResult:
            return ClassificationResult(command=_classify(message))  # type: ignore[return-value]
        if schema is CreateEventSlots:
            return _create_slots(message)  # type: ignore[return-value]
        if schema is SearchEventsSlots:
            return _search_slots(message)  # type: ignore[return-value]
        if schema is GetEventSlots:
            return _get_slots(message)  # type: ignore[return-value]
        if schema is UpdateEventSlots:
            slots = _update_slots(message)
            # The real model resolves implied references from context. One recent event
            # is the only case simple enough to stand in for that here.
            if slots.query is None and "E1:" in user and "E2:" not in user:
                slots = slots.model_copy(update={"event_ref": "E1"})
            return slots  # type: ignore[return-value]
        if schema is DeleteEventSlots:
            return _delete_slots(message)  # type: ignore[return-value]
        if schema is ConfirmationReply:
            return _confirmation(message)  # type: ignore[return-value]
        if schema is SingleCallResult:
            command = _classify(message)
            args: dict[str, Any] = {}
            if command == CommandName.CREATE_EVENT:
                args = _create_slots(message).model_dump()
            elif command == CommandName.SEARCH_EVENTS:
                args = _search_slots(message).model_dump()
            elif command == CommandName.GET_EVENT:
                args = _get_slots(message).model_dump()
            elif command == CommandName.UPDATE_EVENT:
                args = _update_slots(message).model_dump()
            elif command == CommandName.DELETE_EVENT:
                args = _delete_slots(message).model_dump()
            return SingleCallResult(command=command, args=args)  # type: ignore[return-value]
        raise AssertionError(f"MockOllamaClient has no handler for {schema.__name__}")

    async def health(self) -> dict[str, Any]:
        return {"ok": True, "models": [self.model]}

    async def aclose(self) -> None:
        return None
