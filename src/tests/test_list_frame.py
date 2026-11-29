"""One tidy frame for the lists with functions (Refs #2946).

Before the first row stands exactly one toolbar: quick filters, "Filter (n)",
the loaded filter or view and the "Ansichten" menu. Chips only appear with
active filters, the selection bar only with selected rows (CSS, input.css),
headers sort in three steps, and the header field is the list's search.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

from core.models import Client
from core.services.saved_list_filters import make_definition, mutate_saved_filter

LISTS = [
    ("clients", "client_list", "client"),
    ("events", "event_list", "event"),
    ("cases", "case_list", "case"),
]


def page(client, user, route, params=None, **extra):
    client.force_login(user)
    response = client.get(reverse("core:" + route), params or {}, **extra)
    assert response.status_code == 200
    return response.content.decode()


def toolbar(html):
    """The one toolbar form of the frame."""
    forms = re.findall(r"<form\b[^>]*data-list-toolbar[^>]*>.*?</form>", html, re.S)
    assert len(forms) == 1
    return forms[0]


@pytest.mark.django_db
@pytest.mark.parametrize("kind,route,entity", LISTS)
def test_one_toolbar_stands_before_the_rows(client, staff_user, kind, route, entity):
    html = page(client, staff_user, route)
    frame = html[html.index("data-list-frame") :]
    bar = toolbar(html)
    assert frame.index("data-list-toolbar") < frame.index(f'id="{entity}-table"')
    assert f'id="{entity}-filter-panel-toggle"' in bar
    assert 'data-testid="list-views-menu"' in bar
    # The separate rows of the old layout are gone.
    assert "list-ordering-form" not in html
    assert html.count('data-testid="configure-list-columns"') == 1
    assert "data-list-chips" not in html


@pytest.mark.django_db
@pytest.mark.parametrize(
    "route,entity,params",
    [
        ("client_list", "client", {"stage": "identified"}),
        ("case_list", "case", {"status": "open"}),
        ("event_list", "event", {"mine": "1"}),
    ],
)
def test_chips_follow_the_selection_bar_inside_the_swapped_table(client, staff_user, route, entity, params):
    html = page(client, staff_user, route, params)
    table = html[html.index(f'id="{entity}-table"') :]
    assert "data-list-chips" in table and "data-list-chips" not in toolbar(html)
    assert table.index("data-list-selbar") < table.index("data-list-chips")
    # The partial alone carries them too, so an htmx swap keeps them current.
    partial = page(client, staff_user, route, params, HTTP_HX_REQUEST="true")
    assert "data-list-chips" in partial and "data-filter-clear-all" in partial


@pytest.mark.django_db
@pytest.mark.parametrize("kind,route,entity", [*LISTS, ("field_templates", "config_fieldtemplate_list", None)])
def test_views_menu_bundles_load_save_columns_and_manage(client, facility, admin_user, kind, route, entity):
    mutate_saved_filter(
        facility,
        admin_user,
        kind,
        "create",
        name="Mein Filter",
        definition=make_definition(kind, {}, facility, admin_user),
    )
    html = page(client, admin_user, route)
    menu = re.search(r'aria-label="Gespeicherte Filter und Ansichten".*?</details>', html, re.S)[0]
    links = dict(re.findall(r'<a\b[^>]*href="([^"]+)"[^>]*>\s*<span[^>]*>([^<]+)</span>', menu))
    labels = list(links.values())
    assert labels == ["Mein Filter", "Filter speichern", "Ansicht speichern", "Spalten anpassen"]
    assert "Verwalten" in menu
    # Every entry says what it holds.
    for line in (
        "Filter · nur die Bedingungen",
        "Nur die Bedingungen",
        "Bedingungen, Spalten und Sortierung",
        "Ihre Standardspalten für diese Liste",
    ):
        assert line in menu
    by_label = {label: url for url, label in links.items()}
    assert "/load/" in by_label["Mein Filter"] or "load" in by_label["Mein Filter"]
    assert "definition_kind=view" in by_label["Ansicht speichern"]
    assert by_label["Spalten anpassen"].startswith(reverse("core:list_columns", kwargs={"list_kind": kind}))


@pytest.mark.django_db
def test_loaded_filter_shows_its_name_and_offers_saving_only_when_changed(client, facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Nur Pseudonyme",
        definition=make_definition("clients", {"stage": "identified"}, facility, staff_user),
    )
    selection = {"saved": str(saved.pk), "saved_revision": "1"}
    bar = toolbar(page(client, staff_user, "client_list", {"stage": "identified", **selection}))
    assert "Nur Pseudonyme" in bar and "geändert" not in bar
    assert "Änderungen speichern" not in bar
    bar = toolbar(page(client, staff_user, "client_list", {"stage": "qualified", **selection}))
    assert "Nur Pseudonyme · geändert" in bar
    assert "Änderungen speichern" in bar


@pytest.mark.django_db
def test_selection_bar_and_master_checkboxes_follow_the_bulk_rights(
    client, staff_user, assistant_user, client_identified
):
    html = page(client, staff_user, "client_list")
    bar = re.search(r"<form\b[^>]*data-list-selbar[^>]*>.*?</form>", html, re.S)[0]
    assert 'action="' + reverse("core:list_bulk_review", kwargs={"list_kind": "clients"}) in bar
    for text in ("ausgewählt", "Auswahl aufheben", "Auswahl prüfen", "Vor der Ausführung folgt eine Prüfseite."):
        assert text in bar
    # One master in the header row, one above the cards of a phone.
    assert len(re.findall(r"<input\b[^>]*data-list-bulk-master", html)) == 2
    assert len(re.findall(r"<input\b[^>]*data-list-bulk-item", html)) == 1
    # Roles stay as they were: the assistant sees the list without selection.
    html = page(client, assistant_user, "client_list")
    assert client_identified.pseudonym in html
    assert "data-list-selbar" not in html
    assert not re.search(r"<input\b[^>]*data-list-bulk-(master|item)", html)


@pytest.mark.django_db
@pytest.mark.parametrize(("key", "label"), [("own:base:id", "ID"), ("own:base:pseudonym", "Pseudonym")])
def test_header_sorts_ascending_descending_then_default(client, staff_user, client_identified, key, label):
    from tests.test_a11y_board_navigation import TreeParser

    def step(params):
        html = page(client, staff_user, "client_list", params)
        for header in TreeParser(html).root.iterfind('.//div[@role="columnheader"]'):
            for link in header.iterfind('.//a[@data-testid="list-sort-header"]'):
                if link.text == label:
                    return header.get("aria-sort"), parse_qs(urlsplit(link.get("href")).query)
        pytest.fail(f"Missing sort header: {label}")

    assert step({"stage": "identified"}) == ("none", {"stage": ["identified"], "sort": [key]})
    assert step({"stage": "identified", "sort": key}) == ("ascending", {"stage": ["identified"], "sort": ["-" + key]})
    assert step({"stage": "identified", "sort": "-" + key}) == ("descending", {"stage": ["identified"]})


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("route", "user", "record"),
    [
        ("event_list", "staff_user", "sample_event"),
        ("case_list", "staff_user", "case_open"),
        ("config_fieldtemplate_list", "admin_user", "field_template"),
    ],
)
def test_default_tables_offer_the_id_sort_header(client, request, route, user, record):
    request.getfixturevalue(record)
    html = page(client, request.getfixturevalue(user), route)
    assert re.search(r'href="\?[^"]*sort=own%3Abase%3Aid"[^>]*data-testid="list-sort-header">ID<', html)
    html = page(client, request.getfixturevalue(user), route, {"sort": "own:base:id"})
    assert re.search(r'data-testid="list-sort-header">ID<span aria-hidden="true">↑</span>', html)


@pytest.mark.django_db
def test_phones_get_a_sort_selection_inside_the_toolbar(client, staff_user):
    bar = toolbar(page(client, staff_user, "client_list", {"sort": "-own:base:pseudonym"}))
    select = re.search(r"<select\b[^>]*data-list-sort-select[^>]*>.*?</select>", bar, re.S)[0]
    assert 'name="sort"' in select and "md:hidden" in select
    assert '<option value="-own:base:pseudonym" selected>' in select
    assert "Standardreihenfolge" in select
    # Without JavaScript the selection needs a button of its own.
    assert re.search(r"<noscript><button[^>]*>Sortieren</button></noscript>", bar)


@pytest.mark.django_db
def test_footer_names_the_range_even_on_a_single_page(client, facility, staff_user):
    for index in range(3):
        Client.objects.create(facility=facility, pseudonym=f"Person {index}")
    html = page(client, staff_user, "client_list")
    footer = re.search(r'data-testid="list-footer".*?</div>\s*</div>', html, re.S)[0]
    assert "1–3 von 3 Einträgen" in " ".join(footer.split())
    assert "Nächste Seite" not in footer
    assert 'data-testid="list-footer"' not in page(client, staff_user, "client_list", {"q": "niemand"})


@pytest.mark.django_db
def test_frame_carries_loading_and_error_state_hooks(client, staff_user):
    html = page(client, staff_user, "client_list")
    loading = re.search(r'<span id="client-table-spinner" class="htmx-indicator[^"]*"[^>]*>.*?</span>', html, re.S)[0]
    assert "Liste wird aktualisiert" in loading
    error = re.search(r"<div data-list-error hidden[^>]*>.*?</div>", html, re.S)[0]
    assert 'role="alert"' in error and "Angezeigt wird der letzte Stand." in error
    assert "data-list-retry" in error and "Erneut versuchen" in error
    assert re.search(r'<div id="client-table" data-list-table', html)
    # The legend is a quiet line below the table, not a row above it.
    assert html.index('id="client-table"') < html.index('data-testid="contact-stage-legend"')


@pytest.mark.django_db
def test_last_search_term_wins_so_the_noscript_field_can_replace_the_hidden_one(client, facility, staff_user):
    Client.objects.create(facility=facility, pseudonym="Anna")
    Client.objects.create(facility=facility, pseudonym="Benno")
    client.force_login(staff_user)
    response = client.get(reverse("core:client_list") + "?q=Anna&q=Benno")
    assert [person.pseudonym for person in response.context["clients"]] == ["Benno"]
    response = client.get(reverse("core:client_list") + "?q=Anna&q=")
    assert len(response.context["clients"]) == 2


@pytest.mark.django_db
def test_field_templates_use_the_frame_and_the_header_search(client, admin_user):
    html = page(client, admin_user, "config_fieldtemplate_list", {"q": "Dauer"})
    bar = toolbar(html)
    term = re.search(r'<input id="fieldtemplate-list-query"[^>]*>', bar)[0]
    assert 'type="hidden"' in term and 'value="Dauer"' in term and 'hx-trigger="list-search"' in term
    assert 'name="field_type"' in bar and 'name="is_active"' in bar and 'data-testid="list-views-menu"' in bar
    assert "data-list-search" in html and html.count('role="search"') == 1
    assert re.search(r'<noscript>.*?id="fieldtemplate-search".*?Filtern.*?</noscript>', bar, re.S)


@pytest.mark.django_db
def test_deletion_requests_show_the_selection_bar_inside_their_frame(client, lead_user, deletion_request):
    html = page(client, lead_user, "deletion_request_list")
    frame = html[html.index("data-list-frame") :]
    assert toolbar(html) in frame
    assert frame.index("data-list-toolbar") < frame.index("data-list-selbar")
    assert frame.index("data-list-selbar") < frame.index('data-testid="deletion-request-card"')
    assert "data-list-bulk-master" in frame and 'data-testid="list-footer"' in frame


@pytest.mark.django_db
def test_manage_page_says_what_each_entry_holds(client, facility, staff_user):
    mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Nur Pseudonyme",
        definition=make_definition("clients", {"stage": "identified"}, facility, staff_user),
    )
    client.force_login(staff_user)
    html = client.get(reverse("core:saved_filter_manage", kwargs={"list_kind": "clients"})).content.decode()
    assert "Ein Filter speichert nur die Bedingungen." in html
    assert "Filter · nur die Bedingungen" in html
    assert 'aria-label="Nur Pseudonyme laden"' in html and 'aria-label="Nur Pseudonyme verwalten"' in html


@pytest.mark.django_db
def test_conflict_shows_the_current_state_and_offers_to_load_it(client, facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Nur Pseudonyme",
        definition=make_definition("clients", {"stage": "identified"}, facility, staff_user),
    )
    client.force_login(staff_user)
    url = reverse("core:saved_filter_detail", kwargs={"list_kind": "clients", "pk": saved.pk})
    response = client.post(url, {"name": "Neu", "revision": saved.revision + 5, "operation": "rename"})
    assert response.status_code == 409
    html = response.content.decode()
    alert = re.search(r'<div role="alert"[^>]*data-testid="saved-filter-conflict".*?</div>\s*</div>', html, re.S)[0]
    assert "Ihre Änderung wurde nicht gespeichert" in alert and "Aktuellen Filter laden" in alert
    saved.refresh_from_db()
    assert saved.revision == 1


@pytest.mark.django_db
@pytest.mark.parametrize("route,entity", [("client_list", "client"), ("case_list", "case"), ("event_list", "event")])
def test_header_field_is_the_search_of_a_list_page(client, staff_user, route, entity):
    """One search field: on a list page it filters that list through the hidden
    term of the toolbar; the dropdown of the global search loads on request."""
    content = page(client, staff_user, route, {"q": "Lokaler Fall"})
    term = re.search(rf'<input id="{entity}-list-query"[^>]*>', content)[0]
    assert 'type="hidden"' in term and 'value="Lokaler Fall"' in term
    assert "data-list-search-query" in term and 'hx-trigger="list-search"' in term
    assert f'hx-include="#{entity}-filters"' in term and f'hx-target="#{entity}-table"' in term
    header = re.search(r'<input type="text" name="q"[^>]*data-testid="global-search-input"', content, re.S)[0]
    assert "data-list-search" in header and 'hx-trigger="global-search"' in header
    assert '@compositionend="setQ"' in header
    assert 'data-testid="global-search-open"' in content
    assert content.count('role="search"') == 1
    # Without JavaScript the panel offers the term as a field after the hidden one.
    fallback = re.search(rf'<noscript>.*?(<input id="{entity}-q"[^>]*>)', content, re.S)[1]
    assert 'name="q"' in fallback and 'value="Lokaler Fall"' in fallback
    assert content.index(f'id="{entity}-list-query"') < content.index(f'id="{entity}-q"')


@pytest.mark.django_db
def test_person_row_opens_from_id_with_accessible_pseudonym(client, staff_user, client_identified):
    from django.urls import reverse

    client.force_login(staff_user)
    response = client.get(reverse("core:client_list"))
    detail = reverse("core:client_detail", args=[client_identified.pk])
    html = response.content.decode()
    assert html.count(f'href="{detail}"') == 1
    assert f'aria-label="{str(client_identified.pk)[:8]} · {client_identified.pseudonym}"' in html
    link = re.search(rf'<a href="{detail}"[^>]*>', html)[0]
    assert f'data-record-id="{client_identified.pk}"' in link and 'data-testid="client-detail-link"' in link


@pytest.mark.django_db
def test_contact_list_exposes_one_id_link_outside_the_disclosure(client, staff_user, sample_event):
    from django.urls import reverse
    from django.utils import formats, timezone

    client.force_login(staff_user)
    response = client.get(reverse("core:event_list"))
    detail = reverse("core:event_detail", args=[sample_event.pk])
    html = response.content.decode()
    assert html.count(f'href="{detail}"') == 1
    # Refs #2946 (CRM review B6): the name tells contacts of the same type apart.
    when = formats.date_format(timezone.localtime(sample_event.occurred_at), "DATETIME_FORMAT")
    assert f'aria-label="{str(sample_event.pk)[:8]} · Ereignis vom {when}"' in html
    assert html.index(f'href="{detail}"') < html.index(f'id="event-detail-{sample_event.pk}"')


@pytest.mark.django_db
@pytest.mark.parametrize(
    "route",
    ["system_audit_list", "system_legal_hold_list", "system_lockout_list", "system_organization", "system_retention"],
)
@pytest.mark.parametrize(("lang", "label"), [("de", "Liste durchsuchen"), ("en", "Search list")])
def test_system_header_search_is_list_only(client, super_admin_user, facility, route, lang, label):
    html = page(client, super_admin_user, route, {"q": "chosen", "lang": lang})
    form = re.search(r'<form[^>]*role="search"[^>]*>.*?</form>', html, re.S)
    assert form and f'action="{reverse("core:" + route)}"' in form[0]
    field = re.search(r'<input type="text" name="q"[^>]*>', form[0], re.S)[0]
    assert 'value="chosen"' in field and 'aria-controls="standard-table"' in field
    assert f'placeholder="{label}"' in field and f'aria-label="{label}"' in field
    assert "hx-get=" not in field and 'role="combobox"' not in field
    assert '@click="clearListSearch"' in form[0]
    assert 'data-testid="global-search-open"' not in html and 'data-testid="global-search-dropdown"' not in html
    assert "data-list-search-query" in html


@pytest.mark.django_db
@pytest.mark.parametrize(("lang", "label"), [("de", "Dateityp suchen"), ("en", "Search by file type")])
def test_file_list_search_names_the_mime_type(client, staff_user, lang, label):
    html = page(client, staff_user, "attachment_list", {"q": "image", "lang": lang})
    field = re.search(r'<input type="text" name="q"[^>]*data-testid="global-search-input"', html, re.S)[0]
    assert f'placeholder="{label}"' in field and f'aria-label="{label}"' in field
    assert 'value="image"' in field and '@click="clearListSearch"' in html
