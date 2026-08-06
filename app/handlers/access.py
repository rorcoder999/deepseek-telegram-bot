"""Allowlist + user upsert, shared by every handler."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from .. import db
from ..config import Settings

log = logging.getLogger(__name__)

DECLINE = "This bot is private."


def settings_of(context: ContextTypes.DEFAULT_TYPE) -> Settings:
    return context.bot_data["settings"]


async def ensure_user(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, notify: bool = True
) -> db.User | None:
    """Upsert the user and enforce the allowlist. Returns None if not allowed."""
    tg_user = update.effective_user
    if tg_user is None:
        return None

    settings = settings_of(context)
    allowlist = settings.allowlist
    allowed = not allowlist or tg_user.id in allowlist

    user = await db.upsert_user(
        user_id=tg_user.id,
        username=tg_user.username,
        first_name=tg_user.first_name,
        default_mode=settings.default_mode,
        is_allowed=allowed,
    )

    if not allowed:
        log.info("Rejected user %s (@%s)", tg_user.id, tg_user.username)
        if notify and update.effective_chat:
            # One flat line. Never hint at who *is* on the list.
            await context.bot.send_message(update.effective_chat.id, DECLINE)
        return None
    return user
