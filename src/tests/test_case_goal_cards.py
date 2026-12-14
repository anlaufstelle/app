"""Goal cards and milestone rows of the case file (Refs #3204).

Rendering tests through the public views: the case file page and the HTMX
responses of the goal actions. They read the rendered tree, not the template
source.
"""

import re
from collections import Counter

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, Event, LegalHold, Milestone, OutcomeGoal
from tests.test_case_file_frame import _tree

pytestmark = pytest.mark.django_db

TITLE_HINT = "Titel dürfen höchstens 200 Zeichen enthalten."


def _page(client, user, case, language=None):
    client.force_login(user)
    if language:
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
    response = client.get(reverse("core:case_detail", args=[case.pk]))
    assert response.status_code == 200
    return response.content.decode()


def _section(html):
    return _tree(html).find(id="goals-section")


def _name(node):
    return node.attrs.get("aria-label") or node.text


def _by_id(root, element_id):
    found = root.find(id=element_id)
    assert found is not None, element_id
    return found


def _button(root, name):
    matches = [node for node in root.find_all("button") if _name(node) == name]
    assert len(matches) == 1, (name, [_name(node) for node in root.find_all("button")])
    return matches[0]


def _form_of(node):
    return next(ancestor for ancestor in node.ancestors() if ancestor.tag == "form")


def _hidden(node):
    return "hidden" in node.attrs or any("hidden" in ancestor.attrs for ancestor in node.ancestors())


def _contact(case, document_type, minutes=None, **links):
    return Event.objects.create(
        facility=case.facility,
        client=case.client,
        case=case,
        document_type=document_type,
        occurred_at=timezone.now(),
        data_json={} if minutes is None else {"dauer": minutes},
        **links,
    )


def _time_budget_on(settings_obj):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])


@pytest.fixture
def filled_goal(case_open, staff_user, doc_type_contact):
    goal = OutcomeGoal.objects.create(case=case_open, title="Eigene Wohnung", description="Zeile 1\nZeile 2")
    first = Milestone.objects.create(goal=goal, title="Antrag stellen", sort_order=1)
    second = Milestone.objects.create(goal=goal, title="Besichtigung", sort_order=2, is_completed=True)
    direct = _contact(case_open, doc_type_contact, 20, goal=goal)
    on_first = _contact(case_open, doc_type_contact, 75, goal=goal, milestone=first)
    _contact(case_open, doc_type_contact)  # not linked: the goal offers it in "+ Kontakt zuordnen"
    return goal, first, second, direct, on_first


# --- goal card ---------------------------------------------------------------


def test_goal_forms_bind_before_the_next_keystroke(client, staff_user, case_open, filled_goal):
    section = _section(_page(client, staff_user, case_open))
    forms = [form for form in section.find_all("form") if "hx-post" in form.attrs]
    assert forms
    for form in forms:
        assert form.attrs.get("hx-swap", section.attrs.get("hx-swap")) == "outerHTML settle:0"


def test_goal_card_head_has_check_title_state_summary_and_open_toggle(client, staff_user, case_open, filled_goal):
    goal, *_ = filled_goal
    section = _section(_page(client, staff_user, case_open))

    check = _by_id(section, f"goal-{goal.pk}-check")
    assert check.tag == "button" and check.attrs["type"] == "submit"
    assert check.attrs["aria-pressed"] == "false"
    assert check.attrs["aria-label"] == "Eigene Wohnung – Ziel erreicht"
    assert check.attrs["title"] == "Ziel erreicht"
    form = _form_of(check)
    assert form.attrs["hx-post"] == reverse("core:goal_toggle", args=[case_open.pk, goal.pk])
    assert form.find("input", name="action").attrs["value"] == "achieve"

    toggle = _by_id(section, f"goal-{goal.pk}-toggle")
    assert toggle.tag == "button" and toggle.attrs["type"] == "button"
    assert toggle.parent.tag == "h3"
    assert toggle.attrs["aria-expanded"] == "true"
    body = _by_id(section, toggle.attrs["aria-controls"])
    assert "hidden" not in body.attrs
    assert toggle.text == "Eigene Wohnung offen 1 von 2 Meilensteinen · 2 Kontakte"
    # The old pencil beside the title is gone; "Bearbeiten" sits in the card footer.
    assert section.find(**{"data-goal-edit-trigger": ""}) is None


