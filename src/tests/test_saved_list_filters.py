"""Personal definitions never grant access or silently lose conditions."""

from datetime import date, time
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.exceptions import ValidationError
from django.http import Http404, QueryDict
from django.urls import reverse

from core.models import DocumentTypeField, FieldTemplate, SavedListFilter, TimeFilter
from core.services.saved_list_filters import (
    SavedFilterConflictError,
    decode_definition,
    make_definition,
    mutate_saved_filter,
    read_saved_filter,
    restore_definition,
)

pytestmark = pytest.mark.django_db


def test_encrypted_roundtrip_keeps_relative_period(facility, staff_user):
    definition = make_definition("events", {"range": "this_week"}, facility, staff_user)
    saved = mutate_saved_filter(facility, staff_user, "events", "create", name="Meine Woche", definition=definition)
    assert saved.name_encrypted["__encrypted__"] is True
    assert "Meine Woche" not in str(saved.name_encrypted)
    assert "this_week" not in str(saved.definition_encrypted)
    assert decode_definition(saved) == definition
    state, valid = restore_definition(definition, "events", facility, staff_user, today=date(2026, 12, 7))
    assert valid
    assert state["date_from"] == "2026-12-07"
    assert "date_from" not in definition["params"]


def test_q_must_be_removed_before_save(facility, staff_user):
    with pytest.raises(ValidationError):
        make_definition("events", {"q": "private"}, facility, staff_user)


def test_stable_field_identity_and_whole_filter_rejection(facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Bereich",
        slug="bereich",
        field_type="select",
        options_json=[{"slug": "a", "label": "A"}],
    )
    assignment = DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    definition = make_definition(
        "events", {"doc_type": str(doc_type_contact.pk), "f.bereich": ["a"]}, facility, staff_user
    )
    assert definition["fields"][0]["id"] == str(field.pk)
    field.name = "Umbenannt"
    field.save()
    assert restore_definition(definition, "events", facility, staff_user)[1]
    assignment.delete()
    state, valid = restore_definition(definition, "events", facility, staff_user)
    assert not valid
    assert "f.bereich" not in state


def test_owner_facility_and_revision_checks(facility, staff_user, lead_user, other_facility):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Privat",
        definition=make_definition("events", {}, facility, staff_user),
    )
    for tenant, user in [(facility, lead_user), (other_facility, staff_user)]:
        with pytest.raises(Http404):
            read_saved_filter(tenant, user, "events", saved.pk)
    mutate_saved_filter(facility, staff_user, "events", "rename", pk=saved.pk, revision=1, name="Neu")
    with pytest.raises(SavedFilterConflictError):
        mutate_saved_filter(facility, staff_user, "events", "rename", pk=saved.pk, revision=1, name="Veraltet")
    saved.refresh_from_db()
    assert saved.revision == 2


def test_nojs_create_load_and_foreign_access(client, facility, staff_user, lead_user):
    client.force_login(staff_user)
    url = reverse("core:saved_filter_create", kwargs={"list_kind": "events"})
    preview = client.get(url, {"mine": "1"})
    assert preview.status_code == 200
    response = client.post(url + "?mine=1", {"name": "Meine", "operation": "create"})
    assert response.status_code == 302
    saved = SavedListFilter.objects.get(owner=staff_user)
    load_url = reverse("core:saved_filter_load", kwargs={"list_kind": "events", "pk": saved.pk})
    response = client.get(load_url)
    assert response.status_code == 302
    query = QueryDict(response.url.split("?", 1)[1])
    assert query["mine"] == "1"
    assert query["saved"] == str(saved.pk)
    client.force_login(lead_user)
    assert client.get(load_url).status_code == 404


def test_inactive_type_rejects_entire_saved_query(facility, staff_user, doc_type_contact):
    definition = make_definition("events", {"doc_type": str(doc_type_contact.pk), "mine": "1"}, facility, staff_user)
    doc_type_contact.is_active = False
    doc_type_contact.save()
    state, valid = restore_definition(definition, "events", facility, staff_user)
    assert not valid
    assert state == {"mine": "1"}


