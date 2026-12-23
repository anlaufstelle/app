"""Exercise contact actions in the case file through the visible controls. Refs #3206."""

from uuid import uuid4

import pytest
from playwright.sync_api import expect

from ._axe import format_violations, run_axe, serious_or_critical
from ._helpers import django_shell
from .test_case_goal_cards import _CONTRAST

pytestmark = pytest.mark.e2e


@pytest.fixture
def contacts(e2e_env):
    suffix = uuid4().hex[:8]
    ids = django_shell(
        e2e_env,
        "from core.models import Case, Client, DocumentType, Episode, Event, Milestone, OutcomeGoal, User; "
        "from django.utils import timezone; "
        "u = User.objects.get(username='miriam'); "
        "person = Client.objects.create(facility=u.facility, contact_stage='identified', "
        f"pseudonym='Contacts-{suffix}', created_by=u); "
        f"case = Case.objects.create(facility=u.facility, client=person, title='Links-{suffix}', created_by=u); "
        "kind = DocumentType.objects.get(facility=u.facility, slug='kontakt'); "
        "now = timezone.now(); "
        "episode = Episode.objects.create(case=case, title='Begleitung', started_at=timezone.localdate(now)); "
        "first = OutcomeGoal.objects.create(case=case, title='Wohnen', created_by=u); "
        "second = OutcomeGoal.objects.create(case=case, title='Beratung', created_by=u); "
        "OutcomeGoal.objects.create(case=case, title='Ankommen', created_by=u); "
        "step = Milestone.objects.create(goal=first, title='Besichtigung'); "
        "Milestone.objects.create(goal=first, title='Einzug'); "
        "Milestone.objects.create(goal=second, title='Erstgespräch'); "
        "new = lambda minutes: Event.objects.create(facility=u.facility, client=person, case=case, document_type=kind, "
        "occurred_at=now, data_json={'dauer': minutes}, created_by=u); "
        "a = new(24); b = new(33); "
        "print(person.pk, case.pk, a.pk, b.pk, episode.pk, first.pk, step.pk)",
    )[-1].split()
    try:
        yield dict(zip(("person", "case", "a", "b", "episode", "goal", "step"), ids, strict=True))
    finally:
        django_shell(
            e2e_env,
            "from core.models import Case, Client; "
            f"Case.objects.filter(pk={ids[1]!r}).delete(); Client.objects.filter(pk={ids[0]!r}).delete()",
        )


def _activate(control, mode):
    expect(control).to_be_visible()
    if mode == "touch":
        box = control.bounding_box()
        assert box and min(box["height"], box["width"]) >= 44, box
        control.tap()
    elif mode == "keyboard":
        control.focus()
        expect(control).to_be_focused()
        control.press("Enter")
    else:
        control.click()


def _choose(select, label, mode):
    if mode == "keyboard":
        select.focus()
        select.press("Home")
        count = select.locator("option").all_text_contents().index(label)
        for _ in range(count):
            select.press("ArrowDown")
        select.press("Tab")
    else:
        if mode == "touch":
            box = select.bounding_box()
            assert box and min(box["height"], box["width"]) >= 44, box
        select.select_option(label=label)
    expect(select.locator("option:checked")).to_have_text(label)


def _assert_fits(page, row):
    last = row.get_by_role("button", name="Aus dem Fall entfernen", exact=True)
    expect(last).to_be_visible()
    last.scroll_into_view_if_needed()
    box = row.locator("details > div").bounding_box()
    assert box and box["x"] >= 0 and box["x"] + box["width"] <= page.viewport_size["width"]
    assert last.evaluate("""node => {
        const rect = node.getBoundingClientRect();
        return node.contains(document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2));
    }""")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("mode", ["mouse", "keyboard", "touch"])
