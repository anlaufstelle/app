"""Pin the published outputs of all shipped reports across the protection move."""

import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest
import weasyprint
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone, translation

from core.models import Client, DocumentType, Event
from core.reporting import registry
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


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("world", "date_from", "date_to"),
    [("mixed", START, END), ("small-margin", SMALL_MARGIN_DAY, SMALL_MARGIN_DAY)],
)
def test_published_reports_match_pre_move_baseline(report_world, monkeypatch, world, date_from, date_to):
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
    actual = {}
    with translation.override("de"):
        for backend in registry.get_backends():
            period = SimpleNamespace(date_from=date_from, date_to=date_to)
            panel = build_report_panel_context(report_world, backend, period)
            preview = {
                "columns": [(spec.key, str(spec.label)) for spec in panel["field_specs"]],
                "rows": panel["preview_rows"],
                "summary": panel["result"].summary,
                "completeness": [issue.message for issue in panel["result"].completeness],
            }
            outputs = {"preview": _digest(_stable_json(preview))}
            for fmt in ("csv", "json", "xml", "pdf"):
                response = export_dataset(backend, report_world, date_from, date_to, format=fmt)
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
            actual[backend.slug] = outputs
    assert len(actual) == 11
    assert actual == json.loads(BASELINE.read_text())[world]
