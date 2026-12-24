"""E2E: offline entries do not follow an account into another facility (Refs #3361).

The whole way in a real browser, with an own account and an own second facility
per test, because the E2E database is shared:

1. Two tasks are recorded offline in the first facility, one through each local
   store. The account is moved and signs in again. Neither task reaches a
   facility, both leave a row with kind and time but without content, the banner
   counts exactly these rows, and discarding asks first.
2. Tasks from the time before the update carry no facility. They are refused once
   and wait for a decision: save here, export or discard. This holds for a task
   without a type only: a type belongs to one facility and names it.
3. A second tab signs the moved account in while the first tab is still sending.
"""

import re
import textwrap
import uuid
from contextlib import suppress
from pathlib import Path

import pytest
from playwright.sync_api import expect

from ._helpers import SEED_PASSWORD, django_shell, do_real_login, wait_until
from .test_mfa_session_revocation import (
    _dispatch_online_and_await_sync,
    _new_context,
    _raw_new_entry_count,
    _raw_queue_count,
)
from .test_offline_form_relogin_replay import _purge_and_close

pytestmark = pytest.mark.e2e

LOST = "Dieser Eintrag ist nicht mehr lesbar, sein Inhalt wurde von diesem Gerät gelöscht."
UNKNOWN = "Es ist nicht bekannt, in welcher Einrichtung diese Aufgabe erfasst wurde."


def _shell(e2e_env, script):
    return django_shell(e2e_env, textwrap.dedent(script))


@pytest.fixture
def account(e2e_env):
    """A staff account in the seeded facility and an empty second facility to move it to."""
    suffix = uuid.uuid4().hex[:8]
    username, facility = f"e2e-move-{suffix}", f"E2E-Move-{suffix}"
    _shell(
        e2e_env,
        f"""
        from core.models import Facility, User
        home = Facility.objects.get(name="Hauptstelle")
        Facility.objects.create(organization=home.organization, name={facility!r})
        User.objects.create_user(
            username={username!r}, password={SEED_PASSWORD!r}, role=User.Role.STAFF, facility=home
        )
        """,
    )
    yield {"username": username, "facility": facility, "title": f"Move-Task-{suffix}"}
    _shell(
        e2e_env,
        f"""
        from core.models import Facility, User, WorkItem
        WorkItem.objects.filter(title__startswith="Move-Task-{suffix}").delete()
        User.objects.filter(username={username!r}).update(is_active=False)
        Facility.objects.filter(name={facility!r}).update(is_active=False)
        """,
    )


def _move(e2e_env, account):
    """Move the account as the administration does, through ``save()`` and its signals."""
    _shell(
        e2e_env,
        f"""
        from core.models import Facility, User
        user = User.objects.get(username={account["username"]!r})
        user.facility = Facility.objects.get(name={account["facility"]!r})
        user.save()
        """,
    )


def _places(e2e_env, title):
    """The facility names of all tasks with this title, one per task."""
    lines = _shell(
        e2e_env,
        f"""
        from core.models import WorkItem
        for name in WorkItem.objects.filter(title={title!r}).values_list("facility__name", flat=True):
            print(f"PLACE|{{name}}")
        """,
    )
    return [line.partition("|")[2] for line in lines if line.startswith("PLACE|")]


def _open_conflicts(page, base_url):
    page.goto(f"{base_url}/offline/conflicts/", wait_until="domcontentloaded")
    expect(page.get_by_test_id("conflict-list-view")).to_be_visible()


def _go_offline_on_the_task_form(page, base_url):
    page.goto(f"{base_url}/workitems/new/", wait_until="domcontentloaded")
    page.wait_for_function("() => window.offlineQueue && window.offlineEdit")
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")


def _queue_task(page, title):
    """Store the form request the service worker hands over when a submission finds no network."""
    page.evaluate(
        """async (title) => {
            const body = new URLSearchParams({item_type: 'task', title, priority: 'normal', recurrence: 'none'});
            await window.offlineQueue.enqueueRequest('/workitems/new/', 'POST', body.toString(), {
                'content-type': 'application/x-www-form-urlencoded',
            });
        }""",
        title,
    )