def test_contact_actions_in_case_file(browser, _staff_storage_state, base_url, contacts, mode):
    viewport = {"width": 390, "height": 844} if mode == "touch" else {"width": 1280, "height": 900}
    with browser.new_context(
        storage_state=_staff_storage_state,
        locale="de-DE",
        viewport=viewport,
        is_mobile=mode == "touch",
        has_touch=mode == "touch",
    ) as context:
        page = context.new_page()
        page.goto(f"{base_url}/cases/{contacts['case']}/", wait_until="domcontentloaded")
        row = page.locator(f"#case-contact-{contacts['a']}")
        other = page.locator(f"#case-contact-{contacts['b']}")
        trigger = row.get_by_label("Aktionen für diesen Kontakt", exact=True)
        other_trigger = other.get_by_label("Aktionen für diesen Kontakt", exact=True)
        assign = row.get_by_role("link", name="Zuordnen", exact=True)
        change = row.get_by_role("link", name="Zuordnung ändern", exact=True)
        form = row.get_by_test_id("case-contact-links")
        episode = form.locator("select[name=episode_id]")
        goal = form.locator("select[name=goal_id]")
        step = form.locator("select[name=milestone_id]")
        save = form.get_by_role("button", name="Speichern", exact=True)
        cancel = form.get_by_role("link", name="Abbrechen", exact=True)

        expect(row.locator(f"a[href='/events/{contacts['a']}/']")).to_contain_text("24 Min.")
        _activate(trigger, mode)
        _assert_fits(page, row)
        page.keyboard.press("Escape")
        expect(change).to_be_hidden()
        expect(trigger).to_be_focused()
        _activate(trigger, mode)
        _activate(other_trigger, mode)
        expect(change).to_be_hidden()
        expect(other.get_by_role("link", name="Zuordnung ändern", exact=True)).to_be_visible()
        page.keyboard.press("Escape")
        expect(other.get_by_role("link", name="Zuordnung ändern", exact=True)).to_be_hidden()
        expect(other_trigger).to_be_focused()
        _activate(other_trigger, mode)
        page.locator("#case-events-heading").click()
        expect(other.get_by_role("link", name="Zuordnung ändern", exact=True)).to_be_hidden()
        _activate(assign, mode)
        expect(episode).to_be_focused()
        expect(episode).to_have_value(contacts["episode"])
        expect(step).to_be_hidden()
        _choose(goal, "Wohnen", mode)
        _choose(step, "Einzug", mode)
        _choose(goal, "Beratung", mode)
        expect(step).to_have_value("")
        expect(step.locator("option")).to_have_text(["Ohne Meilenstein", "Erstgespräch"])
        _choose(goal, "Ankommen", mode)
        expect(step).to_be_hidden()
        _activate(cancel, mode)
        expect(form).to_have_count(0)
        expect(assign).to_be_focused()

        _activate(assign, mode)
        # The editor moves the focus to the episode after loading. A key pressed
        # at the goal before that would still change the episode.
        expect(episode).to_be_focused()
        expect(goal).to_have_value("")
        _choose(goal, "Wohnen", mode)
        _choose(step, "Besichtigung", mode)
        if mode == "touch":
            for control in (episode, goal, step):
                assert control.evaluate(_CONTRAST, "borderTopColor") >= 3
            assert trigger.evaluate(_CONTRAST, "color") >= 3
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            blocking = serious_or_critical(run_axe(page, base_url).violations)
            assert not blocking, format_violations(blocking)
        _activate(save, mode)
        expect(row.get_by_text("Episode Begleitung", exact=True)).to_be_visible()
        expect(row.get_by_text("Ziel Wohnen › Besichtigung", exact=True)).to_be_visible()
        _activate(trigger, mode)
        _assert_fits(page, row)
        _activate(change, mode)
        expect(episode).to_be_focused()
        expect(step).to_have_value(contacts["step"])
        _activate(cancel, mode)
        expect(trigger).to_be_focused()
        _activate(trigger, mode)
        _activate(change, mode)
        expect(episode).to_be_focused()
        _choose(goal, "Beratung", mode)
        _choose(step, "Erstgespräch", mode)
        _activate(save, mode)
        expect(row.get_by_text("Ziel Beratung › Erstgespräch", exact=True)).to_be_visible()
        _activate(trigger, mode)
        _activate(row.get_by_role("button", name="Von der Episode lösen", exact=True), mode)
        expect(row.get_by_text("Episode Begleitung", exact=True)).to_have_count(0)
        expect(row.get_by_text("Ziel Beratung › Erstgespräch", exact=True)).to_be_visible()
        _activate(trigger, mode)
        _activate(row.get_by_role("button", name="Vom Wirkungsziel lösen", exact=True), mode)
        expect(assign).to_be_visible()
        expect(row.get_by_text("Ziel Beratung › Erstgespräch", exact=True)).to_have_count(0)

        _activate(trigger, mode)
        _activate(row.get_by_role("button", name="Aus dem Fall entfernen", exact=True), mode)
        expect(row).to_have_count(0)
        expect(other).to_be_visible()
        picker = page.get_by_role("combobox", name="Nicht zugeordneten Kontakt der Person hinzufügen")
        expect(picker).to_have_value(contacts["a"])
        _activate(page.locator("#case-event-list").get_by_role("button", name="Zuordnen", exact=True), mode)
        expect(assign).to_be_visible()


