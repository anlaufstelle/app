"""Render the existing record destination through selected table values."""

from django import template
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def table_record(url, label=""):
    return {"url": url, "label": label, "has_link": False}


@register.simple_tag
def table_cell_url(row_link, linked):
    if row_link["url"] and linked:
        row_link["has_link"] = True
        return row_link["url"]
    return ""


@register.simple_block_tag
def table_value(content, row_link, linked, available=True):
    value = content.strip()
    url = table_cell_url(row_link, linked and available and value not in ("", "—", "–"))
    if not url:
        return content
    label = str(row_link["label"] or "")
    context_label = format_html('<span class="sr-only"> · {}</span>', label) if label and label != value else ""
    return format_html(
        '<a href="{}" class="inline-block min-h-11 py-3 md:min-h-0 md:py-0 text-accent underline underline-offset-2 '
        'hover:no-underline">{}{}</a>',
        url,
        content,
        context_label,
    )
