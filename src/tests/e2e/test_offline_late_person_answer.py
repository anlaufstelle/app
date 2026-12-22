"""E2E: A late answer does not bring back an older offline copy of a person (Refs #3349).

Two tabs of one browser share the offline store. Tab A asks for a synthetic
person; the test holds that answer. Tab B removes the copy (HTTP 404, expiry
cleanup after a 304) or stores a newer server copy in the meantime. Released
afterwards, the held answer must neither restore the person nor replace the
newer copy. A request started after the removal may store the person again.

The service worker is blocked so that ``page.route`` sees every bundle request.
"""

import json
import re
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import pytest

from .test_offline_store import _bootstrap

pytestmark = pytest.mark.e2e

_BUNDLE_URL = re.compile(r"/api/v1/offline/bundle/client/")
# Synthetic person and task, not present on the server.
_PERSON = "33490000-0000-4000-8000-000000000001"
_TASK = "33490000-0000-4000-8000-000000000002"

_READ_PERSON = """async (pk) => {
    const s = window.offlineStore;
    const row = await s.db.clients.get(pk);
    const person = await s.getOfflineClient(pk);
    return {
        stored: Boolean(row),
        etag: row ? row.etag : null,
        tasks: person ? person.workitems.map((task) => [task.title, task.status]) : null,
        events: await s.db.events.where('clientPk').equals(pk).count(),
    };
}"""

_GONE = {"stored": False, "etag": None, "tasks": None, "events": 0}


def _bundle(schema, generated, title, status="open", expires=None):
    return {
        "schema_version": schema,
        "generated_at": generated.isoformat(),
        "ttl": 172800,
        "expires_at": (expires or generated + timedelta(hours=48)).isoformat(),
        "client": {"pk": _PERSON, "pseudonym": "Synthetisch", "is_active": True, "last_contact": None},
        "cases": [],
        "events": [],
        "workitems": [
            {
                "pk": _TASK,
                "title": title,
                "status": status,
                "priority": "normal",
                "item_type": "task",
                "assigned_to_pk": "",
                "updated_at": generated.isoformat(),
            }
        ],
        "document_types": [],
        "assignable_users": [],
    }


def _ok(route, bundle, etag):
    route.fulfill(status=200, content_type="application/json", body=json.dumps(bundle), headers={"ETag": etag})


class _HeldRoute:
    """Holds the first bundle request of a tab; later ones go to ``then``."""

    def __init__(self, page):
        self.page = page
        self.held = None
        self.then = lambda route: route.fulfill(status=404, content_type="application/json", body="{}")
        page.route(_BUNDLE_URL, self._handle)

    def _handle(self, route):
        if self.held is None:
            self.held = route
        else:
            self.then(route)

    def wait(self):
        for _ in range(400):
            if self.held is not None:
                return self.held
            self.page.wait_for_timeout(25)
        raise AssertionError("bundle request of tab A was not sent")


def _store(page, bundle, etag):
    page.evaluate(
        "([bundle, etag]) => window.offlineStore.saveClientBundle(bundle, etag).then(() => null)", [bundle, etag]
    )


def _start(page, call):
    """Start ``take`` or ``revalidate`` in the page and keep its promise."""
    page.evaluate(
        """([call, pk]) => {
            const run = call === 'take'
                ? window.offlineClient.takeClientOffline(pk).then(() => 'stored')
                : window.offlineStore.revalidateCachedClient(pk);
            window.__lateAnswer = run.catch((error) => error.name || 'error');
        }""",
        [call, _PERSON],
    )


@pytest.fixture
def two_tabs(browser, base_url, _login_storage_state):
    context = browser.new_context(storage_state=_login_storage_state, locale="de-DE", service_workers="block")
    first = context.new_page()
    first.set_default_timeout(30000)
    try:
        _bootstrap(first, base_url)
        second = context.new_page()
        second.set_default_timeout(30000)
        second.goto(base_url, wait_until="domcontentloaded")
        second.wait_for_function("window.crypto_session && window.offlineStore && window.offlineClient")
        assert second.evaluate(
            "async () => { await window.crypto_session.awaitReady?.(); return window.crypto_session.hasSessionKey(); }"
        ), "second tab must share the session key of the first"
        schema = first.evaluate("() => window.offlineStore.BUNDLE_SCHEMA_VERSION")
        yield first, second, schema
    finally:
        with suppress(Exception):
            first.evaluate("() => window.offlineStore.purgeAll()")
        context.close()


