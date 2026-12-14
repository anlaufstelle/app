"""Visible case contacts and their one inline assignment form. Refs #3206."""

from datetime import timedelta

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.models import Case, DocumentType, Episode, Event, FieldTemplate, LegalHold, Milestone, OutcomeGoal
from tests.test_case_file_frame import _tree

pytestmark = pytest.mark.django_db


@pytest.fixture
def contact(case_open, doc_type_contact):
    return Event.objects.create(
        facility=case_open.facility,
        client=case_open.client,
        case=case_open,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"dauer": 24},
    )


def _get(client, user, case, *, edit=None, partial=False, language="de"):
    client.force_login(user)
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    query = {"edit_contact": edit.pk} if edit else {}
    headers = {"HTTP_HX_REQUEST": "true"} if partial else {}
    response = client.get(reverse("core:case_detail", args=[case.pk]), query, **headers)
    assert response.status_code == 200
    root = _tree(response.content.decode())
    return root if partial else root.find(id="case-event-list")


def _row(root, contact):
    row = root.find(id=f"case-contact-{contact.pk}")
    assert row is not None
    return row


def _assign(contact, episode, milestone):
    contact.episode = episode
    contact.goal = milestone.goal
    contact.milestone = milestone
    contact.save(update_fields=["episode", "goal", "milestone"])


def test_contact_link_contains_date_type_and_duration_but_neither_pill(
    client, staff_user, case_open, contact, episode, milestone
):
    _assign(contact, episode, milestone)
    root = _get(client, staff_user, case_open)
    row = _row(root, contact)
    link = row.find("a", href=reverse("core:event_detail", args=[contact.pk]))
    assert "font-mono" in link.find("span").attrs["class"]
    assert timezone.localtime(contact.occurred_at).strftime("%H:%M") in link.text
    assert "Kontakt" in link.text
    assert "24 Min." in link.text
    assert f"Episode {episode.title}" in row.text
    assert f"Ziel {milestone.goal.title} › {milestone.title}" in row.text
    assert episode.title not in link.text
    assert milestone.title not in link.text
    assert not any(a.text == "Zuordnen" for a in row.find_all("a"))
    actions = row.find("details")
    assert actions.find("summary").attrs["aria-label"] == "Aktionen für diesen Kontakt"
    assert actions.find("a").text == "Zuordnung ändern"
    assert [button.text for button in actions.find_all("button")] == [
        "Von der Episode lösen",
        "Vom Wirkungsziel lösen",
        "Aus dem Fall entfernen",
    ]
    assert [form.attrs["action"] for form in actions.find_all("form")] == [
        reverse("core:episode_contact_link", args=[case_open.pk]),
        reverse("core:goal_contact_link", args=[case_open.pk]),
        reverse("core:case_remove_event", args=[case_open.pk, contact.pk]),
    ]
    assert all("hx-confirm" not in node.attrs for node in actions.iter())
    assert root.find("form", action=reverse("core:case_contact_link", args=[case_open.pk])) is None


@pytest.mark.parametrize(("values", "text"), [({}, "ohne Dauer"), ({"dauer": 0}, "0 Min."), ({"dauer": 24}, "24 Min.")])
def test_visible_duration_does_not_depend_on_time_budget(
    client, staff_user, case_open, contact, settings_obj, values, text
):
    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])
    contact.data_json = values
    contact.save()
    row = _row(_get(client, staff_user, case_open), contact)
    assert text in row.find("a", href=reverse("core:event_detail", args=[contact.pk])).text
    assert "Zuordnen" in [a.text for a in row.find_all("a")]
    assert "lösen" not in row.find("details").text


@pytest.mark.parametrize("time_budget", [False, True])
def test_read_hidden_duration_stays_out_of_case_contacts(
    client, staff_user, case_open, contact, episode, milestone, settings_obj, time_budget
):
    settings_obj.feature_time_budget = time_budget
    settings_obj.save(update_fields=["feature_time_budget"])
    _assign(contact, episode, milestone)
    field = FieldTemplate.objects.get(facility=case_open.facility, report_key="dauer_minuten")
    field.show_in_read_views = False
    field.save(update_fields=["show_in_read_views"])

    client.force_login(staff_user)
    response = client.get(reverse("core:case_detail", args=[case_open.pk]))
    assert response.status_code == 200
    root = _tree(response.content.decode())
    event_url = reverse("core:event_detail", args=[contact.pk])
    episode_link = root.find(id=f"episode-{episode.pk}").find("a", href=event_url)
    goal_row = root.find(id=f"goal-contact-{contact.pk}").parent
    url = reverse("core:episode_contact_link", args=[case_open.pk])
    removal = client.post(url, {"event_id": contact.pk}, HTTP_HX_REQUEST="true")
    assert removal.status_code == 200
    partial = _tree(removal.content.decode())
    for node in (_row(root, contact), episode_link, goal_row, _row(partial, contact)):
        assert "Kontakt" in node.text
        assert "24 Min." not in node.text
        assert "ohne Dauer" not in node.text


