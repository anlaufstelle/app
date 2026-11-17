"""Privater Notizblock je Konto — Rendering und Speicherpfad (Refs #2935)."""

from __future__ import annotations

from django.utils.safestring import SafeString, mark_safe
from markdown_it import MarkdownIt


def _link_open(self, tokens, idx, options, env):
    tokens[idx].attrSet("rel", "noopener noreferrer")
    return self.renderToken(tokens, idx, options, env)


# html=False escapt rohes HTML; ohne die image-Regel loest das Ansehen nie
# einen Abruf bei einem fremden Server aus.
_MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")
_MARKDOWN.add_render_rule("link_open", _link_open)


def render_markdown(text: str) -> SafeString:
    """Notiztext als HTML; sicher, weil der Renderer selbst alles Rohe escapt."""
    return mark_safe(_MARKDOWN.render(text))  # noqa: S308