def test_answer_requested_before_404_in_other_tab_does_not_restore_person(two_tabs):
    tab_a, tab_b, schema = two_tabs
    now = datetime.now(UTC)
    _store(tab_a, _bundle(schema, now - timedelta(hours=1), "Gespeichert"), '"stored"')
    route_a = _HeldRoute(tab_a)
    tab_b.route(_BUNDLE_URL, lambda route: route.fulfill(status=404, content_type="application/json", body="{}"))

    _start(tab_a, "take")
    held = route_a.wait()
    assert tab_b.evaluate("pk => window.offlineStore.revalidateCachedClient(pk)", _PERSON) == "purged"
    assert tab_b.evaluate(_READ_PERSON, _PERSON) == _GONE

    # Built before the person was deleted; the new request after it gets 404.
    _ok(held, _bundle(schema, now, "Spaet"), '"late"')
    assert tab_a.evaluate("() => window.__lateAnswer") == "BundleFetchError"
    assert tab_a.evaluate(_READ_PERSON, _PERSON) == _GONE
    assert tab_b.evaluate(_READ_PERSON, _PERSON) == _GONE

    # A request started afterwards is authorized anew.
    route_a.then = lambda route: _ok(route, _bundle(schema, datetime.now(UTC), "Neu"), '"fresh"')
    _start(tab_a, "take")
    assert tab_a.evaluate("() => window.__lateAnswer") == "stored"
    assert tab_b.evaluate(_READ_PERSON, _PERSON)["tasks"] == [["Neu", "open"]]


def test_answer_requested_before_expiry_cleanup_in_other_tab_does_not_restore_person(two_tabs):
    tab_a, tab_b, schema = two_tabs
    now = datetime.now(UTC)
    expires = now + timedelta(seconds=3)
    _store(tab_a, _bundle(schema, now - timedelta(hours=48), "Gespeichert", expires=expires), '"stored"')
    route_a = _HeldRoute(tab_a)
    route_a.then = lambda route: _ok(route, _bundle(schema, datetime.now(UTC), "Neu"), '"fresh"')
    tab_b.route(_BUNDLE_URL, lambda route: route.fulfill(status=304, headers={"ETag": '"stored"'}))

    _start(tab_a, "take")
    held = route_a.wait()
    # The 304 confirms the copy without extending it; the cleanup then removes it.
    assert tab_b.evaluate("pk => window.offlineStore.revalidateCachedClient(pk)", _PERSON) == "not-modified"
    tab_b.wait_for_function("expires => Date.now() > expires", arg=expires.timestamp() * 1000)
    tab_b.evaluate("() => window.offlineStore.purgeExpired()")
    assert tab_b.evaluate(_READ_PERSON, _PERSON) == _GONE

    # Built before the cleanup and valid for 48 hours: discarded. The take asks
    # once more and stores the answer to that new request.
    _ok(held, _bundle(schema, now, "Spaet"), '"late"')
    assert tab_a.evaluate("() => window.__lateAnswer") == "stored"
    assert tab_a.evaluate(_READ_PERSON, _PERSON)["tasks"] == [["Neu", "open"]]
    assert tab_b.evaluate(_READ_PERSON, _PERSON)["tasks"] == [["Neu", "open"]]


def test_older_answer_arriving_last_does_not_replace_newer_copy_of_other_tab(two_tabs):
    tab_a, tab_b, schema = two_tabs
    now = datetime.now(UTC)
    _store(tab_a, _bundle(schema, now - timedelta(hours=1), "Gespeichert"), '"stored"')
    route_a = _HeldRoute(tab_a)
    newer = _bundle(schema, now - timedelta(seconds=1), "Neuer", status="in_progress")
    tab_b.route(_BUNDLE_URL, lambda route: _ok(route, newer, '"newer"'))

    _start(tab_a, "revalidate")
    held = route_a.wait()
    assert tab_b.evaluate("pk => window.offlineStore.revalidateCachedClient(pk)", _PERSON) == "refreshed"

    # The server made this copy before the newer one; it arrives last.
    _ok(held, _bundle(schema, now - timedelta(seconds=5), "Aelter"), '"older"')
    assert tab_a.evaluate("() => window.__lateAnswer") == "discarded"
    for tab in (tab_a, tab_b):
        person = tab.evaluate(_READ_PERSON, _PERSON)
        assert person["tasks"] == [["Neuer", "in_progress"]]
        assert person["etag"] == '"newer"'
