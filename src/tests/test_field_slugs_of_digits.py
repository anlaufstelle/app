"""A field slug made only of digits (``90``, ``2025``) is an object key of ``data_json``, never an array index."""

from types import SimpleNamespace

import pytest
from django.core.exceptions import FieldError
from django.db.models import Q
from django.db.models.lookups import IContains
from django.urls import reverse

from core.models import Case, Client, DocumentType, DocumentTypeField, FieldTemplate, PersonalListColumns
from core.services.json_keys import ObjectKey, ObjectKeyText

pytestmark = pytest.mark.django_db

SLUGS = {
    "digits": {
        "boolean": "10",
        "select": "20",
        "multi_select": "30",
        "number": "40",
        "date": "2025",
        "text": "50",
    },
    "letters": {
        "boolean": "freigabe",
        "select": "bereich",
        "multi_select": "themen",
        "number": "umfang",
        "date": "termin",
        "text": "notiz",
    },
}
OPTIONS = {
    "select": [
        {"slug": "arbeit", "label": "Arbeit"},
        {"slug": "wohnen", "label": "Wohnen"},
        {"slug": "freizeit", "label": "Freizeit"},
    ],
    "multi_select": [
        {"slug": "sport", "label": "Sport"},
        {"slug": "kunst", "label": "Kunst"},
        {"slug": "musik", "label": "Musik"},
    ],
}
ROWS = {
    "A": {
        "boolean": True,
        "select": "arbeit",
        "multi_select": ["sport", "kunst"],
        "number": 2.5,
        "date": "2026-01-15",
        "text": "Alpha",
    },
    "B": {
        "boolean": False,
        "select": "wohnen",
        "multi_select": ["kunst"],
        "number": 7,
        "date": "2026-03-01",
        "text": "Bravo",
    },
    "C": {},
    "D": {"boolean": None, "select": "", "multi_select": [], "number": None, "date": "", "text": ""},
}


@pytest.fixture(params=["digits", "letters"])
def world(request, facility, staff_user, client_identified):
    slugs = SLUGS[request.param]
    document_type = DocumentType.objects.create(
        facility=facility, name="Schluesselfall", entity_type=DocumentType.EntityType.CASE
    )
    fields = {}
    for kind, slug in slugs.items():
        fields[kind] = FieldTemplate.objects.create(
            facility=facility,
            name=f"Feld {kind}",
            slug=slug,
            field_type=kind,
            is_encrypted=False,
            sensitivity=DocumentType.Sensitivity.NORMAL,
            options_json=OPTIONS.get(kind, []),
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=fields[kind])
    for title, values in ROWS.items():
        Case.objects.create(
            facility=facility,
            created_by=staff_user,
            client=client_identified,
            document_type=document_type,
            title=title,
            data_json={slugs[kind]: value for kind, value in values.items()},
        )
    return SimpleNamespace(document_type=document_type, slugs=slugs, fields=fields)


def _titles(response):
    assert response.status_code == 200
    return [case.title for case in response.context["cases"]]


@pytest.mark.parametrize(
    ("condition", "expected"),
    [
        ({"boolean": "1"}, {"A"}),
        ({"boolean": "0"}, {"B", "C", "D"}),
        ({"select": "arbeit"}, {"A"}),
        ({"select": ["arbeit", "wohnen"]}, {"A", "B"}),
        ({"select": "-"}, {"C", "D"}),
        ({"select.not": "-"}, {"A", "B"}),
        ({"select.not": "arbeit"}, {"B", "C", "D"}),
        ({"multi_select": "sport"}, {"A"}),
        ({"multi_select": ["sport", "kunst"]}, {"A", "B"}),
        ({"multi_select": "-"}, {"C", "D"}),
        ({"multi_select.not": "sport"}, {"B", "C", "D"}),
        ({"number.min": "2", "number.max": "5"}, {"A"}),
        ({"number.min": "5"}, {"B"}),
        ({"number": "-"}, {"C", "D"}),
        ({"number.not": "-"}, {"A", "B"}),
        ({"date.from": "2026-01-01", "date.to": "2026-01-31"}, {"A"}),
        ({"date": "-"}, {"C", "D"}),
        ({"date.not": "-"}, {"A", "B"}),
    ],
)
def test_field_filter_finds_exactly_the_matching_cases(client, staff_user, world, condition, expected):
    params = {"doc_type": str(world.document_type.pk)}
    for name, value in condition.items():
        kind, _, suffix = name.partition(".")
        params["f." + world.slugs[kind] + ("." + suffix if suffix else "")] = value
    client.force_login(staff_user)

    assert set(_titles(client.get(reverse("core:case_list"), params))) == expected


