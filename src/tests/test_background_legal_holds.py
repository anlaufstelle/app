"""Background mutations preserve a held record and its evidence."""

from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.messages import get_messages
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, Case, Client, LegalHold, Settings
from core.retention.enforcement import enforce_activities
from core.retention.legal_holds import create_hold_for_target, dismiss_legal_hold
from core.services.case.workitems import create_workitem
from core.services.dashboard import log_activity
from core.services.knowledge import save_article
from core.views import knowledge

pytestmark = pytest.mark.django_db


def _hold(target, admin_user):
    return create_hold_for_target(
        target.facility, target_type=type(target).__name__, target_id=target.pk, user=admin_user, reason="AZ 12"
    )


def test_purge_uses_same_hold_scope_as_record_writes(facility, admin_user, doc_type_client_profile, case_event):
    free = Client.objects.create(
        facility=facility, document_type=doc_type_client_profile, data_json={"orphan": "Untethered"}
    )
    held = case_event.client
    held.document_type = doc_type_client_profile
    held.data_json = {"orphan": "Evidence"}
    held.save(update_fields=["document_type", "data_json"])
    hold = _hold(case_event, admin_user)
    dry_run = StringIO()
    call_command("purge_orphan_field_data", "--dry-run", stdout=dry_run)
    assert "1 durch Aufbewahrungssperre geschützt" in dry_run.getvalue()
    call_command("purge_orphan_field_data", stdout=StringIO())

    held.refresh_from_db()
    free.refresh_from_db()
    assert held.data_json == {"orphan": "Evidence"}
    assert free.data_json == {}
    dismiss_legal_hold(hold, admin_user)
    call_command("purge_orphan_field_data", stdout=StringIO())
    held.refresh_from_db()
    assert held.data_json == {}


def _orphan_record(kind, facility, staff_user, case_event, episode):
    """A record of ``kind`` with one orphan dynamic key, written without signals."""
    from core.models import DocumentType, Episode, Event, WorkItem

    model, record = {
        "event": (Event, case_event),
        "case": (Case, case_event.case),
        "episode": (Episode, episode),
        "workitem": (
            WorkItem,
            WorkItem.objects.create(facility=facility, client=case_event.client, created_by=staff_user, title="Task"),
        ),
    }[kind]
    document_type = DocumentType.objects.create(
        facility=facility, name=f"Typ ohne Felder {kind}", entity_type=getattr(DocumentType.EntityType, kind.upper())
    )
    model.objects.filter(pk=record.pk).update(document_type=document_type, data_json={"orphan": "Evidence"})
    return model, record.pk


@pytest.mark.parametrize(
    ("kind", "hold_target"),
    [("event", "case"), ("case", "event"), ("episode", "client"), ("workitem", "client")],
)
def test_purge_keeps_orphan_data_of_every_held_record_type(
    kind, hold_target, facility, admin_user, staff_user, case_event, episode
):
    """Each carrier follows the hold scope of its own writes (Refs #3123)."""
    model, pk = _orphan_record(kind, facility, staff_user, case_event, episode)
    hold = _hold({"case": case_event.case, "event": case_event, "client": case_event.client}[hold_target], admin_user)

    output = StringIO()
    call_command("purge_orphan_field_data", stdout=output)
    assert model.objects.get(pk=pk).data_json == {"orphan": "Evidence"}
    assert "1 durch Aufbewahrungssperre geschützt" in output.getvalue()

    dismiss_legal_hold(hold, admin_user)
    call_command("purge_orphan_field_data", stdout=StringIO())
    assert model.objects.get(pk=pk).data_json == {}


def test_purge_of_a_task_ignores_holds_on_the_cases_of_the_person(
    facility, admin_user, staff_user, case_event, episode
):
    """Task writes check only the direct person hold; so does the purge."""
    model, pk = _orphan_record("workitem", facility, staff_user, case_event, episode)
    _hold(case_event.case, admin_user)
    call_command("purge_orphan_field_data", stdout=StringIO())
    assert model.objects.get(pk=pk).data_json == {}


