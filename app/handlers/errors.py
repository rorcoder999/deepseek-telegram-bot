"""Global error handler — the last line before a traceback vanishes into logs."""

from __future__ import annotations

import html
import logging
import traceback

from telegram import Update
from telegram.ext import ContextTypes

log = logging.getLogger(__name__)

GENERIC = "⚠️ Something broke on my side. It's logged — try again."


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.exception("Unhandled error while processing update", exc_info=context.error)

    if isinstance(update, Update) and update.effective_chat:
        try:
            await context.bot.send_message(update.effective_chat.id, GENERIC)
        except Exception:  # noqa: BLE001 - do not recurse into the error handler
            log.error("Could not deliver the error notice")

    settings = context.bot_data.get("settings")
    admin_id = getattr(settings, "admin_user_id", None)
    if not admin_id:
        return

    tb = "".join(
        traceback.format_exception(
            type(context.error), context.error, context.error.__traceback__
        )
    )[-2500:]
    try:
        await context.bot.send_message(
            admin_id,
            f"<b>Unhandled error</b>\n<pre>{html.escape(tb)}</pre>",
            parse_mode="HTML",
        )
    except Exception:  # noqa: BLE001
        log.error("Could not deliver the admin traceback")
