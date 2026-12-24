"""A filter is never saved without a condition that is gone since the list was shown (Refs #3354).

Leaving the condition out would show more contacts than the person chose. The page names the
kind of every missing condition, keeps the rest and offers to save without the missing ones.
The answer is the same for a deleted record, one of another facility and one without the right
to read it; otherwise it would tell whether a foreign record exists.
"""

import html
import json
from datetime import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode

import pytest
from django.urls import reverse
from django.utils import timezone, translation

from core.models import (
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    FieldTemplate,
    SavedListFilter,
    Settings,
    TimeFilter,
    User,
)
from core.services.saved_list_filters import (
    decode_definition,
    make_definition,
    make_view_definition,
    mutate_saved_filter,
)

pytestmark = pytest.mark.django_db

REFUSED = "Nicht mehr verfügbare Bedingungen: %s. Es wurde nichts gespeichert."
# A condition that stays available, so that every test sees the rest survive.
KEPT = {"mine": "1"}
SECRET = "Geheimname"


def _type(facility, name, **values):
    return DocumentType.objects.create(facility=facility, name=f"{SECRET} {name}", **values)


def _account(facility, name, role=User.Role.STAFF):
    return User.objects.create_user(username=f"{SECRET}-{name}", role=role, facility=facility)


@pytest.fixture
def records(facility, staff_user):
    person = Client.objects.create(facility=facility, pseudonym=f"{SECRET} Person", created_by=staff_user)
    choice = FieldTemplate.objects.create(
        facility=facility,
        name=f"{SECRET} Feld",
        slug="auswahl",
        field_type="select",
        options_json=[{"slug": "a", "label": f"{SECRET} A"}, {"slug": "b", "label": f"{SECRET} B"}],
    )
    chosen = _type(facility, "Typ")
    DocumentTypeField.objects.create(document_type=chosen, field_template=choice)
    return SimpleNamespace(
        facility=facility,
        user=staff_user,
        person=person,
        case=Case.objects.create(facility=facility, client=person, title=f"{SECRET} Fall", created_by=staff_user),
        account=_account(facility, "konto"),
        other_account=_account(facility, "zweites"),
        type=chosen,
        other_type=_type(facility, "Zweiter"),
        ban=_type(facility, "Sperre", system_type="ban", min_contact_stage="identified"),
        field=choice,
    )


def _params(records, name):
    return {
        "person": {"client": str(records.person.pk)},
        "case": {"case": str(records.case.pk)},
        "account": {"created_by": str(records.account.pk)},
        "excluded_account": {"created_by.not": [str(records.account.pk)]},
        "type": {"doc_type": str(records.type.pk)},
        "excluded_type": {"doc_type.not": [str(records.type.pk)]},
        "anonymous": {"anonymous": "yes"},
        "bans": {"active_bans": "1"},
        "option": {"doc_type": str(records.type.pk), "f.auswahl": ["a"]},
    }[name]


def _update(**values):
    return lambda records, target: type(target).objects.filter(pk=target.pk).update(**values)


def _switch_off(module):
    def change(records, target):
        Settings.objects.update_or_create(facility=records.facility, defaults={f"feature_{module}": False})

    return change


def _delete(records, target):
    target.delete()


def _move_away(records, target):
    foreign = type(records.facility).objects.create(organization=records.facility.organization, name="Andere Stelle")
    type(target).objects.filter(pk=target.pk).update(facility=foreign)


def _remove_option(records, target):
    target.options_json = target.options_json[1:]
    target.save()


def _become_assistant(records, target):
    User.objects.filter(pk=records.user.pk).update(role=User.Role.ASSISTANT)


# condition, record that changes, change, name of the condition in the message
GONE = {
    "person-in-trash": ("person", "person", _update(is_deleted=True), "Person"),
    "person-anonymised": ("person", "person", _update(is_active=False), "Person"),
    "person-moved": ("person", "person", _move_away, "Person"),
    "person-module-off": ("person", "person", _switch_off("clients"), "Person"),
    "case-in-trash": ("case", "case", _update(is_deleted=True), "Fall"),
    "case-of-anonymised-person": ("case", "person", _update(is_active=False), "Fall"),
    "case-moved": ("case", "case", _move_away, "Fall"),
    "case-no-right": ("case", "case", _become_assistant, "Fall"),
    "case-module-off": ("case", "case", _switch_off("cases"), "Fall"),
    "account-deleted": ("account", "account", _delete, "Erfassendes Konto"),
    "account-moved": ("account", "account", _move_away, "Erfassendes Konto"),
    "excluded-account-deleted": ("excluded_account", "account", _delete, "Ausgeschlossenes Konto"),
    "excluded-account-moved": ("excluded_account", "account", _move_away, "Ausgeschlossenes Konto"),
    "type-deleted": ("type", "type", _delete, "Dokumentationstyp"),
    "type-deactivated": ("type", "type", _update(is_active=False), "Dokumentationstyp"),
    "type-moved": ("type", "type", _move_away, "Dokumentationstyp"),
    "type-no-right": ("type", "type", _update(sensitivity="high"), "Dokumentationstyp"),
    "excluded-type-deleted": ("excluded_type", "type", _delete, "Ausgeschlossener Dokumentationstyp"),
    "excluded-type-moved": ("excluded_type", "type", _move_away, "Ausgeschlossener Dokumentationstyp"),
    "excluded-type-no-right": (
        "excluded_type",
        "type",
        _update(sensitivity="high"),
        "Ausgeschlossener Dokumentationstyp",
    ),
    "anonymous-module-off": ("anonymous", "person", _switch_off("clients"), "Anonym"),
    "bans-type-deactivated": ("bans", "ban", _update(is_active=False), "Gültiges Hausverbot"),
    "bans-no-right": ("bans", "ban", _update(sensitivity="high"), "Gültiges Hausverbot"),
    "bans-module-off": ("bans", "ban", _switch_off("clients"), "Gültiges Hausverbot"),
    "option-removed": ("option", "field", _remove_option, "Feld"),
    "field-deactivated": ("option", "field", _update(is_active=False), "Feld"),
    "field-no-right": ("option", "field", _update(sensitivity="high"), "Feld"),
}


# What a page without the record must not show, after the common prefix.
HIDDEN = {
    "person": " Person",
    "case": " Fall",
    "account": "-konto",
    "type": " Typ",
    "ban": " Sperre",
    "field": " Feld",
}


def _create_url(kind, params):
    return f"{reverse('core:saved_filter_create', kwargs={'list_kind': kind})}?{urlencode(params, doseq=True)}"


