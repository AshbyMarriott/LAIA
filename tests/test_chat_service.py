"""ChatService with a fake model and the Postgres store on the test database."""

from __future__ import annotations

import pytest

from laia.chat.budget import ChatInputTooLong
from laia.chat.config import ChatSettings
from laia.chat.service import ChatCompleted, ChatDelta, ChatService, ChatStarted
from laia.chat.store import PostgresChatHistoryStore
from laia.services.ollama import ChatChunk, ChatMessage, OllamaError
from tests.chat_fakes import FakeChatModel


def make_service(
    store: PostgresChatHistoryStore, **settings
) -> tuple[ChatService, FakeChatModel, PostgresChatHistoryStore]:
    model = FakeChatModel()
    defaults = {"model": "chat-model", "system_prompt": "SYS"}
    # _env_file=None: the developer's .env must not change test results.
    service = ChatService(model, store, ChatSettings(_env_file=None, **(defaults | settings)))
    return service, model, store


async def test_stream_yields_started_deltas_completed(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store)
    model.enqueue("Hel", "lo ")

    events = [e async for e in service.stream("hi", "c1")]

    assert events[:3] == [ChatStarted("c1"), ChatDelta("Hel"), ChatDelta("lo ")]
    completed = events[3]
    assert isinstance(completed, ChatCompleted)
    assert (completed.conversation_id, completed.reply, completed.truncated) == (
        "c1",
        "Hello",
        False,
    )
    assert len(events) == 4


async def test_new_conversation_gets_an_id(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store)
    model.enqueue("hello")

    result = await service.reply("hi")

    assert result.conversation_id.startswith("chat_")
    assert result.reply == "hello"


async def test_prompt_is_system_then_history_then_message(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store, history_turns=2)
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


async def test_history_turns_zero_sends_no_history(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store, history_turns=0)
    model.enqueue("a1")
    model.enqueue("a2")

    await service.reply("u1", "c1")
    await service.reply("u2", "c1")

    assert [m.role for m in model.calls[1]["messages"]] == ["system", "user"]


async def test_settings_are_passed_to_the_model(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store, temperature=0.2, max_tokens=123, think=True)
    model.enqueue("ok")

    await service.reply("hi", "c1")

    call = model.calls[0]
    assert call["model"] == "chat-model"
    assert call["temperature"] == 0.2
    assert call["num_predict"] == 123
    assert call["think"] is True


async def test_temperature_defaults_to_none(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store)
    model.enqueue("ok")

    await service.reply("hi", "c1")

    assert model.calls[0]["temperature"] is None


async def test_request_think_overrides_setting(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store, think=False)
    model.enqueue("ok")
    model.enqueue("ok")

    await service.reply("hi", "c1", think=True)
    await service.reply("hi", "c1")

    assert [c["think"] for c in model.calls] == [True, False]


async def test_unset_model_uses_core_ollama_model(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store, model=None)
    model.enqueue("ok")

    await service.reply("hi", "c1")

    # conftest sets OLLAMA_MODEL for tests.
    assert model.calls[0]["model"] == "qwen2.5:7b"


async def test_thinking_is_stored_but_never_in_the_reply_or_the_prompt(
    chat_store: PostgresChatHistoryStore,
) -> None:
    service, model, store = make_service(chat_store)
    model.enqueue(ChatChunk(thinking="secret "), ChatChunk(thinking="reasoning"), "answer")
    model.enqueue("ok")

    events = [e async for e in service.stream("hi", "c1")]
    await service.reply("next", "c1")

    completed = events[-1]
    assert isinstance(completed, ChatCompleted)
    assert completed.reply == "answer"
    assert completed.reasoning == "secret reasoning"
    assert all("secret" not in getattr(e, "text", "") for e in events)
    # The next prompt carries the reply without its reasoning.
    assert all("secret" not in m.content for m in model.calls[1]["messages"])
    detail = await store.get_conversation("c1")
    assert detail is not None
    assert detail.messages[1].reasoning == "secret reasoning"


async def test_reasoning_is_discarded_when_storing_it_is_off(
    chat_store: PostgresChatHistoryStore,
) -> None:
    service, model, store = make_service(chat_store, store_reasoning=False)
    model.enqueue(ChatChunk(thinking="secret reasoning"), "answer")

    result = await service.reply("hi", "c1")

    assert result.reasoning is None
    detail = await store.get_conversation("c1")
    assert detail is not None
    assert [m.reasoning for m in detail.messages] == [None, None]


async def test_reply_without_thinking_has_no_reasoning(
    chat_store: PostgresChatHistoryStore,
) -> None:
    service, model, _ = make_service(chat_store)
    model.enqueue(ChatChunk(thinking="  "), "answer")

    assert (await service.reply("hi", "c1")).reasoning is None


