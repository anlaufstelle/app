"""A field filter whose upper bound lies below its lower one never widens a list (Refs #3354).

It follows the period of the lists: both bounds stay in the filter and in its chip, no record
matches, and the condition cannot be saved as a filter.
"""

from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.knowledge import save_article
from core.services.list_columns import save_columns
from core.services.saved_list_filters import make_definition, restore_definition

pytestmark = pytest.mark.django_db

NEEDS_ADJUSTMENT = "Dieser Filter muss angepasst werden."
BOUNDS = {
    "number": {"lower": (".min", "5"), "upper": (".max", "2"), "values": [1, 2, 3, 5, 6]},
    "date": {
        "lower": (".from", "2026-06-21"),
        "upper": (".to", "2026-06-20"),
        "values": ["2026-06-19", "2026-06-20", "2026-06-21", "2026-06-22"],
    },
}
kinds = pytest.mark.parametrize("kind", list(BOUNDS))


def _reversed(kind, field, prefix="f."):
    return {prefix + field.slug + suffix: value for suffix, value in (BOUNDS[kind]["lower"], BOUNDS[kind]["upper"])}


def _type(facility, kind, entity_type):
    document_type = DocumentType.objects.create(facility=facility, name=f"Type {entity_type}", entity_type=entity_type)
    field = FieldTemplate.objects.create(facility=facility, name=f"Bound {entity_type}", field_type=kind)
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    return document_type, field


@pytest.fixture
def events(facility, staff_user, client_identified):
    """One contact of the person on each side of the bounds and on both of them, one without a value."""

    def create(kind):
        document_type, field = _type(facility, kind, DocumentType.EntityType.EVENT)
        for data in [{field.slug: value} for value in BOUNDS[kind]["values"]] + [{}]:
            Event.objects.create(
                facility=facility,
                client=client_identified,
                document_type=document_type,
                data_json=data,
                occurred_at=timezone.now(),
                created_by=staff_user,
            )
        return document_type, field

    return create


@kinds
@pytest.mark.parametrize("or_empty", [False, True], ids=["bounds", "bounds-or-empty"])
def test_reversed_bounds_open_an_empty_event_list_that_names_them(client, staff_user, events, kind, or_empty):
    document_type, field = events(kind)
    bounds = _reversed(kind, field)
    params = {"doc_type": str(document_type.pk), **bounds, **({f"f.{field.slug}": "-"} if or_empty else {})}
    client.force_login(staff_user)

    response = client.get(reverse("core:event_list"), params)

    assert list(response.context["events"]) == []
    assert {key: response.context["filters"].get(key) for key in bounds} == bounds
    chip = next(chip for chip in response.context["active_filters"] if chip["key"].startswith("f."))
    assert all(value in chip["text"] for value in bounds.values())
    without = client.get(chip["remove_url"])
    assert len(without.context["events"]) == len(BOUNDS[kind]["values"]) + 1
    page = response.content.decode()
    assert all(f'name="{key}"' in page and f'value="{value}"' in page for key, value in bounds.items())


@kinds
def test_equal_bounds_are_not_reversed(client, staff_user, events, kind):
    document_type, field = events(kind)
    (low, value), (high, _upper) = BOUNDS[kind]["lower"], BOUNDS[kind]["upper"]
    params = {f"f.{field.slug}{low}": value, f"f.{field.slug}{high}": value}
    client.force_login(staff_user)

    response = client.get(reverse("core:event_list"), {"doc_type": str(document_type.pk), **params})

    shown = Event.objects.filter(pk__in=[event.pk for event in response.context["events"]])
    assert [str(event.data_json[field.slug]) for event in shown] == [value]
    assert make_definition("events", {"doc_type": str(document_type.pk), **params}, document_type.facility, staff_user)


def test_numbers_are_compared_as_numbers(client, staff_user, events):
    """As text, 10 would lie before 2."""
    document_type, field = events("number")
    client.force_login(staff_user)

    response = client.get(
        reverse("core:event_list"),
        {"doc_type": str(document_type.pk), f"f.{field.slug}.min": "2", f"f.{field.slug}.max": "10"},
    )

    assert len(response.context["events"]) == 4