def _assert_refused(response, labels, *hidden):
    assert response.status_code == 400
    assert response.context["form"].non_field_errors() == [REFUSED % labels]
    assert not SavedListFilter.objects.exists()
    page = response.content.decode()
    # Once, not above the form as well.
    assert page.count(REFUSED % labels) == 1
    assert not [name for name in hidden if f"{SECRET}{name}" in page]


@pytest.mark.parametrize("definition_kind", ["filter", "view"])
@pytest.mark.parametrize("name", GONE)
def test_a_contacts_filter_is_refused_and_names_the_missing_condition(client, records, name, definition_kind):
    condition, target, change, label = GONE[name]
    params = {**KEPT, **_params(records, condition), "definition_kind": definition_kind}
    url = _create_url("events", params)
    client.force_login(records.user)
    assert client.get(url).context["valid"]
    change(records, getattr(records, target))

    opened = client.get(url)
    refused = client.post(url, {"operation": "create", "name": "Mein Filter"})

    assert opened.context["error"] == REFUSED % label
    assert opened.content.decode().count(REFUSED % label) == 1
    _assert_refused(refused, label, HIDDEN[target])


@pytest.mark.parametrize("definition_kind", ["filter", "view"])
def test_the_rest_is_kept_and_saved_without_the_missing_condition(client, records, definition_kind):
    """The form keeps name and conditions; sending it again saves what is still listed on the page."""
    params = {**KEPT, "client": str(records.person.pk), "case": str(records.case.pk), "sort": "-own:base:occurred_at"}
    url = _create_url("events", {**params, "definition_kind": definition_kind})
    client.force_login(records.user)
    _update(is_deleted=True)(records, records.case)

    refused = client.post(url, {"operation": "create", "name": "Mein Filter"})

    assert refused.context["form"].non_field_errors() == [REFUSED % "Fall"]
    assert refused.context["form"]["name"].value() == "Mein Filter"
    assert refused.context["state"] == {**KEPT, "client": str(records.person.pk)}
    assert [chip["key"] for chip in refused.context["preview"]] == ["client", "mine"]
    retry = refused.context["retry_query"]
    assert "case" not in parse_qs(retry)
    assert f'action="?{retry.replace("&", "&amp;")}"' in refused.content.decode()

    saved = client.post(f"{url.split('?')[0]}?{retry}", {"operation": "create", "name": "Mein Filter"})

    assert saved.status_code == 302
    stored = SavedListFilter.objects.get()
    assert stored.is_view == (definition_kind == "view")
    definition = decode_definition(stored)
    if stored.is_view:
        assert definition["sort"] == "-own:base:occurred_at"
        definition = definition["filters"]
    assert definition["params"] == {**KEPT, "client": str(records.person.pk)}


def test_all_missing_conditions_stand_in_one_message(client, records):
    params = {
        **KEPT,
        **_params(records, "person"),
        **_params(records, "case"),
        **_params(records, "account"),
        **_params(records, "excluded_type"),
    }
    client.force_login(records.user)
    _switch_off("clients")(records, None)
    _delete(records, records.account)
    _update(sensitivity="high")(records, records.type)

    refused = client.post(_create_url("events", params), {"operation": "create", "name": "Mein Filter"})

    _assert_refused(refused, "Person, Fall, Erfassendes Konto, Ausgeschlossener Dokumentationstyp", "")
    assert refused.context["retry_query"] == "mine=1"


@pytest.mark.parametrize(
    ("condition", "target", "label"),
    [
        ("excluded_account", "account", "Ausgeschlossenes Konto"),
        ("excluded_type", "type", "Ausgeschlossener Dokumentationstyp"),
    ],
)
def test_one_of_two_exclusions_is_missing(client, records, condition, target, label):
    """The remaining exclusion must not hide that the other one is gone."""
    [(key, [gone])] = _params(records, condition).items()
    other = str(getattr(records, f"other_{target}").pk)
    client.force_login(records.user)
    _move_away(records, getattr(records, target))

    refused = client.post(_create_url("events", {key: [gone, other]}), {"operation": "create", "name": "Mein Filter"})

    _assert_refused(refused, label, HIDDEN[target])
    assert parse_qs(refused.context["retry_query"]) == {key: [other]}


@pytest.mark.parametrize(
    ("kind", "type_key", "prefix"), [("events", "doc_type", "f."), ("clients", "e.doc_type", "e.f.")]
)
def test_one_of_two_options_is_missing(client, records, kind, type_key, prefix):
    params = {type_key: str(records.type.pk), f"{prefix}auswahl": ["a", "b"]}
    client.force_login(records.user)
    _remove_option(records, records.field)

    refused = client.post(_create_url(kind, params), {"operation": "create", "name": "Mein Filter"})

    _assert_refused(refused, "Feld", " A")
    assert parse_qs(refused.context["retry_query"])[f"{prefix}auswahl"] == ["b"]


def test_an_unusable_date_is_not_left_out(client, records):
    refused_url = _create_url("events", {**KEPT, "date_from": "2026-02-30", "date_to": "2026-03-31"})
    client.force_login(records.user)

    refused = client.post(refused_url, {"operation": "create", "name": "Mein Filter"})

    _assert_refused(refused, "Zeitraum")
    assert parse_qs(refused.context["retry_query"]) == {"mine": ["1"], "date_to": ["2026-03-31"]}


@pytest.mark.parametrize("condition", ["person", "case", "account", "excluded_account", "type", "excluded_type"])
def test_the_answer_does_not_tell_foreign_unreadable_and_deleted_records_apart(
    client, records, condition, second_facility
):
    """Same status, message and page for a record of another facility, a forbidden and an invented one."""
    [(key, own)] = _params(records, condition).items()
    foreign_person = Client.objects.create(facility=second_facility, pseudonym=f"{SECRET} fremd")
    foreign = {
        "person": foreign_person,
        "case": Case.objects.create(facility=second_facility, client=foreign_person, title=f"{SECRET} fremd"),
        "account": _account(second_facility, "fremd"),
        "type": _type(second_facility, "fremd"),
    }[condition.removeprefix("excluded_")]
    unreadable = _type(records.facility, "gesperrt", sensitivity="high")
    invented = "999999999" if "account" in condition else "00000000-0000-4000-8000-000000000000"
    client.force_login(records.user)
    values = [str(foreign.pk), invented] + ([str(unreadable.pk)] if "type" in condition else [])

    def answer(value):
        url = _create_url("events", {**KEPT, key: [value] if isinstance(own, list) else value})
        response = client.post(url, {"operation": "create", "name": "Mein Filter"})
        content = response.content.decode()
        assert SECRET not in content
        # Account IDs are short numbers that also occur elsewhere on the page.
        assert "account" in condition or value not in content
        return response.status_code, response.context["form"].non_field_errors(), response.context["retry_query"]

    answers = [answer(value) for value in values]

    assert answers[0][0] == 400
    assert answers[0][2] == "mine=1"
    assert all(item == answers[0] for item in answers)


