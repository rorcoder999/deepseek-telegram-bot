"""SQLite persistence.

One long-lived aiosqlite connection guarded by a lock. That is enough for a
single-instance bot and keeps the WAL hot; swapping to Postgres later means
reimplementing the functions below, not chasing callers.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

import aiosqlite

log = logging.getLogger(__name__)

_conn: aiosqlite.Connection | None = None
_lock = asyncio.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id              INTEGER PRIMARY KEY,
    username             TEXT,
    first_name           TEXT,
    mode                 TEXT    NOT NULL DEFAULT 'chat',
    engine_override      TEXT,
    effort_override      TEXT,
    temp_override        REAL,
    pinned               INTEGER NOT NULL DEFAULT 0,
    custom_system_prompt TEXT,
    show_header          INTEGER NOT NULL DEFAULT 1,
    show_reasoning       INTEGER NOT NULL DEFAULT 0,
    stream               INTEGER NOT NULL DEFAULT 1,
    is_allowed           INTEGER NOT NULL DEFAULT 0,
    created_at           TEXT    NOT NULL,
    last_seen            TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    mode       TEXT    NOT NULL,
    role       TEXT    NOT NULL,
    content    TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_user_mode
    ON messages (user_id, mode, id DESC);

CREATE TABLE IF NOT EXISTS usage_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           INTEGER NOT NULL,
    model             TEXT    NOT NULL,
    thinking          INTEGER NOT NULL,
    effort            TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    cached_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL    NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_user_time
    ON usage_log (user_id, created_at DESC);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class User:
    user_id: int
    username: str | None
    first_name: str | None
    mode: str
    engine_override: str | None
    effort_override: str | None
    temp_override: float | None
    pinned: bool
    custom_system_prompt: str | None
    show_header: bool
    show_reasoning: bool
    stream: bool
    is_allowed: bool

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> "User":
        return cls(
            user_id=row["user_id"],
            username=row["username"],
            first_name=row["first_name"],
            mode=row["mode"],
            engine_override=row["engine_override"],
            effort_override=row["effort_override"],
            temp_override=row["temp_override"],
            pinned=bool(row["pinned"]),
            custom_system_prompt=row["custom_system_prompt"],
            show_header=bool(row["show_header"]),
            show_reasoning=bool(row["show_reasoning"]),
            stream=bool(row["stream"]),
            is_allowed=bool(row["is_allowed"]),
        )


async def init(db_path: str) -> None:
    global _conn
    if _conn is not None:
        return
    _conn = await aiosqlite.connect(db_path)
    _conn.row_factory = aiosqlite.Row
    await _conn.execute("PRAGMA journal_mode=WAL")
    await _conn.execute("PRAGMA synchronous=NORMAL")
    await _conn.execute("PRAGMA foreign_keys=ON")
    await _conn.executescript(SCHEMA)
    await _conn.commit()
    log.info("SQLite ready at %s", db_path)


async def close() -> None:
    global _conn
    if _conn is not None:
        await _conn.close()
        _conn = None


def _require() -> aiosqlite.Connection:
    if _conn is None:
        raise RuntimeError("db.init() has not been called")
    return _conn


async def _write(sql: str, params: Iterable[Any] = ()) -> None:
    conn = _require()
    async with _lock:
        await conn.execute(sql, tuple(params))
        await conn.commit()


async def _fetchone(sql: str, params: Iterable[Any] = ()) -> aiosqlite.Row | None:
    conn = _require()
    async with _lock:
        async with conn.execute(sql, tuple(params)) as cur:
            return await cur.fetchone()


async def _fetchall(sql: str, params: Iterable[Any] = ()) -> list[aiosqlite.Row]:
    conn = _require()
    async with _lock:
        async with conn.execute(sql, tuple(params)) as cur:
            return list(await cur.fetchall())


# --------------------------------------------------------------------------- users


async def upsert_user(
    user_id: int,
    username: str | None,
    first_name: str | None,
    default_mode: str,
    is_allowed: bool,
) -> User:
    now = _now()
    await _write(
        """
        INSERT INTO users (user_id, username, first_name, mode, is_allowed,
                           created_at, last_seen)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            username   = excluded.username,
            first_name = excluded.first_name,
            is_allowed = excluded.is_allowed,
            last_seen  = excluded.last_seen
        """,
        (user_id, username, first_name, default_mode, int(is_allowed), now, now),
    )
    user = await get_user(user_id)
    assert user is not None
    return user


async def get_user(user_id: int) -> User | None:
    row = await _fetchone("SELECT * FROM users WHERE user_id = ?", (user_id,))
    return User.from_row(row) if row else None


async def set_mode(user_id: int, mode: str) -> None:
    """Switching mode drops unpinned overrides.

    Without this, someone sets max effort in Reason, forgets, switches to Chat,
    and burns pro-tier tokens on 'hey'.
    """
    await _write(
        """
        UPDATE users
           SET mode = ?,
               engine_override = CASE WHEN pinned THEN engine_override ELSE NULL END,
               effort_override = CASE WHEN pinned THEN effort_override ELSE NULL END,
               temp_override   = CASE WHEN pinned THEN temp_override   ELSE NULL END
         WHERE user_id = ?
        """,
        (mode, user_id),
    )


async def set_flag(user_id: int, column: str, value: int) -> None:
    if column not in {"show_header", "show_reasoning", "stream", "pinned"}:
        raise ValueError(f"not a toggleable column: {column}")
    await _write(f"UPDATE users SET {column} = ? WHERE user_id = ?", (value, user_id))


async def set_custom_prompt(user_id: int, prompt: str | None) -> None:
    await _write(
        "UPDATE users SET custom_system_prompt = ? WHERE user_id = ?", (prompt, user_id)
    )


# ------------------------------------------------------------------------ messages


async def add_message(user_id: int, mode: str, role: str, content: str) -> None:
    await _write(
        "INSERT INTO messages (user_id, mode, role, content, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (user_id, mode, role, content, _now()),
    )


async def recent_messages(user_id: int, mode: str, limit: int) -> list[dict[str, str]]:
    """Most recent `limit` rows for this (user, mode), returned oldest-first."""
    if limit <= 0:
        return []
    rows = await _fetchall(
        "SELECT role, content FROM messages "
        "WHERE user_id = ? AND mode = ? ORDER BY id DESC LIMIT ?",
        (user_id, mode, limit),
    )
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


async def count_messages(user_id: int, mode: str) -> int:
    row = await _fetchone(
        "SELECT COUNT(*) AS n FROM messages WHERE user_id = ? AND mode = ?",
        (user_id, mode),
    )
    return int(row["n"]) if row else 0


async def clear_messages(user_id: int, mode: str | None) -> int:
    conn = _require()
    async with _lock:
        if mode is None:
            cur = await conn.execute("DELETE FROM messages WHERE user_id = ?", (user_id,))
        else:
            cur = await conn.execute(
                "DELETE FROM messages WHERE user_id = ? AND mode = ?", (user_id, mode)
            )
        await conn.commit()
        return cur.rowcount or 0


async def trim_messages(user_id: int, mode: str, keep: int) -> None:
    """Hard-delete anything older than the newest `keep` rows for this pair."""
    await _write(
        """
        DELETE FROM messages
         WHERE user_id = ? AND mode = ?
           AND id NOT IN (
               SELECT id FROM messages
                WHERE user_id = ? AND mode = ?
                ORDER BY id DESC LIMIT ?
           )
        """,
        (user_id, mode, user_id, mode, keep),
    )


# --------------------------------------------------------------------------- usage


async def log_usage(
    user_id: int,
    model: str,
    thinking: bool,
    effort: str | None,
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
    reasoning_tokens: int,
    cost_usd: float,
    latency_ms: int,
) -> None:
    await _write(
        """
        INSERT INTO usage_log (user_id, model, thinking, effort, prompt_tokens,
                               cached_tokens, completion_tokens, reasoning_tokens,
                               cost_usd, latency_ms, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            model,
            int(thinking),
            effort,
            prompt_tokens,
            cached_tokens,
            completion_tokens,
            reasoning_tokens,
            cost_usd,
            latency_ms,
            _now(),
        ),
    )


