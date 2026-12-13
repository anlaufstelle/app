"""System lists follow the role of the account, not the facility it happens to be assigned to."""

import json
from urllib.parse import urlencode

import pytest
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse

from core.models import AuditLog, PersonalListColumns, SavedListFilter, User
from core.services.extended_list_tables import EXTENDED_LISTS
from core.services.file_vault.encryption import encrypt_field
from core.services.saved_list_filters import decode_definition, saved_filter_name
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db

SYSTEM_LISTS = {
    "system_audit": "system_audit_list",
    "system_holds": "system_legal_hold_list",
    "system_lockouts": "system_lockout_list",
    "system_organization": "system_organization",
    "system_retention": "system_retention",
}


@pytest.fixture
def super_admin_with_facility(super_admin_user, facility):
    User.objects.filter(pk=super_admin_user.pk).update(facility=facility)
    super_admin_user.refresh_from_db()
    assert super_admin_user.facility_id == facility.pk
    return super_admin_user


@pytest.fixture(params=["without_facility", "with_facility"])
def system_account(request, facility):
    return request.getfixturevalue(
        "super_admin_with_facility" if request.param == "with_facility" else "super_admin_user"
    )


def test_every_system_list_is_covered():
    assert {kind for kind, spec in EXTENDED_LISTS.items() if spec.is_system} == set(SYSTEM_LISTS)
    assert {EXTENDED_LISTS[kind].route for kind in SYSTEM_LISTS} == set(SYSTEM_LISTS.values())


@pytest.mark.parametrize("route", sorted(SYSTEM_LISTS.values()))
@pytest.mark.parametrize("query", ["", "?page=1"])
def test_system_list_is_delivered_to_a_system_account_with_or_without_facility(client, system_account, route, query):
    client.force_login(system_account)
    response = client.get(reverse(f"core:{route}") + query)
    assert response.status_code == 200
    assert 'id="standard-table"' in response.content.decode()
    assert response.context["saved_filter_ui"]


def test_lockout_list_is_delivered_to_a_system_account_with_a_facility(client, super_admin_with_facility):
    client.force_login(super_admin_with_facility)
    assert client.get("/system/lockouts/").status_code == 200


def test_column_editor_of_a_system_list_stores_without_a_facility(client, system_account):
    client.force_login(system_account)
    route = reverse("core:list_columns", kwargs={"list_kind": "system_audit"})
    assert client.get(route).status_code == 200
    response = client.post(
        route,
        {"operation": "save", "columns": ["own:base:timestamp"], "revision": 0, "layout_present": "1"},
    )
    assert response.status_code == 302
    stored = PersonalListColumns.objects.filter(owner=system_account, list_kind="system_audit")
    assert [row.facility_id for row in stored] == [None]
    list_response = client.get(reverse("core:system_audit_list"))
    assert [column["key"] for column in list_response.context["list_columns"]["columns"]] == ["own:base:timestamp"]


@pytest.mark.usefixtures("_encryption_key")
def test_filter_management_of_a_system_list_stores_without_a_facility(client, system_account):
    client.force_login(system_account)
    kwargs = {"list_kind": "system_audit"}
    assert client.get(reverse("core:saved_filter_manage", kwargs=kwargs)).status_code == 200
    create = reverse("core:saved_filter_create", kwargs=kwargs)
    response = client.post(f"{create}?critical=compliance", {"operation": "create", "name": "Compliance"})
    assert response.status_code == 302
    stored = SavedListFilter.objects.filter(owner=system_account, list_kind="system_audit")
    assert [(row.facility_id, saved_filter_name(row)) for row in stored] == [(None, "Compliance")]
    manage = client.get(reverse("core:saved_filter_manage", kwargs=kwargs))
    assert manage.status_code == 200
    assert "Compliance" in manage.content.decode()


@pytest.mark.parametrize("route", sorted(SYSTEM_LISTS.values()))
def test_facility_admin_is_still_refused_the_system_lists(client, admin_user, route):
    client.force_login(admin_user)
    assert client.get(reverse(f"core:{route}")).status_code == 403


