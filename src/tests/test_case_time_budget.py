import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, Event
from core.services.case.cases import case_form_state_token, update_case
from core.services.case.deletion import redact_case_content
from core.services.client.export import export_client_data, render_client_export_html


@pytest.mark.django_db
def test_time_budget_counts_visible_live_contacts_in_two_queries(
    client, staff_user, facility, client_identified, doc_type_contact, django_assert_num_queries
):
    from core.services.case.time_budget import case_time_budget

    case = Case.objects.create(facility=facility, client=client_identified, title="Budget", time_budget_minutes=90)
    field = doc_type_contact.fields.get(field_template__report_key="dauer_minuten").field_template
    field.is_encrypted = True
    field.save(update_fields=["is_encrypted"])
    high = DocumentType.objects.create(facility=facility, name="Hoch", sensitivity=DocumentType.Sensitivity.HIGH)
    for kind, value, deleted in ((doc_type_contact, 20, False), (doc_type_contact, 10, True), (high, 99, False)):
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=kind,
            occurred_at=timezone.now(),
            data_json={field.slug: value},
            is_deleted=deleted,
        )
    Event.objects.create(
        facility=facility,
        case=case,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
    )

    with django_assert_num_queries(2):
        budget = case_time_budget(case, staff_user)
    assert (budget.used, budget.remaining, budget.contacts, budget.missing) == (20, 70, 2, 1)


@pytest.mark.django_db
def test_edit_time_budget_and_audit_uses_the_existing_update_path(client, staff_user, facility, client_identified):
    case = Case.objects.create(facility=facility, client=client_identified, title="Fall")
    client.force_login(staff_user)
    url = reverse("core:case_update", kwargs={"pk": case.pk})
    token = case_form_state_token(case)
    response = client.post(
        url,
        {
            "title": case.title,
            "expected_updated_at": case.updated_at.isoformat(),
            "expected_form_state": token,
            "time_budget_hours": "1",
            "time_budget_remainder": "15",
        },
    )
    assert response.status_code == 302
    case.refresh_from_db()
    assert case.time_budget_minutes == 75

    assert case_form_state_token(case) != token
    audit = AuditLog.objects.filter(action=AuditLog.Action.CASE_UPDATE).latest("timestamp")
    assert "time_budget_minutes" in audit.detail["changed_fields"]

    update_case(case, staff_user, title="Umbenannt")
    case.refresh_from_db()
    assert case.time_budget_minutes == 75


@pytest.mark.django_db
def test_budget_appears_in_both_access_exports_and_is_redacted(facility, admin_user, case_open):
    case_open.time_budget_minutes = 137
    case_open.save(update_fields=["time_budget_minutes"])
    assert export_client_data(case_open.client, facility, admin_user)["cases"][0]["time_budget_minutes"] == 137
    html = render_client_export_html(case_open.client, facility, admin_user)
    assert "Zeitbudget in Minuten" in html and "<td>137</td>" in html
    redact_case_content(case_open)
    case_open.refresh_from_db()
    assert case_open.time_budget_minutes is None