@pytest.mark.parametrize(
    ("kind", "ascending"),
    [
        ("number", ["A", "B"]),
        ("date", ["A", "B"]),
        ("text", ["A", "B"]),
        ("select", ["A", "B"]),
        ("boolean", ["B", "A"]),
    ],
)
def test_sorting_by_the_field_orders_values_and_puts_empty_ones_last(client, staff_user, world, kind, ascending):
    key = f"own:field:{world.fields[kind].pk}"
    client.force_login(staff_user)

    for direction, order in (("", ascending), ("-", ascending[::-1])):
        titles = _titles(client.get(reverse("core:case_list"), {"sort": direction + key}))
        assert titles[:2] == order, direction
        assert set(titles[2:]) == {"C", "D"}, direction


@pytest.mark.parametrize(
    ("kind", "shown"),
    [("number", "2.5"), ("date", "2026-01-15"), ("text", "Alpha"), ("select", "Arbeit"), ("boolean", "Ja")],
)
def test_list_column_shows_the_stored_value(client, facility, staff_user, world, kind, shown):
    key = f"own:field:{world.fields[kind].pk}"
    PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="cases", columns=["own:base:title", key]
    )
    client.force_login(staff_user)

    columns = client.get(reverse("core:case_list"), {"q": "A"}).context["list_columns"]
    row = next(row for row in columns["rows"] if row["object"].title == "A")
    cell = next(cell for column, cell in zip(columns["columns"], row["cells"], strict=True) if column["key"] == key)

    assert cell["state"] == "value"
    assert str(cell["value"]) == shown


@pytest.mark.parametrize("slug", ["60", "punkte"])
def test_person_field_in_the_case_list_is_sorted_and_shown(client, facility, staff_user, doc_type_client_profile, slug):
    field = FieldTemplate.objects.create(
        facility=facility,
        name="Punkte",
        slug=slug,
        field_type="number",
        is_encrypted=False,
        sensitivity=DocumentType.Sensitivity.NORMAL,
    )
    DocumentTypeField.objects.create(document_type=doc_type_client_profile, field_template=field)
    for title, points in (("Hoch", 12), ("Tief", 3), ("Leer", None)):
        person = Client.objects.create(
            facility=facility,
            pseudonym=f"Person {title}",
            document_type=doc_type_client_profile,
            data_json={} if points is None else {slug: points},
            created_by=staff_user,
        )
        Case.objects.create(facility=facility, created_by=staff_user, client=person, title=title)
    key = f"client:field:{field.pk}"
    PersonalListColumns.objects.create(
        facility=facility, owner=staff_user, list_kind="cases", columns=["own:base:title", key]
    )
    client.force_login(staff_user)

    for direction, order in (("", ["Tief", "Hoch", "Leer"]), ("-", ["Hoch", "Tief", "Leer"])):
        response = client.get(reverse("core:case_list"), {"sort": direction + key})
        assert _titles(response) == order, direction
    columns = response.context["list_columns"]
    shown = {
        row["object"].title: next(
            cell for column, cell in zip(columns["columns"], row["cells"], strict=True) if column["key"] == key
        )
        for row in columns["rows"]
    }
    assert {title: str(cell.get("value")) for title, cell in shown.items() if cell["state"] == "value"} == {
        "Hoch": "12",
        "Tief": "3",
    }