def test_empty_conditions_are_no_missing_ones(client, records):
    """An emptied form field was never chosen."""
    empty = ("client", "case", "created_by", "time_filter", "doc_type", "anonymous", "created_via", "active_bans")
    params = {**KEPT, **dict.fromkeys((*empty, "range", "date_from", "date_to", "doc_type.not", "created_by.not"), "")}
    client.force_login(records.user)
    _switch_off("clients")(records, None)

    saved = client.post(_create_url("events", params), {"operation": "create", "name": "Mein Filter"})

    assert saved.status_code == 302
    assert decode_definition(SavedListFilter.objects.get())["params"] == KEPT


def test_all_conditions_available_are_saved_as_before(client, records):
    params = {**KEPT, "range": "this_week"}
    for name in ("person", "case", "account", "excluded_account", "excluded_type", "anonymous", "bans"):
        params |= _params(records, name)
    client.force_login(records.user)

    saved = client.post(_create_url("events", params), {"operation": "create", "name": "Mein Filter"})

    assert saved.status_code == 302
    assert decode_definition(SavedListFilter.objects.get())["params"] == params


def _saved_with_person(records):
    definition = make_definition("events", {**KEPT, **_params(records, "person")}, records.facility, records.user)
    return mutate_saved_filter(
        records.facility, records.user, "events", "create", name="Alt", definition=definition
    ), definition


def test_overwriting_is_refused_and_keeps_the_stored_filter(client, records):
    saved, before = _saved_with_person(records)
    client.force_login(records.user)
    _update(is_deleted=True)(records, records.case)
    params = {**KEPT, **_params(records, "case"), "adjust_saved": str(saved.pk), "saved_revision": "1"}
    base = reverse("core:saved_filter_edit", kwargs={"list_kind": "events", "pk": saved.pk})
    data = {"operation": "overwrite", "name": "Alt", "revision": "1"}

    refused = client.post(f"{base}?{urlencode(params)}", data)

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [REFUSED % "Fall"]
    saved.refresh_from_db()
    assert (decode_definition(saved), saved.revision) == (before, 1)

    assert client.post(f"{base}?{refused.context['retry_query']}", data).status_code == 302
    saved.refresh_from_db()
    assert decode_definition(saved)["params"] == KEPT


@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_a_filter_with_a_missing_condition_can_be_renamed_and_deleted(client, records, operation):
    saved, before = _saved_with_person(records)
    _update(is_active=False)(records, records.person)
    client.force_login(records.user)
    url = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})

    response = client.post(url, {"operation": operation, "name": "Neu", "revision": "1"})

    assert response.status_code == 302
    remaining = list(SavedListFilter.objects.all())
    assert [decode_definition(item) for item in remaining] == ([before] if operation == "rename" else [])


def test_a_stored_filter_with_a_missing_condition_opens_its_check_page(client, records):
    saved, _before = _saved_with_person(records)
    _update(is_active=False)(records, records.person)
    client.force_login(records.user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})

    loaded = client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "events", "pk": saved.pk}))
    listed = client.get(reverse("core:event_list"), {**KEPT, "saved": saved.pk, "saved_revision": 1})

    assert (loaded.status_code, loaded.url) == (302, detail)
    assert (listed.status_code, listed.url) == (302, detail)


def test_a_person_filter_is_not_saved_without_the_facility_bans(client, records):
    client.force_login(records.user)
    _update(is_active=False)(records, records.ban)

    refused = client.post(
        _create_url("clients", {"stage": "identified", "active_bans": "1"}),
        {"operation": "create", "name": "Mein Filter"},
    )

    _assert_refused(refused, "Gültiges Hausverbot")
    assert refused.context["retry_query"] == "stage=identified"


@pytest.mark.parametrize("kind", ["clients", "cases"])
def test_conditions_that_depend_on_a_missing_contact_type_are_named(client, records, kind):
    params = {
        "e.doc_type": str(records.type.pk),
        "e.f.auswahl": ["a"],
        "e.not": "1",
        "e.date_from": timezone.localdate().isoformat(),
    }
    client.force_login(records.user)
    _update(sensitivity="high")(records, records.type)

    refused = client.post(_create_url(kind, params), {"operation": "create", "name": "Mein Filter"})

    _assert_refused(refused, "Kontakt-Eintrag, Feld")
    assert refused.context["retry_query"] == ""


def test_the_message_is_translated(client, records):
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    client.cookies["django_language"] = "en"
    User.objects.filter(pk=records.user.pk).update(preferred_language="en")

    with translation.override("en"):
        refused = client.post(
            _create_url("events", {**_params(records, "person"), **_params(records, "case")}),
            {"operation": "create", "name": "My filter"},
        )

    assert refused.context["form"].non_field_errors() == [
        "Conditions no longer available: Person, Case. Nothing was saved."
    ]


NAMED = "Nicht mehr verfügbare Bedingungen: %s."
COLUMNS = ["own:base:occurred_at", "own:base:id"]


def _loaded(records, kind, params, *, is_view=False, columns=COLUMNS):
    """A saved entry and the query of its list while it is loaded."""
    if is_view:
        definition = make_view_definition(kind, params, records.facility, records.user, columns)
    else:
        definition = make_definition(kind, params, records.facility, records.user)
    saved = mutate_saved_filter(records.facility, records.user, kind, "create", name="Alt", definition=definition)
    return saved, definition, {**params, "saved": str(saved.pk), "saved_revision": "1"}


def _edit_url(saved, query):
    query = query if isinstance(query, str) else urlencode(query, doseq=True)
    return f"{reverse('core:saved_filter_edit', kwargs={'list_kind': saved.list_kind, 'pk': saved.pk})}?{query}"


def _save(client, url, operation, name="Neuer Name"):
    return client.post(url, {"operation": operation, "name": name, "revision": "1"})


def _conditions(saved):
    definition = decode_definition(saved)
    return definition["filters"]["params"] if saved.is_view else definition["params"]


