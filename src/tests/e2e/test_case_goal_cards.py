"""E2E: goal cards and milestone rows of the case file (Refs #3204).

Every action once by keyboard (desktop) and once by touch at 390 px; touch
targets measured at 44 px; focus into the first field on opening and back to
the opening button after "Abbrechen"; the state of the cards, open forms, drafts
and the milestone form state survive a swap after another goal action; the
status region names what changed; controls keep 3:1 against their background.
"""

import uuid

import pytest
from playwright.sync_api import expect

from ._axe import format_violations, run_axe, serious_or_critical
from ._goal_cards import goal_card, goal_check, milestone_row
from ._helpers import django_shell

pytestmark = pytest.mark.e2e

DESKTOP = {"width": 1280, "height": 900}
MOBILE = {"width": 390, "height": 844}


def _scene(e2e_env, request):
    """A case with two goals, a milestone with one contact, a direct contact and a free one."""
    marker = uuid.uuid4().hex[:8]
    script = (
        "from django.utils import timezone; "
        "from core.models import Case, Client, DocumentType, Event, Milestone, OutcomeGoal, User; "
        "u = User.objects.get(username='miriam'); "
        "c = Client.objects.create(facility=u.facility, contact_stage='identified', "
        f"pseudonym='GC-{marker}', created_by=u); "
        f"k = Case.objects.create(facility=u.facility, client=c, title='GC-Fall-{marker}', created_by=u, lead_user=u); "
        "kind = DocumentType.objects.get(facility=u.facility, slug='kontakt'); "
        "g = OutcomeGoal.objects.create(case=k, title='GC-Ziel', description='Zeile eins', created_by=u); "
        "OutcomeGoal.objects.create(case=k, title='GC-Zweites', created_by=u); "
        "m = Milestone.objects.create(goal=g, title='GC-Schritt'); "
        "new = lambda **links: Event.objects.create(facility=u.facility, client=c, case=k, document_type=kind, "
        "occurred_at=timezone.now(), data_json={'dauer': 15}, created_by=u, **links); "
        "on_milestone = new(goal=g, milestone=m); direct = new(goal=g); free = new(); "
        "print('case=' + str(k.pk)); print('person=' + str(c.pk)); print('milestone=' + str(m.pk)); "
        "print('direct=' + str(direct.pk)); print('free=' + str(free.pk))"
    )
    ids = dict(line.partition("=")[::2] for line in django_shell(e2e_env, script) if "=" in line)
    request.addfinalizer(
        lambda: django_shell(
            e2e_env,
            "from core.models import Case, Client; "
            f"Case.objects.filter(pk={ids['case']!r}).delete(); Client.objects.filter(pk={ids['person']!r}).delete()",
        )
    )
    return ids


def _audit_count(e2e_env, action, target):
    lines = django_shell(
        e2e_env,
        "from core.models import AuditLog; "
        f"print(AuditLog.objects.filter(action={action!r}, target_id={target!r}).count())",
    )
    return int(lines[-1])


def _open(page, base_url, ids, viewport):
    page.set_viewport_size(viewport)
    page.goto(f"{base_url}/cases/{ids['case']}/", wait_until="domcontentloaded")


def _press(page, locator, key="Enter"):
    locator.focus()
    page.keyboard.press(key)


def _row(page, title, goal="GC-Ziel"):
    return milestone_row(page, goal, title)


