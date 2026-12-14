"""Chat history in Postgres: the store behind ChatService and the conversation endpoints."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from laia.chat.models import ChatMessageRow
from laia.chat.store import (
    TITLE_MAX_CHARS,
    ChatTurn,
    ConversationCursor,
    PostgresChatHistoryStore,
    make_title,
)
from tests.chat_fakes import seed_conversation

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


# --- recent_turns: what the prompt gets ---


async def test_unknown_conversation_has_no_turns(chat_store: PostgresChatHistoryStore) -> None:
    assert await chat_store.recent_turns("nope", 10) == []


async def test_exchanges_come_back_oldest_first(chat_store: PostgresChatHistoryStore) -> None:
    await seed_conversation(chat_store, "c1", [("hi", "hello"), ("how are you", "fine")])
    await seed_conversation(chat_store, "c2", [("other", "chat")])

    assert await chat_store.recent_turns("c1", 10) == [
        ChatTurn("user", "hi"),
        ChatTurn("assistant", "hello"),
        ChatTurn("user", "how are you"),
        ChatTurn("assistant", "fine"),
    ]


async def test_limit_keeps_the_newest_turns(chat_store: PostgresChatHistoryStore) -> None:
    await seed_conversation(chat_store, "c1", [(f"u{i}", f"a{i}") for i in range(3)])

    assert [t.content for t in await chat_store.recent_turns("c1", 3)] == ["a1", "u2", "a2"]
    assert await chat_store.recent_turns("c1", 0) == []
    assert await chat_store.recent_turns("c1", -1) == []


async def test_history_is_not_capped(chat_store: PostgresChatHistoryStore) -> None:
    # The in-memory store kept 200 turns; Postgres keeps everything until deleted.
    await seed_conversation(chat_store, "c1", [(f"u{i}", f"a{i}") for i in range(110)])

    turns = await chat_store.recent_turns("c1", 1000)

    assert len(turns) == 220
    assert turns[0].content == "u0"


async def test_truncation_flag_is_kept(chat_store: PostgresChatHistoryStore) -> None:
    await chat_store.append_exchange("c1", "hi", "The answer is", truncated=True)

    turns = await chat_store.recent_turns("c1", 10)

    assert [(t.content, t.truncated) for t in turns] == [("hi", False), ("The answer is", True)]


async def test_reasoning_is_stored_but_never_in_turns(
    chat_store: PostgresChatHistoryStore,
) -> None:
    await chat_store.append_exchange("c1", "hi", "answer", reasoning="secret reasoning")

    turns = await chat_store.recent_turns("c1", 10)
    detail = await chat_store.get_conversation("c1")

    assert all("secret" not in repr(t) for t in turns)
    assert detail is not None
    assert [m.reasoning for m in detail.messages] == [None, "secret reasoning"]


# --- append_exchange ---


async def test_exchange_returns_the_stored_message_ids(
    chat_store: PostgresChatHistoryStore,
) -> None:
    exchange = await chat_store.append_exchange("c1", "hi", "hello", model="qwen3.5:9b")

    detail = await chat_store.get_conversation("c1")

    assert detail is not None
    assert [m.id for m in detail.messages] == [
        exchange.user_message_id,
        exchange.assistant_message_id,
    ]
    assert [(m.role, m.model) for m in detail.messages] == [
        ("user", None),
        ("assistant", "qwen3.5:9b"),
    ]


async def test_title_comes_from_the_first_message_only(
    chat_store: PostgresChatHistoryStore,
) -> None:
    await seed_conversation(chat_store, "c1", [("  What is\na vector   DB? ", "..."), ("x", "y")])

    [summary] = await chat_store.list_conversations(10)

    assert summary.title == "What is a vector DB?"


def test_long_titles_are_cut_with_an_ellipsis() -> None:
    title = make_title("word " * 50)

    assert len(title) == TITLE_MAX_CHARS
    assert title.endswith("word…")


async def test_a_new_exchange_moves_the_conversation_to_the_top(
    chat_store: PostgresChatHistoryStore,
) -> None:
    await seed_conversation(chat_store, "old", [("a", "b")], updated_at=T0)
    await seed_conversation(chat_store, "new", [("c", "d")], updated_at=T0 + timedelta(hours=1))

    await chat_store.append_exchange("old", "again", "ok")

    assert [c.id for c in await chat_store.list_conversations(10)] == ["old", "new"]


# --- listing ---


async def test_list_is_newest_first_and_pages_without_gaps(
    chat_store: PostgresChatHistoryStore,
) -> None:
    # c2 and c3 tie on updated_at; the id breaks the tie so paging never skips or repeats.
    times = {"c1": T0, "c2": T0 + timedelta(hours=1), "c3": T0 + timedelta(hours=1)}
    times["c4"] = T0 + timedelta(hours=2)
    for cid, when in times.items():
        await seed_conversation(chat_store, cid, [("q", "a")], updated_at=when)

    first = await chat_store.list_conversations(2)
    last = first[-1]
    second = await chat_store.list_conversations(
        2, ConversationCursor(updated_at=last.updated_at, id=last.id)
    )

    assert [c.id for c in first] == ["c4", "c3"]
    assert [c.id for c in second] == ["c2", "c1"]


async def test_empty_list(chat_store: PostgresChatHistoryStore) -> None:
    assert await chat_store.list_conversations(10) == []


# --- reading and deleting ---


async def test_unknown_conversation_is_none(chat_store: PostgresChatHistoryStore) -> None:
    assert await chat_store.get_conversation("nope") is None


async def test_delete_removes_the_conversation_and_its_messages(
    chat_store: PostgresChatHistoryStore, engine
) -> None:
    await seed_conversation(chat_store, "c1", [("hi", "hello")])
    await seed_conversation(chat_store, "c2", [("keep", "me")])

    assert await chat_store.delete_conversation("c1") is True
    assert await chat_store.delete_conversation("c1") is False

    assert await chat_store.get_conversation("c1") is None
    assert await chat_store.recent_turns("c1", 10) == []
    async with engine.connect() as conn:
        remaining = await conn.scalar(select(func.count()).select_from(ChatMessageRow))
    assert remaining == 2


async def test_a_reply_after_delete_starts_the_conversation_again(
    chat_store: PostgresChatHistoryStore,
) -> None:
    # A reply still being written when its conversation is deleted lands on its own.
    await seed_conversation(chat_store, "c1", [("hi", "hello")])
    await chat_store.delete_conversation("c1")

    await chat_store.append_exchange("c1", "late", "reply")

    assert [t.content for t in await chat_store.recent_turns("c1", 10)] == ["late", "reply"]


@pytest.mark.parametrize("role", ["system", "tool"])
async def test_database_rejects_other_roles(
    chat_store: PostgresChatHistoryStore, engine, role: str
) -> None:
    from sqlalchemy.exc import IntegrityError

    await seed_conversation(chat_store, "c1", [("hi", "hello")])
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(
                ChatMessageRow.__table__.insert().values(
                    conversation_id="c1", role=role, content="x"
                )
            )
