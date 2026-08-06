"""Slash commands."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from .. import db
from ..modes import (
    EFFORT_LABELS,
    EFFORTS,
    ENGINE_FLASH,
    ENGINE_LABELS,
    ENGINE_PRO,
    ENGINES,
    MODE_ORDER,
    MODE_REGISTRY,
    get_mode,
    resolve,
)
from ..telegram_fmt import escape
from .access import ensure_user, settings_of
from .callbacks import (
    broadcast_keyboard,
    effort_keyboard,
    engine_keyboard,
    mode_keyboard,
    mode_summary,
)

log = logging.getLogger(__name__)

HELP = """<b>Commands</b>
/mode — pick a mode (inline keyboard)
/mode &lt;key&gt; — switch straight to a mode
/reset — clear this mode's history · /reset all — clear every mode
/settings — show what is currently active
/stats — token spend, today and this week

<b>Overrides</b>
/engine — ⚡ Flash or 🔬 Pro
/effort — Off / Low / High / XHigh / Max
/temp &lt;0.0-2.0&gt; — sampling temperature (only when thinking is off)
/pin — keep overrides across mode switches (off by default)
/clear — drop all overrides, back to mode defaults

<b>Toggles</b>
/header — mode header on replies
/stream — live-updating replies
/reasoning — show the model's chain of thought
/sysprompt &lt;text&gt; — your own prompt (Custom mode only)
/id — your Telegram user id · /help — this message

<b>Modes</b>
{modes}