def test_goal_check_keeps_its_name_and_sends_the_explicit_action(client, staff_user, case_open, outcome_goal):
    client.force_login(staff_user)
    response = client.post(
        reverse("core:goal_toggle", args=[case_open.pk, outcome_goal.pk]), {"action": "achieve"}, HTTP_HX_REQUEST="true"
    )
    section = _section(response.content.decode())

    check = _by_id(section, f"goal-{outcome_goal.pk}-check")
    assert check.attrs["aria-pressed"] == "true"
    assert check.attrs["aria-label"] == "Stabile Wohnsituation – Ziel erreicht"
    assert check.attrs["title"] == "Nicht erreicht"
    assert _form_of(check).find("input", name="action").attrs["value"] == "unachieve"
    assert _by_id(section, f"goal-{outcome_goal.pk}-toggle").text.startswith("Stabile Wohnsituation erreicht")


@pytest.mark.parametrize(
    ("milestones", "done", "contacts", "summary"),
    [
        (0, 0, 0, ""),
        (1, 1, 0, "1 von 1 Meilenstein"),
        (2, 1, 1, "1 von 2 Meilensteinen · 1 Kontakt"),
        (2, 0, 3, "0 von 2 Meilensteinen · 3 Kontakte"),
    ],
)
def test_goal_summary_uses_the_right_plural(
    client, staff_user, case_open, outcome_goal, doc_type_contact, milestones, done, contacts, summary
):
    for index in range(milestones):
        Milestone.objects.create(goal=outcome_goal, title=f"M{index}", is_completed=index < done)
    for _index in range(contacts):
        _contact(case_open, doc_type_contact, goal=outcome_goal)
    section = _section(_page(client, staff_user, case_open))

    toggle = _by_id(section, f"goal-{outcome_goal.pk}-toggle")
    assert toggle.text == f"Stabile Wohnsituation offen {summary}".strip()


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("de", "1 von 2 Meilensteinen · 2 Kontakte · 1 Std. 35 Min. von 4 Std. 0 Min."),
        ("en", "1 of 2 milestones · 2 contacts · 1 h 35 min of 4 h 0 min"),
    ],
)
def test_goal_summary_names_used_of_planned_time_with_the_module(
    client, staff_user, case_open, settings_obj, filled_goal, language, expected
):
    _time_budget_on(settings_obj)
    goal, *_ = filled_goal
    OutcomeGoal.objects.filter(pk=goal.pk).update(time_budget_minutes=240)
    section = _section(_page(client, staff_user, case_open, language))

    assert _by_id(section, f"goal-{goal.pk}-toggle").text.endswith(expected)


def test_goal_summary_without_a_plan_names_the_used_time(client, staff_user, case_open, settings_obj, filled_goal):
    _time_budget_on(settings_obj)
    goal, first, *_ = filled_goal
    section = _section(_page(client, staff_user, case_open))

    assert _by_id(section, f"goal-{goal.pk}-toggle").text.endswith("· 1 Std. 35 Min.")
    assert _by_id(section, f"milestone-{first.pk}-toggle").text == "Antrag stellen 1 Kontakt · 1 Std. 15 Min."


def test_goal_body_keeps_description_budget_and_hints(client, staff_user, case_open, settings_obj, filled_goal):
    _time_budget_on(settings_obj)
    goal, first, *_ = filled_goal
    OutcomeGoal.objects.filter(pk=goal.pk).update(time_budget_minutes=60)
    Milestone.objects.filter(pk=first.pk).update(time_budget_minutes=90)
    html = _page(client, staff_user, case_open)
    body = _by_id(_section(html), f"goal-{goal.pk}-body")

    description = body.find("p", **{"data-goal-description": ""})
    assert "whitespace-pre-wrap" in description.attrs["class"]
    assert description.text == "Zeile 1 Zeile 2"
    budget = body.find(**{"data-testid": "goal-time-budget"})
    assert [node.text for node in budget.find_all("dt")] == ["Soll", "Ist", "Davon abrechenbar", "Rest"]
    assert [node.text for node in budget.find_all("dd")] == ["1 Std. 0 Min.", "1 Std. 35 Min.", "0 Min.", "-35 Min."]
    assert "Das Zeitbudget ist überschritten." in budget.text
    assert "Die Budgets der Meilensteine überschreiten das Zeitbudget des Wirkungsziels." in body.text


