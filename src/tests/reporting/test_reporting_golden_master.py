"""Pin the published outputs of all shipped reports across the protection move."""

import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import NAMESPACE_URL, uuid5

import pytest
import weasyprint
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone, translation

from core.models import Client, DocumentType, Event
from core.reporting import registry
from core.reporting.backends import example
from core.reporting.export import export_dataset
from core.views.statistics import build_report_panel_context

START = date(2026, 1, 1)
END = date(2026, 1, 20)
SMALL_MARGIN_DAY = date(2026, 1, 28)
CLOCK = datetime(2026, 2, 2, 12, tzinfo=UTC)
BASELINE = Path(__file__).with_name("reporting_golden_master.json")


@pytest.fixture
def report_world(facility):
    # One shared world covers a visible large group, a small group protected
    # together with its secondary cell, and a large group with one person.
    repeated_person = Client.objects.create(facility=facility, pseudonym="Repeat", age_cluster="18_26")
    groups = [
        ("A Small", "contact", 2, None),
        ("B Large", "counseling", 10, None),
        ("C Repeated person", "medical", 7, repeated_person),
    ]
    for name, key, size, person in groups:
        document_type = DocumentType.objects.create(
            pk=uuid5(NAMESPACE_URL, f"report-golden/{name}"), facility=facility, name=name, report_key=key
        )
        Event.objects.bulk_create(
            [
                Event(
                    facility=facility,
                    document_type=document_type,
                    client=person,
                    occurred_at=datetime(2026, 1, 12, 12, index, tzinfo=UTC),
                    is_anonymous=person is None,
                )
                for index in range(size)
            ]
        )
    small_type = DocumentType.objects.create(
        pk=uuid5(NAMESPACE_URL, "report-golden/single"),
        facility=facility,
        name="D Smaller date range",
        report_key="referral",
    )
    Event.objects.create(facility=facility, document_type=small_type, occurred_at=datetime(2026, 1, 28, 12, tzinfo=UTC))
    return facility


def _digest(payload):
    return hashlib.sha256(payload).hexdigest()


def _stable_json(payload):
    return json.dumps(payload, cls=DjangoJSONEncoder, sort_keys=True).encode()


def _stable_xml(payload):
    root = ET.fromstring(payload)  # noqa: S314 — only XML generated locally by the report renderer
    summary = root.find("summary")
    # Map entries may arrive in different SQL ordering. Record rows and
    # columns retain their exact published order in the digest.
    for element in summary.iter():
        if len(element) and not any(child.tag == "item" for child in element):
            element[:] = sorted(element, key=lambda child: (child.tag, child.get("key", "")))
    return ET.tostring(root)


@pytest.fixture
def capture_report(monkeypatch):
    monkeypatch.setattr(timezone, "now", lambda: CLOCK)
    pdf_text = []

    def write_pdf(html, *args, **kwargs):
        document = html.render()
        pdf_text.append(
            "\n".join(
                box.text for page in document.pages for box in page._page_box.descendants() if hasattr(box, "text")
            )
        )
        return document.write_pdf(*args, **kwargs)

    monkeypatch.setattr(weasyprint.HTML, "write_pdf", write_pdf)

    def capture(facility, backend, date_from, date_to):
        with translation.override("de"):
            period = SimpleNamespace(date_from=date_from, date_to=date_to)
            panel = build_report_panel_context(facility, backend, period)
            preview = {
                "columns": [(spec.key, str(spec.label)) for spec in panel["field_specs"]],
                "rows": panel["preview_rows"],
                "summary": panel["result"].summary,
                "completeness": [issue.message for issue in panel["result"].completeness],
            }
            outputs = {"preview": _digest(_stable_json(preview))}
            for fmt in ("csv", "json", "xml", "pdf"):
                response = export_dataset(backend, facility, date_from, date_to, format=fmt)
                if response.streaming:
                    content = b"".join(response.streaming_content)
                else:
                    content = response.content
                if fmt == "json":
                    content = _stable_json(json.loads(content))
                elif fmt == "xml":
                    content = _stable_xml(content)
                elif fmt == "pdf":
                    assert content.startswith(b"%PDF-")
                    content = pdf_text[-1].encode()
                outputs[fmt] = _digest(content)
        return outputs

    return capture


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("world", "date_from", "date_to"),
    [("mixed", START, END), ("small-margin", SMALL_MARGIN_DAY, SMALL_MARGIN_DAY)],
)
def test_published_reports_match_pre_move_baseline(report_world, capture_report, world, date_from, date_to):
    actual = {
        backend.slug: capture_report(report_world, backend, date_from, date_to)
        for backend in registry.get_backends()
        if backend.slug != "contact-time"  # Added after the recorded baseline.
    }
    assert len(actual) == 11
    assert actual == json.loads(BASELINE.read_text())[world]


