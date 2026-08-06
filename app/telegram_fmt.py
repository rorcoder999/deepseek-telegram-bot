"""Markdown -> Telegram HTML, plus 4096-safe chunking.

This is where most Telegram bots break, so the design is deliberately blunt:

1. Parse the model's markdown into blocks (fenced code is atomic-ish, the rest
   is prose).
2. Split blocks until each one renders under the limit. A code block that is
   too long is split into several *complete* fences — a chunk boundary never
   lands inside a fence, because Telegram would render the orphan half as
   literal backticks.
3. Render each block to HTML and greedily pack blocks into chunks.

Rendering last means every chunk is independently well-formed HTML. Splitting
already-rendered HTML would risk cutting a tag in half.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Callable

TELEGRAM_LIMIT = 4096
# Leave room for the mode header and any suffix the caller prepends.
SAFE_LIMIT = 3800

_FENCE_OPEN = re.compile(r"^\s*```([^\n`]*)\s*$")
_FENCE_ANY = re.compile(r"^\s*```")


@dataclass(frozen=True, slots=True)
class Block:
    kind: str  # "text" | "code"
    text: str
    lang: str = ""
    # Set on fragments produced by a mid-line hard split. Those must each become
    # their own message: gluing them back together with a blank-line separator
    # would inject characters the model never wrote.
    atomic: bool = False


# --------------------------------------------------------------------- escaping


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


_TAG_RE = re.compile(r"<[^>]+>")


def strip_tags(html: str) -> str:
    """Fallback path: HTML -> plain text, for when Telegram rejects our markup."""
    out = _TAG_RE.sub("", html)
    return (
        out.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", '"')
        .replace("&amp;", "&")
    )


# --------------------------------------------------------------------- parsing


def parse_blocks(md: str) -> list[Block]:
    blocks: list[Block] = []
    buf: list[str] = []
    code: list[str] | None = None
    lang = ""

    def flush_text() -> None:
        if buf:
            joined = "\n".join(buf).strip("\n")
            if joined.strip():
                blocks.append(Block("text", joined))
            buf.clear()

    for line in md.split("\n"):
        if code is None:
            m = _FENCE_OPEN.match(line)
            if m:
                flush_text()
                code = []
                lang = m.group(1).strip()
                continue
            buf.append(line)
        else:
            if _FENCE_ANY.match(line):
                blocks.append(Block("code", "\n".join(code), lang))
                code = None
                lang = ""
                continue
            code.append(line)

    if code is not None:
        # Unterminated fence — the model got cut off. Keep it as code anyway.
        blocks.append(Block("code", "\n".join(code), lang))
    flush_text()
    return blocks


# -------------------------------------------------------------------- rendering

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)
_BOLD_ALT = re.compile(r"(?<![\w_])__(.+?)__(?![\w_])", re.S)
_STRIKE = re.compile(r"~~(.+?)~~", re.S)
_ITALIC_STAR = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])")
_ITALIC_US = re.compile(r"(?<![\w_])_([^_\n]+)_(?![\w_])")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.M)
_HRULE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$", re.M)
_BULLET = re.compile(r"^(\s*)[-*+]\s+", re.M)
_QUOTE = re.compile(r"^\s{0,3}&gt;\s?(.*)$", re.M)

_PLACEHOLDER = "\x00CODE{}\x00"


def render_text(text: str) -> str:
    """Inline markdown -> Telegram HTML for a prose block."""
    # Pull inline code out first so its contents are never treated as markup.
    spans: list[str] = []

    def stash(m: re.Match[str]) -> str:
        spans.append(m.group(1))
        return _PLACEHOLDER.format(len(spans) - 1)

    text = _INLINE_CODE.sub(stash, text)
    text = escape(text)

    # Block-ish constructs first; they anchor to line starts.
    text = _HRULE.sub("──────────", text)
    text = _HEADING.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _QUOTE.sub(lambda m: f"<blockquote>{m.group(1)}</blockquote>", text)
    text = _BULLET.sub(lambda m: f"{m.group(1)}• ", text)

    # Then inline emphasis. Order matters: ** before *, __ before _.
    text = _LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _BOLD_ALT.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _STRIKE.sub(lambda m: f"<s>{m.group(1)}</s>", text)
    text = _ITALIC_STAR.sub(lambda m: f"<i>{m.group(1)}</i>", text)
    text = _ITALIC_US.sub(lambda m: f"<i>{m.group(1)}</i>", text)

    for i, span in enumerate(spans):
        text = text.replace(_PLACEHOLDER.format(i), f"<code>{escape(span)}</code>")
    return text.strip()


def render_block(block: Block) -> str:
    if block.kind == "code":
        body = escape(block.text)
        cls = f' class="language-{block.lang}"' if block.lang.isidentifier() else ""
        return f"<pre><code{cls}>{body}</code></pre>"
    return render_text(block.text)


def md_to_html(md: str) -> str:
    return "\n\n".join(
        h for h in (render_block(b) for b in parse_blocks(md)) if h
    ).strip()


# --------------------------------------------------------------------- chunking


def _hard_split(line: str, limit: int, make: Callable[[str], Block]) -> list[Block]:
    """Split a single oversized line, measuring the *rendered* size.

    A raw character budget is not usable here: `&` becomes `&amp;`, so a
    fixed-width slice can render at five times its length. Instead take as much
    as possible and shrink proportionally until it actually fits.
    """
    out: list[Block] = []
    rest = line
    while rest:
        take = len(rest)
        while take > 1:
            rendered = len(render_block(make(rest[:take])))
            if rendered <= limit:
                break
            take = max(1, int(take * limit / rendered) - 1)
        out.append(replace(make(rest[:take]), atomic=True))
        rest = rest[take:]
    return out


def _pack_lines(
    lines: list[str], limit: int, make: Callable[[str], Block]
) -> list[Block]:
    """Greedily group lines into blocks that each render under `limit`."""
    out: list[Block] = []
    chunk: list[str] = []

    def flush() -> None:
        if chunk:
            out.append(make("\n".join(chunk)))
            chunk.clear()

    for line in lines:
        if len(render_block(make(line))) > limit:
            flush()
            out.extend(_hard_split(line, limit, make))
            continue
        if chunk and len(render_block(make("\n".join([*chunk, line])))) > limit:
            flush()
        chunk.append(line)
    flush()
    return out


def _split_text_block(block: Block, limit: int) -> list[Block]:
    """Break a prose block on the nicest boundary that fits."""
    if len(render_block(block)) <= limit:
        return [block]

    make = lambda s: Block("text", s)  # noqa: E731
    out: list[Block] = []
    for para in block.text.split("\n\n"):
        if not para.strip():
            continue
        candidate = make(para)
        if len(render_block(candidate)) <= limit:
            out.append(candidate)
        else:
            out.extend(_pack_lines(para.split("\n"), limit, make))
    return out or [block]


def _split_code_block(block: Block, limit: int) -> list[Block]:
    """Break a code block into several complete fences, never a torn one."""
    if len(render_block(block)) <= limit:
        return [block]
    make = lambda s: replace(block, text=s)  # noqa: E731
    return _pack_lines(block.text.split("\n"), limit, make) or [block]


def fence_state(md: str) -> tuple[bool, str]:
    """Is the markdown currently inside a code fence, and in what language?"""
    inside, lang = False, ""
    for line in md.split("\n"):
        if not _FENCE_ANY.match(line):
            continue
        if inside:
            inside, lang = False, ""
        else:
            m = _FENCE_OPEN.match(line)
            inside, lang = True, (m.group(1).strip() if m else "")
    return inside, lang


def split_for_stream(md: str, limit: int = SAFE_LIMIT) -> tuple[str, str]:
    """Cut a growing stream buffer into (finished, carry-on).

    Used when a streamed reply outgrows one Telegram message. The cut lands on
    a paragraph or line boundary, and if it falls inside a code fence the fence
    is closed in the finished half and reopened in the carry-on — otherwise
    Telegram renders the orphaned half as literal backticks.

    Returns ("", md) when nothing needs splitting yet.
    """
    if len(md_to_html(md)) <= limit:
        return "", md

    # Reserve room for a fence we may have to close on the way out.
    budget = max(1, limit - 8)

    # Largest prefix that fits, by binary search on rendered length.
    lo, hi = 0, len(md)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(md_to_html(md[:mid])) <= budget:
            lo = mid
        else:
            hi = mid - 1
    cut = max(lo, 1)

    # Back off to a nicer boundary, but only a little — retreating to the last
    # paragraph break in the whole buffer would happily emit a 13-character
    # message and leave everything else for the next round.
    floor = int(cut * 0.75)
    for boundary in ("\n\n", "\n", " "):
        idx = md.rfind(boundary, floor, cut)
        if idx > 0:
            cut = idx + len(boundary)
            break

    head, tail = md[:cut], md[cut:]
    inside, lang = fence_state(head)
    if inside:
        head = head.rstrip("\n") + "\n```"
        tail = f"```{lang}\n" + tail.lstrip("\n")
    return head, tail


def chunk_html(md: str, limit: int = SAFE_LIMIT) -> list[str]:
    """Render markdown and pack it into Telegram-sized HTML messages."""
    limit = min(limit, TELEGRAM_LIMIT)
    pieces: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            pieces.append(current)
        current = ""

    for block in parse_blocks(md):
        splitter = _split_code_block if block.kind == "code" else _split_text_block
        for part in splitter(block, limit):
            html = render_block(part)
            if not html.strip():
                continue
            if part.atomic:
                # Fragment of a torn line: stands alone, verbatim.
                flush()
                pieces.append(html)
                continue
            sep = "\n\n" if current else ""
            if len(current) + len(sep) + len(html) <= limit:
                current += sep + html
            else:
                flush()
                current = html
    flush()
    return pieces or [""]
