"""Fake chat model for chat tests. Separate from fakes.py, which serves the calendar."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import update

from laia.chat.debug_log import ChatDebugRecord
from laia.chat.models import ChatConversationRow
from laia.chat.store import PostgresChatHistoryStore
from laia.services.ollama import ChatChunk, ChatMessage


class FakeChatModel:
    """Queue of scripted replies. Each reply is a list of chunks, or an exception to raise
    after any chunks listed before it."""

    def __init__(self) -> None:
        self.replies: list[list[ChatChunk | Exception]] = []
        self.calls: list[dict[str, Any]] = []

    def enqueue(
        self, *pieces: str | ChatChunk | Exception, done_reason: str = "stop"
    ) -> None:
        """Script one reply. It ends with a done chunk unless the pieces include one."""
        items = [ChatChunk(content=p) if isinstance(p, str) else p for p in pieces]
        if not any(isinstance(i, ChatChunk) and i.done for i in items):
            items.append(ChatChunk(done=True, done_reason=done_reason))
        self.replies.append(items)

    async def chat_stream(
        self,
        *,
        messages: Sequence[ChatMessage],
        model: str | None = None,
        temperature: float | None = None,
        think: bool = False,
        num_predict: int = 4096,
    ) -> AsyncIterator[ChatChunk]:
        self.calls.append(
            {
                "messages": list(messages),
                "model": model,
                "temperature": temperature,
                "think": think,
                "num_predict": num_predict,
            }
        )
        if not self.replies:
            raise AssertionError("FakeChatModel has no queued reply")
        for item in self.replies.pop(0):
            if isinstance(item, Exception):
                raise item
            yield item


class MemoryRecorder:
    """Keeps debug records in a list instead of writing files."""

    def __init__(self) -> None:
        self.records: list[ChatDebugRecord] = []

    def record(self, entry: ChatDebugRecord) -> None:
        self.records.append(entry)


async def seed_conversation(
    store: PostgresChatHistoryStore,
    conversation_id: str,
    exchanges: Sequence[tuple[str, str]],
    *,
    updated_at: datetime | None = None,
) -> None:
    """Store (user, reply) pairs through the real append_exchange. `updated_at` pins the
    conversation's position in the list, which quick successive writes could tie."""
    for user_message, reply in exchanges:
        await store.append_exchange(conversation_id, user_message, reply)
    if updated_at is not None:
        async with store._session_factory() as session, session.begin():
            await session.execute(
                update(ChatConversationRow)
                .where(ChatConversationRow.id == conversation_id)
                .values(updated_at=updated_at)
            )
