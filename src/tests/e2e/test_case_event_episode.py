import pytest
from playwright.sync_api import expect

from .test_offline_create_shell_journeys import _shell

pytestmark = pytest.mark.e2e


def test_episode_contact_suggestion_link_and_removal(staff_page, base_url, e2e_env):
    case_id, contact_id, episode_id = _shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, Episode, Event, Settings, User;"
        " from django.utils import timezone;"
        " user = User.objects.get(username='miriam');"
        " Settings.objects.filter(facility=user.facility).update(feature_time_budget=True);"
        " person = Client.objects.filter(facility=user.facility, is_active=True, is_deleted=False).first();"
        " case = Case.objects.create(facility=user.facility, client=person, title='Episodenprüfung');"
        " kind = DocumentType.objects.get(facility=user.facility, slug='kontakt');"
        " contact = Event.objects.create(facility=user.facility, client=person, case=case, document_type=kind,"
        " occurred_at=timezone.now(), data_json={'dauer': 28}, created_by=user);"
        " episode = Episode.objects.create(case=case, started_at=timezone.localdate(), title='Folgephase');"
        " print(case.pk, contact.pk, episode.pk)",
    )[-1].split()
    try:
        page = staff_page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base_url}/cases/{case_id}/", wait_until="domcontentloaded")
        section = page.get_by_role("region", name="Episoden")
        section.get_by_role("combobox", name="Kontakt auswählen").select_option(value=contact_id)
        section.get_by_role("button", name="Episode auswählen").click()
        expect(section.locator("select[name=episode_id]")).to_have_value(episode_id)
        section.get_by_role("button", name="Kontakt zuordnen").click()
        episode_link = section.locator(f'a[href="/events/{contact_id}/"]')
        expect(episode_link).to_be_visible()
        expect(section.get_by_text("Erfasste Kontaktzeit 28 Min.")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        section.get_by_role("button", name="Von der Episode lösen").click()
        expect(episode_link).to_have_count(0)
        expect(section.get_by_text("Erfasste Kontaktzeit 0 Min.")).to_be_visible()
        expect(page.locator(f'#case-event-list a[href="/events/{contact_id}/"]')).to_be_visible()
    finally:
        _shell(
            e2e_env,
            "from core.models import Settings, User;"
            " Settings.objects.filter(facility=User.objects.get(username='miriam').facility)"
            ".update(feature_time_budget=False)",
        )
