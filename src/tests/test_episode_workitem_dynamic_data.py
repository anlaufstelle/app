"""Dynamic field contracts for episodes and work items."""

import pytest
from django.core.exceptions import ValidationError

from core.forms.config import DocumentTypeForm
from core.models import DocumentType
from core.packages.loader import load_package
from core.packages.schema import parse_package
from core.services.file_vault import is_encrypted_value, safe_decrypt
from tests._field_deletion_helpers import carrier as carrier
from tests._field_deletion_helpers import make_record


@pytest.mark.django_db
def test_entity_choices_package_loader_and_configuration(facility):
    for kind, label in [("episode", "Episode"), ("workitem", "Aufgabe")]:
        assert kind in DocumentType.EntityType.values
        assert (kind, label) in DocumentTypeForm(facility=facility).fields["entity_type"].choices
        package = parse_package(
            {"schema_version": 1, "document_types": [{"slug": kind, "name": kind, "entity_type": kind}]}
        )
        load_package(facility, package)
        assert DocumentType.objects.for_facility(facility).get(slug=kind).entity_type == kind


@pytest.mark.django_db
def test_ciphertext_at_rest_and_partial_save(carrier):
    record = make_record(carrier)
    field = carrier[4]
    record.refresh_from_db()
    stored = record.data_json[field.slug]
    assert is_encrypted_value(stored)
    assert safe_decrypt(stored) == "Secret detail"
    record.title = "Updated title"
    record.data_json = {field.slug: "Unsaved detail"}
    record.save(update_fields=["title"])
    record.refresh_from_db()
    assert record.data_json[field.slug] == stored
    record.save()
    record.refresh_from_db()
    assert record.data_json[field.slug] == stored


@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["clean", "save"])
def test_model_rejects_wrong_entity_type(carrier, operation):
    record = make_record(carrier)
    wrong = DocumentType.objects.create(facility=carrier[3].facility, name="Wrong type", entity_type="client")
    record.document_type = wrong
    with pytest.raises(ValidationError):
        getattr(record, operation)()