@pytest.mark.parametrize("operation", ["overwrite", "create"])
@pytest.mark.parametrize("name", GONE)
def test_saving_from_a_loaded_filter_gives_the_same_answer(client, records, name, operation):
    condition, target, change, label = GONE[name]
    saved, before, query = _loaded(records, "events", {**KEPT, **_params(records, condition)})
    client.force_login(records.user)
    change(records, getattr(records, target))

    refused = _save(client, _edit_url(saved, query), operation)

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [REFUSED % label]
    assert f"{SECRET}{HIDDEN[target]}" not in refused.content.decode()
    stored = SavedListFilter.objects.get()
    assert (decode_definition(stored), stored.revision) == (before, 1)


@pytest.mark.parametrize("operation", ["overwrite", "create"])
@pytest.mark.parametrize("is_view", [False, True], ids=["filter", "view"])
def test_a_loaded_filter_keeps_name_and_new_conditions(client, records, is_view, operation):
    saved, before, query = _loaded(records, "events", {**KEPT, **_params(records, "person")}, is_view=is_view)
    query |= {**_params(records, "account"), "sort": "-own:base:occurred_at"}
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    url = _edit_url(saved, query)

    opened = client.get(url)
    refused = _save(client, url, operation)

    expected = {**KEPT, "created_by": str(records.account.pk)}
    assert opened.status_code == 200
    assert opened.context["error"] == REFUSED % "Person"
    assert refused.status_code == 400
    assert refused.context["form"]["name"].value() == "Neuer Name"
    assert refused.context["state"] == expected
    if is_view:
        assert refused.context["definition"]["columns"] == COLUMNS
    assert decode_definition(SavedListFilter.objects.get()) == before

    again = _save(client, _edit_url(saved, refused.context["retry_query"]), operation)

    assert again.status_code == 302
    saved.refresh_from_db()
    if operation == "overwrite":
        assert _conditions(SavedListFilter.objects.get()) == expected
        assert saved.revision == 2
    else:
        assert (decode_definition(saved), saved.revision) == (before, 1)
        result = SavedListFilter.objects.exclude(pk=saved.pk).get()
        assert _conditions(result) == expected
        if is_view:
            assert decode_definition(result)["columns"] == COLUMNS
            assert decode_definition(result)["sort"] == "-own:base:occurred_at"


def test_the_menu_entry_of_a_loaded_filter_gives_the_same_answer(client, records):
    """ "Save filter" in the menu keeps the loaded entry in its link as well."""
    _saved, _before, query = _loaded(records, "events", {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)

    refused = _save(client, _create_url("events", query), "create")

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [REFUSED % "Person"]
    retry = f"{reverse('core:saved_filter_create', kwargs={'list_kind': 'events'})}?{refused.context['retry_query']}"
    assert _save(client, retry, "create").status_code == 302
    assert SavedListFilter.objects.count() == 2


@pytest.mark.parametrize("operation", ["overwrite", "create"])
def test_a_loss_that_the_list_already_left_out_is_named_before_saving(client, records, operation):
    """The list was shown after the person was gone: its link no longer carries the condition."""
    saved, before, query = _loaded(records, "events", {**KEPT, **_params(records, "person")})
    del query["client"]
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)

    refused = _save(client, _edit_url(saved, query), operation)

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [REFUSED % "Person"]
    assert decode_definition(SavedListFilter.objects.get()) == before
    assert _save(client, _edit_url(saved, refused.context["retry_query"]), operation).status_code == 302


def test_one_missing_exclusion_of_a_loaded_filter_is_named(client, records):
    other = str(records.other_type.pk)
    params = {"doc_type.not": [str(records.type.pk), other]}
    saved, before, query = _loaded(records, "events", params)
    client.force_login(records.user)
    _move_away(records, records.type)

    refused = _save(client, _edit_url(saved, {**query, "doc_type.not": [other]}), "overwrite")

    assert refused.context["form"].non_field_errors() == [REFUSED % "Ausgeschlossener Dokumentationstyp"]
    assert parse_qs(refused.context["retry_query"])["doc_type.not"] == [other]
    assert decode_definition(SavedListFilter.objects.get()) == before


@pytest.mark.parametrize("is_view", [False, True], ids=["filter", "view"])
def test_a_condition_the_person_replaced_is_not_missing(client, records, is_view):
    saved, _before, query = _loaded(records, "events", _params(records, "person"), is_view=is_view)
    other = Client.objects.create(facility=records.facility, pseudonym="Andere Person", created_by=records.user)
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)

    response = _save(client, _edit_url(saved, {**query, "client": str(other.pk)}), "overwrite")

    assert response.status_code == 302
    saved.refresh_from_db()
    assert _conditions(saved) == {"client": str(other.pk)}
    if is_view:
        assert decode_definition(saved)["columns"] == COLUMNS


def test_fields_of_a_replaced_type_are_not_missing(client, records):
    saved, _before, query = _loaded(records, "events", _params(records, "option"))
    del query["f.auswahl"]
    client.force_login(records.user)
    _update(is_active=False)(records, records.type)

    response = _save(client, _edit_url(saved, {**query, "doc_type": str(records.other_type.pk)}), "overwrite")

    assert response.status_code == 302
    saved.refresh_from_db()
    assert _conditions(saved) == {"doc_type": str(records.other_type.pk)}


def test_a_view_that_lost_only_a_column_still_opens_its_check_page(client, records):
    """No condition is missing, so there is none to name."""
    definition = make_view_definition("events", KEPT, records.facility, records.user, COLUMNS)
    definition["columns"] = [*COLUMNS, "own:field:gone"]
    saved = SavedListFilter(facility=records.facility, owner=records.user, list_kind="events", is_view=True)
    from core.services.file_vault.encryption import encrypt_field

    saved.name_encrypted, saved.definition_encrypted = encrypt_field("Alt"), encrypt_field(json.dumps(definition))
    saved.save()
    client.force_login(records.user)

    response = _save(client, _edit_url(saved, {**KEPT, "saved": saved.pk, "saved_revision": 1}), "overwrite")

    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    assert (response.status_code, response.url) == (302, detail)
    assert "Nicht mehr verfügbare Bedingungen" not in client.get(detail).content.decode()


NOT_AVAILABLE = "Nicht mehr verfügbare Angaben: %s. Es wurde nichts gespeichert."
NAMED_COLUMN = f"Spalte „Eigene Angaben · {SECRET} Spalte“"


