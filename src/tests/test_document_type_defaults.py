"""Default document type per carrier: read path, model check and write gates (Refs #2998)."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import RequestFactory
from django.urls import reverse

from core.admin.system import SettingsAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import DocumentType, Settings
from core.models.settings import DEFAULT_DOCUMENT_TYPE_FIELDS
from core.services.events.context import resolve_default_document_type
from core.services.system.settings import get_default_document_type, snapshot_settings, update_settings
from tests.test_admin_config_audit import _request

pytestmark = pytest.mark.django_db

CARRIERS = {
    DocumentType.EntityType.EVENT: "default_document_type",
    DocumentType.EntityType.CLIENT: "default_client_document_type",
    DocumentType.EntityType.CASE: "default_case_document_type",
    DocumentType.EntityType.EPISODE: "default_episode_document_type",
    DocumentType.EntityType.WORKITEM: "default_workitem_document_type",
    DocumentType.EntityType.KNOWLEDGE: "default_knowledge_document_type",
}


def _other_carrier(entity_type):
    return DocumentType.EntityType.CLIENT if entity_type == DocumentType.EntityType.EVENT else "event"


def _store(settings_obj, field_name, document_type):
    """Write the reference directly, bypassing form and model validation (stale data)."""
    Settings.objects.filter(pk=settings_obj.pk).update(**{field_name: document_type})
    settings_obj.refresh_from_db()


def test_carriers_are_exactly_the_six_creation_forms():
    """Knowledge articles pre-select the facility's article type too; no field without effect."""
    assert DEFAULT_DOCUMENT_TYPE_FIELDS == CARRIERS


def test_carrier_without_default_field_has_no_default(facility, settings_obj):
    assert get_default_document_type(facility, "unknown") is None


def test_audit_snapshot_compares_defaults_by_id(facility, settings_obj, django_assert_num_queries):
    for entity_type, field_name in CARRIERS.items():
        setattr(
            settings_obj,
            field_name,
            DocumentType.objects.create(facility=facility, name=field_name, entity_type=entity_type),
        )
    settings_obj.save()
    fresh = Settings.objects.get(pk=settings_obj.pk)

    with django_assert_num_queries(0):
        snapshot = snapshot_settings(fresh)

    assert snapshot["default_client_document_type"] == settings_obj.default_client_document_type_id


def test_new_fields_are_empty_for_existing_facilities(settings_obj):
    for field_name in CARRIERS.values():
        assert getattr(settings_obj, f"{field_name}_id") is None


@pytest.mark.parametrize(
    ("entity_type", "field_name"),
    # Article types cannot be inactive (check ``documenttype_knowledge_public_active``).
    [(entity_type, field_name) for entity_type, field_name in CARRIERS.items() if entity_type != "knowledge"],
)
def test_inactive_type_is_ignored(facility, settings_obj, entity_type, field_name):
    chosen = DocumentType.objects.create(facility=facility, name="Typ", entity_type=entity_type, is_active=False)
    _store(settings_obj, field_name, chosen)

    assert get_default_document_type(facility, entity_type) is None


