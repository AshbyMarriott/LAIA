"""General chat endpoints: send a message, and list, read or delete stored conversations."""

from __future__ import annotations

import base64
import binascii
import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from sqlalchemy.exc import SQLAlchemyError

from laia.api.auth import require_api_key
from laia.chat.budget import ChatInputTooLong
from laia.chat.config import get_chat_settings
from laia.chat.debug_log import get_chat_recorder
from laia.chat.schemas import (
    CONVERSATION_ID_PATTERN,
    ChatRequest,
    ChatResponse,
    ConversationListOut,
    ConversationOut,
    ConversationSummaryOut,
    MessageOut,
)
from laia.chat.service import ChatService
from laia.chat.store import ChatHistoryStore, ConversationCursor, get_chat_store
from laia.services.ollama import OllamaError, get_ollama_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"], dependencies=[Depends(require_api_key)])

HISTORY_UNAVAILABLE = "Chat history is unavailable. Check the database."
ConversationId = Path(pattern=CONVERSATION_ID_PATTERN)


async def get_chat_service(
    store: ChatHistoryStore = Depends(get_chat_store),
) -> AsyncIterator[ChatService]:
    client = get_ollama_client()
    try:
        yield ChatService(client, store, get_chat_settings(), get_chat_recorder())
    finally:
        await client.aclose()


@router.post("", response_model=ChatResponse)
async def chat(
    payload: ChatRequest,
    service: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    try:
        result = await service.reply(payload.message, payload.conversation_id, payload.think)
    except ChatInputTooLong as exc:
        raise HTTPException(
            # Literal: the constant's name differs across the Starlette versions we allow.
            status_code=413,
            detail=(
                "Message too long for the chat model's context window; "
                f"about {exc.max_message_chars} characters fit."
            ),
        ) from exc
    except OllamaError as exc:
        logger.warning("chat_failed conversation_id=%s error=%s", payload.conversation_id, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The chat model failed to reply. Check /api/health/ollama.",
        ) from exc
    except SQLAlchemyError as exc:
        # Reading history failed before the model ran, or saving the reply failed after it.
        # Either way nothing was stored, so the client can resend.
        logger.warning(
            "chat_history_failed conversation_id=%s error=%s",
            payload.conversation_id,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=HISTORY_UNAVAILABLE
        ) from exc
    if result.user_message_id is None or result.message_id is None:  # pragma: no cover
        raise HTTPException(status_code=500, detail="The reply was not stored")
    return ChatResponse(
        conversation_id=result.conversation_id,
        reply=result.reply,
        truncated=result.truncated,
        user_message_id=result.user_message_id,
        message_id=result.message_id,
        reasoning=result.reasoning,
    )


@router.get("/conversations", response_model=ConversationListOut)
async def list_conversations(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=200),
    store: ChatHistoryStore = Depends(get_chat_store),
) -> ConversationListOut:
    before = _decode_cursor(cursor) if cursor else None
    try:
        # One extra row says whether another page follows.
        rows = await store.list_conversations(limit + 1, before)
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, HISTORY_UNAVAILABLE) from exc
    page = rows[:limit]
    next_cursor = (
        _encode_cursor(ConversationCursor(page[-1].updated_at, page[-1].id))
        if len(rows) > limit
        else None
    )
    return ConversationListOut(
        conversations=[
            ConversationSummaryOut(
                id=c.id, title=c.title, created_at=c.created_at, updated_at=c.updated_at
            )
            for c in page
        ],
        next_cursor=next_cursor,
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
async def get_conversation(
    conversation_id: str = ConversationId,
    store: ChatHistoryStore = Depends(get_chat_store),
) -> ConversationOut:
    try:
        conversation = await store.get_conversation(conversation_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, HISTORY_UNAVAILABLE) from exc
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
    return ConversationOut(
        id=conversation.id,
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        messages=[
            MessageOut(
                id=m.id,
                role=m.role,
                content=m.content,
                reasoning=m.reasoning,
                truncated=m.truncated,
                model=m.model,
                created_at=m.created_at,
            )
            for m in conversation.messages
        ],
    )


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: str = ConversationId,
    store: ChatHistoryStore = Depends(get_chat_store),
) -> Response:
    try:
        deleted = await store.delete_conversation(conversation_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, HISTORY_UNAVAILABLE) from exc
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _encode_cursor(cursor: ConversationCursor) -> str:
    raw = json.dumps([cursor.updated_at.isoformat(), cursor.id]).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(value: str) -> ConversationCursor:
    """Cursors are opaque to clients but not secret: a bad one is a 400, not a 500."""
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        updated_at, conversation_id = json.loads(raw)
        parsed = datetime.fromisoformat(updated_at)
        if not isinstance(conversation_id, str) or parsed.tzinfo is None:
            raise ValueError("bad cursor")
    except (binascii.Error, ValueError, TypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid cursor") from exc
    return ConversationCursor(updated_at=parsed, id=conversation_id)