@pytest.mark.parametrize("hidden", [True, False])
def test_hidden_or_missing_duration_field_shows_neither_value_nor_placeholder(
    client, staff_user, case_open, contact, hidden
):
    field = FieldTemplate.objects.get(facility=case_open.facility, report_key="dauer_minuten")
    if hidden:
        field.sensitivity = DocumentType.Sensitivity.HIGH
    else:
        field.is_active = False
    field.save()
    link = _row(_get(client, staff_user, case_open), contact).find("a")
    assert "Min." not in link.text
    assert "ohne Dauer" not in link.text


@pytest.mark.parametrize(("episodes", "goals"), [(True, True), (True, False), (False, True), (False, False)])
def test_menu_pills_and_editor_respect_switches(
    client, staff_user, case_open, contact, episode, milestone, settings_obj, episodes, goals
):
    settings_obj.feature_episodes = episodes
    settings_obj.feature_goals = goals
    settings_obj.save()
    _assign(contact, episode, milestone)
    root = _get(client, staff_user, case_open, edit=contact if episodes or goals else None)
    row = _row(root, contact)
    assert (f"Episode {episode.title}" in row.text) is episodes
    assert (f"Ziel {milestone.goal.title}" in row.text) is goals
    menu = row.find("details")
    assert ("Zuordnung ändern" in menu.text) is (episodes or goals)
    assert ("Von der Episode lösen" in menu.text) is episodes
    assert ("Vom Wirkungsziel lösen" in menu.text) is goals
    assert "Aus dem Fall entfernen" in menu.text
    assert (row.find("select", name="episode_id") is not None) is episodes
    assert (row.find("select", name="goal_id") is not None) is goals
    assert (row.find("select", name="milestone_id") is not None) is goals
    if not episodes and not goals:
        assert "Zuordnen" not in row.text


def _selected(form, field):
    return [opt.attrs["value"] for opt in form.find("select", name=field).find_all("option") if "selected" in opt.attrs]


@pytest.mark.parametrize("day", [-1, 0, 3, 4])
def test_editor_suggests_only_matching_dates_including_both_boundaries(
    client, staff_user, case_open, contact, episode, day
):
    today = timezone.localdate(contact.occurred_at)
    episode.started_at = today - timedelta(days=day)
    episode.ended_at = episode.started_at + timedelta(days=3)
    episode.save()
    fragment = _get(client, staff_user, case_open, edit=contact, partial=True)
    form = fragment.find("form", action=reverse("core:case_contact_link", args=[case_open.pk]))
    assert form is not None
    assert form.find("input", name="event_id").attrs["value"] == str(contact.pk)
    assert _selected(form, "episode_id") == ([str(episode.pk)] if 0 <= day <= 3 else [])
    assert fragment.find(id="case-event-list") is None
    contact.refresh_from_db()
    assert contact.episode_id is None


def test_contact_swaps_preserve_the_editor_of_another_contact(client, staff_user, case_open, contact, sample_event):
    root = _get(client, staff_user, case_open, edit=contact)
    editor_id = f"contact-editor-{contact.pk}"
    form = _row(root, contact).find(id=editor_id).find("form")
    assert form.find("a", data_cancel_contact="")

    assigned = client.post(
        reverse("core:case_assign_event", args=[case_open.pk]), {"event_id": sample_event.pk}, HTTP_HX_REQUEST="true"
    )
    removed = client.post(
        reverse("core:case_remove_event", args=[case_open.pk, sample_event.pk]), HTTP_HX_REQUEST="true"
    )
    for response in (assigned, removed):
        assert response.status_code == 200
        fragment = _tree(response.content.decode())
        editor = _row(fragment, contact).find(id=editor_id)
        assert "hx-preserve" in editor.attrs
        assert editor.parent.attrs["@click"] == "onEditorClick"
        assert editor.parent.attrs["@htmx:after-settle.camel"] == "editorLoaded"
    assert fragment.find(id=f"contact-editor-{sample_event.pk}") is None


