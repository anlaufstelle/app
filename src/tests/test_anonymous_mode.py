import pytest
from django.urls import reverse

from core.models import Client

pytestmark = pytest.mark.django_db


def test_privacy_lookup_has_scoped_search_and_subject_rights(
    client, admin_user, staff_user, client_identified, other_facility
):
    foreign_person = Client.objects.create(facility=other_facility, pseudonym="Suchbar Fremd")
    inactive_person = Client.objects.create(
        facility=client_identified.facility, pseudonym="Suchbar Inaktiv", is_active=False
    )
    client_identified.pseudonym = "Suchbar Lokal"
    client_identified.save(update_fields=["pseudonym"])
    search = reverse("core:privacy_clients", query={"q": "Suchbar"})
    detail = reverse("core:privacy_client_detail", args=[client_identified.pk])
    client.force_login(staff_user)
    assert client.get(search).status_code == 403
    assert client.get(detail).status_code == 403
    client.force_login(admin_user)
    response = client.get(search)
    assert response.status_code == 200
    assert b"Suchbar Lokal" in response.content
    assert b"Suchbar Fremd" not in response.content
    assert b"Suchbar Inaktiv" in response.content
    assert client.get(reverse("core:privacy_client_detail", args=[foreign_person.pk])).status_code == 404
    inactive_detail = client.get(reverse("core:privacy_client_detail", args=[inactive_person.pk]))
    assert reverse("core:client_export_json", args=[inactive_person.pk]).encode() in inactive_detail.content
    assert reverse("core:rectification_create", args=[inactive_person.pk]).encode() not in inactive_detail.content
    response = client.get(detail)
    assert response.status_code == 200
    for route in (
        "client_export_json",
        "client_export_pdf",
        "rectification_create",
        "client_restrict_processing",
        "client_delete_request",
        "client_legal_hold",
    ):
        assert reverse(f"core:{route}", args=[client_identified.pk]).encode() in response.content


def test_disable_clients_preserves_records_and_lead_access(
    client, admin_user, lead_user, staff_user, settings_obj, client_identified, sample_event, case_open
):
    sample_event.client = client_identified
    sample_event.save(update_fields=["client"])
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    detail = reverse("core:client_detail", args=[client_identified.pk])
    privacy = reverse("core:privacy_client_detail", args=[client_identified.pk])
    rectification = reverse("core:rectification_create", args=[client_identified.pk])

    client.force_login(admin_user)
    for name, args in (
        ("client_list", []),
        ("client_create", []),
        ("client_trash", []),
        ("client_autocomplete", []),
        ("client_detail", [client_identified.pk]),
        ("client_update", [client_identified.pk]),
        ("client_merge", [client_identified.pk]),
        ("client_stage_downgrade", [client_identified.pk]),
        ("case_detail", [case_open.pk]),
        ("event_detail", [sample_event.pk]),
        ("offline_client_detail", [client_identified.pk]),
    ):
        assert client.get(reverse(f"core:{name}", args=args)).status_code == 404, name
    assert client.get(privacy).status_code == 200
    client.force_login(staff_user)
    assert client.get(rectification).status_code == 404
    client.force_login(lead_user)
    assert client.get(rectification).context["back_link"]["url"] == privacy
    sample_event.refresh_from_db()
    assert sample_event.client_id == client_identified.pk
    settings_obj.feature_clients = True
    settings_obj.save(update_fields=["feature_clients"])
    assert client.get(detail).status_code == 200
    assert client.get(reverse("core:event_detail", args=[sample_event.pk])).status_code == 200


def test_clients_off_forces_anonymous_event_even_from_stale_facility(
    staff_user, settings_obj, case_open, doc_type_contact
):
    from django.utils import timezone

    from core.models import Settings
    from core.services.events.crud import create_event

    facility = settings_obj.facility
    assert facility.settings.feature_clients
    Settings.objects.filter(pk=settings_obj.pk).update(feature_clients=False)
    event = create_event(
        facility=facility,
        user=staff_user,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        client=case_open.client,
        case=case_open,
        is_anonymous=False,
        data_json={},
    )
    assert (event.client_id, event.case_id, event.is_anonymous) == (None, None, True)


