"""Handler registration. Order matters: commands before the catch-all text handler."""

from __future__ import annotations

from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

from . import callbacks, chat, commands, errors


def register(application: Application) -> None:
    application.add_handler(CommandHandler("start", commands.start))
    application.add_handler(CommandHandler("help", commands.help_cmd))
    application.add_handler(CommandHandler("mode", commands.mode_cmd))
    application.add_handler(CommandHandler("modes", commands.mode_cmd))
    application.add_handler(CommandHandler("reset", commands.reset_cmd))
    application.add_handler(CommandHandler("settings", commands.settings_cmd))
    application.add_handler(CommandHandler("sysprompt", commands.sysprompt_cmd))
    application.add_handler(CommandHandler("header", commands.header_cmd))
    application.add_handler(CommandHandler("id", commands.id_cmd))

    application.add_handler(CommandHandler("engine", commands.engine_cmd))
    application.add_handler(CommandHandler("effort", commands.effort_cmd))
    application.add_handler(CommandHandler("temp", commands.temp_cmd))
    application.add_handler(CommandHandler("pin", commands.pin_cmd))
    application.add_handler(CommandHandler("clear", commands.clear_cmd))
    application.add_handler(CommandHandler("stream", commands.stream_cmd))
    application.add_handler(CommandHandler("reasoning", commands.reasoning_cmd))
    application.add_handler(CommandHandler("stats", commands.stats_cmd))
    application.add_handler(CommandHandler("broadcast", commands.broadcast_cmd))

    application.add_handler(CallbackQueryHandler(callbacks.on_callback))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, chat.on_text)
    )

    application.add_error_handler(errors.on_error)
