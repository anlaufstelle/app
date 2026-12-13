"""A closed case file is read-only in the services until it is reopened (Refs #3202).

Every write to the case file is refused on the freshly locked row: the case,
its goals and milestones, its episodes and the links of its contacts. The
instances handed to the services are read before the case was closed, so the
refusal cannot come from a stale ``status`` on the caller's copy. Closing,
reopening and the record lifecycle stay possible; contacts that document the
person stay editable.
"""

from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.models import Activity, AuditLog, Case, Episode, Event, LegalHold
from core.models.outcome import Milestone, OutcomeGoal
from core.retention.legal_holds import create_hold_for_target, dismiss_legal_hold
from core.services.case import (
    achieve_goal,
    anonymize_case_now,
    assign_event_to_case,
    close_case,
    create_goal,
    create_milestone,
    create_or_get_case_deletion_request,
    delete_milestone,
    remove_event_from_case,
    reopen_case,
    restore_case,
    soft_delete_case,
    toggle_milestone,
    unachieve_goal,
    update_case,
    update_episode,
    update_goal,
)
from core.services.case.episodes import close_episode, create_episode, episode_basis_token, set_event_episode
from core.services.case.goals import milestone_form_state_token, set_event_goal, update_milestone
from core.services.events import create_event, soft_delete_event, update_event
from core.services.events.case_assignment import CaseAssignmentError
from core.services.list_bulk_actions import perform_bulk_action
from tests.test_list_bulk_actions import request_for, selection

pytestmark = pytest.mark.django_db

CLOSED = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."
CASE_BUDGET = "Das Zeitbudget eines geschlossenen Falls kann nicht geändert werden."
GOAL_BUDGET = "Änderungen am Zeitbudget sind nur bei offenen Fällen möglich."
EPISODE = "Episoden können nur für offene Fälle erstellt werden."
LINK = "Der Fall ist nicht mehr verfügbar oder nicht zugänglich."
HOLD = "Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."


@pytest.fixture
def record(facility, case_open, client_identified, doc_type_contact, staff_user, settings_obj):
    """A filled case file, read by the caller while the case was still open."""
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    goal = OutcomeGoal.objects.create(case=case_open, title="Wohnung", created_by=staff_user, time_budget_minutes=100)
    achieved = OutcomeGoal.objects.create(
        case=case_open,
        title="Arbeit",
        created_by=staff_user,
        is_achieved=True,
        achieved_at=timezone.localdate(),
    )
    milestone = Milestone.objects.create(goal=goal, title="Erstgespräch", time_budget_minutes=60)
    episode = Episode.objects.create(
        case=case_open, title="Aufnahme", started_at=timezone.localdate(), created_by=staff_user
    )

    def contact(**links):
        return Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 15},
            created_by=staff_user,
            **links,
        )

    rec = SimpleNamespace(
        case=Case.objects.get(pk=case_open.pk),
        goal=OutcomeGoal.objects.get(pk=goal.pk),
        achieved=OutcomeGoal.objects.get(pk=achieved.pk),
        milestone=Milestone.objects.get(pk=milestone.pk),
        episode=Episode.objects.get(pk=episode.pk),
        linked=contact(case=case_open),
        free=contact(),
        # A contact that already carries an episode and a goal: the links can be cleared.
        bound=contact(case=case_open, episode=episode, goal=goal, milestone=milestone),
    )
    rec.milestone_token = milestone_form_state_token(rec.milestone)
    rec.episode_token = episode_basis_token(rec.episode)
    return rec


def _close(case, user):
    # A separate instance closes the case: the caller's copies keep ``status=open``.
    close_case(Case.objects.get(pk=case.pk), user)


