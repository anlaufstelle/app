"""A contact dated past its retention deadline is refused instead of wiped overnight (Refs #3029)."""

from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.forms.events import EventMetaForm
from core.models import Event, LegalHold


def _days_back(days):
    # Noon avoids the DST gap and fold, which are field errors of their own.
    return timezone.localtime().replace(hour=12, minute=0) - timedelta(days=days)


def _create(http, doc_type, days, **extra):
    return http.post(
        reverse("core:event_create"),
        {
            "document_type": str(doc_type.pk),
            "occurred_at": _days_back(days).strftime("%Y-%m-%dT%H:%M"),
            "dauer": "15",
            **extra,
        },
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("settings_obj")
class TestOccurredAtBeyondRetention:
    def test_anonymous_contact_past_the_deadline_is_refused(self, client, staff_user, doc_type_contact):
        client.force_login(staff_user)

        response = _create(client, doc_type_contact, 400)

        assert response.status_code == 200
        assert response.context["meta_form"].has_error("occurred_at", code="retention_expired")
        assert not Event.objects.filter(document_type=doc_type_contact).exists()

    def test_type_requiring_a_person_reports_the_missing_person_instead(self, client, staff_user, doc_type_contact):
        # Without a person this contact is refused anyway; the period of anonymous contacts does not apply.
        doc_type_contact.min_contact_stage = "identified"
        doc_type_contact.save(update_fields=["min_contact_stage"])
        client.force_login(staff_user)

        response = _create(client, doc_type_contact, 400)

        assert response.status_code == 200
        assert not response.context["meta_form"].has_error("occurred_at")
        assert "muss eine Person ausgewählt werden" in response.content.decode()

    def test_anonymous_contact_within_the_period_is_created(self, client, staff_user, doc_type_contact):
        client.force_login(staff_user)

        response = _create(client, doc_type_contact, 10)

        assert response.status_code == 302
        assert Event.objects.filter(document_type=doc_type_contact).exists()

    @pytest.mark.parametrize(("minutes_from_cutoff", "expired"), [(-1, True), (0, False)])
    def test_anonymous_contact_at_the_retention_cutoff(
        self, facility, staff_user, doc_type_contact, settings_obj, monkeypatch, minutes_from_cutoff, expired
    ):
        now = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
        monkeypatch.setattr(timezone, "now", lambda: now)
        occurred_at = (
            now - timedelta(days=settings_obj.retention_anonymous_days) + timedelta(minutes=minutes_from_cutoff)
        )
        form = EventMetaForm(
            data={
                "document_type": str(doc_type_contact.pk),
                "occurred_at": timezone.localtime(occurred_at).strftime("%Y-%m-%dT%H:%M"),
            },
            facility=facility,
            user=staff_user,
        )

        assert form.is_valid() is not expired, form.errors
        assert form.has_error("occurred_at", code="retention_expired") is expired

    def test_identified_person_uses_the_longer_period(self, client, staff_user, doc_type_contact, client_identified):
        client.force_login(staff_user)

        kept = _create(client, doc_type_contact, 200, client=str(client_identified.pk))
        refused = _create(client, doc_type_contact, 400, client=str(client_identified.pk))

        assert kept.status_code == 302
        assert refused.context["meta_form"].has_error("occurred_at", code="retention_expired")

    def test_legal_hold_on_the_person_allows_an_old_date(self, client, staff_user, doc_type_contact, client_identified):
        LegalHold.objects.create(
            facility=client_identified.facility,
            target_type="Client",
            target_id=client_identified.pk,
            reason="Verfahren",
            created_by=staff_user,
        )
        client.force_login(staff_user)

        response = _create(client, doc_type_contact, 400, client=str(client_identified.pk))

        assert response.status_code == 302

    @pytest.mark.parametrize("held", [False, True])
    def test_expired_date_depends_on_whether_the_linked_case_is_held(
        self, facility, staff_user, doc_type_contact, case_open, held
    ):
        if held:
            LegalHold.objects.create(
                facility=facility,
                target_type="Case",
                target_id=case_open.pk,
                reason="Verfahren",
                created_by=staff_user,
            )

        # A hold changes the date validation here, not the permission to write to the case.
        form = EventMetaForm(
            data={
                "document_type": str(doc_type_contact.pk),
                "occurred_at": _days_back(400).strftime("%Y-%m-%dT%H:%M"),
                "client": str(case_open.client_id),
                "case": str(case_open.pk),
            },
            facility=facility,
            user=staff_user,
        )

        assert form.is_valid() is held, form.errors
        assert form.has_error("occurred_at", code="retention_expired") is not held

    def test_old_contact_stays_editable(self, client, staff_user, facility, doc_type_contact):
        event = Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=_days_back(400),
            data_json={"dauer": 15},
            is_anonymous=True,
            created_by=staff_user,
        )
        client.force_login(staff_user)

        response = client.post(reverse("core:event_update", kwargs={"pk": event.pk}), {"dauer": "30"})

        assert response.status_code == 302
        event.refresh_from_db()
        assert event.data_json["dauer"] == 30
