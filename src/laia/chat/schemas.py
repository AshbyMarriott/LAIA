"""Request and response models for the chat API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# Ids are path- and key-safe, and the chat_conversations primary key holds them as-is.
CONVERSATION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=32_000)
    conversation_id: str | None = Field(default=None, pattern=CONVERSATION_ID_PATTERN)
    # None uses CHAT_THINK. True asks the model to reason first: better on hard
    # questions, roughly 10x slower.
    think: bool | None = None


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str
    # True when the reply hit the output limit (CHAT_MAX_TOKENS) and stops mid-way.
    truncated: bool = False
    # Stable ids of the stored user message and this reply.
    user_message_id: uuid.UUID
    message_id: uuid.UUID
    # The model's thinking, for "View reasoning". Null when it didn't think or
    # CHAT_STORE_REASONING is off. Never sent back to the model as context.
    reasoning: str | None = None


class ConversationSummaryOut(BaseModel):
    id: str
    # From the first message. Null only if a conversation somehow has none.
    title: str | None
    created_at: datetime
    updated_at: datetime


class ConversationListOut(BaseModel):
    conversations: list[ConversationSummaryOut]
    # Pass as `cursor` for the next, older page. Null on the last page.
    next_cursor: str | None = None


class MessageOut(BaseModel):
    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    reasoning: str | None
    truncated: bool
    # The model that wrote an assistant reply; null for user messages.
    model: str | None
    created_at: datetime


class ConversationOut(ConversationSummaryOut):
    messages: list[MessageOut]