def test_goal_budget_rows_and_sums_need_the_time_budget_module(client, staff_user, case_open, filled_goal):
    goal, first, *_ = filled_goal
    OutcomeGoal.objects.filter(pk=goal.pk).update(time_budget_minutes=240)
    section = _section(_page(client, staff_user, case_open))

    assert section.find(**{"data-testid": "goal-time-budget"}) is None
    assert _by_id(section, f"goal-{goal.pk}-toggle").text.endswith("· 2 Kontakte")
    assert _by_id(section, f"milestone-{first.pk}-toggle").text == "Antrag stellen 1 Kontakt"
    assert "Zeitbudget" not in section.text


def test_case_budget_overrun_shows_the_warning_box(client, staff_user, case_open, settings_obj, outcome_goal):
    _time_budget_on(settings_obj)
    Case.objects.filter(pk=case_open.pk).update(time_budget_minutes=60)
    OutcomeGoal.objects.filter(pk=outcome_goal.pk).update(time_budget_minutes=61)
    section = _section(_page(client, staff_user, case_open))

    warning = section.find(role="status")
    assert warning.text == "Die Budgets der Wirkungsziele überschreiten das Zeitbudget des Falls."
    assert warning.find("svg").attrs["aria-hidden"] == "true"

    OutcomeGoal.objects.filter(pk=outcome_goal.pk).update(time_budget_minutes=60)
    assert _section(_page(client, staff_user, case_open)).find(role="status") is None


# --- milestone rows ----------------------------------------------------------


def test_milestone_rows_have_check_title_short_info_and_start_closed(client, staff_user, case_open, filled_goal):
    _goal, first, second, *_ = filled_goal
    section = _section(_page(client, staff_user, case_open))

    for milestone, pressed in ((first, "false"), (second, "true")):
        check = _by_id(section, f"milestone-{milestone.pk}-check")
        assert check.attrs["type"] == "submit" and check.attrs["aria-pressed"] == pressed
        # The visible title stays in the name (label in name), without a fixed aria-label.
        assert "aria-label" not in check.attrs
        assert check.text == f"{milestone.title} – Meilenstein umschalten"
        assert check.attrs["title"] == "Meilenstein umschalten"
        assert _form_of(check).attrs["hx-post"] == reverse("core:milestone_toggle", args=[case_open.pk, milestone.pk])
        toggle = _by_id(section, f"milestone-{milestone.pk}-toggle")
        assert toggle.attrs["aria-expanded"] == "false"
        assert "hidden" in _by_id(section, toggle.attrs["aria-controls"]).attrs
    done_toggle = _by_id(section, f"milestone-{second.pk}-toggle")
    done_title = done_toggle.find("span", **{"data-milestone-title": str(second.pk)})
    assert "line-through" in done_title.attrs["class"] and done_title.text == "Besichtigung"


def test_milestone_delete_asks_in_the_row(client, staff_user, case_open, filled_goal):
    _goal, first, *_ = filled_goal
    html = _page(client, staff_user, case_open)
    section = _section(html)

    assert "hx-confirm" not in html
    trigger = _by_id(section, f"milestone-{first.pk}-delete-trigger")
    assert trigger.attrs["type"] == "button" and trigger.text == "Löschen"
    assert trigger.attrs["aria-expanded"] == "false"
    question = _by_id(section, trigger.attrs["aria-controls"])
    assert "hidden" in question.attrs
    assert question.text == "Meilenstein wirklich löschen? Löschen Abbrechen"
    confirm = _button(question, "Löschen")
    assert confirm.attrs["type"] == "submit"
    assert _form_of(confirm).attrs["hx-post"] == reverse("core:milestone_delete", args=[case_open.pk, first.pk])
    assert _button(question, "Abbrechen").attrs["data-disclosure-cancel"] == question.attrs["id"]


# --- forms open on click -----------------------------------------------------


def _panel_and_trigger(root, trigger_id):
    trigger = _by_id(root, trigger_id)
    assert trigger.attrs["type"] == "button"
    assert trigger.attrs["aria-expanded"] == "false"
    panel = _by_id(root, trigger.attrs["aria-controls"])
    assert "hidden" in panel.attrs
    return trigger, panel


