"""Saved selections survive list updates without changing domain filter state."""

import re
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, FieldTemplate, SavedListFilter
from core.services.saved_list_filters import make_definition, mutate_saved_filter

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind,prefix,type_key", [("events", "f.", "doc_type"), ("clients", "e.f.", "e.doc_type")])
def test_saving_rejects_excluded_option_removed_after_preview(client, facility, staff_user, kind, prefix, type_key):
    document_type = DocumentType.objects.create(facility=facility, name="Filtertyp", entity_type="event")
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Bereich",
        field_type="select",
        options_json=[{"slug": "a", "label": "A"}, {"slug": "b", "label": "B"}],
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    params = {type_key: str(document_type.pk), prefix + "bereich.not": ["b", "a", "b", ""]}
    url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + "?" + urlencode(params, doseq=True)
    client.force_login(staff_user)
    preview = client.get(url)
    assert preview.status_code == 200 and preview.context["valid"]
    assert preview.context["definition"]["fields"][0]["conditions"] == {".not": ["a", "b"]}
    field.options_json = [{"slug": "a", "label": "A"}]
    field.save()

    response = client.post(url, {"operation": "create", "name": "Ohne A und B"})

    assert response.status_code == 400
    assert not response.context["valid"]
    assert not SavedListFilter.objects.exists()


