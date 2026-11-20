"""CommonMark renderer for user-authored text."""

from markdown_it import MarkdownIt


def _link_open(renderer, tokens, index, options, env):
    tokens[index].attrSet("rel", "noopener noreferrer")
    return renderer.renderToken(tokens, index, options, env)


def make_markdown() -> MarkdownIt:
    # Viewing user-authored text must not execute HTML or load remote resources.
    markdown = MarkdownIt("commonmark", {"html": False}).disable("image")
    markdown.add_render_rule("link_open", _link_open)
    return markdown


MARKDOWN = make_markdown()
