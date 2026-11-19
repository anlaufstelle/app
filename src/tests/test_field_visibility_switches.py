"""Independent field read/search/filter switches (Refs #2884)."""

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from core.forms.config import FieldTemplateForm
from core.models import DocumentTypeField, FieldTemplate
from core.packages.loader import load_package
from core.packages.schema import parse_package
from core.services.compliance.sensitivity import field_is_filterable, field_is_search_indexed
from core.services.dynamic_data import build_dynamic_fields_display, build_orphan_fields_display
from core.services.events.context import build_event_detail_context, filtered_server_data_json
from core.services.events.feed import _build_event_preview_fields
from core.services.system.offline import _hidden_read_slugs, _serialize_document_type, _serialize_event

FLAGS = ("show_in_read_views", "is_searchable", "is_filterable")
pytestmark = pytest.mark.django_db


@pytest.fixture
def field(sample_event):
    return FieldTemplate.objects.get(facility=sample_event.facility, slug="notiz")


def test_flags_default_on_and_configurable(field):
    assert all(getattr(field, key) is True for key in FLAGS)
    assert all(key in FieldTemplateForm().fields for key in FLAGS)


@pytest.mark.parametrize("flag", FLAGS)
def test_switches_are_independent(field, flag):
    setattr(field, flag, False)
    field.save(update_fields=[flag])
    field.refresh_from_db()
    assert [getattr(field, key) for key in FLAGS] == [key != flag for key in FLAGS]


@pytest.mark.parametrize("orphan", [False, True])
def test_hidden_read_field_keeps_edit_and_offline_values(field, sample_event, staff_user, orphan):
    sample_event.data_json = {field.slug: "Retained value"}
    sample_event.save()
    if orphan:
        DocumentTypeField.objects.filter(document_type=sample_event.document_type, field_template=field).delete()
    field.show_in_read_views = False
    field.save(update_fields=["show_in_read_views"])
    display = build_orphan_fields_display if orphan else build_dynamic_fields_display
    assert display(sample_event.document_type, sample_event.data_json, staff_user) == []
    assert build_event_detail_context(sample_event, staff_user)["fields_display"] == []
    assert _build_event_preview_fields(sample_event, [field], staff_user) == ([], [])
    assert filtered_server_data_json(staff_user, sample_event) == {field.slug: "Retained value"}
    offline = _serialize_event(staff_user, sample_event)
    assert offline["data_fields"] == {field.slug: "Retained value"}
    assert offline["hidden_read_slugs"] == [field.slug]
    if not orphan:
        metadata = _serialize_document_type(staff_user, sample_event.document_type)["fields"]
        assert next(f for f in metadata if f["slug"] == field.slug)["show_in_read_views"] is False


def test_search_toggle_reindexes_without_rewriting_source(field, sample_event):
    sample_event.data_json = {field.slug: "Needle"}
    sample_event.save()
    before = (sample_event.data_json, sample_event.updated_at)
    field.is_searchable = False
    field.save(update_fields=["is_searchable"])
    sample_event.refresh_from_db()
    assert sample_event.search_text == ""
    assert (sample_event.data_json, sample_event.updated_at) == before
    field.is_searchable = True
    field.save(update_fields=["is_searchable"])
    sample_event.refresh_from_db()
    assert sample_event.search_text == "Needle"
    assert (sample_event.data_json, sample_event.updated_at) == before


def test_search_toggle_rolls_back_with_index(field, sample_event):
    sample_event.data_json = {field.slug: "Needle"}
    sample_event.save()
    with pytest.raises(RuntimeError), transaction.atomic():
        field.is_searchable = False
        field.save(update_fields=["is_searchable"])
        raise RuntimeError("Abort configuration")
    field.refresh_from_db()
    sample_event.refresh_from_db()
    assert field.is_searchable is True
    assert sample_event.search_text == "Needle"


def test_partial_save_does_not_apply_unsaved_search_switch(field, sample_event):
    sample_event.data_json = {field.slug: "Needle"}
    sample_event.save()
    field.is_searchable = False
    field.help_text = "Changed label"
    field.save(update_fields=["help_text"])
    field.refresh_from_db()
    sample_event.refresh_from_db()
    assert field.is_searchable is True
    assert sample_event.search_text == "Needle"


@pytest.mark.parametrize(
    "encrypted,sensitivity,searchable,expected",
    [
        (False, "", True, True),
        (False, "", False, False),
        (True, "", True, False),
        (False, "elevated", True, False),
    ],
)
def test_search_predicate_keeps_protection(field, encrypted, sensitivity, searchable, expected):
    field.is_encrypted = encrypted
    field.sensitivity = sensitivity
    field.is_searchable = searchable
    assert field_is_search_indexed("normal", field) is expected


def test_filter_switch_does_not_affect_search(field, staff_user):
    field.field_type = "number"
    field.is_filterable = False
    assert not field_is_filterable(staff_user, "normal", field)
    assert field_is_search_indexed("normal", field)


@pytest.mark.parametrize("method", ["update", "bulk_update", "upsert"])
def test_bulk_search_changes_cannot_bypass_reindex(field, method):
    field.is_searchable = False
    with pytest.raises(ValidationError, match="is_searchable"):
        if method == "update":
            FieldTemplate.objects.filter(pk=field.pk).update(is_searchable=False)
        elif method == "bulk_update":
            FieldTemplate.objects.bulk_update([field], ["is_searchable"])
        else:
            FieldTemplate.objects.bulk_create(
                [field], update_conflicts=True, update_fields=["is_searchable"], unique_fields=["pk"]
            )


