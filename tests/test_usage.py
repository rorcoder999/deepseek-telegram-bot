"""Usage accounting and the daily budget gate."""

from datetime import datetime, timedelta, timezone

import pytest

from app import db

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def store(tmp_path):
    await db.close()
    await db.init(str(tmp_path / "usage.db"))
    await db.upsert_user(1, "u", "U", "chat", True)
    yield db
    await db.close()


async def log(store, cost, model="deepseek-v4-flash", user_id=1, **kw):
    await store.log_usage(
        user_id=user_id,
        model=model,
        thinking=kw.get("thinking", False),
        effort=kw.get("effort"),
        prompt_tokens=kw.get("prompt", 100),
        cached_tokens=kw.get("cached", 0),
        completion_tokens=kw.get("completion", 200),
        reasoning_tokens=kw.get("reasoning", 0),
        cost_usd=cost,
        latency_ms=kw.get("latency", 500),
    )


async def test_spend_today_starts_at_zero(store):
    assert await store.spend_today(1) == 0.0


async def test_spend_today_accumulates(store):
    await log(store, 0.01)
    await log(store, 0.02)
    assert await store.spend_today(1) == pytest.approx(0.03)


async def test_spend_is_per_user(store):
    await store.upsert_user(2, "v", "V", "chat", True)
    await log(store, 0.05, user_id=1)
    await log(store, 0.01, user_id=2)
    assert await store.spend_today(1) == pytest.approx(0.05)
    assert await store.spend_today(2) == pytest.approx(0.01)


async def test_old_spend_is_outside_the_window(store):
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat(timespec="seconds")
    await store._write(
        "INSERT INTO usage_log (user_id, model, thinking, prompt_tokens, "
        "completion_tokens, cost_usd, created_at) VALUES (1,'x',0,1,1,9.99,?)",
        (old,),
    )
    assert await store.spend_today(1) == 0.0
    week = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    assert (await store.usage_summary(1, week))["cost"] == 0


async def test_usage_summary_totals(store):
    await log(store, 0.01, prompt=1000, cached=400, completion=500, reasoning=300)
    await log(store, 0.02, prompt=2000, cached=0, completion=100, reasoning=0)
    since = "1970-01-01T00:00:00+00:00"
    s = await store.usage_summary(1, since)
    assert s["calls"] == 2
    assert s["prompt"] == 3000
    assert s["cached"] == 400
    assert s["completion"] == 600
    assert s["reasoning"] == 300
    assert s["cost"] == pytest.approx(0.03)


async def test_usage_by_model_is_sorted_by_cost(store):
    await log(store, 0.001, model="deepseek-v4-flash")
    await log(store, 0.500, model="deepseek-v4-pro")
    rows = await store.usage_by_model(1, "1970-01-01T00:00:00+00:00")
    assert [r["model"] for r in rows] == ["deepseek-v4-pro", "deepseek-v4-flash"]


async def test_allowed_user_ids_excludes_rejected_users(store):
    await store.upsert_user(3, "blocked", "B", "chat", False)
    ids = await store.allowed_user_ids()
    assert 1 in ids and 3 not in ids


async def test_set_and_clear_overrides(store):
    await store.set_override(1, "engine_override", "deepseek-v4-pro")
    await store.set_override(1, "effort_override", "max")
    await store.set_override(1, "temp_override", 0.4)
    user = await store.get_user(1)
    assert (user.engine_override, user.effort_override, user.temp_override) == (
        "deepseek-v4-pro",
        "max",
        0.4,
    )
    await store.clear_overrides(1)
    user = await store.get_user(1)
    assert user.engine_override is None
    assert user.effort_override is None
    assert user.temp_override is None
    assert user.pinned is False


async def test_override_column_allowlist_blocks_injection(store):
    with pytest.raises(ValueError):
        await store.set_override(1, "mode; DROP TABLE users--", "x")
