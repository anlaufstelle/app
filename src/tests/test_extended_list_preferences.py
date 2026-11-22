"""Fixed-schema table preferences retain the same personal and role boundaries as rich lists."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse

from core.models import PersonalListColumns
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