@pytest.fixture
def column(records):
    """A field shown as a column, of a type that no condition uses."""
    field = FieldTemplate.objects.create(facility=records.facility, name=f"{SECRET} Spalte", field_type="number")
    DocumentTypeField.objects.create(document_type=records.other_type, field_template=field)
    return SimpleNamespace(field=field, key=f"own:field:{field.pk}", columns=[*COLUMNS, f"own:field:{field.pk}"])


def _unassign(field):
    DocumentTypeField.objects.filter(field_template=field).delete()


def _assign_once_more(field):
    document_type = _type(field.facility, "Dritter")
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)


# How a column is lost, and what the message calls it. The name stands there only while the
# person may choose the column again.
LOST_COLUMNS = {
    "unassigned": (_unassign, "Spalte"),
    "deleted": (lambda field: (_unassign(field), field.delete()), "Spalte"),
    "no-right": (lambda field: _update(sensitivity="high")(None, field), "Spalte"),
    "not-in-read-views": (lambda field: _update(show_in_read_views=False)(None, field), "Spalte"),
    "other-field-type": (lambda field: _update(field_type="text")(None, field), NAMED_COLUMN),
    "other-assignment": (_assign_once_more, NAMED_COLUMN),
}


def _loaded_view(records, column, params, **extra):
    saved, before, query = _loaded(records, "events", {**params, **extra}, is_view=True, columns=column.columns)
    return saved, before, query


@pytest.mark.parametrize("operation", ["overwrite", "create"])
@pytest.mark.parametrize("loss", LOST_COLUMNS)
def test_a_view_names_a_lost_column_together_with_the_condition(client, records, column, loss, operation):
    lose, name = LOST_COLUMNS[loss]
    saved, before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    lose(column.field)
    message = NOT_AVAILABLE % f"Person, {name}"

    opened = client.get(_edit_url(saved, query))
    refused = _save(client, _edit_url(saved, query), operation)

    assert opened.context["error"] == message
    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [message]
    for page in (opened.content.decode(), refused.content.decode()):
        assert page.count(message) == 1
        assert page.count(f"{SECRET} Spalte") == name.count(SECRET)
        assert "geschieht das ohne die fehlenden Angaben" in page
    assert refused.context["form"]["name"].value() == "Neuer Name"
    stored = SavedListFilter.objects.get()
    assert (decode_definition(stored), stored.revision) == (before, 1)

    assert _save(client, _edit_url(saved, refused.context["retry_query"]), operation).status_code == 302
    result = SavedListFilter.objects.exclude(definition_encrypted=stored.definition_encrypted).get()
    assert _conditions(result) == KEPT
    assert decode_definition(result)["columns"] == COLUMNS


@pytest.mark.parametrize("loss", LOST_COLUMNS)
def test_a_lost_column_is_named_when_the_condition_was_replaced(client, records, column, loss):
    lose, name = LOST_COLUMNS[loss]
    saved, before, query = _loaded_view(records, column, _params(records, "person"))
    other = Client.objects.create(facility=records.facility, pseudonym="Andere Person", created_by=records.user)
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    lose(column.field)

    refused = _save(client, _edit_url(saved, {**query, "client": str(other.pk)}), "overwrite")

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [NOT_AVAILABLE % name]
    stored = SavedListFilter.objects.get()
    assert (decode_definition(stored), stored.revision) == (before, 1)

    assert _save(client, _edit_url(saved, refused.context["retry_query"]), "overwrite").status_code == 302
    saved.refresh_from_db()
    assert _conditions(saved) == {"client": str(other.pk)}
    assert decode_definition(saved)["columns"] == COLUMNS


@pytest.mark.parametrize(
    ("role", "sensitivity", "name"),
    [
        (User.Role.ASSISTANT, "elevated", "Spalte"),
        (User.Role.ASSISTANT, "high", "Spalte"),
        (User.Role.STAFF, "high", "Spalte"),
        # Both may still read the field. Protecting it encrypts it, which changes the column.
        (User.Role.LEAD, "high", NAMED_COLUMN),
        (User.Role.FACILITY_ADMIN, "high", NAMED_COLUMN),
    ],
)
def test_a_column_hidden_from_the_role_is_not_named(client, records, column, role, sensitivity, name):
    User.objects.filter(pk=records.user.pk).update(role=role)
    records.user.refresh_from_db()
    saved, _before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    column.field.sensitivity = sensitivity
    column.field.save()

    refused = _save(client, _edit_url(saved, query), "overwrite")
    detail = client.get(reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk}))

    assert refused.context["form"].non_field_errors() == [NOT_AVAILABLE % f"Person, {name}"]
    for page in (refused.content.decode(), detail.content.decode()):
        assert f"Nicht mehr verfügbare Angaben: Person, {name}." in page
        assert page.count(f"{SECRET} Spalte") == name.count(SECRET)
        assert str(column.field.pk) not in page


def test_the_check_page_names_the_column_with_the_condition(client, records, column):
    saved, _before, _query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    _update(is_active=False)(records, records.person)
    assert "Nicht mehr verfügbare Bedingungen: Person." in client.get(detail).content.decode()
    _unassign(column.field)

    page = client.get(detail).content.decode()

    assert "Nicht mehr verfügbare Angaben: Person, Spalte." in page
    assert "Nicht mehr verfügbare Bedingungen" not in page


@pytest.mark.parametrize(
    ("loss", "names"),
    [
        ("unassigned", "Person, Spalte, Sortierung"),
        ("other-field-type", f"Person, {NAMED_COLUMN}, Sortierung"),
        (None, "Person"),
    ],
)
def test_the_check_page_names_the_lost_sorting(client, records, column, loss, names):
    saved, _before, _query = _loaded_view(records, column, {**KEPT, **_params(records, "person")}, sort=column.key)
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    if loss:
        LOST_COLUMNS[loss][0](column.field)

    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    page = html.unescape(client.get(detail).content.decode())

    assert f"Nicht mehr verfügbare {'Angaben' if loss else 'Bedingungen'}: {names}." in page
    assert f"Sortierung: {'Standard' if loss else f'Eigene Angaben · {SECRET} Spalte'}" in page


def test_the_check_page_names_a_sorting_by_a_column_that_is_not_shown(client, records, column):
    params = {**KEPT, **_params(records, "person"), "sort": column.key}
    saved, _before, _query = _loaded(records, "events", params, is_view=True)
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    _unassign(column.field)

    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})

    assert "Nicht mehr verfügbare Angaben: Person, Sortierung." in client.get(detail).content.decode()


