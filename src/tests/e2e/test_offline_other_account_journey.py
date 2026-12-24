"""E2E: offline entries of one account survive the sign-in of another one (Refs #3361).

Two own accounts share one browser. The first one records two tasks offline, one
through each local store, and an idle lock removes its key. The second account
signs in and synchronises: it sees none of the entries, sends none and no row
claims that they are lost. When the first account signs in again with the same
password, both tasks are transferred under its own name.

The marks at an entry are hints, not the proof of whose it is: the server
computes them with its own key and names an account differently once that key
was replaced. The second test gives the waiting entries such older marks. The
key of the account still opens them, so they are transferred as its own.
"""

import textwrap
import uuid

import pytest
from playwright.sync_api import expect

from ._helpers import SEED_PASSWORD, django_shell, do_real_login, wait_until
from .test_mfa_session_revocation import _new_context, _raw_new_entry_count, _raw_queue_count
from .test_offline_facility_move_journey import (
    _go_offline_on_the_task_form,
    _open_conflicts,
    _queue_task,
    _save_task_with_the_form,
    _sync,
)
from .test_offline_form_relogin_replay import _purge_and_close
from .test_sync_orchestrator import _stamp_stale_activity

pytestmark = pytest.mark.e2e


@pytest.fixture
def accounts(e2e_env):
    """Two staff accounts of the same facility with the same password but their own salts."""
    suffix = uuid.uuid4().hex[:8]
    first, second = f"e2e-first-{suffix}", f"e2e-second-{suffix}"
    title = f"Shared-Device-Task-{suffix}"
    django_shell(
        e2e_env,
        textwrap.dedent(
            f"""
            from core.models import Facility, User
            home = Facility.objects.get(name="Hauptstelle")
            for name in ({first!r}, {second!r}):
                User.objects.create_user(
                    username=name, password={SEED_PASSWORD!r}, role=User.Role.STAFF, facility=home
                )
            """
        ),
    )
    yield {"first": first, "second": second, "title": title}
    django_shell(
        e2e_env,
        textwrap.dedent(
            f"""
            from core.models import User, WorkItem
            WorkItem.objects.filter(title__startswith={title!r}).delete()
            User.objects.filter(username__in=({first!r}, {second!r})).update(is_active=False)
            """
        ),
    )


def _authors(e2e_env, title):
    """Title and author of every stored task whose title starts like this."""
    lines = django_shell(
        e2e_env,
        textwrap.dedent(
            f"""
            from core.models import WorkItem
            tasks = WorkItem.objects.filter(title__startswith={title!r})
            for row in tasks.values_list("title", "created_by__username"):
                print("TASK|" + "|".join(row))
            """
        ),
    )
    return sorted(tuple(line.split("|")[1:]) for line in lines if line.startswith("TASK|"))


def test_entries_wait_for_the_account_that_wrote_them(base_url, browser, e2e_env, accounts):
    title = accounts["title"]
    context = page = None
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=accounts["first"])
        _go_offline_on_the_task_form(page, base_url)
        _queue_task(page, title + "-queue")
        _save_task_with_the_form(page, title + "-entry")
        assert _stamp_stale_activity(page, wipe_under_lock=True) is False, "the idle lock must remove the key"
        assert (_raw_new_entry_count(page), _raw_queue_count(page)) == (1, 1)

        # The session has ended as well. Signing out on purpose would delete the entries.
        context.clear_cookies()
        context.set_offline(False)
        do_real_login(page, base_url, username=accounts["second"])
        _sync(page, base_url)
        _open_conflicts(page, base_url)
        expect(page.get_by_test_id("lost-entry-item")).to_have_count(0)
        assert title not in page.content()
        assert _authors(e2e_env, title) == [], "the second account must not send the entries"
        assert (_raw_new_entry_count(page), _raw_queue_count(page)) == (1, 1)

        context.clear_cookies()
        do_real_login(page, base_url, username=accounts["first"])
        _sync(page, base_url)

        own = [(title + "-entry", accounts["first"]), (title + "-queue", accounts["first"])]
        assert wait_until(page, lambda: _authors(e2e_env, title) == own), _authors(e2e_env, title)
        assert (_raw_new_entry_count(page), _raw_queue_count(page)) == (0, 0)
        _open_conflicts(page, base_url)
        expect(page.get_by_test_id("lost-entry-item")).to_have_count(0)
    finally:
        _purge_and_close(context, page)


def _give_older_marks(page):
    """Leave the waiting entries as a replaced server key would: with marks no sign-in gets any more."""
    return page.evaluate(
        """async () => new Promise((resolve) => {
            const req = indexedDB.open('anlaufstelle-offline');
            req.onerror = () => resolve('open-error');
            req.onsuccess = () => {
                const db = req.result;
                const tx = db.transaction(['events', 'queue'], 'readwrite');
                let changed = 0;
                for (const name of ['events', 'queue']) {
                    const table = tx.objectStore(name);
                    table.getAll().onsuccess = (read) => {
                        for (const row of read.target.result) {
                            if (!row.data || !row.data.account) continue;
                            row.data = {...row.data, account: 'a'.repeat(32), keyState: 'b'.repeat(32)};
                            table.put(row);
                            changed += 1;
                        }
                    };
                }
                tx.oncomplete = () => { db.close(); resolve(changed); };
                tx.onerror = tx.onabort = () => { db.close(); resolve('tx-error'); };
            };
        })"""
    )


def test_own_entries_are_sent_when_the_server_names_the_account_differently(base_url, browser, e2e_env, accounts):
    title = accounts["title"]
    context = page = None
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=accounts["first"])
        _go_offline_on_the_task_form(page, base_url)
        _queue_task(page, title + "-queue")
        _save_task_with_the_form(page, title + "-entry")
        assert _stamp_stale_activity(page, wipe_under_lock=True) is False, "the idle lock must remove the key"
        assert _give_older_marks(page) >= 2, "both waiting entries must carry marks"

        context.clear_cookies()
        context.set_offline(False)
        do_real_login(page, base_url, username=accounts["first"])
        _sync(page, base_url)

        own = [(title + "-entry", accounts["first"]), (title + "-queue", accounts["first"])]
        assert wait_until(page, lambda: _authors(e2e_env, title) == own), _authors(e2e_env, title)
        assert (_raw_new_entry_count(page), _raw_queue_count(page)) == (0, 0)
        _open_conflicts(page, base_url)
        expect(page.get_by_test_id("lost-entry-item")).to_have_count(0)
    finally:
        _purge_and_close(context, page)
