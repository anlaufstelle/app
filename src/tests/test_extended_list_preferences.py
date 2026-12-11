"""Fixed-schema table preferences retain the same personal and role boundaries as rich lists."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from core.models import Client, DocumentType, DocumentTypeField, Event, FieldTemplate, PersonalListColumns
from core.services.extended_list_tables import EXTENDED_LISTS
from core.services.list_columns import column_configuration, default_column_keys, save_columns
from core.services.saved_list_filters import (
    make_definition,
    make_view_definition,
    mutate_saved_filter,
    read_saved_filter,
    restore_definition,
    restore_saved_definition,
    saved_filter_guard,
)

pytestmark = pytest.mark.django_db


def request_for(user, params=None):
    request = RequestFactory().get("/", params)
    request.user = user
    request.current_facility = user.facility
    return request


def test_creator_only_preference_extends_to_the_whole_table(admin_user):
    PersonalListColumns.objects.create(
        owner=admin_user,
        facility=admin_user.facility,
        list_kind="attachments",
        columns=["own:base:created_by"],
    )
    config = column_configuration(request_for(admin_user), "attachments", editor=True)
    assert [column["key"] for column in config["columns"]] == [
        *default_column_keys("attachments"),
        "own:base:created_by",
    ]
    assert config["layout"]["linked_columns"] == ["own:base:id"]


def test_reloads_personal_columns_order_and_layout(admin_user, facility):
    key = "own:base:name"
    save_columns(
        facility,
        admin_user,
        "doctype",
        [key, "own:base:is_active"],
        preference_id=None,
        revision=0,
        layout={"linked_columns": [key], "quick_filters": ["is_active"]},
    )
    config = column_configuration(request_for(admin_user), "doctype")
    assert [column["key"] for column in config["columns"]] == [key, "own:base:is_active"]
    assert config["layout"] == {"linked_columns": [key], "quick_filters": ["is_active"], "pinned_filters": []}


def test_rejects_invalid_or_unsupported_saved_conditions(admin_user, facility):
    with pytest.raises(ValidationError):
        make_definition("doctype", {"is_active": "unknown"}, facility, admin_user)
    with pytest.raises(ValidationError):
        make_definition("attachments", {"event": "unvalidated"}, facility, admin_user)


def test_attachment_presets_preserve_visible_context_and_reject_forbidden_filters(
    facility, lead_user, assistant_user, client_identified, case_open, sample_event, foreign_client
):
    params = {
        "client": str(client_identified.pk),
        "case": str(case_open.pk),
        "event": str(sample_event.pk),
        "removed": "1",
    }
    definition = make_definition("attachments", params, facility, lead_user)
    assert restore_definition(definition, "attachments", facility, lead_user) == (params, True)
    assert restore_definition(definition, "attachments", facility, assistant_user) == (
        {"client": params["client"], "event": params["event"]},
        False,
    )
    with pytest.raises(ValidationError):
        make_definition("attachments", {"client": str(foreign_client.pk)}, facility, lead_user)


def test_attachment_type_preset_never_carries_a_case_type_for_the_assistant(facility, lead_user, assistant_user):
    file_field = FieldTemplate.objects.create(
        facility=facility, name="Preset-Datei", field_type=FieldTemplate.FieldType.FILE
    )
    case_type = DocumentType.objects.create(
        facility=facility, name="Preset-Falltyp", entity_type=DocumentType.EntityType.CASE
    )
    DocumentTypeField.objects.create(document_type=case_type, field_template=file_field, sort_order=0)
    params = {"document_type": str(case_type.pk)}
    assert restore_definition(
        make_definition("attachments", params, facility, lead_user), "attachments", facility, lead_user
    ) == (
        params,
        True,
    )
    with pytest.raises(ValidationError):
        make_definition("attachments", params, facility, assistant_user)


@pytest.mark.parametrize(
    "scenario",
    ["trashed_person", "anonymized_person", "case_of_trashed_person", "staff_without_cases", "foreign_event"],
)
def test_attachment_context_preset_rejects_records_outside_the_readable_scope(
    request, facility, staff_user, settings_obj, client_identified, case_open, sample_event, scenario
):
    params = {
        "trashed_person": {"client": str(client_identified.pk)},
        "anonymized_person": {"client": str(client_identified.pk)},
        "case_of_trashed_person": {"case": str(case_open.pk)},
        "staff_without_cases": {"case": str(case_open.pk)},
        "foreign_event": {"event": str(sample_event.pk)},
    }[scenario]
    # Positive control: the same preset is accepted while the record is readable.
    make_definition("attachments", params, facility, staff_user)
    if scenario in ("trashed_person", "case_of_trashed_person"):
        Client.objects.filter(pk=client_identified.pk).update(is_deleted=True, deleted_at=timezone.now())
    elif scenario == "anonymized_person":
        Client.objects.filter(pk=client_identified.pk).update(is_active=False, anonymized_at=timezone.now())
    elif scenario == "staff_without_cases":
        settings_obj.feature_cases = False
        settings_obj.save(update_fields=["feature_cases"])
    else:
        foreign_staff = request.getfixturevalue("foreign_staff")
        foreign = Event.objects.create(
            facility=foreign_staff.facility,
            document_type=request.getfixturevalue("foreign_doc_type"),
            created_by=foreign_staff,
            occurred_at=timezone.now(),
        )
        params = {"event": str(foreign.pk)}
    user = type(staff_user).objects.select_related("facility__settings").get(pk=staff_user.pk)
    with pytest.raises(ValidationError):
        make_definition("attachments", params, facility, user)


@pytest.mark.usefixtures("_encryption_key")
def test_system_default_view_is_restricted_to_system_account(super_admin_user, admin_user):
    kind = "system_audit"
    column = "own:base:timestamp"
    params = {"sort": f"-{column}", "critical": "compliance"}
    definition = make_view_definition(kind, params, None, super_admin_user, [column])
    view = mutate_saved_filter(None, super_admin_user, kind, "create", name="Compliance", definition=definition)
    mutate_saved_filter(None, super_admin_user, kind, "set_default", pk=view.pk, revision=view.revision)
    assert restore_saved_definition(view, kind, None, super_admin_user) == ({"critical": "compliance"}, True)
    response = saved_filter_guard(request_for(super_admin_user), kind, load_default=True)
    assert response.url == reverse("core:saved_filter_load", kwargs={"list_kind": kind, "pk": view.pk})
    with pytest.raises(PermissionDenied):
        read_saved_filter(None, admin_user, kind, view.pk)
    with pytest.raises(Http404):
        read_saved_filter(admin_user.facility, super_admin_user, kind, view.pk)


def test_system_and_facility_configuration_routing(client, admin_user, super_admin_user):
    route = reverse("core:list_columns", kwargs={"list_kind": "system_audit"})
    client.force_login(admin_user)
    assert client.get(route).status_code == 403
    client.force_login(super_admin_user)
    assert client.get(route).status_code == 200
    response = client.post(
        route,
        {"operation": "save", "columns": ["own:base:timestamp"], "revision": 0, "layout_present": "1"},
    )
    assert response.status_code == 302
    assert PersonalListColumns.objects.filter(owner=super_admin_user, facility=None, list_kind="system_audit").exists()

    route = reverse("core:saved_filter_manage", kwargs={"list_kind": "system_audit"})
    assert client.get(route).status_code == 200


def test_unconfigured_list_keeps_its_order_and_opens_the_record_from_the_id(admin_user):
    config = column_configuration(request_for(admin_user), "doctype")

    assert not config["customized"]
    assert [column["key"] for column in config["columns"]][:3] == ["own:base:id", "own:base:name", "own:base:slug"]
    assert config["layout"] == {"quick_filters": [], "linked_columns": ["own:base:id"], "pinned_filters": []}


@pytest.mark.parametrize("kind", ["system_audit", "system_holds"])
def test_system_facility_choices_require_the_system_role(kind, facility, admin_user, super_admin_user):
    facility_filter = EXTENDED_LISTS[kind].filters["facility"]

    with pytest.raises(PermissionDenied):
        facility_filter.options(facility, admin_user)
    assert (facility.pk, facility.name) in facility_filter.options(None, super_admin_user)


def test_pinned_toolbar_filters_belong_to_the_account_that_chose_them(client, facility, staff_user, lead_user):
    definition = make_definition("activities", {"object_type": "client"}, facility, staff_user)
    saved = mutate_saved_filter(facility, staff_user, "activities", "create", name="Personen", definition=definition)
    editor = reverse("core:list_columns", kwargs={"list_kind": "activities"})
    data = {"operation": "save", "columns": ["own:base:verb"], "revision": 0, "layout_present": "1"}

    client.force_login(staff_user)
    assert client.post(editor, {**data, "pinned_filters": [str(saved.pk)]}).status_code == 302
    pins = client.get(reverse("core:activity_list")).context["saved_filter_ui"]["pins"]
    assert [pin["name"] for pin in pins] == ["Personen"]

    client.force_login(lead_user)
    assert client.get(reverse("core:activity_list")).context["saved_filter_ui"]["pins"] == []
    # Nor can another account pin a filter it does not own.
    refused = client.post(editor, {**data, "pinned_filters": [str(saved.pk)]})
    assert refused.status_code == 400
    assert not PersonalListColumns.objects.filter(owner=lead_user).exists()


def test_list_without_layout_choices_still_shows_its_chosen_columns(client, admin_user):
    """The trash lists offer no filters; their editor marks the layout all the same."""
    client.force_login(admin_user)
    route = reverse("core:list_columns", kwargs={"list_kind": "clients_trash"})
    assert 'name="layout_present"' in client.get(route).content.decode()
    data = {"operation": "save", "columns": ["own:base:deleted_at"], "revision": 0, "layout_present": "1"}

    assert client.post(route, data).status_code == 302

    columns = column_configuration(request_for(admin_user), "clients_trash")["columns"]
    assert [column["key"] for column in columns] == ["own:base:deleted_at"]
    preference = PersonalListColumns.objects.get(owner=admin_user, list_kind="clients_trash")
    empty = {**data, "columns": [], "revision": preference.revision, "preference_id": preference.pk}
    assert "Wählen Sie mindestens eine Spalte." in client.post(route, empty).content.decode()