def test_type_change_does_not_reinterpret_field(facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(
        facility=facility, name="Bereich", field_type="select", options_json=[{"slug": "a", "label": "A"}]
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    definition = make_definition(
        "events", {"doc_type": str(doc_type_contact.pk), "f.bereich": ["a"]}, facility, staff_user
    )
    FieldTemplate.objects.filter(pk=field.pk).update(field_type="multi_select")
    assert not restore_definition(definition, "events", facility, staff_user)[1]


def test_hidden_condition_never_reaches_management_html(client, facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Geheime Klassifikation",
        field_type="select",
        options_json=[{"slug": "private_option", "label": "Geheimer Wert"}],
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    definition = make_definition(
        "events", {"doc_type": str(doc_type_contact.pk), "f." + field.slug: ["private_option"]}, facility, staff_user
    )
    saved = mutate_saved_filter(facility, staff_user, "events", "create", name="Mein Filter", definition=definition)
    FieldTemplate.objects.filter(pk=field.pk).update(sensitivity="high")
    client.force_login(staff_user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    response = client.get(detail)
    assert response.status_code == 200
    assert not response.context["valid"]
    html = response.content.decode()
    for hidden in ["Geheime Klassifikation", "private_option", "Geheimer Wert", field.slug]:
        assert hidden not in html
    assert "no-store" in response["Cache-Control"]
    assert client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "events", "pk": saved.pk})).url == detail
    saved.refresh_from_db()
    assert decode_definition(saved) == definition


def test_corrupt_and_unknown_definitions_are_inert_but_renameable(facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Alt",
        definition=make_definition("events", {}, facility, staff_user),
    )
    for definition in [
        None,
        {},
        {"version": 9, "params": {}, "fields": []},
        {"version": 1, "params": {"q": "secret"}, "fields": []},
    ]:
        assert restore_definition(definition, "events", facility, staff_user) == ({}, False)
    saved.definition_encrypted = {"__encrypted__": True, "value": "broken"}
    saved.save()
    assert decode_definition(saved) is None
    mutate_saved_filter(facility, staff_user, "events", "rename", pk=saved.pk, revision=1, name="Neuer Name")
    with pytest.raises(ValidationError):
        mutate_saved_filter(facility, staff_user, "events", "copy", pk=saved.pk, revision=2, name="Kopie")


def test_copy_delete_and_stale_delete(facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Original",
        definition=make_definition("events", {"mine": "1"}, facility, staff_user),
    )
    copy = mutate_saved_filter(facility, staff_user, "events", "copy", pk=saved.pk, revision=1, name="Kopie")
    assert copy.pk != saved.pk
    assert decode_definition(copy) == decode_definition(saved)
    mutate_saved_filter(facility, staff_user, "events", "rename", pk=saved.pk, revision=1, name="Neu")
    with pytest.raises(SavedFilterConflictError):
        mutate_saved_filter(facility, staff_user, "events", "delete", pk=saved.pk, revision=1)
    mutate_saved_filter(facility, staff_user, "events", "delete", pk=saved.pk, revision=2)
    assert SavedListFilter.objects.filter(pk=copy.pk).exists()


def test_rotation_preserves_revision_and_timestamp(facility, staff_user):
    from cryptography.fernet import Fernet
    from django.test import override_settings

    from core.services.file_vault.rotation import _reencrypt_saved_list_filters
    from core.services.saved_list_filters import saved_filter_name

    old_key, new_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    with override_settings(ENCRYPTION_KEYS=old_key):
        saved = mutate_saved_filter(
            facility,
            staff_user,
            "events",
            "create",
            name="Persönlich",
            definition=make_definition("events", {"mine": "1"}, facility, staff_user),
        )
    original_time, original_cipher = saved.updated_at, saved.definition_encrypted
    with override_settings(ENCRYPTION_KEYS=new_key + "," + old_key):
        assert _reencrypt_saved_list_filters(True) == 1
        saved.refresh_from_db()
        assert saved.definition_encrypted == original_cipher
        assert _reencrypt_saved_list_filters(False) == 1
    with override_settings(ENCRYPTION_KEYS=new_key):
        saved.refresh_from_db()
        assert saved_filter_name(saved) == "Persönlich"
        assert decode_definition(saved)["params"] == {"mine": "1"}
    assert saved.updated_at == original_time
    assert saved.revision == 1


@pytest.mark.parametrize("route", ["detail", "load", "edit"])
@pytest.mark.parametrize("role", ["lead_user", "admin_user"])
def test_all_direct_routes_owner_only(client, request, facility, staff_user, route, role):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Privat",
        definition=make_definition("events", {}, facility, staff_user),
    )
    client.force_login(request.getfixturevalue(role))
    url = reverse("core:saved_filter_" + route, kwargs={"list_kind": "events", "pk": saved.pk})
    assert client.get(url).status_code == 404
    # Load is read-only: reject POST before looking up another account's filter.
    expected_status = 405 if route == "load" else 404
    assert client.post(url, {"operation": "delete", "revision": 1}).status_code == expected_status
    saved.refresh_from_db()
    assert saved.revision == 1