def test_facility_admin_is_still_refused_the_system_list_settings(client, admin_user):
    client.force_login(admin_user)
    kwargs = {"list_kind": "system_audit"}
    assert client.get(reverse("core:list_columns", kwargs=kwargs)).status_code == 403
    assert client.get(reverse("core:saved_filter_manage", kwargs=kwargs)).status_code == 403
    assert not PersonalListColumns.objects.filter(list_kind="system_audit").exists()


def test_system_list_service_stays_strict_about_a_facility(super_admin_with_facility, admin_user, facility):
    spec = EXTENDED_LISTS["system_audit"]
    with pytest.raises(Http404):
        spec.check_access(facility, super_admin_with_facility)
    with pytest.raises(PermissionDenied):
        spec.check_access(None, admin_user)
    spec.check_access(None, super_admin_with_facility)


def test_facility_list_stays_with_the_facility_of_the_account(client, super_admin_with_facility, admin_user, facility):
    client.force_login(super_admin_with_facility)
    assert client.get(reverse("core:audit_log")).status_code == 403
    assert client.get(reverse("core:list_columns", kwargs={"list_kind": "audit"})).status_code == 403
    client.force_login(admin_user)
    route = reverse("core:list_columns", kwargs={"list_kind": "audit"})
    response = client.post(
        route,
        {"operation": "save", "columns": ["own:base:timestamp"], "revision": 0, "layout_present": "1"},
    )
    assert response.status_code == 302
    stored = PersonalListColumns.objects.filter(owner=admin_user, list_kind="audit")
    assert [row.facility_id for row in stored] == [facility.pk]


@pytest.mark.parametrize(
    ("kind", "expected_none"),
    [(kind, True) for kind in SYSTEM_LISTS] + [("audit", False), ("attachments", False), ("clients", False)],
)
def test_list_facility_helper_is_none_only_for_system_lists(super_admin_with_facility, facility, kind, expected_none):
    from core.services.extended_list_tables import list_facility

    request = RequestFactory().get("/")
    request.user = super_admin_with_facility
    request.current_facility = facility
    assert list_facility(request, kind) is (None if expected_none else facility)


def _settings_change_entries(user):
    return AuditLog.objects.filter(action=AuditLog.Action.SETTINGS_CHANGE, user=user)


def test_column_audit_entry_of_a_system_list_carries_no_facility(
    client, super_admin_with_facility, admin_user, facility
):
    client.force_login(super_admin_with_facility)
    response = client.post(
        reverse("core:list_columns", kwargs={"list_kind": "system_audit"}),
        {"operation": "save", "columns": ["own:base:timestamp"], "revision": 0, "layout_present": "1"},
    )
    assert response.status_code == 302
    entries = list(_settings_change_entries(super_admin_with_facility))
    assert [(entry.facility_id, entry.detail["list"]) for entry in entries] == [(None, "system_audit")]
    client.force_login(admin_user)
    visible = client.get(reverse("core:audit_log") + "?page=1").context["page_obj"]
    assert entries[0].pk not in {entry.pk for entry in visible}


@pytest.mark.usefixtures("_encryption_key")
def test_filter_audit_entry_of_a_system_list_carries_no_facility(
    client, super_admin_with_facility, admin_user, facility
):
    client.force_login(super_admin_with_facility)
    create = reverse("core:saved_filter_create", kwargs={"list_kind": "system_audit"})
    assert client.post(f"{create}?critical=compliance", {"operation": "create", "name": "C"}).status_code == 302
    entries = list(_settings_change_entries(super_admin_with_facility))
    assert [(entry.facility_id, entry.detail["list"]) for entry in entries] == [(None, "system_audit")]
    client.force_login(admin_user)
    visible = client.get(reverse("core:audit_log") + "?page=1").context["page_obj"]
    assert entries[0].pk not in {entry.pk for entry in visible}


@pytest.mark.usefixtures("_encryption_key")
def test_audit_entries_of_a_facility_list_keep_the_facility(client, admin_user, facility):
    client.force_login(admin_user)
    response = client.post(
        reverse("core:list_columns", kwargs={"list_kind": "audit"}),
        {"operation": "save", "columns": ["own:base:timestamp"], "revision": 0, "layout_present": "1"},
    )
    assert response.status_code == 302
    create = reverse("core:saved_filter_create", kwargs={"list_kind": "audit"})
    assert client.post(create, {"operation": "create", "name": "F"}).status_code == 302
    entries = list(_settings_change_entries(admin_user))
    assert {entry.detail["list"] for entry in entries} == {"audit"}
    assert len(entries) == 2
    assert {entry.facility_id for entry in entries} == {facility.pk}