def test_a_column_the_person_removed_is_not_missing(client, records, column):
    saved, _before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    editor = reverse("core:list_columns", kwargs={"list_kind": "events"}, query=query)
    assert client.post(editor, {"operation": "save", "revision": 1, "columns": COLUMNS[::-1]}).status_code == 302
    _update(is_active=False)(records, records.person)
    _unassign(column.field)

    refused = _save(client, _edit_url(saved, query), "overwrite")

    assert refused.context["form"].non_field_errors() == [REFUSED % "Person"]
    assert _save(client, _edit_url(saved, refused.context["retry_query"]), "overwrite").status_code == 302
    saved.refresh_from_db()
    assert decode_definition(saved)["columns"] == COLUMNS[::-1]


@pytest.mark.parametrize(
    ("definition_kind", "message"), [("filter", REFUSED % "Person"), ("view", NOT_AVAILABLE % "Person, Spalte")]
)
def test_the_menu_entries_of_a_loaded_view_name_what_they_would_save(client, records, column, definition_kind, message):
    """A filter has no columns."""
    _saved, _before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    _unassign(column.field)

    refused = _save(client, _create_url("events", {**query, "definition_kind": definition_kind}), "create")

    assert refused.context["form"].non_field_errors() == [message]


@pytest.mark.parametrize("replaced", [False, True], ids=["condition-lost", "condition-replaced"])
def test_a_view_sorted_by_the_lost_column_is_saved_with_the_second_click(client, records, column, replaced):
    saved, before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")}, sort=f"-{column.key}")
    assert before["sort"] == f"-{column.key}"
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    _unassign(column.field)
    expected, names = KEPT, "Person, Spalte, Sortierung"
    if replaced:
        other = Client.objects.create(facility=records.facility, pseudonym="Andere Person", created_by=records.user)
        expected, names = {**KEPT, "client": str(other.pk)}, "Spalte, Sortierung"
        query |= expected

    refused = _save(client, _edit_url(saved, query), "overwrite")

    assert refused.context["form"].non_field_errors() == [NOT_AVAILABLE % names]
    assert _save(client, _edit_url(saved, refused.context["retry_query"]), "overwrite").status_code == 302
    saved.refresh_from_db()
    after = decode_definition(saved)
    assert (_conditions(saved), after["columns"], after["sort"]) == (expected, COLUMNS, "")


@pytest.mark.parametrize(
    ("is_view", "message"),
    [(False, REFUSED % "Person"), (True, NOT_AVAILABLE % "Person, Spalte")],
    ids=["filter", "view"],
)
def test_another_refusal_names_the_loss_as_well(client, records, column, is_view, message):
    """The way back from here leaves the loss out, so this page is the last one that can name it."""
    params = {**KEPT, **_params(records, "person")}
    saved, before, query = _loaded(records, "events", params, is_view=is_view, columns=column.columns)
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    _unassign(column.field)

    refused = _save(client, _edit_url(saved, {**query, "q": "Wort"}), "overwrite")

    [shown] = refused.context["form"].non_field_errors()
    assert shown.startswith("Entfernen Sie die Freitextsuche")
    assert shown.endswith(f" {message}")
    assert decode_definition(SavedListFilter.objects.get()) == before


def test_the_message_about_a_column_is_translated(client, records, column):
    saved, _before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    User.objects.filter(pk=records.user.pk).update(preferred_language="en")
    client.force_login(records.user)
    client.cookies["django_language"] = "en"
    _update(is_active=False)(records, records.person)
    LOST_COLUMNS["other-field-type"][0](column.field)

    refused = _save(client, _edit_url(saved, query), "overwrite")

    [message] = refused.context["form"].non_field_errors()
    assert message.startswith("No longer available: Person, Column “")
    assert message.endswith(f"{SECRET} Spalte”. Nothing was saved.")


@pytest.mark.parametrize("route", ["event_list", "list_columns"])
def test_every_other_page_of_a_loaded_filter_still_leads_to_the_check_page(client, records, route):
    saved, _before, query = _loaded(records, "events", {**KEPT, **_params(records, "person")})
    client.force_login(records.user)
    _update(is_active=False)(records, records.person)
    url = reverse(f"core:{route}", kwargs={"list_kind": "events"} if route == "list_columns" else None, query=query)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})

    responses = [client.get(url)] + ([client.post(url, {"action": "save"})] if route == "list_columns" else [])

    assert [(response.status_code, response.url) for response in responses] == [(302, detail)] * len(responses)


def _change_before_writing(monkeypatch, change):
    from core.views import saved_list_filters as views

    write = views.mutate_saved_filter

    def changed_meanwhile(*args, **kwargs):
        change()
        return write(*args, **kwargs)

    monkeypatch.setattr(views, "mutate_saved_filter", changed_meanwhile)


@pytest.mark.parametrize("definition_kind", ["filter", "view"])
def test_a_loss_between_check_and_writing_is_named(client, records, monkeypatch, definition_kind):
    params = {**KEPT, **_params(records, "person"), "definition_kind": definition_kind}
    url = _create_url("events", params)
    client.force_login(records.user)
    with monkeypatch.context() as patch:
        _change_before_writing(patch, lambda: _update(is_active=False)(records, records.person))
        refused = _save(client, url, "create")

    _assert_refused(refused, "Person", HIDDEN["person"])
    assert refused.context["form"]["name"].value() == "Neuer Name"
    assert refused.context["state"] == KEPT
    assert _save(client, f"{url.split('?')[0]}?{refused.context['retry_query']}", "create").status_code == 302
    assert _conditions(SavedListFilter.objects.get()) == KEPT


def _refused_while_writing(client, records, url, operation, *changes):
    """Send the form while the *changes* happen between the check and the writing."""
    with pytest.MonkeyPatch.context() as patch:
        _change_before_writing(patch, lambda: [change() for change in changes])
        refused = _save(client, url, operation)
    assert refused.status_code == 400
    return refused


def _lose_the_person(records):
    return lambda: _update(is_active=False)(records, records.person)


def _assert_named_and_not_stored(refused, message, stored):
    assert refused.context["form"].non_field_errors() == [message]
    page = refused.content.decode()
    assert page.count(message) == 1
    assert refused.context["form"]["name"].value() == "Neuer Name"
    assert [(item.pk, decode_definition(item), item.revision) for item in SavedListFilter.objects.all()] == stored
    return page


