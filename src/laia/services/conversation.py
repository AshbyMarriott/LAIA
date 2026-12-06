"""In-memory conversation state.

Two lifetimes apply. A pending workflow (confirmation, clarification) is short-lived, so a
late "yes" can't act on a stale question. History and recent events last much longer.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from laia.config import get_settings

PendingType = Literal["disambiguation", "confirmation", "slot_clarification"]


# Long enough for prompts to use any budget they want, but bounded for memory.
MAX_STORED_TURNS = 100

_EVENT_REF = re.compile(r"^\s*E(\d+)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class ConversationTurn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class RecentEvent:
    id: str
    label: str


@dataclass
class ConversationState:
    conversation_id: str
    pending_type: PendingType | None = None
    command: str | None = None
    candidate_event_ids: list[str] = field(default_factory=list)
    target_event_id: str | None = None
    event_snapshot: dict[str, Any] | None = None
    pending_slots: dict[str, Any] | None = None
    original_message: str | None = None
    options: list[dict[str, str]] = field(default_factory=list)
    pending_expires_at: float = 0.0
    turns: list[ConversationTurn] = field(default_factory=list)
    recent_events: list[RecentEvent] = field(default_factory=list)
    # The last list shown to the user. "The second one" means a position here, so writes
    # and deletes leave it alone.
    listed_events: list[RecentEvent] = field(default_factory=list)
    expires_at: float = 0.0

    def is_expired(self, now: float | None = None) -> bool:
        return (now or time.time()) >= self.expires_at

    def recent_event_for_ref(self, ref: str) -> RecentEvent | None:
        """Look up a prompt reference such as "E2". Unknown references return None."""
        match = _EVENT_REF.match(ref)
        if match is None:
            return None
        index = int(match.group(1)) - 1
        if 0 <= index < len(self.recent_events):
            return self.recent_events[index]
        return None

    def reset_pending(self) -> None:
        self.pending_type = None
        self.command = None
        self.candidate_event_ids = []
        self.target_event_id = None
        self.event_snapshot = None
        self.pending_slots = None
        self.original_message = None
        self.options = []
        self.pending_expires_at = 0.0


class ConversationStore:
    def __init__(
        self,
        ttl_minutes: int | None = None,
        history_ttl_minutes: int | None = None,
    ) -> None:
        settings = get_settings()
        self._ttl_seconds = (ttl_minutes or settings.conversation_ttl_minutes) * 60
        self._history_ttl_seconds = (
            history_ttl_minutes or settings.conversation_history_ttl_minutes
        ) * 60
        self._states: dict[str, ConversationState] = {}
        self._lock = threading.Lock()

    def _purge(self) -> None:
        now = time.time()
        expired = [cid for cid, state in self._states.items() if state.is_expired(now)]
        for cid in expired:
            del self._states[cid]
        for state in self._states.values():
            if state.pending_type is not None and now >= state.pending_expires_at:
                state.reset_pending()

    def get(self, conversation_id: str) -> ConversationState | None:
        with self._lock:
            self._purge()
            state = self._states.get(conversation_id)
            if state is None or state.is_expired():
                self._states.pop(conversation_id, None)
                return None
            return state

    def get_or_create(self, conversation_id: str | None = None) -> ConversationState:
        with self._lock:
            self._purge()
            if conversation_id and conversation_id in self._states:
                state = self._states[conversation_id]
                if not state.is_expired():
                    state.expires_at = time.time() + self._history_ttl_seconds
                    return state
            cid = conversation_id or f"conv_{uuid.uuid4().hex[:12]}"
            state = ConversationState(
                conversation_id=cid,
                expires_at=time.time() + self._history_ttl_seconds,
            )
            self._states[cid] = state
            return state

    def clear_pending(self, conversation_id: str) -> None:
        state = self.get(conversation_id)
        if state is None:
            return
        state.reset_pending()

    def set_pending(
        self,
        conversation_id: str,
        *,
        pending_type: PendingType,
        command: str | None = None,
        candidate_event_ids: list[str] | None = None,
        target_event_id: str | None = None,
        event_snapshot: dict[str, Any] | None = None,
        pending_slots: dict[str, Any] | None = None,
        original_message: str | None = None,
        options: list[dict[str, str]] | None = None,
    ) -> ConversationState:
        state = self.get_or_create(conversation_id)
        state.pending_type = pending_type
        state.command = command
        state.candidate_event_ids = candidate_event_ids or []
        state.target_event_id = target_event_id
        state.event_snapshot = event_snapshot
        state.pending_slots = pending_slots
        state.original_message = original_message
        state.options = options or []
        state.pending_expires_at = time.time() + self._ttl_seconds
        return state

    def record_turn(
        self, conversation_id: str, role: Literal["user", "assistant"], text: str
    ) -> None:
        state = self.get(conversation_id)
        if state is None:
            return
        state.turns.append(ConversationTurn(role=role, text=text))
        del state.turns[:-MAX_STORED_TURNS]

    def remember_events(self, conversation_id: str, events: list[RecentEvent]) -> None:
        """Replace the events a follow-up like "rename it" can refer to."""
        state = self.get(conversation_id)
        if state is not None:
            state.recent_events = list(events)

    def remember_listed(self, conversation_id: str, events: list[RecentEvent]) -> None:
        """Replace the list that "the first one" and "the last one" count through."""
        state = self.get(conversation_id)
        if state is not None:
            state.listed_events = list(events)

    def forget_event(self, conversation_id: str, event_id: str) -> None:
        state = self.get(conversation_id)
        if state is not None:
            state.recent_events = [e for e in state.recent_events if e.id != event_id]


_store: ConversationStore | None = None


def get_conversation_store() -> ConversationStore:
    global _store
    if _store is None:
        _store = ConversationStore()
    return _store
