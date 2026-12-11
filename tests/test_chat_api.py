"""POST /api/chat with the service dependency swapped for a fake model."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient

from laia.chat.config import ChatSettings
from laia.chat.router import get_chat_service
from laia.chat.service import ChatService
from laia.chat.store import InMemoryChatHistoryStore
from laia.main import create_app
from laia.services.ollama import OllamaError
from tests.chat_fakes import FakeChatModel

HEADERS = {"X-API-Key": "test-api-key"}


@pytest.fixture
def model() -> FakeChatModel:
    return FakeChatModel()


@pytest.fixture
async def chat_client(model: FakeChatModel) -> AsyncIterator[AsyncClient]:
    # No database: chat doesn't use one, so these tests don't need the engine fixture.
    store = InMemoryChatHistoryStore(ttl_minutes=10)
    app = create_app()
    app.dependency_overrides[get_chat_service] = lambda: ChatService(
        model, store, ChatSettings(_env_file=None, model="chat-model")
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def test_requires_api_key(chat_client: AsyncClient) -> None:
    response = await chat_client.post("/api/chat", json={"message": "hi"})
    assert response.status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {"message": ""},
        {},
        {"message": "hi", "conversation_id": "has spaces"},
        {"message": "hi", "conversation_id": "x" * 65},
    ],
)
async def test_rejects_invalid_requests(chat_client: AsyncClient, body: dict) -> None:
    response = await chat_client.post("/api/chat", json=body, headers=HEADERS)
    assert response.status_code == 422


async def test_reply_and_follow_up_share_history(
    chat_client: AsyncClient, model: FakeChatModel
) -> None:
    model.enqueue("Hello!")
    model.enqueue("You said hi.")

    first = await chat_client.post("/api/chat", json={"message": "hi"}, headers=HEADERS)
    assert first.status_code == 200
    body = first.json()
    assert body["reply"] == "Hello!"
    cid = body["conversation_id"]

    second = await chat_client.post(
        "/api/chat",
        json={"message": "what did I say?", "conversation_id": cid},
        headers=HEADERS,
    )
    assert second.json() == {"conversation_id": cid, "reply": "You said hi.", "truncated": False}
    sent = [(m.role, m.content) for m in model.calls[1]["messages"]]
    assert sent[1:] == [("user", "hi"), ("assistant", "Hello!"), ("user", "what did I say?")]


async def test_think_flag_reaches_the_model(
    chat_client: AsyncClient, model: FakeChatModel
) -> None:
    model.enqueue("ok")
    await chat_client.post("/api/chat", json={"message": "hi", "think": True}, headers=HEADERS)
    assert model.calls[0]["think"] is True


async def test_model_failure_is_502(chat_client: AsyncClient, model: FakeChatModel) -> None:
    model.enqueue(OllamaError("connection refused"))

    response = await chat_client.post("/api/chat", json={"message": "hi"}, headers=HEADERS)

    assert response.status_code == 502
    assert "connection refused" not in response.text


async def test_truncated_reply_is_200_and_flagged(
    chat_client: AsyncClient, model: FakeChatModel
) -> None:
    model.enqueue("Partial ans", done_reason="length")

    response = await chat_client.post("/api/chat", json={"message": "hi"}, headers=HEADERS)

    assert response.status_code == 200
    assert response.json()["reply"] == "Partial ans"
    assert response.json()["truncated"] is True


async def test_message_too_long_for_context_is_413(model: FakeChatModel) -> None:
    # A small window: at the default 16384, even the schema's 32,000-character maximum fits.
    app = create_app()
    app.dependency_overrides[get_chat_service] = lambda: ChatService(
        model,
        InMemoryChatHistoryStore(ttl_minutes=10),
        ChatSettings(_env_file=None, context_tokens=8192, max_tokens=4096),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Within the schema's 32,000 limit but over this 4,096-token prompt budget.
        response = await client.post("/api/chat", json={"message": "m" * 20_000}, headers=HEADERS)

    assert response.status_code == 413
    assert "characters fit" in response.json()["detail"]
    assert model.calls == []
