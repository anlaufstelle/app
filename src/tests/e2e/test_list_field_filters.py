"""Browser flows observed manually before these regression tests were written."""

import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell
from .test_event_list import filter_by, open_filter_panel

pytestmark = pytest.mark.e2e
PREFIX = "E2E Feldfilter"


def views_menu(page):
    """Open the "Ansichten" menu of the list toolbar and return it (Refs #2946).

    A <details>: it also opens without JavaScript.
    """
    menu = page.get_by_role("group", name="Gespeicherte Filter und Ansichten")
    if not menu.is_visible():
        page.get_by_test_id("list-views-menu").click()
    return menu


def open_columns(page):
    views_menu(page)
    page.get_by_test_id("configure-list-columns").click()


def add_duration_column(page):
    """Add the duration field through its own button in the grouped catalogue."""
    entry = page.locator("[data-catalogue-key]").filter(has_text=PREFIX + " Dauer").first
    key = entry.get_attribute("data-catalogue-key")
    entry.get_by_role("button").click()
    return key


def test_column_catalogue_search_filters_loaded_rows(browser, staff_page, base_url, field_dataset):
    page = staff_page
    page.goto(base_url + "/events/")
    expect(page.get_by_test_id("header-search")).to_be_visible()
    open_columns(page)
    expect(page.get_by_test_id("header-search")).to_have_count(0)
    editor_url = page.url
    search = page.locator("#column-search")
    choices = page.locator("[data-catalogue-key]:visible")
    selected = page.locator("[data-column-key]")
    initial_selection = selected.all_text_contents()
    total = choices.count()
    requests = []

    def record_editor_request(request):
        if urlsplit(request.url).path == urlsplit(editor_url).path:
            requests.append(request)

    page.on("request", record_editor_request)
    search.fill(PREFIX + " Kontakt")
    expect(page.locator('[data-column-catalogue] button[value="search"]')).to_be_hidden()
    assert 0 < choices.count() < total
    for group in page.locator("[data-catalogue-group]:visible h3").all():
        expect(group).to_contain_text(PREFIX + " Kontakt")
    search.fill(PREFIX + " Dauer")
    assert 0 < choices.count() < total
    for option in choices.all():
        expect(option.locator("[data-catalogue-label]")).to_contain_text(PREFIX + " Dauer")
    search.fill("kein Treffer für diese Messung")
    expect(page.locator("[data-catalogue-group]:visible")).to_have_count(0)
    expect(page.get_by_test_id("column-catalogue-status")).to_contain_text("Keine verfügbare Angabe passt")
    search.press("Enter")
    search.fill("")
    expect(choices).to_have_count(total)
    assert not requests
    assert selected.all_text_contents() == initial_selection
    search.fill(PREFIX + " Dauer")
    key = choices.first.get_attribute("data-catalogue-key")
    choices.first.get_by_role("button").click()
    expect(page.locator(f'[data-column-key="{key}"]')).to_have_count(1)
    expect(search).to_have_value(PREFIX + " Dauer")
    search.fill("")
    expect(choices).to_have_count(total - 1)

    fallback = browser.new_context(java_script_enabled=False, storage_state=page.context.storage_state())
    try:
        fallback_page = fallback.new_page()
        fallback_page.goto(editor_url)
        fallback_page.locator("#column-search").fill(PREFIX + " Kontakt")
        fallback_page.get_by_role("button", name="Suchen", exact=True).click()
        assert 0 < fallback_page.locator("[data-catalogue-key]:visible").count() < total
    finally:
        fallback.close()


def sort_duration(page, direction):
    """Click the header until it reports the direction: ascending, descending, default."""
    column = page.get_by_role("columnheader").filter(has_text=PREFIX + " Dauer")
    for _ in range(3):
        if column.get_attribute("aria-sort") == direction:
            break
        page.get_by_test_id("list-sort-header").filter(has_text=PREFIX + " Dauer").click()
    expect(column).to_have_attribute("aria-sort", direction)