def test_forms_open_only_on_click_and_have_a_cancel(client, staff_user, case_open, settings_obj, filled_goal):
    _time_budget_on(settings_obj)
    goal, first, *_ = filled_goal
    root = _tree(_page(client, staff_user, case_open))

    expected = {
        "goal-new-trigger": (
            "Neues Wirkungsziel",
            ("goal_create", case_open.pk),
            ["Titel", "Zeitbudget"],
            "Hinzufügen",
        ),
        f"goal-{goal.pk}-milestone-trigger": (
            "+ Meilenstein",
            ("milestone_create", case_open.pk, goal.pk),
            ["Neuer Meilenstein", "Zeitbudget"],
            "Hinzufügen",
        ),
        f"goal-{goal.pk}-contact-trigger": (
            "+ Kontakt zuordnen",
            ("goal_contact_link", case_open.pk),
            ["Kontakt", "Meilenstein"],
            "Zuordnen",
        ),
        f"goal-{goal.pk}-edit-trigger": (
            "Bearbeiten",
            ("goal_update", case_open.pk, goal.pk),
            ["Titel", "Beschreibung (optional)", "Zeitbudget"],
            "Speichern",
        ),
        f"milestone-{first.pk}-edit-trigger": (
            "Bearbeiten",
            ("milestone_update", case_open.pk, first.pk),
            ["Titel", "Zeitbudget"],
            "Speichern",
        ),
    }
    for trigger_id, (label, (route, *args), fields, submit) in expected.items():
        trigger, panel = _panel_and_trigger(root, trigger_id)
        assert trigger.text == label
        form = panel if panel.tag == "form" else panel.find("form")
        assert (form.attrs.get("hx-post") or form.attrs.get("action")) == reverse(f"core:{route}", args=args)
        # The focus goes to the first field when the form opens.
        assert "data-focus-first" in panel.attrs
        captions = [node.text for node in form.find_all("label")] + [
            node.attrs["aria-label"] for node in form.find_all(role="group")
        ]
        assert [field for field in fields if not any(caption.startswith(field) for caption in captions)] == []
        assert _button(panel, submit).attrs["type"] == "submit"
        assert _button(panel, "Abbrechen").attrs["data-disclosure-cancel"] == panel.attrs["id"]
    # The milestone edit keeps sending the form state it was opened with.
    edit = _by_id(root, f"milestone-{first.pk}-edit")
    assert edit.find("input", name="expected_form_state").attrs["value"]
    # The goal editor replaces the card head while it is open.
    assert _by_id(root, f"goal-{goal.pk}-edit").attrs["data-replaces"] == f"goal-{goal.pk}-head"


def test_new_goal_trigger_sits_in_the_region_head(client, staff_user, case_open):
    root = _tree(_page(client, staff_user, case_open))
    region = root.find(id="case-goals")
    trigger = _by_id(region, "goal-new-trigger")

    assert trigger.attrs["x-data"] == "goalCreateTrigger"
    assert trigger.attrs["aria-controls"] == "goal-new-form"
    body = _by_id(region, "case-goals-body")
    assert trigger not in list(body.iter())
    # The form stands on top of the list, before the empty state.
    section = _section(_page(client, staff_user, case_open))
    texts = [node.attrs.get("id") or node.text for node in section.children]
    assert texts.index("goal-new-form") < texts.index("Noch keine Wirkungsziele vorhanden.")


def test_every_title_field_names_the_limit(client, staff_user, case_open, settings_obj, filled_goal):
    _time_budget_on(settings_obj)
    html = _page(client, staff_user, case_open)
    root = _tree(html)

    title_fields = root.find_all("input", name="title")
    # New goal, goal edit, new milestone, two milestone edits.
    assert len(title_fields) == 5
    for field in title_fields:
        assert field.attrs["maxlength"] == "200" and "required" in field.attrs
        assert _by_id(root, field.attrs["aria-describedby"]).text == TITLE_HINT
    assert html.count(TITLE_HINT) == 5
    ids = re.findall(r'\sid="([^"]+)"', html)
    assert [key for key, count in Counter(ids).items() if count > 1] == []