def test_post_requires_csrf(facility, staff_user):
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    client.force_login(staff_user)
    url = reverse("core:saved_filter_create", kwargs={"list_kind": "events"})
    assert client.post(url, {"operation": "create", "name": "Test"}).status_code == 403
    assert not SavedListFilter.objects.exists()


def test_selected_filter_guard_blocks_stale_query_before_execution(facility, staff_user, doc_type_contact):
    from django.test import RequestFactory

    from core.services.saved_list_filters import saved_filter_guard

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Typ",
        definition=make_definition("events", {"doc_type": str(doc_type_contact.pk)}, facility, staff_user),
    )
    doc_type_contact.is_active = False
    doc_type_contact.save()
    request = RequestFactory().get("/events/", {"saved": str(saved.pk), "doc_type": str(doc_type_contact.pk)})
    request.user, request.current_facility = staff_user, facility
    response = saved_filter_guard(request, "events")
    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})


def test_option_reordering_preserves_selection_meaning(facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Auswahl",
        field_type="multi_select",
        options_json=[{"slug": "a", "label": "A"}, {"slug": "b", "label": "B"}],
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    definition = make_definition(
        "events", {"doc_type": str(doc_type_contact.pk), "f.auswahl": ["a", "b"]}, facility, staff_user
    )
    field.options_json.reverse()
    field.save()
    state, valid = restore_definition(definition, "events", facility, staff_user)
    assert valid
    assert set(state["f.auswahl"]) == {"a", "b"}
    assert make_definition("events", state, facility, staff_user) == definition


def test_account_deletion_cascades_personal_definitions(facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Privat",
        definition=make_definition("events", {}, facility, staff_user),
    )
    pk = saved.pk
    staff_user.delete()
    assert not SavedListFilter.objects.filter(pk=pk).exists()


def test_deleting_definition_preserves_displayed_filter_conditions(client, facility, staff_user):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Meine",
        definition=make_definition("events", {"mine": "1"}, facility, staff_user),
    )
    client.force_login(staff_user)
    url = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    response = client.post(url + "?anonymous=yes", {"operation": "delete", "revision": 1})
    assert response.status_code == 302
    assert QueryDict(response.url.split("?", 1)[1]).dict() == {"anonymous": "yes"}


def test_management_carries_current_filters_and_uses_no_query_values_in_audit(client, facility, staff_user):
    from core.models import AuditLog

    client.force_login(staff_user)
    url = reverse("core:saved_filter_create", kwargs={"list_kind": "events"})
    response = client.post(url + "?anonymous=yes", {"operation": "create", "name": "Private Definition"})
    assert response.status_code == 302
    log = AuditLog.objects.filter(target_type="saved_list_filter").get()
    assert log.detail == {"list": "events", "operation": "create"}
    assert "Private Definition" not in str(log.detail)
    assert "anonymous" not in str(log.detail)


@pytest.mark.parametrize("change", [{"is_filterable": False}, {"is_encrypted": True}, {"is_active": False}])
def test_new_protection_flags_make_whole_definition_inert(facility, staff_user, doc_type_contact, change):
    field = FieldTemplate.objects.create(
        facility=facility, name="Bereich", field_type="select", options_json=[{"slug": "a", "label": "A"}]
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    definition = make_definition(
        "events", {"doc_type": str(doc_type_contact.pk), "f.bereich": ["a"]}, facility, staff_user
    )
    for key, value in change.items():
        setattr(field, key, value)
    field.save()
    state, valid = restore_definition(definition, "events", facility, staff_user)
    assert not valid
    assert "f.bereich" not in state


def test_adjustment_is_explicit_and_does_not_mutate_original(client, facility, staff_user, doc_type_contact):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Anpassen",
        definition=make_definition("events", {"doc_type": str(doc_type_contact.pk), "mine": "1"}, facility, staff_user),
    )
    original = decode_definition(saved)
    doc_type_contact.is_active = False
    doc_type_contact.save()
    client.force_login(staff_user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    response = client.post(detail, {"operation": "adjust"})
    assert response.status_code == 302
    query = QueryDict(response.url.split("?", 1)[1])
    assert query["adjust_saved"] == str(saved.pk)
    assert query["mine"] == "1"
    assert "doc_type" not in query
    saved.refresh_from_db()
    assert decode_definition(saved) == original
    edit = reverse("core:saved_filter_edit", kwargs={"list_kind": "events", "pk": saved.pk})
    response = client.post(edit + "?mine=1", {"name": "Anpassen", "revision": 1, "operation": "overwrite"})
    assert response.status_code == 302
    saved.refresh_from_db()
    assert decode_definition(saved)["params"] == {"mine": "1"}


def test_dirty_selection_and_revision_survive_list_navigation(facility, staff_user):
    from django.test import RequestFactory

    from core.services.saved_list_filters import preserve_saved_selection, saved_filter_context

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Meine",
        definition=make_definition("events", {"mine": "1"}, facility, staff_user),
    )
    request = RequestFactory().get("/events/", {"saved": str(saved.pk), "saved_revision": "1"})
    request.user, request.current_facility = staff_user, facility
    assert not saved_filter_context(request, "events", {"mine": "1"})["saved_filter_ui"]["dirty"]
    context = saved_filter_context(request, "events", {"anonymous": "yes"})["saved_filter_ui"]
    assert context["dirty"]
    assert "saved_revision=1" in context["edit_url"]
    assert context["reset_url"] == reverse("core:event_list") + "?no_default=1"
    assert preserve_saved_selection(request, {"anonymous": "yes"}) == {
        "anonymous": "yes",
        "saved": str(saved.pk),
        "saved_revision": "1",
    }


