"""Chat debug log: what the service records per request, and the JSONL file recorder."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from laia.chat.budget import ChatInputTooLong
from laia.chat.config import ChatSettings
from laia.chat.debug_log import ChatDebugRecord, JsonlChatRecorder
from laia.chat.service import ChatDelta, ChatService
from laia.chat.store import PostgresChatHistoryStore
from laia.logging_config import request_id_var
from laia.services.ollama import ChatChunk, OllamaError
from tests.chat_fakes import FakeChatModel, MemoryRecorder


def make_service(
    chat_store: PostgresChatHistoryStore, **settings
) -> tuple[ChatService, FakeChatModel, MemoryRecorder]:
    model = FakeChatModel()
    recorder = MemoryRecorder()
    defaults = {"model": "chat-model", "system_prompt": "SYS"}
    service = ChatService(
        model,
        chat_store,
        ChatSettings(_env_file=None, **(defaults | settings)),
        recorder,
    )
    return service, model, recorder


# --- what the service records ---


async def test_completed_request_records_prompt_reasoning_and_tokens(chat_store: PostgresChatHistoryStore) -> None:
    service, model, recorder = make_service(chat_store, think=True, temperature=0.4)
    model.enqueue("first")
    model.enqueue(
        ChatChunk(thinking="let me "),
        ChatChunk(thinking="think"),
        "Ans",
        "wer",
        ChatChunk(done=True, done_reason="stop", prompt_tokens=50, output_tokens=9),
    )

    await service.reply("q1", "c1")
    await service.reply("q2", "c1")

    assert len(recorder.records) == 2
    r = recorder.records[1]
    assert r.outcome == "completed"
    assert r.conversation_id == "c1"
    assert r.message == "q2"
    assert (r.model, r.think, r.temperature) == ("chat-model", True, 0.4)
    assert r.prompt == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "first"},
        {"role": "user", "content": "q2"},
    ]
    assert (r.history_turns, r.history_dropped) == (2, 0)
    assert r.reply == "Answer"
    assert r.thinking == "let me think"
    assert (r.done_reason, r.prompt_tokens, r.output_tokens) == ("stop", 50, 9)
    assert r.estimated_prompt_tokens is not None
    assert r.latency_ms is not None
    assert r.history_ms is not None and r.store_ms is not None
    assert r.error is None


async def test_truncated_request_is_recorded_as_truncated(chat_store: PostgresChatHistoryStore) -> None:
    service, model, recorder = make_service(chat_store)
    model.enqueue("Partial", done_reason="length")

    await service.reply("hi", "c1")

    assert recorder.records[0].outcome == "truncated"
    assert recorder.records[0].truncated is True
    assert recorder.records[0].reply == "Partial"


async def test_too_long_is_recorded_without_calling_the_model(chat_store: PostgresChatHistoryStore) -> None:
    service, model, recorder = make_service(chat_store, context_tokens=1124, max_tokens=100)

    with pytest.raises(ChatInputTooLong):
        await service.reply("m" * 5000, "c1")

    [r] = recorder.records
    assert r.outcome == "too_long"
    assert r.prompt == []
    assert model.calls == []


async def test_failure_records_the_error_and_partial_reply(chat_store: PostgresChatHistoryStore) -> None:
    service, model, recorder = make_service(chat_store)
    model.enqueue("half a ", OllamaError("connection dropped"))

    with pytest.raises(OllamaError):
        await service.reply("hi", "c1")

    [r] = recorder.records
    assert r.outcome == "failed"
    assert r.error == "OllamaError: connection dropped"
    assert r.reply == "half a "


async def test_empty_reply_records_the_reasoning_that_used_the_budget(chat_store: PostgresChatHistoryStore) -> None:
    service, model, recorder = make_service(chat_store)
    model.enqueue(ChatChunk(thinking="endless reasoning"), done_reason="length")

    with pytest.raises(OllamaError):
        await service.reply("hi", "c1")

    [r] = recorder.records
    assert r.outcome == "failed"
    assert r.thinking == "endless reasoning"
    assert r.done_reason == "length"


async def test_abandoned_stream_is_recorded_as_abandoned(chat_store: PostgresChatHistoryStore) -> None:
    service, model, recorder = make_service(chat_store)
    model.enqueue("one", "two")

    stream = service.stream("hi", "c1")
    async for event in stream:
        if isinstance(event, ChatDelta):
            break
    assert recorder.records == []  # still open
    await stream.aclose()  # type: ignore[attr-defined]

    [r] = recorder.records
    assert r.outcome == "abandoned"
    assert r.reply == "one"


async def test_no_recorder_means_nothing_is_recorded(chat_store: PostgresChatHistoryStore) -> None:
    model = FakeChatModel()
    model.enqueue("ok")
    service = ChatService(
        model, chat_store, ChatSettings(_env_file=None)
    )
    assert (await service.reply("hi", "c1")).reply == "ok"


# --- the file recorder ---


def record(**overrides) -> ChatDebugRecord:
    base = {
        "conversation_id": "c1",
        "message": "héllo",
        "model": "m",
        "think": False,
        "temperature": None,
        "max_tokens": 10,
        "context_tokens": 100,
    }
    return ChatDebugRecord(**(base | overrides))


def test_file_recorder_appends_json_lines_dated_in_local_time(tmp_path: Path) -> None:
    # 03:00 UTC on Dec 7 is still Dec 6 in Chicago.
    instant = datetime(2026, 12, 7, 3, 0, tzinfo=UTC)
    recorder = JsonlChatRecorder(
        tmp_path / "chat", "America/Chicago", clock=lambda tz: instant.astimezone(tz)
    )
    token = request_id_var.set("req123")
    try:
        recorder.record(record(outcome="completed"))
        recorder.record(record(outcome="failed", error="boom"))
    finally:
        request_id_var.reset(token)

    path = tmp_path / "chat" / "chat-2026-12-06.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [line["outcome"] for line in lines] == ["completed", "failed"]
    assert lines[0]["ts"] == "2026-12-06T21:00:00-06:00"
    assert lines[0]["request_id"] == "req123"
    assert lines[0]["message"] == "héllo"  # kept readable, not \\u-escaped
    assert "héllo" in path.read_text(encoding="utf-8")


def test_file_recorder_never_raises(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    recorder = JsonlChatRecorder(
        blocker, "UTC", clock=lambda tz: datetime(2026, 1, 1, tzinfo=ZoneInfo("UTC"))
    )

    recorder.record(record())
    recorder.record(record())

    failures = [r for r in caplog.records if "debug log write failed" in r.getMessage()]
    assert len(failures) == 1  # warned once, not per request