def test_budget_fields_carry_units_and_names(client, staff_user, case_open, settings_obj, outcome_goal):
    _time_budget_on(settings_obj)
    OutcomeGoal.objects.filter(pk=outcome_goal.pk).update(time_budget_minutes=125)
    root = _tree(_page(client, staff_user, case_open))
    group = _by_id(root, f"goal-{outcome_goal.pk}-edit").find(role="group")

    assert group.attrs["aria-label"] == "Zeitbudget"
    hours = group.find("input", name="time_budget_hours")
    minutes = group.find("input", name="time_budget_remainder")
    assert hours.attrs["value"] == "2" and minutes.attrs["value"] == "5"
    assert [label.text for label in group.find_all("label")] == ["Stunden Std.", "Minuten Min."]
    assert minutes.attrs["max"] == "59"


# --- contacts ----------------------------------------------------------------


def test_goal_and_milestone_contacts_can_be_released(client, staff_user, case_open, filled_goal):
    goal, first, _second, direct, on_first = filled_goal
    section = _section(_page(client, staff_user, case_open))
    body = _by_id(section, f"goal-{goal.pk}-body")

    assert [node.text for node in body.find_all("h4")] == ["Meilensteine", "Kontakte ohne Meilenstein"]
    for contact, holder in ((direct, body), (on_first, _by_id(section, f"milestone-{first.pk}-body"))):
        link = holder.find("a", href=reverse("core:event_detail", args=[contact.pk]))
        assert link is not None
        release = next(
            node for node in holder.find_all("button") if node.attrs.get("aria-describedby") == link.attrs["id"]
        )
        assert release.text == "Lösen" and release.attrs["aria-label"] == "Vom Wirkungsziel lösen"
        form = _form_of(release)
        assert form.attrs["action"] == reverse("core:goal_contact_link", args=[case_open.pk])
        fields = {node.attrs["name"]: node.attrs.get("value", "") for node in form.find_all("input")}
        assert set(fields) == {"csrfmiddlewaretoken", "event_id"}
        response = client.post(form.attrs["action"], {"event_id": fields["event_id"]})
        assert response.status_code == 302
        contact.refresh_from_db()
        assert (contact.goal_id, contact.milestone_id) == (None, None)
        assert AuditLog.objects.filter(action=AuditLog.Action.EVENT_GOAL_REMOVED, target_id=contact.pk).exists()


def test_goal_without_milestones_names_its_contacts_plainly(
    client, staff_user, case_open, outcome_goal, doc_type_contact
):
    _contact(case_open, doc_type_contact, goal=outcome_goal)
    body = _by_id(_section(_page(client, staff_user, case_open)), f"goal-{outcome_goal.pk}-body")

    assert [node.text for node in body.find_all("h4")] == ["Kontakte"]


def test_contact_choice_offers_only_contacts_not_on_the_goal(
    client, staff_user, case_open, outcome_goal, doc_type_contact
):
    other_goal = OutcomeGoal.objects.create(case=case_open, title="Arbeit")
    on_goal = _contact(case_open, doc_type_contact, goal=outcome_goal)
    on_other = _contact(case_open, doc_type_contact, goal=other_goal)
    free = _contact(case_open, doc_type_contact)
    root = _tree(_page(client, staff_user, case_open))

    form = _by_id(root, f"goal-{outcome_goal.pk}-contact-form")
    options = [node.attrs["value"] for node in form.find("select", name="event_id").find_all("option")]
    # Service order (newest first) stays; the contact already on this goal is not offered.
    assert options == ["", str(free.pk), str(on_other.pk)]
    assert form.find("select", name="milestone_id") is None
    assert str(on_goal.pk) in [
        node.attrs["value"]
        for node in _by_id(root, f"goal-{other_goal.pk}-contact-form")
        .find("select", name="event_id")
        .find_all("option")
    ]

    Event.objects.filter(pk__in=[on_other.pk, free.pk]).update(goal=outcome_goal)
    root = _tree(_page(client, staff_user, case_open))
    assert root.find(id=f"goal-{outcome_goal.pk}-contact-trigger") is None
    assert root.find(id=f"goal-{outcome_goal.pk}-contact-form") is None
    assert root.find(id=f"goal-{other_goal.pk}-contact-trigger") is not None


# --- read only ---------------------------------------------------------------


