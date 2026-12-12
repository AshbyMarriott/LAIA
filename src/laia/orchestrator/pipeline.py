"""Two-call NL orchestrator: classify → slot-fill → validate → act."""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from laia.config import Settings, get_settings
from laia.models.event import Event
from laia.orchestrator import prompts
from laia.orchestrator.message_text import (
    clean_title,
    clock_times,
    is_placeholder_title,
    is_reference_only,
    ordinal_reference,
    parse_rename,
    points_at_something,
    quoted_phrases,
    recover_title,
)
from laia.schemas.assistant import (
    ActionResult,
    ChatResponse,
    ClassificationResult,
    CommandName,
    ConfirmationReply,
    CreateEventSlots,
    DeleteEventSlots,
    GetEventSlots,
    PendingDisambiguationOption,
    PendingState,
    SearchEventsSlots,
    UpdateEventSlots,
)
from laia.schemas.events import EventCreate, EventRead, EventUpdate
from laia.schemas.single_call import SingleCallResult
from laia.services.calendar import CalendarService, EventNotFoundError
from laia.services.conversation import (
    ConversationState,
    ConversationStore,
    RecentEvent,
    get_conversation_store,
)
from laia.services.dates import (
    DateResolutionError,
    ResolvedInterval,
    apply_relative_shift,
    is_all_day_phrase,
    is_bare_weekday,
    names_calendar_date,
    resolve_event_bounds,
    resolve_range,
    vague_day_part,
)
from laia.services.formatting import format_clock as _format_clock
from laia.services.formatting import format_day as _format_day
from laia.services.ollama import OllamaClient, OllamaError, get_ollama_client
from laia.services.reminders import ReminderError, describe_reminder, resolve_reminder

logger = logging.getLogger(__name__)

_Slots = TypeVar("_Slots", bound=BaseModel)


def _log_fallback(helper: str, use: str) -> None:
    """Record that code changed an outcome the model left incomplete.

    Search logs for "fallback helper=" to see which helpers earn their keep. This never
    includes message or event text, so it is safe at the default log level.
    """
    logger.info("fallback helper=%s use=%s", helper, use)


def format_event_label(
    *,
    title: str,
    start_at: datetime,
    end_at: datetime,
    timezone: str,
    all_day: bool,
) -> str:
    """Render title plus start/end bounds for assistant replies and search lists."""
    tz = ZoneInfo(timezone)
    start = start_at.astimezone(tz) if start_at.tzinfo else start_at.replace(tzinfo=tz)
    end = end_at.astimezone(tz) if end_at.tzinfo else end_at.replace(tzinfo=tz)

    if all_day:
        start_day = start.date()
        # All-day end_at is an exclusive next-midnight boundary.
        if end.time() == time.min:
            end_day = end.date() - timedelta(days=1)
        else:
            end_day = end.date()
        if end_day <= start_day:
            return f"{title} - {_format_day(start_day)} (all day)"
        return f"{title} - {_format_day(start_day)} – {_format_day(end_day)} (all day)"

    start_part = f"{_format_day(start.date())}, {_format_clock(start)}"
    if start.date() == end.date():
        return f"{title} - {start_part} – {_format_clock(end)}"
    end_part = f"{_format_day(end.date())}, {_format_clock(end)}"
    return f"{title} - {start_part} – {end_part}"


def _format_event_label(event: Event) -> str:
    return format_event_label(
        title=event.title,
        start_at=event.start_at,
        end_at=event.end_at,
        timezone=event.timezone,
        all_day=event.all_day,
    )


def _inclusive_all_day_end(local_end: datetime) -> date:
    """Convert stored exclusive all-day end_at into the inclusive last calendar day."""
    if local_end.time() == time.min:
        return local_end.date() - timedelta(days=1)
    return local_end.date()