@kinds
@pytest.mark.parametrize("negative", [{}, {"e.not": "1"}], ids=["with-contact", "without-contact"])
@pytest.mark.parametrize(("rows", "related"), [("clients", "client"), ("cases", "case")])
def test_reversed_contact_bounds_open_an_empty_person_and_case_list(
    client, staff_user, case_open, events, kind, rows, related, negative
):
    """Without a matching contact would be true for everyone, so the negation stays empty too."""
    document_type, field = events(kind)
    client.force_login(staff_user)
    url = reverse(f"core:{related}_list")
    assert len(client.get(url).context[rows]) == 1
    bounds = _reversed(kind, field, "e.f.")

    response = client.get(url, {"e.doc_type": str(document_type.pk), **bounds, **negative})

    assert list(response.context[rows]) == []
    chip = next(chip for chip in response.context["active_filters"] if chip["key"].startswith("e.f."))
    assert all(value in chip["label"] for value in bounds.values())


@kinds
@pytest.mark.parametrize(
    ("rows", "model", "entity_type"),
    [("clients", Client, DocumentType.EntityType.CLIENT), ("cases", Case, DocumentType.EntityType.CASE)],
)
def test_reversed_bounds_of_the_own_type_open_an_empty_person_and_case_list(
    client, facility, staff_user, case_open, kind, rows, model, entity_type
):
    document_type, field = _type(facility, kind, entity_type)
    model.objects.update(document_type=document_type, data_json={field.slug: BOUNDS[kind]["values"][0]})
    client.force_login(staff_user)
    url = reverse(f"core:{entity_type}_list")
    assert len(client.get(url, {"doc_type": str(document_type.pk)}).context[rows]) == 1

    response = client.get(url, {"doc_type": str(document_type.pk), **_reversed(kind, field)})

    assert list(response.context[rows]) == []
    assert any(chip["key"].startswith("f.") for chip in response.context["active_filters"])


@pytest.fixture
def article_field(facility, lead_user):
    """The priority of one article, kept in the default type of the articles."""

    def create(kind):
        values = {"artikel-kategorie": "ablaeufe", "artikel-inhalt": "Text", "artikel-titel": "Anleitung"}
        article = save_article(facility, lead_user, values)
        field = FieldTemplate.objects.create(facility=facility, name="Article bound", field_type=kind)
        DocumentTypeField.objects.create(document_type=article.document_type, field_template=field)
        return article, field

    return create


@kinds
def test_reversed_bounds_open_an_empty_editorial_list(client, lead_user, article_field, kind):
    article, field = article_field(kind)
    client.force_login(lead_user)
    url = reverse("core:knowledge_editorial")
    assert list(client.get(url).context["page"]) == [article]

    response = client.get(url, _reversed(kind, field))

    assert list(response.context["page"]) == []
    assert any(chip["key"].startswith("f.") for chip in response.context["active_filters"])
    with pytest.raises(ValidationError, match=NEEDS_ADJUSTMENT):
        make_definition("knowledge", _reversed(kind, field), article.facility, lead_user)


@kinds
@pytest.mark.parametrize(
    ("list_kind", "route", "type_key", "prefix"),
    [
        ("events", "event_list", "doc_type", "f."),
        ("clients", "client_list", "e.doc_type", "e.f."),
        ("cases", "case_list", "e.doc_type", "e.f."),
    ],
)
def test_reversed_bounds_are_not_saved(client, facility, staff_user, events, kind, list_kind, route, type_key, prefix):
    """Saving is refused like for a reversed period; the way back keeps the bounds."""
    document_type, field = events(kind)
    params = {type_key: str(document_type.pk), **_reversed(kind, field, prefix)}
    with pytest.raises(ValidationError, match=NEEDS_ADJUSTMENT):
        make_definition(list_kind, params, facility, staff_user)
    conditions = {suffix: value for suffix, value in (BOUNDS[kind]["lower"], BOUNDS[kind]["upper"])}
    stored = {
        "version": 1,
        "params": {type_key: str(document_type.pk)},
        "fields": [{"prefix": prefix, "id": str(field.pk), "type": kind, "conditions": conditions}],
    }
    assert not restore_definition(stored, list_kind, facility, staff_user)[1]
    client.force_login(staff_user)

    response = client.get(
        reverse("core:saved_filter_create", kwargs={"list_kind": list_kind}) + "?" + urlencode(params)
    )

    assert response.context["error"] == NEEDS_ADJUSTMENT
    back = urlsplit(response.context["back_url"])
    assert back.path == reverse(f"core:{route}")
    assert {key: values[0] for key, values in parse_qs(back.query).items()} == params


