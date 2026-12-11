"""Fitting history into the context window, and the settings that bound it."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from laia.chat.budget import (
    CHARS_PER_TOKEN,
    MESSAGE_OVERHEAD_TOKENS,
    ChatInputTooLong,
    estimate_tokens,
    fit_history,
)
from laia.chat.config import ChatSettings
from laia.chat.store import ChatTurn

# Every turn below costs exactly 10 tokens.
TEXT_10 = "x" * ((10 - MESSAGE_OVERHEAD_TOKENS) * CHARS_PER_TOKEN)


def turns(n: int) -> list[ChatTurn]:
    roles = ["user", "assistant"]
    return [ChatTurn(roles[i % 2], f"{TEXT_10[:-2]}{i:02d}") for i in range(n)]  # type: ignore[arg-type]


def test_estimate_errs_high_and_counts_overhead() -> None:
    assert estimate_tokens("") == MESSAGE_OVERHEAD_TOKENS
    assert estimate_tokens(TEXT_10) == 10
    # 4 chars is about one real English token; the estimate gives 2.
    assert estimate_tokens("abcd") == 2 + MESSAGE_OVERHEAD_TOKENS


def test_everything_fits() -> None:
    history = turns(4)
    assert fit_history(history, TEXT_10, TEXT_10, prompt_budget=60) == history


def test_drops_oldest_turns_first() -> None:
    history = turns(6)
    # 20 for system + message leaves 40: the newest 4 turns.
    assert fit_history(history, TEXT_10, TEXT_10, prompt_budget=60) == history[2:]


def test_never_starts_with_an_assistant_turn() -> None:
    history = turns(6)
    # Leaves 30: the newest 3 fit, but the oldest of those is an assistant reply.
    assert fit_history(history, TEXT_10, TEXT_10, prompt_budget=50) == history[4:]


def test_stops_at_the_first_turn_that_does_not_fit() -> None:
    long_turn = ChatTurn("assistant", "y" * 3000)
    history = [*turns(2), long_turn, *turns(2)]
    # Older short turns would fit, but skipping a turn would leave a gap in the conversation.
    assert fit_history(history, TEXT_10, TEXT_10, prompt_budget=60) == history[3:]


def test_message_that_cannot_fit_raises_with_a_usable_limit() -> None:
    budget = 100
    with pytest.raises(ChatInputTooLong) as info:
        fit_history([], TEXT_10, "z" * 1000, prompt_budget=budget)

    limit = info.value.max_message_chars
    assert fit_history([], TEXT_10, "z" * limit, prompt_budget=budget) == []
    with pytest.raises(ChatInputTooLong):
        fit_history([], TEXT_10, "z" * (limit + CHARS_PER_TOKEN), prompt_budget=budget)


def test_prompt_budget_is_window_minus_reply() -> None:
    settings = ChatSettings(_env_file=None, context_tokens=8192, max_tokens=4096)
    assert settings.prompt_budget() == 4096


def test_settings_refuse_a_reply_budget_that_leaves_no_room() -> None:
    with pytest.raises(ValidationError, match="CHAT_MAX_TOKENS"):
        ChatSettings(_env_file=None, context_tokens=8192, max_tokens=8000)


def test_settings_bound_temperature() -> None:
    assert ChatSettings(_env_file=None).temperature is None
    with pytest.raises(ValidationError):
        ChatSettings(_env_file=None, temperature=2.5)


def test_settings_errors_do_not_echo_env_file_values(tmp_path) -> None:
    env_file = tmp_path / ".env"
    # A model-level check: its error would otherwise print every input, file values included.
    env_file.write_text("LAIA_API_KEY=super-secret-key\nCHAT_MAX_TOKENS=16000\n")
    with pytest.raises(ValidationError) as info:
        ChatSettings(_env_file=env_file)
    assert "super-secret-key" not in str(info.value)
