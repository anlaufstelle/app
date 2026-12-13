"""Combined episode and goal links from a case contact. Refs #3206."""

from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, Event, LegalHold, Milestone, OutcomeGoal
from core.services.case.episodes import create_episode
from core.services.events import create_event

pytestmark = pytest.mark.django_db

ASSIGNED = (AuditLog.Action.EVENT_EPISODE_ASSIGNED, AuditLog.Action.EVENT_GOAL_ASSIGNED)
REMOVED = (AuditLog.Action.EVENT_EPISODE_REMOVED, AuditLog.Action.EVENT_GOAL_REMOVED)


@pytest.fixture
def contact(case_open, staff_user, doc_type_contact):
    return create_event(
        case_open.facility,
        staff_user,
        doc_type_contact,
        timezone.now(),
        {"dauer": 24},
        client=case_open.client,
        case=case_open,
    )


@pytest.fixture
def url(case_open):
    return reverse("core:case_contact_link", args=[case_open.pk])


@pytest.fixture
def links(contact, episode, outcome_goal, milestone):
    return {"event_id": contact.pk, "episode_id": episode.pk, "goal_id": outcome_goal.pk, "milestone_id": milestone.pk}


def _audit(contact):
    return AuditLog.objects.filter(target_id=contact.pk, action__in=ASSIGNED + REMOVED)


def _links(contact):
    contact.refresh_from_db()
    return contact.episode_id, contact.goal_id, contact.milestone_id


def _snapshot(contact):
    return _links(contact), contact.updated_at, set(_audit(contact).values_list("pk", flat=True))


def _assert_rejected(client, url, contact, links, status):
    before = _snapshot(contact)
    response = client.post(url, links, HTTP_HX_REQUEST="true")
    assert response.status_code == status
    assert _snapshot(contact) == before
    return response


def test_assign_both_repeat_and_remove(client, staff_user, case_open, url, contact, links):
    client.force_login(staff_user)
    destination = reverse("core:case_detail", args=[case_open.pk]) + "#case-event-list"
    response = client.post(url, links)
    assert response.status_code == 302
    assert response.url == destination
    assert _links(contact) == (links["episode_id"], links["goal_id"], links["milestone_id"])
    assert sorted(_audit(contact).values_list("action", flat=True)) == sorted(ASSIGNED)

    before = _snapshot(contact)
    assert client.post(url, links).url == destination
    assert _snapshot(contact) == before

    clear = {"event_id": contact.pk, "episode_id": "", "goal_id": "", "milestone_id": ""}
    assert client.post(url, clear).url == destination
    assert _links(contact) == (None, None, None)
    assert sorted(_audit(contact).values_list("action", flat=True)) == sorted(ASSIGNED + REMOVED)


def test_second_service_failure_rolls_back_first_write_and_audit(client, staff_user, url, contact, links):
    client.force_login(staff_user)

    def fail_goal(*args, **kwargs):
        assert _links(contact) == (links["episode_id"], None, None)
        assert _audit(contact).get().action == AuditLog.Action.EVENT_EPISODE_ASSIGNED
        raise ValidationError("Second link rejected")

    with patch("core.views.cases.set_event_goal", side_effect=fail_goal) as goal:
        response = _assert_rejected(client, url, contact, links, 409)
    goal.assert_called_once()
    assert response.headers["HX-Reswap"] == "none"
    assert b"Second link rejected" in response.content


@pytest.mark.parametrize("module", ["cases", "episodes", "goals", "both"])
def test_submitted_disabled_module_rejects_entire_form(client, staff_user, settings_obj, url, contact, links, module):
    if module in {"episodes", "both"}:
        settings_obj.feature_episodes = False
    if module in {"goals", "both"}:
        settings_obj.feature_goals = False
    if module == "cases":
        settings_obj.feature_cases = False
    settings_obj.save()
    client.force_login(staff_user)
    _assert_rejected(client, url, contact, links, 404)