async def spend_since(user_id: int, since_iso: str) -> float:
    row = await _fetchone(
        "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM usage_log "
        "WHERE user_id = ? AND created_at >= ?",
        (user_id, since_iso),
    )
    return float(row["s"]) if row else 0.0


async def spend_today(user_id: int) -> float:
    start = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00+00:00")
    return await spend_since(user_id, start)


async def usage_summary(user_id: int, since_iso: str) -> dict[str, Any]:
    row = await _fetchone(
        """
        SELECT COUNT(*)                        AS calls,
               COALESCE(SUM(cost_usd), 0)      AS cost,
               COALESCE(SUM(prompt_tokens), 0) AS prompt,
               COALESCE(SUM(cached_tokens), 0) AS cached,
               COALESCE(SUM(completion_tokens), 0) AS completion,
               COALESCE(SUM(reasoning_tokens), 0)  AS reasoning,
               COALESCE(AVG(latency_ms), 0)    AS latency
          FROM usage_log
         WHERE user_id = ? AND created_at >= ?
        """,
        (user_id, since_iso),
    )
    return dict(row) if row else {}


async def usage_by_model(user_id: int, since_iso: str) -> list[dict[str, Any]]:
    rows = await _fetchall(
        """
        SELECT model,
               COUNT(*)                   AS calls,
               COALESCE(SUM(cost_usd), 0) AS cost
          FROM usage_log
         WHERE user_id = ? AND created_at >= ?
         GROUP BY model
         ORDER BY cost DESC
        """,
        (user_id, since_iso),
    )
    return [dict(r) for r in rows]


async def allowed_user_ids() -> list[int]:
    rows = await _fetchall("SELECT user_id FROM users WHERE is_allowed = 1")
    return [r["user_id"] for r in rows]


async def set_override(user_id: int, column: str, value: object) -> None:
    if column not in {"engine_override", "effort_override", "temp_override"}:
        raise ValueError(f"not an override column: {column}")
    await _write(f"UPDATE users SET {column} = ? WHERE user_id = ?", (value, user_id))


async def clear_overrides(user_id: int) -> None:
    await _write(
        "UPDATE users SET engine_override = NULL, effort_override = NULL, "
        "temp_override = NULL, pinned = 0 WHERE user_id = ?",
        (user_id,),
    )


async def healthy() -> bool:
    try:
        await _fetchone("SELECT 1")
        return True
    except Exception:  # noqa: BLE001 - health probe must never raise
        return False
