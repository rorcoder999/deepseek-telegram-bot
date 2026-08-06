"""The main text handler: allowlist -> context -> DeepSeek -> formatted reply."""

from __future__ import annotations

import asyncio
import logging

from telegram import Message, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from .. import db, memory
from ..llm import DeepSeekClient, LLMError
from ..modes import get_mode, header_line
from ..ratelimit import RateLimiter
from ..telegram_fmt import chunk_html, escape, strip_tags
from .access import ensure_user, settings_of

log = logging.getLogger(__name__)

TYPING_REFRESH_S = 4.0
SLOW_NOTICE_AFTER_S = 20.0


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


async def _send_html(message: Message, html: str) -> None:
    """Send as HTML; on a parse error fall back to plain text.

    A formatting bug must never eat a reply — a plain-text answer beats none.
    """
    try:
        await message.reply_text(
            html, parse_mode=ParseMode.HTML, disable_web_page_preview=True
        )
    except BadRequest as exc:
        if "parse" not in str(exc).lower() and "entit" not in str(exc).lower():
            raise
        log.warning("HTML parse failed (%s); resending as plain text", exc)
        await message.reply_text(strip_tags(html), disable_web_page_preview=True)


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
    text = message.text.strip()

    messages = await memory.build_messages(
        user_id=user.user_id,
        mode=mode,
        user_text=text,
        custom_prompt=user.custom_system_prompt,
        max_turns=settings.max_context_turns,
    )

    stop = asyncio.Event()
    typing = asyncio.create_task(_keep_typing(context.bot, message.chat_id, stop))
    slow = asyncio.create_task(_slow_notice(message, stop))

    try:
        result = await client.complete(
            messages,
            model=mode.engine,
            thinking=mode.thinking,
            effort=mode.effort,
            temperature=mode.temperature,
        )
    except LLMError as exc:
        log.warning("LLM call failed for %s: %s", user.user_id, exc)
        await message.reply_text(exc.user_message)
        if settings.admin_user_id and isinstance(exc, LLMError):
            await _tell_admin(context, settings.admin_user_id, exc)
        return
    finally:
        stop.set()
        _, notice = await asyncio.gather(typing, slow, return_exceptions=True)
        if isinstance(notice, Message):
            try:
                await notice.delete()
            except Exception:  # noqa: BLE001
                pass

    await memory.remember(user.user_id, mode, text, result.content)
    await db.log_usage(
        user_id=user.user_id,
        model=result.model,
        thinking=mode.thinking,
        effort=mode.effort,
        prompt_tokens=result.usage.prompt_tokens,
        cached_tokens=result.usage.cached_tokens,
        completion_tokens=result.usage.completion_tokens,
        reasoning_tokens=result.usage.reasoning_tokens,
        cost_usd=result.usage.cost_usd,
        latency_ms=result.latency_ms,
    )

    chunks = chunk_html(result.content)
    if user.show_header:
        header = header_line(mode, mode.engine, mode.effort_token)
        chunks[0] = f"<i>{escape(header)}</i>\n\n{chunks[0]}"

    for chunk in chunks:
        await _send_html(message, chunk)


async def _tell_admin(context: ContextTypes.DEFAULT_TYPE, admin_id: int, exc: Exception) -> None:
    from ..llm import InsufficientBalance

    if not isinstance(exc, InsufficientBalance):
        return
    try:
        await context.bot.send_message(
            admin_id, "🚨 DeepSeek returned 402 — the account is out of balance."
        )
    except Exception:  # noqa: BLE001
        log.exception("Could not notify admin")