def test_settings_reject_live_minimum_stage_and_active_person_bans(
    facility, admin_user, staff_user, settings_obj, client_identified, doc_type_contact
):
    from django.core.exceptions import ValidationError
    from django.utils import timezone

    from core.forms.facility_settings import FacilitySettingsForm
    from core.models import DocumentType, Event
    from core.services.system.settings import update_settings
    from tests.test_facility_settings_hub import _post_data

    doc_type_contact.min_contact_stage = Client.ContactStage.IDENTIFIED
    doc_type_contact.save(update_fields=["min_contact_stage"])
    ban_type = DocumentType.objects.create(
        facility=facility,
        name="Hausverbot Test",
        system_type=DocumentType.SystemType.BAN,
        min_contact_stage=Client.ContactStage.IDENTIFIED,
    )
    Event.objects.create(
        facility=facility,
        document_type=ban_type,
        client=client_identified,
        created_by=staff_user,
        occurred_at=timezone.now(),
        data_json={"aktiv": True},
    )

    data = _post_data(settings_obj)
    data.pop("feature_clients")
    form = FacilitySettingsForm(data, facility=facility, instance=settings_obj)
    assert not form.is_valid()
    errors = form.errors["feature_clients"].as_text()
    assert "Hausverbot Test" in errors
    assert doc_type_contact.name in errors
    assert "Aktive personenbezogene Hausverbote: 1" in errors
    assert reverse("core:config_doctype_list") in errors
    assert reverse("core:zeitstrom") in errors
    settings_obj.refresh_from_db()
    with pytest.raises(ValidationError, match="Mindest-Kontaktstufe"):
        update_settings(settings_obj, admin_user, feature_clients=False)
    settings_obj.refresh_from_db()
    assert settings_obj.feature_clients

    ban_type.is_active = False
    ban_type.save(update_fields=["is_active"])
    doc_type_contact.is_active = False
    doc_type_contact.save(update_fields=["is_active"])
    update_settings(settings_obj, admin_user, feature_clients=False)
    assert not settings_obj.feature_clients
    assert settings_obj.feature_cases
    doc_type_contact.is_active = True
    with pytest.raises(ValidationError, match="benötigen das Modul"):
        doc_type_contact.save(update_fields=["is_active"])
    update_settings(settings_obj, admin_user, feature_clients=True)
    doc_type_contact.save(update_fields=["is_active"])


def test_anonymous_navigation_search_statistics_and_offline(client, admin_user, settings_obj, client_identified):
    from django.utils import timezone

    from core.reporting.backends.client_metrics import ClientMetricsBackend
    from core.reporting.backends.sample_report_1 import SampleReport1Backend
    from core.reporting.registry import backend_is_available

    client_identified.pseudonym = "Personenmodus Testeintrag"
    client_identified.save(update_fields=["pseudonym"])
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    client.force_login(admin_user)

    for route in ("dashboard", "zeitstrom", "event_list", "event_create", "workitem_create"):
        response = client.get(reverse(f"core:{route}", query={"client": client_identified.pk}))
        assert response.status_code == 200, route
        assert b'data-testid="nav-clients"' not in response.content
        assert client_identified.pseudonym.encode() not in response.content
    for route in ("search", "global_search"):
        response = client.get(reverse(f"core:{route}", query={"q": "Personenmodus", "type": "person"}))
        assert response.status_code == 200, route
        assert client_identified.pseudonym.encode() not in response.content

    assert not backend_is_available(ClientMetricsBackend(), settings_obj.facility)
    sample = SampleReport1Backend()
    end = timezone.localdate()
    result = sample.prepare_export(settings_obj.facility, sample.build_dataset(settings_obj.facility, end, end))
    assert not any(issue.code == "events_without_client" for issue in result.completeness)
    assert "by_age_cluster" not in result.summary
    stats = client.get(reverse("core:statistics_chart_data")).json()
    assert set(stats["contacts"]) == {"total"}
    assert "age_clusters" not in stats
    stats_page = client.get(reverse("core:statistics"))
    assert b"chart-age-clusters" not in stats_page.content

    person_bundle = client.get(reverse("core:offline_bundle", args=[client_identified.pk]))
    assert person_bundle.status_code == 404
    assert person_bundle["X-Offline-Module-Disabled"] == "clients"
    facility_bundle = client.get(reverse("core:offline_facility_bundle")).json()
    assert "clients" not in facility_bundle["features"]
    assert facility_bundle["navigation"]["client_modules"] is True
    assert "clients" not in facility_bundle["navigation"]["links"]
    assert "client" not in facility_bundle["navigation"]["create"]