def _save_task_with_the_form(page, title):
    form = page.locator("form[data-live-offline-create='workitem']")
    form.locator("input[name='title']").fill(title)
    form.get_by_role("button", name="Speichern", exact=True).click()
    expect(page.locator("[data-live-offline-status]")).to_contain_text("Offline gespeichert")


def _sync(page, base_url):
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    page.wait_for_function("() => window.offlineStore && window.syncOrchestrator")
    result = _dispatch_online_and_await_sync(page)
    assert not result.get("error") and not result["timedOut"], result


def _forget_the_origin(page, store):
    """Turn the stored entries into those of a version that did not record the facility."""
    page.evaluate(
        """async (table) => {
            const store = window.offlineStore;
            for (const row of await store.listDecrypted(table)) {
                const {facilityPk, ...data} = row.data;
                if (!facilityPk) throw new Error('the entry carries no facility');
                await store.putEncrypted(table, {...row, data});
            }
        }""",
        store,
    )


def test_moved_account_sees_a_row_for_every_lost_entry(base_url, browser, e2e_env, account):
    context = page = None
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=account["username"])
        _go_offline_on_the_task_form(page, base_url)
        _queue_task(page, account["title"] + "-queue")
        _save_task_with_the_form(page, account["title"] + "-entry")
        assert (_raw_new_entry_count(page), _raw_queue_count(page)) == (1, 1)

        # The network returns after the move, otherwise the page would send right away.
        _move(e2e_env, account)
        page.context.clear_cookies()
        page.context.set_offline(False)
        do_real_login(page, base_url, username=account["username"])
        _open_conflicts(page, base_url)

        rows = page.get_by_test_id("lost-entry-item")
        expect(rows).to_have_count(2)
        for row in rows.all():
            expect(row).to_contain_text(LOST)
        expect(rows.filter(has_text="Kontakt oder Aufgabe")).to_have_count(1)
        expect(rows.filter(has_text="Erfasst:")).to_have_count(1)
        assert account["title"] not in page.content()
        expect(page.get_by_test_id("conflict-banner")).to_contain_text("2")

        page.once("dialog", lambda dialog: dialog.dismiss())
        rows.first.get_by_role("button", name="Verwerfen").click()
        expect(rows).to_have_count(2)
        page.once("dialog", lambda dialog: dialog.accept())
        rows.first.get_by_role("button", name="Verwerfen").click()
        expect(rows).to_have_count(1)
        expect(page.get_by_test_id("conflict-banner")).to_contain_text("1")

        _sync(page, base_url)
        assert _places(e2e_env, account["title"] + "-queue") == []
        assert _places(e2e_env, account["title"] + "-entry") == []
    finally:
        _purge_and_close(context, page)


def test_each_task_without_a_facility_waits_for_its_decision(base_url, browser, e2e_env, account):
    context = page = None
    titles = {choice: f"{account['title']}-{choice}" for choice in ("save", "export", "discard")}
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=account["username"])
        _go_offline_on_the_task_form(page, base_url)
        for title in titles.values():
            _queue_task(page, title)
        _forget_the_origin(page, "queue")
        page.context.set_offline(False)
        _sync(page, base_url)
        _open_conflicts(page, base_url)

        rows = page.get_by_test_id("queue-dead-item")
        expect(rows).to_have_count(3)
        for row in rows.all():
            expect(row).to_contain_text(UNKNOWN)
            expect(row.get_by_role("button", name="Erneut versuchen")).to_have_count(0)
        assert [_places(e2e_env, title) for title in titles.values()] == [[], [], []], "nothing is saved by itself"

        page.once("dialog", lambda dialog: dialog.accept())
        with page.expect_download() as download:
            rows.nth(1).get_by_role("button", name="Exportieren").click()
        assert titles["export"] in Path(download.value.path()).read_text(encoding="utf-8")
        expect(rows).to_have_count(3)

        page.once("dialog", lambda dialog: dialog.accept())
        rows.nth(2).get_by_role("button", name="Verwerfen").click()
        expect(rows).to_have_count(2)

        rows.first.get_by_role("button", name="In dieser Einrichtung speichern").click()
        expect(rows).to_have_count(1)
        _sync(page, base_url)
        assert _places(e2e_env, titles["save"]) == ["Hauptstelle"]
        assert _places(e2e_env, titles["export"]) == []
        assert _places(e2e_env, titles["discard"]) == []
    finally:
        _purge_and_close(context, page)


