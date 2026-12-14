import pytest
from playwright.sync_api import expect

from ._goal_cards import goal_card, open_goal_form, open_milestone, open_milestone_form
from ._helpers import wait_until_htmx_bound
from .test_offline_create_shell_journeys import _shell

pytestmark = pytest.mark.e2e


def test_goal_and_milestone_time_rolls_up_to_case(staff_page, base_url, e2e_env):
    case_id, contact_id, budget_previously_enabled = _shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, Event, Settings, User;"
        " from django.utils import timezone;"
        " user = User.objects.get(username='miriam');"
        " config = Settings.objects.get(facility=user.facility);"
        " previous_state = int(config.feature_time_budget);"
        " Settings.objects.filter(pk=config.pk).update(feature_time_budget=True);"
        " person = Client.objects.filter(facility=user.facility, is_active=True, is_deleted=False).first();"
        " case = Case.objects.create(facility=user.facility, client=person,"
        " title='Budgetprüfung', time_budget_minutes=100);"
        " kind = DocumentType.objects.get(facility=user.facility, slug='kontakt');"
        " contact = Event.objects.create(facility=user.facility, client=person, case=case, document_type=kind,"
        " occurred_at=timezone.now(), data_json={'dauer': 28}, created_by=user);"
        " print(case.pk, contact.pk, previous_state)",
    )[-1].split()
    try:
        page = staff_page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{base_url}/cases/{case_id}/", wait_until="domcontentloaded")
        goals = page.locator("#goals-section")
        # Refs #3204: the forms open on click.
        goal_create = open_goal_form(page)
        goal_create.locator("input[name=title]").fill("Beratung")
        goal_create.locator("input[name=time_budget_hours]").fill("1")
        goal_create.get_by_role("button", name="Hinzufügen").click()
        expect(goal_card(page, "Beratung")).to_be_visible()
        milestone_create = open_milestone_form(page, "Beratung")
        title = "Erste Begleitung abgeschlossen"
        milestone_create.locator("input[name=title]").fill(title)
        milestone_create.locator("input[name=time_budget_remainder]").fill("45")
        milestone_create.get_by_role("button", name="Hinzufügen").click()
        expect(goals.get_by_role("button", name=f"{title} – Meilenstein umschalten")).to_be_visible()

        row = open_milestone(page, "Beratung", title)
        row.get_by_role("button", name="Bearbeiten").click()
        milestone_edit = row.locator("form[id$='-edit']")
        milestone_edit.locator("input[name=time_budget_remainder]").fill("50")
        wait_until_htmx_bound(page, milestone_edit)
        with page.expect_response(
            lambda response: "/milestones/" in response.url and response.request.method == "POST"
        ) as edit:
            milestone_edit.get_by_role("button", name="Speichern").click()
        assert edit.value.status == 200
        expect(goals.get_by_test_id("goal-time-budget").nth(1)).to_contain_text("50 Min.")

        card = goal_card(page, "Beratung")
        card.get_by_role("button", name="+ Kontakt zuordnen").click()
        link = card.locator("form[id$='-contact-form']")
        link.locator("select[name=event_id]").select_option(value=contact_id)
        link.locator("select[name=milestone_id]").select_option(index=1)
        link.get_by_role("button", name="Zuordnen").click()
        expect(goals.get_by_test_id("goal-time-budget")).to_have_count(2)
        expect(goals.get_by_test_id("goal-time-budget").filter(has_text="28 Min.")).to_have_count(2)
        expect(page.get_by_test_id("case-time-budget")).to_contain_text("28 Min.")

        # Refs #3204: the contact count and budget must not squeeze the title into a few letters per line.
        toggle = row.locator("button[id$='-toggle']")
        heading = toggle.locator("[data-milestone-title]")
        summary = toggle.get_by_text("1 Kontakt", exact=False)
        expect(summary).to_contain_text("50 Min.")
        page.evaluate("document.fonts.ready.then(() => undefined)")
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            label, details, button = heading.bounding_box(), summary.bounding_box(), toggle.bounding_box()
            assert label and details and button
            assert label["width"] >= 0.8 * button["width"]
            assert label["y"] + label["height"] <= details["y"] + 1
            assert toggle.evaluate("el => el.scrollWidth <= el.clientWidth")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        draft = open_milestone_form(page, "Beratung").locator("input[name=title]")
        draft.fill("Offener Entwurf")
        contact = page.locator(f"#case-contact-{contact_id}")
        contact.locator("summary").click()
        contact.get_by_role("button", name="Aus dem Fall entfernen").click()
        expect(contact).to_have_count(0)
        expect(page.get_by_test_id("case-time-budget").locator("progress")).to_have_attribute("value", "0")
        expect(goals.get_by_test_id("goal-time-budget").filter(has_text="28 Min.")).to_have_count(0)
        expect(draft).to_be_visible()
        expect(draft).to_have_value("Offener Entwurf")

        page.locator("#case-add-contact").select_option(contact_id)
        page.locator("#case-event-list").get_by_role("button", name="Zuordnen", exact=True).click()
        expect(page.get_by_test_id("case-time-budget").locator("progress")).to_have_attribute("value", "28")
        expect(link.locator(f'option[value="{contact_id}"]')).to_have_count(1)
        expect(draft).to_have_value("Offener Entwurf")
    finally:
        _shell(
            e2e_env,
            "from core.models import Settings, User;"
            " Settings.objects.filter(facility=User.objects.get(username='miriam').facility)"
            f".update(feature_time_budget=bool({int(budget_previously_enabled)}))",
        )