Each mode sets its own engine, thinking level and memory depth. Switching mode
also switches history — Aerospace and Creative do not share a conversation.
Overrides reset on a mode switch unless you /pin them."""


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


def _mark(overridden: bool) -> str:
    return " ✎" if overridden else ""


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    settings = settings_of(context)
    mode = get_mode(user.mode)
    eff = resolve(mode, user.engine_override, user.effort_override, user.temp_override)
    stored = await db.count_messages(user.user_id, mode.key)
    spent = await db.spend_today(user.user_id)

    if eff.thinking:
        temp = "n/a — ignored in thinking mode"
    else:
        temp = str(eff.temperature)

    lines = [
        f"<b>{escape(mode.label)}</b>",
        f"engine: <code>{eff.engine}</code>{_mark(eff.engine != mode.engine)}",
        f"thinking: <code>{eff.effort}</code>"
        f"{_mark(eff.effort != mode.effort_token)}",
        f"temperature: <code>{escape(temp)}</code>",
        f"memory: <code>{'stateless' if mode.stateless else str(mode.memory_turns) + ' turns'}</code>"
        f" · {stored} stored message(s)",
        "",
        f"header: <code>{'on' if user.show_header else 'off'}</code>"
        f" · stream: <code>{'on' if user.stream else 'off'}</code>"
        f" · reasoning: <code>{'on' if user.show_reasoning else 'off'}</code>",
        f"overrides: <code>{'pinned' if user.pinned else 'reset on mode switch'}</code>",
        f"context cap: <code>{settings.max_context_turns}</code> turns",
    ]
    if settings.daily_budget_usd > 0:
        lines.append(
            f"today: <code>${spent:.4f}</code> of "
            f"<code>${settings.daily_budget_usd:.2f}</code>"
        )
    if mode.key == "custom":
        prompt = user.custom_system_prompt or "(not set — /sysprompt <text>)"
        lines.append(f"\nsystem prompt:\n<code>{escape(prompt[:500])}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def engine_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    arg = (context.args[0].lower() if context.args else "").strip()
    alias = {"flash": ENGINE_FLASH, "pro": ENGINE_PRO}
    if arg in alias or arg in ENGINES:
        engine = alias.get(arg, arg)
        await db.set_override(user.user_id, "engine_override", engine)
        await update.message.reply_text(f"Engine → {ENGINE_LABELS[engine]}")
        return
    if arg:
        await update.message.reply_text("Usage: /engine flash | pro")
        return
    mode = get_mode(user.mode)
    eff = resolve(mode, user.engine_override, user.effort_override, user.temp_override)
    await update.message.reply_text(
        f"Engine for this reply: {ENGINE_LABELS[eff.engine]}\nPick one:",
        reply_markup=engine_keyboard(eff.engine),
    )


async def effort_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    arg = (context.args[0].lower() if context.args else "").strip()
    if arg in EFFORTS:
        await db.set_override(user.user_id, "effort_override", arg)
        note = "" if arg == "off" else "\nTemperature is ignored while thinking is on."
        await update.message.reply_text(f"Thinking → {EFFORT_LABELS[arg]}{note}")
        return
    if arg:
        await update.message.reply_text(f"Usage: /effort {' | '.join(EFFORTS)}")
        return
    mode = get_mode(user.mode)
    eff = resolve(mode, user.engine_override, user.effort_override, user.temp_override)
    await update.message.reply_text(
        f"Thinking for this reply: {EFFORT_LABELS[eff.effort]}\nPick one:",
        reply_markup=effort_keyboard(eff.effort),
    )


async def temp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    mode = get_mode(user.mode)
    eff = resolve(mode, user.engine_override, user.effort_override, user.temp_override)

    if not context.args:
        await update.message.reply_text(f"Temperature is {eff.temperature}. Usage: /temp 0.7")
        return

    # Refuse rather than accept a value the API will silently discard.
    if eff.thinking:
        await update.message.reply_text(
            "Thinking is on, and the API ignores temperature in thinking mode — "
            "it would not raise an error, it would just do nothing.\n\n"
            "Turn thinking off with /effort off first."
        )
        return

    try:
        value = float(context.args[0])
    except ValueError:
        await update.message.reply_text("That is not a number. Usage: /temp 0.7")
        return
    if not 0.0 <= value <= 2.0:
        await update.message.reply_text("Temperature must be between 0.0 and 2.0.")
        return

    await db.set_override(user.user_id, "temp_override", value)
    await update.message.reply_text(f"Temperature → {value}")


async def pin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    new = 0 if user.pinned else 1
    await db.set_flag(user.user_id, "pinned", new)
    await update.message.reply_text(
        "📌 Overrides pinned — they now survive mode switches."
        if new
        else "Overrides unpinned — a mode switch resets them to that mode's defaults."
    )


async def clear_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    await db.clear_overrides(user.user_id)
    mode = get_mode(user.mode)
    await update.message.reply_text(f"Overrides cleared. Back to {mode.label} defaults.")


async def stream_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    new = 0 if user.stream else 1
    await db.set_flag(user.user_id, "stream", new)
    await update.message.reply_text(
        "Streaming on — replies update live." if new
        else "Streaming off — replies arrive complete."
    )


async def reasoning_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    new = 0 if user.show_reasoning else 1
    await db.set_flag(user.user_id, "show_reasoning", new)
    await update.message.reply_text(
        "Chain of thought shown (collapsed) on thinking modes."
        if new
        else "Chain of thought hidden."
    )


async def stats_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    settings = settings_of(context)
    now = datetime.now(timezone.utc)
    day = now.strftime("%Y-%m-%dT00:00:00+00:00")
    week = (now - timedelta(days=7)).isoformat(timespec="seconds")

    today = await db.usage_summary(user.user_id, day)
    seven = await db.usage_summary(user.user_id, week)
    by_model = await db.usage_by_model(user.user_id, week)

    lines = [
        "<b>Usage</b>",
        f"today: {today.get('calls', 0)} calls · <b>${today.get('cost', 0):.4f}</b>",
        f"7 days: {seven.get('calls', 0)} calls · <b>${seven.get('cost', 0):.4f}</b>",
        "",
        f"tokens (7d): {seven.get('prompt', 0):,} in "
        f"({seven.get('cached', 0):,} cached) · {seven.get('completion', 0):,} out "
        f"({seven.get('reasoning', 0):,} reasoning)",
        f"avg latency: {int(seven.get('latency', 0)):,} ms",
    ]
    if by_model:
        lines.append("")
        for row in by_model:
            lines.append(
                f"<code>{escape(row['model'])}</code> — {row['calls']} calls · "
                f"${row['cost']:.4f}"
            )
    if settings.daily_budget_usd > 0:
        left = max(settings.daily_budget_usd - today.get("cost", 0), 0)
        lines.append(f"\nbudget left today: <b>${left:.4f}</b> (resets 00:00 UTC)")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def broadcast_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Admin-only. Confirms before sending — it messages every known user."""
    user = await ensure_user(update, context)
    if user is None or update.message is None:
        return
    settings = settings_of(context)
    if not settings.admin_user_id or user.user_id != settings.admin_user_id:
        await update.message.reply_text("That command is admin-only.")
        return

    text = " ".join(context.args or []).strip()
    if not text:
        await update.message.reply_text("Usage: /broadcast <message>")
        return

    recipients = await db.allowed_user_ids()
    context.bot_data.setdefault("pending_broadcast", {})[user.user_id] = text
    await update.message.reply_text(
        f"Send this to <b>{len(recipients)}</b> user(s)?\n\n{escape(text)}",
        parse_mode=ParseMode.HTML,
        reply_markup=broadcast_keyboard(),
    )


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
