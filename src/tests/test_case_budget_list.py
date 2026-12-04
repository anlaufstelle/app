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
    """Table cells and mobile cards use the case-file format (Refs #2805, #2799)."""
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


def test_budget_columns_are_optional_and_keep_hidden_preferences(
    client, staff_user, settings_obj, case_open, doc_type_contact
):
    from core.models import PersonalListColumns

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    editor = reverse("core:list_columns", kwargs={"list_kind": "cases"})
    case_list = reverse("core:case_list")
    title, planned, used, remaining = (
        "own:base:title",
        "own:budget:planned",
        "own:budget:used",
        "own:budget:remaining",
    )
    client.force_login(staff_user)
    response = client.get(editor, {"back": f"{case_list}?q=trefferlos"})
    assert {planned, used, remaining} <= set(response.context["draft_keys"])

    case_open.time_budget_minutes = 75
    case_open.save(update_fields=["time_budget_minutes"])
    Event.objects.create(
        facility=case_open.facility,
        case=case_open,
        client=case_open.client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"dauer": 25},
    )
    selected = [title, remaining, planned]
    response = client.post(
        editor, {"columns": selected, "linked_columns_present": "1", "operation": "save", "revision": 0}
    )
    assert response.status_code == 302
    result = client.get(case_list).context["list_columns"]
    assert [column["key"] for column in result["columns"]] == selected
    cells = result["rows"][0]["cells"]
    assert [(str(cell["label"]), cell["value"]) for cell in cells[1:]] == [("Rest", 50), ("Soll", 75)]

    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])
    response = client.get(editor)
    assert response.context["draft_keys"] == [title]
    assert not {planned, used, remaining} & {item["key"] for _, items in response.context["groups"] for item in items}
    result = client.get(case_list).context["list_columns"]
    assert [column["key"] for column in result["columns"]] == [title]
    preference = PersonalListColumns.objects.get(list_kind="cases", owner=staff_user)
    response = client.post(
        editor,
        {
            "columns": [title, "own:base:status"],
            "linked_columns_present": "1",
            "operation": "save",
            "revision": preference.revision,
            "preference_id": preference.pk,
        },
    )
    assert response.status_code == 302
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    result = client.get(case_list).context["list_columns"]
    assert [column["key"] for column in result["columns"]] == [*selected, "own:base:status"]


def test_named_case_view_keeps_budget_columns_while_module_is_disabled(
    client, staff_user, settings_obj, case_open, _encryption_key
):
    from core.services.saved_list_filters import decode_definition, make_view_definition, mutate_saved_filter

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    facility = case_open.facility
    selected = ["own:base:id", "own:base:title", "own:budget:used", "own:budget:remaining"]
    definition = make_view_definition("cases", {}, facility, staff_user, selected)
    view = mutate_saved_filter(facility, staff_user, "cases", "create", name="Mein Budget", definition=definition)
    case_list = reverse("core:case_list")
    query = {"saved": str(view.pk), "saved_revision": view.revision}
    client.force_login(staff_user)
    assert [column["key"] for column in client.get(case_list, query).context["list_columns"]["columns"]] == selected

    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])
    response = client.get(case_list, query)
    assert response.status_code == 200
    assert [column["key"] for column in response.context["list_columns"]["columns"]] == selected[:2]
    editor = reverse("core:list_columns", kwargs={"list_kind": "cases"}, query=query)
    response = client.post(
        editor, {"columns": [*selected[:2], "own:base:status"], "operation": "save", "revision": view.revision}
    )
    assert response.status_code == 302
    view.refresh_from_db()
    assert decode_definition(view)["columns"] == selected

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    result = client.get(case_list, query).context["list_columns"]
    assert [column["key"] for column in result["columns"]] == [*selected, "own:base:status"]


def test_repairing_case_view_keeps_hidden_budget_columns(
    client, staff_user, settings_obj, doc_type_case_form, _encryption_key
):
    from core.services.saved_list_filters import decode_definition, make_view_definition, mutate_saved_filter

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    facility = staff_user.facility
    field = doc_type_case_form.fields.get(field_template__slug="anlass").field_template
    selected = ["own:base:id", "own:base:title", "own:budget:remaining"]
    definition = make_view_definition("cases", {}, facility, staff_user, [*selected, f"own:field:{field.pk}"])
    view = mutate_saved_filter(facility, staff_user, "cases", "create", name="Budget", definition=definition)
    field.show_in_read_views = False
    field.save(update_fields=["show_in_read_views"])
    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])
    client.force_login(staff_user)

    routes = {"list_kind": "cases", "pk": view.pk}
    detail = reverse("core:saved_filter_detail", kwargs=routes)
    response = client.get(detail)
    assert not response.context["valid"]
    assert "Rest" not in map(str, response.context["view_columns"])
    adjusted = client.post(detail, {"operation": "adjust"})
    assert adjusted.status_code == 302
    edit = reverse("core:saved_filter_edit", kwargs=routes) + "?" + adjusted.url.split("?", 1)[1]
    saved = client.post(edit, {"name": "Budget", "revision": view.revision, "operation": "overwrite"})

    assert saved.status_code == 302
    view.refresh_from_db()
    assert decode_definition(view)["columns"] == selected
