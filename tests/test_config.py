"""Config parsing. Every one of these is a way the service can fail to boot."""

import pytest
from pydantic import ValidationError

from app.config import Settings

REQUIRED = {
    "TELEGRAM_BOT_TOKEN": "123:tok",
    "DEEPSEEK_API_KEY": "sk-x",
    "WEBHOOK_SECRET": "abc",
}


def build(monkeypatch, **overrides) -> Settings:
    for key, value in {**REQUIRED, **overrides}.items():
        monkeypatch.setenv(key, value)
    return Settings()


def test_blank_optional_int_does_not_crash_boot(monkeypatch):
    # .env.example ships ADMIN_USER_ID= blank; that must mean "unset", not "".
    settings = build(monkeypatch, ADMIN_USER_ID="")
    assert settings.admin_user_id is None


def test_blank_optional_bool_falls_back_to_default(monkeypatch):
    assert build(monkeypatch, PEAK_PRICING_ENABLED="").peak_pricing_enabled is False


def test_blank_optional_int_with_a_default_falls_back(monkeypatch):
    assert build(monkeypatch, MAX_CONTEXT_TURNS="").max_context_turns == 12


def test_blank_required_field_still_fails_loudly(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:tok")
    monkeypatch.setenv("WEBHOOK_SECRET", "abc")
    with pytest.raises(ValidationError, match="deepseek_api_key"):
        Settings()


def test_admin_is_always_on_the_allowlist(monkeypatch):
    settings = build(monkeypatch, ALLOWED_USER_IDS="111,222", ADMIN_USER_ID="999")
    assert settings.allowlist == {111, 222, 999}


def test_allowlist_tolerates_spaces_and_trailing_commas(monkeypatch):
    settings = build(monkeypatch, ALLOWED_USER_IDS=" 111 , 222, ", ADMIN_USER_ID="")
    assert settings.allowlist == {111, 222}


def test_allowlist_skips_garbage_instead_of_crashing(monkeypatch):
    # A typo in one id must not lock everyone out at boot.
    settings = build(monkeypatch, ALLOWED_USER_IDS="111,oops,222", ADMIN_USER_ID="")
    assert settings.allowlist == {111, 222}


def test_empty_allowlist_means_open(monkeypatch):
    assert build(monkeypatch, ALLOWED_USER_IDS="", ADMIN_USER_ID="") .allowlist == set()


def test_public_base_url_wins_over_render_external_url(monkeypatch):
    settings = build(
        monkeypatch,
        PUBLIC_BASE_URL="https://mine.example",
        RENDER_EXTERNAL_URL="https://render.example",
    )
    assert settings.base_url == "https://mine.example"


def test_render_external_url_is_the_fallback(monkeypatch):
    settings = build(
        monkeypatch, PUBLIC_BASE_URL="", RENDER_EXTERNAL_URL="https://render.example"
    )
    assert settings.base_url == "https://render.example"


def test_trailing_slash_is_stripped_so_the_webhook_url_is_not_doubled(monkeypatch):
    settings = build(monkeypatch, PUBLIC_BASE_URL="https://x.example/")
    assert settings.base_url == "https://x.example"


def test_unwritable_db_path_falls_back_instead_of_raising(monkeypatch, tmp_path):
    # Parent is a regular file, so mkdir fails on every platform. (A bare
    # "/nope/bot.db" is no good here: on Windows that is C:\nope, which the
    # user can happily create.)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    settings = build(monkeypatch, DB_PATH=str(blocker / "bot.db"))

    resolved = settings.resolve_db_path()
    assert resolved.endswith("bot.db")
    assert str(blocker) not in resolved  # fell back somewhere else entirely


def test_render_disk_path_is_redirected_locally(monkeypatch):
    # Off Render, /var/data means nothing — and on Windows it resolves to
    # C:\var\data, creating a junk directory at the drive root.
    monkeypatch.delenv("RENDER", raising=False)
    settings = build(monkeypatch, DB_PATH="/var/data/bot.db")
    resolved = settings.resolve_db_path().replace("\\", "/")
    assert not resolved.startswith("/var/data")
    assert "var/data" not in resolved
    assert resolved.endswith("bot.db")


def test_render_disk_path_is_honoured_on_render(monkeypatch, tmp_path):
    monkeypatch.setenv("RENDER", "true")
    mount = tmp_path / "var" / "data"
    settings = build(monkeypatch, DB_PATH=str(mount / "bot.db"))
    assert settings.resolve_db_path() == str(mount / "bot.db")


def test_writable_db_path_is_used_as_given(monkeypatch, tmp_path):
    target = tmp_path / "data" / "bot.db"
    settings = build(monkeypatch, DB_PATH=str(target))
    assert settings.resolve_db_path() == str(target)
