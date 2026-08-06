"""FastAPI app: health check, Telegram webhook, lifecycle.

FastAPI rather than PTB's built-in webhook server because Render wants a real
health-check route, and PTB alone only serves the webhook path.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from telegram import BotCommand, Update
from telegram.ext import Application, ApplicationBuilder

from . import __version__, db, handlers
from .config import configure_logging, get_settings
from .llm import DeepSeekClient
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand("mode", "Switch mode"),
    BotCommand("engine", "Flash or Pro"),
    BotCommand("effort", "Thinking level"),
    BotCommand("temp", "Temperature (thinking off only)"),
    BotCommand("reset", "Clear this mode's history"),
    BotCommand("settings", "Show what is active"),
    BotCommand("stats", "Token spend"),
    BotCommand("stream", "Toggle live replies"),
    BotCommand("reasoning", "Toggle chain of thought"),
    BotCommand("header", "Toggle the reply header"),
    BotCommand("sysprompt", "Set your own system prompt (Custom mode)"),
    BotCommand("help", "Command reference"),
]


def build_application(settings) -> Application:  # noqa: ANN001 - Settings
    application: Application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .updater(None)  # webhook mode: FastAPI feeds the update queue
        .build()
    )
    application.bot_data["settings"] = settings
    application.bot_data["ratelimiter"] = RateLimiter(
        settings.rate_limit_burst, settings.rate_limit_per_minute
    )
    application.bot_data["llm"] = DeepSeekClient(
        api_key=settings.deepseek_api_key,
        base_url=settings.deepseek_base_url,
        timeout_s=settings.request_timeout_s,
        peak_pricing=settings.peak_pricing_enabled,
    )
    handlers.register(application)
    return application


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)
    log.info("Starting deepseek-telegram-bot %s", __version__)

    await db.init(settings.resolve_db_path())

    application = build_application(settings)
    await application.initialize()
    await application.start()
    app.state.application = application
    app.state.webhook_ok = False

    base = settings.base_url
    if not base:
        log.error(
            "No PUBLIC_BASE_URL / RENDER_EXTERNAL_URL — webhook not registered. "
            "The service will answer /healthz but ignore Telegram."
        )
    else:
        url = f"{base}/webhook/{settings.webhook_secret}"
        try:
            await application.bot.set_webhook(
                url=url,
                secret_token=settings.webhook_secret,
                allowed_updates=["message", "callback_query", "edited_message"],
                drop_pending_updates=True,
            )
            await application.bot.set_my_commands(COMMANDS)
            app.state.webhook_ok = True
            log.info("Webhook registered at %s/webhook/***", base)
        except Exception:  # noqa: BLE001 - never loop the deploy on this
            log.exception("set_webhook failed; /healthz stays up so you can debug")

    try:
        yield
    finally:
        log.info("Shutting down")
        try:
            await application.bot.delete_webhook()
        except Exception:  # noqa: BLE001
            log.warning("delete_webhook failed", exc_info=True)
        await application.stop()
        await application.shutdown()
        await application.bot_data["llm"].aclose()
        await db.close()


app = FastAPI(title="deepseek-telegram-bot", version=__version__, lifespan=lifespan)


@app.get("/healthz")
async def healthz() -> JSONResponse:
    ok = await db.healthy()
    return JSONResponse(
        {
            "status": "ok" if ok else "degraded",
            "version": __version__,
            "db": ok,
            "webhook": bool(getattr(app.state, "webhook_ok", False)),
        },
        status_code=200 if ok else 503,
    )


@app.get("/")
async def root() -> dict[str, str]:
    return {"service": "deepseek-telegram-bot", "version": __version__}


@app.post("/webhook/{secret}")
async def webhook(secret: str, request: Request) -> Response:
    settings = get_settings()

    # Two layers on purpose: the path secret keeps the endpoint unguessable, the
    # header secret survives the fact that Render logs full request URLs.
    header = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
    if secret != settings.webhook_secret or header != settings.webhook_secret:
        log.warning("Rejected webhook call from %s", request.client)
        return Response(status_code=403)

    application: Application = request.app.state.application
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return Response(status_code=400)

    try:
        update = Update.de_json(payload, application.bot)
    except Exception:  # noqa: BLE001 - de_json raises TypeError on junk payloads
        log.warning("Undecodable update dropped", exc_info=True)
        update = None
    if update is not None:
        await application.update_queue.put(update)
    # Always 200: a non-2xx makes Telegram retry the same update forever.
    return Response(status_code=200)
