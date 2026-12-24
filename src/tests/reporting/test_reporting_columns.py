"""Verify the protected record projection at every public reporting output."""

import csv
import io
from datetime import UTC, date, datetime

import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, Event, ReportDisplaySetting
from core.reporting.base import FieldSpec
from core.reporting.presentation import stored_report_display
from core.reporting.registry import get_backend, get_backends
from tests.reporting.test_reporting_pdf import pdf_text  # noqa: F401

pytestmark = pytest.mark.django_db
DATE_FROM = date(2026, 1, 1)
DATE_TO = date(2026, 1, 31)
SLUG = "example"


def stored_columns(shown, hidden=()):
    """Stored column setting: the shown keys in order plus the deliberately omitted ones."""
    return [{"key": key, "shown": True} for key in shown] + [{"key": key, "shown": False} for key in hidden]


@pytest.fixture
def report_events(facility):
    for name, count in (("A Small", 2), ("B Large", 11), ("C Large", 10)):
        document_type = DocumentType.objects.create(facility=facility, name=name)
        Event.objects.bulk_create(
            [
                Event(
                    facility=facility,
                    document_type=document_type,
                    occurred_at=datetime(2026, 1, 6, 12, minute, tzinfo=UTC),
                )
                for minute in range(count)
            ]
        )


def _detail(client, slug=SLUG, data=None):
    url = reverse("core:config_report_detail", args=[slug])
    return client.get(url) if data is None else client.post(url, data)


def _export(client, fmt, slug=SLUG):
    response = client.get(
        reverse("core:statistics_report_export"),
        {"backend": slug, "format": fmt, "date_from": DATE_FROM, "date_to": DATE_TO},
    )
    assert response.status_code == 200
    return response


def _preview(client, slug=SLUG):
    response = client.get(
        reverse("core:statistics_report_panel"),
        {"backend": slug, "period": "frei", "date_from": DATE_FROM, "date_to": DATE_TO},
    )
    assert response.status_code == 200
    return response.context


@pytest.mark.usefixtures("report_events")
@pytest.mark.parametrize("configured", [False, True])
def test_report_outputs_share_effective_columns(client, lead_user, facility, pdf_text, configured):  # noqa: F811
    backend = get_backend(SLUG)
    default = backend.get_field_specs()
    if configured:
        ReportDisplaySetting.objects.create(
            facility=facility, report_slug=SLUG, columns=stored_columns(["count", "document_type"], ["system_type"])
        )
        expected = [default[2], default[0]]
    else:
        expected = default

    client.force_login(lead_user)
    panel = _preview(client)
    assert list(panel["field_specs"]) == expected
    csv_response = _export(client, "csv")
    csv_rows = list(csv.reader(io.StringIO(b"".join(csv_response.streaming_content).decode())))
    assert csv_rows[1] == [str(spec.label) for spec in expected]

    json_response = _export(client, "json").json()
    assert [spec["key"] for spec in json_response["field_specs"]] == [spec.key for spec in expected]
    assert [list(record) for record in json_response["records"]] == [[spec.key for spec in expected]] * 3
    assert panel["preview_rows"] == [[record[spec.key] for spec in expected] for record in json_response["records"]]
    assert next(row for row in json_response["records"] if row["document_type"] == "A Small")["count"] is None
    assert json_response["summary"]["k_anonymity_threshold"] == 5

    xml = _export(client, "xml").content.decode()
    first_xml_row = xml.split("<record>", 1)[1].split("</record>", 1)[0]
    assert [first_xml_row.index(f"<{spec.key}") for spec in expected] == sorted(
        first_xml_row.index(f"<{spec.key}") for spec in expected
    )
    if configured:
        assert "<system_type" not in first_xml_row

    _export(client, "pdf")
    pdf = pdf_text[-1].splitlines()
    labels = [str(spec.label) for spec in expected]
    assert [line for line in pdf if line in labels] == labels
    if configured:
        assert str(default[1].label) not in pdf
    assert AuditLog.objects.filter(action=AuditLog.Action.EXPORT).count() == 4
    for entry in AuditLog.objects.filter(action=AuditLog.Action.EXPORT):
        assert entry.detail["report_columns"] == [spec.key for spec in expected]


@pytest.mark.parametrize("columns", [[], ["suppressed"], ["population"], ["count", "count"]])
def test_configuration_rejects_invalid_columns(client, admin_user, columns):
    client.force_login(admin_user)
    revision = _detail(client).context["report_columns_revision"]
    response = _detail(
        client, data={"revision": revision, "order": ["document_type", "system_type", "count"], "columns": columns}
    )
    assert response.status_code == 400
    assert not ReportDisplaySetting.objects.exists()


