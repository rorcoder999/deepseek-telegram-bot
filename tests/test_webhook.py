"""Webhook auth. Both the path secret and the header secret must match."""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ.setdefault("DEEPSEEK_API_KEY", "sk-test")
os.environ.setdefault("WEBHOOK_SECRET", "s3cret")

from app.main import webhook  # noqa: E402

pytestmark = pytest.mark.asyncio

SECRET = "s3cret"


class FakeQueue:
    def __init__(self):
        self.items = []

    async def put(self, item):
        self.items.append(item)


def fake_request(header: str | None, payload: dict | None = None):
    queue = FakeQueue()
    application = SimpleNamespace(bot=None, update_queue=queue)

    async def json():
        if payload is None:
            raise ValueError("no body")
        return payload

    return SimpleNamespace(
        headers={"X-Telegram-Bot-Api-Secret-Token": header} if header else {},
        client=("1.2.3.4", 1234),
        app=SimpleNamespace(state=SimpleNamespace(application=application)),
        json=json,
    ), queue


async def test_wrong_path_secret_is_rejected():
    req, _ = fake_request(SECRET, {})
    assert (await webhook("not-the-secret", req)).status_code == 403


async def test_missing_header_secret_is_rejected():
    req, _ = fake_request(None, {})
    assert (await webhook(SECRET, req)).status_code == 403


async def test_wrong_header_secret_is_rejected():
    req, _ = fake_request("nope", {})
    assert (await webhook(SECRET, req)).status_code == 403


async def test_bad_json_body_is_a_400():
    req, _ = fake_request(SECRET, None)
    assert (await webhook(SECRET, req)).status_code == 400


async def test_unparseable_update_still_returns_200():
    # A non-2xx makes Telegram retry the same update forever.
    req, queue = fake_request(SECRET, {"nonsense": True})
    assert (await webhook(SECRET, req)).status_code == 200
    assert queue.items == []


async def test_valid_update_is_queued():
    payload = {
        "update_id": 1,
        "message": {
            "message_id": 7,
            "date": 1700000000,
            "chat": {"id": 42, "type": "private"},
            "from": {"id": 42, "is_bot": False, "first_name": "R"},
            "text": "hi",
        },
    }
    req, queue = fake_request(SECRET, payload)
    assert (await webhook(SECRET, req)).status_code == 200
    assert len(queue.items) == 1
    assert queue.items[0].message.text == "hi"