def test_goal_actions_work_by_keyboard(staff_page, base_url, e2e_env, request):
    page = staff_page
    ids = _scene(e2e_env, request)
    _open(page, base_url, ids, DESKTOP)
    status = page.locator("#goals-status")
    trigger = page.locator("#goal-new-trigger")
    form = page.locator("#goal-new-form")
    title = form.locator("input[name='title']")

    # "Neues Wirkungsziel" in a closed region opens the region and the form, focus in "Titel".
    region_toggle = page.get_by_role("button", name="Wirkungsziele ein- oder ausklappen")
    _press(page, region_toggle)
    expect(page.locator("#case-goals-body")).to_be_hidden()
    _press(page, trigger)
    expect(page.locator("#case-goals-body")).to_be_visible()
    expect(region_toggle).to_have_attribute("aria-expanded", "true")
    expect(title).to_be_focused()
    expect(trigger).to_have_attribute("aria-expanded", "true")

    # "Abbrechen" closes and returns the focus to the opening button.
    _press(page, form.get_by_role("button", name="Abbrechen"))
    expect(form).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(trigger).to_have_attribute("aria-expanded", "false")

    # An empty or blank title fails at the field; the form stays open with the entry.
    page.keyboard.press("Enter")
    expect(title).to_be_focused()
    page.keyboard.press("Enter")
    expect(form).to_be_visible()
    assert title.evaluate("field => field.validationMessage") != ""
    page.keyboard.type("   ")
    page.keyboard.press("Enter")
    expect(form).to_be_visible()
    expect(title).to_have_value("   ")
    assert title.evaluate("field => field.validationMessage") == "Der Titel darf nicht leer sein."

    # Create by keyboard: the form closes, the focus returns, the change is announced.
    page.keyboard.press("Control+a")
    page.keyboard.type("GC-Neu")
    page.keyboard.press("Enter")
    expect(goal_card(page, "GC-Neu")).to_be_visible()
    expect(status).to_have_text("Wirkungsziel „GC-Neu“ angelegt.")
    expect(form).to_be_hidden()
    expect(trigger).to_be_focused()

    # Check and uncheck: the name stays, aria-pressed follows, the focus stays on the check.
    check = goal_check(page, "GC-Ziel")
    _press(page, check, "Space")
    expect(check).to_have_attribute("aria-pressed", "true")
    expect(check).to_have_accessible_name("GC-Ziel – Ziel erreicht")
    expect(check).to_be_focused()
    expect(status).to_have_text("Wirkungsziel „GC-Ziel“ erreicht.")
    page.keyboard.press("Space")
    expect(check).to_have_attribute("aria-pressed", "false")
    expect(status).to_have_text("Wirkungsziel „GC-Ziel“ ist wieder offen.")

    # Fold and unfold the card.
    card = goal_card(page, "GC-Ziel")
    toggle = card.locator("h3 > button")
    body = card.locator("[id$='-body']").first
    _press(page, toggle)
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(body).to_be_hidden()
    page.keyboard.press("Enter")
    expect(body).to_be_visible()

    # "Bearbeiten" replaces the head with the form; saving returns the focus to "Bearbeiten".
    _press(page, card.get_by_role("button", name="Bearbeiten"))
    editor = card.locator("form[id^='goal-'][id$='-edit']")
    expect(editor.locator("input[name='title']")).to_be_focused()
    expect(card.locator("h3")).to_be_hidden()
    page.keyboard.press("Control+a")
    page.keyboard.type("GC-Ziel-neu")
    page.keyboard.press("Enter")
    renamed = goal_card(page, "GC-Ziel-neu")
    expect(renamed).to_be_visible()
    expect(status).to_have_text("Wirkungsziel „GC-Ziel-neu“ gespeichert.")
    expect(renamed.get_by_role("button", name="Bearbeiten")).to_be_focused()


