"""Rendered case-episode cards and their HTMX responses (Refs #3205)."""

from datetime import date

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, Episode, Event, LegalHold
from tests.test_case_file_frame import _tree

pytestmark = pytest.mark.django_db


def _get_case(client, user, case, language="de", **query):
    client.force_login(user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    response = client.get(reverse("core:case_detail", args=[case.pk]), query)
    assert response.status_code == 200
    return _tree(response.content.decode())


def _contact(case, document_type, episode=None, duration=20):
    return Event.objects.create(
        facility=case.facility,
        client=case.client,
        case=case,
        episode=episode,
        document_type=document_type,
        occurred_at=timezone.now(),
        data_json={"dauer": duration},
    )


def _episode(case, *, end=None):
    return Episode.objects.create(case=case, title="Wohnungssuche", started_at=date(2026, 12, 1), ended_at=end)


def _card(root, episode):
    card = root.find(id=f"episode-{episode.pk}")
    assert card is not None, f"Episode {episode.pk} does not have a card"
    return card


def _budget_on(settings_obj):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])


@pytest.mark.parametrize(
    ("language", "summary"),
    [
        ("de", "Wohnungssuche abgeschlossen 1. Dezember 2026 – 2. Dezember 2026 · 1 Kontakt · 20 Min. erfasst"),
        ("en", "Wohnungssuche closed Dec. 1, 2026 – Dec. 2, 2026 · 1 contact · 20 min recorded"),
    ],
)
def test_episode_head_summarizes_the_closed_card(
    client, staff_user, case_open, doc_type_contact, settings_obj, language, summary
):
    _budget_on(settings_obj)
    episode = _episode(case_open, end=date(2026, 12, 2))
    _contact(case_open, doc_type_contact, episode)
    root = _get_case(client, staff_user, case_open, language)
    card = _card(root, episode)
    toggle = card.find("button", aria_controls=f"episode-{episode.pk}-body")
    assert toggle.parent.tag == "h3"
    assert toggle.attrs["aria-expanded"] == "false"
    assert toggle.text == summary
    assert "hidden" in card.find(id=toggle.attrs["aria-controls"]).attrs
    assert card.find("a", href=reverse("core:episode_update", args=[case_open.pk, episode.pk])) is not None
    assert card.find("form", action=reverse("core:episode_close", args=[case_open.pk, episode.pk])) is None


def test_card_lists_only_visible_members_and_candidates(client, staff_user, case_open, doc_type_contact, settings_obj):
    _budget_on(settings_obj)
    episode = _episode(case_open)
    different_episode = Episode.objects.create(case=case_open, title="Folgephase", started_at=date(2026, 12, 2))
    visible = _contact(case_open, doc_type_contact, episode)
    unassigned = _contact(case_open, doc_type_contact)
    moves = _contact(case_open, doc_type_contact, different_episode)
    restricted = DocumentType.objects.create(
        facility=case_open.facility, name="Vertraulicher Kontakt", sensitivity=DocumentType.Sensitivity.HIGH
    )
    hidden = _contact(case_open, restricted, episode, duration=95)
    hidden_candidate = _contact(case_open, restricted)

    page = _get_case(client, staff_user, case_open, episode_contact=unassigned.pk)
    card = _card(page, episode)
    assert "1 Kontakt · 20 Min. erfasst" in card.text
    assert "Vertraulicher Kontakt" not in card.text
    assert card.find("a", href=reverse("core:event_detail", args=[visible.pk])) is not None
    assert card.find("a", href=reverse("core:event_detail", args=[hidden.pk])) is None
    release = card.find("button", aria_label="Von der Episode lösen")
    assert release.text == "Lösen"
    assert release.attrs["title"] == "Von der Episode lösen"
    pick = card.find("select", name="event_id")
    assert {node.attrs["value"] for node in pick.find_all("option")} == {"", str(unassigned.pk), str(moves.pk)}
    assert pick.find("option", value=str(hidden_candidate.pk)) is None
    assert all("selected" not in node.attrs for node in pick.find_all("option") if node.attrs["value"])
    assert page.find("select", name="episode_contact") is None
    assert page.find("select", name="episode_id") is None


def test_episode_uses_the_duration_already_read_for_the_contact(
    staff_user, case_open, doc_type_contact, settings_obj, django_assert_num_queries
):
    from core.services.case.episodes import episode_cards_context

    _budget_on(settings_obj)
    episode = _episode(case_open)
    contact = _contact(case_open, doc_type_contact, episode)
    contact.duration_minutes = 20
    assert "time_budget" in staff_user.facility_features
    with django_assert_num_queries(1):  # Only the list of episodes.
        context = episode_cards_context(case_open, staff_user, [contact])
    assert context["episodes"][0].contact_minutes == 20


def test_time_budget_switch_controls_sum_and_keeps_visible_row_durations(
    client, staff_user, case_open, doc_type_contact
):
    episode = _episode(case_open)
    _contact(case_open, doc_type_contact, episode)
    _contact(case_open, doc_type_contact, episode)
    card = _card(_get_case(client, staff_user, case_open), episode)
    assert "laufend · 2 Kontakte" in card.text
    assert "Min. erfasst" not in card.text
    heading_id = f"episode-{episode.pk}-contacts-heading"
    heading = card.find("h4", id=heading_id)
    assert heading is not None and heading.text == "Kontakte"
    contacts = card.find("ul", aria_labelledby=heading_id)
    assert len(contacts.find_all("li")) == 2
    for row in contacts.find_all("li"):
        assert "20 Min." in row.text
        timestamp = row.find("span", **{"class": "font-mono"})
        assert timestamp is not None and timestamp.text
    assert card.find("select", name="event_id") is None


