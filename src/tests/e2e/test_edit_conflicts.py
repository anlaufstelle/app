"""E2E: Edit conflicts in two browser contexts (person, case, event, access, episode, outcome goal).

Scenario per form: context B saves, context A then sends a long text of its own.
A keeps its draft, sees the current state with the differences, and only the
deliberate second save takes A over. All objects are throw-away data of their own,
so other files are not influenced.

``TestFieldNotOffered`` (Refs #3374) covers the other way to lose a value: a field
becomes available while the form is open. The browser itself collects the inputs
here, also after a type change and with hidden conditional fields.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

from ._date_helpers import expect_date_value, fill_date
from ._goal_cards import goal_check
from ._helpers import django_shell, enter_sudo_mode
from ._selectors import save_button
from .test_client_dynamic_fields import switch_document_type

pytestmark = pytest.mark.e2e

LONG_TEXT_REPEATS = 25


def _long_text(prefix: str) -> str:
    """A single-line text well beyond a short edit, unique per call."""
    return f"{prefix} " + " ".join(f"Abschnitt-{i}" for i in range(LONG_TEXT_REPEATS))


def _seed(e2e_env) -> dict[str, str]:
    """Create client, case, episode, goal and event for one test; returns their primary keys."""
    marker = uuid.uuid4().hex[:8]
    script = (
        "from datetime import date, timedelta; "
        "from django.utils import timezone; "
        "from core.models import Case, Client, DocumentType, Episode, Event, Facility, OutcomeGoal, User; "
        "f = Facility.objects.get(name='Hauptstelle'); "
        "u = User.objects.get(username='miriam'); "
        "dt = DocumentType.objects.get(facility=f, name='Kontakt'); "
        f"c = Client.objects.create(facility=f, contact_stage='identified', pseudonym='CONF-{marker}', "
        "  document_type=DocumentType.objects.get(facility=f, slug='standard-client'), "
        "data_json={'client-notes': 'Initial note'}, created_by=u); "
        f"case = Case.objects.create(facility=f, client=c, title='CONF-Fall-{marker}', "
        "  document_type=DocumentType.objects.get(facility=f, slug='standard-case'), "
        "data_json={'standard-description': 'Initial description'}, created_by=u, lead_user=u); "
        f"ep = Episode.objects.create(case=case, title='CONF-Episode-{marker}', "
        "  started_at=date.today() - timedelta(days=10), created_by=u, "
        "document_type=DocumentType.objects.get(facility=f, slug='standard-episode'), "
        "data_json={'standard-description': 'Initial episode details'}); "
        f"g = OutcomeGoal.objects.create(case=case, title='CONF-Ziel-{marker}', created_by=u); "
        "e = Event.objects.create(facility=f, client=c, document_type=dt, occurred_at=timezone.now(), "
        "  data_json={'notiz': 'Ausgangsnotiz'}, created_by=u); "
        "print('client=' + str(c.pk)); print('case=' + str(case.pk)); print('episode=' + str(ep.pk)); "
        "print('goal=' + str(g.pk)); print('event=' + str(e.pk))"
    )
    values = {}
    for line in django_shell(e2e_env, script):
        key, _, value = line.partition("=")
        if key in {"client", "case", "episode", "goal", "event"}:
            values[key] = value
    assert len(values) == 5, f"seed failed: {values}"
    values["marker"] = marker
    return values


def _db(e2e_env, expression: str, imports: str = "Client, Case, Episode, Event, OutcomeGoal, User") -> str:
    """Evaluate one expression against the E2E database and return its printed value."""
    script = (
        f"from core.models import {imports}; "
        "from core.services.file_vault import safe_decrypt; "
        f"print('val=' + str({expression}))"
    )
    for line in django_shell(e2e_env, script):
        if line.startswith("val="):
            return line.removeprefix("val=")
    raise AssertionError(f"no value for {expression}")


def _second_context(browser, storage_state):
    context = browser.new_context(storage_state=storage_state, locale="de-DE")
    page = context.new_page()
    page.set_default_timeout(30000)
    return context, page


def _submit(page):
    save_button(page).click()


def _wait_saved(page, pattern):
    """Wait for the redirect after a save; on failure report what the page shows instead."""
    try:
        page.wait_for_url(pattern, timeout=10000)
    except Exception as exc:  # noqa: BLE001 - re-raised with page context
        shown = page.locator("#main-content").inner_text()[:600]
        raise AssertionError(f"no redirect to {pattern.pattern}; url={page.url}; page shows: {shown!r}") from exc


def _assert_conflict_view(page, draft_selector: str, draft_text: str):
    """The conflict page keeps the draft and shows current state with marked differences."""
    state = page.locator("[data-testid='edit-current-state']")
    expect(state).to_be_visible(timeout=10000)
    expect(state).to_contain_text("Aktueller Stand")
    expect(state.locator("[data-conflict-difference='true']").first).to_be_visible()
    expect(page.locator(draft_selector)).to_have_value(draft_text)
    assert "/edit/" in page.url


def _conflict_roundtrip(
    browser,
    storage_state,
    page_a,
    url,
    field_selector,
    submit_edit,
    db_expression,
    e2e_env,
    leave_pattern,
):
    """B saves, A (stale) submits a long text → conflict with draft; A re-saves consciously."""
    context_b, page_b = _second_context(browser, storage_state)
    try:
        page_a.goto(url, wait_until="domcontentloaded")
        page_b.goto(url, wait_until="domcontentloaded")
        text_b = "Stand von B (zuerst gespeichert)"
        text_a = _long_text("Langer eigener Text von A")

        page_b.fill(field_selector, text_b)
        submit_edit(page_b)
        page_b.wait_for_url(leave_pattern, timeout=10000)
        assert _db(e2e_env, db_expression) == text_b

        page_a.fill(field_selector, text_a)
        submit_edit(page_a)
        _assert_conflict_view(page_a, field_selector, text_a)
        # Nothing was written by the rejected submit.
        assert _db(e2e_env, db_expression) == text_b

        # B changes again before A decides: the conscious re-save is rejected once more.
        page_b.goto(url, wait_until="domcontentloaded")
        text_b2 = "Zweiter Stand von B"
        page_b.fill(field_selector, text_b2)
        submit_edit(page_b)
        page_b.wait_for_url(leave_pattern, timeout=10000)

        submit_edit(page_a)
        _assert_conflict_view(page_a, field_selector, text_a)
        assert _db(e2e_env, db_expression) == text_b2

        # The second, deliberate re-save on the fresh basis takes over A's draft.
        submit_edit(page_a)
        page_a.wait_for_url(leave_pattern, timeout=10000)
        assert _db(e2e_env, db_expression) == text_a
    finally:
        context_b.close()


class TestEditConflicts:
    """Zwei Kontexte derselben Rolle (Fachkraft)."""

    def test_client_edit_conflict(self, staff_page, browser, base_url, e2e_env, _staff_storage_state):
        ids = _seed(e2e_env)
        _conflict_roundtrip(
            browser,
            _staff_storage_state,
            staff_page,
            f"{base_url}/clients/{ids['client']}/edit/",
            "textarea[name='client-notes']",
            _submit,
            f"safe_decrypt(Client.objects.get(pk='{ids['client']}').data_json.get('client-notes', ''))",
            e2e_env,
            re.compile(r"/clients/[0-9a-f-]{36}/$"),
        )

    def test_case_edit_conflict(self, staff_page, browser, base_url, e2e_env, _staff_storage_state):
        ids = _seed(e2e_env)
        _conflict_roundtrip(
            browser,
            _staff_storage_state,
            staff_page,
            f"{base_url}/cases/{ids['case']}/edit/",
            "textarea[name='standard-description']",
            _submit,
            f"safe_decrypt(Case.objects.get(pk='{ids['case']}').data_json.get('standard-description', ''))",
            e2e_env,
            re.compile(r"/cases/[0-9a-f-]{36}/$"),
        )

    def test_event_edit_conflict(self, staff_page, browser, base_url, e2e_env, _staff_storage_state):
        ids = _seed(e2e_env)
        _conflict_roundtrip(
            browser,
            _staff_storage_state,
            staff_page,
            f"{base_url}/events/{ids['event']}/edit/",
            "textarea[name='notiz']",
            _submit,
            f"Event.objects.get(pk='{ids['event']}').data_json['notiz']",
            e2e_env,
            re.compile(r"/events/[0-9a-f-]{36}/$"),
        )

    def test_episode_end_set_then_stale_open_save(self, staff_page, browser, base_url, e2e_env, _staff_storage_state):
        """A sets an end; B sends the old free text with an empty end → conflict, only a deliberate save passes."""
        ids = _seed(e2e_env)
        url = f"{base_url}/cases/{ids['case']}/episodes/{ids['episode']}/edit/"
        detail = re.compile(r"/cases/[0-9a-f-]{36}/$")
        context_b, page_b = _second_context(browser, _staff_storage_state)
        try:
            page_a = staff_page
            page_a.goto(url, wait_until="domcontentloaded")
            page_b.goto(url, wait_until="domcontentloaded")

            fill_date(page_a, "input[name='ended_at']", _end_date())
            _submit(page_a)
            _wait_saved(page_a, detail)
            assert _db(e2e_env, f"Episode.objects.get(pk='{ids['episode']}').ended_at") == _end_date()

            draft = _long_text("Entwurf von B mit leerem Ende")
            page_b.fill("textarea[name='standard-description']", draft)
            _submit(page_b)
            current = page_b.locator("#current-episode-heading")
            expect(current).to_be_visible(timeout=10000)
            expect(current).to_have_text("Aktueller Episodenstand")
            expect(page_b.locator("textarea[name='standard-description']")).to_have_value(draft)
            expect_date_value(page_b, "input[name='ended_at']", "")
            # The shown current state carries A's end date; the episode is still closed.
            end_row = page_b.locator("section[aria-labelledby='current-episode-heading'] div:has(> dt)").filter(
                has_text="Ende"
            )
            expect(end_row.locator("dd")).not_to_have_text("—")
            assert _db(e2e_env, f"Episode.objects.get(pk='{ids['episode']}').ended_at") == _end_date()

            # Only the deliberate second save may reopen the episode.
            _submit(page_b)
            _wait_saved(page_b, detail)
            assert _db(e2e_env, f"Episode.objects.get(pk='{ids['episode']}').ended_at") == "None"
            stored = _db(
                e2e_env,
                "__import__('core.services.file_vault', fromlist=['safe_decrypt']).safe_decrypt("
                f"Episode.objects.get(pk='{ids['episode']}').data_json['standard-description'])",
            )
            assert stored == draft
        finally:
            context_b.close()


def _end_date() -> str:
    """Date used as the episode end: yesterday, so it is after the seeded start and not in the future."""
    return (date.today() - timedelta(days=1)).isoformat()


class TestGoalAchievedTwoTabs:
    """Pressing the goal check twice in two tabs stays idempotent.

    Refs #3204: the check keeps its name; the state it shows is in aria-pressed and
    the action it sends is the explicit one of the rendered state.
    """

    @staticmethod
    def _press(page, title, shown):
        check = goal_check(page, title)
        expect(check).to_have_attribute("aria-pressed", shown)
        check.click()
        expect(goal_check(page, title)).to_have_attribute(
            "aria-pressed", "false" if shown == "true" else "true", timeout=10000
        )

    def test_double_achieve_and_unachieve_keep_status(
        self, staff_page, browser, base_url, e2e_env, _staff_storage_state
    ):
        ids = _seed(e2e_env)
        title = f"CONF-Ziel-{ids['marker']}"
        case_url = f"{base_url}/cases/{ids['case']}/"
        context_b, page_b = _second_context(browser, _staff_storage_state)
        try:
            page_a = staff_page
            page_a.goto(case_url, wait_until="domcontentloaded")
            page_b.goto(case_url, wait_until="domcontentloaded")

            # Both tabs show the open goal; A achieves, then stale B achieves again.
            self._press(page_a, title, "false")
            # Move the achievement date into the past, so a rewrite by the stale second achieve is visible.
            first_date = (date.today() - timedelta(days=3)).isoformat()
            django_shell(
                e2e_env,
                "from datetime import date, timedelta; from core.models import OutcomeGoal; "
                f"OutcomeGoal.objects.filter(pk='{ids['goal']}').update(achieved_at=date.today() - timedelta(days=3)); "
                "print('ok')",
            )
            self._press(page_b, title, "false")
            assert _db(e2e_env, f"OutcomeGoal.objects.get(pk='{ids['goal']}').is_achieved") == "True"
            assert _db(e2e_env, f"OutcomeGoal.objects.get(pk='{ids['goal']}').achieved_at") == first_date
            assert page_b.locator("h1").count() >= 1, "no error page"

            # Both tabs now show 'achieved'; A takes it back, stale B takes it back again.
            page_a.goto(case_url, wait_until="domcontentloaded")
            page_b.goto(case_url, wait_until="domcontentloaded")
            self._press(page_a, title, "true")
            self._press(page_b, title, "true")
            assert _db(e2e_env, f"OutcomeGoal.objects.get(pk='{ids['goal']}').is_achieved") == "False"

            # An old 'achieve' button works again after the deliberate take-back.
            page_b.reload(wait_until="domcontentloaded")
            self._press(page_a, title, "false")
            self._press(page_a, title, "true")
            self._press(page_b, title, "false")
            assert _db(e2e_env, f"OutcomeGoal.objects.get(pk='{ids['goal']}').is_achieved") == "True"
        finally:
            context_b.close()


class TestUserAccessConflict:
    """Access in two tabs (application support, with sudo mode)."""

    def test_stale_role_change_conflicts_with_current_security_state(
        self, authenticated_page, browser, base_url, e2e_env
    ):
        marker = uuid.uuid4().hex[:8]
        script = (
            "from core.models import Facility, User; "
            "f = Facility.objects.get(name='Hauptstelle'); "
            f"u = User.objects.create(username='conf-{marker}', email='conf-{marker}@example.org', "
            f"  display_name='Konflikt {marker}', role='staff', facility=f, is_active=True); "
            "print('user=' + str(u.pk))"
        )
        pk = next(ln for ln in django_shell(e2e_env, script) if ln.startswith("user=")).removeprefix("user=")
        url = f"{base_url}/administration/access/{pk}/"

        page_a = authenticated_page
        enter_sudo_mode(page_a, base_url)
        context_b = browser.new_context(locale="de-DE")
        page_b = context_b.new_page()
        page_b.set_default_timeout(30000)
        try:
            page_b.goto(f"{base_url}/login/", wait_until="domcontentloaded")
            page_b.fill('input[name="username"]', "admin")
            page_b.fill('input[name="password"]', "anlaufstelle2026")
            page_b.click('#login-form button[type="submit"]')
            page_b.wait_for_url(lambda u: "/login/" not in u, timeout=10000)
            enter_sudo_mode(page_b, base_url)

            page_a.goto(url, wait_until="domcontentloaded")
            page_b.goto(url, wait_until="domcontentloaded")

            # A deactivates the access, tightens 2FA, changes the role and grants the deletion approval.
            page_a.locator("input[name='is_active']").uncheck()
            page_a.locator("input[name='mfa_required']").check()
            page_a.locator("select[name='role']").select_option("lead")
            page_a.locator("input[name='can_confirm_deletion']").check()
            _submit(page_a)
            expect(page_a.get_by_text("Zugang wurde gespeichert.")).to_be_visible(timeout=10000)
            security = (
                f"(lambda u: (u.is_active, u.mfa_required, u.role, u.can_confirm_deletion))(User.objects.get(pk={pk}))"
            )
            assert _db(e2e_env, security) == "(False, True, 'lead', True)"

            # B (stale) sends an old change of the display name.
            new_name = f"Name von B {marker}"
            page_b.fill("input[name='display_name']", new_name)
            _submit(page_b)
            heading = page_b.locator("#current-access-heading")
            expect(heading).to_be_visible(timeout=10000)
            expect(heading).to_have_text("Aktueller Sicherheitsstand")
            expect(page_b.locator("input[name='display_name']")).to_have_value(new_name)
            assert _db(e2e_env, f"User.objects.get(pk={pk}).display_name") != new_name
            # The rejected submit changed none of A's security values, and the current state shows them.
            assert _db(e2e_env, security) == "(False, True, 'lead', True)"
            current = page_b.locator("section[aria-labelledby='current-access-heading']")
            # Every security value of the server state is shown next to its own label.
            for label, shown in (
                ("Aktiv", "Nein"),
                ("2FA erforderlich", "Ja"),
                ("Rolle", "Leitung"),
                ("Löschbestätigung", "Ja"),
            ):
                term = current.locator("dt", has_text=re.compile(rf"^\s*{re.escape(label)}\s*$"))
                expect(term, f"label {label!r}").to_have_count(1)
                expect(term.locator("xpath=following-sibling::dd[1]"), f"value of {label!r}").to_have_text(shown)
            # B's own form still carries B's (stale) values for the next, deliberate save.
            expect(page_b.locator("select[name='role']")).to_have_value("staff")
            expect(page_b.locator("input[name='is_active']")).to_be_checked()

            # The deliberate second save takes over B's form values.
            _submit(page_b)
            expect(page_b.get_by_text("Zugang wurde gespeichert.")).to_be_visible(timeout=10000)
            assert _db(e2e_env, f"User.objects.get(pk={pk}).display_name") == new_name
            assert _db(e2e_env, security) == "(True, False, 'staff', False)"
        finally:
            context_b.close()


STORED_VALUE = "Synthetic value 4711"


@pytest.fixture
def offer(e2e_env):
    """Throw-away types and fields for the forms below; the types are retired at the end."""
    suffix = uuid.uuid4().hex[:6]
    lines = django_shell(
        e2e_env,
        f"""