@pytest.fixture(scope="module")
def field_dataset(e2e_env):
    lines = django_shell(
        e2e_env,
        f"""
import json
from core.models import Case, Client, DocumentType, DocumentTypeField, Event, Facility, FieldTemplate, User
from django.utils import timezone
facility = Facility.objects.get(name='Hauptstelle')
user = User.objects.get(username='miriam')
person = Client.objects.create(facility=facility, pseudonym='{PREFIX} Person', created_by=user)
event_type = DocumentType.objects.create(facility=facility, name='{PREFIX} Kontakt')
case_type = DocumentType.objects.create(facility=facility, name='{PREFIX} Fall', entity_type='case')
person_type = DocumentType.objects.create(facility=facility, name='{PREFIX} Profil', entity_type='client')
flag = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Aktiv', field_type='boolean')
number = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Dauer', field_type='number')
for doc in (event_type, case_type, person_type):
    for field in (flag, number):
        DocumentTypeField.objects.create(document_type=doc, field_template=field)
person.document_type = person_type
person.data_json = {{flag.slug: True, number.slug: 15}}
person.save()
other = Client.objects.create(facility=facility, pseudonym='{PREFIX} Ohne passenden Kontakt', created_by=user,
                              document_type=person_type, data_json={{flag.slug: True, number.slug: 45}})
Event.objects.create(facility=facility, client=other, document_type=event_type, occurred_at=timezone.now(),
                     created_by=user, data_json={{flag.slug: False}})
yes = Case.objects.create(facility=facility, client=person, title='{PREFIX} Ja', document_type=case_type,
                         created_by=user, data_json={{flag.slug: True}})
no = Case.objects.create(facility=facility, client=person, title='{PREFIX} Nein', document_type=case_type,
                        created_by=user, data_json={{flag.slug: False}})
for case, active in ((yes, True), (no, False)):
    Event.objects.create(facility=facility, client=person, case=case, document_type=event_type,
                         occurred_at=timezone.now(), created_by=user,
                         data_json={{flag.slug: active, number.slug: 15 if active else 45}})
switch = FieldTemplate.objects.create(facility=facility, name='{PREFIX} Unternehmen', field_type='select',
          is_encrypted=False, options_json=[{{'slug': 'suchmarker', 'label': 'Markerfirma'}}])
DocumentTypeField.objects.create(document_type=event_type, field_template=switch)
switch_event = Event.objects.create(facility=facility, document_type=event_type, created_by=user,
               is_anonymous=True, occurred_at=timezone.now(), data_json={{switch.slug: 'suchmarker'}})
print('DATA ' + json.dumps({{'event_type': str(event_type.pk), 'case_type': str(case_type.pk),
                           'person_type': str(person_type.pk),
                           'flag': flag.slug, 'number': number.slug, 'switch_field': str(switch.pk),
                           'switch_slug': switch.slug, 'switch_event': str(switch_event.pk)}}))
""",
    )
    yield json.loads(next(line[5:] for line in lines if line.startswith("DATA ")))
    django_shell(
        e2e_env,
        f"""
from django.db import connection
from core.models import Case, Client, DocumentType, Event, EventHistory, FieldTemplate, SavedListFilter
from core.services.saved_list_filters import saved_filter_name
with connection.cursor() as cursor:
    cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
    try:
        EventHistory.objects.filter(event__document_type__name__startswith='{PREFIX}').delete()
        Event.objects.filter(document_type__name__startswith='{PREFIX}').delete()
    finally:
        cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
for saved in SavedListFilter.objects.filter(owner__username__in=['miriam', 'admin'], facility__name='Hauptstelle'):
    if saved_filter_name(saved).startswith('{PREFIX}'):
        saved.delete()
Case.objects.filter(title__startswith='{PREFIX}').delete()
Client.objects.filter(pseudonym__startswith='{PREFIX}').delete()
DocumentType.objects.filter(name__startswith='{PREFIX}').delete()
FieldTemplate.objects.filter(name__startswith='{PREFIX}').delete()
""",
    )


