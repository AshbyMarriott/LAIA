"""Chat settings, read from CHAT_* environment variables and .env.

Kept apart from the core settings so chat can change model or tuning without touching the
calendar assistant. An empty variable counts as unset, so Compose can pass `${CHAT_X:-}`.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from laia.config import get_settings

DEFAULT_SYSTEM_PROMPT = (
    "You are LAIA, a helpful assistant running locally on the user's own machine. "
    "Answer clearly and concisely. If you don't know something, say so rather than guessing."
)


class ChatSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CHAT_",
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # None means the calendar's OLLAMA_MODEL, so only one model needs to stay loaded.
    model: str | None = None
    # None leaves sampling to the model's own defaults, as its publisher tuned them.
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    think: bool = False
    # Thinking tokens count against this too, so it is much larger than structured calls use.
    max_tokens: int = Field(default=4096, gt=0)
    # Most recent stored turns sent to the model, user and assistant counted separately.
    history_turns: int = Field(default=20, ge=0)
    history_ttl_minutes: int = Field(default=720, gt=0)
    system_prompt: str = DEFAULT_SYSTEM_PROMPT

    def resolved_model(self) -> str:
        return self.model or get_settings().ollama_model


@lru_cache
def get_chat_settings() -> ChatSettings:
    return ChatSettings()
