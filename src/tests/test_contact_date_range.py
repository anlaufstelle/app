"""A contact date outside 1900 to 2199 is refused before it is stored (Refs #3463).

The database keeps a date at the edge of the calendar, but the application
cannot read it back: person page, subject access and retention run then fail.
"""

import json
import re
from datetime import date, timedelta
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.db import connection
from django.urls import reverse
from django.utils import timezone, translation

from core.forms.events import EventMetaForm
from core.models import Client, Event, LegalHold, RetentionProposal
from core.services.client.export import export_client_data

pytestmark = pytest.mark.django_db

CODE = "date_out_of_range"
REFUSED = [
    "0001-01-01T00:00",
    "0001-01-01T00:00+14:00",
    "0202-05-01T10:00",
    "1899-12-31T23:59",
    "2200-01-01T00:00",
    "9999-12-31T23:59",
    "9999-12-31T23:59-05:00",
]


@pytest.fixture
def meta_form(facility, settings_obj, staff_user, doc_type_contact, client_qualified):
    def _form(occurred_at, **extra):
        return EventMetaForm(
            data={
                "document_type": str(doc_type_contact.pk),
                "client": str(client_qualified.pk),
                "occurred_at": occurred_at,
                **extra,
            },
            facility=facility,
            user=staff_user,
        )

    return _form


@pytest.fixture
def post_contact(client, settings_obj, staff_user, doc_type_contact, client_qualified):
    client.force_login(staff_user)

    def _post(occurred_at, **headers):
        return client.post(
            reverse("core:event_create"),
            {
                "document_type": str(doc_type_contact.pk),
                "client": str(client_qualified.pk),
                "occurred_at": occurred_at,
                "dauer": "15",
            },
            **headers,
        )

    return _post


@pytest.mark.parametrize("occurred_at", REFUSED)
def test_form_refuses_a_date_outside_the_calendar_range(meta_form, occurred_at):
    form = meta_form(occurred_at)

    assert not form.is_valid()
    assert [(name, [error.code for error in errors.as_data()]) for name, errors in form.errors.items()] == [
        ("occurred_at", [CODE])
    ]


@pytest.mark.parametrize(
    ("occurred_at", "day"),
    [
        ("1900-01-01T00:00", date(1900, 1, 1)),
        ("1899-12-31T23:30+00:00", date(1900, 1, 1)),
        ("1990-05-01T10:00", date(1990, 5, 1)),
        ("2199-12-31T23:59", date(2199, 12, 31)),
    ],
)
def test_form_accepts_a_readable_date_within_the_range(meta_form, occurred_at, day):
    form = meta_form(occurred_at)

    assert form.is_valid(), form.errors
    assert timezone.localdate(form.cleaned_data["occurred_at"]) == day


def test_range_is_checked_in_local_time_at_the_upper_end(meta_form):
    assert meta_form("2199-12-31T23:30+00:00").has_error("occurred_at", code=CODE)


@pytest.mark.parametrize("fold", ["", "0"])
def test_repeated_hour_outside_the_range_reports_the_date_only(meta_form, fold):
    form = meta_form("2300-10-28T02:30", occurred_at_fold=fold)

    assert not form.is_valid()
    assert list(form.errors) == ["occurred_at"]
    assert form.has_error("occurred_at", code=CODE)
    assert form.show_occurred_at_fold is False


def test_expired_date_outside_the_range_names_the_calendar_not_the_period(meta_form, client_identified):
    form = meta_form("0001-01-01T00:00", client=str(client_identified.pk))

    assert form.has_error("occurred_at", code=CODE)
    assert not form.has_error("occurred_at", code="retention_expired")


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("de", "Das Datum muss zwischen dem 01.01.1900 und dem 31.12.2199 liegen. Bitte das Jahr prüfen."),
        ("en", "The date must be between 01.01.1900 and 31.12.2199. Please check the year."),
    ],
)
def test_message_names_the_accepted_range(meta_form, language, expected):
    with translation.override(language):
        assert meta_form("0001-01-01T00:00").errors["occurred_at"] == [expected]


