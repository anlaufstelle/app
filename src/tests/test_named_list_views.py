"""Complete personal views preserve columns, filters and sort without changing fallback."""

from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.test import RequestFactory
from django.urls import reverse

from core.models import DocumentTypeField, FieldTemplate, PersonalListColumns
from core.services.list_columns import column_configuration
from core.services.saved_list_filters import (
    decode_definition,
    make_view_definition,
    mutate_saved_filter,
    restore_definition,
    saved_filter_guard,
)

pytestmark = pytest.mark.django_db


def test_complete_view_roundtrip_preserves_fallback(client, facility, staff_user):
    fallback = PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="clients", columns=["own:base:age"]
    )
    definition = make_view_definition(
        "clients",
        {"stage": "identified", "sort": "-own:base:pseudonym"},
        facility,
        staff_user,
        ["own:base:pseudonym", "own:base:stage"],
    )
    saved = mutate_saved_filter(facility, staff_user, "clients", "create", name="Meine Ansicht", definition=definition)
    assert saved.is_view
    assert decode_definition(saved) == definition
    assert restore_definition(definition, "clients", facility, staff_user) == ({"stage": "identified"}, True)
    client.force_login(staff_user)
    load_url = reverse("core:saved_filter_load", kwargs={"list_kind": "clients", "pk": saved.pk})
    with patch(
        "core.views.saved_list_filters.saved_filter_preview", side_effect=AssertionError("load built a preview")
    ):
        response = client.get(load_url)
    assert "sort=-own%3Abase%3Apseudonym" in response.url
    request = RequestFactory().get(response.url)
    request.current_facility, request.user, request.session = facility, staff_user, client.session
    assert [c["key"] for c in column_configuration(request, "clients")["columns"]] == [
        "own:base:id",
        *definition["columns"],
    ]
    fallback.refresh_from_db()
    assert fallback.columns == ["own:base:age"]


def test_stale_column_identity_blocks_whole_query(client, facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(facility=facility, name="Bereich", field_type="number")
    assignment = DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    key = "own:field:" + str(field.pk)
    definition = make_view_definition("events", {"mine": "1"}, facility, staff_user, [key])
    saved = mutate_saved_filter(facility, staff_user, "events", "create", name="Ansicht", definition=definition)
    assignment.delete()
    assert not restore_definition(definition, "events", facility, staff_user)[1]
    request = RequestFactory().get("/events/", {"saved": str(saved.pk)})
    request.current_facility, request.user = facility, staff_user
    assert saved_filter_guard(request, "events").status_code == 302
    client.force_login(staff_user)
    view_kwargs = {"list_kind": "events", "pk": saved.pk}
    response = client.get(reverse("core:saved_filter_load", kwargs=view_kwargs))
    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs=view_kwargs)
    with pytest.raises(ValidationError):
        mutate_saved_filter(facility, staff_user, "events", "copy", pk=saved.pk, revision=1, name="Kopie")


def test_field_template_view_requires_admin(facility, staff_user, admin_user):
    with pytest.raises(Exception) as caught:
        make_view_definition("field_templates", {}, facility, staff_user, ["own:base:name"])
    assert caught.type.__name__ == "PermissionDenied"
    definition = make_view_definition(
        "field_templates", {"field_type": "number", "is_active": "true"}, facility, admin_user, ["own:base:name"]
    )
    assert restore_definition(definition, "field_templates", facility, admin_user)[1]


def test_filter_only_overwrite_cannot_convert_to_view(facility, staff_user):
    from core.services.saved_list_filters import make_definition

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Filter",
        definition=make_definition("clients", {}, facility, staff_user),
    )
    definition = make_view_definition("clients", {}, facility, staff_user, ["own:base:pseudonym"])
    with pytest.raises(ValidationError):
        mutate_saved_filter(
            facility, staff_user, "clients", "overwrite", pk=saved.pk, revision=1, name="Filter", definition=definition
        )


