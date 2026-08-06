"""The streaming reply loop, driven by a fake client and fake Telegram objects.

This is the riskiest code in the bot — it edits a live message on a throttle
and has to open a new one when the reply outgrows 4096 characters.
"""

from types import SimpleNamespace

import pytest

from app import db
from app.handlers import chat as chat_handler
from app.llm import LLMResult, StreamChunk, Usage
from app.modes import MODE_REGISTRY, resolve
from app.telegram_fmt import strip_tags

pytestmark = pytest.mark.asyncio


class FakeBot:
    async def send_chat_action(self, *a, **kw):
        return True


class FakeMessage:
    """Stands in for both the user's message and the bot's live reply."""

    def __init__(self, chat_id=1, sent=None):
        self.chat_id = chat_id
        self.text = ""
        self.edits: list[str] = []
        self.sent: list["FakeMessage"] = sent if sent is not None else []

    def get_bot(self):
        return FakeBot()

    async def reply_text(self, text, **kw):
        child = FakeMessage(self.chat_id, self.sent)
        child.text = text
        self.sent.append(child)
        return child

    async def edit_text(self, text, **kw):
        self.text = text
        self.edits.append(text)
        return self

    async def delete(self):
        return True


class FakeClient:
    def __init__(self, content_parts, reasoning_parts=(), model="deepseek-v4-flash"):
        self.content_parts = content_parts
        self.reasoning_parts = list(reasoning_parts)
        self.model = model
        self.calls: list[dict] = []

    async def stream(self, messages, **kw):
        self.calls.append(kw)
        for part in self.reasoning_parts:
            yield StreamChunk(reasoning=part)
        for part in self.content_parts:
            yield StreamChunk(content=part)
        yield StreamChunk(
            done=True,
            result=LLMResult(
                content="".join(self.content_parts).strip(),
                reasoning="".join(self.reasoning_parts) or None,
                model=self.model,
                usage=Usage(prompt_tokens=10, completion_tokens=20, cost_usd=0.0001),
                latency_ms=42,
            ),
        )


def make_user(**kw):
    defaults = dict(
        user_id=1, username="u", first_name="U", mode="chat",
        engine_override=None, effort_override=None, temp_override=None,
        pinned=False, custom_system_prompt=None, show_header=False,
        show_reasoning=False, stream=True, is_allowed=True,
    )
    defaults.update(kw)
    return db.User(**defaults)


def make_settings(**kw):
    defaults = dict(stream_min_interval_s=0.0, stream_min_chars=1)
    defaults.update(kw)
    return SimpleNamespace(**defaults)


async def run(client, user=None, settings=None, mode="chat"):
    message = FakeMessage()
    eff = resolve(MODE_REGISTRY[mode])
    result = await chat_handler._run_streaming(
        message, client, [], eff, user or make_user(), settings or make_settings()
    )
    return message, result


async def test_full_content_reaches_the_final_message():
    client = FakeClient(["Hello ", "there, ", "world."])
    message, result = await run(client)
    live = message.sent[0]
    assert result.content == "Hello there, world."
    assert strip_tags(live.text) == "Hello there, world."


async def test_final_edit_always_happens_even_when_throttled_out():
    # A throttle this long means no mid-stream edit can fire; the last delta
    # must still be drawn.
    client = FakeClient(["part one ", "part two ", "part three"])
    message, _ = await run(client, settings=make_settings(stream_min_interval_s=999))
    live = message.sent[0]
    assert "part three" in strip_tags(live.text)


async def test_throttle_limits_the_number_of_edits():
    client = FakeClient([f"token{i} " for i in range(200)])
    message, _ = await run(client, settings=make_settings(stream_min_interval_s=999))
    live = message.sent[0]
    assert len(live.edits) <= 2  # the forced final edit, give or take


async def test_no_throttle_edits_often():
    client = FakeClient([f"token{i} " for i in range(30)])
    message, _ = await run(client)
    assert len(message.sent[0].edits) > 5


async def test_long_reply_opens_additional_messages():
    client = FakeClient(["word " * 100 for _ in range(20)])
    message, result = await run(client)
    assert len(message.sent) > 1, "should have spilled into a second message"
    joined = " ".join(strip_tags(m.text) for m in message.sent)
    assert joined.count("word") > 1500


async def test_code_fence_survives_a_spill_into_a_new_message():
    body = "".join(f"line_{i} = {i}\n" for i in range(800))
    client = FakeClient(["```python\n", body, "```"])
    message, _ = await run(client)
    assert len(message.sent) > 1
    for m in message.sent:
        text = m.text
        assert text.count("<pre>") == text.count("</pre>")
        assert text.count("<code") == text.count("</code>")


async def test_reasoning_is_previewed_while_thinking_then_replaced():
    client = FakeClient(["The answer is 4."], reasoning_parts=["Let me ", "think…"])
    message, _ = await run(client, mode="reason")
    live = message.sent[0]
    assert any("💭" in e for e in live.edits), "no thinking preview was shown"
    assert "💭" not in live.text, "preview should be replaced by the answer"
    assert strip_tags(live.text) == "The answer is 4."


async def test_reasoning_block_is_shown_only_when_enabled():
    client = FakeClient(["Answer."], reasoning_parts=["secret chain"])
    _, _ = await run(client, user=make_user(show_reasoning=False), mode="reason")

    message, _ = await run(client, user=make_user(show_reasoning=True), mode="reason")
    assert "secret chain" in message.sent[0].text
    assert "blockquote" in message.sent[0].text

    message2, _ = await run(client, user=make_user(show_reasoning=False), mode="reason")
    assert "secret chain" not in message2.sent[0].text


async def test_header_is_prepended_when_enabled():
    client = FakeClient(["hi"])
    message, _ = await run(client, user=make_user(show_header=True))
    assert "General Chat" in message.sent[0].text


async def test_thinking_mode_sends_no_temperature():
    client = FakeClient(["ok"])
    await run(client, mode="reason")
    assert client.calls[0]["temperature"] is None
    assert client.calls[0]["effort"] == "high"


async def test_non_thinking_mode_sends_its_temperature():
    client = FakeClient(["ok"])
    await run(client, mode="chat")
    assert client.calls[0]["temperature"] == 1.3
    assert client.calls[0]["effort"] is None
