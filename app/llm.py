"""DeepSeek client — non-streaming, with retries and usage accounting.

Two API facts drive the shape of this module:

* Thinking mode is ON by default. If you want it off you must say so explicitly
  via extra_body {"thinking": {"type": "disabled"}}.
* Sampling params are silently ignored in thinking mode. No error, no warning.
  So we simply do not send them, rather than sending values that do nothing.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

from openai import AsyncOpenAI
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    InternalServerError,
    RateLimitError,
)

from .modes import ENGINE_FLASH, ENGINE_PRO

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
BEIJING = ZoneInfo("Asia/Shanghai")

# USD per 1M tokens.
PRICING: dict[str, dict[str, float]] = {
    ENGINE_FLASH: {"cache_hit": 0.0028, "cache_miss": 0.14, "output": 0.28},
    ENGINE_PRO: {"cache_hit": 0.003625, "cache_miss": 0.435, "output": 0.87},
}

# Announced but not live yet. 09:00-12:00 and 14:00-18:00 Beijing.
PEAK_WINDOWS = ((dtime(9, 0), dtime(12, 0)), (dtime(14, 0), dtime(18, 0)))
PEAK_MULTIPLIER = 2.0


class LLMError(RuntimeError):
    """Base for anything the handler should turn into a user-facing message."""

    user_message = "⚠️ Something went wrong talking to the model. Try again."


class InsufficientBalance(LLMError):
    user_message = "⚠️ Service temporarily unavailable."


class ModelBusy(LLMError):
    user_message = "⚠️ The model is busy right now. Give it a few seconds and retry."


class ModelTimeout(LLMError):
    user_message = "⏱️ That took too long and timed out. Try a shorter prompt, or /mode chat."


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0


@dataclass(frozen=True, slots=True)
class LLMResult:
    content: str
    reasoning: str | None
    model: str
    usage: Usage
    latency_ms: int


def is_peak(now: datetime | None = None) -> bool:
    now = (now or datetime.now(BEIJING)).astimezone(BEIJING).time()
    return any(start <= now < end for start, end in PEAK_WINDOWS)


def price(
    model: str,
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
    peak_enabled: bool = False,
) -> float:
    """Cost in USD. Reasoning tokens bill as output and are already counted in
    completion_tokens, which is why a pro/max query can be 100x a flash chat."""
    table = PRICING.get(model)
    if not table:
        return 0.0
    miss = max(prompt_tokens - cached_tokens, 0)
    usd = (
        cached_tokens * table["cache_hit"]
        + miss * table["cache_miss"]
        + completion_tokens * table["output"]
    ) / 1_000_000
    if peak_enabled and is_peak():
        usd *= PEAK_MULTIPLIER
    return usd


class DeepSeekClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        timeout_s: float = 120.0,
        peak_pricing: bool = False,
    ) -> None:
        self._client = AsyncOpenAI(
            api_key=api_key, base_url=base_url, timeout=timeout_s, max_retries=0
        )
        self._peak_pricing = peak_pricing

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        thinking: bool,
        effort: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResult:
        extra_body: dict[str, object] = {}
        kwargs: dict[str, object] = {}

        if thinking:
            extra_body["reasoning_effort"] = effort or "high"
        else:
            extra_body["thinking"] = {"type": "disabled"}
            if temperature is not None:
                kwargs["temperature"] = temperature
        if max_tokens:
            kwargs["max_tokens"] = max_tokens

        started = time.monotonic()
        last_exc: Exception | None = None

        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                resp = await self._client.chat.completions.create(
                    model=model,
                    messages=messages,  # type: ignore[arg-type]
                    extra_body=extra_body,
                    **kwargs,
                )
                break
            except APITimeoutError as exc:
                raise ModelTimeout(str(exc)) from exc
            except (RateLimitError, InternalServerError, APIConnectionError) as exc:
                last_exc = exc
                if attempt == MAX_ATTEMPTS:
                    raise ModelBusy(str(exc)) from exc
                await asyncio.sleep(_backoff(attempt))
            except APIStatusError as exc:
                if exc.status_code == 402:
                    raise InsufficientBalance(str(exc)) from exc
                if exc.status_code in (429, 503, 500, 502, 504):
                    last_exc = exc
                    if attempt == MAX_ATTEMPTS:
                        raise ModelBusy(str(exc)) from exc
                    await asyncio.sleep(_backoff(attempt))
                    continue
                raise LLMError(f"{exc.status_code}: {exc}") from exc
        else:  # pragma: no cover - loop always breaks or raises
            raise ModelBusy(str(last_exc))

        latency_ms = int((time.monotonic() - started) * 1000)
        choice = resp.choices[0]
        content = (choice.message.content or "").strip()
        reasoning = getattr(choice.message, "reasoning_content", None)

        u = resp.usage
        prompt_tokens = getattr(u, "prompt_tokens", 0) or 0
        completion_tokens = getattr(u, "completion_tokens", 0) or 0
        cached = 0
        details = getattr(u, "prompt_tokens_details", None)
        if details is not None:
            cached = getattr(details, "cached_tokens", 0) or 0
        elif getattr(u, "prompt_cache_hit_tokens", None) is not None:
            cached = u.prompt_cache_hit_tokens or 0  # type: ignore[attr-defined]
        reasoning_tokens = 0
        cdetails = getattr(u, "completion_tokens_details", None)
        if cdetails is not None:
            reasoning_tokens = getattr(cdetails, "reasoning_tokens", 0) or 0

        usage = Usage(
            prompt_tokens=prompt_tokens,
            cached_tokens=cached,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
            cost_usd=price(
                model, prompt_tokens, cached, completion_tokens, self._peak_pricing
            ),
        )

        if not content:
            raise LLMError("model returned an empty response")

        log.info(
            "%s think=%s effort=%s in=%d (cached %d) out=%d (reason %d) "
            "$%.5f %dms",
            model,
            thinking,
            effort,
            prompt_tokens,
            cached,
            completion_tokens,
            reasoning_tokens,
            usage.cost_usd,
            latency_ms,
        )
        return LLMResult(content, reasoning, model, usage, latency_ms)


def _backoff(attempt: int) -> float:
    return min(2 ** attempt, 8) + random.uniform(0, 0.75)