def test_entry_of_the_offline_form_can_be_saved_here(base_url, browser, e2e_env, account):
    context = page = None
    # The seeded facility has one task type, and the form selects it. A task that names
    # nothing comes from a facility without task types, such as the second one.
    _move(e2e_env, account)
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=account["username"])
        _go_offline_on_the_task_form(page, base_url)
        expect(page.locator("select[name='document_type']")).to_have_value("")
        _save_task_with_the_form(page, account["title"])
        _forget_the_origin(page, "events")
        page.context.set_offline(False)
        _sync(page, base_url)
        _open_conflicts(page, base_url)

        row = page.get_by_test_id("dead-event-item")
        expect(row).to_contain_text(UNKNOWN)
        assert _places(e2e_env, account["title"]) == []
        row.get_by_role("button", name="In dieser Einrichtung speichern").click()
        expect(row).to_have_count(0)
        _sync(page, base_url)
        assert _places(e2e_env, account["title"]) == [account["facility"]]
    finally:
        _purge_and_close(context, page)


def _sign_in_beside_a_running_transfer(page, base_url, username):
    """Sign in without waiting for the key: this tab reads it once the other one has sent its entries."""
    page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
    page.fill("#id_username", username)
    page.fill("#id_password", SEED_PASSWORD)
    page.click("#login-form button[type=submit]")
    page.wait_for_url(re.compile(r"^(?!.*/login/)"), timeout=15000)


def test_second_tab_signs_in_while_the_first_one_sends(base_url, browser, e2e_env, account):
    """The request is under way when the account is moved and signs in next door."""
    context = page = None
    held = []

    def hold_the_first_transfer(route):
        if route.request.method == "POST" and not held:
            held.append(route)
        else:
            route.continue_()

    try:
        # Requests pass a service worker unseen, so the route needs a context without one.
        context = browser.new_context(locale="de-DE", timezone_id="Europe/Berlin", service_workers="block")
        page = context.new_page()
        page.set_default_timeout(30000)
        do_real_login(page, base_url, username=account["username"])
        _go_offline_on_the_task_form(page, base_url)
        _queue_task(page, account["title"])
        page.route("**/workitems/new/", hold_the_first_transfer)
        page.evaluate(
            """() => {
                window.finishedSyncs = 0;
                window.addEventListener(window.syncOrchestrator.SYNC_FINISHED_EVENT, () => {
                    window.finishedSyncs += 1;
                });
            }"""
        )
        page.context.set_offline(False)
        assert wait_until(page, lambda: bool(held)), "the first tab did not start to send"

        _move(e2e_env, account)
        second = context.new_page()
        _sign_in_beside_a_running_transfer(second, base_url, account["username"])
        held[0].continue_()
        page.wait_for_function("() => window.finishedSyncs > 0")

        assert _places(e2e_env, account["title"]) == [], "the task of the old facility must not be saved anywhere"
        for tab in (page, second):
            _open_conflicts(tab, base_url)
            expect(tab.get_by_test_id("lost-entry-item")).to_have_count(1)
            expect(tab.get_by_test_id("lost-entry-item")).to_contain_text("Aufgabe")
            assert account["title"] not in tab.content()
    finally:
        # After a failure the request may still be held, and with it the lock all tabs share.
        for route in held:
            with suppress(Exception):
                route.abort()
        _purge_and_close(context, page)