def test_column_editor_drafts_view_without_touching_fallback(client, facility, staff_user):
    from urllib.parse import urlencode

    fallback = PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="clients", columns=["own:base:age"]
    )
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Ansicht",
        definition=make_view_definition("clients", {}, facility, staff_user, ["own:base:pseudonym"]),
    )
    client.force_login(staff_user)
    params = {"saved": str(saved.pk), "saved_revision": "1"}
    back = reverse("core:client_list") + "?" + urlencode(params)
    editor = reverse("core:list_columns", kwargs={"list_kind": "clients"}) + "?" + urlencode({**params, "back": back})
    response = client.post(
        editor,
        {
            "columns": ["own:base:stage", "own:base:pseudonym"],
            "revision": 1,
            "preference_id": fallback.pk,
            "operation": "save",
        },
    )
    assert response.status_code == 302 and response.url == back
    fallback.refresh_from_db()
    assert fallback.columns == ["own:base:age"]
    assert decode_definition(saved)["columns"] == ["own:base:pseudonym"]
    draft = client.session["list_view_columns"]["clients"]
    assert set(draft) == {"identity", "columns", "schema"}
    assert len(draft["schema"]) == 64
    response = client.get(back)
    assert response.context["saved_filter_ui"]["dirty"]
    assert draft["columns"] == ["own:base:stage", "own:base:pseudonym"]
    output = response.context["list_columns"]
    assert [col["key"] for col in output["columns"]] == ["own:base:id", "own:base:stage", "own:base:pseudonym"]
    client.get(reverse("core:saved_filter_load", kwargs={"list_kind": "clients", "pk": saved.pk}))
    assert "clients" not in client.session["list_view_columns"]


def test_named_view_create_uses_columns_and_sort_not_legacy_format(client, facility, staff_user):
    client.force_login(staff_user)
    create = reverse("core:saved_filter_create", kwargs={"list_kind": "clients"})
    response = client.post(
        create + "?definition_kind=view&sort=-own%3Abase%3Apseudonym", {"name": "Ansicht", "operation": "create"}
    )
    assert response.status_code == 302
    from core.models import SavedListFilter

    saved = SavedListFilter.objects.get(owner=staff_user)
    assert saved.is_view and decode_definition(saved)["sort"] == "-own:base:pseudonym"
    assert decode_definition(saved)["columns"]


@pytest.mark.parametrize("linked", [[], ["own:base:pseudonym"]])
def test_named_view_persists_explicit_links_without_changing_personal_default(client, facility, staff_user, linked):
    from urllib.parse import urlencode

    columns = ["own:base:id", "own:base:pseudonym"]
    definition = make_view_definition("clients", {}, facility, staff_user, columns)
    saved = mutate_saved_filter(facility, staff_user, "clients", "create", name="Meine Ansicht", definition=definition)
    client.force_login(staff_user)
    args = {"list_kind": "clients", "pk": saved.pk}
    query = urlencode({"saved": saved.pk, "saved_revision": 1})
    path = reverse("core:client_list")
    editor = reverse("core:list_columns", kwargs={"list_kind": "clients"}) + "?" + query
    assert (
        client.post(
            editor,
            {
                "operation": "save",
                "revision": 1,
                "columns": columns,
                "linked_columns_present": "1",
                "linked_columns": linked,
            },
        ).status_code
        == 302
    )
    assert decode_definition(saved) == definition
    assert client.get(path + "?" + query).context["saved_filter_ui"]["dirty"]
    edit = reverse("core:saved_filter_edit", kwargs=args) + "?" + query
    assert client.post(edit, {"operation": "overwrite", "revision": 1, "name": "Meine Ansicht"}).status_code == 302
    saved.refresh_from_db()
    assert decode_definition(saved)["layout"] == {"linked_columns": linked}
    loaded = client.get(reverse("core:saved_filter_load", kwargs=args), follow=True)
    assert not loaded.context["saved_filter_ui"]["dirty"]
    assert not PersonalListColumns.objects.filter(owner=staff_user).exists()