def test_milestone_actions_work_by_keyboard(staff_page, base_url, e2e_env, request):
    page = staff_page
    ids = _scene(e2e_env, request)
    _open(page, base_url, ids, DESKTOP)
    status = page.locator("#goals-status")
    card = goal_card(page, "GC-Ziel")

    # "+ Meilenstein": focus into the field, Enter adds, the focus returns to the button.
    add = card.get_by_role("button", name="+ Meilenstein")
    _press(page, add)
    expect(card.locator("form[id$='-milestone-form'] input[name='title']")).to_be_focused()
    page.keyboard.type("GC-Weiter")
    page.keyboard.press("Enter")
    expect(_row(page, "GC-Weiter")).to_be_visible()
    expect(status).to_have_text("Meilenstein „GC-Weiter“ angelegt.")
    expect(add).to_be_focused()

    # The row starts closed and opens by keyboard.
    row = _row(page, "GC-Schritt")
    toggle = row.locator("button[id$='-toggle']")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    _press(page, toggle)
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(row.locator(f"a[href='/events/{ids['direct']}/']")).to_have_count(0)
    expect(row.locator("[id$='-body'] a")).to_be_visible()

    # Check: the open row stays open after the swap.
    check = page.get_by_role("button", name="GC-Schritt – Meilenstein umschalten")
    _press(page, check, "Space")
    expect(check).to_have_attribute("aria-pressed", "true")
    expect(check).to_be_focused()
    expect(status).to_have_text("Meilenstein „GC-Schritt“ erledigt.")
    expect(_row(page, "GC-Schritt").locator("button[id$='-toggle']")).to_have_attribute("aria-expanded", "true")

    # Edit: focus into the title, Enter saves, the row stays open, the focus returns.
    row = _row(page, "GC-Schritt")
    _press(page, row.locator("button[id$='-edit-trigger']"))
    expect(row.locator("form[id$='-edit'] input[name='title']")).to_be_focused()
    page.keyboard.press("Control+a")
    page.keyboard.type("GC-Schritt-2")
    page.keyboard.press("Enter")
    row = _row(page, "GC-Schritt-2")
    expect(status).to_have_text("Meilenstein „GC-Schritt-2“ gespeichert.")
    expect(row.locator("button[id$='-toggle']")).to_have_attribute("aria-expanded", "true")
    expect(row.locator("button[id$='-edit-trigger']")).to_be_focused()

    # Delete asks in the row; "Abbrechen" returns the focus to "Löschen".
    delete = row.locator("button[id$='-delete-trigger']")
    _press(page, delete)
    question = row.locator("div[id$='-delete']")
    expect(question).to_contain_text("Meilenstein wirklich löschen?")
    expect(question.get_by_role("button", name="Löschen")).to_be_focused()
    page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(question).to_be_hidden()
    expect(delete).to_be_focused()
    page.keyboard.press("Enter")
    expect(question.get_by_role("button", name="Löschen")).to_be_focused()
    page.keyboard.press("Enter")
    expect(_row(page, "GC-Schritt-2")).to_have_count(0)
    expect(status).to_have_text("Meilenstein „GC-Schritt-2“ gelöscht.")
    expect(goal_card(page, "GC-Ziel").locator("h3 > button")).to_be_focused()
    assert _audit_count(e2e_env, "milestone_delete", ids["milestone"]) == 1


def test_contacts_are_linked_and_released_by_keyboard(staff_page, base_url, e2e_env, request):
    page = staff_page
    ids = _scene(e2e_env, request)
    _open(page, base_url, ids, DESKTOP)
    card = goal_card(page, "GC-Ziel")

    # Only the contact that is not on the goal is offered.
    _press(page, card.get_by_role("button", name="+ Kontakt zuordnen"))
    choice = card.get_by_role("combobox", name="Kontakt", exact=True)
    expect(choice).to_be_focused()
    assert choice.locator("option").evaluate_all("options => options.map(o => o.value)") == ["", ids["free"]]
    choice.select_option(value=ids["free"])
    page.keyboard.press("Tab")
    expect(card.get_by_role("combobox", name="Meilenstein", exact=True)).to_be_focused()
    page.keyboard.press("Tab")
    expect(card.get_by_role("button", name="Zuordnen", exact=True)).to_be_focused()
    page.keyboard.press("Enter")
    page.wait_for_load_state("domcontentloaded")
    card = goal_card(page, "GC-Ziel")
    expect(card.locator(f"a[href='/events/{ids['free']}/']")).to_be_visible()
    assert _audit_count(e2e_env, "event_goal_assigned", ids["free"]) == 1
    # Every contact hangs on the goal now: "+ Kontakt zuordnen" is gone.
    expect(card.get_by_role("button", name="+ Kontakt zuordnen")).to_have_count(0)

    # "Lösen" names the contact it releases and goes back over the same endpoint.
    release = card.locator(f"button[aria-describedby='goal-contact-{ids['free']}']")
    expect(release).to_have_accessible_name("Vom Wirkungsziel lösen")
    _press(page, release)
    page.wait_for_load_state("domcontentloaded")
    expect(goal_card(page, "GC-Ziel").locator(f"a[href='/events/{ids['free']}/']")).to_have_count(0)
    assert _audit_count(e2e_env, "event_goal_removed", ids["free"]) == 1


