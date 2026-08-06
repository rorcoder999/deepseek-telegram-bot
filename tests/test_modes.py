import pytest

from app.llm import PRICING, price
from app.modes import (
    ENGINE_FLASH,
    ENGINE_PRO,
    MODE_ORDER,
    MODE_REGISTRY,
    Mode,
    get_mode,
    header_line,
)


def test_registry_is_populated_and_ordered():
    assert len(MODE_REGISTRY) == 10
    assert MODE_ORDER[0] == "chat"
    assert set(MODE_ORDER) == set(MODE_REGISTRY)


@pytest.mark.parametrize("key", list(MODE_REGISTRY))
def test_temperature_is_none_exactly_when_thinking_is_on(key):
    mode = MODE_REGISTRY[key]
    assert (mode.temperature is None) is mode.thinking


@pytest.mark.parametrize("key", list(MODE_REGISTRY))
def test_effort_is_set_exactly_when_thinking_is_on(key):
    mode = MODE_REGISTRY[key]
    assert (mode.effort is not None) is mode.thinking


@pytest.mark.parametrize("key", list(MODE_REGISTRY))
def test_every_mode_targets_a_live_model(key):
    assert MODE_REGISTRY[key].engine in PRICING


def test_retired_models_are_absent():
    engines = {m.engine for m in MODE_REGISTRY.values()}
    assert not engines & {"deepseek-chat", "deepseek-reasoner"}


def test_thinking_mode_rejects_a_temperature():
    with pytest.raises(ValueError, match="ignored in thinking mode"):
        Mode(
            key="bad",
            label="bad",
            engine=ENGINE_PRO,
            thinking=True,
            effort="high",
            temperature=0.5,
            memory_turns=4,
            blurb="",
            system_prompt="",
        )


def test_non_thinking_mode_rejects_an_effort():
    with pytest.raises(ValueError, match="meaningless"):
        Mode(
            key="bad",
            label="bad",
            engine=ENGINE_FLASH,
            thinking=False,
            effort="high",
            temperature=None,
            memory_turns=4,
            blurb="",
            system_prompt="",
        )


def test_unknown_mode_falls_back_to_chat():
    assert get_mode("nonsense").key == "chat"
    assert get_mode(None).key == "chat"


def test_stateless_modes_keep_nothing():
    assert MODE_REGISTRY["translate"].stateless
    assert MODE_REGISTRY["summarize"].stateless
    assert not MODE_REGISTRY["chat"].stateless


def test_header_line():
    aero = MODE_REGISTRY["aero"]
    assert header_line(aero, aero.engine, "high") == "🚀 Aerospace · pro · think:high"
    chat = MODE_REGISTRY["chat"]
    assert header_line(chat, chat.engine, "off") == "💬 General Chat · flash · off"


# ------------------------------------------------------------------- pricing


def test_flash_message_costs_about_a_quarter_of_a_millicent():
    usd = price(ENGINE_FLASH, prompt_tokens=800, cached_tokens=0, completion_tokens=500)
    assert 0.00024 < usd < 0.00026


def test_cache_hits_are_two_orders_cheaper():
    hot = price(ENGINE_FLASH, 10_000, 10_000, 0)
    cold = price(ENGINE_FLASH, 10_000, 0, 0)
    assert cold / hot > 40


def test_pro_reasoning_output_dominates_cost():
    usd = price(ENGINE_PRO, 1_000, 0, 40_000)
    assert usd > 0.03


def test_unknown_model_costs_nothing_rather_than_crashing():
    assert price("deepseek-chat", 1000, 0, 1000) == 0.0