def test_configuration_keeps_card_order_and_tenant_boundary(client, admin_user, facility, second_facility):
    client.force_login(admin_user)
    overview = reverse("core:config_report_list")
    initial_order = [report["backend"].slug for report in client.get(overview).context["reports"]]
    revision = _detail(client).context["report_columns_revision"]
    data = {"revision": revision, "order": ["count", "system_type", "document_type"], "columns": ["count"]}
    assert _detail(client, data=data).status_code == 302
    assert _detail(client, data=data).status_code == 409
    assert [report["backend"].slug for report in client.get(overview).context["reports"]] == initial_order

    setting = ReportDisplaySetting.objects.get(facility=facility, report_slug=SLUG)
    assert setting.columns == stored_columns(["count"], ["system_type", "document_type"])
    admin_user.facility = second_facility
    admin_user.save(update_fields=["facility"])
    # The move ends the session like a change of the role (Refs #3361).
    signed_out = _detail(client, data=data)
    assert signed_out.status_code == 302
    assert signed_out.url.startswith(reverse("login"))
    assert str(second_facility.pk) not in signed_out.url + signed_out.content.decode()
    assert not ReportDisplaySetting.objects.filter(facility=second_facility).exists()

    client.force_login(admin_user)
    moved = _detail(client, data=data)
    assert moved.status_code == 409
    assert moved.wsgi_request.current_facility == second_facility
    assert not ReportDisplaySetting.objects.filter(facility=second_facility).exists()


def test_configuration_does_not_offer_population_columns_or_custom_pdf(client, admin_user, facility):
    client.force_login(admin_user)
    choices = _detail(client, "general-key-figures").context["report_columns"]
    assert [field.key for field in choices] == ["label", "count"]
    assert not _detail(client, "sample-report-1").context["report_columns"]

    ReportDisplaySetting.objects.create(
        facility=facility, report_slug="general-key-figures", columns=stored_columns(["count"], ["label"])
    )
    assert [spec.key for spec in _preview(client, "general-key-figures")["field_specs"]] == [
        "table",
        "count",
        "population",
    ]


def test_invalid_stored_keys_are_filtered_before_output(client, lead_user, facility):
    ReportDisplaySetting.objects.create(
        facility=facility,
        report_slug=SLUG,
        columns=[
            *stored_columns(["suppressed", "count", "count", "former_column"], ["document_type", "system_type"]),
            "document_type",
            {"key": "system_type", "shown": "yes"},
        ],
    )
    client.force_login(lead_user)
    keys = [spec["key"] for spec in _export(client, "json").json()["field_specs"]]
    assert keys == ["count"]


def test_reset_columns_preserves_existing_card_settings(client, admin_user, facility):
    setting = ReportDisplaySetting.objects.create(
        facility=facility,
        report_slug=SLUG,
        columns=stored_columns(["count"], ["document_type", "system_type"]),
        is_visible=False,
        sort_order=5,
    )
    client.force_login(admin_user)
    revision = _detail(client).context["report_columns_revision"]
    assert _detail(client, data={"revision": revision, "operation": "reset"}).status_code == 302
    setting.refresh_from_db()
    assert (setting.columns, setting.is_visible, setting.sort_order) == ([], False, 5)


def test_column_added_after_saving_is_appended_not_dropped(client, admin_user, lead_user, facility, monkeypatch):
    """Decision of 29.11.2026: a new report column shows up behind a saved selection."""
    client.force_login(admin_user)
    revision = _detail(client).context["report_columns_revision"]
    data = {
        "revision": revision,
        "order": ["count", "system_type", "document_type"],
        "columns": ["count", "document_type"],
    }
    assert _detail(client, data=data).status_code == 302

    backend_class = type(get_backend(SLUG))
    published = backend_class.get_field_specs
    monkeypatch.setattr(
        backend_class, "get_field_specs", lambda self: [*published(self), FieldSpec("added_figure", "Added figure")]
    )
    assert stored_report_display(facility, get_backend(SLUG))[0] == ["count", "document_type", "added_figure"]
    assert _detail(client).context["report_selected_columns"] == ["count", "document_type", "added_figure"]

    client.force_login(lead_user)
    assert [spec.key for spec in _preview(client)["field_specs"]] == ["count", "document_type", "added_figure"]


def test_unconfigured_or_unreadable_setting_shows_all_columns(facility):
    backend = get_backend(SLUG)
    assert stored_report_display(facility, backend)[0] == []
    ReportDisplaySetting.objects.create(facility=facility, report_slug=SLUG, columns=["count"])
    assert stored_report_display(facility, backend)[0] == []


def test_every_configurable_report_names_its_value_columns():
    for backend in get_backends():
        selectable = {spec.key for spec in backend.get_field_specs()} - backend.fixed_columns
        if not backend.supports_column_settings:
            continue
        assert backend.value_columns, backend.slug
        assert backend.value_columns <= selectable, backend.slug


@pytest.mark.parametrize(
    ("slug", "columns"),
    [(SLUG, ["document_type"]), (SLUG, ["system_type", "document_type"]), ("general-key-figures", ["label"])],
)
def test_configuration_keeps_at_least_one_value_column(client, admin_user, slug, columns):
    client.force_login(admin_user)
    context = _detail(client, slug).context
    order = [spec.key for spec in context["report_columns"]]
    data = {"revision": context["report_columns_revision"], "order": order, "columns": columns}
    response = _detail(client, slug, data=data)
    assert response.status_code == 400
    assert "Wählen Sie mindestens eine Spalte mit Zahlen aus." in response.content.decode()
    assert not ReportDisplaySetting.objects.exists()


@pytest.mark.parametrize(("slug", "columns"), [(SLUG, ["count"]), ("general-key-figures", ["count"])])
def test_configuration_accepts_a_value_column_alone(client, admin_user, slug, columns):
    client.force_login(admin_user)
    context = _detail(client, slug).context
    order = [spec.key for spec in context["report_columns"]]
    data = {"revision": context["report_columns_revision"], "order": order, "columns": columns}
    assert _detail(client, slug, data=data).status_code == 302