def test_stale_view_repair_removes_changed_fields_only(client, facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(facility=facility, name="Bereich", field_type="number")
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    key = "own:field:" + str(field.pk)
    definition = make_view_definition(
        "events", {"mine": "1", "sort": "-own:base:occurred_at"}, facility, staff_user, [key, "own:base:occurred_at"]
    )
    saved = mutate_saved_filter(facility, staff_user, "events", "create", name="Ansicht", definition=definition)
    FieldTemplate.objects.filter(pk=field.pk).update(field_type="text")
    client.force_login(staff_user)
    detail = reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    response = client.get(detail)
    assert not response.context["valid"]
    assert "Bereich" not in response.content.decode()
    response = client.post(detail, {"operation": "adjust"})
    assert response.status_code == 302
    from urllib.parse import parse_qs, urlsplit

    assert parse_qs(urlsplit(response.url).query)["sort"] == ["-own:base:occurred_at"]
    request = RequestFactory().get(response.url)
    request.current_facility, request.user, request.session = facility, staff_user, client.session
    assert [c["key"] for c in column_configuration(request, "events")["columns"]] == [
        "own:base:id",
        "own:base:occurred_at",
    ]
    saved.refresh_from_db()
    assert decode_definition(saved) == definition


def test_snapshot_rejects_conditions_removed_by_current_permissions(facility, staff_user, doc_type_contact):
    field = FieldTemplate.objects.create(facility=facility, name="Privat", field_type="boolean", sensitivity="high")
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    with pytest.raises(ValidationError):
        make_view_definition(
            "events",
            {"doc_type": str(doc_type_contact.pk), "f.privat": "1"},
            facility,
            staff_user,
            ["own:base:occurred_at"],
        )


def test_stale_editor_cannot_overwrite_personal_fallback(client, facility, staff_user, doc_type_contact):
    from urllib.parse import urlencode

    field = FieldTemplate.objects.create(facility=facility, name="Bereich", field_type="number")
    assignment = DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    fallback = PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="events", columns=["own:base:created_by"]
    )
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Ansicht",
        definition=make_view_definition("events", {}, facility, staff_user, ["own:field:" + str(field.pk)]),
    )
    assignment.delete()
    client.force_login(staff_user)
    editor = reverse("core:list_columns", kwargs={"list_kind": "events"}) + "?" + urlencode({"saved": saved.pk})
    response = client.post(
        editor, {"operation": "save", "preference_id": fallback.pk, "revision": 1, "columns": ["own:base:occurred_at"]}
    )
    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})
    fallback.refresh_from_db()
    assert fallback.columns == ["own:base:created_by"]


def test_corrupt_view_schema_remains_manageable(client, facility, staff_user):
    import json

    from core.services.file_vault.encryption import encrypt_field

    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Ansicht",
        definition=make_view_definition("clients", {}, facility, staff_user, ["own:base:pseudonym"]),
    )
    definition = decode_definition(saved)
    definition["schema"] = None
    saved.definition_encrypted = encrypt_field(json.dumps(definition))
    saved.save()
    client.force_login(staff_user)
    response = client.get(reverse("core:saved_filter_detail", kwargs={"list_kind": "clients", "pk": saved.pk}))
    assert response.status_code == 200 and not response.context["valid"]


@pytest.mark.parametrize("selection", ["saved", "adjust_saved"])
def test_active_view_revision_change_requires_explicit_reload(client, facility, staff_user, selection):
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "create",
        name="Ansicht",
        definition=make_view_definition(
            "clients", {"stage": "identified"}, facility, staff_user, ["own:base:pseudonym"]
        ),
    )
    mutate_saved_filter(
        facility,
        staff_user,
        "clients",
        "overwrite",
        pk=saved.pk,
        revision=1,
        name="Ansicht",
        definition=make_view_definition("clients", {"age": "27_plus"}, facility, staff_user, ["own:base:stage"]),
    )
    client.force_login(staff_user)
    response = client.get(
        reverse("core:client_list"), {"stage": "identified", selection: saved.pk, "saved_revision": 1}
    )
    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": "clients", "pk": saved.pk})


