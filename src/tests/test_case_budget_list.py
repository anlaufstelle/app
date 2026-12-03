import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Case, DocumentType, Event

pytestmark = pytest.mark.django_db


def test_budget_filters_and_sorts_visible_contact_time(
    client, staff_user, client_identified, settings_obj, doc_type_contact
):
    facility = staff_user.facility
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    planned = {}
    for minutes in (79, 80, 100, 101, 130):
        case = Case.objects.create(
            facility=facility, client=client_identified, title=f"Fall {minutes}", time_budget_minutes=100
        )
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": minutes},
        )
        planned[minutes] = case
    high = DocumentType.objects.create(facility=facility, name="Intern", sensitivity=DocumentType.Sensitivity.HIGH)
    Event.objects.create(
        facility=facility,
        case=planned[79],
        client=client_identified,
        document_type=high,
        occurred_at=timezone.now(),
        data_json={"dauer": 1000},
    )
    unplanned = Case.objects.create(facility=facility, client=client_identified, title="Ohne Budget")
    client.force_login(staff_user)
    url = reverse("core:case_list")

    response = client.get(url, {"budget": "over", "budget_order": "desc"})
    assert list(response.context["cases"]) == [planned[130], planned[101]]
    assert "überschritten" in response.content.decode().lower()

    response = client.get(url, {"budget": "near", "budget_order": "asc"})
    assert list(response.context["cases"]) == [planned[80], planned[100]]
    response = client.get(url, {"budget": "planned"})
    assert set(response.context["cases"]) == set(planned.values())

    response = client.get(url, {"budget_order": "asc"})
    assert list(response.context["cases"]) == [*planned.values(), unplanned]
    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])
    response = client.get(url, {"budget": "over"})
    assert not response.context["show_case_budgets"]
    assert len(response.context["cases"]) == 6


def test_one_contact_query_for_all_budgeted_cases(
    monkeypatch, django_assert_num_queries, facility, staff_user, doc_type_contact, case_open
):
    from core.services.case import time_budget

    case_open.time_budget_minutes = 45
    case_open.save(update_fields=["time_budget_minutes"])
    field = doc_type_contact.fields.get(field_template__report_key="dauer_minuten").field_template
    Event.objects.create(
        facility=facility,
        case=case_open,
        client=case_open.client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={field.slug: 30},
    )
    monkeypatch.setattr(time_budget, "visible_duration_slugs", lambda *args: {doc_type_contact.pk: field.slug})
    with django_assert_num_queries(1):
        budgets = time_budget.case_time_budgets(facility.pk, staff_user, {case_open.pk: 45})
    assert budgets[case_open.pk].used == 30


def test_list_shows_budget_values_in_hours_and_minutes(
    client, staff_user, client_identified, settings_obj, doc_type_contact
):
    """Table cells and mobile cards use the case-file format (Refs #2805 of #2799)."""
    facility = staff_user.facility
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    case = Case.objects.create(
        facility=facility, client=client_identified, title="Stundenfall", time_budget_minutes=100
    )
    Event.objects.create(
        facility=facility,
        case=case,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"dauer": 130},
    )
    client.force_login(staff_user)

    html = re.sub(r"\s+", " ", client.get(reverse("core:case_list")).content.decode())

    for text in ("1 Std. 40 Min.", "2 Std. 10 Min.", "-30 Min."):
        # once in the table cell and once in the mobile card
        assert html.count(text) == 2, text
    assert "100 Min." not in html and "130 Min." not in html