import json
from django.utils import timezone
from core.models import (Client, DocumentType, DocumentTypeField, Event, Facility, FieldCondition, FieldTemplate,
                         User)
facility = Facility.objects.get(name='Hauptstelle')
author = User.objects.get(username='miriam')
slugs, types, assigned = {{}}, {{}}, {{}}
for key, kind in (('kept', 'text'), ('flag', 'boolean'), ('target', 'text'), ('late', 'text'), ('other', 'text')):
    name = 'e2e-offer-' + key + '-{suffix}'
    slugs[key] = name
    FieldTemplate.objects.create(facility=facility, name=name, slug=name, field_type=kind)
for key, entity, fields in (('person', 'client', ('kept', 'flag', 'target', 'late')),
                            ('second', 'client', ('other',)), ('contact', 'event', ('kept', 'late'))):
    types[key] = DocumentType.objects.create(facility=facility, entity_type=entity, sensitivity='normal',
                                             name='E2E-Offer-' + key + '-{suffix}')
    for position, field in enumerate(fields):
        assigned[key, field] = DocumentTypeField.objects.create(
            document_type=types[key], sort_order=position,
            field_template=FieldTemplate.objects.get(facility=facility, slug=slugs[field]))
FieldCondition.objects.create(target_field=assigned['person', 'target'], operator='equals', value='show',
                              depends_on_field=assigned['person', 'kept'])