def test_privacy_actions_stay_audited_and_export_preserves_contacts(
    client, lead_user, settings, settings_obj, client_identified, sample_event
):
    from time import time

    from core.models import AuditLog
    from core.services.security.sudo_mode import SUDO_SESSION_KEY

    settings.SUDO_MODE_ENABLED = True
    client_identified.contact_stage = Client.ContactStage.QUALIFIED
    client_identified.save(update_fields=["contact_stage"])
    sample_event.client = client_identified
    sample_event.is_anonymous = False
    sample_event.save(update_fields=["client", "is_anonymous"])
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])

    client.force_login(lead_user)
    person_args = [client_identified.pk]
    detail = reverse("core:privacy_client_detail", args=person_args)
    assert client.get(detail).status_code == 200
    audit = AuditLog.objects.filter(facility=settings_obj.facility, user=lead_user, target_id=str(client_identified.pk))
    assert audit.filter(action=AuditLog.Action.VIEW_QUALIFIED).count() == 1

    export = reverse("core:client_export_json", args=person_args)
    assert client.get(export).status_code == 302
    assert not audit.filter(action=AuditLog.Action.EXPORT).exists()
    session = client.session
    session[SUDO_SESSION_KEY] = int(time()) + 120
    session.save()
    response = client.get(export)
    assert response.status_code == 200
    assert [entry["document_type"] for entry in response.json()["events"]] == [sample_event.document_type.name]
    assert audit.get(action=AuditLog.Action.EXPORT, target_type="Client-JSON").detail == {"format": "JSON"}

    restriction = reverse("core:client_restrict_processing", args=person_args)
    reason = Client.RestrictionReason.OBJECTION_PENDING
    response = client.post(restriction, {"reason": reason})
    assert response.status_code == 302 and response.url == detail
    client_identified.refresh_from_db()
    assert client_identified.processing_restricted
    assert audit.filter(action=AuditLog.Action.PROCESSING_RESTRICTED).exists()

    lift = reverse("core:client_lift_processing_restriction", args=person_args)
    response = client.post(lift)
    assert response.status_code == 302 and response.url == detail
    client_identified.refresh_from_db()
    assert not client_identified.processing_restricted
    assert audit.filter(action=AuditLog.Action.PROCESSING_RESTRICTION_LIFTED).exists()


def test_explicit_stale_offline_contact_is_not_silently_detached(
    client, staff_user, settings_obj, client_identified, doc_type_contact
):
    from django.utils import timezone

    from core.models import Event

    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    client.force_login(staff_user)
    url = reverse("core:event_create")
    payload = {
        "client": str(client_identified.pk),
        "document_type": str(doc_type_contact.pk),
        "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
    }
    replay = client.post(url, payload, headers={"X-Offline-Replay": "2", "Accept": "application/json"})
    assert replay.status_code == 422
    assert "X-Offline-Replay-Result" not in replay.headers
    assert not Event.objects.for_facility(settings_obj.facility).exists()
    assert "Zuordnung konnte nicht" in str(replay.json())

    assert client.post(url, payload).status_code == 302
    event = Event.objects.for_facility(settings_obj.facility).get()
    assert event.is_anonymous
    assert event.client_id is None


def test_free_text_review_hides_person_contacts_while_clients_are_off(
    facility, lead_user, settings_obj, sample_event, doc_type_contact, staff_user
):
    """Refs #2796: the review list follows the same person boundary as the contact list."""
    from django.http import Http404
    from django.utils import timezone

    from core.models import Event
    from core.services import free_text_review

    sample_event.data_json = {"notiz": "Person text"}
    sample_event.save(update_fields=["data_json"])
    anonymous = Event.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"notiz": "Anonymous text"},
        is_anonymous=True,
        created_by=staff_user,
    )

    def listed():
        return {entry.target_id for entry in free_text_review.list_page(facility, lead_user, "Event").entries}

    assert listed() == {sample_event.pk, anonymous.pk}
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    lead_user.refresh_from_db()
    assert listed() == {anonymous.pk}
    with pytest.raises(Http404):
        free_text_review.get_entry(facility, lead_user, "Event", sample_event.pk, "notiz")
    assert free_text_review.get_entry(facility, lead_user, "Event", anonymous.pk, "notiz").target_id == anonymous.pk
    settings_obj.feature_clients = True
    settings_obj.save(update_fields=["feature_clients"])
    lead_user.refresh_from_db()
    assert listed() == {sample_event.pk, anonymous.pk}


def test_statistics_event_csv_keeps_person_contacts_without_person_columns(
    facility, lead_user, settings_obj, sample_event, doc_type_contact, staff_user
):
    """Refs #2796, #1804 R2: the file keeps every contact counted in the total, only the person columns go."""
    import csv
    import io

    from django.utils import timezone

    from core.models import Event
    from core.services.dashboard.statistics import event_queryset_for_period
    from core.services.system.export import export_events_csv

    Event.objects.create(
        facility=facility,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={},
        is_anonymous=True,
        created_by=staff_user,
    )
    day = timezone.localdate()

    def rows():
        lines = list(csv.reader(io.StringIO("".join(export_events_csv(facility, day, day, user=lead_user)))))
        return [line[3:6] for line in lines[2:]]

    assert sorted(rows()) == sorted([["Test-ID-01", "Nur Pseudonym", "Unbekannt"], ["Anonym", "", ""]])
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    lead_user.refresh_from_db()
    exported = rows()
    assert len(exported) == event_queryset_for_period(facility, day, day).count() == 2
    assert sorted(exported) == sorted([["", "", ""], ["Anonym", "", ""]])
    assert "Test-ID-01" not in "".join(export_events_csv(facility, day, day, user=lead_user))


