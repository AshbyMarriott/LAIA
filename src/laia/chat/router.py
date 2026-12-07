"""General chat endpoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, status

from laia.api.auth import require_api_key
from laia.chat.budget import ChatInputTooLong
from laia.chat.config import get_chat_settings
from laia.chat.debug_log import get_chat_recorder
from laia.chat.schemas import ChatRequest, ChatResponse
from laia.chat.service import ChatService
from laia.chat.store import get_chat_store
from laia.services.ollama import OllamaError, get_ollama_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"], dependencies=[Depends(require_api_key)])


async def get_chat_service() -> AsyncIterator[ChatService]:
    client = get_ollama_client()
    try:
        yield ChatService(client, get_chat_store(), get_chat_settings(), get_chat_recorder())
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
    return ChatResponse(
        conversation_id=result.conversation_id, reply=result.reply, truncated=result.truncated
    )
