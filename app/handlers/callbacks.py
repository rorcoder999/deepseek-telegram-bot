"""Inline keyboard construction and callback routing."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from .. import db
from ..modes import (
    EFFORT_LABELS,
    EFFORTS,
    ENGINE_LABELS,
    ENGINES,
    MODE_ORDER,
    MODE_REGISTRY,
    get_mode,
    header_line,
    resolve,
)
from .access import ensure_user

log = logging.getLogger(__name__)

CB_MODE = "m:"
CB_CTX = "ctx:"
CB_ENGINE = "e:"
CB_EFFORT = "f:"
CB_BROADCAST = "bc:"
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


def engine_keyboard(current: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"{'● ' if e == current else ''}{ENGINE_LABELS[e]}",
                    callback_data=f"{CB_ENGINE}{e}",
                )
                for e in ENGINES
            ]
        ]
    )


def effort_keyboard(current: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            f"{'● ' if e == current else ''}{EFFORT_LABELS[e]}",
            callback_data=f"{CB_EFFORT}{e}",
        )
        for e in EFFORTS
    ]
    return InlineKeyboardMarkup([buttons[:3], buttons[3:]])


def broadcast_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Send", callback_data=f"{CB_BROADCAST}go"),
                InlineKeyboardButton("Cancel", callback_data=f"{CB_BROADCAST}no"),
            ]
        ]
    )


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

    if data.startswith(CB_ENGINE):
        engine = data[len(CB_ENGINE) :]
        if engine not in ENGINES:
            return
        await db.set_override(user.user_id, "engine_override", engine)
        await _safe_edit(query, f"Engine → {ENGINE_LABELS[engine]}", None)
        return

    if data.startswith(CB_EFFORT):
        effort = data[len(CB_EFFORT) :]
        if effort not in EFFORTS:
            return
        await db.set_override(user.user_id, "effort_override", effort)
        mode = get_mode(user.mode)
        eff = resolve(mode, user.engine_override, effort, user.temp_override)
        note = (
            "\nTemperature is ignored while thinking is on."
            if eff.thinking
            else f"\nTemperature back in play: {eff.temperature}"
        )
        await _safe_edit(query, f"Thinking → {EFFORT_LABELS[effort]}{note}", None)
        return

    if data.startswith(CB_BROADCAST):
        await _handle_broadcast(query, context, user, data[len(CB_BROADCAST) :])
        return

    log.warning("Unhandled callback data: %r", data)


async def _handle_broadcast(query, context, user, choice: str) -> None:
    """Fan out an admin message. Confirmed in the UI before anything is sent."""
    settings = context.bot_data["settings"]
    pending = context.bot_data.get("pending_broadcast", {})
    text = pending.pop(user.user_id, None)

    if not settings.admin_user_id or user.user_id != settings.admin_user_id:
        return
    if choice != "go" or not text:
        await _safe_edit(query, "Broadcast cancelled.", None)
        return

    sent = failed = 0
    for uid in await db.allowed_user_ids():
        try:
            await context.bot.send_message(uid, text)
            sent += 1
        except Exception:  # noqa: BLE001 - one blocked user must not stop the rest
            failed += 1
    await _safe_edit(query, f"Broadcast sent to {sent} user(s), {failed} failed.", None)
