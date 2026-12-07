"""ChatService with a fake model and the in-memory store."""

from __future__ import annotations

import pytest

from laia.chat.config import ChatSettings
from laia.chat.service import ChatCompleted, ChatDelta, ChatService, ChatStarted
from laia.chat.store import InMemoryChatHistoryStore
from laia.services.ollama import ChatChunk, ChatMessage, OllamaError
from tests.chat_fakes import FakeChatModel


def make_service(**settings) -> tuple[ChatService, FakeChatModel, InMemoryChatHistoryStore]:
    model = FakeChatModel()
    store = InMemoryChatHistoryStore(ttl_minutes=10)
    defaults = {"model": "chat-model", "system_prompt": "SYS"}
    service = ChatService(model, store, ChatSettings(**(defaults | settings)))
    return service, model, store


async def test_stream_yields_started_deltas_completed() -> None:
    service, model, _ = make_service()
    model.enqueue("Hel", "lo ")

    events = [e async for e in service.stream("hi", "c1")]

    assert events == [
        ChatStarted("c1"),
        ChatDelta("Hel"),
        ChatDelta("lo "),
        ChatCompleted("c1", "Hello"),
    ]


async def test_new_conversation_gets_an_id() -> None:
    service, model, _ = make_service()
    model.enqueue("hello")

    result = await service.reply("hi")

    assert result.conversation_id.startswith("chat_")
    assert result.reply == "hello"


async def test_prompt_is_system_then_history_then_message() -> None:
    service, model, _ = make_service(history_turns=2)
    model.enqueue("a1")
    model.enqueue("a2")
    model.enqueue("a3")

    await service.reply("u1", "c1")
    await service.reply("u2", "c1")
    await service.reply("u3", "c1")

    assert model.calls[2]["messages"] == [
        ChatMessage("system", "SYS"),
        ChatMessage("user", "u2"),
        ChatMessage("assistant", "a2"),
        ChatMessage("user", "u3"),
    ]


async def test_history_turns_zero_sends_no_history() -> None:
    service, model, _ = make_service(history_turns=0)
    model.enqueue("a1")
    model.enqueue("a2")

    await service.reply("u1", "c1")
    await service.reply("u2", "c1")

    assert [m.role for m in model.calls[1]["messages"]] == ["system", "user"]


async def test_settings_are_passed_to_the_model() -> None:
    service, model, _ = make_service(temperature=0.2, max_tokens=123, think=True)
    model.enqueue("ok")

    await service.reply("hi", "c1")

    call = model.calls[0]
    assert call["model"] == "chat-model"
    assert call["temperature"] == 0.2
    assert call["num_predict"] == 123
    assert call["think"] is True


async def test_temperature_defaults_to_none() -> None:
    service, model, _ = make_service()
    model.enqueue("ok")

    await service.reply("hi", "c1")

    assert model.calls[0]["temperature"] is None


async def test_request_think_overrides_setting() -> None:
    service, model, _ = make_service(think=False)
    model.enqueue("ok")
    model.enqueue("ok")

    await service.reply("hi", "c1", think=True)
    await service.reply("hi", "c1")

    assert [c["think"] for c in model.calls] == [True, False]


async def test_unset_model_uses_core_ollama_model() -> None:
    service, model, _ = make_service(model=None)
    model.enqueue("ok")

    await service.reply("hi", "c1")

    # conftest sets OLLAMA_MODEL for tests.
    assert model.calls[0]["model"] == "qwen2.5:7b"


async def test_thinking_never_reaches_the_reply() -> None:
    service, model, store = make_service()
    model.enqueue(ChatChunk(thinking="secret reasoning"), "answer")

    events = [e async for e in service.stream("hi", "c1")]

    assert ChatCompleted("c1", "answer") in events
    assert all("secret" not in getattr(e, "text", "") for e in events)
    assert [t.content for t in await store.recent_turns("c1", 10)] == ["hi", "answer"]


async def test_empty_reply_raises_and_records_nothing() -> None:
    service, model, store = make_service()
    model.enqueue("  ")

    with pytest.raises(OllamaError, match="empty reply"):
        await service.reply("hi", "c1")
    assert await store.recent_turns("c1", 10) == []


async def test_empty_reply_after_thinking_names_the_budget() -> None:
    service, model, _ = make_service()
    model.enqueue(ChatChunk(thinking="long reasoning"))

    with pytest.raises(OllamaError, match="CHAT_MAX_TOKENS"):
        await service.reply("hi", "c1")


async def test_failure_mid_stream_records_nothing() -> None:
    service, model, store = make_service()
    model.enqueue("partial", OllamaError("connection dropped"))

    with pytest.raises(OllamaError):
        await service.reply("hi", "c1")
    assert await store.recent_turns("c1", 10) == []


async def test_abandoned_stream_records_nothing() -> None:
    service, model, store = make_service()
    model.enqueue("one", "two")

    stream = service.stream("hi", "c1")
    async for event in stream:
        if isinstance(event, ChatDelta):
            break
    await stream.aclose()  # type: ignore[attr-defined]

    assert await store.recent_turns("c1", 10) == []