@pytest.mark.parametrize(
    "kind,entity,prefix,type_key",
    [
        ("events", "event", "f.", "doc_type"),
        ("clients", "client", "f.", "doc_type"),
        ("cases", "case", "f.", "doc_type"),
        ("clients", "event", "e.f.", "e.doc_type"),
        ("cases", "event", "e.f.", "e.doc_type"),
    ],
)
def test_saving_rejects_field_condition_removed_after_preview(
    client, facility, staff_user, kind, entity, prefix, type_key
):
    document_type = DocumentType.objects.create(facility=facility, name="Filtertyp", entity_type=entity)
    field = FieldTemplate.objects.create(
        facility=facility, name="Freigabe", field_type="select", options_json=[{"slug": "a", "label": "A"}]
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    params = {type_key: str(document_type.pk), prefix + "freigabe": ["a", ""]}
    url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + "?" + urlencode(params, doseq=True)
    client.force_login(staff_user)
    preview = client.get(url)
    assert preview.status_code == 200 and preview.context["valid"]
    assert preview.context["definition"]["fields"][0]["conditions"] == {"": ["a"]}
    field.is_filterable = False
    field.save()

    response = client.post(url, {"operation": "create", "name": "Mit Freigabe"})

    assert response.status_code == 400
    assert not response.context["valid"]
    assert not SavedListFilter.objects.exists()


@pytest.mark.parametrize("kind,entity", [("clients", "client"), ("cases", "case")])
def test_saving_ignores_hidden_sole_document_type_marker(facility, staff_user, kind, entity):
    document_type = DocumentType.objects.create(facility=facility, name="Filtertyp", entity_type=entity)
    identifier = str(document_type.pk)

    definition = make_definition(kind, {"doc_type": identifier, "f.doc_type_origin": identifier}, facility, staff_user)

    assert definition == {"version": 1, "params": {}, "fields": []}


@pytest.mark.parametrize("kind,entity", [("events", "event"), ("clients", "client"), ("cases", "case")])
def test_saving_rejects_document_type_removed_after_preview(client, facility, staff_user, kind, entity):
    document_type = DocumentType.objects.create(facility=facility, name="Filtertyp", entity_type=entity)
    DocumentType.objects.create(facility=facility, name="Anderer Typ", entity_type=entity)
    identifier = str(document_type.pk)
    params = {"doc_type": identifier, "f.doc_type_origin": identifier}
    url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + "?" + urlencode(params)
    client.force_login(staff_user)
    preview = client.get(url)
    assert preview.status_code == 200 and preview.context["valid"]
    document_type.is_active = False
    document_type.save()

    response = client.post(url, {"operation": "create", "name": "Nach Typ"})

    assert response.status_code == 400
    assert not response.context["valid"]
    assert not SavedListFilter.objects.exists()


@pytest.mark.parametrize("kind", ["events", "clients", "cases"])
def test_selected_filter_survives_get_form_chips_and_htmx(client, facility, staff_user, kind):
    metadata = {"events": {"mine": "1"}, "clients": {"stage": "identified"}, "cases": {"status": "open"}}[kind]
    saved = mutate_saved_filter(
        facility,
        staff_user,
        kind,
        "create",
        name="Persönlicher Filter",
        definition=make_definition(kind, metadata, facility, staff_user),
    )
    client.force_login(staff_user)
    url = reverse("core:" + {"events": "event_list", "clients": "client_list", "cases": "case_list"}[kind])
    params = {**metadata, "saved": str(saved.pk), "saved_revision": "1"}
    response = client.get(url, params)
    assert response.status_code == 200
    html = response.content.decode()
    form = re.search(r'<form\b[^>]*id="(?:event|client|case)-filters"[^>]*>(.*?)</form>', html, re.S)[1]
    assert f'name="saved" value="{saved.pk}"' in form
    # Refs #2946: the saved block is part of the one toolbar.
    assert "data-saved-list-filters" in form
    assert response.context["saved_filter_ui"]["dirty"] is False
    for chip in response.context["active_filters"]:
        assert parse_qs(urlsplit(chip["remove_url"]).query)["saved"] == [str(saved.pk)]
    assert parse_qs(response.context["pagination_params"])["saved"] == [str(saved.pk)]
    changed = client.get(url, {**params, "q": "abc"}, HTTP_HX_REQUEST="true")
    assert changed.context["saved_filter_ui"]["dirty"] is True
    fragment = changed.content.decode()
    toolbar = re.search(r'<form\b[^>]*hx-swap-oob="outerHTML"[^>]*>(.*?)</form>', fragment, re.S)[1]
    assert "data-saved-list-filters" in toolbar and "geändert" in toolbar
    assert f'name="saved" value="{saved.pk}"' in fragment


@pytest.mark.parametrize("kind,entity", [("events", "event"), ("clients", "client"), ("cases", "case")])
def test_stale_saved_definition_redirects_before_domain_selection(
    client, facility, staff_user, kind, entity, monkeypatch
):
    document_type = DocumentType.objects.create(facility=facility, name="Filtertyp", entity_type=entity)
    field = FieldTemplate.objects.create(facility=facility, name="Freigabe", field_type="boolean")
    assignment = DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    saved = mutate_saved_filter(
        facility,
        staff_user,
        kind,
        "create",
        name="Mit Bedingung",
        definition=make_definition(kind, {"doc_type": str(document_type.pk), "f.freigabe": "1"}, facility, staff_user),
    )
    assignment.delete()
    client.force_login(staff_user)
    module, method = {
        "events": ("core.views.event_list", "event_list_queryset"),
        "clients": ("core.views.clients", "apply_entity_list_filters"),
        "cases": ("core.views.cases", "apply_entity_list_filters"),
    }[kind]
    monkeypatch.setattr(module + "." + method, lambda *args, **kwargs: pytest.fail("Stale saved query executed"))
    url = reverse("core:" + {"events": "event_list", "clients": "client_list", "cases": "case_list"}[kind])
    destination = reverse("core:saved_filter_detail", kwargs={"list_kind": kind, "pk": saved.pk})
    response = client.get(url, {"saved": str(saved.pk)})
    assert response.status_code == 302 and response.url == destination
    response = client.get(url, {"saved": str(saved.pk)}, HTTP_HX_REQUEST="true")
    assert response.headers["HX-Redirect"] == destination


@pytest.mark.parametrize("selection", ["saved", "adjust_saved"])
@pytest.mark.parametrize("preset", ["this_week", ""])
def test_period_links_keep_selection_and_repeated_fields_but_reset_clears_it(
    client, facility, staff_user, doc_type_contact, selection, preset
):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Bereich",
        field_type="multi_select",
        options_json=[{"slug": "a", "label": "A"}, {"slug": "b", "label": "B"}],
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    params = {"doc_type": str(doc_type_contact.pk), "f.bereich": ["a", "b"], "created_via": "tally"}
    if preset:
        params["range"] = preset
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Auswahl",
        definition=make_definition("events", params, facility, staff_user),
    )
    client.force_login(staff_user)
    response = client.get(reverse("core:event_list"), {**params, selection: str(saved.pk), "saved_revision": "1"})
    assert response.status_code == 200
    assert len(response.context["period_segments"]) == 4
    for link in [*response.context["period_segments"], response.context["period_extra"]]:
        values = parse_qs(urlsplit(link["url"]).query)
        assert values[selection] == [str(saved.pk)]
        assert values["saved_revision"] == ["1"]
        assert values["f.bereich"] == ["a", "b"]
        assert values["created_via"] == ["tally"]
    custom = next(link for link in response.context["period_segments"] if link["key"] == "custom")
    if not preset:
        assert urlsplit(custom["url"]).fragment == "event-date_from"
    for reset in (response.context["clear_filters_url"], response.context["saved_filter_ui"]["reset_url"]):
        assert parse_qs(urlsplit(reset).query) == {"no_default": ["1"]}
    assert not {"saved", "adjust_saved", "saved_revision"} & response.context["filters"].keys()
    reset_response = client.get(response.context["clear_filters_url"])
    assert reset_response.context["saved_filter_ui"]["selected"] is None