def test_concurrent_deletion_is_not_a_server_error(facility, staff_user, monkeypatch):
    from core.services import saved_list_filters

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Wird gelöscht",
        definition=make_definition("events", {}, facility, staff_user),
    )
    original_read = saved_list_filters.read_saved_filter

    def concurrent_delete(*args, **kwargs):
        item = original_read(*args, **kwargs)
        SavedListFilter.objects.filter(pk=item.pk).delete()
        return item

    monkeypatch.setattr(saved_list_filters, "read_saved_filter", concurrent_delete)
    with pytest.raises(Http404):
        mutate_saved_filter(facility, staff_user, "events", "rename", pk=saved.pk, revision=1, name="Zu spät")


def test_stale_htmx_request_navigates_to_adjustment_page(facility, staff_user, doc_type_contact):
    from django.test import RequestFactory

    from core.services.saved_list_filters import saved_filter_guard

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Typ",
        definition=make_definition("events", {"doc_type": str(doc_type_contact.pk)}, facility, staff_user),
    )
    doc_type_contact.is_active = False
    doc_type_contact.save()
    request = RequestFactory().get("/events/", {"saved": str(saved.pk)}, HTTP_HX_REQUEST="true")
    request.user, request.current_facility = staff_user, facility
    response = saved_filter_guard(request, "events")
    assert response.status_code == 200
    assert response["HX-Redirect"] == reverse(
        "core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk}
    )


def test_reused_field_slug_does_not_rebind_saved_uuid(facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(facility=facility, name="Original", slug="stable", field_type="boolean")
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    definition = make_definition(
        "events", {"doc_type": str(doc_type_contact.pk), "f.stable": "1"}, facility, staff_user
    )
    field.delete()
    replacement = FieldTemplate.objects.create(
        facility=facility, name="Replacement", slug="stable", field_type="boolean"
    )
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=replacement)
    state, valid = restore_definition(definition, "events", facility, staff_user)
    assert not valid
    assert "f.stable" not in state


def test_unreadable_reference_rejects_entire_definition(facility, staff_user, client_identified):
    definition = make_definition("events", {"client": str(client_identified.pk), "mine": "1"}, facility, staff_user)
    client_identified.is_active = False
    client_identified.save()
    state, valid = restore_definition(definition, "events", facility, staff_user)
    assert not valid
    assert state == {"mine": "1"}


