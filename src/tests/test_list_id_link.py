"""Record IDs as the row link of a list: short form, readable name, target size (Refs #2946, #2997)."""

import re
import uuid
from pathlib import Path

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
PK = uuid.UUID("0f8fad5b-d9cb-469f-a165-70867728950e")


def _link(html):
    links = re.findall(r"<a [^>]*>.*?</a>", html, re.S)
    assert len(links) == 1, html
    return links[0]


def test_uuid_link_shows_a_short_form_and_names_the_entry():
    html = render_to_string("components/_list_id.html", {"pk": PK, "url": "/clients/x/", "label": "Pseudonym A"})
    link = _link(html)
    assert f'title="{PK}"' in link
    assert f'data-record-id="{PK}"' in link
    # The accessible name starts with the visible text and continues with the readable entry,
    # so screen readers hear eight characters and the entry instead of 36 characters.
    assert 'aria-label="0f8fad5b · Pseudonym A"' in link
    assert '<span aria-hidden="true">0f8fad5b…</span>' in link
    assert f">{PK}<" not in link
    # The name comes from aria-label; no hidden text is copied along with the visible ID.
    assert "sr-only" not in link


@pytest.mark.parametrize("pk", [PK, 7])
def test_id_link_keeps_a_44_pixel_target_even_for_a_short_number(pk):
    html = render_to_string("components/_list_id.html", {"pk": pk, "url": "/x/", "label": "Entry"})
    classes = re.search(r'class="([^"]*)"', _link(html))[1].split()
    assert {"min-h-11", "min-w-11"} <= set(classes)


def test_integer_link_shows_the_full_number_and_the_name(settings):
    settings.USE_THOUSAND_SEPARATOR = True
    html = render_to_string("components/_list_id.html", {"pk": 1234567, "url": "/x/", "label": "Erika"})
    link = _link(html)
    assert 'aria-label="1234567 · Erika"' in link
    assert ">1234567</a>" in link


def test_unlinked_uuid_keeps_the_short_form_with_a_spoken_name():
    html = render_to_string("components/_list_id.html", {"pk": PK})
    assert "<a" not in html
    assert f'title="{PK}"' in html
    assert '<span aria-hidden="true">0f8fad5b…</span>' in html
    assert '<span class="sr-only">ID beginnt mit 0f8fad5b</span>' in html


def test_every_linked_list_id_names_its_entry():
    """An ID link without ``label`` would be announced as a bare ID."""
    includes = []
    for path in TEMPLATES.rglob("*.html"):
        for include in re.findall(r'{% include "components/_list_id\.html" with ([^%]*)%}', path.read_text()):
            if " url=" in f" {include}":
                includes.append((path.relative_to(TEMPLATES), include))
    assert includes
    assert [item for item in includes if " label=" not in f" {item[1]}"] == []


@pytest.mark.django_db
def test_access_list_number_link_names_the_person(client, admin_user, staff_user):
    client.force_login(admin_user)
    html = client.get(reverse("core:user_access_list")).content.decode()
    url = reverse("core:user_access_update", args=[staff_user.pk])
    link = re.search(rf'<a href="{re.escape(url)}"[^>]*>.*?</a>', html, re.S)[0]
    assert f'aria-label="{staff_user.pk} · {staff_user.display_name or staff_user.username}"' in link
    assert "min-w-11" in link
