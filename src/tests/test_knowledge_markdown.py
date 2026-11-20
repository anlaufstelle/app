from core.services.knowledge_markdown import render_article_markdown


def test_article_renders_section_links_and_unique_heading_anchors():
    html, toc = render_article_markdown(
        "# Nächste *Schritte*\n\n[Anderer Artikel](/wissen/b5adcbcc-1700-4502-ac9c-b4be43d3a577/)\n"
        "\n## Nächste Schritte\n\n## Nächste Schritte 2"
    )

    assert toc == (
        ("abschnitt-nachste-schritte", "Nächste Schritte"),
        ("abschnitt-nachste-schritte-2", "Nächste Schritte"),
        ("abschnitt-nachste-schritte-2-2", "Nächste Schritte 2"),
    )
    assert '<h2 id="abschnitt-nachste-schritte">Nächste <em>Schritte</em></h2>' in html
    assert 'href="/wissen/b5adcbcc-1700-4502-ac9c-b4be43d3a577/"' in html


def test_short_article_anchors_work_without_table_of_contents():
    html, toc = render_article_markdown("## Abfolge\n\n[Zum Abschnitt](#abschnitt-abfolge)")

    assert 'id="abschnitt-abfolge"' in html
    assert 'href="#abschnitt-abfolge"' in html
    assert toc == ()


def test_article_escapes_html_and_disables_unsafe_links_and_remote_images():
    html, _ = render_article_markdown(
        "<script>alert(1)</script>\n\n![Bild](https://example.org/a.png)\n\n"
        "[Link](javascript:alert(1))\n\n[Webseite](https://example.org/)"
    )

    assert "<script" not in html
    assert "<img" not in html
    assert 'href="javascript:' not in html
    assert 'rel="noopener noreferrer"' in html
