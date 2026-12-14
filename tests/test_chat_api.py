"""Chat endpoints with a fake model and the Postgres store on the test database."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from laia.chat.config import ChatSettings
from laia.chat.router import get_chat_service
from laia.chat.service import ChatService
from laia.chat.store import PostgresChatHistoryStore, get_chat_store
from laia.main import create_app
from laia.services.ollama import ChatChunk, OllamaError
from tests.chat_fakes import FakeChatModel, seed_conversation

HEADERS = {"X-API-Key": "test-api-key"}


@pytest.fixture
def model() -> FakeChatModel:
    return FakeChatModel()


@pytest.fixture
async def chat_client(
    model: FakeChatModel, chat_store: PostgresChatHistoryStore
) -> AsyncIterator[AsyncClient]:
    app = create_app()
    app.dependency_overrides[get_chat_store] = lambda: chat_store
    app.dependency_overrides[get_chat_service] = lambda: ChatService(
        model, chat_store, ChatSettings(_env_file=None, model="chat-model")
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
    body = second.json()
    assert (body["conversation_id"], body["reply"], body["truncated"]) == (
        cid,
        "You said hi.",
        False,
    )
    assert body["reasoning"] is None
    uuid.UUID(body["message_id"])
    uuid.UUID(body["user_message_id"])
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


async def test_message_too_long_for_context_is_413(
    model: FakeChatModel, chat_store: PostgresChatHistoryStore
) -> None:
    # A small window: at the default 16384, even the schema's 32,000-character maximum fits.
    app = create_app()
    app.dependency_overrides[get_chat_service] = lambda: ChatService(
        model,
        chat_store,
        ChatSettings(_env_file=None, context_tokens=8192, max_tokens=4096),
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Within the schema's 32,000 limit but over this 4,096-token prompt budget.
        response = await client.post("/api/chat", json={"message": "m" * 20_000}, headers=HEADERS)

    assert response.status_code == 413
    assert "characters fit" in response.json()["detail"]
    assert model.calls == []


async def test_reasoning_is_returned_with_the_reply(
    chat_client: AsyncClient, model: FakeChatModel
) -> None:
    model.enqueue(ChatChunk(thinking="Let me think."), "42")

    response = await chat_client.post(
        "/api/chat", json={"message": "hi", "think": True}, headers=HEADERS
    )

    assert response.json()["reasoning"] == "Let me think."


class _BrokenStore:
    async def recent_turns(self, conversation_id: str, limit: int):
        raise OperationalError("SELECT", {}, Exception("connection refused"))


async def test_history_failure_is_503_without_calling_the_model(model: FakeChatModel) -> None:
    app = create_app()
    app.dependency_overrides[get_chat_service] = lambda: ChatService(
        model, _BrokenStore(), ChatSettings(_env_file=None)  # type: ignore[arg-type]
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"message": "hi"}, headers=HEADERS)

    assert response.status_code == 503
    assert "connection refused" not in response.text
    assert model.calls == []


# --- conversations ---


async def test_conversation_endpoints_require_api_key(chat_client: AsyncClient) -> None:
    assert (await chat_client.get("/api/chat/conversations")).status_code == 401
    assert (await chat_client.get("/api/chat/conversations/c1")).status_code == 401
    assert (await chat_client.delete("/api/chat/conversations/c1")).status_code == 401


async def test_a_chat_shows_up_in_the_list_and_reads_back(
    chat_client: AsyncClient, model: FakeChatModel
) -> None:
    model.enqueue(ChatChunk(thinking="Hmm."), "Hello!")
    sent = (
        await chat_client.post("/api/chat", json={"message": "hi there"}, headers=HEADERS)
    ).json()
    cid = sent["conversation_id"]

    listed = (await chat_client.get("/api/chat/conversations", headers=HEADERS)).json()
    detail = await chat_client.get(f"/api/chat/conversations/{cid}", headers=HEADERS)

    assert [(c["id"], c["title"]) for c in listed["conversations"]] == [(cid, "hi there")]
    assert listed["next_cursor"] is None
    assert detail.status_code == 200
    messages = detail.json()["messages"]
    assert [(m["id"], m["role"], m["content"], m["reasoning"]) for m in messages] == [
        (sent["user_message_id"], "user", "hi there", None),
        (sent["message_id"], "assistant", "Hello!", "Hmm."),
    ]
    assert messages[1]["model"] == "chat-model"


async def test_list_pages_with_a_cursor(
    chat_client: AsyncClient, chat_store: PostgresChatHistoryStore
) -> None:
    start = datetime(2026, 12, 1, tzinfo=UTC)
    for i in range(5):
        await seed_conversation(
            chat_store, f"c{i}", [("q", "a")], updated_at=start + timedelta(hours=i)
        )

    seen: list[str] = []
    cursor = None
    for _ in range(3):
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = (
            await chat_client.get("/api/chat/conversations", params=params, headers=HEADERS)
        ).json()
        seen += [c["id"] for c in page["conversations"]]
        cursor = page["next_cursor"]

    assert seen == ["c4", "c3", "c2", "c1", "c0"]
    assert cursor is None


@pytest.mark.parametrize("cursor", ["not-a-cursor", "WyJ4Il0", "WyIyMDI2LTEyLTAxIiwgIngiXQ"])
async def test_bad_cursor_is_400(chat_client: AsyncClient, cursor: str) -> None:
    response = await chat_client.get(
        "/api/chat/conversations", params={"cursor": cursor}, headers=HEADERS
    )
    assert response.status_code == 400


@pytest.mark.parametrize("limit", [0, 101])
async def test_list_limit_is_bounded(chat_client: AsyncClient, limit: int) -> None:
    response = await chat_client.get(
        "/api/chat/conversations", params={"limit": limit}, headers=HEADERS
    )
    assert response.status_code == 422


async def test_unknown_conversation_is_404(chat_client: AsyncClient) -> None:
    assert (
        await chat_client.get("/api/chat/conversations/nope", headers=HEADERS)
    ).status_code == 404
    assert (
        await chat_client.delete("/api/chat/conversations/nope", headers=HEADERS)
    ).status_code == 404


async def test_invalid_conversation_id_is_422(chat_client: AsyncClient) -> None:
    response = await chat_client.get("/api/chat/conversations/" + "x" * 65, headers=HEADERS)
    assert response.status_code == 422


async def test_delete_removes_the_conversation(
    chat_client: AsyncClient, chat_store: PostgresChatHistoryStore, model: FakeChatModel
) -> None:
    await seed_conversation(chat_store, "c1", [("hi", "hello")])

    response = await chat_client.delete("/api/chat/conversations/c1", headers=HEADERS)

    assert response.status_code == 204
    assert (
        await chat_client.get("/api/chat/conversations/c1", headers=HEADERS)
    ).status_code == 404
    # Continuing a deleted conversation starts it again with no history.
    model.enqueue("fresh")
    await chat_client.post(
        "/api/chat", json={"message": "again", "conversation_id": "c1"}, headers=HEADERS
    )
    assert [m.role for m in model.calls[0]["messages"]] == ["system", "user"]
