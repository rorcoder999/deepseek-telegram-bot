"""Test isolation.

Two things matter here. Settings must not read the developer's real .env — a
suite whose result depends on whichever token happens to be in a local file is
not a test suite. And the env must be fully populated before any test module
imports app.main, which builds Settings at import time.
"""

import os

TEST_ENV = {
    "TELEGRAM_BOT_TOKEN": "123456:test-token",
    "DEEPSEEK_API_KEY": "sk-test",
    "WEBHOOK_SECRET": "s3cret",
    "PUBLIC_BASE_URL": "https://example.test",
    "ALLOWED_USER_IDS": "",
    "ADMIN_USER_ID": "",
    "DB_PATH": "",  # blank on purpose: exercises the fallback path
    "LOG_LEVEL": "WARNING",
}
os.environ.update(TEST_ENV)

from app.config import Settings, get_settings  # noqa: E402

# Ignore .env entirely for the duration of the run.
Settings.model_config["env_file"] = None
get_settings.cache_clear()
