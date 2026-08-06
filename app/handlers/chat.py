"""The main text handler: allowlist -> budget -> context -> DeepSeek -> reply."""

from __future__ import annotations

import asyncio
import logging
import time

from telegram import Message, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ContextTypes

from .. import db, memory
from ..config import Settings
from ..llm import DeepSeekClient, InsufficientBalance, LLMError
from ..modes import Effective, get_mode, resolve
from ..ratelimit import RateLimiter
from ..telegram_fmt import (
    SAFE_LIMIT,
    chunk_html,
    escape,
    md_to_html,
    split_for_stream,
    strip_tags,
)
from .access import ensure_user, settings_of

log = logging.getLogger(__name__)

TYPING_REFRESH_S = 4.0
SLOW_NOTICE_AFTER_S = 20.0
REASONING_PREVIEW_CHARS = 300


async def _keep_typing(bot, chat_id: int, stop: asyncio.Event) -> None:
    """Telegram expires the typing indicator after ~5s; long pro calls look dead
    without a refresh."""
    while not stop.is_set():
        try:
            await bot.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:  # noqa: BLE001 - cosmetic, never fail the request
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=TYPING_REFRESH_S)
        except asyncio.TimeoutError:
            continue


async def _slow_notice(message: Message, stop: asyncio.Event) -> Message | None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=SLOW_NOTICE_AFTER_S)
        return None
    except asyncio.TimeoutError:
        pass
    try:
        return await message.reply_text("🤔 Still thinking…")
    except Exception:  # noqa: BLE001
        return None


async def _send_html(message: Message, html: str) -> Message | None:
    """Send as HTML; on a parse error fall back to plain text.

    A formatting bug must never eat a reply — a plain-text answer beats none.
    """
    try:
        return await message.reply_text(
            html, parse_mode=ParseMode.HTML, disable_web_page_preview=True
        )
    except BadRequest as exc:
        if "parse" not in str(exc).lower() and "entit" not in str(exc).lower():
            raise
        log.warning("HTML parse failed (%s); resending as plain text", exc)
        return await message.reply_text(strip_tags(html), disable_web_page_preview=True)


async def _edit_html(message: Message, html: str) -> None:
    """Edit with HTML, tolerating the two errors that are routine here."""
    try:
        await message.edit_text(
            html, parse_mode=ParseMode.HTML, disable_web_page_preview=True
        )
    except RetryAfter as exc:
        # Flood control. Back off and let the next tick carry the text.
        log.info("Edit flood-limited, sleeping %.1fs", exc.retry_after)
        await asyncio.sleep(float(exc.retry_after))
    except BadRequest as exc:
        text = str(exc).lower()
        if "not modified" in text:
            return  # normal during streaming
        if "parse" in text or "entit" in text:
            await message.edit_text(strip_tags(html), disable_web_page_preview=True)
            return
        raise


def _header_for(user: db.User, eff: Effective) -> str:
    if not user.show_header:
        return ""
    mark = " ✎" if eff.overridden else ""
    return f"<i>{escape(eff.header)}{mark}</i>\n\n"


def _reasoning_block(reasoning: str | None, show: bool) -> str:
    if not show or not reasoning:
        return ""
    trimmed = reasoning.strip()[:2000]
    return f"<blockquote expandable>{escape(trimmed)}</blockquote>\n"


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    if message is None or not message.text:
        return

    user = await ensure_user(update, context)
    if user is None:
        return

    settings = settings_of(context)
    limiter: RateLimiter = context.bot_data["ratelimiter"]
    client: DeepSeekClient = context.bot_data["llm"]

    if not limiter.take(user.user_id):
        await message.reply_text(
            f"Slow down a moment — try again in {limiter.retry_after(user.user_id)}s."
        )
        return

    mode = get_mode(user.mode)
    eff = resolve(mode, user.engine_override, user.effort_override, user.temp_override)

    if settings.daily_budget_usd > 0:
        spent = await db.spend_today(user.user_id)
        if spent >= settings.daily_budget_usd:
            await message.reply_text(
                f"💸 Daily budget reached (${spent:.3f} of "
                f"${settings.daily_budget_usd:.2f}). It resets at 00:00 UTC.\n"
                "See /stats for the breakdown."
            )
            return

    text = message.text.strip()
    messages = await memory.build_messages(
        user_id=user.user_id,
        mode=mode,
        user_text=text,
        custom_prompt=user.custom_system_prompt,
        max_turns=settings.max_context_turns,
    )

    use_stream = settings.stream_enabled and user.stream
    try:
        if use_stream:
            result = await _run_streaming(
                message, client, messages, eff, user, settings
            )
        else:
            result = await _run_blocking(message, client, messages, eff, user)
    except LLMError as exc:
        log.warning("LLM call failed for %s: %s", user.user_id, exc)
        await message.reply_text(exc.user_message)
        if isinstance(exc, InsufficientBalance) and settings.admin_user_id:
            await _tell_admin(context, settings.admin_user_id)
        return

    if result is None:
        return

    await memory.remember(user.user_id, mode, text, result.content)
    await db.log_usage(
        user_id=user.user_id,
        model=result.model,
        thinking=eff.thinking,
        effort=eff.api_effort,
        prompt_tokens=result.usage.prompt_tokens,
        cached_tokens=result.usage.cached_tokens,
        completion_tokens=result.usage.completion_tokens,
        reasoning_tokens=result.usage.reasoning_tokens,
        cost_usd=result.usage.cost_usd,
        latency_ms=result.latency_ms,
    )


