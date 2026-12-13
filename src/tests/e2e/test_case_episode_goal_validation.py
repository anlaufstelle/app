"""E2E: Case file — episode dates, goal/milestone limits, drafts and the CSP console (FALL).

* Create and re-edit an episode with and without an end; end before start
  (error with the input kept), same day can be saved, closing today an episode
  with a future start is rejected.
* Title limit separately per operation (create goal, edit goal, create milestone):
  200 characters are stored exactly, 201 characters (maxlength removed from the DOM)
  give a message without a server error, keep the input and write nothing.
* Several goals: the goal check leaves the other drafts and editors in place.
* Real HTMX/Alpine CSP initialisation: no CSP violations in the console.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from ._date_helpers import expect_date_value, fill_date
from ._goal_cards import goal_card, goal_check, open_goal_editor, open_goal_form, open_milestone_form
from ._helpers import django_shell, track_console_errors

pytestmark = pytest.mark.e2e


def _csp_errors(errors: list[str]) -> list[str]:
    """Console errors other than the plain log lines of an intentionally provoked 4xx answer."""
    return [
        e
        for e in errors
        if "Failed to load resource" not in e and "Response Status Error Code" not in e  # htmx logs expected 4xx
    ]


@pytest.fixture
def case_scene(e2e_env):
    marker = uuid.uuid4().hex[:8]
    script = (
        "from core.models import Case, Client, Facility, OutcomeGoal, User; "
        "f = Facility.objects.get(name='Hauptstelle'); "
        "u = User.objects.get(username='miriam'); "
        f"c = Client.objects.create(facility=f, contact_stage='identified', pseudonym='FALL-{marker}', created_by=u); "
        f"case = Case.objects.create(facility=f, client=c, title='FALL-Akte-{marker}', created_by=u, lead_user=u); "
        "g = [OutcomeGoal.objects.create(case=case, title='FALL-Ziel-' + str(n) + '-" + marker + "', created_by=u) "
        "  for n in (1, 2, 3)]; "
        "print('case=' + str(case.pk)); "
        "[print('goal' + str(i) + '=' + str(x.pk)) for i, x in enumerate(g, 1)]"
    )
    values = {"marker": marker}
    for line in django_shell(e2e_env, script):
        key, _, value = line.partition("=")
        if key in {"case", "goal1", "goal2", "goal3"}:
            values[key] = value
    assert len(values) == 5, f"seed failed: {values}"
    return values


def _db(e2e_env, expression):
    script = f"from core.models import Episode, OutcomeGoal, Milestone; print('val=' + str({expression}))"
    return next(ln for ln in django_shell(e2e_env, script) if ln.startswith("val=")).removeprefix("val=")


def _iso(days_from_today: int) -> str:
    return (date.today() + timedelta(days=days_from_today)).isoformat()


class TestEpisodeDates:
    def _create(self, page, base_url, case_pk, title, started, ended=""):
        page.goto(f"{base_url}/cases/{case_pk}/episodes/new/", wait_until="domcontentloaded")
        page.fill("input[name='title']", title)
        fill_date(page, "input[name='started_at']", started)
        if ended:
            fill_date(page, "input[name='ended_at']", ended)
        page.locator("#main-content button[type='submit']").last.click()

    def test_episode_with_and_without_end_roundtrip(self, staff_page, base_url, case_scene, e2e_env):
        page = staff_page
        case_pk, marker = case_scene["case"], case_scene["marker"]
        started = _iso(-20)
        ended = _iso(-5)
        self._create(page, base_url, case_pk, f"Mit-Ende-{marker}", started, ended)
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]{36}/$"), timeout=10000)
        self._create(page, base_url, case_pk, f"Ohne-Ende-{marker}", started)
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]{36}/$"), timeout=10000)

        assert _db(e2e_env, f"Episode.objects.get(title='Mit-Ende-{marker}').ended_at") == ended
        assert _db(e2e_env, f"Episode.objects.get(title='Ohne-Ende-{marker}').ended_at") == "None"

        # Re-open both for editing: dates and texts are pre-filled and survive a save.
        for title, expected_end in ((f"Mit-Ende-{marker}", ended), (f"Ohne-Ende-{marker}", "")):
            pk = _db(e2e_env, f"Episode.objects.get(title='{title}').pk")
            page.goto(f"{base_url}/cases/{case_pk}/episodes/{pk}/edit/", wait_until="domcontentloaded")
            expect_date_value(page, "input[name='started_at']", started)
            expect_date_value(page, "input[name='ended_at']", expected_end)
            page.fill("textarea[name='standard-description']", f"Beschreibung {title}")
            page.locator("#main-content button[type='submit']").last.click()
            page.wait_for_url(re.compile(r"/cases/[0-9a-f-]{36}/$"), timeout=10000)
            assert _db(e2e_env, f"Episode.objects.get(pk='{pk}').started_at") == started
            expected_db = expected_end or "None"
            assert _db(e2e_env, f"Episode.objects.get(pk='{pk}').ended_at") == expected_db

    def test_end_before_start_is_a_field_error_and_same_day_saves(self, staff_page, base_url, case_scene, e2e_env):
        page = staff_page
        case_pk, marker = case_scene["case"], case_scene["marker"]
        self._create(page, base_url, case_pk, f"Rueckwaerts-{marker}", _iso(-3), _iso(-10))
        alert = page.locator("#main-content [role='alert']").filter(
            has_text="Das Ende darf nicht vor dem Beginn liegen."
        )
        expect(alert).to_be_visible(timeout=10000)
        # Inputs stay as typed.
        expect(page.locator("input[name='title']")).to_have_value(f"Rueckwaerts-{marker}")
        expect_date_value(page, "input[name='started_at']", _iso(-3))
        expect_date_value(page, "input[name='ended_at']", _iso(-10))
        assert _db(e2e_env, f"Episode.objects.filter(title='Rueckwaerts-{marker}').count()") == "0"

        # Same day is valid: fix only the end date.
        fill_date(page, "input[name='ended_at']", _iso(-3))
        page.locator("#main-content button[type='submit']").last.click()
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]{36}/$"), timeout=10000)
        assert _db(e2e_env, f"Episode.objects.get(title='Rueckwaerts-{marker}').ended_at") == _iso(-3)

    def test_closing_future_episode_today_is_rejected_and_end_stays_empty(
        self, staff_page, base_url, case_scene, e2e_env
    ):
        page = staff_page
        case_pk, marker = case_scene["case"], case_scene["marker"]
        self._create(page, base_url, case_pk, f"Zukunft-{marker}", _iso(7))
        page.wait_for_url(re.compile(r"/cases/[0-9a-f-]{36}/$"), timeout=10000)
        expect(page.get_by_text(f"Zukunft-{marker}", exact=True).first).to_be_visible()
        page.get_by_role("button", name=re.compile(f"Zukunft-{marker}")).click()
        # The seeded case has exactly this one episode, so exactly one close form exists.
        page.locator("form[action*='/close/'] button[type='submit']").click()
        page.wait_for_load_state("domcontentloaded")
        # Rejected: a visible message, no error page, end date still empty.
        expect(page.locator("h1").first).to_be_visible()
        assert page.locator("text=Serverfehler").count() == 0
        assert _db(e2e_env, f"Episode.objects.get(title='Zukunft-{marker}').ended_at") == "None"
        expect(
            page.locator("[role='status'], [role='alert']")
            .filter(has_text=re.compile("Beginn|Abschluss|abgeschlossen", re.I))
            .first
        ).to_be_visible(timeout=10000)


class TestGoalLimitsAndDrafts:
    @staticmethod
    def _section(page):
        return page.locator("#goals-section")

    @staticmethod
    def _card(page, title):
        return goal_card(page, title)

    @pytest.mark.parametrize("length", [200, 201], ids=["200-chars", "201-chars"])
    @pytest.mark.parametrize("operation", ["goal-create", "goal-edit", "milestone-create"])
    def test_title_limit_matrix(self, staff_page, base_url, case_scene, e2e_env, operation, length):
        """Every operation separately: 200 is stored exactly, 201 is rejected with its own message.

        A fresh case and a fresh page per case, so the visible message can only come from
        this operation; the other areas keep their input and nothing is written on 201.
        Refs #3204: the forms open on click, so each one is opened first.
        """
        page = staff_page
        errors = track_console_errors(page)
        marker = case_scene["marker"]
        page.goto(f"{base_url}/cases/{case_scene['case']}/", wait_until="domcontentloaded")
        goal_title = f"FALL-Ziel-1-{marker}"
        title = ("T" + marker) * 40
        title = (title + "x" * length)[:length]
        assert len(title) == length

        add_goal = page.locator("#goal-new-form input[name='title']")
        card = self._card(page, goal_title)
        milestone_draft = card.locator("form[id$='-milestone-form'] input[name='title']")
        editor_form = card.locator("form[id^='goal-'][id$='-edit']")
        message = page.get_by_text("Der Titel darf höchstens 200 Zeichen enthalten.")

        if operation == "goal-create":
            open_milestone_form(page, goal_title)
            milestone_draft.fill("Meilenstein-Entwurf")
            open_goal_form(page)
            add_goal.evaluate("e => e.removeAttribute('maxlength')")
            add_goal.fill(title)
            trigger = page.locator("#goal-new-form").get_by_role("button", name="Hinzufügen")
            url_part = "/goals/new/"
        elif operation == "goal-edit":
            open_goal_form(page)
            add_goal.fill("Neues-Ziel-Entwurf")
            editor = open_goal_editor(page, goal_title).locator("input[name='title']")
            editor.evaluate("e => e.removeAttribute('maxlength')")
            editor.fill(title)
            trigger = editor_form.get_by_role("button", name="Speichern")
            url_part = f"/goals/{case_scene['goal1']}/edit/"
        else:
            open_goal_form(page)
            add_goal.fill("Neues-Ziel-Entwurf")
            open_milestone_form(page, goal_title)
            milestone_draft.evaluate("e => e.removeAttribute('maxlength')")
            milestone_draft.fill(title)
            trigger = card.locator("form[id$='-milestone-form']").get_by_role("button", name="Hinzufügen")
            url_part = "/milestones/new/"

        with page.expect_response(lambda r: r.request.method == "POST" and url_part in r.url) as response_info:
            trigger.click()
        status = response_info.value.status
        assert status < 500, f"{operation}/{length}: server answered {status}"

        if length == 200:
            if operation == "goal-create":
                expect(self._card(page, title)).to_be_visible(timeout=10000)
                stored = _db(e2e_env, f"OutcomeGoal.objects.filter(title='{title}').count()")
            elif operation == "goal-edit":
                expect(self._card(page, title)).to_be_visible(timeout=10000)
                stored = _db(
                    e2e_env, f"OutcomeGoal.objects.filter(pk='{case_scene['goal1']}', title='{title}').count()"
                )
            else:
                expect(self._section(page).get_by_text(title[:40]).first).to_be_visible(timeout=10000)
                stored = _db(e2e_env, f"Milestone.objects.filter(title='{title}').count()")
            assert stored == "1", f"{operation}: 200 characters were not stored exactly ({stored})"
            expect(message).to_have_count(0)
        else:
            expect(message.first).to_be_visible(timeout=10000)
            assert page.get_by_text("Server Error").count() == 0
            if operation == "goal-create":
                assert _db(e2e_env, f"OutcomeGoal.objects.filter(title='{title}').count()") == "0"
                expect(add_goal).to_be_visible()
                expect(add_goal).to_have_value(title)
                expect(milestone_draft).to_have_value("Meilenstein-Entwurf")
            elif operation == "goal-edit":
                assert _db(e2e_env, f"OutcomeGoal.objects.get(pk='{case_scene['goal1']}').title") == goal_title
                edit_input = editor_form.locator("input[name='title']")
                expect(edit_input).to_be_visible()
                expect(edit_input).to_have_value(title)
                expect(add_goal).to_have_value("Neues-Ziel-Entwurf")
            else:
                assert _db(e2e_env, f"Milestone.objects.filter(title='{title}').count()") == "0"
                expect(milestone_draft).to_be_visible()
                expect(milestone_draft).to_have_value(title)
                # The goal area is untouched: its draft stays and no goal was created from the milestone.
                expect(add_goal).to_have_value("Neues-Ziel-Entwurf")
                assert _db(e2e_env, f"OutcomeGoal.objects.filter(title__startswith='T{marker}').count()") == "0"
        assert _csp_errors(errors) == [], errors

    def test_achieve_keeps_other_drafts_and_open_editors_with_focus_on_action(
        self, staff_page, base_url, case_scene, e2e_env
    ):
        page = staff_page
        errors = track_console_errors(page)
        marker = case_scene["marker"]
        titles = [f"FALL-Ziel-{n}-{marker}" for n in (1, 2, 3)]
        page.goto(f"{base_url}/cases/{case_scene['case']}/", wait_until="domcontentloaded")

        # Editor of goal 1 open with a changed title; new milestone draft at goal 2; new goal draft.
        edit_input = open_goal_editor(page, titles[0]).locator("input[name='title']")
        edit_input.fill(titles[0] + " NEU")
        open_milestone_form(page, titles[1]).locator("input[name='title']").fill("Meilenstein-Entwurf")
        open_goal_form(page).locator("input[name='title']").fill("Neues-Ziel-Entwurf")

        # Achieve goal 3: drafts and the open editor survive the swap.
        goal_check(page, titles[2]).click()
        expect(goal_check(page, titles[2])).to_have_attribute("aria-pressed", "true", timeout=10000)
        assert _db(e2e_env, f"OutcomeGoal.objects.get(pk='{case_scene['goal3']}').is_achieved") == "True"
        card1 = self._card(page, titles[0])
        editor = card1.locator("form[id^='goal-'][id$='-edit']")
        expect(editor).to_be_visible()
        expect(editor.locator("input[name='title']")).to_have_value(titles[0] + " NEU")
        expect(self._card(page, titles[1]).locator("form[id$='-milestone-form'] input[name='title']")).to_have_value(
            "Meilenstein-Entwurf"
        )
        expect(page.locator("#goal-new-form input[name='title']")).to_have_value("Neues-Ziel-Entwurf")
        # Focus stays on the action that was used: the check button of goal 3.
        expect(goal_check(page, titles[2])).to_be_focused()
        assert _csp_errors(errors) == [], errors