_OPERATIONS = {
    "update_case_title": (lambda r, u: update_case(r.case, u, title="Neuer Titel"), CLOSED),
    "update_case_lead": (lambda r, u: update_case(r.case, u, lead_user=u), CLOSED),
    "update_case_budget": (lambda r, u: update_case(r.case, u, time_budget_minutes=90), CASE_BUDGET),
    "create_goal": (lambda r, u: create_goal(r.case, u, "Neues Ziel"), CLOSED),
    "create_goal_with_budget": (lambda r, u: create_goal(r.case, u, "Neues Ziel", time_budget_minutes=30), GOAL_BUDGET),
    "update_goal": (lambda r, u: update_goal(r.goal, u, title="Neuer Zieltitel"), CLOSED),
    "update_goal_budget": (lambda r, u: update_goal(r.goal, u, time_budget_minutes=30), GOAL_BUDGET),
    "achieve_goal": (lambda r, u: achieve_goal(r.goal, u), CLOSED),
    "unachieve_goal": (lambda r, u: unachieve_goal(r.achieved, u), CLOSED),
    "create_milestone": (lambda r, u: create_milestone(r.goal, u, "Neuer Meilenstein"), CLOSED),
    "create_milestone_with_budget": (
        lambda r, u: create_milestone(r.goal, u, "Neuer Meilenstein", time_budget_minutes=30),
        GOAL_BUDGET,
    ),
    "update_milestone": (
        lambda r, u: update_milestone(r.milestone, u, title="Neuer Meilensteintitel", basis_token=r.milestone_token),
        CLOSED,
    ),
    "update_milestone_budget": (
        lambda r, u: update_milestone(
            r.milestone, u, title=r.milestone.title, basis_token=r.milestone_token, time_budget_minutes=30
        ),
        GOAL_BUDGET,
    ),
    "toggle_milestone": (lambda r, u: toggle_milestone(r.milestone, u), CLOSED),
    "delete_milestone": (lambda r, u: delete_milestone(r.milestone, u), CLOSED),
    "create_episode": (lambda r, u: create_episode(r.case, u, title="Neue Episode"), EPISODE),
    "update_episode": (
        lambda r, u: update_episode(r.episode, u, basis_token=r.episode_token, title="Neuer Episodentitel"),
        CLOSED,
    ),
    "close_episode": (lambda r, u: close_episode(r.episode, u), CLOSED),
    "assign_event_to_case": (lambda r, u: assign_event_to_case(r.case, r.free, u), CLOSED),
    "remove_event_from_case": (lambda r, u: remove_event_from_case(r.linked, u, expected_case=r.case), CLOSED),
    "set_event_episode": (lambda r, u: set_event_episode(r.case, r.linked, u, episode=r.episode), CLOSED),
    "set_event_goal": (lambda r, u: set_event_goal(r.case, r.linked, u, goal=r.goal, milestone=r.milestone), CLOSED),
    "clear_event_episode": (lambda r, u: set_event_episode(r.case, r.bound, u, episode=None), CLOSED),
    "clear_event_goal": (lambda r, u: set_event_goal(r.case, r.bound, u, goal=None, milestone=None), CLOSED),
}
_LINK_OPERATIONS = [
    "assign_event_to_case",
    "remove_event_from_case",
    "set_event_episode",
    "set_event_goal",
    "clear_event_episode",
    "clear_event_goal",
]


def _goal(title):
    return OutcomeGoal.objects.filter(title=title).values_list("title", "time_budget_minutes").first()


def _milestone(title):
    return Milestone.objects.filter(title=title).values_list("title", "time_budget_minutes").first()


def _links(event):
    return Event.objects.filter(pk=event.pk).values_list("case_id", "episode_id", "goal_id", "milestone_id").get()


