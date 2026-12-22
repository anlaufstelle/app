"""E2E: a service worker update replaces the old shell generation and keeps unsent offline work (Refs #2011).

A device that already runs an older worker holds an older Cache Storage
generation and an encrypted offline queue. After the update to the current
worker (new ``CACHE_NAME``) the user must get the current shell with the
minified offline modules and the current stylesheet, no console or CSP errors, no 404 on ``*.min.js``,
and the unsent entry must still be in the queue and be sent exactly once.

Simulation limits: Playwright cannot serve a different worker script for
``/sw.js``. The old generation is therefore simulated by pre-seeding cache
names of an older ``CACHE_NAME`` (precache, runtime and shell-language caches)
with stale shell entries in the real browser; the update is the real browser
update path (``register('/sw.js?<probe>')``, same scope, another script URL).
Running a genuine older worker build on an installed device stays a manual
check.
"""

import re
import uuid
from contextlib import suppress
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from playwright.sync_api import expect

from ._helpers import django_shell, do_real_login, track_console_errors, wait_until
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker
from ._offline_parity import (
    expect_offline_shell,
    go_cold_offline,
    go_offline,
    parity_context,
    record_evidence,
    take_person_offline,
)
from .test_mfa_session_revocation import (
    _capture_task_offline,
    _dispatch_online_and_await_sync,
    _new_context,
    _raw_queue_count,
)
from .test_offline_android_journeys import _raw_new_record_count, _seed_client
from .test_offline_edit_conflict import _edit_notiz_offline, _server_client_event_notes

pytestmark = pytest.mark.e2e

USERNAME = "markus"
OLD_CACHE = "anlaufstelle-v0-old"  # stands in for the previous generation, any older name works
STALE_MARKER = "stale-old-generation"
STYLESHEET = "/static/css/styles.css"


def _workitem_count(e2e_env, title: str) -> int:
    lines = django_shell(
        e2e_env,
        "from core.models import WorkItem; "
        f"print('N|%d' % WorkItem.objects.filter(title='{title}', is_deleted=False).count())",
    )
    return int([line for line in lines if line.startswith("N|")][-1].split("|")[1])


def _seed_old_generation(page) -> None:
    page.evaluate(
        """async ({oldCache, marker}) => {
            for (const name of [oldCache, oldCache + '-runtime', oldCache + '-shell-language-de']) {
                const cache = await caches.open(name);
                await cache.put('/static/js/offline-queue.min.js', new Response('/* ' + marker + ' */'));
                await cache.put('/offline/workitem-shell/', new Response('<html>' + marker + '</html>'));
                await cache.put('/static/css/styles.css', new Response('/* ' + marker + ' */'));
            }
        }""",
        {"oldCache": OLD_CACHE, "marker": STALE_MARKER},
    )


def _old_generation_gone(page) -> bool:
    """True once no cache of the simulated old generation is left (tolerates a reload in between)."""
    try:
        keys = page.evaluate("async () => await caches.keys()")
    except Exception:  # the page may reload while the new worker takes over
        return False
    return not [k for k in keys if k.startswith(OLD_CACHE)]


def _current_cache_name(page) -> str:
    current_cache = re.search(r'CACHE_NAME = "([^"]+)"', page.evaluate("async () => (await fetch('/sw.js')).text()"))
    assert current_cache, "CACHE_NAME not found in /sw.js"
    return current_cache.group(1)


def _cached_text(page, cache_name, path) -> str | None:
    return page.evaluate(
        """async ([name, path]) => {
            const cache = await caches.open(name);
            const hit = await cache.match(path);
            return hit ? await hit.text() : null;
        }""",
        [cache_name, path],
    )


def _assert_current_generation(page, current_cache, base_url):
    keys = page.evaluate("async () => await caches.keys()")
    assert current_cache in keys, keys
    precached = _cached_text(page, current_cache, "/static/js/offline-queue.min.js")
    assert precached and STALE_MARKER not in precached, "the new generation must hold the current module"
    # ``page.request`` bypasses the service worker, so this is the server's own answer (Refs #3345).
    served = page.request.get(f"{base_url}{STYLESHEET}")
    assert served.ok, served.status
    assert ".event-list-row" in served.text(), "the stylesheet of this build lacks the contact list rules"
    assert _cached_text(page, current_cache, STYLESHEET) == served.text(), (
        "the new generation must hold the current stylesheet"
    )


