"""Fit a chat prompt into the model's context window.

The window holds the prompt and the reply together, so the prompt gets what is left after
reserving CHAT_MAX_TOKENS for output. Ollama has no tokenizer endpoint, so counts are
estimated from characters, erring high: English averages about 4 characters a token, and
code or other languages fewer. Ollama would otherwise silently drop the oldest messages.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from laia.chat.store import ChatTurn

CHARS_PER_TOKEN = 3
# Role markers and separators the chat template adds around each message.
MESSAGE_OVERHEAD_TOKENS = 8


class ChatInputTooLong(Exception):
    """The system prompt and new message alone don't fit the prompt budget."""

    def __init__(self, max_message_chars: int) -> None:
        super().__init__(f"Message too long; about {max_message_chars} characters fit")
        self.max_message_chars = max(max_message_chars, 0)


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) + MESSAGE_OVERHEAD_TOKENS


def fit_history(
    turns: Sequence[ChatTurn], system_prompt: str, message: str, prompt_budget: int
) -> list[ChatTurn]:
    """Return the newest contiguous turns that fit beside the system prompt and message.

    Raises ChatInputTooLong if the system prompt and message don't fit on their own. The
    result never starts with an assistant turn, so the model never sees a reply without
    the message it answered.
    """
    fixed = estimate_tokens(system_prompt) + estimate_tokens(message)
    if fixed > prompt_budget:
        spare = prompt_budget - estimate_tokens(system_prompt) - MESSAGE_OVERHEAD_TOKENS
        raise ChatInputTooLong(spare * CHARS_PER_TOKEN)

    remaining = prompt_budget - fixed
    kept: list[ChatTurn] = []
    for turn in reversed(turns):
        cost = estimate_tokens(turn.content)
        if cost > remaining:
            break
        kept.append(turn)
        remaining -= cost
    kept.reverse()
    while kept and kept[0].role == "assistant":
        kept.pop(0)
    return kept