# What each operation must have written once the case is open again: ``(read, expected)``.
_EFFECTS = {
    "update_case_title": (lambda r, u: Case.objects.get(pk=r.case.pk).title, lambda r, u: "Neuer Titel"),
    "update_case_lead": (lambda r, u: Case.objects.get(pk=r.case.pk).lead_user_id, lambda r, u: u.pk),
    "update_case_budget": (lambda r, u: Case.objects.get(pk=r.case.pk).time_budget_minutes, lambda r, u: 90),
    "create_goal": (lambda r, u: _goal("Neues Ziel"), lambda r, u: ("Neues Ziel", None)),
    "create_goal_with_budget": (lambda r, u: _goal("Neues Ziel"), lambda r, u: ("Neues Ziel", 30)),
    "update_goal": (lambda r, u: OutcomeGoal.objects.get(pk=r.goal.pk).title, lambda r, u: "Neuer Zieltitel"),
    "update_goal_budget": (lambda r, u: OutcomeGoal.objects.get(pk=r.goal.pk).time_budget_minutes, lambda r, u: 30),
    "achieve_goal": (lambda r, u: OutcomeGoal.objects.get(pk=r.goal.pk).is_achieved, lambda r, u: True),
    "unachieve_goal": (lambda r, u: OutcomeGoal.objects.get(pk=r.achieved.pk).is_achieved, lambda r, u: False),
    "create_milestone": (lambda r, u: _milestone("Neuer Meilenstein"), lambda r, u: ("Neuer Meilenstein", None)),
    "create_milestone_with_budget": (
        lambda r, u: _milestone("Neuer Meilenstein"),
        lambda r, u: ("Neuer Meilenstein", 30),
    ),
    "update_milestone": (
        lambda r, u: Milestone.objects.get(pk=r.milestone.pk).title,
        lambda r, u: "Neuer Meilensteintitel",
    ),
    "update_milestone_budget": (
        lambda r, u: Milestone.objects.get(pk=r.milestone.pk).time_budget_minutes,
        lambda r, u: 30,
    ),
    "toggle_milestone": (lambda r, u: Milestone.objects.get(pk=r.milestone.pk).is_completed, lambda r, u: True),
    "delete_milestone": (lambda r, u: Milestone.objects.filter(pk=r.milestone.pk).exists(), lambda r, u: False),
    "create_episode": (
        lambda r, u: Episode.objects.filter(case_id=r.case.pk, title="Neue Episode").count(),
        lambda r, u: 1,
    ),
    "update_episode": (lambda r, u: Episode.objects.get(pk=r.episode.pk).title, lambda r, u: "Neuer Episodentitel"),
    "close_episode": (lambda r, u: Episode.objects.get(pk=r.episode.pk).ended_at is not None, lambda r, u: True),
    "assign_event_to_case": (lambda r, u: _links(r.free)[0], lambda r, u: r.case.pk),
    "remove_event_from_case": (lambda r, u: _links(r.linked)[0], lambda r, u: None),
    "set_event_episode": (lambda r, u: _links(r.linked)[1], lambda r, u: r.episode.pk),
    "set_event_goal": (lambda r, u: _links(r.linked)[2:], lambda r, u: (r.goal.pk, r.milestone.pk)),
    "clear_event_episode": (lambda r, u: _links(r.bound)[1], lambda r, u: None),
    "clear_event_goal": (lambda r, u: _links(r.bound)[2:], lambda r, u: (None, None)),
}


def test_every_operation_names_its_effect():
    assert set(_EFFECTS) == set(_OPERATIONS)


def _snapshot(rec):
    """Every row a refused operation could have written, plus the audit and timeline counts."""
    case_pk = rec.case.pk
    return {
        "case": Case.objects.filter(pk=case_pk).values().get(),
        "goals": list(OutcomeGoal.objects.filter(case_id=case_pk).order_by("pk").values()),
        "milestones": list(Milestone.objects.filter(goal__case_id=case_pk).order_by("pk").values()),
        "episodes": list(Episode.objects.filter(case_id=case_pk).order_by("pk").values()),
        "events": list(
            Event.objects.filter(pk__in=[rec.linked.pk, rec.free.pk, rec.bound.pk])
            .order_by("pk")
            .values("pk", "case_id", "episode_id", "goal_id", "milestone_id", "updated_at")
        ),
        "audit": AuditLog.objects.count(),
        "activity": Activity.objects.count(),
    }


@pytest.mark.parametrize("operation", list(_OPERATIONS))
def test_closed_case_refuses_the_write_without_any_trace(record, staff_user, lead_user, operation):
    run, message = _OPERATIONS[operation]
    _close(record.case, lead_user)
    before = _snapshot(record)

    with pytest.raises(ValidationError) as refused:
        run(record, staff_user)

    assert refused.value.messages == [message]
    assert _snapshot(record) == before


