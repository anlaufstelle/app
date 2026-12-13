"""Configured field groups must also work on read-only entity views."""

from html.parser import HTMLParser

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core.forms.dynamic import DynamicDataForm
from core.models import (
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    Episode,
    Event,
    FieldGroup,
    FieldTemplate,
    WorkItem,
)
from core.services.dynamic_data import build_dynamic_data_context
from core.services.events.context import build_event_detail_context

pytestmark = pytest.mark.django_db


class GroupParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.groups = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "data-field-group" in attrs:
            self.groups.append((tag, attrs))


@pytest.fixture(params=["client", "event", "case", "episode", "workitem"])
def grouped_record(request, facility, staff_user, client_identified):
    kind = request.param
    doc = DocumentType.objects.create(facility=facility, name="Gruppierter Typ", entity_type=kind)
    collapsible = FieldGroup.objects.create(
        document_type=doc, name="Klappbare Details", sort_order=1, is_collapsible=True
    )
    fixed = FieldGroup.objects.create(document_type=doc, name="Feste Details", sort_order=3, is_collapsible=False)
    empty = FieldGroup.objects.create(document_type=doc, name="Leere Gruppe", sort_order=5, is_collapsible=True)
    data = {}
    for slug, label, group, position, value in [
        ("first", "Erstes Feld", None, 0, "Wert vorne"),
        ("inner-last", "Inneres letztes Feld", collapsible, 1, "Wert innen hinten"),
        ("inner-first", "Inneres erstes Feld", collapsible, 0, "Wert innen vorne"),
        ("middle", "Mittleres Feld", None, 2, "Wert dazwischen"),
        ("fixed", "Festes Feld", fixed, 0, "Wert fest"),
        ("last", "Letztes Feld", None, 4, "Wert hinten"),
        ("missing", "Nicht erfasst", empty, 0, None),
    ]:
        field = FieldTemplate.objects.create(
            facility=facility, name=label, slug=slug, field_type=FieldTemplate.FieldType.TEXT
        )
        DocumentTypeField.objects.create(
            document_type=doc, field_template=field, field_group=group, sort_order=position
        )
        if value is not None:
            data[slug] = value
    kwargs = {"document_type": doc, "data_json": data, "created_by": staff_user}
    if kind == "client":
        record = Client.objects.create(facility=facility, pseudonym="Gruppierte Person", **kwargs)
    elif kind == "event":
        record = Event.objects.create(facility=facility, occurred_at=timezone.now(), **kwargs)
    elif kind == "workitem":
        record = WorkItem.objects.create(facility=facility, title="Gruppierte Aufgabe", **kwargs)
    else:
        case = Case.objects.create(
            facility=facility,
            client=client_identified,
            title="Gruppierter Fall",
            created_by=staff_user,
            **({"document_type": doc, "data_json": data} if kind == "case" else {}),
        )
        record = (
            case
            if kind == "case"
            else Episode.objects.create(
                case=case, title="Gruppierte Episode", started_at=timezone.localdate(), **kwargs
            )
        )
    return kind, record, collapsible, fixed


def test_detail_views_render_configured_groups(client, admin_user, grouped_record):
    kind, record, collapsible, fixed = grouped_record
    client.force_login(admin_user)
    name, pk = ("case_detail", record.case_id) if kind == "episode" else (f"{kind}_detail", record.pk)
    response = client.get(reverse(f"core:{name}", kwargs={"pk": pk}))
    assert response.status_code == 200
    html = response.content.decode()
    groups = GroupParser(html).groups
    # Refs #3203: the case file shows its groups as rows of the card "Falldaten";
    # a collapsible row has its own toggle, open on load, instead of <details open>.
    assert [(tag, attrs["data-field-group"]) for tag, attrs in groups] == [
        ("section" if kind == "case" else "details", str(collapsible.pk)),
        ("section", str(fixed.pk)),
    ]
    if kind == "case":
        assert groups[0][1]["x-data"] == "collapsibleGroup"
        assert (
            f'aria-expanded="true" :aria-expanded="ariaExpanded" aria-controls="case-field-group-{collapsible.pk}"'
            in html
        )
        assert f'id="case-field-group-{collapsible.pk}"' in html
    else:
        assert "open" in groups[0][1]
    assert "Klappbare Details" in html and "Feste Details" in html
    assert "Leere Gruppe" not in html
    ordered_values = [
        "Wert vorne",
        "Wert innen vorne",
        "Wert innen hinten",
        "Wert dazwischen",
        "Wert fest",
        "Wert hinten",
    ]
    positions = [html.index(value) for value in ordered_values]
    assert positions == sorted(positions)
    assert all(html.count(value) == 1 for value in ordered_values)