def test_event_import_does_not_detach_people_while_clients_are_off(
    settings, tmp_path, facility, admin_user, settings_obj, client_identified, doc_type_contact
):
    """Refs #2796: an import row names a person; it is refused instead of saved as an anonymous contact."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from core.models import Event, ImportJob
    from core.services import import_engine

    settings.MEDIA_ROOT = str(tmp_path)

    def run():
        upload = SimpleUploadedFile("import.csv", b"Datum;Person\n01.03.2026 09:30;Test-ID-01\n", "text/csv")
        job = import_engine.store_import_upload(
            facility, admin_user, upload, target_type=ImportJob.TargetType.EVENT, document_type=doc_type_contact
        )
        import_engine.apply_mapping(job, {"Datum": "occurred_at", "Person": "client_pseudonym"})
        return import_engine.run_import(job, admin_user, commit=True)

    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    result = run()
    assert result["errors"]
    assert "Test-ID-01" not in str(result)
    assert not Event.objects.for_facility(facility).exists()

    settings_obj.feature_clients = True
    settings_obj.save(update_fields=["feature_clients"])
    assert not run()["errors"]
    assert Event.objects.for_facility(facility).get().client_id == client_identified.pk


def test_import_form_offers_no_person_bound_import_while_clients_are_off(facility, settings_obj, doc_type_contact):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from core.forms.import_data import ImportUploadForm
    from core.models import ImportJob

    def form():
        data = {"target_type": ImportJob.TargetType.EVENT, "document_type": str(doc_type_contact.pk)}
        upload = SimpleUploadedFile("import.csv", b"Datum;Person\n", "text/csv")
        return ImportUploadForm(data, {"source_file": upload}, facility=facility)

    assert form().is_valid(), form().errors
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    refused = form()
    assert not refused.is_valid()
    assert "Das Modul „Personen“ ist ausgeschaltet." in refused.non_field_errors()


@pytest.mark.parametrize("people_on", [True, False])
def test_trash_blocker_hint_links_to_a_reachable_person_trash(people_on):
    """Refs #2796: with People off the person trash answers 404; the privacy area restores and anonymises."""
    from types import SimpleNamespace

    from django.template.loader import render_to_string

    features = {"clients", "cases"} if people_on else set()
    html = render_to_string(
        "core/config/partials/trash_blocker_hint.html",
        {"client_trashed_count": 1, "case_trashed_count": 1, "user": SimpleNamespace(facility_features=features)},
    )
    assert (f'href="{reverse("core:client_trash")}"' in html) is people_on
    assert (f'href="{reverse("core:privacy_clients")}"' in html) is not people_on
    assert (f'href="{reverse("core:case_trash")}"' in html) is people_on


def test_privacy_lookup_reaches_no_person_of_another_facility_for_either_lead(
    client, lead_user, client_identified, other_facility
):
    """Refs #3141: the retained-person lookup stays inside each lead's own facility.

    Both directions, search and detail, plus an anonymized record of the own
    facility, which the lookup must not offer either.
    """
    from django.utils import timezone

    from core.models import User

    client_identified.pseudonym = "Grenze Eigen"
    client_identified.save(update_fields=["pseudonym"])
    foreign_person = Client.objects.create(facility=other_facility, pseudonym="Grenze Fremd")
    anonymized_person = Client.objects.create(
        facility=client_identified.facility, pseudonym="Grenze Anonym", anonymized_at=timezone.now()
    )
    foreign_lead = User.objects.create_user(
        username="foreignlead", role=User.Role.LEAD, facility=other_facility, is_staff=True
    )
    search = reverse("core:privacy_clients", query={"q": "Grenze"})

    client.force_login(lead_user)
    response = client.get(search)
    assert response.status_code == 200
    assert b"Grenze Eigen" in response.content
    assert b"Grenze Fremd" not in response.content
    assert b"Grenze Anonym" not in response.content
    assert client.get(reverse("core:privacy_client_detail", args=[client_identified.pk])).status_code == 200
    assert client.get(reverse("core:privacy_client_detail", args=[foreign_person.pk])).status_code == 404
    assert client.get(reverse("core:privacy_client_detail", args=[anonymized_person.pk])).status_code == 404

    client.force_login(foreign_lead)
    response = client.get(search)
    assert response.status_code == 200
    assert b"Grenze Fremd" in response.content
    assert b"Grenze Eigen" not in response.content
    assert client.get(reverse("core:privacy_client_detail", args=[foreign_person.pk])).status_code == 200
    assert client.get(reverse("core:privacy_client_detail", args=[client_identified.pk])).status_code == 404