def test_update_drops_old_generation_and_keeps_unsent_queue(base_url, browser, e2e_env):
    title = f"SW-Update {uuid.uuid4().hex[:6]}"
    probe = f"e2e-update-{uuid.uuid4().hex[:8]}"
    context = page = None
    try:
        context, page = _new_context(browser)
        do_real_login(page, base_url, username=USERNAME)
        _wait_for_active_service_worker(page)
        _capture_task_offline(page, base_url, title)
        assert _workitem_count(e2e_env, title) == 0
        assert _raw_queue_count(page) == 1, "the entry is still unsent when the update arrives"
        current_cache = _current_cache_name(page)
        _seed_old_generation(page)

        page.evaluate(
            """async (probe) => {
                await navigator.serviceWorker.register('/sw.js?' + probe, { scope: '/' });
            }""",
            probe,
        )
        # The worker of the page that captured the form takes over on the next navigation; its
        # activation removes every older generation.
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        assert wait_until(page, lambda: _old_generation_gone(page), timeout_ms=20000), "old generation not removed"
        page.wait_for_load_state("domcontentloaded")
        _assert_current_generation(page, current_cache, base_url)

        # The new shell loads the minified modules without errors; the entry is delivered exactly once.
        errors = track_console_errors(page)
        min_js_status: dict[str, int] = {}
        page.on(
            "response",
            lambda r: min_js_status.__setitem__(r.url, r.status) if r.url.split("?")[0].endswith(".min.js") else None,
        )
        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        page.wait_for_function("() => window.offlineQueue && window.offlineStore && window.syncOrchestrator")
        page.evaluate("async () => { await window.crypto_session.ready(); }")
        sync = _dispatch_online_and_await_sync(page)

        assert not sync.get("error"), sync
        assert not sync["timedOut"], sync
        assert sync["queue"] == [], f"queue not empty after the update: {sync!r}"
        assert _workitem_count(e2e_env, title) == 1
        assert min_js_status, "no *.min.js response observed on the reloaded page"
        assert all(status < 400 for status in min_js_status.values()), min_js_status
        assert errors == [], f"console errors after the update: {errors}"
    finally:
        if context is not None:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            with suppress(Exception):
                context.close()


def _seed_pending_work(page, e2e_env, client_pk, title, stale_pk):
    """The last two releases used Dexie v5. Seed their older row formats before takeover."""
    kind = django_shell(
        e2e_env,
        "from core.models import DocumentType; "
        "print(DocumentType.objects.get(facility__name='Hauptstelle', slug='kontakt').pk)",
    )[-1]
    wall = (datetime.now(ZoneInfo("Europe/Berlin")).date() - timedelta(days=1)).isoformat() + "T12:15"
    event_pk, key = str(uuid.uuid4()), str(uuid.uuid4())
    page.locator("input[name=title]").fill(title)
    # Use the saved request layout from v0.99.13, not the current enqueue function.
    # The pending contact predates the fold field. The obsolete bundle is still within its TTL.
    page.locator("form:has(input[name=title])").evaluate(
        """async (form, {clientPk, stalePk, eventPk, key, kind, wall}) => {
            const store = window.offlineStore;
            await window.crypto_session.ready();
            const now = Date.now();
            await store.putEncrypted('queue', {
                url: form.action, createdAt: now, attempts: 0, retryAfter: 0, lastError: '',
                idempotencyKey: crypto.randomUUID(),
                data: {method: 'POST', body: new URLSearchParams(new FormData(form)).toString(),
                       headers: {'content-type': 'application/x-www-form-urlencoded'}}
            });
            await store.saveOfflineEdit({
                pk: eventPk, clientPk, localStatus: 'new', occurredAt: wall,
                data: {formData: {dauer: '4', notiz: 'Vor dem Update'}, documentTypePk: kind,
                       documentTypeName: 'Kontakt', casePk: '', occurredAt: wall, idempotencyKey: key,
                       createdAt: new Date(now).toISOString(), lastEditedAt: now}
            });
            await store.saveClientBundle({
                client: {pk: stalePk, pseudonym: 'Veraltetes Paket'}, schema_version: 3,
                ttl: 3600, expires_at: new Date(now + 3600000).toISOString()
            });
        }""",
        {"clientPk": client_pk, "stalePk": stale_pk, "eventPk": event_pk, "key": key, "kind": kind, "wall": wall},
    )
    assert (
        page.evaluate("async pk => (await offlineStore.getDecrypted('clients', pk)).data.schemaVersion", stale_pk) == 3
    )
    return event_pk, key


