"""E2E: open offline views stop naming an account the latest list hides (Refs #3330).

Tab A shows the offline task list with copies that still name an account. The
latest copy, stored by tab B, no longer names it, as after a promotion to a
system account. Tab A must drop the name without a reload: when the sync of
tab B announces itself, when tab A is shown again after it missed that
message, when the page comes back with "Back", and after a sign-in in tab B
whose page moved on while its facility fetch was still running.

The service worker is blocked so that ``page.route`` sees every bundle request;
the list is opened at its online shell address. Headless Chromium keeps every
page visible, so the test announces a page shown again the way the browser does
(``visibilitychange`` with ``visible``).
"""

import json
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect

from ._helpers import do_real_login
from .test_offline_store import _bootstrap

pytestmark = pytest.mark.e2e

_FACILITY_URL = re.compile(r"/api/v1/offline/bundle/facility/")
_LIST = "/offline/workitems/?assigned_to=all"
# Synthetic person, task and accounts, not present on the server.
_PERSON = "33300000-0000-4000-8000-000000000001"
_TASK = "33300000-0000-4000-8000-000000000002"
_VISIBLE = {"pk": "33300000-0000-4000-8000-000000000003", "name": "Sichtbares Teammitglied"}
_HIDDEN = {"pk": "33300000-0000-4000-8000-000000000004", "name": "Hochgestuftes Konto"}


def _facility(schema, generated, users):
    return {
        "schema_version": schema,
        "features": ["clients", "workitems"],
        "navigation": {"client_modules": True},
        "document_types": [],
        "assignable_users": users,
        "user_pk": "",
        "generated_at": generated.isoformat(),
        "expires_at": (generated + timedelta(hours=48)).isoformat(),
        "ttl": 172800,
    }


def _person(schema, generated, users):
    return {
        "schema_version": schema,
        "generated_at": generated.isoformat(),
        "expires_at": (generated + timedelta(hours=48)).isoformat(),
        "ttl": 172800,
        "client": {"pk": _PERSON, "pseudonym": "Synthetisch", "is_active": True, "last_contact": None},
        "cases": [],
        "events": [],
        "workitems": [
            {
                "pk": _TASK,
                "title": "Rueckruf",
                "status": "open",
                "priority": "normal",
                "item_type": "task",
                "assigned_to_pk": _HIDDEN["pk"],
                "assigned_to_visible": True,
                "can_edit": True,
                "updated_at": generated.isoformat(),
            }
        ],
        "document_types": [],
        "assignable_users": users,
    }


def _store_old_copies(page):
    """Both copies an hour old and naming both accounts."""
    old = datetime.now(UTC) - timedelta(hours=1)
    page.evaluate(
        """async ([facility, person]) => {
            await window.offlineStore.saveFacilityBundle(facility);
            await window.offlineStore.saveClientBundle(person);
        }""",
        [_facility(2, old, [_VISIBLE, _HIDDEN]), _person(_schema(page), old, [_VISIBLE, _HIDDEN])],
    )


def _schema(page):
    return page.evaluate("() => window.offlineStore.BUNDLE_SCHEMA_VERSION")


def _store_newer_facility(page):
    """The facility copy of a sync after the promotion; no message to other tabs."""
    page.evaluate(
        "facility => window.offlineStore.saveFacilityBundle(facility).then(() => null)",
        _facility(2, datetime.now(UTC), [_VISIBLE]),
    )


def _open_list(page, base_url):
    page.goto(f"{base_url}{_LIST}", wait_until="domcontentloaded")
    page.wait_for_function("window.offlineStore && window.Alpine")
    _expect_named(page, _HIDDEN["name"], 1)


def _expect_named(page, name, count):
    options = page.locator("[data-testid='offline-workitem-list'] select[name='assigned_to'] option")
    expect(options.filter(has_text=name)).to_have_count(count)


def _show_again(page):
    page.evaluate(
        """() => {
            Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
            document.dispatchEvent(new Event('visibilitychange'));
        }"""
    )