def test_contact_and_episode_swaps_keep_unrelated_drafts(staff_page, base_url, contacts):
    page = staff_page
    page.goto(f"{base_url}/cases/{contacts['case']}/")
    card = page.locator(f"#episode-{contacts['episode']}")
    card.locator("h3 > button").click()
    card.get_by_role("button", name="+ Kontakt zuordnen", exact=True).click()
    choice = card.locator("select[name=event_id]")
    choice.select_option(contacts["a"])

    other = page.locator(f"#case-contact-{contacts['b']}")
    other.locator("summary").click()
    other.get_by_role("button", name="Aus dem Fall entfernen").click()
    expect(other).to_have_count(0)
    contact_list = page.locator("#case-event-list")
    expect(contact_list).to_be_focused()
    expect(choice).to_be_visible()
    expect(choice).to_have_value(contacts["a"])
    expect(choice.locator(f"option[value='{contacts['b']}']")).to_have_count(0)
    contact_list.get_by_role("button", name="Zuordnen", exact=True).click()
    expect(choice.locator(f"option[value='{contacts['b']}']")).to_have_count(1)
    expect(contact_list).to_be_focused()
    expect(choice).to_have_value(contacts["a"])

    other.get_by_role("link", name="Zuordnen", exact=True).click()
    form = other.get_by_test_id("case-contact-links")
    form.locator("select[name=goal_id]").select_option(contacts["goal"])
    step = form.locator("select[name=milestone_id]")
    step.select_option(contacts["step"])
    card.get_by_role("button", name="Zuordnen", exact=True).click()
    expect(page.locator(f"#case-contact-{contacts['a']}")).to_contain_text("Episode Begleitung")
    expect(step).to_be_visible()
    expect(step).to_have_value(contacts["step"])


def test_contact_links_work_without_javascript(browser, _staff_storage_state, base_url, contacts):
    with browser.new_context(storage_state=_staff_storage_state, locale="de-DE", java_script_enabled=False) as context:
        page = context.new_page()
        page.goto(f"{base_url}/cases/{contacts['case']}/", wait_until="domcontentloaded")
        row = page.locator(f"#case-contact-{contacts['a']}")
        row.get_by_role("link", name="Zuordnen", exact=True).click()
        form = row.get_by_test_id("case-contact-links")
        expect(form.locator("select[name=episode_id]")).to_have_value(contacts["episode"])
        form.locator("select[name=goal_id]").select_option(value=contacts["goal"])
        form.get_by_role("button", name="Speichern", exact=True).click()
        expect(row.get_by_text("Episode Begleitung", exact=True)).to_be_visible()
        expect(row.get_by_text("Ziel Wohnen", exact=True)).to_be_visible()