@pytest.mark.parametrize(("entity_type", "field_name"), CARRIERS.items())
class TestGetDefaultDocumentType:
    def test_no_settings_row_means_no_default(self, facility, entity_type, field_name):
        assert get_default_document_type(facility, entity_type) is None

    def test_empty_field_means_no_default(self, facility, settings_obj, entity_type, field_name):
        DocumentType.objects.create(facility=facility, name="Typ", entity_type=entity_type)

        assert get_default_document_type(facility, entity_type) is None

    def test_active_own_type_is_returned(self, facility, settings_obj, staff_user, entity_type, field_name):
        chosen = DocumentType.objects.create(facility=facility, name="Typ", entity_type=entity_type)
        _store(settings_obj, field_name, chosen)

        assert get_default_document_type(facility, entity_type) == chosen
        assert get_default_document_type(facility, entity_type, user=staff_user) == chosen

    def test_foreign_facility_type_is_ignored(self, facility, second_facility, settings_obj, entity_type, field_name):
        foreign = DocumentType.objects.create(facility=second_facility, name="Fremd", entity_type=entity_type)
        _store(settings_obj, field_name, foreign)

        assert get_default_document_type(facility, entity_type) is None

    def test_type_of_another_carrier_is_ignored(self, facility, settings_obj, entity_type, field_name):
        stale = DocumentType.objects.create(facility=facility, name="Anders", entity_type=_other_carrier(entity_type))
        _store(settings_obj, field_name, stale)

        assert get_default_document_type(facility, entity_type) is None

    def test_type_the_role_may_not_use_is_ignored(
        self, facility, settings_obj, staff_user, lead_user, entity_type, field_name
    ):
        restricted = DocumentType.objects.create(
            facility=facility, name="Geschützt", entity_type=entity_type, sensitivity=DocumentType.Sensitivity.HIGH
        )
        _store(settings_obj, field_name, restricted)

        assert get_default_document_type(facility, entity_type, user=staff_user) is None
        assert get_default_document_type(facility, entity_type, user=lead_user) == restricted

    def test_model_check_rejects_a_foreign_type(self, facility, second_facility, settings_obj, entity_type, field_name):
        foreign = DocumentType.objects.create(facility=second_facility, name="Fremd", entity_type=entity_type)
        setattr(settings_obj, field_name, foreign)

        with pytest.raises(ValidationError) as excinfo:
            settings_obj.full_clean()

        assert field_name in excinfo.value.message_dict

    @pytest.mark.postgres
    @pytest.mark.parametrize("writer", ["service", "admin"])
    def test_incoming_default_facility_is_gated_before_writes(
        self, facility, second_facility, settings_obj, admin_user, entity_type, field_name, writer
    ):
        """Every default field joins the shared protection gate (Refs #2525)."""
        incoming = DocumentType.objects.create(facility=second_facility, name="Eingehend", entity_type=entity_type)
        protected = {str(facility.pk), str(second_facility.pk)}
        gates = set()
        writes = []

        def observe(execute, sql, params, many, context):
            if "pg_advisory_xact_lock_shared" in sql:
                gates.update(str(value) for value in params if str(value) in protected)
            if sql.lstrip().upper().startswith(("INSERT", "UPDATE")) and '"core_settings"' in sql:
                writes.append(sql)
                assert protected <= gates, "Both facilities must be gated before the settings write"
            return execute(sql, params, many, context)

        with connection.execute_wrapper(observe):
            if writer == "service":
                update_settings(settings_obj, admin_user, **{field_name: incoming})
            else:
                obj = Settings.objects.get(pk=settings_obj.pk)
                setattr(obj, field_name, incoming)
                SettingsAdmin(Settings, anlaufstelle_admin_site).save_model(
                    _request(RequestFactory(), admin_user), obj, None, True
                )

        assert writes


class TestEventDefault:
    def test_restricted_event_default_is_not_preselected(self, facility, settings_obj, staff_user):
        restricted = DocumentType.objects.create(
            facility=facility, name="Geschützt", entity_type="event", sensitivity=DocumentType.Sensitivity.HIGH
        )
        _store(settings_obj, "default_document_type", restricted)

        assert resolve_default_document_type(facility, user=staff_user) == (None, {})
        assert resolve_default_document_type(facility) == (restricted, {"document_type": restricted.pk})

    def test_event_create_view_ignores_a_restricted_default(self, client, facility, settings_obj, staff_user):
        restricted = DocumentType.objects.create(
            facility=facility, name="Geschützt", entity_type="event", sensitivity=DocumentType.Sensitivity.HIGH
        )
        _store(settings_obj, "default_document_type", restricted)
        client.force_login(staff_user)

        response = client.get(reverse("core:event_create"))

        assert response.status_code == 200
        assert response.context["meta_form"]["document_type"].value() != restricted.pk
