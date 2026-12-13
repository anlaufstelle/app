import pytest
from playwright.sync_api import expect

from ._goal_cards import open_milestone
from .test_offline_create_shell_journeys import _shell

pytestmark = pytest.mark.e2e


def test_case_contact_links_to_milestone_and_can_be_unlinked(staff_page, base_url, e2e_env):
    case_id, contact_id, milestone_id = _shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, Event, Milestone, OutcomeGoal, User;"
        " from django.utils import timezone;"
        " user = User.objects.get(username='miriam');"
        " person = Client.objects.filter(facility=user.facility, is_active=True, is_deleted=False).first();"
        " case = Case.objects.create(facility=user.facility, client=person, title='Zuordnungsprüfung');"
        " kind = DocumentType.objects.get(facility=user.facility, slug='kontakt');"
        " event = Event.objects.create(facility=user.facility, client=person, case=case, document_type=kind,"
        " occurred_at=timezone.now(), data_json={'dauer': 28}, created_by=user);"
        " goal = OutcomeGoal.objects.create(case=case, title='Beratung', created_by=user);"
        " milestone = Milestone.objects.create(goal=goal, title='Erstgespräch');"
        " print(case.pk, event.pk, milestone.pk)",
    )[-1].split()
    page = staff_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{base_url}/cases/{case_id}/", wait_until="domcontentloaded")
    goals = page.locator("#goals-section")
    goal_picker = goals.get_by_role("combobox", name="Kontakt", exact=True)
    milestone = goals.get_by_role("combobox", name="Meilenstein", exact=True)
    button = goals.get_by_role("button", name="Zuordnen", exact=True)
    contact_list = page.locator("#case-event-list")

    # Refs #3204: "+ Kontakt zuordnen" opens the form and puts the focus into "Kontakt".
    opener = goals.get_by_role("button", name="+ Kontakt zuordnen")
    opener.focus()
    page.keyboard.press("Enter")
    expect(goal_picker).to_be_focused()
    goal_picker.select_option(value=contact_id)
    goal_picker.press("Tab")
    expect(milestone).to_be_focused()
    milestone.select_option(value=milestone_id)
    milestone.press("Tab")
    expect(button).to_be_focused()
    page.keyboard.press("Enter")
    expect(contact_list.get_by_text("Ziel Beratung › Erstgespräch", exact=True)).to_be_visible()
    # The milestone row starts closed; its contacts show once it is open.
    open_milestone(page, "Beratung", "Erstgespräch")
    goal_link = page.locator(f'#goals-section a[href="/events/{contact_id}/"]')
    expect(goal_link).to_be_visible()
    expect(goal_link.locator("..")).to_contain_text("28 Min.")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    contact_list.get_by_label("Aktionen für diesen Kontakt", exact=True).click()
    contact_list.get_by_role("button", name="Vom Wirkungsziel lösen").click()
    expect(goal_link).to_have_count(0)
    expect(contact_list.locator(f'a[href="/events/{contact_id}/"]')).to_be_visible()

    opener.click()
    goal_picker.select_option(value=contact_id)
    milestone.select_option(value=milestone_id)
    button.click()
    open_milestone(page, "Beratung", "Erstgespräch")
    expect(goal_link).to_be_visible()
    contact_list.get_by_label("Aktionen für diesen Kontakt", exact=True).click()
    contact_list.get_by_role("button", name="Aus dem Fall entfernen").click()
    expect(goal_link).to_have_count(0)
    expect(contact_list.locator(f'a[href="/events/{contact_id}/"]')).to_have_count(0)
