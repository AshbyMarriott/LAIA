"""Chat history storage.

`ChatHistoryStore` is the interface the service depends on. It is async and records a whole
exchange at once, so a database implementation can write both turns in one transaction and
never leave a user turn without its reply. The in-memory store is the first implementation:
history is lost on restart and is per process.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

from laia.chat.config import get_chat_settings

# Bounds memory per conversation. Prompts use far fewer (ChatSettings.history_turns).
MAX_STORED_TURNS = 200


@dataclass(frozen=True)
class ChatTurn:
    role: Literal["user", "assistant"]
    content: str
    # An assistant reply cut off at CHAT_MAX_TOKENS. Kept, partial, rather than lost.
    truncated: bool = False


class ChatHistoryStore(Protocol):
    async def recent_turns(self, conversation_id: str, limit: int) -> list[ChatTurn]:
        """Return up to `limit` most recent turns, oldest first. Unknown ids return []."""
        ...

    async def append_exchange(
        self,
        conversation_id: str,
        user_message: str,
        assistant_reply: str,
        *,
        truncated: bool = False,
    ) -> None:
        """Record one user message and its reply, creating the conversation if needed."""
        ...


@dataclass
class _Conversation:
    expires_at: float
    turns: list[ChatTurn] = field(default_factory=list)


class InMemoryChatHistoryStore:
    def __init__(
        self,
        ttl_minutes: int,
        *,
        max_stored_turns: int = MAX_STORED_TURNS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_seconds = ttl_minutes * 60
        self._max_stored_turns = max_stored_turns
        self._clock = clock
        self._conversations: dict[str, _Conversation] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [cid for cid, c in self._conversations.items() if now >= c.expires_at]
        for cid in expired:
            del self._conversations[cid]

    async def recent_turns(self, conversation_id: str, limit: int) -> list[ChatTurn]:
        if limit <= 0:
            return []
        with self._lock:
            self._purge(self._clock())
            conversation = self._conversations.get(conversation_id)
            if conversation is None:
                return []
            return list(conversation.turns[-limit:])

    async def append_exchange(
        self,
        conversation_id: str,
        user_message: str,
        assistant_reply: str,
        *,
        truncated: bool = False,
    ) -> None:
        with self._lock:
            now = self._clock()
            self._purge(now)
            conversation = self._conversations.setdefault(
                conversation_id, _Conversation(expires_at=0.0)
            )
            conversation.turns.append(ChatTurn(role="user", content=user_message))
            conversation.turns.append(
                ChatTurn(role="assistant", content=assistant_reply, truncated=truncated)
            )
            del conversation.turns[: -self._max_stored_turns]
            conversation.expires_at = now + self._ttl_seconds


_store: InMemoryChatHistoryStore | None = None


def get_chat_store() -> ChatHistoryStore:
    """The process-wide store. Swap the implementation here when history moves to Postgres."""
    global _store
    if _store is None:
        _store = InMemoryChatHistoryStore(get_chat_settings().history_ttl_minutes)
    return _store