def test_contact_type_swap_chip_history_and_empty(staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    page.goto(base_url + "/events/")
    open_filter_panel(page)
    filter_by(
        page,
        lambda: page.locator("#event-doc_type").select_option(data["event_type"]),
        expected={"doc_type": [data["event_type"]]},
    )
    page.locator(f"#f-{data['number']}-exclude summary").click()
    populated = page.locator(f"#f-{data['number']}-not-empty")
    populated.focus()
    filter_by(page, lambda: populated.press("Space"), expected={f"f.{data['number']}.not": ["-"]})
    expect(populated).to_be_checked()
    expect(populated).to_be_focused()
    yes = page.locator(f"#f-{data['flag']}-yes")
    expect(yes).to_be_visible()
    filter_by(page, yes.check, expected={f"f.{data['flag']}": ["1"]})
    chip = page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True)
    expect(chip).to_be_visible()
    # Refs #2946: the open panel hangs over the chip row; Escape closes it.
    page.keyboard.press("Escape")
    chip.click()
    expect(page.locator(f"#f-{data['flag']}-all")).to_be_checked()
    page.go_back(wait_until="domcontentloaded")
    expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
    open_filter_panel(page)
    lower = page.locator(f"#f-{data['number']}-lower")
    lower.fill("1000")
    filter_by(page, lambda: lower.press("Tab"), expected={f"f.{data['number']}.min": ["1000"]})
    expect(page.locator("#event-table")).to_contain_text("Keine Ereignisse gefunden.")
    page.keyboard.press("Escape")
    page.get_by_role("link", name=f"Filter entfernen: Typ: {PREFIX} Kontakt", exact=True).click()
    expect(page.locator(f"#f-{data['flag']}-yes")).to_have_count(0)


def test_cases_matching_contact_keyboard_and_mobile(staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    query = urlencode({"doc_type": data["case_type"], "e.doc_type": data["event_type"], f"e.f.{data['flag']}": "1"})
    page.goto(base_url + "/cases/?" + query)
    expect(page.locator("#case-table")).to_contain_text(PREFIX + " Ja")
    expect(page.locator("#case-table")).not_to_contain_text(PREFIX + " Nein")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    open_filter_panel(page, "case")
    page.locator(f"#e-f-{data['flag']}-no").focus()
    filter_by(page, lambda: page.keyboard.press("Space"), entity="case", expected={f"e.f.{data['flag']}": ["0"]})
    expect(page.locator("#case-table")).to_contain_text(PREFIX + " Nein")
    expect(page.locator("#case-table")).not_to_contain_text(PREFIX + " Ja")


@pytest.mark.parametrize(
    "viewport",
    [{"width": 1280, "height": 900}, {"width": 768, "height": 900}, {"width": 390, "height": 844}],
    ids=["desktop", "tablet", "mobile"],
)
def test_contact_filters_work_without_javascript(browser, staff_page, base_url, field_dataset, viewport):
    data = field_dataset
    context = browser.new_context(
        java_script_enabled=False, storage_state=staff_page.context.storage_state(), viewport=viewport
    )
    try:
        page = context.new_page()
        page.goto(base_url + "/events/?" + urlencode({"doc_type": data["event_type"]}))
        open_filter_panel(page)
        page.locator("#event-mine").check()
        page.locator(f"#f-{data['flag']}-yes").check()
        page.locator("#event-submit").click()
        expect(page.locator("#event-mine")).to_be_checked()
        expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
        expect(page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True)).to_be_visible()
    finally:
        context.close()