def _audit_rows_in_two_facilities_and_none(facility, second_facility, user):
    rows = {}
    for name, owner in (("first", facility), ("second", second_facility), ("none", None)):
        marker = f"rows-{name}"
        AuditLog.objects.create(facility=owner, user=user, action=AuditLog.Action.LOGIN, target_id=marker)
        rows[name] = marker
    return rows


def _marked(page, rows):
    # The login of the test client writes entries of its own; only the rows created here count.
    return {entry.target_id for entry in page if entry.target_id in rows.values()}


@pytest.mark.django_db(transaction=True)
def test_system_account_with_a_facility_sees_the_rows_of_every_facility(
    client,
    rls_test_role,  # noqa: F811
    facility,
    second_facility,
    admin_user,
    super_admin_with_facility,  # noqa: F811
):
    rows = _audit_rows_in_two_facilities_and_none(facility, second_facility, admin_user)
    client.force_login(super_admin_with_facility)
    with as_rls_role(rls_test_role):
        audit = client.get(reverse("core:system_audit_list") + "?action=login")
        organization = client.get(reverse("core:system_organization") + "?page=1")
    assert audit.status_code == 200
    assert _marked(audit.context["page_obj"], rows) == set(rows.values())
    assert organization.status_code == 200
    assert {facility.pk, second_facility.pk} <= {item.pk for item in organization.context["facilities"]}


@pytest.mark.django_db(transaction=True)
def test_facility_admin_sees_only_the_rows_of_the_own_facility(
    client,
    rls_test_role,  # noqa: F811
    facility,
    second_facility,
    admin_user,  # noqa: F811
):
    rows = _audit_rows_in_two_facilities_and_none(facility, second_facility, admin_user)
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        response = client.get(reverse("core:audit_log") + "?action=login")
    assert response.status_code == 200
    assert _marked(response.context["page_obj"], rows) == {rows["first"]}


def _list_url(route, **query):
    return reverse(f"core:{route}") + ("?" + urlencode(query) if query else "")


@pytest.mark.parametrize("route", sorted(SYSTEM_LISTS.values()))
def test_system_list_is_sorted_for_a_system_account_with_a_facility(client, super_admin_with_facility, route):
    client.force_login(super_admin_with_facility)
    columns = client.get(_list_url(route, page=1)).context["list_columns"]["columns"]
    key = next(column["key"] for column in columns if column.get("sortable"))
    for sort in (key, f"-{key}"):
        response = client.get(_list_url(route, sort=sort))
        assert response.status_code == 200
        assert response.wsgi_request.list_sort == sort


@pytest.mark.usefixtures("_encryption_key")
def test_saved_filter_of_a_system_list_is_loaded_for_a_system_account_with_a_facility(
    client, super_admin_with_facility
):
    client.force_login(super_admin_with_facility)
    kwargs = {"list_kind": "system_audit"}
    create = reverse("core:saved_filter_create", kwargs=kwargs)
    assert client.post(f"{create}?critical=compliance", {"operation": "create", "name": "C"}).status_code == 302
    saved = SavedListFilter.objects.get(owner=super_admin_with_facility, list_kind="system_audit")
    load = client.get(reverse("core:saved_filter_load", kwargs={**kwargs, "pk": saved.pk}))
    assert load.status_code == 302
    response = client.get(load["Location"])
    assert response.status_code == 200
    assert response.wsgi_request.GET.get("saved") == str(saved.pk)
    assert 'id="standard-table"' in response.content.decode()


@pytest.fixture
def saved_view(client, super_admin_with_facility, _encryption_key):
    client.force_login(super_admin_with_facility)
    create = reverse("core:saved_filter_create", kwargs={"list_kind": "system_audit"})
    response = client.post(f"{create}?definition_kind=view&critical=compliance", {"operation": "create", "name": "V"})
    assert response.status_code == 302
    saved = SavedListFilter.objects.get(owner=super_admin_with_facility, list_kind="system_audit", is_view=True)
    assert saved.facility_id is None
    return saved