def _assert_read_only(section, goal, first, second):
    assert section.find_all("form") == []
    assert [node for node in section.find_all("button") if "aria-pressed" in node.attrs] == []
    assert section.find(**{"data-disclosure-cancel": ""}) is None
    # Only the expand buttons stay.
    assert {node.attrs["id"] for node in section.find_all("button")} == {
        f"goal-{goal.pk}-toggle",
        f"milestone-{first.pk}-toggle",
        f"milestone-{second.pk}-toggle",
    }
    state = _by_id(section, f"goal-{goal.pk}-state")
    assert state.find("svg").attrs["aria-hidden"] == "true"
    assert _by_id(section, f"goal-{goal.pk}-toggle").text.startswith("Eigene Wohnung erreicht")
    assert _by_id(section, f"milestone-{first.pk}-toggle").text.startswith("Antrag stellen · offen")
    assert _by_id(section, f"milestone-{second.pk}-toggle").text.startswith("Besichtigung · abgeschlossen")
    assert "Lösen" not in section.text


def test_closed_case_shows_state_without_actions(client, staff_user, lead_user, case_open, filled_goal):
    goal, first, second, *_ = filled_goal
    OutcomeGoal.objects.filter(pk=goal.pk).update(is_achieved=True, achieved_at=timezone.now().date())
    Case.objects.filter(pk=case_open.pk).update(status=Case.Status.CLOSED, closed_at=timezone.now())
    root = _tree(_page(client, staff_user, case_open))

    _assert_read_only(_section_of(root), goal, first, second)
    assert root.find(id="goal-new-trigger") is None


def test_legal_hold_shows_state_without_actions(client, admin_user, facility, case_open, filled_goal):
    goal, first, second, *_ = filled_goal
    OutcomeGoal.objects.filter(pk=goal.pk).update(is_achieved=True, achieved_at=timezone.now().date())
    LegalHold.objects.create(
        facility=facility, target_type="Case", target_id=case_open.pk, created_by=admin_user, reason="Prüfung"
    )
    root = _tree(_page(client, admin_user, case_open))

    _assert_read_only(_section_of(root), goal, first, second)
    assert root.find(id="goal-new-trigger") is None


def _section_of(root):
    return root.find(id="goals-section")


# --- announcements after a swap ----------------------------------------------


@pytest.mark.parametrize(
    ("route", "data", "message"),
    [
        ("goal_create", {"title": "Neues Ziel"}, "Wirkungsziel „Neues Ziel“ angelegt."),
        ("goal_update", {"title": "Umbenannt"}, "Wirkungsziel „Umbenannt“ gespeichert."),
        ("goal_toggle", {"action": "achieve"}, "Wirkungsziel „Stabile Wohnsituation“ erreicht."),
        ("goal_toggle", {"action": "unachieve"}, "Wirkungsziel „Stabile Wohnsituation“ ist wieder offen."),
        ("milestone_create", {"title": "Schritt"}, "Meilenstein „Schritt“ angelegt."),
        ("milestone_update", {"title": "Neu benannt"}, "Meilenstein „Neu benannt“ gespeichert."),
        ("milestone_toggle", {}, "Meilenstein „Erstgespräch geführt“ erledigt."),
        ("milestone_delete", {}, "Meilenstein „Erstgespräch geführt“ gelöscht."),
    ],
)
def test_goal_actions_announce_the_change(client, staff_user, case_open, outcome_goal, milestone, route, data, message):
    from core.services.case.goals import milestone_form_state_token

    args = {
        "goal_create": [case_open.pk],
        "goal_update": [case_open.pk, outcome_goal.pk],
        "goal_toggle": [case_open.pk, outcome_goal.pk],
        "milestone_create": [case_open.pk, outcome_goal.pk],
    }.get(route, [case_open.pk, milestone.pk])
    if route == "milestone_update":
        data = {**data, "expected_form_state": milestone_form_state_token(milestone)}
    client.force_login(staff_user)
    response = client.post(reverse(f"core:{route}", args=args), data, HTTP_HX_REQUEST="true")

    assert response.status_code == 200
    status = _tree(response.content.decode()).find(id="goals-status")
    # innerHTML keeps the live region node in place, so the new text is announced.
    assert status.attrs["hx-swap-oob"] == "innerHTML"
    assert status.attrs["role"] == "status"
    assert status.text == message


def test_milestone_toggle_back_announces_open(client, staff_user, case_open, milestone):
    Milestone.objects.filter(pk=milestone.pk).update(is_completed=True)
    client.force_login(staff_user)
    response = client.post(reverse("core:milestone_toggle", args=[case_open.pk, milestone.pk]), HTTP_HX_REQUEST="true")

    assert _tree(response.content.decode()).find(id="goals-status").text == (
        "Meilenstein „Erstgespräch geführt“ ist wieder offen."
    )


