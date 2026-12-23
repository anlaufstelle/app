"""An empty event list says that the end lies before the start, like the activity list (Refs #3354)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate, PersonalListColumns

pytestmark = pytest.mark.django_db

REVERSED_DAYS = "Das Bis-Datum liegt vor dem Von-Datum."
REVERSED_NUMBERS = "Der Bis-Wert ist kleiner als der Von-Wert."
NOTHING_FOUND = ("Keine Ereignisse gefunden.", "Keine Einträge gefunden.")
PERIOD = {"date_from": "2026-06-21", "date_to": "2026-06-20"}


@pytest.fixture
def params(facility, staff_user):
    document_type = DocumentType.objects.create(facility=facility, name="Bounded")
    slugs = {}
    for kind in ("number", "date"):
        field = FieldTemplate.objects.create(facility=facility, name=f"Bound {kind}", field_type=kind)
        DocumentTypeField.objects.create(document_type=document_type, field_template=field)
        slugs[kind] = field.slug
    Event.objects.create(
        facility=facility, document_type=document_type, occurred_at=timezone.now(), created_by=staff_user
    )
    base = {"doc_type": str(document_type.pk)}
    days = {f"f.{slugs['date']}.from": "2026-06-21", f"f.{slugs['date']}.to": "2026-06-20"}
    numbers = {f"f.{slugs['number']}.min": "5", f"f.{slugs['number']}.max": "2"}
    return {
        "period": PERIOD,
        "date field": base | days,
        "number field": base | numbers,
        "both": PERIOD | base | numbers,
        "no match": base | {f"f.{slugs['number']}.min": "5"},
    }


@pytest.mark.parametrize("own_columns", [False, True], ids=["feed", "own columns"])
@pytest.mark.parametrize("htmx", [{}, {"HTTP_HX_REQUEST": "true"}], ids=["page", "partial"])
@pytest.mark.parametrize(
    ("condition", "reasons"),
    [
        ("period", [REVERSED_DAYS]),
        ("date field", [REVERSED_DAYS]),
        ("number field", [REVERSED_NUMBERS]),
        ("both", [REVERSED_DAYS, REVERSED_NUMBERS]),
        ("no match", []),
    ],
)
def test_the_list_and_its_status_name_the_reason(
    client, facility, staff_user, params, condition, reasons, htmx, own_columns
):
    if own_columns:
        PersonalListColumns.objects.create(
            facility=facility, owner=staff_user, list_kind="events", columns=["event:base:occurred_at"]
        )
    client.force_login(staff_user)

    response = client.get(reverse("core:event_list"), params[condition], **htmx)

    page = response.content.decode()
    assert list(response.context["events"]) == []
    assert response.context["list_columns"]["customized"] is own_columns
    for reason in (REVERSED_DAYS, REVERSED_NUMBERS):
        # Once in the list and once in the status a screen reader reads out.
        assert page.count(reason) == (2 if reason in reasons else 0), reason
    assert any(text in page for text in NOTHING_FOUND) is not bool(reasons)


def test_the_wording_is_the_one_of_the_activity_list(client, staff_user):
    client.force_login(staff_user)

    pages = [client.get(reverse(f"core:{route}"), PERIOD).content.decode() for route in ("event_list", "activity_list")]

    assert [page.count(REVERSED_DAYS) for page in pages] == [2, 2]


def test_a_list_with_entries_names_no_reason(client, staff_user, params):
    client.force_login(staff_user)

    response = client.get(reverse("core:event_list"))

    assert len(response.context["events"]) == 1
    assert REVERSED_DAYS not in response.content.decode()