@pytest.mark.parametrize(
    ("kind", "fixture", "metadata"),
    [
        ("clients", "doc_type_client_profile", {"stage": "qualified", "age": "18_26"}),
        ("cases", "doc_type_case_form", {"status": "open"}),
    ],
)
def test_person_and_case_roundtrip_keeps_own_and_related_conditions(
    request, client, facility, staff_user, doc_type_contact, kind, fixture, metadata
):
    own_type = request.getfixturevalue(fixture)
    number = FieldTemplate.objects.create(facility=facility, name="Wert", field_type="number")
    selection = FieldTemplate.objects.create(
        facility=facility,
        name="Auswahl",
        field_type="multi_select",
        options_json=[{"slug": "a", "label": "A"}, {"slug": "b", "label": "B"}],
    )
    DocumentTypeField.objects.create(document_type=own_type, field_template=number)
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=selection)
    params = {
        **metadata,
        "doc_type": str(own_type.pk),
        "f.wert.min": "2",
        "f.wert.max": "5",
        "f.wert": ["-"],
        "e.doc_type": str(doc_type_contact.pk),
        "e.f.auswahl": ["a", "b", "-"],
        "e.date_from": "2026-10-01",
        "e.date_to": "2026-10-31",
    }
    definition = make_definition(kind, params, facility, staff_user)
    restored, valid = restore_definition(definition, kind, facility, staff_user)
    assert valid
    assert make_definition(kind, restored, facility, staff_user) == definition
    assert set(restored["e.f.auswahl"]) == {"a", "b", "-"}
    assert restored["f.wert.min"] == "2"
    assert restored["f.wert.max"] == "5"
    assert restored["e.date_from"] == "2026-10-01"
    client.force_login(staff_user)
    from urllib.parse import urlencode

    url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}) + "?" + urlencode(params, doseq=True)
    assert client.get(url).status_code == 200
    response = client.post(url, {"operation": "create", "name": "Kombination"})
    assert response.status_code == 302
    saved = SavedListFilter.objects.get(owner=staff_user, list_kind=kind)
    response = client.get(reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": saved.pk}))
    loaded = QueryDict(response.url.split("?", 1)[1])
    assert set(loaded.getlist("e.f.auswahl")) == {"a", "b", "-"}
    assert loaded["saved"] == str(saved.pk)
    assert decode_definition(saved) == definition


@pytest.mark.parametrize(("key", "value"), [("stage", "unknown-stage"), ("age", "not-an-age")])
def test_unknown_person_metadata_is_not_a_valid_saved_condition(facility, staff_user, key, value):
    definition = {"version": 1, "params": {key: value}, "fields": []}
    assert restore_definition(definition, "clients", facility, staff_user) == ({}, False)


def test_person_ban_switch_roundtrip_uses_current_domain_configuration(facility, assistant_user):
    from core.models import DocumentType

    ban_type = DocumentType.objects.create(
        facility=facility, name="Hausverbot", system_type="ban", min_contact_stage="identified"
    )
    definition = make_definition("clients", {"active_bans": "1"}, facility, assistant_user)
    assert definition["params"] == {"active_bans": "1"}
    assert restore_definition(definition, "clients", facility, assistant_user)[1]
    ban_type.is_active = False
    ban_type.save()
    assert restore_definition(definition, "clients", facility, assistant_user) == ({}, False)


def test_assistants_cannot_save_or_load_case_definitions(client, facility, assistant_user):
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        make_definition("cases", {}, facility, assistant_user)
    client.force_login(assistant_user)
    assert client.get(reverse("core:saved_filter_manage", kwargs={"list_kind": "cases"})).status_code == 403


def test_listing_personal_names_never_reads_domain_records(client, facility, assistant_user):
    from unittest.mock import patch

    from core.models import DocumentType

    DocumentType.objects.create(facility=facility, name="Hausverbot", system_type="ban", min_contact_stage="identified")
    client.force_login(assistant_user)
    with patch(
        "core.services.entity_list_filters.active_ban_client_ids", side_effect=AssertionError("No result query")
    ):
        response = client.get(reverse("core:saved_filter_manage", kwargs={"list_kind": "clients"}))
    assert response.status_code == 200


def test_invalid_current_metadata_is_dirty_and_cannot_be_saved(facility, staff_user):
    from django.test import RequestFactory

    from core.services.saved_list_filters import saved_filter_context

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Personen",
        definition=make_definition("clients", {}, facility, staff_user),
    )
    request = RequestFactory().get("/clients/", {"saved": str(saved.pk)})
    request.user, request.current_facility = staff_user, facility
    assert saved_filter_context(request, "clients", {"age": "invalid"})["saved_filter_ui"]["dirty"]
    with pytest.raises(ValidationError):
        make_definition("clients", {"age": "invalid"}, facility, staff_user)


@pytest.mark.parametrize(
    ("preset", "start", "end"),
    [
        ("today", "2026-12-07", "2026-12-07"),
        ("this_week", "2026-12-07", "2026-12-13"),
        ("this_month", "2026-12-01", "2026-12-31"),
        ("last_month", "2026-11-01", "2026-11-30"),
    ],
)
def test_every_current_period_preset_stays_relative(facility, staff_user, preset, start, end):
    definition = make_definition("events", {"range": preset}, facility, staff_user)
    assert definition["params"] == {"range": preset}
    state, valid = restore_definition(definition, "events", facility, staff_user, today=date(2026, 12, 7))
    assert valid
    assert (state["date_from"], state["date_to"]) == (start, end)


