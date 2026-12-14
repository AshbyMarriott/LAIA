"""Chat history storage, in Postgres.

`ChatHistoryStore` is the interface the service and router depend on;
`PostgresChatHistoryStore` is the implementation. Each call uses its own short transaction
rather than the request's `get_session`, which would stay open for the whole reply, and a
reply can take minutes.

History is kept until the user deletes it. Reasoning is stored with assistant replies but
`recent_turns`, which feeds the prompt, never selects it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from laia.chat.models import ChatConversationRow, ChatMessageRow
from laia.db import async_session_factory

Role = Literal["user", "assistant"]

# Titles are the first user message, whitespace collapsed and cut to this many characters.
TITLE_MAX_CHARS = 80


@dataclass(frozen=True)
class ChatTurn:
    """A turn as the prompt needs it: no ids, timestamps or reasoning."""

    role: Role
    content: str
    # An assistant reply cut off at CHAT_MAX_TOKENS. Kept, partial, rather than lost.
    truncated: bool = False


@dataclass(frozen=True)
class StoredExchange:
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID


@dataclass(frozen=True)
class ConversationSummary:
    id: str
    title: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class StoredMessage:
    id: uuid.UUID
    role: Role
    content: str
    reasoning: str | None
    truncated: bool
    model: str | None
    created_at: datetime


@dataclass(frozen=True)
class ConversationDetail:
    id: str
    title: str | None
    created_at: datetime
    updated_at: datetime
    messages: list[StoredMessage]


@dataclass(frozen=True)
class ConversationCursor:
    """Position in the conversation list: list conversations older than this one."""

    updated_at: datetime
    id: str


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
        reasoning: str | None = None,
        model: str | None = None,
    ) -> StoredExchange:
        """Record one user message and its reply in one transaction, creating the
        conversation if needed."""
        ...

    async def list_conversations(
        self, limit: int, before: ConversationCursor | None = None
    ) -> list[ConversationSummary]:
        """Up to `limit` conversations, most recently updated first, older than `before`."""
        ...

    async def get_conversation(self, conversation_id: str) -> ConversationDetail | None:
        """The conversation with every message in order, or None if it doesn't exist."""
        ...

    async def delete_conversation(self, conversation_id: str) -> bool:
        """Delete the conversation and its messages. False if it didn't exist."""
        ...


def make_title(message: str) -> str:
    collapsed = " ".join(message.split())
    if len(collapsed) <= TITLE_MAX_CHARS:
        return collapsed
    return collapsed[: TITLE_MAX_CHARS - 1].rstrip() + "…"


class PostgresChatHistoryStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def recent_turns(self, conversation_id: str, limit: int) -> list[ChatTurn]:
        if limit <= 0:
            return []
        # Newest first to apply the limit, then reversed. Never selects reasoning.
        query = (
            select(ChatMessageRow.role, ChatMessageRow.content, ChatMessageRow.truncated)
            .where(ChatMessageRow.conversation_id == conversation_id)
            .order_by(ChatMessageRow.seq.desc())
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(query)).all()
        return [
            ChatTurn(role=_role(row.role), content=row.content, truncated=row.truncated)
            for row in reversed(rows)
        ]

    async def append_exchange(
        self,
        conversation_id: str,
        user_message: str,
        assistant_reply: str,
        *,
        truncated: bool = False,
        reasoning: str | None = None,
        model: str | None = None,
    ) -> StoredExchange:
        upsert = insert(ChatConversationRow).values(
            id=conversation_id, title=make_title(user_message)
        )
        # An existing conversation keeps its title and moves to the top of the list.
        upsert = upsert.on_conflict_do_update(
            index_elements=[ChatConversationRow.id], set_={"updated_at": func.now()}
        )
        user_row = ChatMessageRow(
            id=uuid.uuid4(), conversation_id=conversation_id, role="user", content=user_message
        )
        assistant_row = ChatMessageRow(
            id=uuid.uuid4(),
            conversation_id=conversation_id,
            role="assistant",
            content=assistant_reply,
            reasoning=reasoning,
            truncated=truncated,
            model=model,
        )
        async with self._session_factory() as session, session.begin():
            await session.execute(upsert)
            # Separate flushes, so the identity column numbers them in this order.
            session.add(user_row)
            await session.flush()
            session.add(assistant_row)
            await session.flush()
        return StoredExchange(user_row.id, assistant_row.id)

    async def list_conversations(
        self, limit: int, before: ConversationCursor | None = None
    ) -> list[ConversationSummary]:
        if limit <= 0:
            return []
        query = select(ChatConversationRow).order_by(
            ChatConversationRow.updated_at.desc(), ChatConversationRow.id.desc()
        )
        if before is not None:
            query = query.where(
                tuple_(ChatConversationRow.updated_at, ChatConversationRow.id)
                < tuple_(before.updated_at, before.id)
            )
        async with self._session_factory() as session:
            rows = (await session.scalars(query.limit(limit))).all()
        return [
            ConversationSummary(
                id=row.id, title=row.title, created_at=row.created_at, updated_at=row.updated_at
            )
            for row in rows
        ]

    async def get_conversation(self, conversation_id: str) -> ConversationDetail | None:
        async with self._session_factory() as session:
            conversation = await session.get(ChatConversationRow, conversation_id)
            if conversation is None:
                return None
            messages = (
                await session.scalars(
                    select(ChatMessageRow)
                    .where(ChatMessageRow.conversation_id == conversation_id)
                    .order_by(ChatMessageRow.seq)
                )
            ).all()
        return ConversationDetail(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
            messages=[
                StoredMessage(
                    id=m.id,
                    role=_role(m.role),
                    content=m.content,
                    reasoning=m.reasoning,
                    truncated=m.truncated,
                    model=m.model,
                    created_at=m.created_at,
                )
                for m in messages
            ],
        )

    async def delete_conversation(self, conversation_id: str) -> bool:
        # Messages go with it through ON DELETE CASCADE. A reply still being written for
        # this conversation recreates it, holding just that exchange.
        statement = (
            delete(ChatConversationRow)
            .where(ChatConversationRow.id == conversation_id)
            .returning(ChatConversationRow.id)
        )
        async with self._session_factory() as session, session.begin():
            deleted = (await session.execute(statement)).first()
        return deleted is not None


def _role(value: str) -> Role:
    # The column's check constraint allows only these two.
    return "user" if value == "user" else "assistant"


def get_chat_store() -> ChatHistoryStore:
    """The store for requests. A FastAPI dependency, so tests can bind it to their engine."""
    return PostgresChatHistoryStore(async_session_factory)