def test_context_preserves_flat_fields_and_group_membership(admin_user, grouped_record):
    kind, record, collapsible, fixed = grouped_record
    if kind == "event":
        context = build_event_detail_context(record, admin_user)
        fields, blocks = context["fields_display"], context["fields_display_blocks"]
    else:
        context = build_dynamic_data_context(record.document_type, record.data_json, admin_user)
        fields, blocks = context["dynamic_fields"], context["dynamic_field_blocks"]
    assert [block["group"].pk if block["group"] else None for block in blocks] == [
        None,
        collapsible.pk,
        None,
        fixed.pk,
        None,
    ]
    assert [field for block in blocks for field in block["fields"]] == fields
    assert [field["value"] for field in blocks[1]["fields"]] == ["Wert innen vorne", "Wert innen hinten"]


def test_hidden_document_type_does_not_expose_group_names(staff_user, grouped_record):
    _kind, record, _collapsible, _fixed = grouped_record
    record.document_type.sensitivity = DocumentType.Sensitivity.HIGH
    context = build_dynamic_data_context(record.document_type, record.data_json, staff_user)
    html = render_to_string("core/partials/dynamic_data_display.html", context)
    assert "Klappbare Details" not in html and "Wert innen" not in html


def test_editor_still_renders_collapsible_groups(grouped_record, facility):
    _kind, record, _collapsible, _fixed = grouped_record
    form = DynamicDataForm(document_type=record.document_type, facility=facility, initial_data=record.data_json)
    html = render_to_string("core/partials/dynamic_fields.html", {"data_form": form})
    assert html.count('x-data="collapsibleGroup"') == 2
    assert html.count('@click="toggle"') == 2
    assert "Klappbare Details" in html and "Feste Details" in html
    assert html.index("Wert innen vorne") < html.index("Wert innen hinten")


def test_grouped_display_keeps_restricted_values_hidden(assistant_user, grouped_record):
    kind, record, _collapsible, _fixed = grouped_record
    field = FieldTemplate.objects.get(facility_id=record.document_type.facility_id, slug="inner-first")
    field.sensitivity = DocumentType.Sensitivity.ELEVATED
    field.save(update_fields=["sensitivity"])
    if kind == "event":
        context = build_event_detail_context(record, assistant_user)
        blocks = context["fields_display_blocks"]
    else:
        context = build_dynamic_data_context(record.document_type, record.data_json, assistant_user)
        blocks = context["dynamic_field_blocks"]
    restricted = blocks[1]["fields"][0]
    assert restricted["restricted"] is True
    assert str(restricted["value"]) == "[Eingeschränkt]"
    assert not any(field.get("value") == "Wert innen vorne" for block in blocks for field in block["fields"])


def test_orphan_fields_remain_visible_and_outside_configured_groups(admin_user, grouped_record):
    kind, record, _collapsible, _fixed = grouped_record
    record.data_json["orphan-test"] = "Aufbewahrter Altwert"
    if kind == "event":
        context = build_event_detail_context(record, admin_user)
        assert context["fields_display"][-1]["orphaned"] is True
        assert context["fields_display_blocks"][-1]["group"] is None
        assert context["fields_display_blocks"][-1]["fields"][-1]["value"] == "Aufbewahrter Altwert"
    else:
        context = build_dynamic_data_context(record.document_type, record.data_json, admin_user)
        html = render_to_string("core/partials/dynamic_data_display.html", context)
        assert "Aufbewahrter Altwert" in html and "dynamic-orphan-section" in html
