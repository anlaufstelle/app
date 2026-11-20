"""CommonMark renderer for user-authored text."""

from markdown_it import MarkdownIt


def _link_open(renderer, tokens, index, options, env):
    tokens[index].attrSet("rel", "noopener noreferrer")
    return renderer.renderToken(tokens, index, options, env)


# Viewing user-authored text must not execute HTML or load remote resources.
MARKDOWN = MarkdownIt("commonmark", {"html": False}).disable("image")
MARKDOWN.add_render_rule("link_open", _link_open)
