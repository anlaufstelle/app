"""Check that report diagrams use only the full published projection."""

import html
import json
import re
from datetime import UTC, datetime

import pytest
from django.urls import reverse

from core.models import AuditLog, DocumentType, Event, ReportDisplaySetting
from core.reporting.presentation import selectable_columns
from core.reporting.registry import get_backend
from tests.reporting.test_reporting_columns import DATE_FROM, DATE_TO, SLUG, _detail, _export, stored_columns

pytestmark = pytest.mark.django_db


def _panel(client, slug=SLUG):
    return client.get(
        reverse("core:statistics_report_panel"),
        {"backend": slug, "period": "frei", "date_from": DATE_FROM, "date_to": DATE_TO},
    )


def test_bar_uses_published_counts_and_all_rows(client, lead_user, facility):
    for index, count in enumerate([2, 3, *range(7, 18)]):
        document_type = DocumentType.objects.create(facility=facility, name=f'Typ <"{index:02}">')
        Event.objects.bulk_create(
            [
                Event(facility=facility, document_type=document_type, occurred_at=datetime(2026, 1, 6, 12, tzinfo=UTC))
                for _ in range(count)
            ]
        )

    client.force_login(lead_user)
    assert b"data-report-chart=" not in _panel(client).content

    ReportDisplaySetting.objects.create(
        facility=facility,
        report_slug=SLUG,
        columns=stored_columns(["count", "document_type"], ["system_type"]),
        presentation="bar",
    )
    panel = _panel(client)
    assert panel.status_code == 200
    payload = json.loads(html.unescape(re.search(r'data-report-chart="([^"]+)"', panel.content.decode())[1]))
    export = _export(client, "json").json()

    assert set(payload) == {"labels", "values", "series_label"}
    assert payload["labels"] == [row["document_type"] for row in export["records"]]
    assert payload["values"] == [row["count"] for row in export["records"]]
    assert payload["values"][:2] == [None, None]
    assert len(payload["values"]) == len(panel.context["preview_rows"]) == 13
    assert any(value is not None for value in payload["values"])
    assert b"open data-report-chart-table" in panel.content
    region = re.search(r'<div[^>]*role="region"[^>]*>(.*?)<canvas', panel.content.decode(), re.DOTALL)
    assert region is not None
    assert "Die genauen Werte stehen unten unter „Daten als Tabelle“." in region[1]
    assert "presentation" not in export
    assert "chart" not in export


@pytest.mark.parametrize(
    ("slug", "columns", "presentation"),
    [
        ("example", stored_columns(["count"], ["document_type", "system_type"]), "bar"),
        ("example", [], "line"),
        ("general-key-figures", [], "bar"),
    ],
)
def test_incompatible_stored_presentation_falls_back_to_table(client, lead_user, facility, slug, columns, presentation):
    document_type = DocumentType.objects.create(facility=facility, name="Published")
    Event.objects.bulk_create(
        [
            Event(facility=facility, document_type=document_type, occurred_at=datetime(2026, 1, 6, 12, tzinfo=UTC))
            for _ in range(10)
        ]
    )
    ReportDisplaySetting.objects.create(facility=facility, report_slug=slug, columns=columns, presentation=presentation)
    client.force_login(lead_user)
    panel = _panel(client, slug)
    assert panel.status_code == 200
    assert b"data-report-chart=" not in panel.content
    assert b"<table" in panel.content


def _save_data(client, slug, presentation, *, columns=None):
    order = [spec.key for spec in selectable_columns(get_backend(slug))]
    return {
        "order": order,
        "columns": order if columns is None else columns,
        "revision": _detail(client, slug).context["report_columns_revision"],
        "presentation": presentation,
    }


def test_presentation_is_audited_session_scoped_and_resettable(client, admin_user, facility, second_facility):
    client.force_login(admin_user)
    data = _save_data(client, SLUG, "bar")
    assert b'name="presentation"' in _detail(client).content
    assert _detail(client, data=data).status_code == 302
    setting = ReportDisplaySetting.objects.get(facility=facility, report_slug=SLUG)
    assert setting.presentation == "bar"
    assert AuditLog.objects.get(action=AuditLog.Action.CONFIG_UPDATE).detail == {
        "backend": SLUG,
        "changed_fields": ["presentation"],
    }
    assert _detail(client, data=data).status_code == 409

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

    admin_user.facility = facility
    admin_user.save(update_fields=["facility"])
    assert _detail(client).url.startswith(reverse("login"))
    client.force_login(admin_user)
    revision = _detail(client).context["report_columns_revision"]
    assert _detail(client, data={"revision": revision, "operation": "reset"}).status_code == 302
    setting.refresh_from_db()
    assert setting.presentation == "table"


@pytest.mark.parametrize(
    ("slug", "presentation", "columns"),
    [("general-key-figures", "bar", None), ("example", "line", None), ("example", "bar", ["count"])],
)
def test_admin_cannot_save_unsupported_presentation(client, admin_user, slug, presentation, columns):
    client.force_login(admin_user)
    data = _save_data(client, slug, presentation, columns=columns)
    assert _detail(client, slug, data=data).status_code == 400
    assert not ReportDisplaySetting.objects.exists()
