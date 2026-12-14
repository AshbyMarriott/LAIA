"""Chat settings, read from CHAT_* environment variables and .env.

Kept apart from the core settings so chat can change model or tuning without touching the
calendar assistant. An empty variable counts as unset, so Compose can pass `${CHAT_X:-}`.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from laia.config import get_settings

# The smallest prompt budget worth running with, after reserving max_tokens for the reply.
MIN_PROMPT_TOKENS = 1024

# Placeholder in the system prompt, replaced with the model chat actually uses.
MODEL_PLACEHOLDER = "{model}"

# Adjacent literals: wrap the source anywhere, and the prompt holds exactly what is written,
# with a newline only where "\n" says so.
DEFAULT_SYSTEM_PROMPT = (
    "You are LAIA (Local AI Assistant), a helpful general chat assistant running locally "
    "on the user's self-hosted LAIA app. Ollama runs your underlying model, {model}.\n"
    "Answer clearly and concisely. You can use the messages visible in this conversation. "
    "If you lack information, say so.\n"
    "You have no tools in this mode. For requests to view or change calendar events, "
    "direct the user to the app's Assistant tab."
)


class ChatSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CHAT_",
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        # .env holds every variable, LAIA_API_KEY included. Keep values out of error messages.
        hide_input_in_errors=True,
    )

    # None means the calendar's OLLAMA_MODEL, so only one model needs to stay loaded.
    model: str | None = None
    # None leaves sampling to the model's own defaults, as its publisher tuned them.
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    think: bool = False
    # Must match the Ollama server's OLLAMA_CONTEXT_LENGTH; Compose passes the same value to
    # both. Chat doesn't send its own num_ctx, because a size that differs from the calendar's
    # makes Ollama reload the model on every switch between them.
    context_tokens: int = Field(default=16384, gt=0)
    # Reply budget within the window. Thinking counts against it, so it is much larger than
    # structured calls use. A reply that reaches it is cut off and flagged as truncated.
    max_tokens: int = Field(default=4096, gt=0)
    # Most recent stored turns sent to the model, user and assistant counted separately.
    history_turns: int = Field(default=20, ge=0)
    # Keep each reply's thinking trace in chat history, for "View reasoning" in the app. It is
    # never sent back to the model. Off: reasoning is discarded once the reply is complete.
    store_reasoning: bool = True
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    # Write each request, with its full prompt and reasoning, to a JSONL file. See debug_log.py.
    debug_log: bool = False
    # Relative to the working directory: the repo locally, /app in the container, where
    # Compose mounts ./local/logs. local/ is gitignored.
    debug_log_dir: str = "local/logs/chat"

    @model_validator(mode="after")
    def _leave_room_for_the_prompt(self) -> ChatSettings:
        if self.prompt_budget() < MIN_PROMPT_TOKENS:
            raise ValueError(
                f"CHAT_MAX_TOKENS ({self.max_tokens}) leaves less than {MIN_PROMPT_TOKENS} of "
                f"CHAT_CONTEXT_TOKENS ({self.context_tokens}) for the prompt"
            )
        return self

    def prompt_budget(self) -> int:
        """Tokens available for system prompt, history and message."""
        return self.context_tokens - self.max_tokens

    def resolved_model(self) -> str:
        return self.model or get_settings().ollama_model

    def rendered_system_prompt(self) -> str:
        """The system prompt with {model} filled in. A plain replace, not str.format, so a
        custom CHAT_SYSTEM_PROMPT may contain other braces."""
        return self.system_prompt.replace(MODEL_PLACEHOLDER, self.resolved_model())


@lru_cache
def get_chat_settings() -> ChatSettings:
    return ChatSettings()