@pytest.mark.parametrize("mode", ["closed", "held"])
def test_episode_cards_have_no_write_actions_in_read_only_case(
    client, staff_user, admin_user, case_open, doc_type_contact, mode
):
    episode = _episode(case_open)
    _contact(case_open, doc_type_contact, episode)
    _contact(case_open, doc_type_contact)
    if mode == "closed":
        Case.objects.filter(pk=case_open.pk).update(status=Case.Status.CLOSED, closed_at=timezone.now())
        user = staff_user
    else:
        LegalHold.objects.create(
            facility=case_open.facility,
            target_type="Case",
            target_id=case_open.pk,
            reason="Prüfung",
            created_by=admin_user,
        )
        user = admin_user
    root = _get_case(client, user, case_open)
    card = _card(root, episode)
    assert card.find_all("form") == []
    assert [button.text for button in card.find_all("button")] == [card.find("button").text]
    assert card.find("a", href=reverse("core:episode_update", args=[case_open.pk, episode.pk])) is None
    assert root.find("a", href=reverse("core:episode_create", args=[case_open.pk])) is None


def test_assistants_cannot_read_case_episodes(client, assistant_user, case_open):
    _episode(case_open)
    client.force_login(assistant_user)
    response = client.get(reverse("core:case_detail", args=[case_open.pk]))
    assert response.status_code == 403
    assert b"Wohnungssuche" not in response.content


def test_contact_link_and_unlink_refresh_episode_and_contact_regions(client, staff_user, case_open, doc_type_contact):
    episode = _episode(case_open)
    contact = _contact(case_open, doc_type_contact)
    other = _contact(case_open, doc_type_contact)
    client.force_login(staff_user)
    url = reverse("core:episode_contact_link", args=[case_open.pk])
    for link, action in (
        (True, AuditLog.Action.EVENT_EPISODE_ASSIGNED),
        (False, AuditLog.Action.EVENT_EPISODE_REMOVED),
    ):
        values = {"event_id": contact.pk}
        if link:
            values["episode_id"] = episode.pk
        response = client.post(url, values, HTTP_HX_REQUEST="true")
        assert response.status_code == 200
        root = _tree(response.content.decode())
        card = _card(root, episode)
        assert (card.find("a", href=reverse("core:event_detail", args=[contact.pk])) is not None) is link
        updated_contacts = root.find(id="case-event-list")
        assert updated_contacts.attrs["hx-swap-oob"] == "innerHTML"
        assert "hx-preserve" in updated_contacts.find(id=f"contact-editor-{other.pk}").attrs
        assert "hx-preserve" not in updated_contacts.find(id=f"contact-editor-{contact.pk}").attrs
        assert (episode.title in updated_contacts.text) is link
        assert AuditLog.objects.filter(action=action, target_id=contact.pk).count() == 1
    contact.refresh_from_db()
    assert contact.episode_id is None


def test_closing_episode_updates_the_card_and_the_region_tally(client, staff_user, case_open):
    episode = Episode.objects.create(case=case_open, title="Wohnungssuche", started_at=timezone.localdate())
    client.force_login(staff_user)
    response = client.post(reverse("core:episode_close", args=[case_open.pk, episode.pk]), HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    root = _tree(response.content.decode())
    assert "abgeschlossen" in _card(root, episode).text
    assert root.find(id="case-episodes-tally").attrs["hx-swap-oob"] == "true"
    assert "0 aktiv" in root.find(id="case-episodes-tally").text


def test_assigning_contact_to_case_refreshes_available_episode_contacts(
    client, staff_user, case_open, doc_type_contact
):
    episode = _episode(case_open)
    contact = _contact(case_open, doc_type_contact)
    Event.objects.filter(pk=contact.pk).update(case=None)
    before = _card(_get_case(client, staff_user, case_open), episode)
    assert before.find("select", name="event_id") is None

    assigned = client.post(
        reverse("core:case_assign_event", args=[case_open.pk]), {"event_id": contact.pk}, HTTP_HX_REQUEST="true"
    )
    assert assigned.status_code == 200
    fragment = _tree(assigned.content.decode()).find(id="episodes-section")
    assert fragment is not None and fragment.attrs["hx-swap-oob"] == "true"
    assert _card(fragment, episode).find("option", value=str(contact.pk)) is not None

    link = client.post(
        reverse("core:episode_contact_link", args=[case_open.pk]),
        {"episode_id": episode.pk, "event_id": contact.pk},
        HTTP_HX_REQUEST="true",
    )
    assert link.status_code == 200

    removed = client.post(reverse("core:case_remove_event", args=[case_open.pk, contact.pk]), HTTP_HX_REQUEST="true")
    assert removed.status_code == 200
    assert "HX-Refresh" not in removed
    fragment = _tree(removed.content.decode()).find(id="episodes-section")
    assert fragment is not None and fragment.attrs["hx-swap-oob"] == "true"
    assert _card(fragment, episode).find("select", name="event_id") is None
