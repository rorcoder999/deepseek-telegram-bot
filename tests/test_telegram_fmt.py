import re

import pytest

from app.telegram_fmt import (
    SAFE_LIMIT,
    TELEGRAM_LIMIT,
    chunk_html,
    escape,
    md_to_html,
    parse_blocks,
    strip_tags,
)


def test_escapes_html_in_prose():
    assert md_to_html("a < b & c > d") == "a &lt; b &amp; c &gt; d"


def test_inline_code_is_not_parsed_as_markup():
    out = md_to_html("use `a < b && *x*` here")
    assert out == "use <code>a &lt; b &amp;&amp; *x*</code> here"


def test_bold_italic_strike():
    assert md_to_html("**b** and *i* and ~~s~~") == "<b>b</b> and <i>i</i> and <s>s</s>"


def test_underscores_inside_identifiers_are_left_alone():
    assert md_to_html("call my_long_name now") == "call my_long_name now"


def test_heading_becomes_bold():
    assert md_to_html("### Title") == "<b>Title</b>"


def test_bullets_become_dots():
    assert md_to_html("- one\n- two") == "• one\n• two"


def test_link():
    assert md_to_html("[x](https://e.com)") == '<a href="https://e.com">x</a>'


def test_code_fence_renders_with_language():
    out = md_to_html("```python\nprint(1 < 2)\n```")
    assert out == '<pre><code class="language-python">print(1 &lt; 2)</code></pre>'


def test_fence_without_language():
    out = md_to_html("```\nplain\n```")
    assert out == "<pre><code>plain</code></pre>"


def test_unterminated_fence_still_renders_as_code():
    blocks = parse_blocks("intro\n```py\nx = 1")
    assert [b.kind for b in blocks] == ["text", "code"]
    assert blocks[1].text == "x = 1"


def test_strip_tags_roundtrip():
    assert strip_tags("<b>a</b> &lt;tag&gt;") == "a <tag>"


# ------------------------------------------------------------------ chunking


def _tag_balance(html: str) -> bool:
    opens = re.findall(r"<(\w+)[^>]*>", html)
    closes = re.findall(r"</(\w+)>", html)
    return sorted(opens) == sorted(closes)


def test_short_message_is_one_chunk():
    chunks = chunk_html("hello")
    assert chunks == ["hello"]


def test_every_chunk_is_under_the_telegram_limit():
    md = "\n\n".join(f"Paragraph {i}. " + "word " * 200 for i in range(40))
    chunks = chunk_html(md)
    assert len(chunks) > 1
    assert all(len(c) <= TELEGRAM_LIMIT for c in chunks)


def test_long_code_block_splits_into_complete_fences():
    body = "\n".join(f"line_{i} = {i}" for i in range(1200))
    chunks = chunk_html(f"```python\n{body}\n```")
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.startswith("<pre><code")
        assert chunk.endswith("</code></pre>")
        assert _tag_balance(chunk)
        assert len(chunk) <= SAFE_LIMIT


def test_no_chunk_ever_tears_a_pre_tag():
    md = "intro\n\n```js\n" + "\n".join("x" * 300 for _ in range(60)) + "\n```\n\nouttro"
    for chunk in chunk_html(md):
        assert chunk.count("<pre>") == chunk.count("</pre>")
        assert chunk.count("<code") == chunk.count("</code>")


def test_single_unbreakable_line_is_hard_split():
    md = "A" * 12000
    chunks = chunk_html(md)
    assert len(chunks) > 1
    assert all(len(c) <= SAFE_LIMIT for c in chunks)
    assert "".join(chunks) == md


def test_escaped_chars_do_not_push_a_chunk_over_the_limit():
    # Every char triples on escape (& -> &amp;), the nastiest length case.
    md = "&" * 6000
    chunks = chunk_html(md)
    assert all(len(c) <= SAFE_LIMIT for c in chunks)
    assert strip_tags("".join(chunks)) == md


def test_content_is_preserved_across_chunks():
    md = "\n\n".join(f"para {i}" for i in range(500))
    joined = " ".join(chunk_html(md))
    for i in range(500):
        assert f"para {i}" in joined


@pytest.mark.parametrize("raw", ["", "   ", "\n\n"])
def test_empty_input_never_crashes(raw):
    assert chunk_html(raw) == [""]


def test_escape_is_idempotent_on_already_escaped_entities():
    # It is not, and that is intentional — escape() is applied exactly once.
    assert escape("&amp;") == "&amp;amp;"
