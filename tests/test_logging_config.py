"""Tests for how logs are configured and what structured responses look like in them."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import httpx
import pytest
from pydantic import BaseModel

from laia.logging_config import setup_logging
from laia.services.ollama import OllamaClient


class _Reply(BaseModel):
    command: str
    title: str | None = None


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    httpcore = logging.getLogger("httpcore")
    handlers, level, httpcore_level = list(root.handlers), root.level, httpcore.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    httpcore.setLevel(httpcore_level)


def _client(content: str) -> OllamaClient:
    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": content}})

    transport = httpx.MockTransport(respond)
    return OllamaClient(
        base_url="http://test",
        model="test",
        client=httpx.AsyncClient(base_url="http://test", transport=transport),
    )


async def test_multi_line_model_response_is_logged_on_one_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="laia.services.ollama")
    client = _client('{\n  "command": "create_event",\n  "title": "Gym"\n}')
    await client.structured(system="s", user="u", schema=_Reply)
    lines = [r.getMessage() for r in caplog.records if "structured schema" in r.getMessage()]
    assert len(lines) == 1
    assert "\n" not in lines[0]
    assert '"command": "create_event"' in lines[0]
    assert '"title": "Gym"' in lines[0]


async def test_validation_still_sees_the_original_response() -> None:
    client = _client('{\n  "command": "create_event",\n  "title": "Two  spaces"\n}')
    reply = await client.structured(system="s", user="u", schema=_Reply)
    assert reply.title == "Two  spaces"


def test_debug_level_keeps_httpcore_quiet(
    monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    from laia.config import get_settings

    monkeypatch.setattr(get_settings(), "log_level", "DEBUG")
    setup_logging()
    assert logging.getLogger().getEffectiveLevel() == logging.DEBUG
    assert logging.getLogger("laia.services.ollama").isEnabledFor(logging.DEBUG)
    assert not logging.getLogger("httpcore.http11").isEnabledFor(logging.DEBUG)
    assert logging.getLogger("httpcore.http11").isEnabledFor(logging.WARNING)
