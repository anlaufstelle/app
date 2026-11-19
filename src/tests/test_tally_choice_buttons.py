import pytest
from django.urls import reverse

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.events.feed import _build_event_preview_fields
from core.services.system.offline import build_facility_offline_bundle
from tests._tally_helpers import post_tally


def _field(document_type, name, field_type, **kwargs):
    field = FieldTemplate.objects.create(
        facility=document_type.facility,
        name=name,
        field_type=field_type,
        is_required=True,
        **kwargs,
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    return field


@pytest.fixture
def choice_type(facility):
    document_type = DocumentType.objects.create(facility=facility, name="Kurzkontakt", tally_enabled=True)
    field = _field(
        document_type,
        "Kontaktweg",
        FieldTemplate.FieldType.SELECT,
        options_json=[
            {"slug": "telefon", "label": "Telefon"},
            {"slug": "vor-ort", "label": "Vor Ort"},
            {"slug": "alt", "label": "Alt", "is_active": False},
        ],
    )
    return document_type, field


@pytest.mark.django_db
def test_direct_choice_counts_once_and_rejects_inactive_option(client, staff_user, choice_type):
    document_type, field = choice_type
    client.force_login(staff_user)
    page = client.get(reverse("core:zeitstrom"))
    assert f'name="value-{field.slug}" value="vor-ort"' in page.content.decode()

    payload = {"document_type": document_type.pk, f"value-{field.slug}": "vor-ort"}
    headers = {"HTTP_HX_REQUEST": "true", "HTTP_ACCEPT": "application/json"}
    first = post_tally(client, payload, **headers)
    assert first.status_code == 200
    key = Event.objects.get(document_type=document_type).idempotency_key
    assert post_tally(client, payload, idempotency_key=key, **headers).status_code == 200
    event = Event.objects.get(document_type=document_type)
    assert event.is_anonymous
    assert event.data_json == {field.slug: "vor-ort"}
    assert post_tally(client, {**payload, f"value-{field.slug}": "alt"}, **headers).status_code == 422
    assert Event.objects.filter(document_type=document_type).count() == 1

    field.is_active = False
    field.save(update_fields=["is_active"])
    assert post_tally(client, payload, **headers).status_code == 422
    assert Event.objects.filter(document_type=document_type).count() == 1


@pytest.mark.django_db
def test_mixed_fields_require_explicit_no_and_expose_active_offline_options(client, staff_user, choice_type):
    document_type, choice = choice_type
    answer = _field(document_type, "Weitervermittlung erfolgt?", FieldTemplate.FieldType.BOOLEAN)
    count = _field(document_type, "Gruppengröße", FieldTemplate.FieldType.NUMBER)
    client.force_login(staff_user)
    page = client.get(reverse("core:tally_increment"), {"document_type": document_type.pk})
    assert all(f'name="value-{field.slug}"' in page.content.decode() for field in (choice, answer, count))

    payload = {"document_type": document_type.pk, f"value-{choice.slug}": "telefon", f"value-{count.slug}": 5}
    headers = {"HTTP_HX_REQUEST": "true", "HTTP_ACCEPT": "application/json"}
    assert post_tally(client, payload, **headers).status_code == 422
    assert post_tally(client, {**payload, f"value-{answer.slug}": "false"}, **headers).status_code == 200
    event = Event.objects.get(document_type=document_type)
    assert event.data_json == {
        choice.slug: "telefon",
        answer.slug: False,
        count.slug: 5,
    }
    preview, _ = _build_event_preview_fields(event, [answer], staff_user)
    assert [field["value"] for field in preview] == ["Nein"]

    edit = client.post(
        reverse("core:event_update", args=[event.pk]),
        {choice.slug: "telefon", count.slug: 7, "expected_updated_at": event.updated_at.isoformat()},
    )
    assert edit.status_code == 302
    event.refresh_from_db()
    assert event.data_json[count.slug] == 7
    assert event.data_json[answer.slug] is False

    rows = build_facility_offline_bundle(staff_user, document_type.facility)["tally"]["rows"]
    row = next(row for row in rows if row["document_type_id"] == str(document_type.pk))
    fields = {field["slug"]: field for field in row["fields"]}
    assert fields[choice.slug]["choices"] == [("telefon", "Telefon"), ("vor-ort", "Vor Ort")]
    assert [value for value, _ in fields[answer.slug]["choices"]] == ["true", "false"]