async def test_completed_carries_the_stored_ids_and_model(
    chat_store: PostgresChatHistoryStore,
) -> None:
    service, model, store = make_service(chat_store, model="qwen3.5:9b")
    model.enqueue("hello")

    result = await service.reply("hi", "c1")

    detail = await store.get_conversation("c1")
    assert detail is not None
    assert [m.id for m in detail.messages] == [result.user_message_id, result.message_id]
    assert detail.messages[1].model == "qwen3.5:9b"


async def test_empty_reply_raises_and_records_nothing(chat_store: PostgresChatHistoryStore) -> None:
    service, model, store = make_service(chat_store)
    model.enqueue("  ")

    with pytest.raises(OllamaError, match="empty reply"):
        await service.reply("hi", "c1")
    assert await store.recent_turns("c1", 10) == []


async def test_empty_reply_after_thinking_names_the_budget(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store)
    model.enqueue(ChatChunk(thinking="long reasoning"))

    with pytest.raises(OllamaError, match="CHAT_MAX_TOKENS"):
        await service.reply("hi", "c1")


async def test_failure_mid_stream_records_nothing(chat_store: PostgresChatHistoryStore) -> None:
    service, model, store = make_service(chat_store)
    model.enqueue("partial", OllamaError("connection dropped"))

    with pytest.raises(OllamaError):
        await service.reply("hi", "c1")
    assert await store.recent_turns("c1", 10) == []


async def test_abandoned_stream_records_nothing(chat_store: PostgresChatHistoryStore) -> None:
    service, model, store = make_service(chat_store)
    model.enqueue("one", "two")

    stream = service.stream("hi", "c1")
    async for event in stream:
        if isinstance(event, ChatDelta):
            break
    await stream.aclose()  # type: ignore[attr-defined]

    assert await store.recent_turns("c1", 10) == []


async def test_truncated_reply_is_returned_flagged_and_stored(chat_store: PostgresChatHistoryStore) -> None:
    service, model, store = make_service(chat_store)
    model.enqueue("The answer is", done_reason="length")
    model.enqueue("ok")

    result = await service.reply("hi", "c1")

    assert (result.reply, result.truncated) == ("The answer is", True)
    turns = await store.recent_turns("c1", 10)
    assert [(t.content, t.truncated) for t in turns] == [("hi", False), ("The answer is", True)]
    # The partial reply goes back to the model as context like any other.
    await service.reply("go on", "c1")
    assert model.calls[1]["messages"][2] == ChatMessage("assistant", "The answer is")


async def test_empty_truncated_reply_still_fails(chat_store: PostgresChatHistoryStore) -> None:
    service, model, store = make_service(chat_store)
    model.enqueue(ChatChunk(thinking="reasoning..."), done_reason="length")

    with pytest.raises(OllamaError, match="CHAT_MAX_TOKENS"):
        await service.reply("hi", "c1")
    assert await store.recent_turns("c1", 10) == []


async def test_history_is_trimmed_to_the_prompt_budget(chat_store: PostgresChatHistoryStore) -> None:
    # 1124 of window, 100 for the reply: 1024 for the prompt.
    service, model, _ = make_service(chat_store, context_tokens=1124, max_tokens=100, history_turns=50)
    long_reply = "r" * 1200  # about 408 tokens each
    for _ in range(3):
        model.enqueue(long_reply)
        await service.reply("q", "c1")
    model.enqueue("ok")

    await service.reply("q", "c1")

    sent = model.calls[-1]["messages"]
    # Two exchanges fit; the oldest is dropped.
    assert [m.role for m in sent] == ["system", "user", "assistant", "user", "assistant", "user"]


async def test_message_too_long_fails_before_calling_the_model(chat_store: PostgresChatHistoryStore) -> None:
    service, model, store = make_service(chat_store, context_tokens=1124, max_tokens=100)

    with pytest.raises(ChatInputTooLong):
        await service.reply("m" * 5000, "c1")

    assert model.calls == []
    assert await store.recent_turns("c1", 10) == []


async def test_system_prompt_names_the_model_in_use(chat_store: PostgresChatHistoryStore) -> None:
    service, model, _ = make_service(chat_store, model="qwen3.5:9b", system_prompt="Model: {model}.")
    model.enqueue("ok")

    await service.reply("hi", "c1")

    assert model.calls[0]["messages"][0] == ChatMessage("system", "Model: qwen3.5:9b.")


def test_system_prompt_model_falls_back_to_the_calendar_model() -> None:
    from laia.config import get_settings

    settings = ChatSettings(_env_file=None, model=None, system_prompt="{model}")

    assert settings.rendered_system_prompt() == get_settings().ollama_model


def test_system_prompt_keeps_other_braces() -> None:
    settings = ChatSettings(_env_file=None, model="m", system_prompt='{model} replies {"a": 1}')

    assert settings.rendered_system_prompt() == 'm replies {"a": 1}'


def test_default_system_prompt_names_the_model() -> None:
    prompt = ChatSettings(_env_file=None, model="m").rendered_system_prompt()

    assert "underlying model, m.\n" in prompt
    assert "{model}" not in prompt
