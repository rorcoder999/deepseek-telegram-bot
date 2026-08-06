"""Streaming split: a reply that outgrows 4096 must not tear a code fence."""

from app.telegram_fmt import SAFE_LIMIT, fence_state, md_to_html, split_for_stream


def test_short_buffer_needs_no_split():
    head, tail = split_for_stream("still small")
    assert head == ""
    assert tail == "still small"


def test_fence_state_tracks_open_fences():
    assert fence_state("text") == (False, "")
    assert fence_state("```python\nx = 1") == (True, "python")
    assert fence_state("```python\nx = 1\n```") == (False, "")
    assert fence_state("```py\na\n```\ntext\n```js\nb") == (True, "js")


def test_split_prefers_a_paragraph_boundary():
    md = "\n\n".join(f"paragraph number {i} " + "word " * 60 for i in range(30))
    head, tail = split_for_stream(md)
    assert head and tail
    assert len(md_to_html(head)) <= SAFE_LIMIT
    assert md.startswith(head)                 # nothing rewritten
    assert head.rstrip().endswith("word")      # cut on whitespace, not mid-word
    # And the cut is near the limit, not at the first boundary it stumbled on.
    assert len(md_to_html(head)) > SAFE_LIMIT * 0.5


def test_split_inside_a_fence_closes_and_reopens_it():
    body = "\n".join(f"line_{i} = {i}" for i in range(600))
    md = "here is code:\n\n```python\n" + body
    head, tail = split_for_stream(md)

    assert head.rstrip().endswith("```")       # closed in the finished half
    assert tail.startswith("```python\n")      # reopened, language preserved
    assert not fence_state(head)[0]            # head is balanced
    assert fence_state(tail)[0]                # tail is still open, as expected


def test_both_halves_render_as_valid_html():
    body = "\n".join(f"row {i}" for i in range(900))
    md = "```\n" + body
    head, tail = split_for_stream(md)
    for half in (head, tail):
        html = md_to_html(half)
        assert html.count("<pre>") == html.count("</pre>")
        assert html.count("<code") == html.count("</code>")


def test_head_always_fits_the_limit():
    md = "word " * 5000
    head, _ = split_for_stream(md)
    assert 0 < len(md_to_html(head)) <= SAFE_LIMIT


def test_no_content_is_lost_apart_from_the_injected_fence():
    body = "\n".join(f"line {i}" for i in range(500))
    md = "```python\n" + body
    head, tail = split_for_stream(md)
    rejoined = head.rstrip()[: -len("```")].rstrip("\n") + "\n" + tail[len("```python\n"):]
    assert rejoined.replace("\n", "") == md.replace("\n", "")


def test_repeated_splitting_terminates():
    md = "x" * 40000
    seen = 0
    while True:
        head, tail = split_for_stream(md)
        if not head:
            break
        seen += 1
        md = tail
        assert seen < 100, "split_for_stream failed to make progress"
    assert seen > 1