def _cases_with(facility, staff_user, client_identified, slug, values):
    for title, value in values.items():
        Case.objects.create(
            facility=facility,
            created_by=staff_user,
            client=client_identified,
            title=title,
            data_json={} if value is _MISSING else {slug: value},
        )


_MISSING = object()


@pytest.mark.parametrize("block", [ObjectKey, ObjectKeyText])
@pytest.mark.parametrize(
    ("lookup", "value"),
    [
        ("iexact", "x"),
        ("iexact", None),
        ("contains", "x"),
        ("icontains", "x"),
        ("startswith", "x"),
        ("istartswith", "x"),
        ("endswith", "x"),
        ("iendswith", "x"),
        ("regex", "x"),
        ("iregex", "x"),
        ("has_key", "x"),
        ("has_keys", ["x"]),
        ("has_any_keys", ["x"]),
        ("12", "x"),
        ("12__has_key", "x"),
    ],
)
def test_lookups_that_would_rebuild_the_key_are_refused(block, lookup, value):
    # Django builds these lookups from the key name again and would read "90" as an array index.
    with pytest.raises(FieldError, match="ObjectKeyText"):
        Case.objects.annotate(v=block("90", "data_json")).filter(**{"v__" + lookup: value})


@pytest.mark.parametrize("slug", ["90", "neunzig"])
@pytest.mark.parametrize(
    ("block", "lookup", "value", "expected"),
    [
        (ObjectKey, "exact", 5, {"fuenf"}),
        (ObjectKey, "exact", None, {"null"}),
        (ObjectKey, "in", [5, 12], {"fuenf", "zwoelf"}),
        (ObjectKey, "isnull", True, {"ohne"}),
        (ObjectKey, "isnull", False, {"fuenf", "zwoelf", "null"}),
        # jsonb orders null before numbers.
        (ObjectKey, "lt", 12, {"fuenf", "null"}),
        (ObjectKey, "lte", 5, {"fuenf", "null"}),
        (ObjectKey, "gt", 5, {"zwoelf"}),
        (ObjectKey, "gte", 12, {"zwoelf"}),
        (ObjectKeyText, "exact", "5", {"fuenf"}),
        (ObjectKeyText, "in", ["5", "12"], {"fuenf", "zwoelf"}),
        (ObjectKeyText, "isnull", True, {"ohne", "null"}),
        (ObjectKeyText, "isnull", False, {"fuenf", "zwoelf"}),
        # Text comparison: "12" sorts before "5".
        (ObjectKeyText, "lt", "5", {"zwoelf"}),
        (ObjectKeyText, "lte", "12", {"zwoelf"}),
        (ObjectKeyText, "gt", "12", {"fuenf"}),
        (ObjectKeyText, "gte", "5", {"fuenf"}),
    ],
)
def test_supported_lookups_read_the_key_as_object_key(
    facility, staff_user, client_identified, slug, block, lookup, value, expected
):
    _cases_with(
        facility, staff_user, client_identified, slug, {"fuenf": 5, "zwoelf": 12, "null": None, "ohne": _MISSING}
    )
    cases = Case.objects.annotate(v=block(slug, "data_json")).filter(**{"v__" + lookup: value})

    assert set(cases.values_list("title", flat=True)) == expected


@pytest.mark.parametrize("slug", ["90", "neunzig"])
def test_text_lookup_built_on_object_key_text_finds_the_value(facility, staff_user, client_identified, slug):
    _cases_with(
        facility, staff_user, client_identified, slug, {"treffer": "Text XY", "anderer": "ab", "ohne": _MISSING}
    )
    cases = Case.objects.filter(Q(IContains(ObjectKeyText(slug, "data_json"), "xy")))

    assert set(cases.values_list("title", flat=True)) == {"treffer"}