def test_loading_a_relative_events_filter_keeps_the_url_relative(client, facility, staff_user):
    """Computed dates in the URL would pin a reloaded or bookmarked list to the day it was loaded."""
    definition = make_definition("events", {"range": "today"}, facility, staff_user)
    saved = mutate_saved_filter(facility, staff_user, "events", "create", name="Heute", definition=definition)
    client.force_login(staff_user)
    response = client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "events", "pk": saved.pk}))
    assert response.status_code == 302
    query = parse_qs(urlsplit(response["Location"]).query)
    assert query["range"] == ["today"]
    assert "date_from" not in query and "date_to" not in query


def test_events_list_links_to_saved_filter_pages_stay_relative(client, staff_user):
    client.force_login(staff_user)
    ui = client.get(reverse("core:event_list"), {"range": "today"}).context["saved_filter_ui"]
    for url in (ui["create_url"], ui["manage_url"]):
        query = parse_qs(urlsplit(url).query)
        assert query["range"] == ["today"]
        assert "date_from" not in query and "date_to" not in query


def test_saved_preview_uses_current_event_chips_without_losing_labels(client, staff_user):
    client.force_login(staff_user)
    response = client.get(
        reverse("core:saved_filter_create", kwargs={"list_kind": "events"}), {"range": "today", "mine": "1"}
    )
    assert response.status_code == 200
    assert len(response.context["preview"]) == 2
    assert all(chip["label"] and chip["label"] in response.content.decode() for chip in response.context["preview"])


def _shift_params(facility, *, day_window=True):
    shift = TimeFilter.objects.create(facility=facility, label="Frühdienst", start_time=time(8), end_time=time(16))
    params = {"date_from": "2026-06-22", "date_to": "2026-06-22", "time_filter": str(shift.pk)}
    return shift, {**params, "day_window": "1"} if day_window else params


@pytest.mark.parametrize("change", ["deleted", "deactivated"])
@pytest.mark.parametrize("definition_kind", ["filter", "view"])
@pytest.mark.parametrize("kind", ["events", "activities"])
def test_a_filter_is_not_saved_without_its_shift(client, facility, staff_user, kind, definition_kind, change):
    """The shift goes away while the form is open: the filter must not silently cover the whole day."""
    shift, params = _shift_params(facility)
    if definition_kind == "view":
        params["definition_kind"] = "view"
    client.force_login(staff_user)
    url = reverse("core:saved_filter_create", kwargs={"list_kind": kind}, query=params)
    assert client.get(url).context["valid"]
    if change == "deleted":
        shift.delete()
    else:
        TimeFilter.objects.update(is_active=False)

    opened = client.get(url)
    saved = client.post(url, {"operation": "create", "name": "Frühdienst"})

    assert not opened.context["valid"]
    assert saved.status_code == 400
    assert saved.context["form"].non_field_errors() == [
        "Nicht mehr verfügbare Bedingungen: Schicht. Es wurde nichts gespeichert."
    ]
    assert not SavedListFilter.objects.exists()


@pytest.mark.parametrize("kind", ["events", "activities"])
def test_a_saved_filter_keeps_its_conditions_when_the_new_shift_is_gone(client, facility, staff_user, kind):
    before = make_definition(kind, {"date_from": "2026-06-01"}, facility, staff_user)
    saved = mutate_saved_filter(facility, staff_user, kind, "create", name="Juni", definition=before)
    shift, params = _shift_params(facility)
    shift.delete()
    client.force_login(staff_user)
    url = reverse("core:saved_filter_edit", kwargs={"list_kind": kind, "pk": saved.pk}, query=params)

    response = client.post(url, {"operation": "overwrite", "name": "Juni", "revision": saved.revision})

    assert response.status_code == 400
    saved.refresh_from_db()
    assert (decode_definition(saved), saved.revision) == (before, 1)


def test_a_period_still_accepts_a_deactivated_shift(facility, staff_user):
    """The contacts list keeps filtering a free period by a shift that is no longer offered."""
    shift, params = _shift_params(facility, day_window=False)
    TimeFilter.objects.filter(pk=shift.pk).update(is_active=False)

    definition = make_definition("events", params, facility, staff_user)

    assert definition["params"] == params
    assert restore_definition(definition, "events", facility, staff_user) == (params, True)
