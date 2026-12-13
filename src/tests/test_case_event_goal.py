import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import AuditLog, Case, Event, LegalHold
from core.services.case.cases import assign_event_to_case, close_case, remove_event_from_case
from core.services.case.goals import create_goal, create_milestone, delete_milestone
from core.services.case.state_contract import EVENT_WRITE_GONE_MESSAGE
from core.services.events import create_event
from core.services.events.crud import event_form_state_token
from tests._row_lock_helpers import mitschnitt

pytestmark = pytest.mark.django_db


@pytest.fixture
def contact(facility, staff_user, doc_type_contact, case_open):
    return create_event(
        facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 20}, client=case_open.client, case=case_open
    )


def test_assignment_is_audited_without_invalidating_the_event_form(contact, case_open, staff_user):
    from core.services.case.goals import set_event_goal

    goal = create_goal(case_open, staff_user, "Beratung")
    milestone = create_milestone(goal, staff_user, "Erstgespräch")
    form_state = event_form_state_token(contact)
    set_event_goal(case_open, contact, staff_user, goal=goal, milestone=milestone)
    contact.refresh_from_db()

    assert (contact.goal, contact.milestone) == (goal, milestone)
    assert event_form_state_token(contact) == form_state
    detail = AuditLog.objects.get(action=AuditLog.Action.EVENT_GOAL_ASSIGNED, target_id=contact.pk).detail
    assert detail == {"case_id": str(case_open.pk), "goal_id": str(goal.pk), "milestone_id": str(milestone.pk)}

    delete_milestone(milestone, staff_user)
    contact.refresh_from_db()
    assert (contact.goal, contact.milestone) == (goal, None)
    set_event_goal(case_open, contact, staff_user)
    contact.refresh_from_db()
    assert contact.goal is None
    assert AuditLog.objects.filter(action=AuditLog.Action.EVENT_GOAL_REMOVED, target_id=contact.pk).exists()


def test_moving_or_removing_the_contact_clears_both_links(contact, case_open, staff_user):
    from core.services.case.goals import set_event_goal

    target = Case.objects.create(facility=case_open.facility, client=case_open.client, title="Anderer Fall")
    goal = create_goal(case_open, staff_user, "Beratung")
    milestone = create_milestone(goal, staff_user, "Erstgespräch")
    set_event_goal(case_open, contact, staff_user, goal=goal, milestone=milestone)
    assign_event_to_case(target, contact, staff_user)
    contact.refresh_from_db()
    assert (contact.goal, contact.milestone) == (None, None)

    with pytest.raises(ValidationError):
        set_event_goal(case_open, contact, staff_user, goal=goal)

    target_goal = create_goal(target, staff_user, "Beratung")
    with pytest.raises(ValidationError):
        set_event_goal(target, contact, staff_user, goal=target_goal, milestone=milestone)

    set_event_goal(target, contact, staff_user, goal=target_goal)
    remove_event_from_case(contact, staff_user, expected_case=target)
    contact.refresh_from_db()
    assert (contact.case, contact.goal, contact.milestone) == (None, None, None)


def test_contact_moved_before_the_event_lock_cannot_be_linked_to_the_old_goal(contact, case_open, staff_user):
    from core.services.case.goals import set_event_goal

    target = Case.objects.create(facility=case_open.facility, client=case_open.client, title="Anderer Fall")
    goal = create_goal(case_open, staff_user, "Beratung")
    milestone = create_milestone(goal, staff_user, "Erstgespräch")
    with mitschnitt() as recording:
        recording.nach_sperre("core_client", lambda: Event.objects.filter(pk=contact.pk).update(case=target))
        with pytest.raises(ValidationError) as error:
            set_event_goal(case_open, contact, staff_user, goal=goal, milestone=milestone)

    assert error.value.messages == [EVENT_WRITE_GONE_MESSAGE]
    assert recording.offene_schranken() == []
    assert [query.traegt(case_id=[case_open.pk]) for query in recording.sperren("core_event")] == [True]
    contact.refresh_from_db()
    assert (contact.goal_id, contact.milestone_id) == (None, None)
    assert not AuditLog.objects.filter(action=AuditLog.Action.EVENT_GOAL_ASSIGNED, target_id=contact.pk).exists()