@pytest.mark.parametrize("operation", list(_OPERATIONS))
def test_reopened_case_accepts_the_same_write_again(record, staff_user, lead_user, operation):
    run, _message = _OPERATIONS[operation]
    read, expected = _EFFECTS[operation]
    _close(record.case, lead_user)
    reopen_case(Case.objects.get(pk=record.case.pk), lead_user)
    assert read(record, staff_user) != expected(record, staff_user)

    run(record, staff_user)

    assert read(record, staff_user) == expected(record, staff_user)


@pytest.mark.parametrize("operation", list(_OPERATIONS))
def test_hold_message_wins_over_the_closed_case(record, facility, staff_user, lead_user, admin_user, operation):
    run, _message = _OPERATIONS[operation]
    _close(record.case, lead_user)
    LegalHold.objects.create(
        facility=facility, target_type="Case", target_id=record.case.pk, reason="Sichern", created_by=admin_user
    )
    before = _snapshot(record)

    with pytest.raises(ValidationError) as refused:
        run(record, staff_user)

    assert refused.value.messages == [HOLD]
    assert _snapshot(record) == before


@pytest.mark.parametrize("operation", _LINK_OPERATIONS)
def test_contact_links_reveal_neither_hold_nor_status_to_a_role_without_access(
    record, facility, assistant_user, lead_user, admin_user, operation
):
    """The access boundary comes first: a role that may not link contacts learns nothing about the case."""
    run, _message = _OPERATIONS[operation]
    _close(record.case, lead_user)
    LegalHold.objects.create(
        facility=facility, target_type="Case", target_id=record.case.pk, reason="Sichern", created_by=admin_user
    )
    before = _snapshot(record)

    with pytest.raises(ValidationError) as refused:
        run(record, assistant_user)

    assert refused.value.messages == [LINK]
    assert _snapshot(record) == before


def _new_contact(record, user, doc_type):
    return create_event(
        facility=record.case.facility,
        user=user,
        document_type=doc_type,
        occurred_at=timezone.now(),
        data_json={},
        client=record.case.client,
        case=record.case,
    )


def test_create_event_keeps_the_field_refusal_and_lets_the_hold_win(
    record, facility, staff_user, lead_user, admin_user, doc_type_contact
):
    _close(record.case, lead_user)
    events = Event.objects.count()

    with pytest.raises(CaseAssignmentError) as refused:
        _new_contact(record, staff_user, doc_type_contact)
    assert refused.value.message_dict == {"case": [LINK]}

    LegalHold.objects.create(
        facility=facility, target_type="Case", target_id=record.case.pk, reason="Sichern", created_by=admin_user
    )
    before = _snapshot(record)
    with pytest.raises(ValidationError) as held:
        _new_contact(record, staff_user, doc_type_contact)

    assert not isinstance(held.value, CaseAssignmentError)
    assert held.value.messages == [HOLD]
    assert _snapshot(record) == before
    assert Event.objects.count() == events


def test_closing_and_reopening_still_work_on_the_fresh_row(record, lead_user):
    stale = record.case
    _close(stale, lead_user)
    audit = AuditLog.objects.count()

    # A second close is a no-op on the closed row, not a refusal.
    close_case(stale, lead_user)
    assert AuditLog.objects.count() == audit

    reopen_case(stale, lead_user)
    stale.refresh_from_db()
    assert stale.status == Case.Status.OPEN


