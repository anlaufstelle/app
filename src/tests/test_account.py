"""Tests fuer die Benutzerprofilseite."""

import re

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.models import DocumentType, Event, WorkItem


@pytest.fixture
def profile_url():
    return reverse("core:account_profile")


def _button_hidden(response):
    """Whether the page ships its quick-exit button hidden (Refs #3098)."""
    html = response.content.decode()
    assert 'data-testid="quick-exit-button"' in html
    return re.search(r"data-quick-exit-slot\s+hidden", html) is not None


class TestAccountProfileView:
    """Profilseite ist erreichbar und zeigt korrekte Daten."""

    def test_profile_accessible_for_staff(self, client, staff_user, profile_url):
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert response.status_code == 200

    def test_quick_exit_button_preference_is_personal(self, client, staff_user, assistant_user, profile_url):
        button = b'data-testid="quick-exit-button"'
        dashboard = reverse("core:zeitstrom")
        client.force_login(staff_user)
        assert client.post(profile_url, {}).status_code == 400
        assert not _button_hidden(client.get(profile_url))

        assert client.post(profile_url, {"show_quick_exit_button": "off", "user": assistant_user.pk}).url == profile_url
        assert _button_hidden(client.get(dashboard))
        assert _button_hidden(client.get(reverse("password_change")))
        assert b"js/quick-exit.js" in client.get(dashboard).content
        assert button in client.get(reverse("core:offline_client_shell")).content

        other_browser = Client()
        other_browser.force_login(assistant_user)
        assert not _button_hidden(other_browser.get(dashboard))
        other_browser.force_login(staff_user)
        assert _button_hidden(other_browser.get(dashboard))

        assert client.post(profile_url, {"show_quick_exit_button": "on"}).url == profile_url
        assert not _button_hidden(client.get(dashboard))

    def test_quick_exit_setting_help_warns_about_devices_without_keyboard(self, client, staff_user, profile_url):
        client.force_login(staff_user)
        content = client.get(profile_url).content.decode()
        assert "Auf Geräten ohne Tastatur gibt es dann keinen Schnellausstieg mehr." in content

    def test_demo_quick_exit_button_preference_is_per_session(self, client, staff_user, profile_url, settings):
        settings.DEMO_MODE = True
        client.force_login(staff_user)
        other_browser = Client()
        other_browser.force_login(staff_user)

        assert client.post(profile_url, {"show_quick_exit_button": "off"}).url == profile_url
        assert _button_hidden(client.get(profile_url))
        assert not _button_hidden(other_browser.get(profile_url))

    def test_profile_accessible_for_assistant(self, client, assistant_user, profile_url):
        client.force_login(assistant_user)
        response = client.get(profile_url)
        assert response.status_code == 200

    @pytest.mark.django_db
    @pytest.mark.parametrize("account_fixture", ["staff_user", "lead_user", "admin_user"])
    def test_personal_notes_link_is_in_profile_only(self, client, request, account_fixture, profile_url):
        client.force_login(request.getfixturevalue(account_fixture))
        note_url = reverse("core:personal_note")
        profile = client.get(profile_url)
        assert profile.content.count(f'href="{note_url}"'.encode()) == 1
        assert b'data-testid="profile-personal-note-link"' in profile.content
        assert f'href="{note_url}"'.encode() not in client.get(reverse("core:event_list")).content

    @pytest.mark.django_db
    @pytest.mark.parametrize("account_fixture", ["assistant_user", "super_admin_user", "facility_less_admin"])
    def test_profile_does_not_offer_notes_without_access(self, client, request, account_fixture, profile_url):
        client.force_login(request.getfixturevalue(account_fixture))
        assert b'data-testid="profile-personal-note-link"' not in client.get(profile_url).content

    def test_profile_accessible_for_admin(self, client, admin_user, profile_url):
        client.force_login(admin_user)
        response = client.get(profile_url)
        assert response.status_code == 200

    def test_profile_accessible_for_super_admin(self, client, super_admin_user, profile_url):
        """Refs #975: super_admin (facility=None) sieht das eigene Profil — leere
        facility-gebundene Widgets, aber kein 403 und kein Crash."""
        client.force_login(super_admin_user)
        response = client.get(profile_url)
        assert response.status_code == 200

    @pytest.mark.django_db
    def test_profile_redirects_anonymous(self, client, profile_url):
        # FacilityScopeMiddleware oeffnet seit #733 auch fuer
        # anonyme Requests einen Cursor zum Clearing — daher braucht
        # auch dieser Test den django_db-Marker.
        response = client.get(profile_url)
        assert response.status_code == 302

    def test_profile_shows_username(self, client, staff_user, profile_url):
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert staff_user.username.encode() in response.content

    def test_profile_shows_role(self, client, staff_user, profile_url):
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert staff_user.get_role_display().encode() in response.content

    def test_profile_shows_facility(self, client, staff_user, profile_url):
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert str(staff_user.facility).encode() in response.content

    def test_context_contains_recent_events(self, client, staff_user, sample_event, profile_url):
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert "recent_events" in response.context
        assert sample_event in response.context["recent_events"]

    def test_context_contains_open_workitems(self, client, staff_user, sample_workitem, profile_url):
        # Assign the workitem to the user
        sample_workitem.assigned_to = staff_user
        sample_workitem.save()
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert "open_workitems" in response.context
        assert sample_workitem in response.context["open_workitems"]

    def test_context_contains_done_workitems(self, client, staff_user, sample_workitem, profile_url):
        sample_workitem.assigned_to = staff_user
        sample_workitem.status = WorkItem.Status.DONE
        sample_workitem.completed_at = timezone.now()
        sample_workitem.save()
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert "done_workitems" in response.context
        assert sample_workitem in response.context["done_workitems"]

    def test_events_limited_to_own(
        self, client, staff_user, facility, doc_type_contact, client_identified, profile_url
    ):
        """Nur eigene Events werden angezeigt."""
        from core.models import User

        other_user = User.objects.create_user(username="other", role=User.Role.STAFF, facility=facility)
        other_event = Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=other_user,
        )
        own_event = Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        response = client.get(profile_url)
        events = response.context["recent_events"]
        assert own_event in events
        assert other_event not in events

    def test_open_cases_counter_ignores_the_trash(self, client, staff_user, case_open, profile_url):
        """Refs #1818: „Offene Fälle" darf nicht zählen, was die Fallliste nicht führt.

        Der Zähler lief über ``CaseModel.objects`` ohne Papierkorb-Grenze. Mit
        dem Fall-Löschweg ist dieser Zustand erreichbar — Kennzahl und Liste
        widersprächen sich sonst genau ab dem ersten gelöschten Fall.
        """
        from core.services.case import soft_delete_case

        client.force_login(staff_user)
        assert client.get(profile_url).context["stats"]["open_cases"] == 1

        soft_delete_case(case_open, staff_user)

        assert client.get(profile_url).context["stats"]["open_cases"] == 0

    def test_profile_hides_own_high_events_for_staff(
        self, client, staff_user, facility, client_identified, profile_url
    ):
        """Staff darf eigene HIGH-Events auf der Profilseite nicht sehen."""
        doc_type_high = DocumentType.objects.create(
            facility=facility,
            sensitivity=DocumentType.Sensitivity.HIGH,
            name="Hochsensibel",
        )
        high_event = Event.objects.create(
            facility=facility,
            client=client_identified,
            document_type=doc_type_high,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
        )
        client.force_login(staff_user)
        response = client.get(profile_url)
        assert high_event not in response.context["recent_events"]
        assert response.context["stats"]["events_today"] == 0
