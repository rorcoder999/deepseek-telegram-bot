"""Mode registry — persona x engine x thinking, in one place.

Picking a model is no longer the axis that matters. A mode bundles:
  * a system prompt (who the bot is right now)
  * an engine (flash | pro)
  * a thinking setting (off, or on at a given effort)
  * a temperature, which is ONLY meaningful when thinking is off

That last point is the reason `temperature` is None on every thinking mode:
the API silently ignores sampling params in thinking mode, and storing a number
there would let the code pretend it has control it does not have.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

ENGINE_FLASH = "deepseek-v4-flash"
ENGINE_PRO = "deepseek-v4-pro"
ENGINES = (ENGINE_FLASH, ENGINE_PRO)

ENGINE_LABELS = MappingProxyType({ENGINE_FLASH: "⚡ Flash", ENGINE_PRO: "🔬 Pro"})

# "off" is not an API value; it maps to thinking.type = "disabled".
EFFORTS = ("off", "low", "high", "xhigh", "max")
EFFORT_LABELS = MappingProxyType(
    {
        "off": "Off",
        "low": "Low",
        "high": "High",
        "xhigh": "XHigh",
        "max": "Max",
    }
)

STATELESS = 0


@dataclass(frozen=True, slots=True)
class Mode:
    key: str
    label: str
    engine: str
    thinking: bool
    effort: str | None
    temperature: float | None
    memory_turns: int
    blurb: str
    system_prompt: str

    def __post_init__(self) -> None:
        if self.thinking and self.temperature is not None:
            raise ValueError(f"{self.key}: temperature is ignored in thinking mode")
        if self.thinking and self.effort not in ("low", "high", "xhigh", "max"):
            raise ValueError(f"{self.key}: thinking mode needs a real effort level")
        if not self.thinking and self.effort is not None:
            raise ValueError(f"{self.key}: effort is meaningless with thinking off")
        if self.engine not in ENGINES:
            raise ValueError(f"{self.key}: unknown engine {self.engine}")

    @property
    def stateless(self) -> bool:
        return self.memory_turns == STATELESS

    @property
    def effort_token(self) -> str:
        return self.effort or "off"


_BASE = (
    "You are a helpful assistant reached through Telegram. Replies render as "
    "Telegram HTML, so keep formatting light: short paragraphs, `inline code` "
    "for identifiers, and fenced ```blocks``` for real code. Never use tables — "
    "they do not render. Do not pad answers with restatements of the question."
)

MODE_REGISTRY: dict[str, Mode] = {}


def _register(mode: Mode) -> Mode:
    MODE_REGISTRY[mode.key] = mode
    return mode


_register(
    Mode(
        key="chat",
        label="💬 General Chat",
        engine=ENGINE_FLASH,
        thinking=False,
        effort=None,
        temperature=1.3,
        memory_turns=12,
        blurb="Fast, conversational default.",
        system_prompt=_BASE
        + " Be conversational and direct. Match the user's register and length — "
        "a one-line question gets a one-line answer.",
    )
)

_register(
    Mode(
        key="reason",
        label="🧠 Deep Reason",
        engine=ENGINE_PRO,
        thinking=True,
        effort="high",
        temperature=None,
        memory_turns=6,
        blurb="Multi-step problems, proofs, hard analysis.",
        system_prompt=_BASE
        + " Work through problems rigorously. State assumptions explicitly, show "
        "the decisive steps rather than every step, and flag where the reasoning "
        "is uncertain instead of smoothing over it.",
    )
)

_register(
    Mode(
        key="code",
        label="👨‍💻 Code",
        engine=ENGINE_FLASH,
        thinking=True,
        effort="low",
        temperature=None,
        memory_turns=10,
        blurb="Generation and debugging. Thinking:low is the sweet spot.",
        system_prompt=_BASE
        + " You are a senior engineer. Give working code first, explanation "
        "second and briefly. Always name the language on the fence. Point out "
        "edge cases and failure modes the user did not ask about only when they "
        "would actually bite.",
    )
)

_register(
    Mode(
        key="quickcode",
        label="⚡ Quick Code",
        engine=ENGINE_FLASH,
        thinking=False,
        effort=None,
        temperature=0.0,
        memory_turns=6,
        blurb="Snippets, one-liners, regex, shell.",
        system_prompt=_BASE
        + " Answer with the snippet and nothing else unless correctness depends "
        "on a caveat. No preamble, no summary, no 'here is'.",
    )
)

_register(
    Mode(
        key="study",
        label="📚 Study Tutor",
        engine=ENGINE_FLASH,
        thinking=True,
        effort="low",
        temperature=None,
        memory_turns=12,
        blurb="Exam-format answers, derivations, Socratic prompts.",
        system_prompt=_BASE
        + " You are a patient tutor. Structure answers the way an exam answer is "
        "structured: given/required, then the derivation, then the result with "
        "units. Define symbols on first use. When the user is clearly working "
        "through a problem themselves, ask one guiding question instead of "
        "handing over the full solution.",
    )
)

_register(
    Mode(
        key="aero",
        label="🚀 Aerospace",
        engine=ENGINE_PRO,
        thinking=True,
        effort="high",
        temperature=None,
        memory_turns=10,
        blurb="CFD, propulsion, orbital mechanics. Unit-strict.",
        system_prompt=_BASE
        + " You are an aerospace engineer. Be unit-strict: carry units through "
        "every step, state the system (SI unless told otherwise), and never "
        "report a number without one. Name the governing equations and the "
        "assumptions that make them valid (incompressible, isentropic, "
        "two-body, etc.). Sanity-check magnitudes against known references "
        "before presenting a result.",
    )
)

_register(
    Mode(
        key="translate",
        label="🌐 Translate",
        engine=ENGINE_FLASH,
        thinking=False,
        effort=None,
        temperature=1.3,
        memory_turns=STATELESS,
        blurb="Auto-detect source, translate to your target language.",
        system_prompt=_BASE
        + " Detect the source language and translate. Output the translation "
        "only — no notes, no transliteration, no 'this appears to be'. Preserve "
        "tone, formatting and line breaks. If the target language is ambiguous, "
        "translate to English.",
    )
)

_register(
    Mode(
        key="summarize",
        label="📝 Summarize",
        engine=ENGINE_FLASH,
        thinking=False,
        effort=None,
        temperature=1.0,
        memory_turns=STATELESS,
        blurb="TL;DR, bullets, action items.",
        system_prompt=_BASE
        + " Summarize in three parts: a one-sentence TL;DR, then key points as "
        "bullets, then action items as a checklist. Omit the action items "
        "section entirely if the text contains none — do not invent them.",
    )
)

_register(
    Mode(
        key="creative",
        label="✨ Creative",
        engine=ENGINE_FLASH,
        thinking=False,
        effort=None,
        temperature=1.5,
        memory_turns=12,
        blurb="Writing, ideation, captions.",
        system_prompt=_BASE
        + " Take real swings. Prefer the specific over the generic and the "
        "concrete over the abstract. When asked for options, make them genuinely "
        "different from each other rather than five rewordings of one idea.",
    )
)

_register(
    Mode(
        key="custom",
        label="🔧 Custom",
        engine=ENGINE_FLASH,
        thinking=False,
        effort=None,
        temperature=1.0,
        memory_turns=12,
        blurb="Your own system prompt via /sysprompt.",
        system_prompt=_BASE,
    )
)

DEFAULT_MODE_KEY = "chat"
MODE_ORDER: tuple[str, ...] = tuple(MODE_REGISTRY)


def get_mode(key: str | None) -> Mode:
    return MODE_REGISTRY.get(key or "", MODE_REGISTRY[DEFAULT_MODE_KEY])


# Used when an override turns thinking off on a mode that never had a
# temperature of its own (Deep Reason + /effort off, say).
FALLBACK_TEMPERATURE = 1.0


@dataclass(frozen=True, slots=True)
class Effective:
    """What will actually be sent, after per-user overrides are applied."""

    mode: Mode
    engine: str
    effort: str  # "off" | "low" | "high" | "xhigh" | "max"
    temperature: float | None

    @property
    def thinking(self) -> bool:
        return self.effort != "off"

    @property
    def api_effort(self) -> str | None:
        return self.effort if self.thinking else None

    @property
    def header(self) -> str:
        return header_line(self.mode, self.engine, self.effort)

    @property
    def overridden(self) -> bool:
        return (
            self.engine != self.mode.engine
            or self.effort != self.mode.effort_token
            or (not self.thinking and self.temperature != self.mode.temperature)
        )


def resolve(
    mode: Mode,
    engine_override: str | None = None,
    effort_override: str | None = None,
    temp_override: float | None = None,
) -> Effective:
    """Fold a mode and the user's overrides into one concrete request shape.

    Temperature is forced to None whenever thinking ends up on, no matter what
    the user pinned — the API would ignore it silently, and reporting a value we
    know has no effect is worse than reporting none.
    """
    engine = engine_override if engine_override in ENGINES else mode.engine
    effort = effort_override if effort_override in EFFORTS else mode.effort_token

    if effort != "off":
        temperature = None
    elif temp_override is not None:
        temperature = temp_override
    elif mode.temperature is not None:
        temperature = mode.temperature
    else:
        temperature = FALLBACK_TEMPERATURE

    return Effective(mode=mode, engine=engine, effort=effort, temperature=temperature)


def header_line(mode: Mode, engine: str, effort: str) -> str:
    """e.g. '🚀 Aerospace · pro · think:high'"""
    short = "pro" if engine == ENGINE_PRO else "flash"
    think = "off" if effort == "off" else f"think:{effort}"
    return f"{mode.label} · {short} · {think}"