def _open_two_tabs(context, base_url):
    """Tab A with the old copies stored and tab B, both pages of ``context``."""
    first = context.new_page()
    first.set_default_timeout(30000)
    try:
        _bootstrap(first, base_url)
        _store_old_copies(first)
        second = context.new_page()
        second.set_default_timeout(30000)
        second.goto(base_url, wait_until="domcontentloaded")
        second.wait_for_function("window.crypto_session && window.offlineStore && window.syncOrchestrator")
        yield first, second
    finally:
        with suppress(Exception):
            first.evaluate("() => window.offlineStore.purgeAll()")
        context.close()


@pytest.fixture
def two_tabs(browser, base_url, _login_storage_state):
    context = browser.new_context(storage_state=_login_storage_state, locale="de-DE", service_workers="block")
    yield from _open_two_tabs(context, base_url)


@pytest.fixture
def two_tabs_signed_in_here(browser, base_url):
    """Two tabs of a context that signed in on its own.

    A new sign-in in tab B replaces the session of the context, and the server
    deletes the session it replaces. Started from the shared cached sign-in,
    every later test of this worker would inherit a session that is gone.
    """
    context = browser.new_context(locale="de-DE", service_workers="block")
    page = context.new_page()
    try:
        do_real_login(page, base_url, username="admin")
        page.close()
    except Exception:
        context.close()
        raise
    yield from _open_two_tabs(context, base_url)


def test_sync_in_another_tab_updates_the_open_list(two_tabs, base_url):
    tab_a, tab_b = two_tabs
    _open_list(tab_a, base_url)
    tab_b.route(
        _FACILITY_URL,
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_facility(2, datetime.now(UTC), [_VISIBLE])),
            headers={"ETag": '"after-promotion"'},
        ),
    )
    result = tab_b.evaluate(
        """async () => {
            const result = await window.offlineStore.revalidateCachedFacility();
            window.syncOrchestrator.broadcast({ type: 'sync-finished', facilityRevalidation: result });
            return result;
        }"""
    )
    assert result == "refreshed"
    _expect_named(tab_a, _HIDDEN["name"], 0)
    _expect_named(tab_a, _VISIBLE["name"], 1)


def test_tab_shown_again_reads_the_accounts_it_missed(two_tabs, base_url):
    tab_a, tab_b = two_tabs
    _open_list(tab_a, base_url)
    _store_newer_facility(tab_b)
    # No message reached tab A: it still names the account until it is shown again.
    _expect_named(tab_a, _HIDDEN["name"], 1)
    _show_again(tab_a)
    _expect_named(tab_a, _HIDDEN["name"], 0)
    _expect_named(tab_a, _VISIBLE["name"], 1)


def test_page_restored_with_back_reads_the_accounts_again(two_tabs, base_url):
    tab_a, tab_b = two_tabs
    _open_list(tab_a, base_url)
    tab_a.goto(f"{base_url}/offline/clients/", wait_until="domcontentloaded")
    _store_newer_facility(tab_b)
    tab_a.go_back(wait_until="domcontentloaded")
    tab_a.wait_for_function("window.offlineStore && window.Alpine")
    _expect_named(tab_a, _HIDDEN["name"], 0)
    _expect_named(tab_a, _VISIBLE["name"], 1)


def test_sign_in_that_moves_on_during_the_facility_fetch(two_tabs_signed_in_here, base_url):
    tab_a, tab_b = two_tabs_signed_in_here
    _open_list(tab_a, base_url)
    held = []

    def hold(route):
        # No answer yet; the route is aborted when the test ends.
        held.append(route)

    # Every facility answer stays out: the sign-in page starts its fetch after
    # deriving the key and does not wait for it, so the redirect comes first.
    tab_b.route(_FACILITY_URL, hold)
    try:
        with tab_b.expect_request(_FACILITY_URL):
            do_real_login(tab_b, base_url)
        assert "/login/" not in tab_b.url
        # Nothing half fetched was stored, and the new key cannot open the copies
        # of tab A: once shown again, tab A no longer names the account.
        assert tab_b.evaluate("() => window.offlineStore.getOfflineFacility()") is None
        _show_again(tab_a)
        _expect_named(tab_a, _HIDDEN["name"], 0)
    finally:
        tab_b.unroute(_FACILITY_URL, hold)
        for route in held:
            with suppress(Exception):
                route.abort()
