"""Privater Notizblock — Rendering und Service (Refs #2935)."""

import pytest

from core.services.personal_notes import render_markdown


def test_markdown_renders_structure():
    html = render_markdown("# Titel\n\n- a\n- b\n\n**fett** `code`")
    assert "<h1>Titel</h1>" in html
    assert "<li>a</li>" in html
    assert "<strong>fett</strong>" in html
    assert "<code>code</code>" in html


@pytest.mark.parametrize(
    "source",
    [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "[x](javascript:alert(1))",
        "![x](https://example.org/a.png)",
    ],
)
def test_markdown_never_emits_active_or_remote_content(source):
    html = render_markdown(source)
    assert "<script" not in html
    assert "<img" not in html
    assert 'href="javascript:' not in html


def test_markdown_links_carry_rel():
    assert 'rel="noopener noreferrer"' in render_markdown("[x](https://example.org)")