def test_selection_link_adapter_preserves_repeated_values_and_fragment():
    from django.test import RequestFactory

    from core.services.saved_list_filters import preserve_saved_filter_chips

    request = RequestFactory().get("/events/", {"saved": "definition", "saved_revision": "3"})
    links = [{"url": "/events/?created_via=form&created_via=tally&f.choice=a&f.choice=b#event-date_from"}]
    preserve_saved_filter_chips(request, links, url_key="url")
    url = urlsplit(links[0]["url"])
    assert parse_qs(url.query) == {
        "created_via": ["form", "tally"],
        "f.choice": ["a", "b"],
        "saved": ["definition"],
        "saved_revision": ["3"],
    }
    assert url.fragment == "event-date_from"


def test_selection_marker_does_not_change_entity_filter_audit_fingerprint(client, facility, staff_user):
    from core.models import AuditLog

    document_type = DocumentType.objects.create(facility=facility, name="Personentyp", entity_type="client")
    field = FieldTemplate.objects.create(facility=facility, name="Freigabe", field_type="boolean")
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    params = {"doc_type": str(document_type.pk), "f.freigabe": "1"}
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Freigabe",
        definition=make_definition("clients", params, facility, staff_user),
    )
    client.force_login(staff_user)
    for markers in ({}, {"saved": str(saved.pk), "saved_revision": "1"}):
        response = client.get(reverse("core:client_list"), {**params, **markers})
        assert response.status_code == 200
        assert response.context["field_filter_context"]["filters"] == params
    assert AuditLog.objects.filter(action=AuditLog.Action.LIST_FIELD_FILTER).count() == 1


def test_typing_a_search_term_does_not_write_one_audit_entry_per_term(client, facility, staff_user):
    """Refs #2946: the header field searches while typing."""
    from core.models import AuditLog

    document_type = DocumentType.objects.create(facility=facility, name="Personentyp", entity_type="client")
    field = FieldTemplate.objects.create(facility=facility, name="Freigabe", field_type="boolean")
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    params = {"doc_type": str(document_type.pk), "f.freigabe": "1"}
    client.force_login(staff_user)
    for term in ("", "A", "An", "Ann", "Anna"):
        assert client.get(reverse("core:client_list"), {**params, "q": term}).status_code == 200
    assert AuditLog.objects.filter(action=AuditLog.Action.LIST_FIELD_FILTER).count() == 1
    # Another condition is another read and stays recorded.
    assert client.get(reverse("core:client_list"), {**params, "f.freigabe": "0"}).status_code == 200
    assert AuditLog.objects.filter(action=AuditLog.Action.LIST_FIELD_FILTER).count() == 2
