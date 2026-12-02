import pytest
from django.utils import timezone

from core.models import DocumentType, DocumentTypeField, Event, FieldTemplate
from core.reporting import registry
from core.reporting.backends import contact_time
from core.reporting.export import export_dataset
from core.reporting.field_values import DURATION_REPORT_KEY

pytestmark = pytest.mark.django_db


def _type(facility, name, *, encrypted=False, active=True):
    kind = DocumentType.objects.create(facility=facility, name=name, is_active=active)
    duration = FieldTemplate.objects.create(
        facility=facility,
        name=f"Dauer {name}",
        field_type="number",
        report_key=DURATION_REPORT_KEY,
        is_encrypted=encrypted,
    )
    DocumentTypeField.objects.create(document_type=kind, field_template=duration)
    return kind, duration


def _contact(kind, field, minutes, *, case=None, billable=False):
    return Event.objects.create(
        facility=kind.facility,
        document_type=kind,
        occurred_at=timezone.now(),
        case=case,
        client=case.client if case else None,
        data_json={field.slug: minutes} if minutes is not None else {},
        is_billable=billable,
    )


def test_time_report_counts_duration_and_subsets(case_open, settings_obj, date_range):
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 1
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin", encrypted=True)
    encrypted = _contact(kind, duration, 20, case=case_open, billable=True)
    assert encrypted.data_json[duration.slug] != 20
    _contact(kind, duration, 10)
    _contact(kind, duration, None, case=case_open)
    second, second_duration = _type(facility, "Vorgespräch")
    _contact(second, second_duration, 5, billable=True)
    inactive, inactive_duration = _type(facility, "Alt", active=False)
    _contact(inactive, inactive_duration, 500)

    backend = registry.get_backend("contact-time")
    raw = backend.build_dataset(facility, *date_range)
    assert raw.completeness[0].count == 1
    result = backend.prepare_export(facility, raw)
    assert result.records == [
        {"document_type": "Termin", "events": 3, "minutes": 30, "billable_minutes": 20, "case_minutes": 20},
        {"document_type": "Vorgespräch", "events": 1, "minutes": 5, "billable_minutes": 5, "case_minutes": 0},
        {"document_type": "Gesamt", "events": 4, "minutes": 35, "billable_minutes": 25, "case_minutes": 20},
    ]
    assert result.completeness[0].count is None


def test_time_report_hides_small_contributor_and_intersection_cells(case_open, settings_obj, date_range):
    facility = case_open.facility
    settings_obj.k_anonymity_threshold = 5
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10, billable=True)
        _contact(kind, duration, 5, case=case_open)
    _contact(kind, duration, 70, case=case_open, billable=True)
    second, second_duration = _type(facility, "Vorgespräch")
    for value in [15, None, None, None, None]:
        _contact(second, second_duration, value)

    backend = registry.get_backend("contact-time")
    result = backend.prepare_export(facility, backend.build_dataset(facility, *date_range))
    rows = {record["document_type"]: record for record in result.records}
    assert rows["Termin"] == {
        "document_type": "Termin",
        "events": 11,
        "minutes": 145,
        "billable_minutes": None,
        "case_minutes": None,
    }
    assert rows["Vorgespräch"]["minutes"] is None
    assert rows["Gesamt"]["minutes"] is None
    assert rows["Gesamt"]["billable_minutes"] is None
    assert rows["Gesamt"]["case_minutes"] is None


def test_time_report_hides_minutes_when_the_count_guard_suppresses_a_row(
    facility, settings_obj, date_range, monkeypatch
):
    settings_obj.k_anonymity_threshold = 2
    settings_obj.save(update_fields=["k_anonymity_threshold"])
    kind, duration = _type(facility, "Termin")
    for _ in range(2):
        _contact(kind, duration, 20, billable=True)

    def suppress_count(view, threshold, breakdowns):
        assert threshold == 2
        assert breakdowns[0].count_key == "events"
        view["records"][0].update(events=None, suppressed=True)
        view["events_total"] = None

    monkeypatch.setattr(contact_time, "apply_residual_guard", suppress_count)
    backend = registry.get_backend("contact-time")
    result = backend.prepare_export(facility, backend.build_dataset(facility, *date_range))

    assert result.records == [
        {"document_type": "Termin", "events": None, "minutes": None, "billable_minutes": None, "case_minutes": None},
    ]
    for key in ("events_total", "minutes_total", "billable_minutes_total", "case_minutes_total"):
        assert result.summary[key] is None


def test_time_report_module_relationship_and_formats(facility, settings_obj, date_range):
    kind, duration = _type(facility, "Termin")
    for _ in range(5):
        _contact(kind, duration, 10, billable=True)
    backend = registry.get_backend("contact-time")
    assert backend not in registry.get_available_backends(facility)
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    assert backend in registry.get_available_backends(facility)
    related = registry.related_report_slugs("contact-time")
    assert {"counseling-hours", "quantity-sum"} <= set(related)
    csv = export_dataset(backend, facility, *date_range, format="csv")
    assert b"Termin" in b"".join(csv.streaming_content)
    pdf = export_dataset(backend, facility, *date_range, format="pdf")
    assert pdf.content.startswith(b"%PDF-")
