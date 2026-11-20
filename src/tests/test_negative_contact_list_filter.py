import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, DocumentType, Event
from core.services.saved_list_filters import make_definition, restore_definition


@pytest.mark.django_db
@pytest.mark.parametrize(("kind", "related"), [("clients", "client"), ("cases", "case")])
def test_typeless_contacts_are_filtered_in_both_directions(
    client, facility, staff_user, case_open, doc_type_contact, kind, related
):
    user = staff_user
    client.force_login(user)
    url = reverse(f"core:{related}_list")
    target = case_open.client if related == "client" else case_open
    params = {"e.date_from": timezone.localdate().isoformat()}
    private = DocumentType.objects.create(facility=facility, name="Gesperrt", sensitivity="high")

    def result_ids(filters):
        return {item.pk for item in client.get(url, filters).context[kind]}

    for doc_type, deleted in ((private, False), (doc_type_contact, True)):
        Event.objects.create(
            facility=facility,
            created_by=user,
            client=case_open.client,
            case=case_open,
            document_type=doc_type,
            occurred_at=timezone.now(),
            is_deleted=deleted,
        )
    assert target.pk not in result_ids(params)
    negative = {**params, "e.not": "1"}
    assert target.pk in result_ids(negative)
    assert AuditLog.objects.filter(action=AuditLog.Action.LIST_FIELD_FILTER).exists()
    definition = make_definition(kind, negative, facility, user)
    assert restore_definition(definition, kind, facility, user) == (negative, True)

    Event.objects.create(
        facility=facility,
        created_by=user,
        client=case_open.client,
        case=case_open,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
    )
    assert target.pk in result_ids(params)
    assert target.pk not in result_ids(negative)