def test_saved_view_of_a_system_list_is_adjusted_for_a_system_account_with_a_facility(client, saved_view):
    selection = {"saved": saved_view.pk, "saved_revision": saved_view.revision}
    adjusting = {"adjust_saved": saved_view.pk, "saved_revision": saved_view.revision}
    assert client.get(_list_url("system_audit_list", **adjusting)).status_code == 200
    editor = reverse("core:list_columns", kwargs={"list_kind": "system_audit"})
    assert client.get(editor + "?" + urlencode(adjusting)).status_code == 200
    response = client.post(
        editor + "?" + urlencode(selection),
        {
            "operation": "save",
            "columns": ["own:base:timestamp"],
            "revision": saved_view.revision,
            "layout_present": "1",
        },
    )
    assert response.status_code == 302
    draft = client.session["list_view_columns"]["system_audit"]
    assert draft["columns"] == ["own:base:timestamp"]
    assert draft["identity"] == ["None", str(saved_view.pk), str(saved_view.revision)]
    adjusted = client.get(_list_url("system_audit_list", **selection))
    assert adjusted.status_code == 200
    assert [column["key"] for column in adjusted.context["list_columns"]["columns"]] == ["own:base:timestamp"]
    assert not PersonalListColumns.objects.filter(list_kind="system_audit").exists()


@pytest.mark.usefixtures("_encryption_key")
def test_pinned_filter_is_offered_in_the_column_editor_of_a_system_list(client, super_admin_with_facility):
    client.force_login(super_admin_with_facility)
    kwargs = {"list_kind": "system_audit"}
    create = reverse("core:saved_filter_create", kwargs=kwargs)
    assert client.post(f"{create}?critical=compliance", {"operation": "create", "name": "C"}).status_code == 302
    saved = SavedListFilter.objects.get(owner=super_admin_with_facility, list_kind="system_audit")
    response = client.get(reverse("core:list_columns", kwargs=kwargs))
    assert response.status_code == 200
    assert [value for value, _label in response.context["form"].fields["pinned_filters"].choices] == [str(saved.pk)]


def test_outdated_saved_view_of_a_system_list_is_repaired_for_a_system_account_with_a_facility(client, saved_view):
    definition = decode_definition(saved_view)
    definition["columns"] = ["own:base:timestamp", "own:base:retired"]
    saved_view.definition_encrypted = encrypt_field(json.dumps(definition, sort_keys=True))
    saved_view.save()
    query = {"saved": saved_view.pk, "saved_revision": saved_view.revision}
    refused = client.get(_list_url("system_audit_list", **query))
    assert refused.status_code == 302
    assert refused["Location"].startswith(
        reverse("core:saved_filter_detail", kwargs={"list_kind": "system_audit", "pk": saved_view.pk})
    )
    repaired = client.get(
        _list_url("system_audit_list", adjust_saved=saved_view.pk, saved_revision=saved_view.revision)
    )
    assert repaired.status_code == 200
    assert [column["key"] for column in repaired.context["list_columns"]["columns"]] == ["own:base:timestamp"]


@pytest.mark.usefixtures("_encryption_key")
def test_filter_of_a_system_list_is_deleted_for_a_system_account_with_a_facility(client, super_admin_with_facility):
    client.force_login(super_admin_with_facility)
    kwargs = {"list_kind": "system_audit"}
    create = reverse("core:saved_filter_create", kwargs=kwargs)
    assert client.post(f"{create}?critical=compliance", {"operation": "create", "name": "C"}).status_code == 302
    saved = SavedListFilter.objects.get(owner=super_admin_with_facility, list_kind="system_audit")
    detail = reverse("core:saved_filter_detail", kwargs={**kwargs, "pk": saved.pk})
    response = client.post(
        f"{detail}?critical=compliance&sort=-own:base:timestamp", {"operation": "delete", "revision": 1}
    )
    assert response.status_code == 302
    assert not SavedListFilter.objects.filter(pk=saved.pk).exists()
    assert "critical=compliance" in response["Location"]
    assert "sort=-own%3Abase%3Atimestamp" in response["Location"]
