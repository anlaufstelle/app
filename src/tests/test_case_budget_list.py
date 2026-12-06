import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Case, DocumentType, DocumentTypeField, Event, FieldTemplate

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


def _budget_world(facility, person, document_type):
    """33 cases, newest first: utilization repeats in ties, three cases have no budget."""
    cases, utilization = [], {}
    for index in range(33):
        if index % 11 == 5:
            cases.append(Case.objects.create(facility=facility, client=person, title=f"Ohne {index}"))
            continue
        budget = 40 if index % 2 else 80
        share = (index % 6) / 4
        case = Case.objects.create(facility=facility, client=person, title=f"Fall {index}", time_budget_minutes=budget)
        parts = [int(share * budget)] if index % 3 else [int(share * budget) // 2] * 2
        for minutes in parts if share else []:
            Event.objects.create(
                facility=facility,
                case=case,
                client=person,
                document_type=document_type,
                occurred_at=timezone.now(),
                data_json={"dauer": minutes},
            )
        if index % 4 == 1:
            # A contact without a duration counts as missing and leaves the utilization unchanged.
            Event.objects.create(
                facility=facility,
                case=case,
                client=person,
                document_type=document_type,
                occurred_at=timezone.now(),
                data_json={},
            )
        cases.append(case)
        utilization[case.pk] = share
    return cases[::-1], utilization


def _expected_pages(cases, utilization, params, page_size=25):
    level = params.get("budget")
    if level == "planned":
        cases = [case for case in cases if case.pk in utilization]
    elif level is not None:
        bounds = {"near": lambda share: 0.8 <= share <= 1, "over": lambda share: share > 1}[level]
        cases = [case for case in cases if case.pk in utilization and bounds(utilization[case.pk])]
    if order := params.get("budget_order"):
        direction = 1 if order == "asc" else -1
        cases = sorted(
            cases, key=lambda case: direction * utilization[case.pk] if case.pk in utilization else float("inf")
        )
    return [cases[start : start + page_size] for start in range(0, len(cases), page_size)] or [[]]


@pytest.mark.parametrize(
    "params",
    [
        {"budget_order": "asc"},
        {"budget_order": "desc"},
        {"budget": "planned", "budget_order": "desc"},
        {"budget": "near", "budget_order": "asc"},
        {"budget": "over", "budget_order": "desc"},
        {"budget": "over"},
        {},
    ],
)
def test_budget_order_and_filters_keep_order_ties_pages_and_totals(
    client, staff_user, client_identified, settings_obj, doc_type_contact, params
):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    cases, utilization = _budget_world(staff_user.facility, client_identified, doc_type_contact)
    expected = _expected_pages(cases, utilization, params)
    client.force_login(staff_user)
    url = reverse("core:case_list")

    for number, rows in enumerate(expected, start=1):
        page = client.get(url, {**params, "page": number}).context["cases"]
        assert page.paginator.count == sum(map(len, expected)), (params, number)
        assert page.paginator.num_pages == len(expected), (params, number)
        assert [case.title for case in page] == [case.title for case in rows], (params, number)
        assert all(case.list_time_budget is not None for case in page if case.pk in utilization)


def test_budget_order_loads_only_the_cases_of_the_shown_page(
    client, staff_user, client_identified, settings_obj, doc_type_contact
):
    from django.db.models.signals import post_init

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    _budget_world(staff_user.facility, client_identified, doc_type_contact)
    client.force_login(staff_user)
    loaded = []

    def count(sender, instance, **kwargs):
        loaded.append(instance.pk)

    post_init.connect(count, sender=Case)
    try:
        response = client.get(reverse("core:case_list"), {"budget_order": "desc"})
    finally:
        post_init.disconnect(count, sender=Case)

    assert len(response.context["cases"]) == 25
    assert len(loaded) <= 25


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


def test_case_leaving_the_list_between_sorting_and_loading_is_left_out(
    monkeypatch, client, staff_user, client_identified, settings_obj, doc_type_contact
):
    from django.db.models.query import QuerySet

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    cases, utilization = _budget_world(staff_user.facility, client_identified, doc_type_contact)
    first_page = _expected_pages(cases, utilization, {"budget_order": "desc"})[0]
    gone = first_page[3]
    in_bulk = QuerySet.in_bulk

    def without_the_gone_case(self, *args, **kwargs):
        # The case is deleted or its person revoked after the keys were sorted.
        loaded = in_bulk(self, *args, **kwargs)
        if self.model is Case:
            loaded.pop(gone.pk, None)
        return loaded

    monkeypatch.setattr(QuerySet, "in_bulk", without_the_gone_case)
    client.force_login(staff_user)

    response = client.get(reverse("core:case_list"), {"budget_order": "desc"})

    assert response.status_code == 200
    assert [case.title for case in response.context["cases"]] == [case.title for case in first_page if case != gone]


def _duration_template(document_type, name, *, sensitivity=""):
    template = FieldTemplate.objects.create(
        facility=document_type.facility,
        name=name,
        field_type=FieldTemplate.FieldType.NUMBER,
        report_key="dauer_minuten",
        sensitivity=sensitivity,
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=template)
    return template.slug


def test_list_budgets_read_each_type_duration_like_the_stored_field_content(
    facility, staff_user, lead_user, client_identified, doc_type_contact, _encryption_key
):
    from core.services.case.time_budget import case_time_budgets
    from core.services.file_vault.encryption import encrypt_field

    counseling = DocumentType.objects.create(facility=facility, name="Beratung")
    counseling_slug = _duration_template(counseling, "Dauer Beratung")
    ambiguous = DocumentType.objects.create(facility=facility, name="Doppelt")
    ambiguous_slug = _duration_template(ambiguous, "Dauer eins")
    _duration_template(ambiguous, "Dauer zwei")
    confidential_field = DocumentType.objects.create(facility=facility, name="Vertrauliches Feld")
    confidential_slug = _duration_template(confidential_field, "Dauer vertraulich", sensitivity="high")
    high = DocumentType.objects.create(facility=facility, name="Hoch", sensitivity=DocumentType.Sensitivity.HIGH)
    high_slug = _duration_template(high, "Dauer hoch", sensitivity="high")
    contacts = {
        "mixed": [
            (doc_type_contact, {"dauer": 30}, True),
            (doc_type_contact, {"dauer": "15"}, False),
            (doc_type_contact, {"dauer": encrypt_field(20)}, False),
            (doc_type_contact, {"dauer": encrypt_field("8")}, False),
            (doc_type_contact, {"dauer": 12.5}, True),
            (doc_type_contact, {"dauer": "abc"}, True),
            (doc_type_contact, {"dauer": True}, False),
            (doc_type_contact, {"dauer": -5}, False),
            (doc_type_contact, {"dauer": None}, False),
            (doc_type_contact, {"dauer": 10**400}, False),
            (doc_type_contact, {}, False),
            (doc_type_contact, {counseling_slug: 7}, False),
        ],
        "types": [
            (counseling, {counseling_slug: 25, "dauer": 999}, True),
            (ambiguous, {ambiguous_slug: 10}, True),
            (confidential_field, {confidential_slug: 40}, True),
            (high, {high_slug: 50}, False),
        ],
        "empty": [],
    }
    cases = {}
    for title, rows in contacts.items():
        cases[title] = Case.objects.create(
            facility=facility, client=client_identified, title=title, time_budget_minutes=60
        )
        for document_type, data, billable in rows:
            Event.objects.create(
                facility=facility,
                case=cases[title],
                client=client_identified,
                document_type=document_type,
                occurred_at=timezone.now(),
                data_json=data,
                is_billable=billable,
            )
    plans = {case.pk: 60 for case in cases.values()}

    def summary(user):
        budgets = case_time_budgets(facility.pk, user, plans)
        return {
            title: (budget.used, budget.billable, budget.contacts, budget.missing, budget.has_duration_field)
            for title, budget in ((title, budgets[case.pk]) for title, case in cases.items())
        }

    # used = 30 + 15 + 20 + 8 + 12.5; billable = 30 + 12.5; seven contacts carry no usable duration.
    mixed = (85.5, 42.5, 12, 7, True)
    assert summary(staff_user) == {
        "mixed": mixed,
        # Staff sees neither the high type nor the confidential field: 25 from counseling only.
        "types": (25, 25, 3, 2, True),
        "empty": (0, 0, 0, 0, True),
    }
    assert summary(lead_user) == {
        "mixed": mixed,
        "types": (115, 65, 4, 1, True),
        "empty": (0, 0, 0, 0, True),
    }


def test_list_and_case_file_agree_for_a_duration_slug_of_digits(facility, staff_user, client_identified):
    from core.services.case.time_budget import case_time_budget, case_time_budgets

    kind = DocumentType.objects.create(facility=facility, name="Kurzkontakt")
    slug = _duration_template(kind, "90")
    assert slug == "90"
    case = Case.objects.create(facility=facility, client=client_identified, title="Ziffern", time_budget_minutes=60)
    for minutes in (20, 25):
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=kind,
            occurred_at=timezone.now(),
            data_json={slug: minutes},
        )

    listed = case_time_budgets(facility.pk, staff_user, {case.pk: 60})[case.pk]
    case_file = case_time_budget(case, staff_user)

    assert (case_file.used, case_file.missing) == (45, 0)
    assert (listed.used, listed.contacts, listed.missing) == (case_file.used, case_file.contacts, case_file.missing)


def test_list_budgets_read_only_the_duration_value(facility, staff_user, case_open, doc_type_contact):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.services.case.time_budget import case_time_budgets

    with CaptureQueriesContext(connection) as queries:
        case_time_budgets(facility.pk, staff_user, {case_open.pk: 45})

    contact_query = queries.captured_queries[-1]["sql"]
    assert "core_event" in contact_query
    # Other fields of a contact can be long texts or encrypted values; the budget needs none of them.
    assert not re.search(r'"core_event"\."data_json"\s+AS\b', contact_query), contact_query


def test_absurd_stored_duration_does_not_break_the_case_list(
    client, staff_user, client_identified, settings_obj, doc_type_contact
):
    facility = staff_user.facility
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    case = Case.objects.create(facility=facility, client=client_identified, title="Riesig", time_budget_minutes=1)
    for minutes in (10**400, 2):
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": minutes},
        )
    client.force_login(staff_user)
    url = reverse("core:case_list")

    for params in ({}, {"budget": "over"}, {"budget_order": "desc"}):
        response = client.get(url, params)
        assert response.status_code == 200, params
        assert list(response.context["cases"]) == [case], params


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
