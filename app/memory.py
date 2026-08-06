"""Per-user, per-mode context assembly.

History is keyed by (user_id, mode) rather than by user alone. Switching from
Aerospace to Creative should not drag orbital mechanics into a poem, and each
mode carries its own idea of how many turns are worth keeping.

`reasoning_content` is never stored. The API discards it on replay in the
no-tool-call path, so persisting it would inflate every subsequent prompt for
exactly zero benefit.
"""

from __future__ import annotations

from . import db
from .modes import Mode


def system_prompt_for(mode: Mode, custom: str | None) -> str:
    if mode.key == "custom" and custom:
        return custom.strip()
    return mode.system_prompt


async def build_messages(
    user_id: int,
    mode: Mode,
    user_text: str,
    custom_prompt: str | None,
    max_turns: int,
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt_for(mode, custom_prompt)}
    ]

    if not mode.stateless:
        turns = min(mode.memory_turns, max_turns)
        # A "turn" is a user message plus its reply.
        history = await db.recent_messages(user_id, mode.key, limit=turns * 2)
        messages.extend(history)

    messages.append({"role": "user", "content": user_text})
    return messages


async def remember(user_id: int, mode: Mode, user_text: str, reply: str) -> None:
    """Persist the exchange, then trim. Stateless modes store nothing."""
    if mode.stateless:
        return
    await db.add_message(user_id, mode.key, "user", user_text)
    await db.add_message(user_id, mode.key, "assistant", reply)
    # Keep a little slack over the window so a bumped limit has data to use.
    await db.trim_messages(user_id, mode.key, keep=mode.memory_turns * 2 + 4)
