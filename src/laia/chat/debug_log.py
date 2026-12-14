"""Chat debug log: one JSON line per chat request, for diagnosing replies and tuning.

Off by default (CHAT_DEBUG_LOG). When on, it writes full message text, the exact prompt sent
to the model, and the reasoning trace to daily files under CHAT_DEBUG_LOG_DIR. This is
separate from LOG_LEVEL on purpose: putting conversations on disk should be its own choice.
Read the files with scripts/chat_log.py.

Recording is synchronous and never raises, so it is safe in a `finally` while a request is
being cancelled, and a full disk can't break chat.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from laia.chat.config import get_chat_settings
from laia.config import get_settings
from laia.logging_config import request_id_var

logger = logging.getLogger(__name__)

Outcome = Literal["completed", "truncated", "too_long", "failed", "abandoned"]


@dataclass
class ChatDebugRecord:
    conversation_id: str
    message: str
    model: str
    think: bool
    temperature: float | None
    max_tokens: int
    context_tokens: int
    # Stays "abandoned" unless the request reaches another outcome, e.g. a client disconnect.
    outcome: Outcome = "abandoned"
    error: str | None = None
    # Exactly what the model was sent, after history trimming.
    prompt: list[dict[str, str]] = field(default_factory=list)
    history_turns: int = 0
    history_dropped: int = 0
    # Partial if the request failed or was abandoned mid-reply.
    reply: str = ""
    thinking: str = ""
    truncated: bool = False
    done_reason: str | None = None
    estimated_prompt_tokens: int | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: int | None = None
    # Time spent reading history and writing the exchange, to confirm the database's share.
    history_ms: int | None = None
    store_ms: int | None = None


class ChatRecorder(Protocol):
    def record(self, entry: ChatDebugRecord) -> None: ...


class NullChatRecorder:
    def record(self, entry: ChatDebugRecord) -> None:
        return None


class JsonlChatRecorder:
    """Appends records to `<directory>/chat-YYYY-MM-DD.jsonl`, dated in LAIA_TIMEZONE."""

    def __init__(
        self,
        directory: Path,
        timezone: str,
        *,
        clock: Callable[[ZoneInfo], datetime] = datetime.now,
    ) -> None:
        self.directory = directory
        self._tz = ZoneInfo(timezone)
        self._clock = clock
        self._lock = threading.Lock()
        self._warned = False

    def record(self, entry: ChatDebugRecord) -> None:
        now = self._clock(self._tz)
        line = json.dumps(
            {"ts": now.isoformat(timespec="seconds"), "request_id": request_id_var.get()}
            | asdict(entry),
            ensure_ascii=False,
        )
        path = self.directory / f"chat-{now.date().isoformat()}.jsonl"
        try:
            with self._lock:
                self.directory.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError:
            # Once per process: a broken log directory shouldn't flood the logs either.
            if not self._warned:
                self._warned = True
                logger.exception("chat debug log write failed path=%s", path)


_recorder: ChatRecorder | None = None


def get_chat_recorder() -> ChatRecorder:
    global _recorder
    if _recorder is None:
        settings = get_chat_settings()
        if settings.debug_log:
            directory = Path(settings.debug_log_dir).resolve()
            logger.warning(
                "chat debug log is ON: writing full chat text, prompts and reasoning to %s",
                directory,
            )
            _recorder = JsonlChatRecorder(directory, get_settings().laia_timezone)
        else:
            _recorder = NullChatRecorder()
    return _recorder
