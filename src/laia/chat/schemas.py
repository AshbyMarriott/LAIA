"""Request and response models for the chat API."""

from __future__ import annotations

from pydantic import BaseModel, Field

# Ids are path- and key-safe so a database store can use them as-is.
CONVERSATION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=32_000)
    conversation_id: str | None = Field(default=None, pattern=CONVERSATION_ID_PATTERN)
    # None uses CHAT_THINK. True asks the model to reason first: better on hard
    # questions, roughly 10x slower. The reasoning itself is never returned.
    think: bool | None = None


class ChatResponse(BaseModel):
    conversation_id: str
    reply: str
    # True when the reply hit the output limit (CHAT_MAX_TOKENS) and stops mid-way.
    truncated: bool = False
