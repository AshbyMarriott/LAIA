"""Chat service: builds the prompt, streams the model, records history.

`stream()` is the core and yields events as the reply arrives. `reply()` collects them for
the JSON endpoint, and a streaming endpoint can relay the same events. History is written
only after a complete, non-empty reply, so a failed or abandoned stream leaves no trace in
it. The debug recorder, by contrast, gets one record per request whatever the outcome.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Protocol

from laia.chat.budget import ChatInputTooLong, estimate_tokens, fit_history
from laia.chat.config import ChatSettings
from laia.chat.debug_log import ChatDebugRecord, ChatRecorder, NullChatRecorder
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
    # Ids of the stored messages. None only in events built by hand.
    user_message_id: uuid.UUID | None = None
    message_id: uuid.UUID | None = None
    # The thinking trace, as stored: None when there was none or CHAT_STORE_REASONING is off.
    reasoning: str | None = None


ChatEvent = ChatStarted | ChatDelta | ChatCompleted


def new_conversation_id() -> str:
    return f"chat_{uuid.uuid4().hex[:12]}"


def _ms_since(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


class ChatService:
    def __init__(
        self,
        model: ChatModel,
        store: ChatHistoryStore,
        settings: ChatSettings,
        recorder: ChatRecorder | None = None,
    ) -> None:
        self._model = model
        self._store = store
        self._settings = settings
        self._recorder = recorder or NullChatRecorder()

    async def stream(
        self,
        message: str,
        conversation_id: str | None = None,
        think: bool | None = None,
    ) -> AsyncGenerator[ChatEvent, None]:
        """Yield ChatStarted, then ChatDelta per content piece, then ChatCompleted.

        Raises ChatInputTooLong before calling the model if the message can't fit the context
        window, and OllamaError if the model fails or returns no content.
        """
        cid = conversation_id or new_conversation_id()
        use_think = self._settings.think if think is None else think
        record = ChatDebugRecord(
            conversation_id=cid,
            message=message,
            model=self._settings.resolved_model(),
            think=use_think,
            temperature=self._settings.temperature,
            max_tokens=self._settings.max_tokens,
            context_tokens=self._settings.context_tokens,
        )
        started = time.perf_counter()
        parts: list[str] = []
        thinking: list[str] = []
        try:
            store_started = time.perf_counter()
            stored = await self._store.recent_turns(cid, self._settings.history_turns)
            record.history_ms = _ms_since(store_started)
            system_prompt = self._settings.rendered_system_prompt()
            history = fit_history(stored, system_prompt, message, self._settings.prompt_budget())
            messages = [
                ChatMessage(role="system", content=system_prompt),
                *(ChatMessage(role=turn.role, content=turn.content) for turn in history),
                ChatMessage(role="user", content=message),
            ]
            record.prompt = [{"role": m.role, "content": m.content} for m in messages]
            record.history_turns = len(history)
            record.history_dropped = len(stored) - len(history)
            record.estimated_prompt_tokens = sum(estimate_tokens(m.content) for m in messages)

            yield ChatStarted(conversation_id=cid)
            final = ChatChunk()
            async for chunk in self._model.chat_stream(
                messages=messages,
                model=record.model,
                temperature=self._settings.temperature,
                think=use_think,
                num_predict=self._settings.max_tokens,
            ):
                # Stored with the reply for "View reasoning" (CHAT_STORE_REASONING), and never
                # part of the context sent back to the model.
                if chunk.thinking:
                    thinking.append(chunk.thinking)
                if chunk.content:
                    parts.append(chunk.content)
                    yield ChatDelta(text=chunk.content)
                if chunk.done:
                    final = chunk

            truncated = final.done_reason == "length"
            record.done_reason = final.done_reason
            record.truncated = truncated
            record.prompt_tokens = final.prompt_tokens
            record.output_tokens = final.output_tokens
            reply = "".join(parts).strip()
            if not reply:
                # Nothing to show, so this fails even when truncated: thinking used the budget.
                detail = "The model returned an empty reply"
                if thinking:
                    detail += " (it was still thinking; raise CHAT_MAX_TOKENS)"
                raise OllamaError(detail)

            reasoning = "".join(thinking).strip() if self._settings.store_reasoning else ""
            store_started = time.perf_counter()
            exchange = await self._store.append_exchange(
                cid,
                message,
                reply,
                truncated=truncated,
                reasoning=reasoning or None,
                model=record.model,
            )
            record.store_ms = _ms_since(store_started)
            record.outcome = "truncated" if truncated else "completed"
            record.latency_ms = _ms_since(started)
            self._log_reply(record, len(reply), sum(map(len, thinking)))
            yield ChatCompleted(
                conversation_id=cid,
                reply=reply,
                truncated=truncated,
                user_message_id=exchange.user_message_id,
                message_id=exchange.assistant_message_id,
                reasoning=reasoning or None,
            )
        except ChatInputTooLong:
            record.outcome = "too_long"
            raise
        except Exception as exc:
            record.outcome = "failed"
            record.error = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            # A client disconnect arrives as GeneratorExit or CancelledError, which aren't
            # Exceptions, so an unfinished request keeps the default outcome "abandoned".
            record.reply = "".join(parts)
            record.thinking = "".join(thinking)
            if record.latency_ms is None:
                record.latency_ms = _ms_since(started)
            self._recorder.record(record)

    def _log_reply(self, record: ChatDebugRecord, reply_chars: int, thinking_chars: int) -> None:
        log = logger.warning if record.truncated else logger.info
        log(
            "chat_reply conversation_id=%s history_turns=%s history_dropped=%s think=%s "
            "thinking_chars=%s reply_chars=%s done_reason=%s truncated=%s "
            "estimated_prompt_tokens=%s prompt_tokens=%s output_tokens=%s latency_ms=%s "
            "history_ms=%s store_ms=%s",
            record.conversation_id,
            record.history_turns,
            record.history_dropped,
            record.think,
            thinking_chars,
            reply_chars,
            record.done_reason,
            record.truncated,
            record.estimated_prompt_tokens,
            record.prompt_tokens,
            record.output_tokens,
            record.latency_ms,
            record.history_ms,
            record.store_ms,
        )

    async def reply(
        self,
        message: str,
        conversation_id: str | None = None,
        think: bool | None = None,
    ) -> ChatCompleted:
        # aclosing: close the stream as soon as it completes, so its debug record is written
        # now rather than whenever the generator is garbage collected.
        async with aclosing(self.stream(message, conversation_id, think)) as events:
            async for event in events:
                if isinstance(event, ChatCompleted):
                    return event
        raise OllamaError("The chat stream ended without completing")  # pragma: no cover