@pytest.mark.parametrize("unusable", ["2026-02-30", "bogus"])
def test_an_unusable_bound_is_still_left_out(client, staff_user, events, unusable):
    document_type, field = events("date")
    client.force_login(staff_user)

    response = client.get(
        reverse("core:event_list"), {"doc_type": str(document_type.pk), f"f.{field.slug}.from": unusable}
    )

    assert not any(key.startswith("f.") for key in response.context["filters"])
    assert len(response.context["events"]) == len(BOUNDS["date"]["values"]) + 1


REASONS = {"number": "Der Bis-Wert ist kleiner als der Von-Wert.", "date": "Das Bis-Datum liegt vor dem Von-Datum."}
NOTHING_FOUND = {
    "client": ("Keine Person gefunden.", "Keine Personen gefunden", "Keine Einträge gefunden."),
    "case": ("Kein Fall gefunden.", "Keine Fälle gefunden", "Keine Einträge gefunden."),
}


@kinds
@pytest.mark.parametrize("own_columns", [False, True], ids=["default-table", "own-columns"])
@pytest.mark.parametrize("condition", ["own", "contact", "without-contact", "both"])
@pytest.mark.parametrize("related", ["client", "case"])
def test_the_person_and_case_list_name_the_reason(
    client, facility, staff_user, case_open, events, kind, related, condition, own_columns
):
    """In the status line and in the list, each once, also when both conditions are reversed (Refs #3354)."""
    own_type, own_field = _type(facility, kind, related)
    contact_type, contact_field = events(kind)
    own = {"doc_type": str(own_type.pk), **_reversed(kind, own_field)}
    contact = {"e.doc_type": str(contact_type.pk), **_reversed(kind, contact_field, "e.f.")}
    params = {
        "own": own,
        "contact": contact,
        "without-contact": {**contact, "e.not": "1"},
        "both": {**own, **contact},
    }[condition]
    if own_columns:
        column = {"client": "own:base:age", "case": "own:base:status"}[related]
        save_columns(facility, staff_user, f"{related}s", [column], preference_id=None, revision=0)
    client.force_login(staff_user)

    response = client.get(reverse(f"core:{related}_list"), params, headers={"hx-request": "true"})

    page = response.content.decode()
    assert list(response.context[f"{related}s"]) == []
    assert response.context["empty_list_reasons"] == [REASONS[kind]]
    assert page.count(REASONS[kind]) == 2
    assert not any(text in page for text in NOTHING_FOUND[related])


EDITORIAL_NOTHING_FOUND = ("Keine passenden Artikel gefunden.", "Es gibt noch keine Artikel.")


@pytest.mark.parametrize("own_columns", [False, True], ids=["default-table", "own-columns"])
@pytest.mark.parametrize("condition", ["days", "date-field", "number-field", "days-and-date-field"])
def test_the_editorial_list_names_the_reason(client, facility, lead_user, article_field, condition, own_columns):
    """In the status line and in the list, each once, like the person and the case list (Refs #3354)."""
    kind = "number" if condition == "number-field" else "date"
    _article, field = article_field(kind)
    params = {}
    if condition != "days":
        params |= _reversed(kind, field)
    if condition.startswith("days"):
        params |= {"date_from": "2026-06-21", "date_to": "2026-06-20"}
    if own_columns:
        save_columns(facility, lead_user, "knowledge", ["own:base:status"], preference_id=None, revision=0)
    client.force_login(lead_user)

    response = client.get(reverse("core:knowledge_editorial"), params, headers={"hx-request": "true"})

    page = response.content.decode()
    assert list(response.context["page"]) == []
    assert response.context["empty_list_reasons"] == [REASONS[kind]]
    assert page.count(REASONS[kind]) == 2
    assert not any(text in page for text in EDITORIAL_NOTHING_FOUND)


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"q": "nothing-like-this"}, EDITORIAL_NOTHING_FOUND[0]),
        ({"date_from": "2020-06-20", "date_to": "2020-06-20"}, EDITORIAL_NOTHING_FOUND[0]),
        ({"date_from": "2020-06-20", "date_to": "2020-06-21"}, EDITORIAL_NOTHING_FOUND[0]),
    ],
    ids=["search", "equal-days", "days-in-order"],
)
def test_an_editorial_list_empty_for_another_cause_names_no_reason(client, lead_user, article_field, params, message):
    article_field("date")
    client.force_login(lead_user)

    response = client.get(reverse("core:knowledge_editorial"), params)

    page = response.content.decode()
    assert list(response.context["page"]) == []
    assert message in page
    assert not any(reason in page for reason in REASONS.values())
