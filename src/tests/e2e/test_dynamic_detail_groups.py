"""Configured detail groups remain independently operable (Refs #2909)."""

import json
import uuid
from textwrap import indent

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell, track_console_errors

pytestmark = pytest.mark.e2e


@pytest.fixture(params=["client", "event", "case", "episode", "workitem"])
def grouped_detail(request, e2e_env):
    """Create only disposable records in the worker's isolated E2E database."""
    kind = request.param
    prefix = f"E2E-Detailgruppe-{uuid.uuid4().hex[:8]}"
    code = f"""
import json
from django.urls import reverse
from django.utils import timezone
from core.models import (
    Case, Client, DocumentType, DocumentTypeField, Episode, Event,
    FieldGroup, FieldTemplate, User, WorkItem,
)
actor = User.objects.get(username="admin")
facility = actor.facility
kind = {kind!r}
prefix = {prefix!r}
doc = DocumentType.objects.create(facility=facility, name=prefix, entity_type=kind)
collapsible = FieldGroup.objects.create(document_type=doc, name="Klappbare Details", is_collapsible=True, sort_order=1)
fixed = FieldGroup.objects.create(document_type=doc, name="Feste Details", is_collapsible=False, sort_order=2)
data = {{}}
fields = []
for slug, group, position, value in [
    ("outside", None, 0, "Freier Vergleichswert"),
    ("inside", collapsible, 0, "Einklappbarer Vergleichswert"),
    ("fixed", fixed, 0, "Stets sichtbarer Vergleichswert"),
]:
    field = FieldTemplate.objects.create(facility=facility, name=prefix+" "+slug, field_type="text")
    fields.append(str(field.pk))
    DocumentTypeField.objects.create(document_type=doc, field_template=field, field_group=group, sort_order=position)
    data[field.slug] = value
parent = None
case = None
kwargs = {{"document_type":doc, "data_json":data, "created_by":actor}}
if kind == "client":
    record = Client.objects.create(facility=facility, pseudonym=prefix, **kwargs)
elif kind == "event":
    record = Event.objects.create(facility=facility, occurred_at=timezone.now(), **kwargs)
elif kind == "workitem":
    record = WorkItem.objects.create(facility=facility, title=prefix, **kwargs)
else:
    parent = Client.objects.create(facility=facility, pseudonym=prefix+" Person", created_by=actor)
    case = Case.objects.create(facility=facility, client=parent, title=prefix,
        **(kwargs if kind == "case" else {{"created_by":actor}}))
    record = case if kind == "case" else Episode.objects.create(
        case=case, title=prefix, started_at=timezone.localdate(), **kwargs)
name, pk = ("case_detail", case.pk) if kind == "episode" else (kind+"_detail", record.pk)
print("DETAIL_GROUP_RESULT="+json.dumps({{"url":reverse("core:"+name, kwargs={{"pk":pk}}),
    "kind":kind, "record":str(record.pk), "parent":str(parent.pk) if parent else None,
    "case":str(case.pk) if case else None, "doc":str(doc.pk), "fields":fields,
    "collapsible":str(collapsible.pk), "fixed":str(fixed.pk)}}))
"""
    code = "from django.db import transaction\nwith transaction.atomic():\n" + indent(code, "    ")
    lines = django_shell(e2e_env, code)
    result = json.loads(next(line.split("=", 1)[1] for line in lines if line.startswith("DETAIL_GROUP_RESULT=")))
    try:
        yield result
    finally:
        # No shared seed object is modified; children are removed before their
        # PROTECT-referenced configuration and temporary parent person.
        django_shell(
            e2e_env,
            f"""
from core.models import Case, Client, DocumentType, DocumentTypeField, Episode, Event, FieldTemplate, WorkItem
models = {{"client":Client,"event":Event,"case":Case,"episode":Episode,"workitem":WorkItem}}
models[{kind!r}].objects.filter(pk={result["record"]!r}).delete()
if {result["case"]!r}:
    Case.objects.filter(pk={result["case"]!r}).delete()
if {result["parent"]!r}:
    Client.objects.filter(pk={result["parent"]!r}).delete()
DocumentTypeField.objects.filter(document_type_id={result["doc"]!r}).delete()
DocumentType.objects.filter(pk={result["doc"]!r}).delete()
FieldTemplate.objects.filter(pk__in={result["fields"]!r}).delete()
""",
        )


@pytest.mark.parametrize("width", [1280, 390])
def test_detail_group_mouse_keyboard_and_independent_visibility(authenticated_page, base_url, grouped_detail, width):
    page = authenticated_page
    errors = track_console_errors(page)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(base_url + grouped_detail["url"], wait_until="domcontentloaded")
    detail = page
    if grouped_detail["kind"] == "episode":
        # Refs #3205: open the episode card before testing its own detail groups.
        episode_id = grouped_detail["record"]
        toggle = page.locator(f"#episode-{episode_id}-toggle")
        detail = page.locator(f"#episode-{episode_id}-body")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(detail).to_be_hidden()
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(detail).to_be_visible()
    if grouped_detail["kind"] == "case":
        # Refs #3203: the case file shows its groups as rows of the card "Falldaten",
        # a collapsible row with its own toggle button instead of <details>.
        group = detail.locator(f'section[data-field-group="{grouped_detail["collapsible"]}"]')
        summary = group.get_by_role("button", name="Klappbare Details")
    else:
        group = detail.locator(f'details[data-field-group="{grouped_detail["collapsible"]}"]')
        summary = group.locator("summary")
    value = group.get_by_text("Einklappbarer Vergleichswert", exact=True)
    fixed = detail.locator(f'section[data-field-group="{grouped_detail["fixed"]}"]')
    expect(value).to_be_visible()
    expect(fixed.get_by_text("Stets sichtbarer Vergleichswert", exact=True)).to_be_visible()
    summary.click()
    expect(value).to_be_hidden()
    expect(detail.get_by_text("Freier Vergleichswert", exact=True)).to_be_visible()
    expect(fixed.get_by_text("Stets sichtbarer Vergleichswert", exact=True)).to_be_visible()
    summary.press("Enter")
    expect(value).to_be_visible()
    summary.press("Space")
    expect(value).to_be_hidden()
    summary.click()
    expect(value).to_be_visible()
    assert errors == []