def test_purge_dry_run_takes_no_locks(facility, admin_user, staff_user, case_event, episode):
    """A dry run reads only; it must not block writers or configuration changes."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    model, pk = _orphan_record("event", facility, staff_user, case_event, episode)
    _orphan_record("workitem", facility, staff_user, case_event, episode)
    _hold(case_event, admin_user)
    output = StringIO()
    with CaptureQueriesContext(connection) as queries:
        call_command("purge_orphan_field_data", "--dry-run", stdout=output)
    statements = [query["sql"] for query in queries.captured_queries]
    assert not [sql for sql in statements if "FOR UPDATE" in sql or "pg_advisory" in sql]
    assert "1 Key(s) entfernt" in output.getvalue()
    assert "1 durch Aufbewahrungssperre geschützt" in output.getvalue()
    assert model.objects.get(pk=pk).data_json == {"orphan": "Evidence"}


@pytest.mark.parametrize("hold_target", ["client", "case"])
def test_activity_sweep_preserves_event_activity_for_inherited_hold(
    hold_target, facility, admin_user, case_event, settings_obj
):
    now = timezone.now()
    activity = log_activity(
        facility=facility,
        actor=admin_user,
        verb=Activity.Verb.CREATED,
        target=case_event,
        action=Activity.Action.EVENT_CREATED,
    )
    Activity.objects.filter(pk=activity.pk).update(occurred_at=now - timedelta(days=800))
    hold = _hold(getattr(case_event, hold_target), admin_user)
    assert enforce_activities(facility, settings_obj, now, dry_run=True)["count"] == 0
    assert enforce_activities(facility, settings_obj, now, dry_run=False)["count"] == 0
    assert Activity.objects.filter(pk=activity.pk).exists()
    dismiss_legal_hold(hold, admin_user)
    assert enforce_activities(facility, settings_obj, now, dry_run=False)["count"] == 1


@pytest.mark.parametrize("hold_target", ["case", "event"])
def test_activity_clock_of_held_cases_keeps_running(hold_target, facility, admin_user, case_open, case_event):
    """The activity clock is a retention anchor, not held content (Refs #3123).

    It keeps advancing during a hold, as on ``main``; the hold itself defers
    the deletion while it lasts.
    """
    old = timezone.now() - timedelta(days=2)
    Case.objects.filter(pk=case_open.pk).update(created_at=old, last_activity_at=old)
    free = Case.objects.create(facility=facility, client=case_open.client, title="Free")
    Case.objects.filter(pk=free.pk).update(created_at=old, last_activity_at=old)
    hold = _hold(case_open if hold_target == "case" else case_event, admin_user)

    create_workitem(facility, admin_user, client=case_open.client, title="Task")
    case_open.refresh_from_db()
    free.refresh_from_db()
    assert case_open.last_activity_at > old
    assert free.last_activity_at > old
    assert LegalHold.objects.filter(pk=hold.pk, dismissed_at__isnull=True).exists()


def test_archive_rejected_by_late_hold_shows_only_the_error(client, facility, admin_user, settings_obj, monkeypatch):
    Settings.objects.filter(pk=settings_obj.pk).update(legal_hold_article_enabled=True)
    article = save_article(
        facility,
        admin_user,
        {"artikel-titel": "Test", "artikel-kategorie": "ablaeufe", "artikel-inhalt": "Evidence"},
        publish=True,
    )
    archive = knowledge.archive_article

    def archive_with_new_hold(*args, **kwargs):
        create_hold_for_target(
            facility,
            target_type="KnowledgeArticle",
            target_id=article.pk,
            user=admin_user,
            reason="AZ 12",
            review_on=timezone.localdate(),
        )
        return archive(*args, **kwargs)

    monkeypatch.setattr(knowledge, "archive_article", archive_with_new_hold)
    client.force_login(admin_user)
    response = client.post(
        reverse("core:knowledge_archive", args=[article.pk]), {"revision": article.latest_revision_id}
    )
    assert response.status_code == 303
    messages = [(message.level_tag, str(message)) for message in get_messages(response.wsgi_request)]
    assert len(messages) == 1
    assert messages[0][0] == "error"
    assert "Aufbewahrungssperre" in messages[0][1]
    article.refresh_from_db()
    assert article.archived_at is None


def test_redacting_merge_source_preserves_activities_of_the_held_moved_event(
    facility, admin_user, lead_user, doc_type_contact
):
    from core.models import Event
    from core.services.client.main import anonymize_client
    from core.services.client.merge import merge_clients

    source = Client.objects.create(facility=facility, pseudonym="Source", contact_stage=Client.ContactStage.IDENTIFIED)
    target = Client.objects.create(facility=facility, pseudonym="Target", contact_stage=Client.ContactStage.IDENTIFIED)
    events = [
        Event.objects.create(
            facility=facility, client=source, document_type=doc_type_contact, occurred_at=timezone.now()
        )
        for _ in range(2)
    ]
    activities = [
        log_activity(
            facility=facility,
            actor=admin_user,
            verb=Activity.Verb.CREATED,
            target=event,
            action=Activity.Action.EVENT_CREATED,
        )
        for event in events
    ]
    merge_clients(source, target, lead_user)
    source.refresh_from_db()
    _hold(events[0], admin_user)

    anonymize_client(source)

    for activity in activities:
        activity.refresh_from_db()
    assert activities[0].context["action"] == Activity.Action.EVENT_CREATED
    assert activities[1].context["action"] == Activity.Action.REDACTED
    source.refresh_from_db()
    assert source.anonymized_at is not None


def test_activity_sweep_preserves_old_task_activity_for_held_person(
    facility, admin_user, client_identified, settings_obj
):
    now = timezone.now()
    task = create_workitem(facility, admin_user, client=client_identified, title="Aktivität unter Hold")
    activity = Activity.objects.get(context__action=Activity.Action.WORKITEM_CREATED, target_id=task.pk)
    Activity.objects.filter(pk=activity.pk).update(occurred_at=now - timedelta(days=800))
    hold = _hold(client_identified, admin_user)

    assert enforce_activities(facility, settings_obj, now, dry_run=True)["count"] == 0
    assert enforce_activities(facility, settings_obj, now, dry_run=False)["count"] == 0
    assert Activity.objects.filter(pk=activity.pk).exists()

    dismiss_legal_hold(hold, admin_user)
    assert enforce_activities(facility, settings_obj, now, dry_run=False)["count"] == 1
