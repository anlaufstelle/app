import re

import pytest
from playwright.sync_api import expect

from .test_offline_create_shell_journeys import _shell

pytestmark = pytest.mark.e2e


@pytest.fixture
def scene(e2e_env):
    case_id, contact_id, episode_id, budget_was_on = _shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, Episode, Event, Settings, User;"
        " from django.utils import timezone;"
        " user = User.objects.get(username='miriam');"
        " settings = Settings.objects.get(facility=user.facility); old_budget = settings.feature_time_budget;"
        " settings.feature_time_budget = True; settings.save(update_fields=['feature_time_budget']);"
        " person = Client.objects.filter(facility=user.facility, is_active=True, is_deleted=False).first();"
        " case = Case.objects.create(facility=user.facility, client=person, title='Episodenprüfung');"
        " kind = DocumentType.objects.get(facility=user.facility, slug='kontakt');"
        " contact = Event.objects.create(facility=user.facility, client=person, document_type=kind,"
        " occurred_at=timezone.now(), data_json={'dauer': 28}, created_by=user);"
        " episode = Episode.objects.create(case=case, started_at=timezone.localdate(), title='Folgephase');"
        " print(case.pk, contact.pk, episode.pk, old_budget)",
    )[-1].split()
    try:
        yield case_id, contact_id, episode_id
    finally:
        _shell(
            e2e_env,
            "from core.models import Case, Event, Settings, User;"
            f" Event.objects.filter(pk={contact_id!r}).delete(); Case.objects.filter(pk={case_id!r}).delete();"
            " Settings.objects.filter(facility=User.objects.get(username='miriam').facility)"
            f".update(feature_time_budget={budget_was_on == 'True'!r})",
        )


def _activate(locator, mode):
    if mode == "touch":
        box = locator.bounding_box()
        assert box is not None and box["height"] >= 44
        locator.tap()
    elif mode == "keyboard":
        locator.press("Enter")
    else:
        locator.click()


def _wait_until_settled(page):
    """htmx binds swapped-in forms only once the swap has settled. Submitted earlier, they reload the whole page."""
    expect(page.locator(".htmx-added, .htmx-settling")).to_have_count(0)


@pytest.mark.parametrize("mode", ["mouse", "keyboard", "touch"])
def test_episode_card_actions_keep_open_and_update_lists(browser, _staff_storage_state, base_url, scene, mode):
    case_id, contact_id, episode_id = scene
    viewport = {"width": 390, "height": 844} if mode == "touch" else {"width": 1280, "height": 900}
    with browser.new_context(
        storage_state=_staff_storage_state,
        locale="de-DE",
        viewport=viewport,
        is_mobile=mode == "touch",
        has_touch=mode == "touch",
    ) as context:
        page = context.new_page()
        page.goto(f"{base_url}/cases/{case_id}/", wait_until="domcontentloaded")
        section = page.get_by_role("region", name="Episoden")
        card = section.locator(f"#episode-{episode_id}")
        toggle = card.get_by_role("button", name=re.compile("Folgephase"))
        body = card.locator(f"#episode-{episode_id}-body")
        expect(toggle).to_have_attribute("aria-controls", f"episode-{episode_id}-body")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        expect(body).to_be_hidden()
        _activate(toggle, mode)
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(body).to_be_visible()

        add = card.get_by_role("button", name="+ Kontakt zuordnen", exact=True)
        expect(add).to_have_count(0)
        contacts = page.locator("#case-event-list")
        contacts.get_by_role("combobox", name="Nicht zugeordneten Kontakt der Person hinzufügen").select_option(
            value=contact_id
        )
        contacts.get_by_role("button", name="Zuordnen", exact=True).click()
        expect(add).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(contacts).to_be_focused()
        form = card.locator(f"#episode-{episode_id}-assign")
        choice = form.get_by_role("combobox", name="Kontakt", exact=True)
        expect(form).to_be_hidden()
        _wait_until_settled(page)
        _activate(add, mode)
        expect(choice).to_be_focused()
        choice.select_option(value=contact_id)
        _activate(form.get_by_role("button", name="Abbrechen"), mode)
        expect(form).to_be_hidden()
        expect(add).to_be_focused()
        _activate(add, mode)
        expect(choice).to_be_focused()
        expect(choice).to_have_value("")
        choice.select_option(value=contact_id)
        _activate(form.get_by_role("button", name="Zuordnen", exact=True), mode)

        episode_link = card.locator(f'a[href="/events/{contact_id}/"]')
        expect(toggle).to_contain_text("1 Kontakt · 28 Min. erfasst")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(toggle).to_be_focused()
        expect(episode_link).to_be_visible()
        expect(add).to_have_count(0)
        expect(contacts.get_by_text("Episode Folgephase", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        contacts.get_by_label("Aktionen für diesen Kontakt", exact=True).click()
        contacts.get_by_role("button", name="Aus dem Fall entfernen", exact=True).click()
        expect(contacts.locator(f'a[href="/events/{contact_id}/"]')).to_have_count(0)
        expect(toggle).to_contain_text("0 Kontakte · 0 Min. erfasst")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(contacts).to_be_focused()
        _wait_until_settled(page)

        contacts.get_by_role("combobox", name="Nicht zugeordneten Kontakt der Person hinzufügen").select_option(
            value=contact_id
        )
        contacts.get_by_role("button", name="Zuordnen", exact=True).click()
        expect(add).to_be_visible()
        _wait_until_settled(page)
        _activate(add, mode)
        expect(choice).to_be_focused()
        choice.select_option(value=contact_id)
        _activate(form.get_by_role("button", name="Zuordnen", exact=True), mode)
        expect(episode_link).to_be_visible()

        _activate(card.get_by_role("button", name="Von der Episode lösen"), mode)
        expect(toggle).to_contain_text("0 Kontakte · 0 Min. erfasst")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(episode_link).to_have_count(0)
        expect(contacts.get_by_text("Episode Folgephase", exact=True)).to_have_count(0)
        expect(contacts.locator(f'a[href="/events/{contact_id}/"]')).to_be_visible()

        _activate(card.get_by_role("button", name="Abschließen", exact=True), mode)
        expect(toggle).to_contain_text("abgeschlossen")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(section.locator("#case-episodes-tally")).to_contain_text("0 aktiv")
        expect(card.get_by_role("button", name="Abschließen", exact=True)).to_have_count(0)
        _activate(card.get_by_role("link", name="Bearbeiten", exact=True), mode)
        expect(page).to_have_url(f"{base_url}/cases/{case_id}/episodes/{episode_id}/edit/")
        expect(page.locator("#id_title")).to_have_value("Folgephase")
        page.goto(f"{base_url}/cases/{case_id}/", wait_until="domcontentloaded")
        _activate(section.get_by_role("link", name="Neue Episode", exact=True), mode)
        expect(page).to_have_url(f"{base_url}/cases/{case_id}/episodes/new/")
