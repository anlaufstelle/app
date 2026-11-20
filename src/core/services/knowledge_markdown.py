"""Render article sections and their table of contents from the same tokens."""

from django.utils.safestring import SafeString, mark_safe
from django.utils.text import slugify

from core.services.markdown import MARKDOWN


def render_article_markdown(text: str) -> tuple[SafeString, tuple[tuple[str, str], ...]]:
    env: dict[str, object] = {}
    tokens = MARKDOWN.parse(text, env)
    sections = []
    used_ids = set()
    next_suffix: dict[str, int] = {}
    for index, token in enumerate(tokens):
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
    html = mark_safe(MARKDOWN.renderer.render(tokens, MARKDOWN.options, env))  # noqa: S308
    return html, tuple(sections) if len(sections) > 1 else ()