def test_contact_hold_prevents_goal_assignment(contact, case_open, staff_user, admin_user):
    from core.services.case.goals import set_event_goal

    goal = create_goal(case_open, staff_user, "Beratung")
    LegalHold.objects.create(
        facility=case_open.facility,
        target_type="Event",
        target_id=contact.pk,
        reason="Ermittlungsverfahren",
        created_by=admin_user,
    )
    with pytest.raises(ValidationError):
        set_event_goal(case_open, contact, staff_user, goal=goal)
    contact.refresh_from_db()
    assert contact.goal_id is None


def test_closed_case_rejects_goal_assignment_from_a_stale_form(contact, case_open, staff_user):
    from core.services.case.goals import set_event_goal

    goal = create_goal(case_open, staff_user, "Beratung")
    close_case(Case.objects.get(pk=case_open.pk), staff_user)

    with pytest.raises(ValidationError) as refused:
        set_event_goal(case_open, contact, staff_user, goal=goal)
    # Refs #3202: the read-only message of the closed case.
    assert refused.value.messages == ["Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."]

    contact.refresh_from_db()
    assert contact.goal_id is None
    assert not AuditLog.objects.filter(action=AuditLog.Action.EVENT_GOAL_ASSIGNED, target_id=contact.pk).exists()


def test_contact_time_fields_are_in_access_export_and_offline_bundle(
    contact, case_open, staff_user, admin_user, assistant_user
):
    from core.services.case.episodes import create_episode, set_event_episode
    from core.services.case.goals import set_event_goal
    from core.services.client.export import export_client_data, render_client_export_html
    from core.services.system.facility_export import build_facility_export
    from core.services.system.offline import build_client_offline_bundle

    goal = create_goal(case_open, staff_user, "Beratungsziel")
    milestone = create_milestone(goal, staff_user, "Nächste Etappe")
    episode = create_episode(case_open, staff_user, title="Begleitung")
    set_event_goal(case_open, contact, staff_user, goal=goal, milestone=milestone)
    set_event_episode(case_open, contact, staff_user, episode=episode)
    contact.is_billable = True
    contact.save(update_fields=["is_billable"])

    person = case_open.client
    facility = case_open.facility
    contact_export = export_client_data(person, facility, admin_user)["events"][0]
    assert (contact_export["goal"], contact_export["milestone"]) == (goal.title, milestone.title)
    assert (contact_export["episode"], contact_export["is_billable"]) == (episode.title, True)
    rendered = render_client_export_html(person, facility, admin_user)
    assert milestone.title in rendered and episode.title in rendered
    events = build_facility_export(facility, with_file_hashes=False)["entities"]["events"]
    export = next(row for row in events if row["id"] == str(contact.pk))
    assert (export["goal_id"], export["milestone_id"]) == (str(goal.pk), str(milestone.pk))
    assert (export["episode_id"], export["is_billable"]) == (str(episode.pk), True)
    bundle = build_client_offline_bundle(staff_user, facility, person)
    offline = next(row for row in bundle["events"] if row["pk"] == str(contact.pk))
    assert (offline["goal_pk"], offline["milestone_pk"]) == (str(goal.pk), str(milestone.pk))
    assert offline["episode_pk"] == str(episode.pk)
    assistant_bundle = build_client_offline_bundle(assistant_user, facility, person)
    assistant_contact = next(row for row in assistant_bundle["events"] if row["pk"] == str(contact.pk))
    assert (assistant_contact["goal_pk"], assistant_contact["milestone_pk"]) == (None, None)


def test_trash_preserves_links_until_the_case_is_anonymized(contact, case_open, staff_user):
    from core.services.case.deletion import anonymize_case, soft_delete_case
    from core.services.case.goals import set_event_goal

    goal = create_goal(case_open, staff_user, "Beratung")
    milestone = create_milestone(goal, staff_user, "Erstgespräch")
    set_event_goal(case_open, contact, staff_user, goal=goal, milestone=milestone)
    soft_delete_case(case_open, staff_user)
    contact.refresh_from_db()
    assert (contact.goal_id, contact.milestone_id) == (goal.pk, milestone.pk)

    anonymize_case(case_open, trigger="retention")
    contact.refresh_from_db()
    assert (contact.case_id, contact.goal_id, contact.milestone_id) == (None, None, None)