person = Client.objects.create(
    facility=facility, contact_stage='identified', pseudonym='E2E-Offer-{suffix}', created_by=author,
    document_type=types['person'], data_json={{slugs['kept']: 'old', slugs['flag']: True,
                                               slugs['target']: 'hidden text', slugs['late']: '{STORED_VALUE}'}})
contact = Event.objects.create(
    facility=facility, client=person, document_type=types['contact'], occurred_at=timezone.now(),
    created_by=author, data_json={{slugs['kept']: 'old', slugs['late']: '{STORED_VALUE}'}})
print('JSON|' + json.dumps({{'person': str(person.pk), 'contact': str(contact.pk), 'slugs': slugs,
                             'types': {{key: str(value.pk) for key, value in types.items()}}}}))
""",
    )
    seeded = json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])
    yield seeded
    django_shell(
        e2e_env,
        "from core.models import DocumentType\n"
        f"for document_type in DocumentType.objects.filter(pk__in={list(seeded['types'].values())}):\n"
        "    document_type.is_active = False\n"
        "    document_type.save()\n",
    )


def _change_late_field(e2e_env, offer: dict, **values) -> None:
    changes = "; ".join(f"field.{name} = {value!r}" for name, value in values.items())
    django_shell(
        e2e_env,
        "from core.models import FieldTemplate; "
        f"field = FieldTemplate.objects.get(facility__name='Hauptstelle', slug='{offer['slugs']['late']}'); "
        f"{changes}; field.save()",
    )


def _stored_values(e2e_env, model: str, pk: str, offer: dict) -> dict:
    lines = django_shell(
        e2e_env,
        f"import json; from core.models import {model}; from core.services.file_vault import safe_decrypt; "
        f"data = {model}.objects.get(pk='{pk}').data_json; "
        "print('JSON|' + json.dumps({key: safe_decrypt(value) for key, value in data.items()}))",
    )
    stored = json.loads([line for line in lines if line.startswith("JSON|")][-1][5:])
    names = {slug: key for key, slug in offer["slugs"].items()}
    return {names[slug]: value for slug, value in stored.items()}


def _offered(page, offer: dict) -> list[str]:
    """The fields the browser would name as offered, by their short key."""
    names = {slug: key for key, slug in offer["slugs"].items()} | {"": ""}
    sent = page.evaluate(
        "() => new FormData(document.querySelector('[data-conditional-fields]').closest('form'))"
        ".getAll('_offered_fields')"
    )
    return sorted(names[slug] for slug in sent)


class TestFieldNotOffered:
    """A field that was missing when the form was opened keeps its value (Refs #3374)."""

    def test_field_restricted_on_opening_and_readable_on_saving(self, staff_page, base_url, e2e_env, offer):
        page, slugs = staff_page, offer["slugs"]
        _change_late_field(e2e_env, offer, sensitivity="high")
        page.goto(f"{base_url}/events/{offer['contact']}/edit/", wait_until="domcontentloaded")
        expect(page.locator(f"[name='{slugs['kept']}']")).to_have_value("old")
        expect(page.locator(f"[name='{slugs['late']}']")).to_have_count(0)
        assert _offered(page, offer) == ["", "kept"]

        _change_late_field(e2e_env, offer, sensitivity="")
        page.fill(f"[name='{slugs['kept']}']", "new")
        _submit(page)
        _wait_saved(page, re.compile(r"/events/[0-9a-f-]{36}/$"))

        assert _stored_values(e2e_env, "Event", offer["contact"], offer) == {"kept": "new", "late": STORED_VALUE}

    def test_list_follows_the_type_and_covers_hidden_fields(self, staff_page, base_url, e2e_env, offer):
        page, slugs, types = staff_page, offer["slugs"], offer["types"]
        _change_late_field(e2e_env, offer, is_active=False)
        page.goto(f"{base_url}/clients/{offer['person']}/edit/", wait_until="domcontentloaded")
        kept, target = page.locator(f"[name='{slugs['kept']}']"), page.locator(f"[name='{slugs['target']}']")
        expect(kept).to_have_value("old")
        # The conditional field is not shown, but it is part of the form.
        expect(target).to_be_hidden()
        assert _offered(page, offer) == ["", "flag", "kept", "target"]

        switch_document_type(page, value=types["second"])
        assert _offered(page, offer) == ["", "other"]
        switch_document_type(page, value=types["person"])
        assert _offered(page, offer) == ["", "flag", "kept", "target"]

        _change_late_field(e2e_env, offer, is_active=True)
        kept.fill("show")
        expect(target).to_be_visible()
        expect(target).to_have_value("hidden text")
        kept.fill("new")
        expect(target).to_be_hidden()
        page.uncheck(f"[name='{slugs['flag']}']")
        _submit(page)
        _wait_saved(page, re.compile(r"/clients/[0-9a-f-]{36}/$"))

        assert _stored_values(e2e_env, "Client", offer["person"], offer) == {
            "kept": "new",
            "flag": False,
            "target": "hidden text",
            "late": STORED_VALUE,
        }
