"""Two-call NL orchestrator: classify → slot-fill → validate → act."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from laia.config import Settings, get_settings
from laia.models.event import Event
from laia.orchestrator import prompts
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
from laia.services.conversation import ConversationState, ConversationStore, get_conversation_store
from laia.services.dates import (
    DateResolutionError,
    ResolvedInterval,
    apply_relative_shift,
    is_all_day_phrase,
    resolve_event_bounds,
    resolve_range,
)
from laia.services.ollama import OllamaClient, OllamaError, get_ollama_client

logger = logging.getLogger(__name__)


def _format_day(day: date) -> str:
    return f"{day.strftime('%B')} {day.day}"


def _format_clock(moment: datetime) -> str:
    hour = moment.strftime("%I").lstrip("0") or "12"
    return f"{hour}:{moment.strftime('%M %p')}"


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
) -> ResolvedInterval:
    """Resolve update date/time patches, preserving unchanged start or end bounds."""
    tz = ZoneInfo(tz_name)
    local_start = event.start_at.astimezone(tz)
    local_end = event.end_at.astimezone(tz)
    has_start_change = bool(new_date_expression or new_time_expression)
    has_end_change = bool(new_end_date_expression or new_end_time_expression)

    # Resolve partial patches relative to the event being edited, not the wall
    # clock, so "move the end to July 20" stays within the event's own year.
    anchor = local_start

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

_TIME_QUESTION_HINTS = (
    "time",
    "start",
    "end",
    "when",
    "all day",
    "all-day",
    "allday",
)


def _is_title_clarification(slots: CreateEventSlots) -> bool:
    """True when the pending create clarification is asking for a title.

    Avoid treating time answers as titles when the model asked for start/end
    while leaving title null.
    """
    if slots.title:
        return False
    question = (slots.clarification_question or "").strip().lower()
    if any(hint in question for hint in _TITLE_QUESTION_HINTS):
        return True
    if question and any(hint in question for hint in _TIME_QUESTION_HINTS):
        return False
    # Title is the only missing required slot (date + time/all-day already known).
    if slots.date_expression and (slots.time_expression or slots.all_day):
        return True
    return False


def _event_to_snapshot(event: Event) -> dict[str, Any]:
    return EventRead.model_validate(event).model_dump(mode="json")


def _reply_created(event: Event) -> str:
    return f"Created event: {_format_event_label(event)}."


def _reply_updated(event: Event) -> str:
    return f"Updated event: {_format_event_label(event)}."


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
            if state.pending_type == "confirmation":
                return await self._handle_confirmation(state, text)
            if state.pending_type == "disambiguation":
                return await self._handle_disambiguation(state, text)
            if state.pending_type == "slot_clarification":
                return await self._handle_slot_clarification(state, text)

            if self.pipeline == "single_call":
                return await self._handle_single_call(state, text)

            classification = await self.ollama.structured(
                system=prompts.CLASSIFY_SYSTEM,
                user=prompts.classify_user_prompt(text),
                schema=ClassificationResult,
            )
            command = classification.command
            logger.info("classified command=%s conversation_id=%s", command, state.conversation_id)
            return await self._dispatch(state, text, command)
        except OllamaError as exc:
            logger.exception("ollama error")
            return self._response(state, f"The local model is unavailable right now: {exc}")
        except Exception:
            logger.exception("orchestrator failure")
            return self._response(state, "Something went wrong while handling that request.")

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
        result = await self.ollama.structured(
            system=prompts.SINGLE_CALL_SYSTEM,
            user=prompts.slots_user_prompt(text),
            schema=SingleCallResult,
        )
        command = result.command
        logger.info("single_call command=%s conversation_id=%s", command, state.conversation_id)

        if command in {CommandName.NONE, CommandName.MULTI_INTENT, CommandName.UNCLEAR}:
            return await self._dispatch(state, text, command)

        schema_map = {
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

        event = await self.calendar.create_event(
            EventCreate(
                title=slots.title,
                description=slots.description,
                location=slots.location,
                start_at=bounds.start_at,
                end_at=bounds.end_at,
                timezone=bounds.timezone,
                all_day=bounds.all_day,
            )
        )
        self.store.clear_pending(state.conversation_id)
        return self._response(
            state,
            _reply_created(event),
            action=ActionResult(command="create_event", result={"id": str(event.id)}),
        )

    async def _create_event(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self.ollama.structured(
            system=prompts.CREATE_SLOTS_SYSTEM,
            user=prompts.slots_user_prompt(message),
            schema=CreateEventSlots,
        )
        if slots.needs_clarification:
            question = slots.clarification_question or "What time should I schedule that for?"
            return self._ask_create_clarification(state, slots, question)

        return await self._finalize_create_from_slots(state, slots)

    async def _search_events(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self.ollama.structured(
            system=prompts.SEARCH_SLOTS_SYSTEM,
            user=prompts.slots_user_prompt(message),
            schema=SearchEventsSlots,
        )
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
            return self._response(
                state,
                "I couldn't find any matching events.",
                action=ActionResult(command="search_events", result={"total": 0, "items": []}),
            )

        lines = [f"Found {total} event(s):"]
        for event in items:
            lines.append(f"- {_format_event_label(event)} [{event.id}]")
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
    ) -> list[Event]:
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
        items, _ = await self.calendar.search_events(
            query=_effective_search_query(query),
            start=start,
            end=end,
            limit=10,
        )
        return items

    async def _get_event(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self.ollama.structured(
            system=prompts.GET_SLOTS_SYSTEM,
            user=prompts.slots_user_prompt(message),
            schema=GetEventSlots,
        )
        candidates = await self._resolve_candidates(
            query=slots.query,
            date_expression=slots.date_expression,
            timezone=slots.timezone,
        )
        if not candidates:
            return self._response(state, "I couldn't find an event matching that.")
        if len(candidates) > 1:
            return self._ask_disambiguation(state, CommandName.GET_EVENT.value, candidates)
        event = candidates[0]
        details = (
            f"{_format_event_label(event)}\n"
            f"Location: {event.location or '—'}\n"
            f"Description: {event.description or '—'}"
        )
        return self._response(
            state,
            details,
            action=ActionResult(command="get_event", result={"id": str(event.id)}),
        )

    async def _update_event(self, state: ConversationState, message: str) -> ChatResponse:
        # Stage 1: locate target unless already resolved in pending snapshot flow.
        locate = await self.ollama.structured(
            system=prompts.UPDATE_SLOTS_SYSTEM,
            user=prompts.slots_user_prompt(message),
            schema=UpdateEventSlots,
        )
        candidates = await self._resolve_candidates(
            query=locate.query,
            date_expression=locate.date_expression,
            timezone=locate.timezone,
        )
        if not candidates:
            return self._response(state, "I couldn't find an event to update.")
        if len(candidates) > 1:
            return self._ask_disambiguation(
                state,
                CommandName.UPDATE_EVENT.value,
                candidates,
                pending_slots=locate.model_dump(),
            )

        return await self._apply_update(state, candidates[0], message, locate)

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
                if value is not None and value != [] and value is not False:
                    merged[key] = value
            slots = UpdateEventSlots.model_validate(merged)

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
                return self._response(state, str(exc))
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

        if not patch:
            return self._response(state, "I couldn't tell what to change. What should I update?")

        updated = await self.calendar.update_event(event.id, EventUpdate.model_validate(patch))
        self.store.clear_pending(state.conversation_id)
        return self._response(
            state,
            _reply_updated(updated),
            action=ActionResult(command="update_event", result={"id": str(updated.id)}),
        )

    async def _delete_event(self, state: ConversationState, message: str) -> ChatResponse:
        slots = await self.ollama.structured(
            system=prompts.DELETE_SLOTS_SYSTEM,
            user=prompts.slots_user_prompt(message),
            schema=DeleteEventSlots,
        )
        candidates = await self._resolve_candidates(
            query=slots.query,
            date_expression=slots.date_expression,
            timezone=slots.timezone,
        )
        if not candidates:
            return self._response(state, "I couldn't find an event to delete.")
        if len(candidates) > 1:
            return self._ask_disambiguation(state, CommandName.DELETE_EVENT.value, candidates)

        event = candidates[0]
        self.store.set_pending(
            state.conversation_id,
            pending_type="confirmation",
            command=CommandName.DELETE_EVENT.value,
            target_event_id=str(event.id),
            event_snapshot=_event_to_snapshot(event),
        )
        label = _format_event_label(event)
        return self._response(
            state,
            f"Delete '{label}'? Reply yes or no.",
            pending=PendingState(
                type="confirmation",
                command="delete_event",
                target_event_id=str(event.id),
            ),
        )

    def _ask_disambiguation(
        self,
        state: ConversationState,
        command: str,
        candidates: list[Event],
        pending_slots: dict[str, Any] | None = None,
    ) -> ChatResponse:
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
            options=[opt.model_dump() for opt in options],
        )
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
            return self._response(
                state,
                "Deleted the event.",
                action=ActionResult(command="delete_event", result={"id": event_id}),
            )

        self.store.clear_pending(state.conversation_id)
        return self._response(state, "Okay.")

    async def _handle_disambiguation(self, state: ConversationState, message: str) -> ChatResponse:
        reply = await self.ollama.structured(
            system=prompts.CONFIRMATION_SYSTEM,
            user=prompts.slots_user_prompt(
                message,
                context={"pending": "disambiguation", "options": state.options},
            ),
            schema=ConfirmationReply,
        )
        selected_id = reply.selected_option_id
        if not selected_id:
            # Allow "1" / "2" style answers.
            stripped = message.strip()
            if stripped.isdigit():
                idx = int(stripped) - 1
                if 0 <= idx < len(state.candidate_event_ids):
                    selected_id = state.candidate_event_ids[idx]
            else:
                lowered = stripped.lower()
                for opt in state.options:
                    if lowered in opt.get("label", "").lower() or lowered == opt.get("id", "").lower():
                        selected_id = opt["id"]
                        break

        if not selected_id or selected_id not in state.candidate_event_ids:
            return self._response(
                state,
                "Please choose one of the listed options by number or name.",
                pending=PendingState(
                    type="disambiguation",
                    command=state.command,
                    options=[PendingDisambiguationOption(**o) for o in state.options],
                ),
            )

        command = state.command
        pending_slots = state.pending_slots
        try:
            event = await self.calendar.get_event(uuid.UUID(selected_id))
        except EventNotFoundError:
            self.store.clear_pending(state.conversation_id)
            return self._response(state, "That event no longer exists.")

        if command == CommandName.GET_EVENT.value:
            self.store.clear_pending(state.conversation_id)
            details = (
                f"{_format_event_label(event)}\n"
                f"Location: {event.location or '—'}\n"
                f"Description: {event.description or '—'}"
            )
            return self._response(
                state,
                details,
                action=ActionResult(command="get_event", result={"id": str(event.id)}),
            )

        if command == CommandName.DELETE_EVENT.value:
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

        if command == CommandName.UPDATE_EVENT.value:
            prior = UpdateEventSlots.model_validate(pending_slots or {})
            # Re-run patch extraction with selected event context using original pending slots message context.
            return await self._apply_update(state, event, message, prior)

        self.store.clear_pending(state.conversation_id)
        return self._response(state, "Okay.")

    async def _handle_slot_clarification(self, state: ConversationState, message: str) -> ChatResponse:
        # Treat the follow-up as completing the original create (MVP: create only).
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
        return await self.handle(message=message, conversation_id=state.conversation_id)