def test_page_shows_the_error_and_keeps_the_entry(post_contact):
    response = post_contact("0001-01-01T00:00")

    assert response.status_code == 200
    content = response.content.decode()
    assert "Das Datum muss zwischen dem 01.01.1900 und dem 31.12.2199 liegen." in content
    assert 'value="0001-01-01T00:00"' in content
    assert not Event.objects.exists()


@pytest.mark.parametrize("occurred_at", ["0001-01-01T00:00", "9999-12-31T23:59-05:00"])
def test_offline_replay_is_refused_with_an_error_at_the_field(post_contact, occurred_at):
    response = post_contact(occurred_at, HTTP_ACCEPT="application/json", HTTP_X_IDEMPOTENCY_KEY="a" * 32)

    assert response.status_code == 422
    errors = json.loads(response.content)["errors"]
    assert list(errors) == ["occurred_at"]
    assert [error["code"] for error in errors["occurred_at"]] == [CODE]
    assert not Event.objects.exists()


def test_accepted_outer_dates_stay_readable_for_page_export_and_retention_run(
    client, post_contact, staff_user, facility, client_qualified
):
    for occurred_at in ("1900-01-01T00:00", "2199-12-31T23:59"):
        assert post_contact(occurred_at).status_code == 302

    call_command("enforce_retention", facility=facility.name, stdout=StringIO())

    oldest = Event.objects.earliest("occurred_at")
    assert list(RetentionProposal.objects.values_list("target_id", flat=True)) == [oldest.pk]
    assert len(export_client_data(client_qualified, facility, staff_user)["events"]) == 2
    assert client.get(reverse("core:client_detail", kwargs={"pk": client_qualified.pk})).status_code == 200


@pytest.mark.architecture
@pytest.mark.postgres
@pytest.mark.parametrize(
    ("scenario", "holds", "restricted"),
    [
        ("Event", ["Event"], False),
        ("Client", ["Client"], False),
        ("Case", ["Case"], False),
        ("restricted", [], True),
        ("free", [], False),
        ("dismissed", [], False),
        ("expired", [], False),
        ("expires_today", ["Event"], False),
        ("changed", [], False),
    ],
)
def test_runbook_contact_date_correction(case_event, lead_user, scenario, holds, restricted):
    def commands(directory):
        runbook = (directory / "ops-runbook.md").read_text(encoding="utf-8")
        section = runbook.split("### 5.9 ", 1)[1].split("\n## ", 1)[0]
        return re.findall(r"```bash\n(.*?)\n```", section, re.S)

    docs = Path(__file__).resolve().parents[2] / "docs"
    blocks = commands(docs)
    assert blocks == commands(docs / "en")
    search, update = (block.split("<<'SQL'\n")[1].removesuffix("\nSQL") for block in blocks)

    event = Event.objects.filter(pk=case_event.pk)
    event.update(occurred_at="2200-01-01T00:00:00+01:00")
    if scenario == "restricted":
        Client.objects.filter(pk=case_event.client_id).update(processing_restricted=True)
    elif scenario not in {"free", "changed"}:
        target = {"Client": case_event.client, "Case": case_event.case}.get(scenario, case_event)
        today = timezone.localdate()
        LegalHold.objects.create(
            facility=case_event.facility,
            target_type=target._meta.object_name,
            target_id=target.pk,
            created_by=lead_user,
            reason="Test",
            dismissed_at=timezone.now() if scenario == "dismissed" else None,
            expires_at={"expired": today - timedelta(days=1), "expires_today": today}.get(scenario),
        )

    with connection.cursor() as cursor:
        cursor.execute(search)
        (row,) = cursor.fetchall()
        assert row[0] == case_event.pk
        if scenario == "changed":
            event.update(occurred_at="2200-01-02T00:00:00+01:00")
        sql = update.replace("'<id>'", "%(id)s").replace("'<old_date>'", "%(old_date)s")
        cursor.execute(sql, {"id": case_event.pk, "old_date": row[4]})
        expected = 0 if holds or restricted or scenario == "changed" else 1
        assert cursor.rowcount == expected
        assert row[5:] == (holds, restricted)
        if expected:
            assert event.filter(occurred_at="2026-12-01T14:30:00+01:00").exists()
