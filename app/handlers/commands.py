"""Slash commands."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from .. import db
from ..modes import MODE_ORDER, MODE_REGISTRY, get_mode
from ..telegram_fmt import escape
from .access import ensure_user, settings_of
from .callbacks import mode_keyboard, mode_summary

log = logging.getLogger(__name__)

HELP = """<b>Commands</b>
/mode — pick a mode (inline keyboard)
/mode &lt;key&gt; — switch straight to a mode
/reset — clear this mode's history
/reset all — clear every mode's history
/settings — show what is currently active
/header — toggle the mode header on replies
/sysprompt &lt;text&gt; — set your prompt (Custom mode only)
/id — show your Telegram user id
/help — this message

<b>Modes</b>
{modes}

Each mode sets its own engine, thinking level and memory depth. Switching mode
also switches history — Aerospace and Creative do not share a conversation."""


def _mode_lines() -> str:
    out = []
    for key in MODE_ORDER:
        mode = MODE_REGISTRY[key]
        out.append(f"<code>{key}</code> — {escape(mode.label)} · {escape(mode.blurb)}")
    return "\n".join(out)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    mode = get_mode(user.mode)
    name = update.effective_user.first_name if update.effective_user else "there"
    await update.message.reply_text(
        f"Hi {escape(name or 'there')} — DeepSeek is wired up.\n\n"
        f"You're in <b>{escape(mode.label)}</b>.\n"
        f"<code>{escape(mode_summary(mode).splitlines()[0])}</code>\n\n"
        "Just send a message, or hit /mode to switch. /help for everything.",
        parse_mode=ParseMode.HTML,
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await ensure_user(update, context) is None or update.message is None:
        return
    await update.message.reply_text(
        HELP.format(modes=_mode_lines()), parse_mode=ParseMode.HTML
    )


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Deliberately not allowlist-gated: you need your id to get on the list.
    if update.message and update.effective_user:
        await update.message.reply_text(f"Your Telegram id: {update.effective_user.id}")


async def mode_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return

    arg = (context.args[0].lower().strip() if context.args else "")
    if arg:
        if arg not in MODE_REGISTRY:
            valid = ", ".join(MODE_ORDER)
            await update.message.reply_text(f"Unknown mode. Options: {valid}")
            return
        await db.set_mode(user.user_id, arg)
        mode = MODE_REGISTRY[arg]
        await update.message.reply_text(f"Mode → {mode.label}\n\n{mode_summary(mode)}")
        return

    mode = get_mode(user.mode)
    await update.message.reply_text(
        f"Current: {mode.label}\n{mode_summary(mode)}\n\nPick a mode:",
        reply_markup=mode_keyboard(user.mode),
    )


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    everything = bool(context.args) and context.args[0].lower() == "all"
    mode = get_mode(user.mode)
    removed = await db.clear_messages(user.user_id, None if everything else mode.key)
    scope = "every mode" if everything else mode.label
    await update.message.reply_text(f"Cleared {removed} message(s) from {scope}.")


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    settings = settings_of(context)
    mode = get_mode(user.mode)
    stored = await db.count_messages(user.user_id, mode.key)
    lines = [
        f"<b>{escape(mode.label)}</b>",
        f"engine: <code>{mode.engine}</code>",
        f"thinking: <code>{mode.effort_token}</code>",
        f"temperature: <code>{mode.temperature if mode.temperature is not None else 'n/a (ignored in thinking mode)'}</code>",
        f"memory: <code>{'stateless' if mode.stateless else str(mode.memory_turns) + ' turns'}</code>"
        f" · {stored} stored message(s)",
        f"header: <code>{'on' if user.show_header else 'off'}</code>",
        f"context cap: <code>{settings.max_context_turns}</code> turns",
    ]
    if mode.key == "custom":
        prompt = user.custom_system_prompt or "(not set — /sysprompt <text>)"
        lines.append(f"\nsystem prompt:\n<code>{escape(prompt[:500])}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def header_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    new = 0 if user.show_header else 1
    await db.set_flag(user.user_id, "show_header", new)
    await update.message.reply_text(f"Reply header {'on' if new else 'off'}.")


async def sysprompt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    text = " ".join(context.args or []).strip()
    if not text:
        current = user.custom_system_prompt
        await update.message.reply_text(
            f"Current custom prompt:\n\n{current}" if current
            else "Usage: /sysprompt You are a blunt code reviewer who…"
        )
        return
    if text.lower() == "clear":
        await db.set_custom_prompt(user.user_id, None)
        await update.message.reply_text("Custom prompt cleared.")
        return
    await db.set_custom_prompt(user.user_id, text)
    note = "" if user.mode == "custom" else "\n\nHeads up: it only applies in /mode custom."
    await update.message.reply_text(f"Custom prompt saved ({len(text)} chars).{note}")
