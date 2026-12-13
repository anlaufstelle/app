"""Browser helpers for the goal cards of the case file (Refs #3204).

Forms open on click: "Neues Wirkungsziel" in the region head, "+ Meilenstein",
"+ Kontakt zuordnen" and "Bearbeiten" in the card footer; a milestone row opens
with its title button. Locators go by role, name and the ``data-goal-title`` /
``data-milestone-title`` hooks, so a title that contains another one stays apart.
"""

from __future__ import annotations

from playwright.sync_api import expect


def goals_section(page):
    return page.locator("#goals-section")


def goal_card(page, title):
    return page.locator("#goals-section [data-goal-card]").filter(
        has=page.locator("[data-goal-title]").get_by_text(title, exact=True)
    )


def goal_check(page, title):
    return goal_card(page, title).locator("button[aria-pressed][id$='-check']").first


def milestone_row(page, goal_title, title):
    return (
        goal_card(page, goal_title)
        .locator("li")
        .filter(has=page.locator("[data-milestone-title]").get_by_text(title, exact=True))
    )


def open_goal_form(page):
    page.locator("#goal-new-trigger").click()
    form = page.locator("#goal-new-form")
    expect(form.locator("input[name='title']")).to_be_focused()
    return form


def create_goal(page, title, *, hours=None):
    form = open_goal_form(page)
    form.locator("input[name='title']").fill(title)
    if hours is not None:
        form.locator("input[name='time_budget_hours']").fill(str(hours))
    form.get_by_role("button", name="Hinzufügen").click()
    expect(goal_card(page, title)).to_be_visible(timeout=10000)


def open_milestone_form(page, goal_title):
    card = goal_card(page, goal_title)
    card.get_by_role("button", name="+ Meilenstein").click()
    form = card.locator("form[id$='-milestone-form']")
    expect(form.locator("input[name='title']")).to_be_focused()
    return form


def add_milestone(page, goal_title, title, *, minutes=None):
    form = open_milestone_form(page, goal_title)
    form.locator("input[name='title']").fill(title)
    if minutes is not None:
        form.locator("input[name='time_budget_remainder']").fill(str(minutes))
    form.get_by_role("button", name="Hinzufügen").click()
    expect(milestone_row(page, goal_title, title)).to_be_visible(timeout=10000)


def open_milestone(page, goal_title, title):
    """Open a milestone row (closed on page load) and return it."""
    row = milestone_row(page, goal_title, title)
    toggle = row.locator("button[id$='-toggle']")
    if toggle.get_attribute("aria-expanded") == "false":
        toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    return row


def open_goal_editor(page, goal_title):
    card = goal_card(page, goal_title)
    card.locator("button[id^='goal-'][id$='-edit-trigger']").click()
    form = card.locator("form[id^='goal-'][id$='-edit']")
    expect(form.locator("input[name='title']")).to_be_focused()
    return form
