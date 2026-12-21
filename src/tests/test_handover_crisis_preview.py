"""Crisis highlights in the handover get preview, toggle and link like bans.

Refs #3362: ``_collect_highlights`` passes crisis events with type ``crisis``
to the shared feed enrichment, which only handled ``event`` and ``ban``. The
crisis highlight therefore rendered without preview fields, without the
expand toggle and without the link to the entry.
"""

from __future__ import annotations

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.case import build_handover_summary

NORMAL_VALUE = "ruhig-3362"
ELEVATED_VALUE = "vertraulich-3362"


def _field(facility, name, slug, sensitivity=""):
    return FieldTemplate.objects.create(
        facility=facility,
        name=name,
        slug=slug,
        field_type=FieldTemplate.FieldType.TEXT,
        sensitivity=sensitivity,
    )


def _doc_type(facility, name, system_type, fields):
    kwargs = {"facility": facility, "name": name, "system_type": system_type}
    if system_type == DocumentType.SystemType.BAN:
        kwargs["min_contact_stage"] = "identified"
    doc_type = DocumentType.objects.create(**kwargs)
    for order, ft in enumerate(fields):
        DocumentTypeField.objects.create(document_type=doc_type, field_template=ft, sort_order=order)
    return doc_type


def _event(facility, doc_type, client, user, data):
    return Event.objects.create(
        facility=facility,
        client=client,
        document_type=doc_type,
        occurred_at=timezone.now(),
        data_json=data,
        created_by=user,
    )


@pytest.fixture
def setup(facility, staff_user, client_identified):
    lage = _field(facility, "Lage", "lage-3362")
    hintergrund = _field(facility, "Hintergrund", "hintergrund-3362", DocumentType.Sensitivity.ELEVATED)
    dt_crisis = _doc_type(facility, "Krise", DocumentType.SystemType.CRISIS, [lage, hintergrund])
    dt_ban = _doc_type(facility, "Verbot", DocumentType.SystemType.BAN, [lage])
    crisis = _event(
        facility,
        dt_crisis,
        client_identified,
        staff_user,
        {"lage-3362": NORMAL_VALUE, "hintergrund-3362": ELEVATED_VALUE},
    )
    crisis_elevated_only = _event(
        facility, dt_crisis, client_identified, staff_user, {"hintergrund-3362": ELEVATED_VALUE}
    )
    ban = _event(facility, dt_ban, client_identified, staff_user, {"lage-3362": NORMAL_VALUE})
    return {"crisis": crisis, "crisis_elevated_only": crisis_elevated_only, "ban": ban}


def _render(facility, user):
    summary = build_handover_summary(facility, timezone.localdate(), None, user)
    return summary, render_to_string("core/handover/partials/_highlights.html", {"summary": summary})


def _highlight(summary, event):
    return next(h for h in summary["highlights"] if h["object"].pk == event.pk)


@pytest.mark.django_db
class TestCrisisHighlightPreview:
    def test_crisis_and_ban_show_preview_toggle_and_link(self, facility, staff_user, setup):
        summary, html = _render(facility, staff_user)
        crisis, ban = setup["crisis"], setup["ban"]

        crisis_obj = _highlight(summary, crisis)["object"]
        assert [f["value"] for f in crisis_obj.preview_fields] == [NORMAL_VALUE, ELEVATED_VALUE]
        assert [f["label"] for f in crisis_obj.expanded_fields] == ["Lage", "Hintergrund"]

        for event in (crisis, ban):
            assert f'aria-controls="highlight-detail-{event.pk}"' in html
            assert f'id="highlight-detail-{event.pk}"' in html
            assert f'href="{reverse("core:event_detail", args=[event.pk])}"' in html
        assert f"Lage: {NORMAL_VALUE}" in html
        assert f"Hintergrund: {ELEVATED_VALUE}" in html

    def test_role_without_field_read_right_hides_fields_but_keeps_crisis_label(self, facility, assistant_user, setup):
        summary, html = _render(facility, assistant_user)
        crisis, elevated_only = setup["crisis"], setup["crisis_elevated_only"]

        crisis_obj = _highlight(summary, crisis)["object"]
        assert [f["label"] for f in crisis_obj.expanded_fields] == ["Lage"]
        assert _highlight(summary, elevated_only)["object"].expanded_fields == []

        assert ELEVATED_VALUE not in html
        assert "Hintergrund" not in html
        assert f"Lage: {NORMAL_VALUE}" in html
        assert f'aria-controls="highlight-detail-{crisis.pk}"' in html
        # Nothing readable: no toggle and no link, but still marked as crisis.
        assert f"highlight-detail-{elevated_only.pk}" not in html
        assert reverse("core:event_detail", args=[elevated_only.pk]) not in html
        assert html.count("Krisengespräch") == 2
