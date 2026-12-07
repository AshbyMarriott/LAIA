"""OllamaClient.chat_stream against a mock transport serving NDJSON."""

from __future__ import annotations

import json

import httpx
import pytest

from laia.services.ollama import ChatChunk, ChatMessage, OllamaClient, OllamaError

MESSAGES = [ChatMessage(role="system", content="sys"), ChatMessage(role="user", content="hi")]


def ndjson(*objects: dict) -> bytes:
    return b"".join(json.dumps(o).encode() + b"\n" for o in objects)


async def collect(handler, **kwargs) -> list[ChatChunk]:
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="http://ollama:11434") as client:
        ollama = OllamaClient(client=client, base_url="http://ollama:11434", model="base-model")
        return [c async for c in ollama.chat_stream(messages=MESSAGES, **kwargs)]


async def test_sends_streaming_chat_payload_with_explicit_think() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=ndjson({"message": {"content": "ok"}, "done": True}))

    await collect(handler, model="chat-model", temperature=0.3, num_predict=99)

    assert seen["model"] == "chat-model"
    assert seen["stream"] is True
    # Must be sent even when False: Ollama thinks by default when it is omitted.
    assert seen["think"] is False
    assert "format" not in seen
    assert seen["options"] == {"temperature": 0.3, "num_predict": 99}
    assert seen["messages"] == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]


async def test_falls_back_to_client_model() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=ndjson({"done": True}))

    await collect(handler)
    assert seen["model"] == "base-model"
    # No temperature means the model's own default, so the option is left out.
    assert seen["options"] == {"num_predict": 4096}


async def test_keeps_thinking_separate_from_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=ndjson(
                {"message": {"role": "assistant", "content": "", "thinking": "hmm"}},
                {"message": {"role": "assistant", "content": "Hel"}},
                {"message": {"role": "assistant", "content": "lo"}},
                {
                    "message": {"role": "assistant", "content": ""},
                    "done": True,
                    "done_reason": "length",
                    "prompt_eval_count": 42,
                    "eval_count": 7,
                },
            )
            + b"\n",  # blank lines are skipped
        )

    chunks = await collect(handler, think=True)

    assert [c.thinking for c in chunks] == ["hmm", "", "", ""]
    assert "".join(c.content for c in chunks) == "Hello"
    assert chunks[-1].done is True
    assert chunks[-1].done_reason == "length"
    assert chunks[-1].prompt_tokens == 42
    assert chunks[-1].output_tokens == 7
    assert chunks[0].done_reason is None


async def test_http_error_raises_with_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "model does not support thinking"})

    with pytest.raises(OllamaError, match="does not support thinking"):
        await collect(handler, think=True)


async def test_error_line_mid_stream_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=ndjson({"message": {"content": "par"}}, {"error": "out of memory"})
        )

    with pytest.raises(OllamaError, match="out of memory"):
        await collect(handler)


async def test_malformed_line_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json\n")

    with pytest.raises(OllamaError, match="malformed"):
        await collect(handler)


async def test_connection_error_raises_ollama_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(OllamaError, match="refused"):
        await collect(handler)