def test_person_saved_filter_and_personal_columns(browser, staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    query = urlencode(
        {
            "doc_type": data["person_type"],
            f"f.{data['flag']}": "1",
            "e.doc_type": data["event_type"],
            f"e.f.{data['flag']}": "1",
        }
    )
    page.goto(base_url + "/clients/?" + query)
    expect(page.locator("#client-table")).to_contain_text(PREFIX + " Person")
    expect(page.locator("#client-table")).not_to_contain_text(PREFIX + " Ohne passenden Kontakt")
    views_menu(page).get_by_role("link", name="Filter speichern").click()
    page.get_by_label("Name").fill(PREFIX + " Gespeichert")
    page.get_by_role("button", name="Filter speichern", exact=True).click()
    page.wait_for_url("**/clients/?**saved=**")
    saved_url = page.url
    page.get_by_role("link", name=f"Filter entfernen: {PREFIX} Aktiv: Ja", exact=True).click()
    expect(page.locator("#saved-list-filters")).to_contain_text("geändert")
    expect(page.locator("#client-filters [name=saved]")).to_have_count(1)
    views_menu(page).get_by_role("link", name=PREFIX + " Gespeichert").click()
    expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
    open_columns(page)
    add_duration_column(page)
    page.locator('[data-catalogue-key="own:base:created_by"] button').click()
    page.get_by_role("button", name="Speichern", exact=True).click()
    try:
        expect(page.get_by_test_id("custom-list-columns")).to_contain_text("15")
        expect(page.get_by_role("columnheader", name="Erstellt von")).to_be_visible()
        row = page.get_by_test_id("column-row")
        expect(row).to_have_count(1)
        entry = row.get_by_test_id("column-row-open")
        pk = row.get_attribute("data-pk")
        # Refs #2946: the ID link shows the first eight characters and keeps the full ID in title.
        expect(entry).to_have_text(pk[:8] + "…")
        expect(entry).to_have_attribute("title", pk)
        expect(entry).to_have_accessible_name(f"{pk[:8]} · {PREFIX} Person")
        page.set_viewport_size({"width": 390, "height": 844})
        expect(entry).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        context = browser.new_context(java_script_enabled=False, storage_state=page.context.storage_state())
        try:
            nojs = context.new_page()
            nojs.goto(saved_url)
            open_columns(nojs)
            nojs.get_by_role("button", name="Standard wiederherstellen", exact=True).click()
            expect(nojs.get_by_test_id("custom-list-columns")).to_have_count(0)
        finally:
            context.close()


@pytest.mark.parametrize("loaded", [False, True], ids=["unloaded", "loaded"])
def test_a_missing_condition_is_refused_and_the_rest_saved_afterwards(
    staff_page, base_url, e2e_env, field_dataset, loaded
):
    """The person goes away while the form is open (#3354)."""
    page = staff_page
    name = f"{PREFIX} Weg {'geladen' if loaded else 'neu'}"
    created = django_shell(
        e2e_env,
        f"""
from core.models import Client, Facility
person = Client.objects.create(facility=Facility.objects.get(name='Hauptstelle'), pseudonym='{name}')
print('PERSON ' + str(person.pk))
""",
    )
    person = next(line[7:] for line in created if line.startswith("PERSON "))
    page.goto(base_url + "/events/?" + urlencode({"client": person, "mine": "1"}))
    if loaded:
        views_menu(page).get_by_role("link", name="Filter speichern").click()
        page.get_by_label("Name").fill(name)
        page.get_by_role("button", name="Filter speichern", exact=True).click()
        page.wait_for_url("**/events/?**saved=**")
        open_filter_panel(page)
        filter_by(
            page,
            lambda: page.locator("#event-created_via").select_option("standard"),
            expected={"created_via": ["standard"]},
        )
        page.keyboard.press("Escape")
        page.locator("#saved-list-filters").get_by_role("link", name="Änderungen speichern").click()
        button = page.get_by_role("button", name="Änderungen speichern", exact=True)
    else:
        views_menu(page).get_by_role("link", name="Filter speichern").click()
        button = page.get_by_role("button", name="Filter speichern", exact=True)
    field = page.get_by_label("Name")
    field.fill(name + " neu")
    conditions = page.locator("main .card").filter(has=page.get_by_role("heading", name="Bedingungen"))
    expect(conditions).to_contain_text(name)
    django_shell(
        e2e_env, f"from core.models import Client; Client.objects.filter(pk='{person}').update(is_active=False)"
    )

    button.click()

    alert = page.get_by_role("alert").filter(has_text="Nicht mehr verfügbare Bedingungen")
    expect(alert).to_have_text("Nicht mehr verfügbare Bedingungen: Person. Es wurde nichts gespeichert.")
    expect(field).to_have_value(name + " neu")
    expect(conditions).to_contain_text("Nur meine")
    expect(conditions).not_to_contain_text(name)
    if loaded:
        expect(conditions).to_contain_text("Ohne Strichliste")

    button.click()

    page.wait_for_url("**/events/?**saved=**")
    query = parse_qs(urlsplit(page.url).query)
    assert query["mine"] == ["1"]
    assert "client" not in query
    assert query.get("created_via") == (["standard"] if loaded else None)
    expect(page.get_by_test_id("saved-active-name")).to_have_text(name + " neu")


def test_field_switches_keep_read_search_filter_and_edit_independent(config_editor_page, base_url, field_dataset):
    page, data = config_editor_page, field_dataset
    edit = base_url + f"/config/field-templates/{data['switch_field']}/edit/"
    detail = base_url + f"/events/{data['switch_event']}/"
    filters = base_url + "/events/?doc_type=" + data["event_type"]

    def save_flags(**flags):
        page.goto(edit)
        for name, checked in flags.items():
            page.locator(f"[name={name}]").set_checked(checked)
        page.get_by_role("button", name="Speichern", exact=True).click()
        page.wait_for_url("**/config/field-templates/")

    page.goto(detail)
    expect(page.get_by_text("Markerfirma", exact=True)).to_be_visible()
    try:
        save_flags(show_in_read_views=False)
        page.goto(detail)
        expect(page.get_by_text("Markerfirma", exact=True)).to_have_count(0)
        page.goto(base_url + f"/events/{data['switch_event']}/edit/")
        expect(page.locator(f"[name={data['switch_slug']}]")).to_have_value("suchmarker")
        page.goto(base_url + "/search/?q=suchmarker")
        expect(page.locator("#search-results")).to_contain_text(PREFIX + " Kontakt")
        save_flags(is_searchable=False)
        page.goto(base_url + "/search/?q=suchmarker")
        expect(page.locator("#search-results")).to_contain_text("Keine Ergebnisse")
        page.goto(filters)
        expect(page.locator(f'[name="f.{data["switch_slug"]}"]')).to_have_count(2)
        save_flags(is_filterable=False)
        page.goto(filters)
        expect(page.locator(f'[name="f.{data["switch_slug"]}"]')).to_have_count(0)
    finally:
        save_flags(show_in_read_views=True, is_searchable=True, is_filterable=True)
    page.goto(detail)
    expect(page.get_by_text("Markerfirma", exact=True)).to_be_visible()
    page.goto(base_url + "/search/?q=suchmarker")
    expect(page.locator("#search-results")).to_contain_text(PREFIX + " Kontakt")


def _add_duration_column(page):
    open_columns(page)
    key = add_duration_column(page)
    page.get_by_role("button", name="Speichern", exact=True).click()
    expect(page.get_by_test_id("custom-list-columns")).to_be_visible()
    return key


def _column_keys(page):
    return [
        parse_qs(urlsplit(link.get_attribute("href")).query)["sort"][0].removeprefix("-")
        for link in page.get_by_test_id("list-sort-header").all()
    ]


def _reset_columns(page, base_url, kind):
    page.goto(base_url + "/" + kind + "/")
    open_columns(page)
    page.get_by_role("button", name="Standard wiederherstellen", exact=True).click()


def test_numeric_contact_sort_headers_mobile_and_no_javascript(browser, staff_page, base_url, field_dataset):
    page, data = staff_page, field_dataset
    page.goto(base_url + "/events/?" + urlencode({"doc_type": data["event_type"], "range": "all"}))
    key = _add_duration_column(page)
    try:
        header = page.get_by_test_id("list-sort-header").filter(has_text=PREFIX + " Dauer")
        header.click()
        column = page.get_by_role("columnheader").filter(has_text=PREFIX + " Dauer")
        expect(column).to_have_attribute("aria-sort", "ascending")
        rows = page.get_by_test_id("column-row")
        expect(rows.nth(0).locator("[data-cell-state]").last).to_have_text("15")
        expect(rows.nth(1).locator("[data-cell-state]").last).to_have_text("45")
        expect(rows.nth(2).locator("[data-cell-state]").last).to_have_text("Nicht angegeben")
        header.click()
        expect(column).to_have_attribute("aria-sort", "descending")
        expect(rows.first.locator("[data-cell-state]").last).to_have_text("45")
        # Refs #2946: the third click returns to the default order.
        header.click()
        expect(column).to_have_attribute("aria-sort", "none")
        assert "sort" not in parse_qs(urlsplit(page.url).query)
        # Phones have no column headers: the toolbar selection sorts at once.
        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_label("Sortierung", exact=True).select_option(key)
        page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get("sort") == [key])
        expect(rows.first.locator("[data-cell-state]").last).to_have_text("15")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        context = browser.new_context(
            java_script_enabled=False,
            storage_state=page.context.storage_state(),
            viewport={"width": 390, "height": 844},
        )
        try:
            nojs = context.new_page()
            nojs.goto(page.url)
            nojs.get_by_label("Sortierung", exact=True).select_option("-" + key)
            nojs.get_by_role("button", name="Sortieren", exact=True).click()
            expect(nojs.get_by_test_id("column-row").first.locator("[data-cell-state]").last).to_have_text("45")
            assert parse_qs(urlsplit(nojs.url).query)["doc_type"] == [data["event_type"]]
        finally:
            context.close()
    finally:
        _reset_columns(page, base_url, "events")