def test_blank_milestone_title_is_rejected_without_swapping(client, staff_user, case_open, outcome_goal):
    client.force_login(staff_user)
    before = Milestone.objects.filter(goal=outcome_goal).count()
    response = client.post(
        reverse("core:milestone_create", args=[case_open.pk, outcome_goal.pk]),
        {"title": "   "},
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 409
    assert response["HX-Reswap"] == "none"
    assert "Der Titel darf nicht leer sein." in response.content.decode()
    assert Milestone.objects.filter(goal=outcome_goal).count() == before


def test_status_region_stands_outside_the_swap_target(client, staff_user, case_open):
    root = _tree(_page(client, staff_user, case_open))
    status = _by_id(root, "goals-status")

    assert status.attrs["role"] == "status" and status.text == ""
    assert "goals-section" not in [ancestor.attrs.get("id") for ancestor in status.ancestors()]
    assert "case-goals" in [ancestor.attrs.get("id") for ancestor in status.ancestors()]


# --- texts in both languages -------------------------------------------------


GOAL_TEXTS = {
    "de": [
        "Neues Wirkungsziel",
        "Titel",
        TITLE_HINT,
        "Zeitbudget",
        "Std.",
        "Min.",
        "Hinzufügen",
        "Abbrechen",
        "Ziel erreicht",
        "offen",
        "Beschreibung (optional)",
        "Soll",
        "Ist",
        "Davon abrechenbar",
        "Rest",
        "Meilensteine",
        "Kontakte ohne Meilenstein",
        "Lösen",
        "Vom Wirkungsziel lösen",
        "+ Meilenstein",
        "+ Kontakt zuordnen",
        "Bearbeiten",
        "Neuer Meilenstein",
        "Kontakt",
        "Ohne Meilenstein",
        "Zuordnen",
        "Speichern",
        "Meilenstein umschalten",
        "Meilenstein wirklich löschen?",
        "Löschen",
        "1 von 2 Meilensteinen · 2 Kontakte",
        "1 Kontakt · 1 Std. 15 Min.",
    ],
    "en": [
        "New Outcome Goal",
        "Title",
        "Titles may contain at most 200 characters.",
        "Time budget",
        ">h<",
        ">min<",
        "Add",
        "Cancel",
        "Goal achieved",
        "open",
        "Description (optional)",
        "Planned",
        "Used",
        "Of which billable",
        "Remaining",
        "Milestones",
        "Contacts without a milestone",
        "Unlink",
        "Unlink from the outcome goal",
        "+ Milestone",
        "+ Link contact",
        "Edit",
        "New Milestone",
        "Contact",
        "Without a milestone",
        "Assign",
        "Save",
        "Toggle milestone",
        "Really delete this milestone?",
        "Delete",
        "1 of 2 milestones · 2 contacts",
        "1 contact · 1 h 15 min",
    ],
}


@pytest.mark.parametrize("language", ["de", "en"])
def test_goal_texts_in_both_languages(client, staff_user, case_open, settings_obj, filled_goal, language):
    _time_budget_on(settings_obj)
    html = re.sub(r"\s+", " ", _page(client, staff_user, case_open, language))
    html = re.sub(r">\s+", ">", re.sub(r"\s+<", "<", html))

    assert [text for text in GOAL_TEXTS[language] if text not in html] == []


@pytest.mark.parametrize(
    ("language", "texts"),
    [
        ("de", ["Noch keine Wirkungsziele vorhanden.", "Die Budgets der Wirkungsziele überschreiten"]),
        ("en", ["No outcome goals yet.", "The outcome goal budgets exceed"]),
    ],
)
def test_empty_state_and_warning_in_both_languages(client, staff_user, case_open, settings_obj, language, texts):
    _time_budget_on(settings_obj)
    empty = _page(client, staff_user, case_open, language)
    assert texts[0] in empty
    Case.objects.filter(pk=case_open.pk).update(time_budget_minutes=10)
    OutcomeGoal.objects.create(case=case_open, title="Ziel", time_budget_minutes=11)
    assert texts[1] in _page(client, staff_user, case_open, language)