def test_normal_get_keeps_current_episode_goal_and_milestone_and_provides_all_choices(
    client, staff_user, case_open, contact, episode, milestone
):
    _assign(contact, episode, milestone)
    today = timezone.localdate(contact.occurred_at)
    episode.started_at = episode.ended_at = today - timedelta(days=2)
    episode.save()
    other = Episode.objects.create(case=case_open, title="Matching", started_at=today, created_by=staff_user)
    goal = OutcomeGoal.objects.create(case=case_open, title="Another", created_by=staff_user)
    step = Milestone.objects.create(goal=goal, title="Next")
    root = _get(client, staff_user, case_open, edit=contact)
    form = _row(root, contact).find("form", action=reverse("core:case_contact_link", args=[case_open.pk]))
    assert form.attrs["method"] == "post"
    assert form.find("input", name="csrfmiddlewaretoken")
    assert _selected(form, "episode_id") == [str(episode.pk)]
    assert form.find("option", value=str(other.pk))
    assert _selected(form, "goal_id") == [str(milestone.goal_id)]
    assert _selected(form, "milestone_id") == [str(milestone.pk)]
    assert form.find("option", value=str(step.pk)).attrs["data-goal"] == str(goal.pk)
    for label in ("Keine Episode", "Kein Wirkungsziel", "Ohne Meilenstein", "Abbrechen", "Speichern"):
        assert label in form.text


@pytest.mark.parametrize(("closed", "held"), [(True, False), (False, True), (True, True)])
def test_read_only_case_keeps_pills_without_actions(
    client, staff_user, admin_user, case_open, contact, episode, milestone, closed, held
):
    _assign(contact, episode, milestone)
    if closed:
        case_open.status = Case.Status.CLOSED
        case_open.closed_at = timezone.now()
        case_open.save(update_fields=["status", "closed_at"])
    if held:
        LegalHold.objects.create(
            target_type="Case",
            target_id=case_open.pk,
            facility=case_open.facility,
            created_by=admin_user,
            reason="Review",
        )
    root = _get(client, staff_user, case_open)
    assert f"Episode {episode.title}" in root.text
    assert f"Ziel {milestone.goal.title} › {milestone.title}" in root.text
    assert root.find("details") is None
    assert root.find("form") is None
    assert "Zuordnen" not in root.text
    assert "Zuordnung ändern" not in root.text


def test_hidden_contacts_absent_from_choices_and_rows_before_and_after_assignment(
    client, staff_user, case_open, contact
):
    private = DocumentType.objects.create(
        facility=case_open.facility, name="Private", sensitivity=DocumentType.Sensitivity.HIGH
    )
    hidden = [
        Event.objects.create(
            facility=case_open.facility,
            client=case_open.client,
            case=case,
            document_type=private,
            occurred_at=timezone.now(),
        )
        for case in (None, case_open)
    ]
    contact.case = None
    contact.save(update_fields=["case"])
    root = _get(client, staff_user, case_open)
    assert "Keine Kontakte zugeordnet." in root.text
    label = root.find("label", **{"for": "case-add-contact"})
    assert label.text == "Nicht zugeordneten Kontakt der Person hinzufügen"
    choices = root.find("select", id="case-add-contact", name="event_id")
    assert [opt.attrs["value"] for opt in choices.find_all("option")] == [str(contact.pk)]
    assert "Private" not in root.text

    response = client.post(
        reverse("core:case_assign_event", args=[case_open.pk]), {"event_id": contact.pk}, HTTP_HX_REQUEST="true"
    )
    assert response.status_code == 200
    fragment = _tree(response.content.decode())
    row = _row(fragment, contact)
    assert "24 Min." in row.text
    assert row.find("details")
    assert all(str(event.pk) not in response.content.decode() for event in hidden)
    for event in hidden:
        denied = client.get(reverse("core:case_detail", args=[case_open.pk]), {"edit_contact": event.pk})
        assert denied.status_code == 404


def test_english_actions_and_choices_use_the_case_vocabulary(client, staff_user, case_open, contact):
    root = _get(client, staff_user, case_open, edit=contact, language="en")
    row = _row(root, contact)
    assert row.find("summary").attrs["aria-label"] == "Actions for this contact"
    for label in ("Change assignment", "Remove from case", "No episode", "No outcome goal", "Without a milestone"):
        assert label in row.text

    contact.case = None
    contact.save(update_fields=["case"])
    root = _get(client, staff_user, case_open, language="en")
    assert root.find("label", **{"for": "case-add-contact"}).text == "Add an unassigned contact for this person"
