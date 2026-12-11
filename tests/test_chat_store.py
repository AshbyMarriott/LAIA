"""In-memory chat history store."""

from __future__ import annotations

from laia.chat.store import ChatTurn, InMemoryChatHistoryStore


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_unknown_conversation_has_no_turns() -> None:
    store = InMemoryChatHistoryStore(ttl_minutes=10)
    assert await store.recent_turns("nope", 10) == []


async def test_exchange_is_stored_in_order() -> None:
    store = InMemoryChatHistoryStore(ttl_minutes=10)
    await store.append_exchange("c1", "hi", "hello")
    await store.append_exchange("c1", "how are you", "fine")

    assert await store.recent_turns("c1", 10) == [
        ChatTurn("user", "hi"),
        ChatTurn("assistant", "hello"),
        ChatTurn("user", "how are you"),
        ChatTurn("assistant", "fine"),
    ]
    assert await store.recent_turns("other", 10) == []


async def test_limit_returns_most_recent_turns() -> None:
    store = InMemoryChatHistoryStore(ttl_minutes=10)
    for i in range(3):
        await store.append_exchange("c1", f"u{i}", f"a{i}")

    assert [t.content for t in await store.recent_turns("c1", 3)] == ["a1", "u2", "a2"]
    assert await store.recent_turns("c1", 0) == []


async def test_stored_turns_are_bounded() -> None:
    store = InMemoryChatHistoryStore(ttl_minutes=10, max_stored_turns=4)
    for i in range(5):
        await store.append_exchange("c1", f"u{i}", f"a{i}")

    assert [t.content for t in await store.recent_turns("c1", 100)] == ["u3", "a3", "u4", "a4"]


async def test_idle_conversation_expires_and_activity_extends_it() -> None:
    clock = Clock()
    store = InMemoryChatHistoryStore(ttl_minutes=10, clock=clock)
    await store.append_exchange("c1", "hi", "hello")

    clock.now += 9 * 60
    await store.append_exchange("c1", "still here", "yes")
    clock.now += 9 * 60
    assert len(await store.recent_turns("c1", 10)) == 4

    clock.now += 2 * 60
    assert await store.recent_turns("c1", 10) == []


async def test_returned_list_is_a_copy() -> None:
    store = InMemoryChatHistoryStore(ttl_minutes=10)
    await store.append_exchange("c1", "hi", "hello")
    (await store.recent_turns("c1", 10)).clear()
    assert len(await store.recent_turns("c1", 10)) == 2