def test_update_with_legacy_indexeddb_keeps_old_entries_editable_and_sends_once(browser, base_url, e2e_env):
    title = f"Update {uuid.uuid4().hex[:8]}"
    stale_pk = str(uuid.uuid4())
    # A replay records immutable history. Use the same isolated client as the other
    # sync tests and let the next test database setup reset it.
    client_pk = _seed_client(e2e_env)
    with parity_context(browser, base_url, e2e_env, width=390) as page:
        current_cache = _current_cache_name(page)
        page.goto(f"{base_url}/workitems/new/", wait_until="domcontentloaded")
        take_person_offline(page, client_pk)
        pseudonym = page.evaluate("async pk => (await offlineStore.getOfflineClient(pk)).client.pseudonym", client_pk)
        go_offline(page)
        event_pk, key = _seed_pending_work(page, e2e_env, client_pk, title, stale_pk)
        _seed_old_generation(page)
        assert OLD_CACHE in page.evaluate("caches.keys()")
        assert (_raw_queue_count(page), _raw_new_record_count(page)) == (1, 1)
        page.goto(f"{base_url}/manifest.json", wait_until="domcontentloaded")
        page.context.set_offline(False)
        _activate_update(page, manifest=True)
        assert wait_until(page, lambda: _old_generation_gone(page), timeout_ms=20000)
        _assert_current_generation(page, current_cache, base_url)
        assert page.evaluate(
            "async name => !!(await (await caches.open(name)).match('/offline/client-shell/'))", current_cache
        )
        assert (_raw_queue_count(page), _raw_new_record_count(page)) == (1, 1)
        assert _workitem_count(e2e_env, title) == 0
        assert _server_client_event_notes(e2e_env, client_pk) == []

        go_cold_offline(page, base_url, f"/clients/{stale_pk}/")
        warning = page.get_by_test_id("offline-not-available")
        expect(warning.get_by_text("nicht für die Offline-Nutzung vorbereitet")).to_be_visible()
        expect(warning.get_by_role("link", name="Online öffnen")).to_be_visible()
        assert not page.evaluate("async pk => !!(await offlineStore.db.clients.get(pk))", stale_pk)
        record_evidence(page, "obsolete-bundle", {"schema": 3, "discarded": True})

        page.goto(f"{base_url}/clients/{client_pk}/", wait_until="domcontentloaded")
        expect_offline_shell(page)
        expect(page.get_by_test_id("offline-pseudonym")).to_have_text(pseudonym)
        expect(page.get_by_test_id(f"offline-edit-btn-{event_pk}")).to_be_visible()
        before = page.evaluate("pk => offlineStore.getOfflineEvent(pk)", event_pk)
        assert before["data"]["formData"]["notiz"] == "Vor dem Update"
        _edit_notiz_offline(page, event_pk, "Nach dem Update")
        edited = page.evaluate("pk => offlineStore.getOfflineEvent(pk)", event_pk)
        assert edited["data"]["formData"]["notiz"] == "Nach dem Update"
        assert edited["localStatus"] == "new"
        assert edited["data"]["idempotencyKey"] == key
        record_evidence(page, "edited-after-update", {"pending": _raw_new_record_count(page)})

        for attempt in range(2):
            if attempt:
                go_offline(page)
            page.context.set_offline(False)
            result = _dispatch_online_and_await_sync(page)
            assert not result.get("error") and not result["timedOut"], result
            assert result["queue"] == []
            assert (_raw_queue_count(page), _raw_new_record_count(page)) == (0, 0)
            assert _workitem_count(e2e_env, title) == 1
            assert _server_client_event_notes(e2e_env, client_pk) == ["Nach dem Update"]


def _activate_update(page, *, manifest=False):
    probe = f"e2e-update-{uuid.uuid4().hex[:8]}"
    registration = page.evaluate_handle(
        "probe => navigator.serviceWorker.register('/sw.js?' + probe, {scope: '/'})", probe
    )
    if manifest:
        # The manifest has no app scripts to request activation or prematurely replay work.
        assert wait_until(page, lambda: registration.evaluate("reg => !!reg.waiting"))
        registration.evaluate("reg => reg.waiting.postMessage({type: 'SKIP_WAITING'})")
    page.wait_for_function("probe => navigator.serviceWorker.controller?.scriptURL.endsWith('?' + probe)", arg=probe)


def test_update_during_offline_capture_does_not_reload(browser, base_url, e2e_env):
    with parity_context(browser, base_url, e2e_env, width=390) as page:
        go_cold_offline(page, base_url, "/events/new/")
        form = page.get_by_test_id("offline-event-create-form")
        kind = form.get_by_test_id("offline-event-create-doctype")
        selected = kind.select_option(label="Kontakt")
        duration = form.get_by_test_id("offline-create-input-dauer")
        duration.fill("17")
        expect(duration).to_be_focused()
        page.evaluate("() => { window.__preUpdateMarker = true; }")
        record_evidence(page, "capture-before-update", {"minutes": duration.input_value()})

        page.context.set_offline(False)
        expect(page.locator("#sw-update-toast")).to_have_count(0)
        _activate_update(page)
        expect(page.locator("#sw-update-toast").get_by_text("Neu laden")).to_be_visible()
        assert page.evaluate("() => window.__preUpdateMarker") is True
        expect_offline_shell(page)
        expect(kind).to_have_value(selected[0])
        expect(duration).to_have_value("17")
        expect(duration).to_be_focused()
        record_evidence(page, "capture-after-update", {"minutes": duration.input_value()})
