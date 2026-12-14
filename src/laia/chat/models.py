"""Chat history tables. Kept in the chat package so the feature stays self-contained.

Migration: alembic/versions/003_create_chat_history.py. Tests build tables from these models
with create_all, so a change here needs a matching hand-written migration.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from laia.db import Base


class ChatConversationRow(Base):
    __tablename__ = "chat_conversations"
    __table_args__ = (
        # The conversation list: newest first, paged by (updated_at, id).
        Index("ix_chat_conversations_updated_at_id", "updated_at", "id"),
    )

    # The API's conversation_id (CONVERSATION_ID_PATTERN), so existing clients keep working.
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Taken from the first user message by code; no model call.
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # Moves on every exchange. Set explicitly by the store, not by an ORM onupdate.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ChatMessageRow(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="ck_chat_messages_role"),
        CheckConstraint(
            "role = 'assistant' OR (reasoning IS NULL AND model IS NULL AND NOT truncated)",
            name="ck_chat_messages_user_fields",
        ),
        Index("ix_chat_messages_conversation_seq", "conversation_id", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    # Insertion order. Timestamps can tie within a transaction; this can't.
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=True), nullable=False, unique=True
    )
    conversation_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # The model's thinking trace for an assistant reply. Shown on request ("View reasoning"),
    # never sent back to the model. NULL when thinking was off or CHAT_STORE_REASONING=false.
    reasoning: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The reply stopped at CHAT_MAX_TOKENS.
    truncated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    # The model that wrote an assistant reply.
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