def test_named_view_restores_filters_columns_and_sort_without_changing_fallback(
    browser, staff_page, base_url, field_dataset
):
    page, data = staff_page, field_dataset
    query = {"doc_type": data["person_type"], f"f.{data['flag']}": "1"}
    page.goto(base_url + "/clients/?" + urlencode(query))
    key = _add_duration_column(page)
    name = PREFIX + " Gesamtansicht"
    try:
        fallback = _column_keys(page)
        sort_duration(page, "descending")
        views_menu(page).get_by_role("link", name="Ansicht speichern").click()
        page.get_by_label("Name").fill(name)
        page.get_by_role("button", name="Ansicht speichern", exact=True).click()
        page.wait_for_url("**/clients/?**saved=**")
        expect(page.get_by_test_id("column-row")).to_have_count(2)
        sort_duration(page, "ascending")
        expect(page.locator("#saved-list-filters")).to_contain_text("geändert")
        open_columns(page)
        page.locator('[data-column-key="' + key + '"] button[value^="up:"]').click()
        page.get_by_role("button", name="Speichern", exact=True).click()
        changed = _column_keys(page)
        assert changed != fallback
        page.get_by_role("link", name="Änderungen speichern", exact=True).click()
        expect(page.locator("main")).to_contain_text("Aufsteigend")
        page.get_by_role("button", name="Ansicht überschreiben", exact=True).click()
        page.wait_for_url("**/clients/?**saved=**")
        saved_url = page.url
        expect(page.locator("#saved-list-filters")).not_to_contain_text("geändert")
        page.goto(base_url + "/clients/?" + urlencode({"doc_type": data["person_type"]}))
        assert _column_keys(page) == fallback
        views_menu(page).get_by_role("link", name=re.compile("^" + re.escape(name) + " Ansicht ·")).click()
        assert _column_keys(page) == changed
        expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
        expect(page.get_by_label("Sortierung", exact=True)).to_have_value(key)
        context = browser.new_context(
            java_script_enabled=False,
            storage_state=page.context.storage_state(),
            viewport={"width": 390, "height": 844},
        )
        try:
            nojs = context.new_page()
            # "Änderungen speichern" is offered once the loaded view differs (Refs #2946).
            changed_query = {**parse_qs(urlsplit(saved_url).query), "sort": ["-" + key]}
            nojs.goto(saved_url.split("?")[0] + "?" + urlencode(changed_query, doseq=True))
            nojs.get_by_role("link", name="Änderungen speichern", exact=True).click()
            nojs.get_by_label("Name").fill(name + " Kopie")
            nojs.get_by_role("button", name="Als neue Ansicht speichern", exact=True).click()
            nojs.wait_for_url("**/clients/?**saved=**")
            expect(nojs.locator("#saved-list-filters")).to_contain_text(name + " Kopie")
        finally:
            context.close()
        views_menu(page).get_by_role("link", name="Verwalten", exact=True).click()
        page.locator("li.card").filter(has_text=name).filter(has_not_text="Kopie").get_by_role(
            "link", name=name + " verwalten", exact=True
        ).click()
        page.get_by_role("button", name="Als Standardansicht festlegen").click()
        detail_url = page.url
        page.goto(base_url + "/clients/")
        expect(page.get_by_test_id("saved-active-name")).to_contain_text("Standardansicht")
        assert _column_keys(page) == changed
        expect(page.locator(f"#f-{data['flag']}-yes")).to_be_checked()
        page.get_by_role("link", name="Alle zurücksetzen").click()
        expect(page.get_by_test_id("saved-active-name")).to_have_count(0)
        page.wait_for_url("**/clients/?no_default=1")
        page.goto(detail_url)
        page.get_by_role("button", name="Standardansicht entfernen").click()
        page.get_by_label("Name").fill(name + " Neu")
        page.get_by_role("button", name="Umbenennen", exact=True).click()
        expect(page.get_by_role("heading", name=name + " Neu", exact=True)).to_be_visible()
        page.get_by_label("Name").fill(name + " Zweite Kopie")
        page.get_by_role("button", name="Kopieren", exact=True).click()
        expect(page.get_by_role("heading", name=name + " Zweite Kopie", exact=True)).to_be_visible()
        page.get_by_text("Ansicht löschen", exact=True).click()
        page.get_by_role("button", name="Ansicht endgültig löschen", exact=True).click()
        page.wait_for_url("**/clients/**")
    finally:
        _reset_columns(page, base_url, "clients")