def test_lifecycle_of_a_closed_case_is_unchanged(record, facility, staff_user, lead_user, admin_user):
    _close(record.case, lead_user)
    case = Case.objects.get(pk=record.case.pk)

    request, created = create_or_get_case_deletion_request(case, staff_user, reason="Fall beenden")
    assert created and request.status == request.Status.PENDING

    hold = create_hold_for_target(facility, target_type="Case", target_id=case.pk, user=admin_user, reason="Sichern")
    dismiss_legal_hold(hold, admin_user)

    soft_delete_case(case, staff_user)
    case.refresh_from_db()
    assert case.is_deleted and case.status == Case.Status.CLOSED

    restore_case(case, admin_user)
    case.refresh_from_db()
    assert not case.is_deleted

    soft_delete_case(case, staff_user)
    anonymize_case_now(Case.objects.get(pk=case.pk), admin_user)
    case.refresh_from_db()
    assert case.anonymized_at is not None


def test_contacts_of_a_closed_case_stay_editable_and_deletable(record, staff_user, lead_user):
    """The contacts document the person, not only the case file."""
    _close(record.case, lead_user)
    contact = Event.objects.get(pk=record.linked.pk)

    update_event(contact, staff_user, {"dauer": 45})
    contact.refresh_from_db()
    assert contact.data_json["dauer"] == 45
    assert contact.case_id == record.case.pk

    soft_delete_event(contact, staff_user)
    contact.refresh_from_db()
    assert contact.is_deleted


class TestBulkLeadChange:
    """The case list action "Fallverantwortliche Fachkraft ändern" refuses closed cases."""

    def test_preview_marks_only_the_closed_case_as_not_changeable(self, staff_user, case_open, case_closed):
        rows = selection(staff_user, "cases", "assign", [case_open, case_closed])["rows"]

        by_id = {row["object_id"]: row for row in rows}
        assert by_id[str(case_open.pk)]["eligible"] is True
        assert by_id[str(case_open.pk)]["message"] == ""
        assert by_id[str(case_closed.pk)]["eligible"] is False
        assert by_id[str(case_closed.pk)]["message"] == CLOSED

    def test_case_closed_after_the_preview_keeps_its_lead(self, staff_user, lead_user, case_open, client_identified):
        other = Case.objects.create(
            facility=case_open.facility, client=client_identified, title="Zweiter Fall", created_by=staff_user
        )
        token = selection(staff_user, "cases", "assign", [case_open, other])["token"]
        _close(case_open, lead_user)
        audit = AuditLog.objects.filter(action=AuditLog.Action.CASE_UPDATE).count()

        results = perform_bulk_action(request_for(staff_user), token, assignee_id=str(lead_user.pk))

        by_id = {row["object_id"]: row for row in results}
        assert by_id[str(case_open.pk)]["status"] == "error"
        assert by_id[str(case_open.pk)]["message"] == CLOSED
        assert by_id[str(other.pk)]["status"] == "done"
        case_open.refresh_from_db()
        other.refresh_from_db()
        assert case_open.lead_user_id is None
        assert other.lead_user_id == lead_user.pk
        assert AuditLog.objects.filter(action=AuditLog.Action.CASE_UPDATE).count() == audit + 1

    def test_hold_message_wins_for_a_held_closed_case(self, staff_user, lead_user, admin_user, case_open, case_closed):
        held = Case.objects.create(
            facility=case_open.facility, client=case_open.client, title="Gehalten", created_by=staff_user
        )
        token = selection(staff_user, "cases", "assign", [held])["token"]
        _close(held, lead_user)
        for case in (held, case_closed):
            LegalHold.objects.create(
                facility=case.facility, target_type="Case", target_id=case.pk, reason="Sichern", created_by=admin_user
            )
        audit = AuditLog.objects.count()

        rows = selection(staff_user, "cases", "assign", [case_open, case_closed])["rows"]
        results = perform_bulk_action(request_for(staff_user), token, assignee_id=str(lead_user.pk))

        by_id = {row["object_id"]: row for row in rows}
        assert (by_id[str(case_closed.pk)]["eligible"], by_id[str(case_closed.pk)]["message"]) == (False, HOLD)
        assert (by_id[str(case_open.pk)]["eligible"], by_id[str(case_open.pk)]["message"]) == (True, "")
        assert [(row["status"], row["message"]) for row in results] == [("error", HOLD)]
        held.refresh_from_db()
        assert held.lead_user_id is None
        assert AuditLog.objects.count() == audit