def test_package_flags_preserve_omitted_values_and_reindex(field, sample_event):
    sample_event.data_json = {field.slug: "Needle"}
    sample_event.save()
    raw = {
        "schema_version": 1,
        "field_templates": [
            {
                "slug": field.slug,
                "name": field.name,
                "field_type": field.field_type,
                **dict.fromkeys(FLAGS, False),
            }
        ],
    }
    load_package(field.facility, parse_package(raw))
    field.refresh_from_db()
    sample_event.refresh_from_db()
    assert all(getattr(field, key) is False for key in FLAGS)
    assert sample_event.search_text == ""
    for key in FLAGS:
        del raw["field_templates"][0][key]
    load_package(field.facility, parse_package(raw))
    field.refresh_from_db()
    assert all(getattr(field, key) is False for key in FLAGS)


def test_disabled_filter_is_discarded_in_links_and_in_lazy_queries(sample_event, staff_user):
    from core.models import Event
    from core.services.field_filters import apply_field_filters, filterable_fields, resolve_field_filters

    field = FieldTemplate.objects.get(facility=sample_event.facility, slug="dauer")
    sample_event.data_json = {field.slug: 12}
    sample_event.save()
    params = {"f.dauer.min": "10"}
    rows = Event.objects.filter(pk=sample_event.pk)
    lazy = apply_field_filters(rows, sample_event.document_type, staff_user, params)
    field.is_filterable = False
    field.save(update_fields=["is_filterable"])
    assert field not in filterable_fields(sample_event.document_type, staff_user)
    assert resolve_field_filters(params, sample_event.document_type, staff_user) == {}
    assert not lazy.exists()


@pytest.mark.parametrize("flag", FLAGS)
@pytest.mark.parametrize("invalid", [None, "false", 0, []])
def test_package_flags_require_booleans(flag, invalid):
    from core.packages.schema import PackageValidationError

    with pytest.raises(PackageValidationError):
        parse_package({"schema_version": 1, "field_templates": [{"slug": "note", "name": "Note", flag: invalid}]})


def test_flags_remain_in_facility_export(field):
    from core.services.system.facility_export import _serialize_field_template

    for key in FLAGS:
        setattr(field, key, False)
    assert {key: _serialize_field_template(field)[key] for key in FLAGS} == dict.fromkeys(FLAGS, False)


def test_hidden_required_field_stays_in_edit_form(field, sample_event):
    from core.forms.dynamic import DynamicDataForm

    field.show_in_read_views = False
    field.is_required = True
    field.save(update_fields=["show_in_read_views", "is_required"])
    form = DynamicDataForm(document_type=sample_event.document_type, data={field.slug: "Edited"})
    assert field.slug in form.fields
    assert form.is_valid(), form.errors
    empty = DynamicDataForm(document_type=sample_event.document_type, data={})
    assert not empty.is_valid()
    assert field.slug in empty.errors


def test_config_form_records_switches_in_existing_audit(field, client, admin_user):
    from django.urls import reverse

    from core.models import AuditLog

    client.force_login(admin_user)
    response = client.post(
        reverse("core:config_fieldtemplate_update", kwargs={"pk": field.pk}),
        {
            "name": field.name,
            "field_type": field.field_type,
            "options_json": "[]",
            "is_active": "on",
        },
    )
    assert response.status_code == 302
    field.refresh_from_db()
    assert all(getattr(field, key) is False for key in FLAGS)
    audit = AuditLog.objects.filter(target_id=str(field.pk), action=AuditLog.Action.CONFIG_UPDATE).latest("timestamp")
    assert set(FLAGS) <= set(audit.detail["changed_fields"])


def test_offline_read_metadata_respects_role_scope(field, sample_event, assistant_user):
    field.show_in_read_views = False
    field.sensitivity = "elevated"
    field.save(update_fields=["show_in_read_views", "sensitivity"])
    sample_event.data_json = {field.slug: "Restricted"}
    sample_event.save()
    payload = _serialize_event(assistant_user, sample_event)
    assert payload["data_fields"] == {}
    assert payload["hidden_read_slugs"] == []


def test_empty_offline_payload_needs_no_read_metadata(sample_event, django_assert_num_queries):
    sample_event.data_json = {}
    with django_assert_num_queries(0):
        assert _hidden_read_slugs(object(), sample_event) == []


def test_search_toggle_does_not_decrypt_legacy_values(field, sample_event, monkeypatch):
    from core.models import Event
    from core.services.file_vault import encrypt_field

    encrypted = encrypt_field("Archived secret")
    Event.objects.filter(pk=sample_event.pk).update(data_json={field.slug: encrypted}, search_text="Stale")

    def forbidden(*args, **kwargs):
        raise AssertionError("Search-only updates must not decrypt data")

    monkeypatch.setattr("core.services.file_vault.safe_decrypt", forbidden)
    field.is_searchable = False
    field.save(update_fields=["is_searchable"])
    field.is_searchable = True
    field.save(update_fields=["is_searchable"])
    sample_event.refresh_from_db()
    assert sample_event.search_text == ""
    assert sample_event.data_json == {field.slug: encrypted}


def test_search_only_save_ignores_unsaved_protection_changes(field, sample_event, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("A search-only save must not rewrite source data")

    monkeypatch.setattr("core.services.dynamic_protection.rewrite_dynamic_records", forbidden)
    field.is_encrypted = True
    field.sensitivity = "elevated"
    field.is_searchable = False
    field.save(update_fields=["is_searchable"])
    field.refresh_from_db()
    assert field.is_encrypted is False
    assert field.sensitivity == ""
    assert field.is_searchable is False