@pytest.mark.django_db
@pytest.mark.parametrize("use_definition", [False, True])
@pytest.mark.parametrize(
    ("world", "date_from", "date_to"),
    [("mixed", START, END), ("small-margin", SMALL_MARGIN_DAY, SMALL_MARGIN_DAY)],
)
def test_example_switch_matches_golden_outputs(
    report_world, capture_report, monkeypatch, use_definition, world, date_from, date_to
):
    monkeypatch.setattr(example, "EXAMPLE_FROM_DEFINITION", use_definition)
    backend = registry.get_backend("example")
    output = capture_report(report_world, backend, date_from, date_to)
    assert output == json.loads(BASELINE.read_text())[world]["example"]


@pytest.mark.django_db
@pytest.mark.parametrize("with_events", [False, True])
def test_example_switch_has_one_query_and_the_same_artifacts_with_tenant_boundaries(
    facility, other_facility, capture_report, monkeypatch, django_assert_num_queries, with_events
):
    if with_events:
        for name in ("Zugang", "Ärztlich", "beratung"):
            kind = DocumentType.objects.create(facility=facility, name=name)
            for day in (START.day, END.day):
                Event.objects.create(
                    facility=facility,
                    document_type=kind,
                    occurred_at=datetime(2026, 1, day, 12, tzinfo=UTC),
                )
            Event.objects.create(
                facility=facility,
                document_type=kind,
                occurred_at=datetime(2026, 1, END.day, 12, tzinfo=UTC),
                is_deleted=True,
            )
            Event.objects.create(
                facility=facility,
                document_type=kind,
                occurred_at=datetime(2026, 1, END.day + 1, 12, tzinfo=UTC),
            )
            Event.objects.create(
                facility=facility,
                document_type=kind,
                occurred_at=datetime(2025, 12, 31, 12, tzinfo=UTC),
            )
        other_kind = DocumentType.objects.create(facility=other_facility, name="Fremde Einrichtung")
        Event.objects.create(
            facility=other_facility,
            document_type=other_kind,
            occurred_at=datetime(2026, 1, END.day, 12, tzinfo=UTC),
        )

    backend = registry.get_backend("example")
    monkeypatch.setattr(example, "EXAMPLE_FROM_DEFINITION", False)
    related = registry.related_report_slugs("example")
    assert "example" in related and len(related) > 1
    machine = Mock(wraps=example.build_definition_dataset)
    monkeypatch.setattr(example, "build_definition_dataset", machine)

    with django_assert_num_queries(1):
        baseline = backend.build_dataset(facility, START, END)
    old_outputs = capture_report(facility, backend, START, END)
    machine.assert_not_called()

    monkeypatch.setattr(example, "EXAMPLE_FROM_DEFINITION", True)
    with django_assert_num_queries(1):
        actual = backend.build_dataset(facility, START, END)
    machine.assert_called_once()
    assert actual == baseline
    assert actual.summary == {"total": 6 if with_events else 0}
    if with_events:
        assert {row["document_type"] for row in actual.records} == {"Zugang", "Ärztlich", "beratung"}
        assert all(row["system_type"] == "" and row["count"] == 2 for row in actual.records)
    else:
        assert actual.records == []
    assert capture_report(facility, backend, START, END) == old_outputs
    assert machine.call_count == 6  # Direct calculation + preview + four formats.
    assert registry.related_report_slugs("example") == related