@pytest.mark.parametrize("disabled", ["episodes", "goals"])
def test_omitted_module_keeps_existing_link(client, staff_user, settings_obj, url, contact, links, disabled):
    client.force_login(staff_user)
    assert client.post(url, links).status_code == 302
    setattr(settings_obj, f"feature_{disabled}", False)
    settings_obj.save()
    if disabled == "episodes":
        changes = {"goal_id": "", "milestone_id": ""}
        expected = (links["episode_id"], None, None)
        action = AuditLog.Action.EVENT_GOAL_REMOVED
    else:
        changes = {"episode_id": ""}
        expected = (None, links["goal_id"], links["milestone_id"])
        action = AuditLog.Action.EVENT_EPISODE_REMOVED
    assert client.post(url, {"event_id": contact.pk, **changes}).status_code == 302
    assert _links(contact) == expected
    assert sorted(_audit(contact).values_list("action", flat=True)) == sorted((*ASSIGNED, action))


@pytest.mark.parametrize("state", ["closed", "Case", "Client", "Event"])
def test_read_only_case_or_contact(client, staff_user, admin_user, case_open, url, contact, links, state):
    if state == "closed":
        case_open.status = Case.Status.CLOSED
        case_open.closed_at = timezone.now()
        case_open.save(update_fields=["status", "closed_at"])
    else:
        target = {"Case": case_open, "Client": case_open.client, "Event": contact}[state]
        LegalHold.objects.create(
            target_type=state, target_id=target.pk, facility=case_open.facility, created_by=admin_user, reason="Review"
        )
    client.force_login(staff_user)
    _assert_rejected(client, url, contact, links, 409)


@pytest.mark.parametrize("scope", ["other_case", "no_case", "hidden", "other_facility"])
def test_contact_must_be_visible_in_this_case(
    client, staff_user, second_facility_user, case_open, url, contact, links, scope
):
    if scope == "other_case":
        contact.case = Case.objects.create(client=case_open.client, facility=case_open.facility, title="Other")
    elif scope == "no_case":
        contact.case = None
    elif scope == "hidden":
        private = DocumentType.objects.create(
            facility=case_open.facility, name="Private", sensitivity=DocumentType.Sensitivity.HIGH
        )
        contact = Event.objects.create(
            facility=case_open.facility,
            client=case_open.client,
            case=case_open,
            document_type=private,
            occurred_at=timezone.now(),
        )
        links["event_id"] = contact.pk
    if scope in {"other_case", "no_case"}:
        contact.save(update_fields=["case"])
    client.force_login(second_facility_user if scope == "other_facility" else staff_user)
    _assert_rejected(client, url, contact, links, 404)


@pytest.mark.parametrize("invalid", ["episode", "goal", "milestone", "no_goal", "malformed"])
def test_invalid_reference_prevents_both_writes(client, staff_user, case_open, url, contact, links, invalid):
    other = Case.objects.create(client=case_open.client, facility=case_open.facility, title="Other")
    if invalid == "episode":
        links["episode_id"] = create_episode(other, staff_user, title="External").pk
    elif invalid == "goal":
        links["goal_id"] = OutcomeGoal.objects.create(case=other, title="Other goal", created_by=staff_user).pk
        links["milestone_id"] = ""
    elif invalid == "milestone":
        wrong_goal = OutcomeGoal.objects.create(case=case_open, title="Other goal", created_by=staff_user)
        links["milestone_id"] = Milestone.objects.create(goal=wrong_goal, title="Elsewhere").pk
    elif invalid == "no_goal":
        links["goal_id"] = ""
    else:
        links["event_id"] = "invalid"
    client.force_login(staff_user)
    _assert_rejected(client, url, contact, links, 404)


def test_staff_post_requires_csrf(staff_user, url, contact, links):
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff_user)
    _assert_rejected(client, url, contact, links, 403)


def test_get_cannot_change_links(client, staff_user, url, contact, links):
    client.force_login(staff_user)
    before = _snapshot(contact)
    assert client.get(url, links).status_code == 405
    assert _snapshot(contact) == before


def test_assistant_cannot_assign(client, assistant_user, url, contact, links):
    client.force_login(assistant_user)
    _assert_rejected(client, url, contact, links, 403)


def test_login_is_required(client, url, contact, links):
    before = _snapshot(contact)
    response = client.post(url, links)
    assert response.status_code == 302
    assert "next=" in response.url
    assert _snapshot(contact) == before
