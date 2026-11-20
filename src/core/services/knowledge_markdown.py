"""Render article sections and their table of contents from the same tokens."""

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe
from django.utils.text import slugify
from django.utils.translation import gettext

from core.services.markdown import make_markdown


def _table_open(renderer, tokens, index, options, env):
    env["table_number"] = env.get("table_number", 0) + 1
    name = escape(gettext("Tabelle %(number)d") % {"number": env["table_number"]})
    return (
        f'<div class="markdown-table-scroll" role="region" aria-label="{name}" tabindex="0">\n'
        + renderer.renderToken(tokens, index, options, env)
    )


def _table_close(renderer, tokens, index, options, env):
    return renderer.renderToken(tokens, index, options, env) + "</div>\n"


ARTICLE_MARKDOWN = make_markdown().enable("table")
ARTICLE_MARKDOWN.add_render_rule("table_open", _table_open)
ARTICLE_MARKDOWN.add_render_rule("table_close", _table_close)
TABLE_ALIGNMENT_CLASSES = {
    "text-align:left": "text-left",
    "text-align:center": "text-center",
    "text-align:right": "text-right",
}


def render_article_markdown(text: str) -> tuple[SafeString, tuple[tuple[str, str], ...]]:
    env: dict[str, object] = {}
    tokens = ARTICLE_MARKDOWN.parse(text, env)
    sections = []
    used_ids = set()
    next_suffix: dict[str, int] = {}
    for index, token in enumerate(tokens):
        if token.type in {"th_open", "td_open"}:
            # The content security policy blocks the parser's inline alignment styles.
            alignment = TABLE_ALIGNMENT_CLASSES.get(str(token.attrs.pop("style", "")))
            if alignment:
                token.attrSet("class", alignment)
        if token.type != "heading_open":
            continue
        children = tokens[index + 1].children or []
        label = "".join(
            " " if child.type in {"softbreak", "hardbreak"} else child.content
            for child in children
            if child.type in {"text", "code_inline", "softbreak", "hardbreak"}
        ).strip()
        if not label:
            continue
        # H1 is the article title. Prefix section IDs to avoid collisions with the page shell.
        if token.tag == "h1":
            token.tag = tokens[index + 2].tag = "h2"
        base = "abschnitt-" + (slugify(label) or slugify(label, allow_unicode=True) or "weiter")
        suffix = next_suffix.get(base, 1)
        anchor = base if suffix == 1 else f"{base}-{suffix}"
        while anchor in used_ids:
            suffix += 1
            anchor = f"{base}-{suffix}"
        next_suffix[base] = suffix + 1
        used_ids.add(anchor)
        token.attrSet("id", anchor)
        sections.append((anchor, label))
    html = mark_safe(ARTICLE_MARKDOWN.renderer.render(tokens, ARTICLE_MARKDOWN.options, env))  # noqa: S308
    return html, tuple(sections) if len(sections) > 1 else ()
