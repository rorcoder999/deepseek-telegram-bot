"""Inline keyboard construction and callback routing."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from .. import db
from ..modes import MODE_ORDER, MODE_REGISTRY, get_mode, header_line
from .access import ensure_user

log = logging.getLogger(__name__)

CB_MODE = "m:"
CB_CTX = "ctx:"
CB_NOOP = "noop"


def mode_keyboard(current: str) -> InlineKeyboardMarkup:
    """Two columns, current mode marked with ●."""
    buttons: list[InlineKeyboardButton] = []
    for key in MODE_ORDER:
        mode = MODE_REGISTRY[key]
        marker = "● " if key == current else ""
        buttons.append(
            InlineKeyboardButton(f"{marker}{mode.label}", callback_data=f"{CB_MODE}{key}")
        )
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(rows)


def context_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Keep context", callback_data=f"{CB_CTX}keep"),
                InlineKeyboardButton("Fresh start", callback_data=f"{CB_CTX}fresh"),
            ]
        ]
    )


def mode_summary(mode) -> str:  # noqa: ANN001 - Mode, avoids a circular import cost
    memory = "stateless" if mode.stateless else f"{mode.memory_turns} turns"
    line = header_line(mode, mode.engine, mode.effort_token)
    detail = f"{line}\nmemory: {memory}"
    if mode.temperature is not None:
        detail += f" · temp {mode.temperature}"
    return f"{detail}\n\n{mode.blurb}"


async def _safe_edit(query, text: str, markup: InlineKeyboardMarkup | None) -> None:
    """'Message is not modified' is normal here — swallow only that."""
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    user = await ensure_user(update, context, notify=False)
    if user is None:
        return

    data = query.data

    if data == CB_NOOP:
        return

    if data.startswith(CB_MODE):
        key = data[len(CB_MODE) :]
        if key not in MODE_REGISTRY:
            await _safe_edit(query, "That mode no longer exists.", None)
            return
        mode = MODE_REGISTRY[key]
        await db.set_mode(user.user_id, key)
        text = f"Mode → {mode.label}\n\n{mode_summary(mode)}"
        if mode.stateless:
            await _safe_edit(query, text + "\n\nThis mode keeps no history.", None)
        else:
            await _safe_edit(
                query,
                text + "\n\nKeep the existing history for this mode?",
                context_keyboard(),
            )
        return

    if data.startswith(CB_CTX):
        choice = data[len(CB_CTX) :]
        mode = get_mode(user.mode)
        if choice == "fresh":
            removed = await db.clear_messages(user.user_id, mode.key)
            tail = f"Fresh start — cleared {removed} stored message(s)."
        else:
            tail = "Keeping the existing history."
        await _safe_edit(query, f"{mode.label}\n{mode_summary(mode)}\n\n{tail}", None)
        return

    log.warning("Unhandled callback data: %r", data)