def test_field_template_view_keeps_changed_filters_in_history(authenticated_page, base_url, field_dataset):
    page = authenticated_page
    query = {"field_type": "number", "is_active": "true", "sort": "-own:base:name"}
    page.goto(base_url + "/config/field-templates/?" + urlencode(query))
    views_menu(page).get_by_role("link", name="Ansicht speichern").click()
    page.get_by_label("Name").fill(PREFIX + " Feldvorlagen")
    page.get_by_role("button", name="Ansicht speichern", exact=True).click()
    page.wait_for_url("**/config/field-templates/?**saved=**")
    expect(page.get_by_role("columnheader").filter(has_text="Name")).to_have_attribute("aria-sort", "descending")
    with page.expect_response(
        lambda response: (
            "/config/field-templates/" in response.url and response.request.headers.get("hx-request") == "true"
        )
    ):
        page.get_by_label("Status filtern").select_option("false")
    expect(page.locator("#saved-list-filters")).to_contain_text("geändert")
    page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get("is_active") == ["false"])
    page.reload(wait_until="domcontentloaded")
    expect(page.get_by_label("Status filtern")).to_have_value("false")
    expect(page.locator("#saved-list-filters")).to_contain_text("geändert")


def test_case_search_automatically_filters_without_csp_eval(staff_page, base_url, field_dataset):
    page = staff_page
    page.add_init_script(
        "window.filterCspViolations = []; document.addEventListener('securitypolicyviolation', "
        "event => window.filterCspViolations.push(event.blockedURI));"
    )
    page.goto(base_url + "/cases/?" + urlencode({"doc_type": field_dataset["case_type"]}))
    with page.expect_response(
        lambda response: "/cases/" in response.url and response.request.headers.get("hx-request") == "true"
    ):
        # Refs #2946: the header field is the search of the case list.
        page.get_by_test_id("global-search-input").fill(PREFIX + " Ja")
    expect(page.locator("#case-table")).to_contain_text(PREFIX + " Ja")
    expect(page.locator("#case-table")).not_to_contain_text(PREFIX + " Nein")
    assert page.evaluate("window.filterCspViolations") == []
