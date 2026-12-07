"""Chat service: builds the prompt, streams the model, records history.

`stream()` is the core and yields events as the reply arrives. `reply()` collects them for
the JSON endpoint, and a streaming endpoint can relay the same events. History is written
only after a complete, non-empty reply, so a failed or abandoned stream leaves no trace.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from laia.chat.budget import estimate_tokens, fit_history
from laia.chat.config import ChatSettings
from laia.chat.store import ChatHistoryStore
from laia.services.ollama import ChatChunk, ChatMessage, OllamaError

logger = logging.getLogger(__name__)


class ChatModel(Protocol):
    def chat_stream(
        self,
        *,
        messages: Sequence[ChatMessage],
        model: str | None = None,
        temperature: float | None = None,
        think: bool = False,
        num_predict: int = 4096,
    ) -> AsyncIterator[ChatChunk]: ...


@dataclass(frozen=True)
class ChatStarted:
    conversation_id: str


@dataclass(frozen=True)
class ChatDelta:
    text: str


@dataclass(frozen=True)
class ChatCompleted:
    conversation_id: str
    reply: str
    # The reply hit CHAT_MAX_TOKENS and was cut off. It is still returned and stored.
    truncated: bool = False


ChatEvent = ChatStarted | ChatDelta | ChatCompleted


def new_conversation_id() -> str:
    return f"chat_{uuid.uuid4().hex[:12]}"


class ChatService:
    def __init__(self, model: ChatModel, store: ChatHistoryStore, settings: ChatSettings) -> None:
        self._model = model
        self._store = store
        self._settings = settings

    async def stream(
        self,
        message: str,
        conversation_id: str | None = None,
        think: bool | None = None,
    ) -> AsyncIterator[ChatEvent]:
        """Yield ChatStarted, then ChatDelta per content piece, then ChatCompleted.

        Raises ChatInputTooLong before calling the model if the message can't fit the context
        window, and OllamaError if the model fails or returns no content.
        """
        cid = conversation_id or new_conversation_id()
        use_think = self._settings.think if think is None else think
        stored = await self._store.recent_turns(cid, self._settings.history_turns)
        history = fit_history(
            stored, self._settings.system_prompt, message, self._settings.prompt_budget()
        )
        messages = [
            ChatMessage(role="system", content=self._settings.system_prompt),
            *(ChatMessage(role=turn.role, content=turn.content) for turn in history),
            ChatMessage(role="user", content=message),
        ]

        started = time.perf_counter()
        yield ChatStarted(conversation_id=cid)
        parts: list[str] = []
        thinking_chars = 0
        final = ChatChunk()
        async for chunk in self._model.chat_stream(
            messages=messages,
            model=self._settings.resolved_model(),
            temperature=self._settings.temperature,
            think=use_think,
            num_predict=self._settings.max_tokens,
        ):
            # Discarded for now. Planned: store it with the reply in database history for a
            # "View reasoning" option, never in the context sent back to the model.
            thinking_chars += len(chunk.thinking)
            if chunk.content:
                parts.append(chunk.content)
                yield ChatDelta(text=chunk.content)
            if chunk.done:
                final = chunk

        truncated = final.done_reason == "length"
        reply = "".join(parts).strip()
        if not reply:
            # Nothing to show, so this fails even when truncated: thinking used the budget.
            detail = "The model returned an empty reply"
            if thinking_chars:
                detail += " (it was still thinking; raise CHAT_MAX_TOKENS)"
            raise OllamaError(detail)

        await self._store.append_exchange(cid, message, reply, truncated=truncated)
        estimated_prompt = sum(estimate_tokens(m.content) for m in messages)
        log = logger.warning if truncated else logger.info
        log(
            "chat_reply conversation_id=%s history_turns=%s history_dropped=%s think=%s "
            "thinking_chars=%s reply_chars=%s done_reason=%s truncated=%s "
            "estimated_prompt_tokens=%s prompt_tokens=%s output_tokens=%s latency_ms=%s",
            cid,
            len(history),
            len(stored) - len(history),
            use_think,
            thinking_chars,
            len(reply),
            final.done_reason,
            truncated,
            estimated_prompt,
            final.prompt_tokens,
            final.output_tokens,
            int((time.perf_counter() - started) * 1000),
        )
        yield ChatCompleted(conversation_id=cid, reply=reply, truncated=truncated)

    async def reply(
        self,
        message: str,
        conversation_id: str | None = None,
        think: bool | None = None,
    ) -> ChatCompleted:
        async for event in self.stream(message, conversation_id, think):
            if isinstance(event, ChatCompleted):
                return event
        raise OllamaError("The chat stream ended without completing")  # pragma: no cover
