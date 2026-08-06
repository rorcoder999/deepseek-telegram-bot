"""Boot-time configuration. Validates env vars and fails fast."""

from __future__ import annotations

import logging
import os
import tempfile
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    telegram_bot_token: str
    deepseek_api_key: str
    webhook_secret: str

    deepseek_base_url: str = "https://api.deepseek.com"

    # Render injects RENDER_EXTERNAL_URL; PUBLIC_BASE_URL wins if both are set.
    public_base_url: str = ""
    render_external_url: str = ""

    # Comma-separated. Kept as a raw string so pydantic-settings does not try to
    # JSON-decode it (it does that for list/set-typed fields, which is a trap).
    allowed_user_ids: str = ""
    admin_user_id: int | None = None

    db_path: str = "/var/data/bot.db"
    default_mode: str = "chat"
    max_context_turns: int = 12
    peak_pricing_enabled: bool = False
    request_timeout_s: float = 120.0
    log_level: str = "INFO"
    log_format: str = "text"  # "text" | "json"

    # Per-user token bucket for the chat handler.
    rate_limit_burst: int = 4
    rate_limit_per_minute: float = 12.0

    # Per-user spend ceiling per UTC day. 0 disables the cap. One pro/max query
    # can run $0.02-0.10, so an unattended loop is a real way to lose money.
    daily_budget_usd: float = 1.0

    # Streaming edit throttle. Telegram floods if you edit faster than this.
    stream_enabled: bool = True
    stream_min_interval_s: float = 1.2
    stream_min_chars: int = 60

    stream_placeholder: str = Field(
        default="🤔 Thinking…", description="First message sent while generating."
    )

    @model_validator(mode="before")
    @classmethod
    def _blank_means_unset(cls, data: object) -> object:
        """Treat `KEY=` as "not set" rather than as the empty string.

        A blank line in .env is how you say "I don't have one of these", and
        both .env.example and render.yaml ship optional keys blank. Without
        this, `ADMIN_USER_ID=` fails int parsing and the whole service refuses
        to boot. Dropping the key instead lets the declared default apply — and
        a blanked-out *required* field still fails, with "field required",
        which is the error you actually want to read.
        """
        if isinstance(data, dict):
            return {
                k: v
                for k, v in data.items()
                if not (isinstance(v, str) and not v.strip())
            }
        return data

    @property
    def base_url(self) -> str:
        url = (self.public_base_url or self.render_external_url or "").rstrip("/")
        return url

    @property
    def allowlist(self) -> set[int]:
        out: set[int] = set()
        for chunk in self.allowed_user_ids.replace(";", ",").split(","):
            chunk = chunk.strip()
            if chunk:
                try:
                    out.add(int(chunk))
                except ValueError:
                    log.warning("Ignoring non-numeric ALLOWED_USER_IDS entry: %r", chunk)
        if self.admin_user_id:
            out.add(self.admin_user_id)
        return out

    def resolve_db_path(self) -> str:
        """Return a writable DB path.

        On Render the SQLite file lives on the mounted Disk. If the mount is
        missing (free tier, or local dev on Windows) we fall back to a temp file
        and shout about it, because that means the DB is wiped on restart.
        """
        target = Path(self.db_path)

        # /var/data is the Render Disk mount. Off Render it is meaningless —
        # and on Windows it silently resolves to C:\var\data, littering the
        # drive root with a directory nobody asked for.
        if not is_render() and str(target).replace("\\", "/").startswith("/var/data"):
            local = Path.cwd() / "bot.db"
            log.info("Not on Render — using %s instead of %s", local, target)
            target = local

        parent = target.parent
        try:
            parent.mkdir(parents=True, exist_ok=True)
            probe = parent / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return str(target)
        except OSError as exc:
            fallback = Path(tempfile.gettempdir()) / "bot.db"
            log.warning(
                "=" * 72
                + "\nDB_PATH %s is not writable (%s).\nFalling back to %s — "
                "history WILL be lost on redeploy/spin-down.\nMount a Render Disk "
                "at %s to make it durable.\n" % (target, exc, fallback, parent)
                + "=" * 72
            )
            return str(fallback)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]


class JsonFormatter(logging.Formatter):
    """Render logs as one JSON object per line, for Render's log search."""

    def format(self, record: logging.LogRecord) -> str:
        import json

        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("user_id", "mode", "model", "cost_usd", "latency_ms"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str, fmt: str = "text") -> None:
    handler = logging.StreamHandler()
    if fmt.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s")
        )
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        handlers=[handler],
        force=True,
    )
    # httpx logs every outbound request at INFO; that is one line per API call.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telegram.ext.Application").setLevel(logging.WARNING)


def is_render() -> bool:
    return bool(os.getenv("RENDER"))