@pytest.mark.parametrize("operation", ["overwrite", "create"])
@pytest.mark.parametrize("selection", ["saved", "adjust_saved"], ids=["loaded", "under-repair"])
@pytest.mark.parametrize("loss", LOST_COLUMNS)
def test_a_column_lost_with_the_condition_while_writing_is_named(client, records, column, loss, selection, operation):
    lose, name = LOST_COLUMNS[loss]
    saved, before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")})
    query[selection] = query.pop("saved")
    client.force_login(records.user)

    refused = _refused_while_writing(
        client, records, _edit_url(saved, query), operation, _lose_the_person(records), lambda: lose(column.field)
    )

    page = _assert_named_and_not_stored(refused, NOT_AVAILABLE % f"Person, {name}", [(saved.pk, before, 1)])
    assert page.count(f"{SECRET} Spalte") == name.count(SECRET)
    assert "geschieht das ohne die fehlenden Angaben" in page
    assert refused.context["definition"]["columns"] == COLUMNS

    assert _save(client, _edit_url(saved, refused.context["retry_query"]), operation).status_code == 302
    others = SavedListFilter.objects.exclude(pk=saved.pk)
    result = SavedListFilter.objects.get() if operation == "overwrite" else others.get()
    assert _conditions(result) == KEPT
    assert decode_definition(result)["columns"] == COLUMNS


@pytest.mark.parametrize("selection", ["saved", "adjust_saved"], ids=["loaded", "under-repair"])
def test_a_column_lost_alone_while_writing_is_named(client, records, column, selection):
    saved, before, query = _loaded_view(records, column, KEPT)
    query[selection] = query.pop("saved")
    client.force_login(records.user)

    refused = _refused_while_writing(
        client, records, _edit_url(saved, query), "overwrite", lambda: _unassign(column.field)
    )

    _assert_named_and_not_stored(refused, NOT_AVAILABLE % "Spalte", [(saved.pk, before, 1)])
    assert _save(client, _edit_url(saved, refused.context["retry_query"]), "overwrite").status_code == 302
    saved.refresh_from_db()
    assert (_conditions(saved), decode_definition(saved)["columns"]) == (KEPT, COLUMNS)


@pytest.mark.parametrize("selection", ["saved", "adjust_saved"], ids=["loaded", "under-repair"])
def test_a_sorting_lost_while_writing_is_named(client, records, column, selection):
    saved, before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")}, sort=f"-{column.key}")
    query[selection] = query.pop("saved")
    client.force_login(records.user)

    refused = _refused_while_writing(
        client,
        records,
        _edit_url(saved, query),
        "overwrite",
        _lose_the_person(records),
        lambda: _unassign(column.field),
    )

    message = NOT_AVAILABLE % "Person, Spalte, Sortierung"
    _assert_named_and_not_stored(refused, message, [(saved.pk, before, 1)])
    assert _save(client, _edit_url(saved, refused.context["retry_query"]), "overwrite").status_code == 302
    saved.refresh_from_db()
    after = decode_definition(saved)
    assert (_conditions(saved), after["columns"], after["sort"]) == (KEPT, COLUMNS, "")


def test_a_new_condition_lost_with_a_column_of_the_loaded_view_is_named(client, records, column):
    """The stored view never had the condition, so only its column is missing there."""
    saved, before, query = _loaded_view(records, column, KEPT)
    client.force_login(records.user)

    refused = _refused_while_writing(
        client,
        records,
        _edit_url(saved, query | _params(records, "person")),
        "overwrite",
        _lose_the_person(records),
        lambda: _unassign(column.field),
    )

    _assert_named_and_not_stored(refused, NOT_AVAILABLE % "Person, Spalte", [(saved.pk, before, 1)])
    assert refused.context["definition"]["columns"] == COLUMNS


def test_a_new_condition_lost_while_writing_keeps_the_view_loaded(client, records, column):
    """The stored view is still complete; what it loses later is found through ``saved``."""
    saved, _before, query = _loaded_view(records, column, KEPT)
    client.force_login(records.user)

    refused = _refused_while_writing(
        client, records, _edit_url(saved, query | _params(records, "person")), "overwrite", _lose_the_person(records)
    )

    assert refused.context["form"].non_field_errors() == [REFUSED % "Person"]
    assert parse_qs(refused.context["retry_query"])["saved"] == [str(saved.pk)]
    assert _save(client, _edit_url(saved, refused.context["retry_query"]), "overwrite").status_code == 302
    saved.refresh_from_db()
    assert decode_definition(saved)["columns"] == column.columns


@pytest.mark.parametrize(
    ("with_condition", "names"), [(True, "Person, Spalte"), (False, "Spalte")], ids=["with-condition", "alone"]
)
@pytest.mark.parametrize("own_columns", ["preference", "draft"])
def test_columns_the_person_chose_are_named_and_never_left_out(
    client, records, column, own_columns, with_condition, names
):
    """Such a choice is not shortened by itself, so the page offers no saving without the column."""
    client.force_login(records.user)
    params = {**KEPT, **_params(records, "person")}
    if own_columns == "draft":
        saved, _before, params = _loaded(records, "events", params, is_view=True)
        url = _edit_url(saved, params)
    else:
        url = _create_url("events", {**params, "definition_kind": "view"})
    editor = reverse("core:list_columns", kwargs={"list_kind": "events"}, query=params)
    revision = 1 if own_columns == "draft" else 0
    chosen = {"operation": "save", "revision": revision, "columns": column.columns}
    assert client.post(editor, chosen).status_code == 302
    assert client.get(url).context["definition"]["columns"] == column.columns
    stored = [(item.pk, decode_definition(item), item.revision) for item in SavedListFilter.objects.all()]

    refused = _refused_while_writing(
        client,
        records,
        url,
        "create",
        *([_lose_the_person(records)] if with_condition else []),
        lambda: _unassign(column.field),
    )

    [message] = refused.context["form"].non_field_errors()
    assert message.endswith(NOT_AVAILABLE % names)
    assert refused.context["retry_query"] is None
    assert "Wenn Sie jetzt speichern" not in refused.content.decode()
    _save(client, url, "create")
    assert [(item.pk, decode_definition(item), item.revision) for item in SavedListFilter.objects.all()] == stored


def test_a_changed_field_that_is_saved_anyway_is_not_named(client, records, column):
    """Chosen for the list and not stored yet, the column is saved as it is now."""
    client.force_login(records.user)
    params = {**KEPT, **_params(records, "person")}
    editor = reverse("core:list_columns", kwargs={"list_kind": "events"}, query=params)
    assert client.post(editor, {"operation": "save", "revision": 0, "columns": column.columns}).status_code == 302
    url = _create_url("events", {**params, "definition_kind": "view"})

    refused = _refused_while_writing(
        client, records, url, "create", _lose_the_person(records), lambda: _assign_once_more(column.field)
    )

    assert refused.context["form"].non_field_errors() == [REFUSED % "Person"]
    assert _save(client, f"{url.split('?')[0]}?{refused.context['retry_query']}", "create").status_code == 302
    assert decode_definition(SavedListFilter.objects.get())["columns"] == column.columns


