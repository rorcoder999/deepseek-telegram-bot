import pytest

from app import db, memory
from app.modes import MODE_REGISTRY

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def store(tmp_path):
    await db.close()
    await db.init(str(tmp_path / "test.db"))
    yield db
    await db.close()


async def test_upsert_is_idempotent_and_updates_username(store):
    a = await store.upsert_user(1, "old", "R", "chat", True)
    assert a.mode == "chat"
    b = await store.upsert_user(1, "new", "R", "chat", True)
    assert b.username == "new"
    assert b.user_id == a.user_id


async def test_mode_switch_drops_unpinned_overrides(store):
    await store.upsert_user(2, "u", "U", "chat", True)
    await store._write(
        "UPDATE users SET engine_override='deepseek-v4-pro', effort_override='max' "
        "WHERE user_id=2"
    )
    await store.set_mode(2, "creative")
    user = await store.get_user(2)
    assert user.mode == "creative"
    assert user.engine_override is None
    assert user.effort_override is None


async def test_pinned_overrides_survive_a_mode_switch(store):
    await store.upsert_user(3, "u", "U", "chat", True)
    await store._write(
        "UPDATE users SET pinned=1, effort_override='max' WHERE user_id=3"
    )
    await store.set_mode(3, "chat")
    user = await store.get_user(3)
    assert user.effort_override == "max"


async def test_history_is_isolated_per_mode(store):
    await store.upsert_user(4, "u", "U", "chat", True)
    await store.add_message(4, "chat", "user", "hi")
    await store.add_message(4, "aero", "user", "delta-v?")
    assert len(await store.recent_messages(4, "chat", 10)) == 1
    assert len(await store.recent_messages(4, "aero", 10)) == 1


async def test_recent_messages_returns_oldest_first(store):
    await store.upsert_user(5, "u", "U", "chat", True)
    for i in range(5):
        await store.add_message(5, "chat", "user", f"m{i}")
    rows = await store.recent_messages(5, "chat", 3)
    assert [r["content"] for r in rows] == ["m2", "m3", "m4"]


async def test_trim_keeps_only_the_newest(store):
    await store.upsert_user(6, "u", "U", "chat", True)
    for i in range(20):
        await store.add_message(6, "chat", "user", f"m{i}")
    await store.trim_messages(6, "chat", keep=5)
    assert await store.count_messages(6, "chat") == 5


async def test_reset_all_clears_every_mode(store):
    await store.upsert_user(7, "u", "U", "chat", True)
    await store.add_message(7, "chat", "user", "a")
    await store.add_message(7, "code", "user", "b")
    assert await store.clear_messages(7, None) == 2
    assert await store.count_messages(7, "chat") == 0


async def test_stateless_mode_stores_nothing(store):
    await store.upsert_user(8, "u", "U", "translate", True)
    mode = MODE_REGISTRY["translate"]
    await memory.remember(8, mode, "hola", "hello")
    assert await store.count_messages(8, "translate") == 0


async def test_build_messages_puts_system_first_and_user_last(store):
    await store.upsert_user(9, "u", "U", "chat", True)
    await store.add_message(9, "chat", "user", "earlier")
    await store.add_message(9, "chat", "assistant", "reply")
    msgs = await memory.build_messages(9, MODE_REGISTRY["chat"], "now", None, 12)
    assert msgs[0]["role"] == "system"
    assert msgs[-1] == {"role": "user", "content": "now"}
    assert msgs[1]["content"] == "earlier"


async def test_custom_prompt_only_applies_in_custom_mode(store):
    chat = MODE_REGISTRY["chat"]
    custom = MODE_REGISTRY["custom"]
    assert memory.system_prompt_for(chat, "MINE") == chat.system_prompt
    assert memory.system_prompt_for(custom, "MINE") == "MINE"
    assert memory.system_prompt_for(custom, None) == custom.system_prompt
