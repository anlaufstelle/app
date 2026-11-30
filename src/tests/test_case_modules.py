from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.forms.config import DocumentTypeForm
from core.models import Activity, Case, Client, DocumentType, Event
from core.reporting.backends.case_metrics import CaseMetricsBackend
from core.reporting.registry import backend_is_available
from core.retention.proposals import build_retention_dashboard_context
from core.services.client.export import export_client_data
from core.services.dashboard.activity import log_activity
from core.services.events.crud import create_event
from core.services.events.feed import activities_for_feed_read
from core.services.system.offline import build_client_offline_bundle

pytestmark = pytest.mark.django_db


def disable(settings_obj, module):
    field = f"feature_{module}"
    setattr(settings_obj, field, False)
    settings_obj.save(update_fields=[field])


def test_cases_off_disables_work_area_but_keeps_record(client, admin_user, settings_obj, case_open, sample_event):
    sample_event.case = case_open
    sample_event.save(update_fields=["case"])
    disable(settings_obj, "cases")
    client.force_login(admin_user)
    for name in ("case_list", "case_create", "case_trash", "case_fields_partial", "cases_for_client"):
        assert client.get(reverse(f"core:{name}")).status_code == 404, name
    for name in ("case_detail", "case_update", "case_delete_request"):
        assert client.get(reverse(f"core:{name}", kwargs={"pk": case_open.pk})).status_code == 404, name
    for name in ("case_close", "case_reopen", "case_restore", "case_anonymize", "case_assign_event"):
        assert client.post(reverse(f"core:{name}", kwargs={"pk": case_open.pk})).status_code == 404, name
    assert client.post(reverse("core:case_remove_event", args=[case_open.pk, sample_event.pk])).status_code == 404
    for url in (
        reverse("core:client_detail", args=[case_open.client_id]),
        reverse("core:event_detail", args=[sample_event.pk]),
        reverse("core:event_list", query={"case": case_open.pk}),
        reverse("core:event_create", query={"case": case_open.pk}),
    ):
        response = client.get(url)
        assert response.status_code == 200
        assert case_open.title not in response.content.decode()
    assert "case" not in client.get(reverse("core:event_list", query={"case": case_open.pk})).context["filters"]
    event_create = client.get(reverse("core:event_create"))
    assert "case" not in event_create.context["meta_form"].fields
    assert b"data-cases-for-client-url" not in event_create.content
    assert b"client-new-case-btn" not in client.get(reverse("core:client_detail", args=[case_open.client_id])).content
    assert client.get(reverse("core:list_columns", args=["cases"])).status_code == 404
    assert client.post(reverse("core:list_bulk_review", args=["cases"])).status_code == 404
    assert client.post(reverse("core:list_bulk_execute", args=["cases"])).status_code == 404
    sample_event.refresh_from_db()
    assert sample_event.case_id == case_open.pk
    settings_obj.feature_cases = True
    settings_obj.save(update_fields=["feature_cases"])
    assert client.get(reverse("core:case_detail", args=[case_open.pk])).status_code == 200


def test_cases_off_ignores_assignment_in_event_service(staff_user, settings_obj, case_open, doc_type_contact):
    disable(settings_obj, "cases")
    event = create_event(
        facility=settings_obj.facility,
        user=staff_user,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        client=case_open.client,
        case=case_open,
        is_anonymous=False,
        data_json={},
    )
    assert event.case_id is None


def test_cases_off_filters_operational_projections(staff_user, settings_obj, case_open, sample_event):
    sample_event.case = case_open
    sample_event.save(update_fields=["case"])
    disable(settings_obj, "cases")
    facility = settings_obj.facility
    assert not backend_is_available(CaseMetricsBackend(), facility)
    assert DocumentType.EntityType.CASE not in dict(DocumentTypeForm(facility=facility).fields["entity_type"].choices)
    bundle = build_client_offline_bundle(staff_user, facility, case_open.client)
    assert bundle["cases"] == []
    assert bundle["events"][0]["case_pk"] is None
    assert case_open.title in str(export_client_data(case_open.client, facility, staff_user))
    assert bundle["client"]["can_view_cases"] is False


@pytest.mark.parametrize("module", ["cases", "episodes"])
def test_episodes_disabled_by_own_or_parent_switch(client, staff_user, settings_obj, case_open, episode, module):
    disable(settings_obj, module)
    client.force_login(staff_user)
    for name, args in (
        ("episode_create", [case_open.pk]),
        ("episode_update", [case_open.pk, episode.pk]),
        ("episode_fields_partial", []),
        ("quick_template_episode_case", []),
    ):
        assert client.get(reverse(f"core:{name}", args=args)).status_code == 404, name
    assert client.post(reverse("core:episode_close", args=[case_open.pk, episode.pk])).status_code == 404
    if module == "episodes":
        assert episode.title not in client.get(reverse("core:case_detail", args=[case_open.pk])).content.decode()
    assert DocumentType.EntityType.EPISODE not in dict(
        DocumentTypeForm(facility=settings_obj.facility).fields["entity_type"].choices
    )
    assert episode.title in str(export_client_data(case_open.client, settings_obj.facility, staff_user))


