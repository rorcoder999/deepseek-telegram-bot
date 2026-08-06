"""Override resolution — the logic that decides what actually hits the API."""

import pytest

from app.modes import (
    ENGINE_FLASH,
    ENGINE_PRO,
    FALLBACK_TEMPERATURE,
    MODE_REGISTRY,
    resolve,
)

CHAT = MODE_REGISTRY["chat"]        # flash, thinking off, temp 1.3
REASON = MODE_REGISTRY["reason"]    # pro, thinking high, temp None
CODE = MODE_REGISTRY["code"]        # flash, thinking low


def test_no_overrides_is_just_the_mode():
    eff = resolve(CHAT)
    assert (eff.engine, eff.effort, eff.temperature) == (ENGINE_FLASH, "off", 1.3)
    assert not eff.thinking
    assert not eff.overridden


def test_engine_override_applies():
    eff = resolve(CHAT, engine_override=ENGINE_PRO)
    assert eff.engine == ENGINE_PRO
    assert eff.overridden


def test_effort_override_turns_thinking_on_and_drops_temperature():
    eff = resolve(CHAT, effort_override="max")
    assert eff.thinking and eff.effort == "max"
    # The API would ignore a temperature here, so we must not carry one.
    assert eff.temperature is None
    assert eff.api_effort == "max"


def test_effort_off_on_a_thinking_mode_gets_a_usable_temperature():
    # Deep Reason has temperature None because it always thinks. Turning
    # thinking off must not leave us with no temperature at all.
    eff = resolve(REASON, effort_override="off")
    assert not eff.thinking
    assert eff.temperature == FALLBACK_TEMPERATURE
    assert eff.api_effort is None


def test_temp_override_is_ignored_while_thinking_is_on():
    eff = resolve(CODE, temp_override=0.2)
    assert eff.thinking
    assert eff.temperature is None


def test_temp_override_applies_once_thinking_is_off():
    eff = resolve(CODE, effort_override="off", temp_override=0.2)
    assert eff.temperature == 0.2


def test_garbage_overrides_fall_back_to_mode_defaults():
    eff = resolve(CHAT, engine_override="deepseek-chat", effort_override="turbo")
    assert eff.engine == ENGINE_FLASH
    assert eff.effort == "off"
    assert not eff.overridden


def test_header_reflects_the_effective_values_not_the_mode():
    eff = resolve(CHAT, engine_override=ENGINE_PRO, effort_override="xhigh")
    assert eff.header == "💬 General Chat · pro · think:xhigh"


@pytest.mark.parametrize("key", list(MODE_REGISTRY))
def test_resolve_never_pairs_thinking_with_a_temperature(key):
    for effort in (None, "off", "low", "high", "xhigh", "max"):
        eff = resolve(MODE_REGISTRY[key], effort_override=effort, temp_override=0.9)
        assert not (eff.thinking and eff.temperature is not None)
