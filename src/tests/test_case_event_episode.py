from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, Event, LegalHold
from core.services.case.cases import assign_event_to_case, remove_event_from_case
from core.services.case.episodes import create_episode
from core.services.events import create_event
from core.services.events.crud import event_form_state_token

pytestmark = pytest.mark.django_db


@pytest.fixture
def contact(facility, staff_user, case_open, doc_type_contact):
    return create_event(
        facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 28}, client=case_open.client, case=case_open
    )


def test_episode_link_is_audited_and_does_not_invalidate_event_form(case_open, staff_user, contact):
    from core.services.case.episodes import set_event_episode

    past = timezone.localdate() - timedelta(days=30)
    episode = create_episode(case_open, staff_user, title="Erstkontakt", started_at=past, ended_at=past)
    form_state = event_form_state_token(contact)
    set_event_episode(case_open, contact, staff_user, episode=episode)
    set_event_episode(case_open, contact, staff_user, episode=episode)
    contact.refresh_from_db()
    assert contact.episode_id == episode.pk
    assert event_form_state_token(contact) == form_state
    detail = AuditLog.objects.get(action=AuditLog.Action.EVENT_EPISODE_ASSIGNED, target_id=contact.pk).detail
    assert detail == {"case_id": str(case_open.pk), "episode_id": str(episode.pk)}

    set_event_episode(case_open, contact, staff_user)
    contact.refresh_from_db()
    assert contact.episode_id is None
    assert AuditLog.objects.filter(action=AuditLog.Action.EVENT_EPISODE_REMOVED, target_id=contact.pk).exists()


def test_case_move_and_removal_clear_episode(case_open, staff_user, contact):
    from core.services.case.episodes import set_event_episode

    episode = create_episode(case_open, staff_user, title="Erstkontakt")
    other = Case.objects.create(facility=case_open.facility, client=case_open.client, title="Zweiter Fall")
    other_episode = create_episode(other, staff_user, title="Folgephase")
    with pytest.raises(ValidationError):
        set_event_episode(case_open, contact, staff_user, episode=other_episode)
    set_event_episode(case_open, contact, staff_user, episode=episode)
    assign_event_to_case(other, contact, staff_user)
    contact.refresh_from_db()
    assert contact.episode_id is None

    set_event_episode(other, contact, staff_user, episode=other_episode)
    remove_event_from_case(contact, staff_user, expected_case=other)
    contact.refresh_from_db()
    assert contact.episode_id is None


def test_held_contact_and_closed_case_reject_link_writes(case_open, staff_user, admin_user, contact):
    from core.services.case.episodes import set_event_episode

    episode = create_episode(case_open, staff_user, title="Erstkontakt")
    hold = LegalHold.objects.create(
        facility=case_open.facility,
        target_type="Event",
        target_id=contact.pk,
        reason="Ermittlungsverfahren",
        created_by=admin_user,
    )
    with pytest.raises(ValidationError):
        set_event_episode(case_open, contact, staff_user, episode=episode)
    hold.delete()
    case_open.status = Case.Status.CLOSED
    case_open.save(update_fields=["status"])
    with pytest.raises(ValidationError):
        set_event_episode(case_open, contact, staff_user, episode=episode)


def test_contact_date_suggests_episode_without_changing_the_contact(client, case_open, staff_user, contact):
    today = timezone.localdate(contact.occurred_at)
    yesterday = today - timedelta(days=1)
    create_episode(case_open, staff_user, title="Erstkontakt", started_at=yesterday, ended_at=yesterday)
    episode = create_episode(case_open, staff_user, title="Folgephase", started_at=today)
    client.force_login(staff_user)
    url = reverse("core:case_detail", kwargs={"pk": case_open.pk})
    response = client.get(url, {"episode_contact": contact.pk})
    assert response.status_code == 200
    assert response.context["suggested_episode_id"] == episode.pk
    contact.refresh_from_db()
    assert contact.episode_id is None


def test_episode_duration_excludes_hidden_contacts_and_follows_time_budget_switch(
    client, case_open, staff_user, contact, settings_obj
):
    from core.services.case.episodes import set_event_episode

    episode = create_episode(case_open, staff_user, title="Erstkontakt")
    set_event_episode(case_open, contact, staff_user, episode=episode)
    private_type = DocumentType.objects.create(
        facility=case_open.facility, name="Geschützter Kontakt", sensitivity=DocumentType.Sensitivity.HIGH
    )
    hidden = Event.objects.create(
        facility=case_open.facility,
        case=case_open,
        client=case_open.client,
        episode=episode,
        document_type=private_type,
        occurred_at=timezone.now(),
        data_json={"dauer": 100},
    )
    with pytest.raises(ValidationError):
        set_event_episode(case_open, hidden, staff_user)
    client.force_login(staff_user)
    url = reverse("core:case_detail", args=[case_open.pk])
    response = client.get(url)
    assert response.status_code == 200
    assert response.context["episodes"][0].contacts == [contact]
    assert not hasattr(response.context["episodes"][0], "contact_minutes")

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    response = client.get(url)
    assert response.context["episodes"][0].contact_minutes == 28
    assert "1 Kontakt · 28 Min. erfasst" in " ".join(response.content.decode().split())