@pytest.mark.parametrize(
    "kind,columns",
    [
        ("clients", ["own:base:pseudonym"]),
        ("events", ["own:base:occurred_at"]),
        ("cases", ["own:base:title"]),
        ("field_templates", ["own:base:name"]),
    ],
)
def test_personal_view_crud_keeps_type_and_conflict_guard(facility, admin_user, kind, columns):
    from core.services.saved_list_filters import SavedFilterConflictError

    definition = make_view_definition(kind, {}, facility, admin_user, columns)
    saved = mutate_saved_filter(facility, admin_user, kind, "create", name="Original", definition=definition)
    copied = mutate_saved_filter(facility, admin_user, kind, "copy", pk=saved.pk, revision=1, name="Kopie")
    assert copied.is_view and copied.pk != saved.pk and decode_definition(copied) == definition
    mutate_saved_filter(facility, admin_user, kind, "rename", pk=saved.pk, revision=1, name="Neu")
    with pytest.raises(SavedFilterConflictError):
        mutate_saved_filter(
            facility, admin_user, kind, "overwrite", pk=saved.pk, revision=1, name="Veraltet", definition=definition
        )
    updated = mutate_saved_filter(
        facility, admin_user, kind, "overwrite", pk=saved.pk, revision=2, name="Aktuell", definition=definition
    )
    assert updated.is_view and updated.revision == 3
    mutate_saved_filter(facility, admin_user, kind, "delete", pk=updated.pk, revision=3)
    copied.refresh_from_db()
    assert copied.revision == 1 and decode_definition(copied) == definition


def test_draft_field_schema_change_blocks_before_query(client, facility, staff_user, doc_type_contact):
    from core.services.saved_list_filters import set_view_columns

    field = FieldTemplate.objects.create(facility=facility, name="Bereich", field_type="number")
    DocumentTypeField.objects.create(document_type=doc_type_contact, field_template=field)
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "events",
        "create",
        name="Ansicht",
        definition=make_view_definition("events", {}, facility, staff_user, ["own:base:occurred_at"]),
    )
    client.force_login(staff_user)
    request = RequestFactory().get("/events/", {"saved": str(saved.pk), "saved_revision": "1"})
    request.current_facility, request.user, request.session = facility, staff_user, client.session
    set_view_columns(request, "events", ["own:field:" + str(field.pk)], 1)
    request.session.save()
    FieldTemplate.objects.filter(pk=field.pk).update(field_type="text")
    response = client.get(reverse("core:event_list"), {"saved": saved.pk, "saved_revision": 1})
    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})


@pytest.mark.parametrize("kind,entity", [("clients", "client"), ("cases", "case")])
def test_unselected_view_context_only_reads_saved_choices(
    facility, staff_user, django_assert_num_queries, kind, entity
):
    from core.models import DocumentType
    from core.services.saved_list_filters import saved_filter_context

    document_type = DocumentType.objects.create(facility=facility, name="Filtertyp", entity_type=entity)
    field = FieldTemplate.objects.create(facility=facility, name="Freigabe", field_type="boolean")
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    params = {"doc_type": str(document_type.pk), "f.freigabe": "1"}
    request = RequestFactory().get("/", params)
    request.current_facility, request.user = facility, staff_user
    # Refs #2789: the list view's module mixin has read the switches through the
    # user's facility before; the cached read is no saved filter cost.
    assert "clients" in staff_user.facility_features
    with django_assert_num_queries(1):
        context = saved_filter_context(request, kind, params)
    assert context["saved_filter_ui"]["selected"] is None
    assert context["saved_filter_ui"]["dirty"] is False


@pytest.mark.parametrize(("kind", "column"), [("events", "occurred_at"), ("clients", "pseudonym"), ("cases", "title")])
def test_saved_list_renders_from_one_column_configuration(client, facility, staff_user, kind, column):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    saved = mutate_saved_filter(
        facility,
        staff_user,
        kind,
        "create",
        name="Ansicht",
        definition=make_view_definition(kind, {}, facility, staff_user, ["own:base:" + column]),
    )
    client.force_login(staff_user)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(f"/{kind}/", {"saved": saved.pk, "saved_revision": saved.revision})
    assert response.status_code == 200
    assert not response.context["saved_filter_ui"]["dirty"]
    assert sum('FROM "core_personallistcolumns"' in query["sql"] for query in queries) == 1
