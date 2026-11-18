"""Privater Notizblock — Seite /notizen/ (Refs #2935)."""

import re

import pytest
from django.test import Client
from django.urls import reverse

from core.models import PersonalNote
from core.services.personal_notes import MAX_NOTE_LENGTH, load_note, save_note

pytestmark = pytest.mark.django_db

URL = reverse("core:personal_note")


def _form_revision(response) -> str:
    return re.search(r'name="revision" value="(\d+)"', response.content.decode()).group(1)


def test_view_shows_rendered_markdown(client, facility, staff_user):
    save_note(facility, staff_user, "# Titel\n\n<script>x</script>", revision=0)
    client.force_login(staff_user)
    response = client.get(URL)
    body = response.content.decode()
    assert response.status_code == 200
    assert "<h1>Titel</h1>" in body
    assert "<script>x</script>" not in body
    assert 'name="text"' not in body


def test_without_a_note_the_edit_form_is_shown(client, staff_user):
    client.force_login(staff_user)
    response = client.get(URL)
    assert response.status_code == 200
    assert 'name="text"' in response.content.decode()
    assert _form_revision(response) == "0"


def test_edit_form_carries_text_and_revision(client, facility, staff_user):
    save_note(facility, staff_user, "mein <b>Text</b>", revision=0)
    client.force_login(staff_user)
    response = client.get(URL, {"edit": "1"})
    assert "mein &lt;b&gt;Text&lt;/b&gt;</textarea>" in response.content.decode()
    assert _form_revision(response) == "1"


def test_post_saves_and_redirects(client, facility, staff_user):
    client.force_login(staff_user)
    response = client.post(URL, {"text": "neu", "revision": "0"})
    assert response.status_code == 303
    assert response["Location"] == URL
    assert load_note(facility, staff_user) == ("neu", 1)


def test_other_account_sees_nothing(client, facility, staff_user, lead_user):
    save_note(facility, staff_user, "nur-fuer-staff", revision=0)
    client.force_login(lead_user)
    for params in ({}, {"edit": "1"}):
        assert "nur-fuer-staff" not in client.get(URL, params).content.decode()


def test_assistant_gets_403_and_anonymous_is_sent_to_login(client, assistant_user):
    assert client.get(URL).status_code == 302
    client.force_login(assistant_user)
    assert client.get(URL).status_code == 403
    assert client.post(URL, {"text": "x", "revision": "0"}).status_code == 403
    assert not PersonalNote.objects.exists()


def test_account_without_facility_gets_403(client, facility_less_admin):
    client.force_login(facility_less_admin)
    assert client.get(URL).status_code == 403
    assert client.post(URL, {"text": "x", "revision": "0"}).status_code == 403


def test_conflict_keeps_submitted_text_and_stored_note(client, facility, staff_user):
    save_note(facility, staff_user, "eins", revision=0)
    save_note(facility, staff_user, "gespeicherter-stand", revision=1)
    client.force_login(staff_user)
    response = client.post(URL, {"text": "meine-eingabe", "revision": "1"})
    body = response.content.decode()
    assert response.status_code == 409
    assert "meine-eingabe</textarea>" in body
    assert "gespeicherter-stand" in body
    assert load_note(facility, staff_user) == ("gespeicherter-stand", 2)
    # Bewusstes zweites Speichern mit der Revision aus der Konfliktseite ersetzt.
    again = client.post(URL, {"text": "meine-eingabe", "revision": _form_revision(response)})
    assert again.status_code == 303
    assert load_note(facility, staff_user) == ("meine-eingabe", 3)


def test_too_long_text_returns_400_and_keeps_text(client, facility, staff_user):
    client.force_login(staff_user)
    response = client.post(URL, {"text": "ä" * (MAX_NOTE_LENGTH + 1), "revision": "0"})
    assert response.status_code == 400
    assert "ä" * 50 + "</textarea>" in response.content.decode()
    assert not PersonalNote.objects.exists()


@pytest.mark.parametrize("revision", [None, "", "abc", "-1", "1.5", "99999999999999999999"])
def test_bad_revision_is_400_and_stores_nothing(client, staff_user, revision):
    client.force_login(staff_user)
    data = {"text": "x"} if revision is None else {"text": "x", "revision": revision}
    assert client.post(URL, data).status_code == 400
    assert not PersonalNote.objects.exists()


def test_unreadable_note_shows_no_form_but_can_be_discarded(client, facility, staff_user):
    save_note(facility, staff_user, "x", revision=0)
    PersonalNote.objects.update(body={"__encrypted__": True, "value": "kaputt"})
    client.force_login(staff_user)
    response = client.get(URL)
    assert response.status_code == 200
    assert "<textarea" not in response.content.decode()
    blocked = client.post(URL, {"text": "neu", "revision": "1"})
    assert blocked.status_code == 409
    assert PersonalNote.objects.get().body["value"] == "kaputt"
    discarded = client.post(URL, {"text": "", "revision": _form_revision(response)})
    assert discarded.status_code == 303
    assert not PersonalNote.objects.exists()


def test_post_requires_csrf(staff_user):
    client = Client(enforce_csrf_checks=True)
    client.force_login(staff_user)
    assert client.post(URL, {"text": "x", "revision": "0"}).status_code == 403
    assert not PersonalNote.objects.exists()


def test_response_is_not_cached(client, staff_user):
    client.force_login(staff_user)
    assert "no-store" in client.get(URL)["Cache-Control"]


def test_nav_entry_is_shown_to_staff_only(client, staff_user, assistant_user):
    home = reverse("core:zeitstrom")
    client.force_login(staff_user)
    body = client.get(home).content.decode()
    assert 'data-testid="nav-personal-note"' in body
    assert 'data-testid="mobile-nav-personal-note"' in body
    client.force_login(assistant_user)
    body = client.get(home).content.decode()
    assert "nav-personal-note" not in body


def test_page_is_translated_to_english(client, staff_user):
    staff_user.preferred_language = "en"
    staff_user.save(update_fields=["preferred_language"])
    client.force_login(staff_user)
    body = client.get(URL, HTTP_ACCEPT_LANGUAGE="en").content.decode()
    assert "Note (Markdown)" in body
    assert "Notiz (Markdown)" not in body