def test_the_loss_while_writing_is_named_in_english(client, records, column):
    saved, _before, query = _loaded_view(records, column, {**KEPT, **_params(records, "person")}, sort=column.key)
    User.objects.filter(pk=records.user.pk).update(preferred_language="en")
    client.force_login(records.user)
    client.cookies["django_language"] = "en"

    refused = _refused_while_writing(
        client,
        records,
        _edit_url(saved, query),
        "overwrite",
        _lose_the_person(records),
        lambda: _unassign(column.field),
    )

    assert refused.context["form"].non_field_errors() == [
        "No longer available: Person, Column, Sort order. Nothing was saved."
    ]


def test_a_copy_of_a_filter_with_a_missing_condition_names_it(client, records):
    saved, _before = _saved_with_person(records)
    _update(is_active=False)(records, records.person)
    client.force_login(records.user)

    refused = _save(client, reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk}), "copy")

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [REFUSED % "Person"]
    assert SavedListFilter.objects.count() == 1


@pytest.fixture
def fixed_records(records):
    file_field = FieldTemplate.objects.create(facility=records.facility, name="Anlage", field_type="file")
    DocumentTypeField.objects.create(document_type=records.type, field_template=file_field)
    records.shift = TimeFilter.objects.create(
        facility=records.facility, label=f"{SECRET} Schicht", start_time=time(8), end_time=time(16)
    )
    return records


# list, condition, record that changes, change, name in the message, kept condition
FIXED = {
    "shift-deleted": ("activities", "time_filter", "shift", _delete, "Schicht", {"verb": "created"}),
    "shift-deactivated": (
        "activities",
        "time_filter",
        "shift",
        _update(is_active=False),
        "Schicht",
        {"verb": "created"},
    ),
    "shift-moved": ("activities", "time_filter", "shift", _move_away, "Schicht", {"verb": "created"}),
    "file-person": (
        "attachments",
        "client",
        "person",
        _update(is_active=False),
        "Person",
        {"mime_type": "application/pdf"},
    ),
    "file-case-no-right": (
        "attachments",
        "case",
        "case",
        _become_assistant,
        "Fall",
        {"mime_type": "application/pdf"},
    ),
    "file-type-no-right": (
        "attachments",
        "document_type",
        "type",
        _update(sensitivity="high"),
        "Dokumentationstyp",
        {"mime_type": "application/pdf"},
    ),
    "task-account": ("workitems", "assigned_to", "account", _move_away, "Zugewiesen an", {"priority": "urgent"}),
}


@pytest.mark.parametrize("loaded", [False, True], ids=["unloaded", "loaded"])
@pytest.mark.parametrize("name", FIXED)
def test_a_list_with_fixed_columns_names_the_missing_condition(client, fixed_records, name, loaded):
    records = fixed_records
    kind, key, target, change, label, kept = FIXED[name]
    record = getattr(records, target)
    params = {**kept, key: str(record.pk)}
    client.force_login(records.user)
    saved = None
    if loaded:
        saved, before, query = _loaded(records, kind, params)
        base = _edit_url(saved, query)
    else:
        base = _create_url(kind, params)
    change(records, record)

    refused = _save(client, base, "create")

    assert refused.status_code == 400
    assert refused.context["form"].non_field_errors() == [REFUSED % label]
    assert SECRET not in refused.content.decode()
    assert refused.context["form"]["name"].value() == "Neuer Name"
    assert refused.context["state"] == kept
    assert list(SavedListFilter.objects.all()) == ([saved] if loaded else [])
    if loaded:
        saved.refresh_from_db()
        assert decode_definition(saved) == before

    again = _save(client, f"{base.split('?')[0]}?{refused.context['retry_query']}", "create")

    assert again.status_code == 302
    created = SavedListFilter.objects.exclude(pk=saved.pk if saved else None).get()
    assert decode_definition(created)["params"] == kept


@pytest.mark.parametrize(
    ("kind", "key"), [("attachments", "client"), ("attachments", "document_type"), ("activities", "time_filter")]
)
def test_fixed_lists_do_not_tell_foreign_and_invented_records_apart(client, fixed_records, second_facility, kind, key):
    foreign = {
        "client": lambda: Client.objects.create(facility=second_facility, pseudonym=f"{SECRET} fremd"),
        "document_type": lambda: _type(second_facility, "fremd"),
        "time_filter": lambda: TimeFilter.objects.create(
            facility=second_facility, label=f"{SECRET} fremd", start_time=time(8), end_time=time(16)
        ),
    }[key]()
    client.force_login(fixed_records.user)

    def answer(value):
        response = _save(client, _create_url(kind, {key: value}), "create")
        content = response.content.decode()
        assert SECRET not in content
        assert value not in content
        return response.status_code, response.context["form"].non_field_errors(), response.context["retry_query"]

    answers = [answer(value) for value in (str(foreign.pk), "00000000-0000-4000-8000-000000000000")]

    assert answers[0][0] == 400
    assert answers[0] == answers[1]


@pytest.mark.parametrize("is_view", [False, True], ids=["filter", "view"])
@pytest.mark.parametrize("name", GONE)
def test_the_check_page_names_the_missing_condition(client, records, name, is_view):
    condition, target, change, label = GONE[name]
    saved, _before, _query = _loaded(records, "events", {**KEPT, **_params(records, condition)}, is_view=is_view)
    client.force_login(records.user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    assert "Nicht mehr verfügbare Bedingungen" not in client.get(detail).content.decode()
    change(records, getattr(records, target))

    page = client.get(detail).content.decode()

    assert NAMED % label in page
    assert f"{SECRET}{HIDDEN[target]}" not in page


@pytest.mark.parametrize("name", FIXED)
def test_the_check_page_of_a_fixed_list_names_the_missing_condition(client, fixed_records, name):
    kind, key, target, change, label, kept = FIXED[name]
    record = getattr(fixed_records, target)
    saved, _before, _query = _loaded(fixed_records, kind, {**kept, key: str(record.pk)})
    client.force_login(fixed_records.user)
    change(fixed_records, record)

    page = client.get(reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk})).content.decode()

    assert NAMED % label in page
    assert SECRET not in page