def _touch_page(browser, storage_state):
    context = browser.new_context(
        storage_state=storage_state, locale="de-DE", viewport=MOBILE, is_mobile=True, has_touch=True
    )
    page = context.new_page()
    page.set_default_timeout(30000)
    return context, page


def _assert_target(locator, label, *, width=False):
    box = locator.bounding_box()
    assert box is not None, label
    assert box["height"] >= 44, f"{label}: {box['height']:.0f}px high"
    if width:
        assert box["width"] >= 44, f"{label}: {box['width']:.0f}px wide"


def test_goal_actions_work_by_touch_at_390_px(browser, _staff_storage_state, base_url, e2e_env, request):
    ids = _scene(e2e_env, request)
    context, page = _touch_page(browser, _staff_storage_state)
    try:
        page.goto(f"{base_url}/cases/{ids['case']}/", wait_until="domcontentloaded")
        status = page.locator("#goals-status")
        trigger = page.locator("#goal-new-trigger")
        form = page.locator("#goal-new-form")
        card = goal_card(page, "GC-Ziel")

        # New goal.
        _assert_target(trigger, "Neues Wirkungsziel")
        trigger.tap()
        expect(form.locator("input[name='title']")).to_be_focused()
        _assert_target(form.locator("input[name='title']"), "Titel")
        _assert_target(form.get_by_role("button", name="Hinzufügen"), "Hinzufügen")
        _assert_target(form.get_by_role("button", name="Abbrechen"), "Abbrechen")
        form.locator("input[name='title']").fill("GC-Touch")
        form.get_by_role("button", name="Hinzufügen").tap()
        expect(goal_card(page, "GC-Touch")).to_be_visible()

        # Goal check and fold.
        check = goal_check(page, "GC-Ziel")
        _assert_target(check, "Haken Ziel", width=True)
        check.tap()
        expect(check).to_have_attribute("aria-pressed", "true")
        expect(status).to_have_text("Wirkungsziel „GC-Ziel“ erreicht.")
        _assert_target(card.locator("h3 > button"), "Zielkopf")

        # Footer buttons.
        for name in ("+ Meilenstein", "+ Kontakt zuordnen", "Bearbeiten"):
            _assert_target(card.get_by_role("button", name=name), name)
        card.get_by_role("button", name="Bearbeiten").tap()
        editor = card.locator("form[id^='goal-'][id$='-edit']")
        expect(editor.locator("input[name='title']")).to_be_focused()
        _assert_target(editor.get_by_role("button", name="Speichern"), "Speichern")
        editor.get_by_role("button", name="Abbrechen").tap()
        expect(editor).to_be_hidden()

        # Milestone: add, open, check, edit, delete.
        card.get_by_role("button", name="+ Meilenstein").tap()
        milestone_form = card.locator("form[id$='-milestone-form']")
        milestone_form.locator("input[name='title']").fill("GC-Tipp")
        milestone_form.get_by_role("button", name="Hinzufügen").tap()
        expect(_row(page, "GC-Tipp")).to_be_visible()
        row = _row(page, "GC-Schritt")
        toggle = row.locator("button[id$='-toggle']")
        _assert_target(toggle, "Meilensteinzeile")
        toggle.tap()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        milestone_check = page.get_by_role("button", name="GC-Schritt – Meilenstein umschalten")
        _assert_target(milestone_check, "Haken Meilenstein", width=True)
        milestone_check.tap()
        expect(milestone_check).to_have_attribute("aria-pressed", "true")
        row = _row(page, "GC-Schritt")
        for selector, label in (
            ("button[id$='-edit-trigger']", "Bearbeiten Meilenstein"),
            ("button[id$='-delete-trigger']", "Löschen"),
        ):
            _assert_target(row.locator(selector), label)
        _assert_target(row.get_by_role("button", name="Vom Wirkungsziel lösen"), "Lösen")
        row.locator("button[id$='-edit-trigger']").tap()
        milestone_edit = row.locator("form[id$='-edit']")
        milestone_edit.locator("input[name='title']").fill("GC-Schritt-T")
        milestone_edit.get_by_role("button", name="Speichern").tap()
        row = _row(page, "GC-Schritt-T")
        expect(status).to_have_text("Meilenstein „GC-Schritt-T“ gespeichert.")
        row.locator("button[id$='-delete-trigger']").tap()
        confirm = row.locator("div[id$='-delete']").get_by_role("button", name="Löschen")
        _assert_target(confirm, "Löschen bestätigen")
        _assert_target(row.locator("div[id$='-delete']").get_by_role("button", name="Abbrechen"), "Abbrechen")
        confirm.tap()
        expect(_row(page, "GC-Schritt-T")).to_have_count(0)

        # Contact: link the free contact, then release it.
        card.get_by_role("button", name="+ Kontakt zuordnen").tap()
        choice = card.get_by_role("combobox", name="Kontakt", exact=True)
        _assert_target(choice, "Auswahl Kontakt")
        choice.select_option(value=ids["free"])
        link = card.get_by_role("button", name="Zuordnen", exact=True)
        _assert_target(link, "Zuordnen")
        link.tap()
        page.wait_for_load_state("domcontentloaded")
        release = goal_card(page, "GC-Ziel").locator(f"button[aria-describedby='goal-contact-{ids['free']}']")
        _assert_target(release, "Lösen")
        release.tap()
        page.wait_for_load_state("domcontentloaded")
        expect(goal_card(page, "GC-Ziel").locator(f"a[href='/events/{ids['free']}/']")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    finally:
        context.close()


@pytest.mark.parametrize("editor_visible", [True, False], ids=["open-editor", "closed-editor"])
def test_a_goal_action_keeps_open_cards_forms_drafts_and_the_form_state(
    staff_page, base_url, e2e_env, request, editor_visible
):
    page = staff_page
    ids = _scene(e2e_env, request)
    _open(page, base_url, ids, DESKTOP)

    # Open the milestone row and its editor with a draft; fold the second goal; draft a new goal.
    row = _row(page, "GC-Schritt")
    row.locator("button[id$='-toggle']").click()
    row.locator("button[id$='-edit-trigger']").click()
    edit = row.locator("form[id$='-edit']")
    edit.locator("input[name='title']").fill("GC-Schritt-Entwurf")
    token = edit.locator("input[name='expected_form_state']").input_value()
    second = goal_card(page, "GC-Zweites")
    second.locator("h3 > button").click()
    page.locator("#goal-new-trigger").click()
    page.locator("#goal-new-form input[name='title']").fill("GC-Entwurf")
    first = goal_card(page, "GC-Ziel")
    first.locator("button[id$='-contact-trigger']").click()
    contact_form = first.locator("form[id$='-contact-form']")
    contact_form.locator("select[name='event_id']").select_option(value=ids["free"])
    contact_form.locator("select[name='milestone_id']").select_option(value=ids["milestone"])
    if not editor_visible:
        first.locator("button[id^='goal-'][id$='-edit-trigger']").click()
        expect(edit).to_be_hidden()
    blocking = serious_or_critical(run_axe(page, base_url).violations)
    assert not blocking, format_violations(blocking)

    # Someone else renames the milestone meanwhile; then the goal check swaps the region.
    django_shell(
        e2e_env,
        "from core.models import Milestone; "
        f"Milestone.objects.filter(pk={ids['milestone']!r}).update(title='GC-Anders')",
    )
    checked = "GC-Ziel" if editor_visible else "GC-Zweites"
    goal_check(page, checked).click()
    expect(goal_check(page, checked)).to_have_attribute("aria-pressed", "true")

    row = _row(page, "GC-Anders")
    expect(row.locator("button[id$='-toggle']")).to_have_attribute("aria-expanded", "true")
    edit = row.locator("form[id$='-edit']")
    if not editor_visible:
        expect(edit).to_be_hidden()
        row.locator("button[id$='-edit-trigger']").click()
    expect(edit).to_be_visible()
    expect(edit.locator("input[name='title']")).to_have_value("GC-Schritt-Entwurf")
    # The editor keeps the state it was opened on, so the change by the other person is noticed.
    expect(edit.locator("input[name='expected_form_state']")).to_have_value(token)
    expect(goal_card(page, "GC-Zweites").locator("h3 > button")).to_have_attribute("aria-expanded", "false")
    expect(page.locator("#goal-new-form")).to_be_visible()
    expect(page.locator("#goal-new-form input[name='title']")).to_have_value("GC-Entwurf")
    expect(page.locator("#goal-new-trigger")).to_have_attribute("aria-expanded", "true")
    expect(contact_form).to_be_visible()
    expect(contact_form.locator("select[name='event_id']")).to_have_value(ids["free"])
    expect(contact_form.locator("select[name='milestone_id']")).to_have_value(ids["milestone"])

    with page.expect_response(
        lambda response: "/milestones/" in response.url and response.request.method == "POST"
    ) as sent:
        edit.get_by_role("button", name="Speichern").click()
    assert sent.value.status == 409
    expect(page.locator("#htmx-error-toast")).to_be_visible()
    lines = django_shell(
        e2e_env, f"from core.models import Milestone; print(Milestone.objects.get(pk={ids['milestone']!r}).title)"
    )
    assert lines[-1] == "GC-Anders"
    expect(edit.locator("input[name='title']")).to_have_value("GC-Schritt-Entwurf")

    edit.get_by_role("button", name="Abbrechen").click()
    row.locator("button[id$='-edit-trigger']").click()
    expect(edit.locator("input[name='title']")).to_have_value("GC-Anders")
    expect(edit.locator("input[name='expected_form_state']")).not_to_have_value(token)
    edit.locator("input[name='title']").fill("GC-Frisch")
    with page.expect_response(
        lambda response: "/milestones/" in response.url and response.request.method == "POST"
    ) as saved:
        edit.get_by_role("button", name="Speichern").click()
    assert saved.value.status == 200
    expect(_row(page, "GC-Frisch")).to_be_visible()


_CONTRAST = """
(element, property) => {
    const context = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
    const rgba = (color) => {
        context.clearRect(0, 0, 1, 1);
        context.fillStyle = "rgba(0, 0, 0, 0)";
        context.fillStyle = color;
        context.fillRect(0, 0, 1, 1);
        return Array.from(context.getImageData(0, 0, 1, 1).data);
    };
    const luminance = ([r, g, b]) => {
        const channel = (value) => {
            const v = value / 255;
            return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
        };
        return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
    };
    const background = (element) => {
        for (let node = element.parentElement; node; node = node.parentElement) {
            const color = rgba(getComputedStyle(node).backgroundColor);
            if (color[3] > 0) return color;
        }
        return [255, 255, 255, 255];
    };
    const [high, low] = [luminance(rgba(getComputedStyle(element)[property])), luminance(background(element))]
        .sort((a, b) => b - a);
    return (high + 0.05) / (low + 0.05);
}
"""


def test_goal_controls_keep_3_to_1_against_their_background(staff_page, base_url, e2e_env, request):
    page = staff_page
    ids = _scene(e2e_env, request)
    _open(page, base_url, ids, DESKTOP)
    card = goal_card(page, "GC-Ziel")
    row = _row(page, "GC-Schritt")
    row.locator("button[id$='-toggle']").click()
    card.get_by_role("button", name="+ Meilenstein").click()

    controls = {
        "Haken Ziel": (goal_check(page, "GC-Ziel").locator("svg"), "color"),
        "Haken Meilenstein": (
            page.get_by_role("button", name="GC-Schritt – Meilenstein umschalten").locator("svg"),
            "color",
        ),
        "Pfeil Ziel": (card.locator("h3 > button svg"), "color"),
        "+ Meilenstein": (card.get_by_role("button", name="+ Meilenstein"), "color"),
        "Löschen": (row.locator("button[id$='-delete-trigger']"), "color"),
        "Lösen": (row.get_by_role("button", name="Vom Wirkungsziel lösen"), "color"),
        "Titelfeld": (card.locator("form[id$='-milestone-form'] input[name='title']"), "borderTopColor"),
        "Abbrechen": (
            card.locator("form[id$='-milestone-form']").get_by_role("button", name="Abbrechen"),
            "borderTopColor",
        ),
    }
    ratios = [locator.first.evaluate(_CONTRAST, prop) for locator, prop in controls.values()]
    low = {name: round(ratio, 2) for name, ratio in zip(controls, ratios, strict=True) if ratio < 3}
    assert low == {}


_PRINTED_CASE = """() => {
    const shown = el => el.checkVisibility() && el.getBoundingClientRect().height > 0;
    const content = document.querySelector('[data-page-content]');
    const lines = Array.from(content.querySelectorAll('#episodes-section h3 > button, [data-goal-card] h3 > button, '
        + '[data-goal-card] li button[id$="-toggle"]'));
    return {
        lines: lines.map(el => shown(el) ? el.innerText.trim().replace(/\\s+/g, ' ') : null),
        arrows: lines.map(el => el.querySelector(':scope > svg')).filter(shown).length,
        controls: Array.from(content.querySelectorAll('button')).filter(el => !lines.includes(el) && shown(el))
            .map(el => el.id || el.innerText),
        checks: Array.from(content.querySelectorAll('li[id^=milestone-]')).map(row => Array.from(
            row.querySelectorAll('svg')).filter(el => el.querySelector('circle') && shown(el))
            .map(el => el.querySelector('path') ? 'done' : 'open')),
        bodies: Array.from(content.querySelectorAll('[id^=episode-][id$=-body], [id^=milestone-][id$=-body]'))
            .filter(shown).length,
    };
}"""


def test_case_file_prints_its_lines_without_controls(staff_page, base_url, e2e_env, request):
    """Episodes, goals and milestones expand by a button; on paper it is the line itself (Refs #3368)."""
    page = staff_page
    ids = _scene(e2e_env, request)
    django_shell(
        e2e_env,
        "from datetime import date; from core.models import Episode, Milestone; "
        f"m = Milestone.objects.get(pk={ids['milestone']!r}); "
        "Milestone.objects.create(goal=m.goal, title='GC-Fertig', is_completed=True, sort_order=9); "
        "Episode.objects.create(case=m.goal.case, title='GC-Phase', started_at=date(2026, 1, 5), "
        "ended_at=date(2026, 2, 6))",
    )
    _open(page, base_url, ids, DESKTOP)
    expect(page.get_by_text("GC-Phase", exact=True)).to_be_visible()
    for width in (718, 794, 1123):  # A4 portrait with margins, portrait and landscape at 96 dpi
        page.set_viewport_size({"width": width, "height": 1000})
        page.emulate_media(media="screen")
        screen = page.evaluate(_PRINTED_CASE)
        page.emulate_media(media="print")
        paper = page.evaluate(_PRINTED_CASE)
        assert screen["arrows"] == 5 and screen["controls"], (width, screen)
        assert paper["arrows"] == 0 and paper["controls"] == [], (width, paper)
        assert len(paper["lines"]) == 5 and paper["lines"] == screen["lines"], (width, paper, screen)
        for start in ("GC-Phase abgeschlossen 5. Januar 2026", "GC-Ziel offen", "GC-Schritt", "GC-Fertig"):
            assert [line.startswith(start) for line in paper["lines"]].count(True) == 1, (width, start, paper)
        assert screen["checks"] == paper["checks"] == [["open"], ["done"]], (width, paper, screen)
        assert paper["bodies"] == screen["bodies"] == 0, (width, paper)