async def _run_blocking(message, client, messages, eff, user):
    """Non-streaming path. Typing indicator plus a 'still thinking' nudge."""
    stop = asyncio.Event()
    typing = asyncio.create_task(_keep_typing(message.get_bot(), message.chat_id, stop))
    slow = asyncio.create_task(_slow_notice(message, stop))

    try:
        result = await client.complete(
            messages,
            model=eff.engine,
            thinking=eff.thinking,
            effort=eff.api_effort,
            temperature=eff.temperature,
        )
    finally:
        stop.set()
        _, notice = await asyncio.gather(typing, slow, return_exceptions=True)
        if isinstance(notice, Message):
            try:
                await notice.delete()
            except Exception:  # noqa: BLE001
                pass

    chunks = chunk_html(result.content)
    prefix = _header_for(user, eff) + _reasoning_block(
        result.reasoning, user.show_reasoning
    )
    if prefix:
        chunks[0] = prefix + chunks[0]
    for chunk in chunks:
        await _send_html(message, chunk)
    return result


async def _run_streaming(message, client, messages, eff, user, settings: Settings):
    """Streaming path: one message edited in place, split when it outgrows 4096.

    Edits are throttled on both axes — at least `stream_min_interval_s` apart
    AND at least `stream_min_chars` of new text. Time alone is not enough: a
    slow trickle would still burn an edit per token.
    """
    live = await message.reply_text("🤔 Thinking…")
    buffer = ""  # markdown belonging to the current live message
    reasoning = ""
    last_edit = 0.0
    last_len = 0
    saw_content = False
    result = None

    stop = asyncio.Event()
    typing = asyncio.create_task(_keep_typing(message.get_bot(), message.chat_id, stop))

    def render() -> str:
        return _header_for(user, eff) + md_to_html(buffer)

    try:
        async for chunk in client.stream(
            messages,
            model=eff.engine,
            thinking=eff.thinking,
            effort=eff.api_effort,
            temperature=eff.temperature,
        ):
            if chunk.done:
                result = chunk.result
                break

            if chunk.reasoning and not saw_content:
                reasoning += chunk.reasoning
                now = time.monotonic()
                if now - last_edit >= settings.stream_min_interval_s:
                    preview = escape(reasoning.strip()[-REASONING_PREVIEW_CHARS:])
                    await _edit_html(live, f"💭 <i>{preview}</i>")
                    last_edit = now
                continue

            if not chunk.content:
                continue

            if not saw_content:
                saw_content = True
                last_len = 0
            buffer += chunk.content

            # Outgrew one message: freeze this one and open the next.
            head, tail = split_for_stream(buffer, SAFE_LIMIT - 200)
            if head:
                buffer = head
                await _edit_html(live, render())
                buffer = tail
                live = await message.reply_text("…")
                last_len = 0
                last_edit = 0.0

            now = time.monotonic()
            grown = len(buffer) - last_len
            if (
                now - last_edit >= settings.stream_min_interval_s
                and grown >= settings.stream_min_chars
            ):
                await _edit_html(live, render())
                last_edit = now
                last_len = len(buffer)
    finally:
        stop.set()
        await asyncio.gather(typing, return_exceptions=True)

    if result is None:
        raise LLMError("stream ended without a result")

    # Always force a final edit — the throttle guarantees the last delta is
    # otherwise never drawn.
    final = _header_for(user, eff) + _reasoning_block(
        result.reasoning, user.show_reasoning
    ) + md_to_html(buffer)

    if len(final) <= SAFE_LIMIT:
        await _edit_html(live, final)
    else:
        parts = chunk_html(buffer)
        await _edit_html(live, _header_for(user, eff) + parts[0])
        for part in parts[1:]:
            await _send_html(message, part)
    return result


async def _tell_admin(context: ContextTypes.DEFAULT_TYPE, admin_id: int) -> None:
    try:
        await context.bot.send_message(
            admin_id, "🚨 DeepSeek returned 402 — the account is out of balance."
        )
    except Exception:  # noqa: BLE001
        log.exception("Could not notify admin")