def _resolve_update_bounds(
    event: Event,
    *,
    tz_name: str,
    all_day: bool,
    new_date_expression: str | None,
    new_time_expression: str | None,
    new_end_date_expression: str | None,
    new_end_time_expression: str | None,
    duration_minutes: int | None,
    default_duration_minutes: int,
    now: datetime | None = None,
) -> ResolvedInterval:
    """Resolve update date/time patches, preserving unchanged start or end bounds."""
    tz = ZoneInfo(tz_name)
    local_start = event.start_at.astimezone(tz)
    local_end = event.end_at.astimezone(tz)
    has_start_change = bool(new_date_expression or new_time_expression)
    has_end_change = bool(new_end_date_expression or new_end_time_expression)

    # "Tomorrow" counts from today, but "July 20" stays in the event's own year and
    # "end on Monday" means the Monday after the event starts.
    def counts_from_event(expression: str) -> bool:
        return names_calendar_date(expression) or (
            not has_start_change and is_bare_weekday(expression)
        )

    date_expressions = [e for e in (new_date_expression, new_end_date_expression) if e]
    anchor = (
        local_start
        if all(counts_from_event(e) for e in date_expressions)
        else (now or datetime.now(tz))
    )

    if all_day:
        start_expr = new_date_expression or local_start.date().isoformat()
        end_expr = new_end_date_expression or _inclusive_all_day_end(local_end).isoformat()
        return resolve_event_bounds(
            date_expression=start_expr,
            end_date_expression=end_expr,
            all_day=True,
            timezone=tz_name,
            now=anchor,
        )

    # Timed: end-only keeps the existing start clock.
    if has_end_change and not has_start_change:
        return resolve_event_bounds(
            date_expression=local_start.date().isoformat(),
            time_expression=local_start.strftime("%H:%M"),
            end_date_expression=new_end_date_expression or local_end.date().isoformat(),
            end_time_expression=new_end_time_expression or local_end.strftime("%H:%M"),
            timezone=tz_name,
            now=anchor,
        )

    # Timed: start-date-only keeps local clock and duration.
    if (
        new_date_expression
        and not new_time_expression
        and not has_end_change
    ):
        return resolve_event_bounds(
            date_expression=new_date_expression,
            time_expression=local_start.strftime("%H:%M"),
            duration_minutes=duration_minutes
            or int((event.end_at - event.start_at).total_seconds() // 60),
            timezone=tz_name,
            default_duration_minutes=default_duration_minutes,
            now=anchor,
        )

    return resolve_event_bounds(
        date_expression=new_date_expression or local_start.date().isoformat(),
        time_expression=new_time_expression,
        end_date_expression=new_end_date_expression,
        end_time_expression=new_end_time_expression,
        duration_minutes=duration_minutes
        or int((event.end_at - event.start_at).total_seconds() // 60),
        all_day=False,
        timezone=tz_name,
        default_duration_minutes=default_duration_minutes,
        now=anchor,
    )


_SEARCH_QUERY_NOISE = frozenset(
    {
        "a",
        "all",
        "an",
        "any",
        "appointment",
        "appointments",
        "are",
        "calendar",
        "calendars",
        "coming",
        "date",
        "day",
        "do",
        "event",
        "events",
        "find",
        "for",
        "from",
        "have",
        "i",
        "in",
        "is",
        "list",
        "me",
        "meeting",
        "meetings",
        "my",
        "next",
        "occurring",
        "occur",
        "on",
        "please",
        "schedule",
        "schedules",
        "search",
        "session",
        "sessions",
        "show",
        "the",
        "this",
        "through",
        "time",
        "to",
        "today",
        "tomorrow",
        "upcoming",
        "week",
        "what",
        "whats",
        "what's",
    }
)


def _effective_search_query(query: str | None) -> str | None:
    """Drop browse/filler text so date-only searches are not AND-filtered by noise."""
    if query is None:
        return None
    tokens = [
        token
        for token in re.findall(r"[a-z0-9'-]+", query.lower())
        if token not in _SEARCH_QUERY_NOISE
    ]
    if not tokens:
        return None
    return " ".join(tokens)


# Words the search filter drops, but which still pick out real events when they're all the
# user gave us: "Get the meeting" should find meetings.
_EVENT_TYPE_WORDS = frozenset(
    {"appointment", "appointments", "meeting", "meetings", "session", "sessions"}
)


def _locate_query(query: str | None) -> str | None:
    """Reduce a query to words that can identify an event, or None if there are none."""
    if query is None or is_reference_only(query):
        return None
    effective = _effective_search_query(query)
    tokens = effective.split() if effective else []
    tokens = [token for token in tokens if not is_reference_only(token)]
    if tokens:
        return " ".join(tokens)
    raw_tokens = re.findall(r"[a-z0-9'-]+", query.lower())
    generic = [token for token in raw_tokens if token in _EVENT_TYPE_WORDS]
    return " ".join(generic) or None


def _query_in_message(query: str | None, message: str) -> bool:
    """True if the user's own message contains the words that identify the event."""
    search_query = _locate_query(query)
    if search_query is None:
        return False
    words = set(re.findall(r"[a-z0-9'-]+", message.lower()))
    return all(token in words for token in search_query.split())


def _same_text(left: str | None, right: str | None) -> bool:
    return (left or "").strip().casefold() == (right or "").strip().casefold()


def _log_if_reference_only(query: str | None) -> None:
    if query and is_reference_only(query):
        _log_fallback("is_reference_only", "discard_query")


def _update_target_query(query: str | None, message: str) -> str | None:
    """Pick the update's lookup query, repairing a rename's target if the model missed it."""
    _log_if_reference_only(query)
    rename = parse_rename(message)
    if rename is None:
        return query
    if _locate_query(query) and not _same_text(query, rename.new_title):
        return query
    if rename.target:
        _log_fallback("parse_rename", "update_target")
    return rename.target


def _lookup_query(query: str | None, message: str) -> str | None:
    """Pick a get/delete lookup query, falling back to quoted text in the message."""
    _log_if_reference_only(query)
    if _locate_query(query):
        return query
    phrases = quoted_phrases(message)
    if not phrases:
        return None
    _log_fallback("quoted_phrases", "lookup_query")
    return phrases[0]


def _same_clock(first: str, second: str) -> bool:
    """Compare time expressions so "9pm", "9 pm" and "9:00 PM" count as the same."""

    def normalized(text: str) -> str:
        return "".join(text.lower().split()).replace(":00", "").replace(".", "")

    return normalized(first) == normalized(second)


def _drop_echoed_end(slots: UpdateEventSlots) -> UpdateEventSlots:
    """Treat one time in both start and end as a move. No one asks for a zero-length event."""
    start_time, end_time = slots.new_time_expression, slots.new_end_time_expression
    if not (start_time and end_time and _same_clock(start_time, end_time)):
        return slots
    if slots.new_end_date_expression not in (None, slots.new_date_expression):
        return slots
    _log_fallback("drop_echoed_end", "update_time")
    return slots.model_copy(
        update={"new_end_time_expression": None, "new_end_date_expression": None}
    )


def _drop_unchanged(patch: dict[str, Any], event: Event) -> dict[str, Any]:
    """Keep only the fields that would actually change the event."""
    return {key: value for key, value in patch.items() if getattr(event, key) != value}


@dataclass(frozen=True)
class _Candidates:
    items: list[Event]
    total: int
    targeted: bool  # False when nothing in the request identifies an event


_CANDIDATE_LIMIT = 10


_CANCEL_REPLIES = frozenset(
    {
        "cancel",
        "cancelled",
        "canceled",
        "forget it",
        "never mind",
        "nevermind",
        "nm",
        "nope",
        "stop",
    }
)


def _is_cancel_reply(text: str) -> bool:
    return text.strip().lower() in _CANCEL_REPLIES


def _looks_like_time_reply(text: str) -> bool:
    """True for short follow-ups that should fill time_expression."""
    lowered = text.strip().lower()
    if not lowered or is_all_day_phrase(lowered):
        return False
    if re.search(r"\b(noon|midnight)\b", lowered):
        return True
    if re.search(r"\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)", lowered):
        return True
    if re.fullmatch(r"\d{1,2}([:.]?\d{2})?", lowered):
        return True
    # "3pm to 1pm" / "15:00-13:00"
    if re.search(r"\d", lowered) and re.search(r"\b(to|until|til)\b|-", lowered):
        return True
    return False


_TITLE_QUESTION_HINTS = (
    "call this event",
    "call it",
    "name this",
    "name the event",
    "what should i call",
    "what is the title",
    "what's the title",
    "event title",
    "title for",
)
_TITLE_WORD = re.compile(r"\b(?:title|titled|name|named)\b")


def _asks_for_title(question: str | None) -> bool:
    """True when a clarification question asks only for the event's title.

    Known phrasings always count. Otherwise a question that says "title" or "name"
    counts unless it also asks about time, so "What should the title of this event
    be?" counts and "What's the name and start time?" doesn't.
    """
    text = (question or "").strip().lower()
    if any(hint in text for hint in _TITLE_QUESTION_HINTS):
        return True
    if _TITLE_WORD.search(text) is None:
        return False
    return not any(hint in text for hint in _TIME_QUESTION_HINTS)


def _fill_missing_title(slots: CreateEventSlots, message: str) -> CreateEventSlots:
    """Recover a null title from the message and drop any question asking for it."""
    if slots.title and is_placeholder_title(slots.title, message):
        _log_fallback("is_placeholder_title", "discard_title")
        slots = slots.model_copy(update={"title": None})
    if slots.title:
        if slots.needs_clarification and _asks_for_title(slots.clarification_question):
            # The model gave a title and still asked for one; its own title answers it.
            _log_fallback("asks_for_title", "drop_title_question")
            return slots.model_copy(
                update={"needs_clarification": False, "clarification_question": None}
            )
        return slots
    title = recover_title(
        message,
        [
            expression
            for expression in (
                slots.date_expression,
                slots.time_expression,
                slots.end_date_expression,
                slots.end_time_expression,
            )
            if expression
        ],
    )
    if title is None:
        return slots
    update: dict[str, Any] = {"title": title}
    if _asks_for_title(slots.clarification_question):
        update |= {"needs_clarification": False, "clarification_question": None}
    _log_fallback("recover_title", "create_title")
    return slots.model_copy(update=update)


_TIME_QUESTION_HINTS = (
    "time",
    "start",
    "end",
    "when",
    "all day",
    "all-day",
    "allday",
)


def _fill_vague_time(slots: CreateEventSlots, message: str) -> CreateEventSlots:
    """Take the message's own clock time when the model gave only "morning" or no time.

    "Add yoga tomorrow morning at 8am" must not become 9am because the model kept
    "morning" and dropped "8am". Only one unambiguous clock time is used, so a range
    like "8am to 10am" is left for the model's slots or a clarification.
    """
    if slots.all_day or slots.end_time_expression or not slots.date_expression:
        return slots
    if slots.time_expression and vague_day_part(slots.time_expression) is None:
        return slots
    if clock_times(slots.date_expression):
        return slots  # the time is already in the date expression
    times = clock_times(message)
    if len(times) != 1:
        return slots
    update: dict[str, Any] = {"time_expression": times[0]}
    question = (slots.clarification_question or "").lower()
    if slots.needs_clarification and (
        not question or any(hint in question for hint in _TIME_QUESTION_HINTS)
    ):
        update |= {"needs_clarification": False, "clarification_question": None}
    _log_fallback("clock_times", "create_time")
    return slots.model_copy(update=update)


def _is_title_clarification(slots: CreateEventSlots) -> bool:
    """True when the pending create clarification is asking for a title.

    Avoid treating time answers as titles when the model asked for start/end
    while leaving title null.
    """
    if slots.title:
        return False
    question = (slots.clarification_question or "").strip().lower()
    if _asks_for_title(question):
        return True
    if question and any(hint in question for hint in _TIME_QUESTION_HINTS):
        return False
    # Title is the only missing required slot (date + time/all-day already known).
    if slots.date_expression and (slots.time_expression or slots.all_day):
        return True
    return False


def _recent_event(event: Event) -> RecentEvent:
    return RecentEvent(id=str(event.id), label=_format_event_label(event))


def _event_to_snapshot(event: Event) -> dict[str, Any]:
    snapshot = EventRead.model_validate(event).model_dump(mode="json")
    # The model sees the reminder in words. The stored number means something different on
    # timed and all-day events, and a number in context invites the model to echo it back.
    del snapshot["reminder_minutes_before"]
    del snapshot["reminder_at"]
    snapshot["reminder"] = _describe_reminder(event)
    return snapshot


def _describe_reminder(event: Event) -> str:
    return describe_reminder(event.reminder_minutes_before, all_day=event.all_day)


def _wants_reminder(slots: CreateEventSlots | UpdateEventSlots) -> bool:
    return bool(
        slots.reminder_off
        or slots.reminder_time_expression
        or slots.reminder_minutes_before is not None
    )


def _reminder_problem_line(problem: str | None) -> str:
    return f"\nI couldn't set the reminder you asked for. {problem}" if problem else ""


def _reminder_clause(event: Event) -> str:
    # In the sentence, not a "Reminder: ..." line: replies go into the history later prompts
    # see, and a line shaped like a field led the model to copy it into the next patch and
    # miss the event it referred to (conv_create_then_it, qwen3.5:9b).
    if event.reminder_minutes_before is None:
        return "with no reminder"
    return f"with a reminder {_describe_reminder(event)}"


def _reply_created(event: Event, reminder_problem: str | None = None) -> str:
    return (
        f"Created event: {_format_event_label(event)}, {_reminder_clause(event)}."
        f"{_reminder_problem_line(reminder_problem)}"
    )


def _reply_updated(
    event: Event,
    patch: dict[str, Any],
    *,
    reminder_changed: bool = False,
    reminder_problem: str | None = None,
) -> str:
    """Name changed fields that the event label doesn't show."""
    reminder = f", {_reminder_clause(event)}" if reminder_changed else ""
    reply = f"Updated event: {_format_event_label(event)}{reminder}."
    if patch.get("location"):
        reply += f"\nLocation: {event.location}"
    if patch.get("description"):
        reply += f"\nDescription: {event.description}"
    return reply + _reminder_problem_line(reminder_problem)


class Orchestrator:
    def __init__(
        self,
        session: AsyncSession,
        *,
        ollama: OllamaClient | None = None,
        store: ConversationStore | None = None,
        settings: Settings | None = None,
        pipeline: str = "two_call",
    ) -> None:
        self.settings = settings or get_settings()
        self.calendar = CalendarService(session)
        self.ollama = ollama or get_ollama_client(self.settings)
        self.store = store or get_conversation_store()
        self.pipeline = pipeline

    async def handle(self, *, message: str, conversation_id: str | None = None) -> ChatResponse:
        state = self.store.get_or_create(conversation_id)
        text = message.strip()

        try:
            response = await self._route(state, text)
        except OllamaError as exc:
            logger.exception("ollama error")
            return self._response(state, f"The local model is unavailable right now: {exc}")
        except Exception:
            logger.exception("orchestrator failure")
            self.store.clear_pending(state.conversation_id)
            return self._response(state, "Something went wrong while handling that request.")

        # Failed turns aren't recorded, so an outage doesn't become part of the conversation.
        self.store.record_turn(state.conversation_id, "user", text)
        self.store.record_turn(state.conversation_id, "assistant", response.reply)
        return response

    async def _route(self, state: ConversationState, text: str) -> ChatResponse:
        if state.pending_type == "confirmation":
            return await self._handle_confirmation(state, text)
        if state.pending_type == "disambiguation":
            return await self._handle_disambiguation(state, text)
        if state.pending_type == "slot_clarification":
            return await self._handle_slot_clarification(state, text)

        if self.pipeline == "single_call":
            return await self._handle_single_call(state, text)

        classification = await self._ask_model(
            state, prompts.CLASSIFY_SYSTEM, text, ClassificationResult
        )
        command = classification.command
        logger.info("classified command=%s conversation_id=%s", command, state.conversation_id)
        return await self._dispatch(state, text, command)

    async def _ask_model(
        self, state: ConversationState, system: str, message: str, schema: type[_Slots]
    ) -> _Slots:
        """Make a structured call that can see the conversation so far."""
        conversation = prompts.render_conversation(state.turns, state.recent_events)
        return await self.ollama.structured(
            system=system + prompts.CONVERSATION_RULES if conversation else system,
            user=prompts.slots_user_prompt(message, conversation=conversation),
            schema=schema,
        )

    def _remember(self, state: ConversationState, events: list[Event]) -> None:
        self.store.remember_events(state.conversation_id, [_recent_event(e) for e in events])

    def _remember_list(self, state: ConversationState, events: list[Event]) -> None:
        """Record events shown as a list, which ordinals like "the second one" count through."""
        self._remember(state, events)
        self.store.remember_listed(state.conversation_id, [_recent_event(e) for e in events])

    async def _dispatch(
        self, state: ConversationState, text: str, command: CommandName
    ) -> ChatResponse:
        if command == CommandName.NONE:
            return self._response(
                state,
                "I can help with calendar requests: create, find, update, or delete an event.",
            )
        if command == CommandName.MULTI_INTENT:
            return self._response(
                state,
                "I can handle one calendar change at a time. Which one should I do first?",
            )
        if command == CommandName.UNCLEAR:
            return self._response(
                state,
                "I'm not sure what you'd like to do. Try asking me to create, find, update, or delete an event.",
            )
        if command == CommandName.CREATE_EVENT:
            return await self._create_event(state, text)
        if command == CommandName.SEARCH_EVENTS:
            return await self._search_events(state, text)
        if command == CommandName.GET_EVENT:
            return await self._get_event(state, text)
        if command == CommandName.UPDATE_EVENT:
            return await self._update_event(state, text)
        if command == CommandName.DELETE_EVENT:
            return await self._delete_event(state, text)
        return self._response(state, "I couldn't process that request.")

    async def _handle_single_call(self, state: ConversationState, text: str) -> ChatResponse:
        """Bakeoff path: one structured call with command + args."""
        result = await self._ask_model(state, prompts.SINGLE_CALL_SYSTEM, text, SingleCallResult)
        command = result.command
        logger.info("single_call command=%s conversation_id=%s", command, state.conversation_id)

        if command in {CommandName.NONE, CommandName.MULTI_INTENT, CommandName.UNCLEAR}:
            return await self._dispatch(state, text, command)

        schema_map: dict[CommandName, type[BaseModel]] = {
            CommandName.CREATE_EVENT: CreateEventSlots,
            CommandName.SEARCH_EVENTS: SearchEventsSlots,
            CommandName.GET_EVENT: GetEventSlots,
            CommandName.UPDATE_EVENT: UpdateEventSlots,
            CommandName.DELETE_EVENT: DeleteEventSlots,
        }
        slot_schema = schema_map[command]
        fixed_slots = slot_schema.model_validate(result.args)

        class _Fixed:
            def __init__(self, inner: OllamaClient, fixed: Any) -> None:
                self._inner = inner
                self._fixed = fixed
                self._used = False

            async def structured(self, **kwargs: Any) -> Any:
                if not self._used:
                    self._used = True
                    return self._fixed
                return await self._inner.structured(**kwargs)

        original = self.ollama
        self.ollama = _Fixed(original, fixed_slots)  # type: ignore[assignment]
        try:
            return await self._dispatch(state, text, command)
        finally:
            self.ollama = original

    def _response(
        self,
        state: ConversationState,
        reply: str,
        *,
        action: ActionResult | None = None,
        pending: PendingState | None = None,
    ) -> ChatResponse:
        return ChatResponse(
            conversation_id=state.conversation_id,
            reply=reply,
            action=action,
            pending=pending,
        )

    def _ask_create_clarification(
        self,
        state: ConversationState,
        slots: CreateEventSlots,
        question: str,
    ) -> ChatResponse:
        # Persist the question we actually asked so follow-ups can tell title vs time.
        pending_slots = slots.model_dump()
        pending_slots["clarification_question"] = question
        self.store.set_pending(
            state.conversation_id,
            pending_type="slot_clarification",
            command=CommandName.CREATE_EVENT.value,
            pending_slots=pending_slots,
        )
        return self._response(
            state,
            question,
            pending=PendingState(
                type="slot_clarification",
                command="create_event",
                clarification_question=question,
            ),
        )

    async def _finalize_create_from_slots(
        self,
        state: ConversationState,
        slots: CreateEventSlots,
    ) -> ChatResponse:
        if not slots.title:
            return self._ask_create_clarification(
                state,
                slots,
                "What should I call this event?",
            )

        all_day = bool(slots.all_day)
        try:
            bounds = resolve_event_bounds(
                date_expression=slots.date_expression,
                time_expression=slots.time_expression,
                end_date_expression=slots.end_date_expression,
                end_time_expression=slots.end_time_expression,
                duration_minutes=slots.duration_minutes,
                all_day=all_day,
                timezone=slots.timezone or self.settings.laia_timezone,
                default_duration_minutes=self.settings.default_event_duration_minutes,
            )
        except DateResolutionError as exc:
            return self._ask_create_clarification(state, slots, str(exc))

        # A reminder that doesn't fit the event doesn't hold up the event: it keeps the
        # default reminder and the reply says why.
        reminder: dict[str, Any] = {}
        reminder_problem: str | None = None
        if _wants_reminder(slots):
            try:
                reminder["reminder_minutes_before"] = resolve_reminder(
                    minutes=slots.reminder_minutes_before,
                    time_expression=slots.reminder_time_expression,
                    off=slots.reminder_off,
                    all_day=bounds.all_day,
                    start_at=bounds.start_at,
                    timezone=bounds.timezone,
                )
            except ReminderError as exc:
                reminder_problem = str(exc)

        title = clean_title(slots.title) or slots.title
        if title != slots.title.strip():
            _log_fallback("clean_title", "create_title")
        event = await self.calendar.create_event(
            EventCreate(
                title=title,
                description=slots.description,
                location=slots.location,
                start_at=bounds.start_at,
                end_at=bounds.end_at,
                timezone=bounds.timezone,
                all_day=bounds.all_day,
                **reminder,
            )
        )
        self.store.clear_pending(state.conversation_id)
        self._remember(state, [event])
        return self._response(
            state,
            _reply_created(event, reminder_problem),
            action=ActionResult(command="create_event", result={"id": str(event.id)}),
        )

    async def _create_event(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self._ask_model(state, prompts.CREATE_SLOTS_SYSTEM, message, CreateEventSlots)
        slots = _fill_missing_title(slots, message)
        slots = _fill_vague_time(slots, message)
        if slots.needs_clarification:
            question = slots.clarification_question or "What time should I schedule that for?"
            return self._ask_create_clarification(state, slots, question)

        return await self._finalize_create_from_slots(state, slots)

    async def _search_events(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self._ask_model(state, prompts.SEARCH_SLOTS_SYSTEM, message, SearchEventsSlots)
        if slots.needs_clarification:
            question = slots.clarification_question or "What should I search for?"
            return self._response(state, question)

        try:
            start, end = resolve_range(
                start_date_expression=slots.start_date_expression,
                end_date_expression=slots.end_date_expression,
                timezone=slots.timezone or self.settings.laia_timezone,
            )
        except DateResolutionError as exc:
            return self._response(state, str(exc))

        items, total = await self.calendar.search_events(
            query=_effective_search_query(slots.query),
            start=start,
            end=end,
            limit=10,
        )
        if total == 0:
            self.store.remember_listed(state.conversation_id, [])
            return self._response(
                state,
                "I couldn't find any matching events.",
                action=ActionResult(command="search_events", result={"total": 0, "items": []}),
            )

        self._remember_list(state, items)
        lines = [f"Found {total} event(s):"]
        for event in items:
            lines.append(f"- {_format_event_label(event)}")
        return self._response(
            state,
            "\n".join(lines),
            action=ActionResult(
                command="search_events",
                result={
                    "total": total,
                    "items": [{"id": str(e.id), "title": e.title} for e in items],
                },
            ),
        )

    async def _resolve_candidates(
        self,
        *,
        query: str | None,
        date_expression: str | None,
        timezone: str | None,
    ) -> _Candidates:
        """Find events a request refers to. Never widens to "every event" when it's unclear."""
        search_query = _locate_query(query)
        start = end = None
        if date_expression:
            try:
                start, end = resolve_range(
                    start_date_expression=date_expression,
                    end_date_expression=date_expression,
                    timezone=timezone or self.settings.laia_timezone,
                )
            except DateResolutionError:
                start = end = None
        if search_query is None and start is None and end is None:
            return _Candidates(items=[], total=0, targeted=False)
        items, total = await self.calendar.search_events(
            query=search_query,
            start=start,
            end=end,
            limit=_CANDIDATE_LIMIT,
            upcoming_first_at=datetime.now(tz=ZoneInfo("UTC")),
        )
        only_event_type = search_query is not None and all(
            token in _EVENT_TYPE_WORDS for token in search_query.split()
        )
        targeted = bool(items) or start is not None or not only_event_type
        return _Candidates(items=items, total=total, targeted=targeted)

    async def _referenced_event(
        self,
        state: ConversationState,
        event_ref: str | None,
        query: str | None,
        date_expression: str | None,
    ) -> Event | None:
        """Resolve a model's event_ref, ignoring it if it conflicts with what the user named."""
        recent = state.recent_event_for_ref(event_ref) if event_ref else None
        if recent is None:
            return None
        try:
            event = await self.calendar.get_event(uuid.UUID(recent.id))
        except EventNotFoundError:
            self.store.forget_event(state.conversation_id, recent.id)
            return None
        search_query = _locate_query(query)
        if search_query is None:
            return event
        if date_expression:
            return None
        searchable = " ".join(
            part.lower() for part in (event.title, event.description, event.location) if part
        )
        return event if all(token in searchable for token in search_query.split()) else None

    async def _recent_candidates(
        self, state: ConversationState, message: str
    ) -> _Candidates | None:
        """Find recent events the message points at with "it" or "the second one"."""
        ordinal = ordinal_reference(message)
        if ordinal is not None:
            helper = "ordinal_reference"
            try:
                recent = [state.listed_events[ordinal]]
            except IndexError:
                return None
        elif points_at_something(message):
            helper = "points_at_something"
            recent = list(state.recent_events)
        else:
            return None

        items = []
        for entry in recent:
            try:
                items.append(await self.calendar.get_event(uuid.UUID(entry.id)))
            except EventNotFoundError:
                self.store.forget_event(state.conversation_id, entry.id)
        if not items:
            return None
        _log_fallback(helper, "recent_events")
        return _Candidates(items=items, total=len(items), targeted=True)

    async def _find_target(
        self,
        state: ConversationState,
        *,
        message: str,
        query: str | None,
        event_ref: str | None,
        date_expression: str | None,
        timezone: str | None,
    ) -> _Candidates:
        """Locate the event a request means: named events win, then recent references."""
        # Ordinals resolve in code against the list the user saw. The model miscounts, so its
        # reference is ignored, and so is a name or date it took from earlier turns.
        if ordinal_reference(message) is not None:
            event_ref = None
            named = _query_in_message(query, message) or (
                date_expression is not None and date_expression.lower() in message.lower()
            )
            if state.listed_events and not named:
                if _locate_query(query):
                    _log_fallback("ordinal_reference", "discard_model_query")
                found = await self._recent_candidates(state, message)
                return found or _Candidates(items=[], total=0, targeted=False)
        event = await self._referenced_event(state, event_ref, query, date_expression)
        if event is not None:
            return _Candidates(items=[event], total=1, targeted=True)
        found = await self._resolve_candidates(
            query=query,
            date_expression=date_expression,
            timezone=timezone,
        )
        if found.targeted:
            return found
        return await self._recent_candidates(state, message) or found

    def _ask_which_event(
        self,
        state: ConversationState,
        command: str,
        message: str,
        pending_slots: dict[str, Any] | None = None,
    ) -> ChatResponse:
        verb = {
            CommandName.UPDATE_EVENT.value: "change",
            CommandName.DELETE_EVENT.value: "delete",
        }.get(command, "look up")
        question = f"Which event should I {verb}? Tell me its name or date."
        self.store.set_pending(
            state.conversation_id,
            pending_type="slot_clarification",
            command=command,
            pending_slots=pending_slots,
            original_message=message,
        )
        return self._response(
            state,
            question,
            pending=PendingState(
                type="slot_clarification",
                command=command,
                clarification_question=question,
            ),
        )

    def _event_details(self, state: ConversationState, event: Event) -> ChatResponse:
        self.store.clear_pending(state.conversation_id)
        self._remember(state, [event])
        details = (
            f"{_format_event_label(event)}\n"
            f"Location: {event.location or '—'}\n"
            f"Description: {event.description or '—'}\n"
            f"Reminder: {_describe_reminder(event)}"
        )
        return self._response(
            state,
            details,
            action=ActionResult(command="get_event", result={"id": str(event.id)}),
        )

    def _ask_delete_confirmation(self, state: ConversationState, event: Event) -> ChatResponse:
        self._remember(state, [event])
        self.store.set_pending(
            state.conversation_id,
            pending_type="confirmation",
            command=CommandName.DELETE_EVENT.value,
            target_event_id=str(event.id),
            event_snapshot=_event_to_snapshot(event),
        )
        return self._response(
            state,
            f"Delete '{_format_event_label(event)}'? Reply yes or no.",
            pending=PendingState(
                type="confirmation",
                command="delete_event",
                target_event_id=str(event.id),
            ),
        )

    async def _act_on_event(
        self,
        state: ConversationState,
        command: str | None,
        event: Event,
        message: str,
        pending_slots: dict[str, Any] | None,
    ) -> ChatResponse:
        """Continue a get/update/delete now that its target event is known."""
        if command == CommandName.GET_EVENT.value:
            return self._event_details(state, event)
        if command == CommandName.DELETE_EVENT.value:
            return self._ask_delete_confirmation(state, event)
        if command == CommandName.UPDATE_EVENT.value:
            prior = UpdateEventSlots.model_validate(pending_slots or {})
            return await self._apply_update(state, event, message, prior)
        self.store.clear_pending(state.conversation_id)
        return self._response(state, "Okay.")

    async def _get_event(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self._ask_model(state, prompts.GET_SLOTS_SYSTEM, message, GetEventSlots)
        found = await self._find_target(
            state,
            message=message,
            query=_lookup_query(slots.query, message),
            event_ref=slots.event_ref,
            date_expression=slots.date_expression,
            timezone=slots.timezone,
        )
        command = CommandName.GET_EVENT.value
        if not found.targeted:
            return self._ask_which_event(state, command, message)
        if not found.items:
            return self._response(state, "I couldn't find an event matching that.")
        if len(found.items) > 1:
            return self._ask_disambiguation(state, command, found)
        return self._event_details(state, found.items[0])

    async def _update_event(self, state: ConversationState, message: str) -> ChatResponse:
        # Stage 1: locate the target. Stage 2 (_apply_update) extracts the patch with it in context.
        locate = await self._ask_model(state, prompts.UPDATE_SLOTS_SYSTEM, message, UpdateEventSlots)
        found = await self._find_target(
            state,
            message=message,
            query=_update_target_query(locate.query, message),
            event_ref=locate.event_ref,
            date_expression=locate.date_expression,
            timezone=locate.timezone,
        )
        command = CommandName.UPDATE_EVENT.value
        if not found.targeted:
            return self._ask_which_event(state, command, message, locate.model_dump())
        if not found.items:
            return self._response(state, "I couldn't find an event to update.")
        if len(found.items) > 1:
            return self._ask_disambiguation(
                state,
                command,
                found,
                pending_slots=locate.model_dump(),
                original_message=message,
            )

        return await self._apply_update(state, found.items[0], message, locate)

    def _ask_update_details(
        self, state: ConversationState, event: Event, question: str
    ) -> ChatResponse:
        """Ask what to change on a known event, giving up if we already asked once."""
        already_asked = (
            state.pending_type == "slot_clarification" and state.target_event_id == str(event.id)
        )
        if already_asked:
            self.store.clear_pending(state.conversation_id)
            return self._response(
                state,
                f"I still couldn't tell what to change, so I left "
                f"'{_format_event_label(event)}' as it is.",
            )
        self.store.set_pending(
            state.conversation_id,
            pending_type="slot_clarification",
            command=CommandName.UPDATE_EVENT.value,
            target_event_id=str(event.id),
        )
        return self._response(
            state,
            question,
            pending=PendingState(
                type="slot_clarification",
                command=CommandName.UPDATE_EVENT.value,
                target_event_id=str(event.id),
                clarification_question=question,
            ),
        )

    async def _apply_update(
        self,
        state: ConversationState,
        event: Event,
        message: str,
        prior_slots: UpdateEventSlots | None = None,
    ) -> ChatResponse:
        snapshot = _event_to_snapshot(event)
        slots = await self.ollama.structured(
            system=prompts.UPDATE_SLOTS_SYSTEM,
            user=prompts.slots_user_prompt(message, context={"current_event": snapshot}),
            schema=UpdateEventSlots,
        )
        # Prefer patch fields from the context-aware call; fall back to prior locate slots.
        if prior_slots is not None:
            merged = prior_slots.model_dump()
            for key, value in slots.model_dump(exclude_unset=True).items():
                # With the event in context, models often echo its current title back.
                if key == "title" and _same_text(value, event.title):
                    continue
                if value is not None and value != [] and value is not False:
                    merged[key] = value
            slots = UpdateEventSlots.model_validate(merged)
        slots = _drop_echoed_end(slots)

        if slots.title:
            cleaned = clean_title(slots.title) or slots.title
            if cleaned != slots.title.strip():
                _log_fallback("clean_title", "update_title")
            slots = slots.model_copy(update={"title": cleaned})

        rename = parse_rename(message)
        if rename and (
            rename.quoted or not slots.title or _same_text(slots.title, event.title)
        ):
            if slots.title != rename.new_title:
                _log_fallback("parse_rename", "update_title")
            slots = slots.model_copy(update={"title": rename.new_title})

        # An all-day event can't become timed without a time, so a bare false is a stray default.
        if (
            slots.all_day is False
            and event.all_day
            and not (slots.new_time_expression or slots.new_end_time_expression)
        ):
            slots = slots.model_copy(update={"all_day": None})

        patch: dict[str, Any] = {}
        if slots.title:
            patch["title"] = slots.title
        if slots.description is not None or slots.clear_description:
            patch["description"] = None if slots.clear_description else slots.description
        if slots.location is not None or slots.clear_location:
            patch["location"] = None if slots.clear_location else slots.location
        if slots.all_day is not None:
            patch["all_day"] = slots.all_day
        if slots.timezone:
            patch["timezone"] = slots.timezone

        tz_name = slots.timezone or event.timezone
        all_day = bool(slots.all_day) if slots.all_day is not None else event.all_day
        has_start_change = bool(slots.new_date_expression or slots.new_time_expression)
        has_end_change = bool(slots.new_end_date_expression or slots.new_end_time_expression)

        if slots.relative_shift_minutes:
            start_at, end_at = apply_relative_shift(
                event.start_at, event.end_at, slots.relative_shift_minutes
            )
            patch["start_at"] = start_at
            patch["end_at"] = end_at
        elif has_start_change or has_end_change:
            try:
                bounds = _resolve_update_bounds(
                    event,
                    tz_name=tz_name,
                    all_day=all_day,
                    new_date_expression=slots.new_date_expression,
                    new_time_expression=slots.new_time_expression,
                    new_end_date_expression=slots.new_end_date_expression,
                    new_end_time_expression=slots.new_end_time_expression,
                    duration_minutes=slots.duration_minutes,
                    default_duration_minutes=self.settings.default_event_duration_minutes,
                )
            except DateResolutionError as exc:
                return self._ask_update_details(state, event, str(exc))
            patch["start_at"] = bounds.start_at
            patch["end_at"] = bounds.end_at
            patch["all_day"] = bounds.all_day
            patch["timezone"] = bounds.timezone
        elif slots.duration_minutes and not all_day:
            # Duration-only change ("make it 90 minutes"): keep start, move end.
            if slots.duration_minutes <= 0:
                return self._response(state, "Duration must be positive.")
            patch["start_at"] = event.start_at
            patch["end_at"] = event.start_at + timedelta(minutes=slots.duration_minutes)

        reminder_problem: str | None = None
        if _wants_reminder(slots):
            try:
                patch["reminder_minutes_before"] = resolve_reminder(
                    minutes=slots.reminder_minutes_before,
                    time_expression=slots.reminder_time_expression,
                    off=slots.reminder_off,
                    all_day=patch.get("all_day", event.all_day),
                    start_at=patch.get("start_at", event.start_at),
                    timezone=patch.get("timezone", event.timezone),
                )
            except ReminderError as exc:
                reminder_problem = str(exc)

        patch = _drop_unchanged(patch, event)
        if not patch and reminder_problem:
            self.store.clear_pending(state.conversation_id)
            self._remember(state, [event])
            return self._response(
                state,
                f"I didn't change the reminder on '{_format_event_label(event)}'. "
                f"{reminder_problem}",
            )
        if not patch and _wants_reminder(slots):
            self.store.clear_pending(state.conversation_id)
            self._remember(state, [event])
            return self._response(
                state,
                f"The reminder on '{event.title}' is already {_describe_reminder(event)}, "
                "so I didn't change anything.",
            )
        if not patch and _same_text(slots.title, event.title):
            self.store.clear_pending(state.conversation_id)
            self._remember(state, [event])
            return self._response(
                state, f"It's already called '{event.title}', so I didn't change anything."
            )
        if not patch:
            return self._ask_update_details(
                state,
                event,
                f"I couldn't tell what to change on '{_format_event_label(event)}'. "
                "What should I update?",
            )

        reminder_before = event.reminder_minutes_before
        updated = await self.calendar.update_event(event.id, EventUpdate.model_validate(patch))
        self.store.clear_pending(state.conversation_id)
        self._remember(state, [updated])
        return self._response(
            state,
            _reply_updated(
                updated,
                patch,
                reminder_changed=updated.reminder_minutes_before != reminder_before,
                reminder_problem=reminder_problem,
            ),
            action=ActionResult(command="update_event", result={"id": str(updated.id)}),
        )

    async def _delete_event(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self._ask_model(state, prompts.DELETE_SLOTS_SYSTEM, message, DeleteEventSlots)
        found = await self._find_target(
            state,
            message=message,
            query=_lookup_query(slots.query, message),
            event_ref=slots.event_ref,
            date_expression=slots.date_expression,
            timezone=slots.timezone,
        )
        command = CommandName.DELETE_EVENT.value
        if not found.targeted:
            return self._ask_which_event(state, command, message)
        if not found.items:
            return self._response(state, "I couldn't find an event to delete.")
        if len(found.items) > 1:
            return self._ask_disambiguation(state, command, found)
        return self._ask_delete_confirmation(state, found.items[0])

    def _ask_disambiguation(
        self,
        state: ConversationState,
        command: str,
        found: _Candidates,
        pending_slots: dict[str, Any] | None = None,
        original_message: str | None = None,
    ) -> ChatResponse:
        candidates = found.items
        self._remember_list(state, candidates)
        options = [
            PendingDisambiguationOption(id=str(event.id), label=_format_event_label(event))
            for event in candidates
        ]
        self.store.set_pending(
            state.conversation_id,
            pending_type="disambiguation",
            command=command,
            candidate_event_ids=[str(e.id) for e in candidates],
            pending_slots=pending_slots,
            original_message=original_message,
            options=[opt.model_dump() for opt in options],
        )
        if found.total > len(candidates):
            lines = [
                f"I found {found.total} matching events, so here are the first "
                f"{len(candidates)}. Which one did you mean? If it isn't listed, say cancel "
                "and ask again with more detail."
            ]
        else:
            lines = ["I found multiple matching events. Which one did you mean?"]
        for idx, opt in enumerate(options, start=1):
            lines.append(f"{idx}. {opt.label}")
        return self._response(
            state,
            "\n".join(lines),
            pending=PendingState(type="disambiguation", command=command, options=options),
        )

    async def _handle_confirmation(self, state: ConversationState, message: str) -> ChatResponse:
        reply = await self.ollama.structured(
            system=prompts.CONFIRMATION_SYSTEM,
            user=prompts.slots_user_prompt(
                message,
                context={"pending": "confirmation", "command": state.command, "target": state.target_event_id},
            ),
            schema=ConfirmationReply,
        )
        lowered = message.strip().lower()
        confirmed = reply.confirmed
        if confirmed is None:
            if lowered in {"y", "yes", "yeah", "yep", "confirm", "do it", "delete"}:
                confirmed = True
            elif lowered in {"n", "no", "nope", "cancel", "stop"}:
                confirmed = False

        if confirmed is None or reply.needs_clarification:
            return self._response(
                state,
                "Please reply yes or no.",
                pending=PendingState(
                    type="confirmation",
                    command=state.command,
                    target_event_id=state.target_event_id,
                ),
            )

        if not confirmed:
            self.store.clear_pending(state.conversation_id)
            return self._response(state, "Okay, I cancelled that.")

        if state.command == CommandName.DELETE_EVENT.value and state.target_event_id:
            try:
                await self.calendar.delete_event(uuid.UUID(state.target_event_id))
            except EventNotFoundError:
                self.store.clear_pending(state.conversation_id)
                return self._response(state, "That event no longer exists.")
            event_id = state.target_event_id
            self.store.clear_pending(state.conversation_id)
            self.store.forget_event(state.conversation_id, event_id)
            return self._response(
                state,
                "Deleted the event.",
                action=ActionResult(command="delete_event", result={"id": event_id}),
            )

        self.store.clear_pending(state.conversation_id)
        return self._response(state, "Okay.")

    def _option_id_from_number(self, state: ConversationState, text: str) -> str | None:
        if text.isdigit():
            index = int(text) - 1
            if 0 <= index < len(state.candidate_event_ids):
                return state.candidate_event_ids[index]
        return None

    def _option_id_from_text(self, state: ConversationState, text: str) -> str | None:
        """Match a reply against the options, only if it identifies exactly one."""
        lowered = text.lower()
        if len(lowered) < 3:
            return None
        matches = [
            opt["id"]
            for opt in state.options
            if lowered == opt.get("id", "").lower() or lowered in opt.get("label", "").lower()
        ]
        return matches[0] if len(matches) == 1 else None

    async def _handle_disambiguation(self, state: ConversationState, message: str) -> ChatResponse:
        text = message.strip()
        if _is_cancel_reply(text) or text.lower() in {"no", "none", "neither"}:
            self.store.clear_pending(state.conversation_id)
            return self._response(state, "Okay, I cancelled that.")

        # Resolve what we can in code: a number is never a judgment call for the model.
        if text.isdigit():
            selected_id = self._option_id_from_number(state, text)
        else:
            selected_id = self._option_id_from_text(state, text)
            if not selected_id:
                reply = await self.ollama.structured(
                    system=prompts.CONFIRMATION_SYSTEM,
                    user=prompts.slots_user_prompt(
                        message,
                        context={"pending": "disambiguation", "options": state.options},
                    ),
                    schema=ConfirmationReply,
                )
                choice = (reply.selected_option_id or "").strip()
                selected_id = self._option_id_from_number(state, choice) or choice

        if not selected_id or selected_id not in state.candidate_event_ids:
            return self._response(
                state,
                "Please choose one of the listed options by number or name, or say cancel.",
                pending=PendingState(
                    type="disambiguation",
                    command=state.command,
                    options=[PendingDisambiguationOption(**o) for o in state.options],
                ),
            )

        try:
            event = await self.calendar.get_event(uuid.UUID(selected_id))
        except EventNotFoundError:
            self.store.clear_pending(state.conversation_id)
            return self._response(state, "That event no longer exists.")

        # Patch extraction needs the user's request, not their "1".
        return await self._act_on_event(
            state,
            state.command,
            event,
            state.original_message or message,
            state.pending_slots,
        )

    async def _handle_lookup_follow_up(self, state: ConversationState, message: str) -> ChatResponse:
        """Handle a reply to "which event?" or "what should I update?"."""
        text = message.strip()
        if _is_cancel_reply(text):
            self.store.clear_pending(state.conversation_id)
            return self._response(state, "Okay, I cancelled that.")

        if state.target_event_id:
            try:
                event = await self.calendar.get_event(uuid.UUID(state.target_event_id))
            except EventNotFoundError:
                self.store.clear_pending(state.conversation_id)
                return self._response(state, "That event no longer exists.")
            return await self._apply_update(state, event, text)

        command = state.command or ""
        original_message = state.original_message or text
        pending_slots = state.pending_slots
        phrases = quoted_phrases(text)
        if phrases:
            _log_fallback("quoted_phrases", "which_event_reply")
        found = await self._resolve_candidates(
            query=phrases[0] if phrases else text,
            date_expression=None,
            timezone=None,
        )
        if not found.items:
            # We asked for a name or a date, so try the reply as a date too.
            found = await self._resolve_candidates(
                query=None,
                date_expression=text,
                timezone=None,
            )
        if not found.items:
            found = await self._recent_candidates(state, text) or found
        if not found.items:
            # Not an answer we can use, so it's probably a new request.
            self.store.clear_pending(state.conversation_id)
            return await self._route(state, text)
        if len(found.items) > 1:
            return self._ask_disambiguation(
                state,
                command,
                found,
                pending_slots=pending_slots,
                original_message=original_message,
            )
        return await self._act_on_event(
            state, command, found.items[0], original_message, pending_slots
        )

    async def _handle_slot_clarification(self, state: ConversationState, message: str) -> ChatResponse:
        if state.command in {
            CommandName.GET_EVENT.value,
            CommandName.UPDATE_EVENT.value,
            CommandName.DELETE_EVENT.value,
        }:
            return await self._handle_lookup_follow_up(state, message)

        # Treat the follow-up as completing the original create.
        if state.command == CommandName.CREATE_EVENT.value:
            prior = CreateEventSlots.model_validate(state.pending_slots or {})
            text = message.strip().strip('"').strip("'")

            if _is_cancel_reply(text):
                self.store.clear_pending(state.conversation_id)
                return self._response(state, "Okay, I cancelled that.")

            # Only treat the reply as a title when we asked for a title (or title is
            # the sole missing required slot). Do not steal time answers into title.
            if _is_title_clarification(prior) and text:
                merged = prior.model_dump()
                merged["title"] = text
                merged["needs_clarification"] = False
                merged["clarification_question"] = None
                return await self._finalize_create_from_slots(
                    state,
                    CreateEventSlots.model_validate(merged),
                )

            # All-day follow-up (do not stuff "all day" into time_expression).
            # Title may still be missing; finalize will ask for it next.
            if prior.date_expression and text and is_all_day_phrase(text):
                merged = prior.model_dump()
                merged["all_day"] = True
                merged["time_expression"] = None
                merged["end_time_expression"] = None
                merged["needs_clarification"] = False
                merged["clarification_question"] = None
                return await self._finalize_create_from_slots(
                    state,
                    CreateEventSlots.model_validate(merged),
                )

            # Accept a short time reply without another LLM call. Allow overwrite when a
            # previous bad time_expression left pending slots poisoned. Title may still
            # be missing; finalize will ask for it after times resolve.
            if (
                prior.date_expression
                and not prior.all_day
                and text
                and len(text) <= 40
                and _looks_like_time_reply(text)
            ):
                merged = prior.model_dump()
                merged["time_expression"] = text
                merged["needs_clarification"] = False
                merged["clarification_question"] = None
                return await self._finalize_create_from_slots(
                    state,
                    CreateEventSlots.model_validate(merged),
                )

            # Merge: if user only provides a time, keep prior date/title.
            follow = await self.ollama.structured(
                system=prompts.CREATE_SLOTS_SYSTEM,
                user=prompts.slots_user_prompt(
                    message,
                    context={"previous_slots": prior.model_dump()},
                ),
                schema=CreateEventSlots,
            )
            merged = prior.model_dump()
            for key, value in follow.model_dump().items():
                if value is not None and value != "" and value is not False:
                    merged[key] = value
            if follow.all_day:
                merged["all_day"] = True
                merged["time_expression"] = None
                merged["end_time_expression"] = None
            merged["needs_clarification"] = False
            return await self._finalize_create_from_slots(
                state,
                CreateEventSlots.model_validate(merged),
            )
        # Fallback: clear and reprocess as a fresh message.
        self.store.clear_pending(state.conversation_id)
        return await self._route(state, message.strip())