@pytest.mark.parametrize("module", ["cases", "goals"])
def test_goals_disabled_by_own_or_parent_switch(
    client, staff_user, settings_obj, case_open, outcome_goal, milestone, module
):
    disable(settings_obj, module)
    client.force_login(staff_user)
    for name, args in (
        ("goal_create", [case_open.pk]),
        ("goal_update", [case_open.pk, outcome_goal.pk]),
        ("goal_toggle", [case_open.pk, outcome_goal.pk]),
        ("milestone_create", [case_open.pk, outcome_goal.pk]),
        ("milestone_toggle", [case_open.pk, milestone.pk]),
        ("milestone_delete", [case_open.pk, milestone.pk]),
    ):
        assert client.post(reverse(f"core:{name}", args=args)).status_code == 404, name
    if module == "goals":
        assert outcome_goal.title not in client.get(reverse("core:case_detail", args=[case_open.pk])).content.decode()
    export = export_client_data(case_open.client, settings_obj.facility, staff_user)
    assert outcome_goal.title in str(export)
    assert milestone.title in str(export)


def test_cases_off_keeps_retention_and_legal_hold_access(client, admin_user, lead_user, settings_obj, case_open):
    case_open.client.contact_stage = Client.ContactStage.QUALIFIED
    case_open.client.save(update_fields=["contact_stage"])
    Case.objects.filter(pk=case_open.pk).update(created_at=timezone.now() - timedelta(days=370))
    disable(settings_obj, "cases")
    assert [case.pk for case in build_retention_dashboard_context(settings_obj.facility)["inactive_cases"]] == [
        case_open.pk
    ]
    client.force_login(admin_user)
    hold_page = client.get(reverse("core:case_legal_hold", args=[case_open.pk]))
    assert hold_page.status_code == 200
    assert hold_page.context["back_url"] == reverse("core:facility_legal_hold_list")
    client.force_login(lead_user)
    hold_page = client.get(reverse("core:case_legal_hold", args=[case_open.pk]))
    assert hold_page.status_code == 200
    assert hold_page.context["back_url"] == reverse("core:retention_dashboard")


def test_goals_off_hides_milestone_activity_but_keeps_case_activity(staff_user, settings_obj, case_open, milestone):
    facility = settings_obj.facility
    case_activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=case_open,
        action=Activity.Action.CASE_CREATED,
    )
    removed_milestone = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.DELETED,
        target=milestone,
        action=Activity.Action.MILESTONE_DELETED,
    )
    assert activities_for_feed_read(facility, staff_user).filter(pk=removed_milestone.pk).exists()
    disable(settings_obj, "goals")
    assert list(activities_for_feed_read(facility, staff_user).values_list("pk", flat=True)) == [case_activity.pk]


@pytest.mark.parametrize(
    "service,switch",
    [
        ("episode", "episodes"),
        ("episode", "cases"),
        ("episode", "clients"),
        ("goal", "goals"),
        ("goal", "cases"),
        ("milestone", "goals"),
        ("milestone", "clients"),
    ],
)
def test_case_record_services_refuse_a_switched_off_module(
    staff_user, settings_obj, case_open, outcome_goal, service, switch
):
    """Refs #2793, #2794: the services close the module themselves, not only the views."""
    from django.core.exceptions import ValidationError

    from core.models import Episode, Milestone, OutcomeGoal
    from core.services.case.episodes import create_episode
    from core.services.case.goals import create_goal, create_milestone

    calls = {
        "episode": lambda: create_episode(case_open, staff_user, title="Phase"),
        "goal": lambda: create_goal(case_open, staff_user, "Goal"),
        "milestone": lambda: create_milestone(outcome_goal, staff_user, "Step"),
    }
    model = {"episode": Episode, "goal": OutcomeGoal, "milestone": Milestone}[service]
    before = model.objects.count()
    disable(settings_obj, switch)
    with pytest.raises(ValidationError):
        calls[service]()
    assert model.objects.count() == before

    field = f"feature_{switch}"
    setattr(settings_obj, field, True)
    settings_obj.save(update_fields=[field])
    calls[service]()
    assert model.objects.count() == before + 1


def test_offline_replay_with_a_case_is_refused_while_cases_are_off(
    client, staff_user, settings_obj, case_open, doc_type_contact
):
    """Refs #2793: like a person under People off, a chosen case is not silently dropped from a replay."""
    url = reverse("core:event_create")
    payload = {
        "client": str(case_open.client_id),
        "case": str(case_open.pk),
        "document_type": str(doc_type_contact.pk),
        "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
    }
    replay = {"X-Offline-Replay": "2", "Accept": "application/json"}
    client.force_login(staff_user)
    disable(settings_obj, "cases")

    response = client.post(url, payload, headers=replay)
    assert response.status_code == 422
    assert "X-Offline-Replay-Result" not in response.headers
    assert "Fälle" in str(response.json())
    assert not Event.objects.filter(client=case_open.client).exists()

    without_case = client.post(url, {**payload, "case": ""}, headers=replay)
    assert without_case.status_code == 200
    assert Event.objects.get(client=case_open.client).case_id is None

    settings_obj.feature_cases = True
    settings_obj.save(update_fields=["feature_cases"])
    assert client.post(url, payload, headers=replay).status_code == 200
    assert Event.objects.filter(client=case_open.client, case=case_open).count() == 1


def test_event_service_refuses_a_replayed_case_while_cases_are_off(
    staff_user, settings_obj, case_open, doc_type_contact
):
    from django.core.exceptions import ValidationError

    disable(settings_obj, "cases")
    with pytest.raises(ValidationError):
        create_event(
            facility=settings_obj.facility,
            user=staff_user,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            client=case_open.client,
            is_anonymous=False,
            data_json={},
            preserve_person_link=True,
            preserve_case_link=True,
        )
    assert not Event.objects.filter(client=case_open.client).exists()
