"""E2E: Offline-Tab-Shells an /workitems/ (Aufgaben) und /timeline/ (Zeitstrom-Chronik).

Refs #1545 (#1499). Deckt die Kern-Journeys ab: offline
rendert der Service Worker die kanonischen Tab-URLs IN-PLACE aus precachten,
pk-losen Shells (``OfflineWorkItemListShellView`` / ``OfflineZeitstromShellView``,
W3-C/W3-D) — kein Bounce mehr auf die ``/offline/``-Home. Die Renderer
(``offline-workitem-list.js`` / ``offline-zeitstrom.js``) lesen die aggregierten
lokalen Daten aus der verschluesselten IndexedDB (``listOfflineWorkItemsAggregated``
/ ``listOfflineEventsAggregated``, W3-A/W3-B) — cross-client PLUS personlose
(anonyme/standalone) Eintraege.

Online führt die Wurzel-URL zur rollenspezifischen Startseite. Der Zeitstrom
ist an seiner eigenen Adresse erreichbar.

Test-Technik wie die Offline-V2-Listen-Journey (s. dortiger Docstring + Memory
„Playwright-SW-Offline-Luecke"): Precache-Beweis ueber den Cache-INHALT (nicht
``set_offline``), kalt geschalteter Runtime-Cache (CDP), scoped data-pk-Selektoren.
Helfer sind — etablierte Konvention dieser Suite — dateilokal aus
``test_offline_client_list_journey.py`` KOPIERT.

WICHTIG: E2E seriell ausfuehren (RAM-Limit der Container) — nicht parallelisieren.
"""

from __future__ import annotations

from contextlib import suppress

import pytest
from playwright.sync_api import expect

from ._helpers import do_real_login as _do_real_login
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker
from .test_offline_create_shell_journeys import _cache_client_bundle, _shell

pytestmark = pytest.mark.e2e


# Feste UUIDs (8-4-4-4-12, lowercase hex).
ANTON_PK = "aaaaaaaa-0000-4000-8000-000000000001"
WI_BUNDLE_PK = "d1d1d1d1-0000-4000-8000-000000000001"
WI_ANON_PK = "d2d2d2d2-0000-4000-8000-000000000002"
EV_BUNDLE_PK = "e1e1e1e1-0000-4000-8000-000000000001"
EV_ANON_PK = "e2e2e2e2-0000-4000-8000-000000000002"


# ---------------------------------------------------------------------------
# Browser-Helfer (kopiert aus test_offline_client_list_journey.py — dateilokal).


def _isolate_http_cache(page):
    """Kaltstart-Isolation (CDP): HTTP-/Renderer-Cache leeren + deaktivieren, damit
    die offline gerenderte Shell zwingend aus dem SW-Precache (CacheStorage) statt
    aus dem Runtime-Cache kommt. CacheStorage + IndexedDB bleiben unberuehrt."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.clearBrowserCache")
    cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})


def _precached_paths(page):
    """Pfade im SW-Install-Precache — beweist adversarial, dass ein Asset
    PRE-cached ist (nicht bloss zur Laufzeit per SWR nachgezogen)."""
    return page.evaluate(
        """async () => {
            await navigator.serviceWorker.ready;
            const keys = await caches.keys();
            const swCacheName = keys.find((k) => k.startsWith('anlaufstelle-'));
            if (!swCacheName) return [];
            const cache = await caches.open(swCacheName);
            const requests = await cache.keys();
            return requests.map((r) => new URL(r.url).pathname);
        }"""
    )


# ---------------------------------------------------------------------------
# Seed-Helfer.


def _seed_workitems(page):
    """Ein Person-Bundle (Anton) mit einem Bundle-WorkItem PLUS ein personloses
    (standalone/anonymes) Offline-WorkItem in die IndexedDB legen."""
    return page.evaluate(
        """async (pks) => {
            if (window.crypto_session.ready) await window.crypto_session.ready();
            const s = window.offlineStore;
            const now = new Date();
            const future = new Date(now.getTime() + 3600e3).toISOString();
            await s.saveClientBundle({
                schema_version: s.BUNDLE_SCHEMA_VERSION,
                generated_at: now.toISOString(), ttl: 3600, expires_at: future,
                client: { pk: pks.anton, pseudonym: 'Anton-01', is_active: true },
                workitems: [{
                    pk: pks.wiBundle, title: 'Rueckruf vereinbaren',
                    status: 'open', priority: 'normal', item_type: 'task',
                    due_date: '', can_edit: true,
                }],
            });
            // Personloses (anonymes) Offline-WorkItem (clientPk === "").
            await s.saveOfflineEdit({
                pk: pks.wiAnon, clientPk: '', occurredAt: '', localStatus: 'new',
                data: { kind: 'workitem', expectedUpdatedAt: '',
                        formData: { title: 'Anonyme Aufgabe', priority: 'normal', item_type: 'task' } },
            });
        }""",
        {"anton": ANTON_PK, "wiBundle": WI_BUNDLE_PK, "wiAnon": WI_ANON_PK},
    )


def _seed_events(page):
    """Ein Person-Bundle (Anton) mit einem clean Bundle-Event PLUS ein personloser
    (anonymer) Offline-Event in die IndexedDB legen."""
    return page.evaluate(
        """async (pks) => {
            if (window.crypto_session.ready) await window.crypto_session.ready();
            const s = window.offlineStore;
            const now = new Date();
            const future = new Date(now.getTime() + 3600e3).toISOString();
            await s.saveClientBundle({
                schema_version: s.BUNDLE_SCHEMA_VERSION,
                generated_at: now.toISOString(), ttl: 3600, expires_at: future,
                client: { pk: pks.anton, pseudonym: 'Anton-01', is_active: true },
                events: [{
                    pk: pks.evBundle, occurred_at: '2026-03-01T10:00:00Z',
                    document_type_name: 'Beratung', data_fields: {},
                }],
            });
            // Personloser (anonymer) neuer Offline-Event (clientPk === ""), spaeter.
            await s.saveOfflineEdit({
                pk: pks.evAnon, clientPk: '', occurredAt: '2026-05-01T10:00:00Z', localStatus: 'new',
                data: { occurredAt: '2026-05-01T10:00:00Z', documentTypeName: 'Kontakt anonym', formData: {} },
            });
        }""",
        {"anton": ANTON_PK, "evBundle": EV_BUNDLE_PK, "evAnon": EV_ANON_PK},
    )


def _go_cold_offline(page, base_url, path):
    """Runtime-Cache kalt schalten -> offline -> kanonische URL ansteuern."""
    _isolate_http_cache(page)
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")
    page.goto(f"{base_url}{path}", wait_until="domcontentloaded")


# ---------------------------------------------------------------------------
# Journeys.


def test_cold_offline_links_return_to_the_owning_screens(browser, base_url):
    context = browser.new_context(locale="de-DE")
    page = context.new_page()
    try:
        _do_real_login(page, base_url)
        _wait_for_active_service_worker(page)
        _go_cold_offline(page, base_url, "/timeline/")

        for path, destination, screen in (
            (f"/clients/{ANTON_PK}/", "/clients/", "offline-client-list"),
            ("/events/new/", "/timeline/", "offline-zeitstrom"),
            ("/workitems/new/", "/workitems/", "offline-workitem-list"),
        ):
            page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
            page.get_by_test_id("back-link").click()
            expect(page).to_have_url(f"{base_url}{destination}")
            expect(page.get_by_test_id(screen)).to_be_visible()
    finally:
        context.close()


def test_cold_offline_workitem_list_renders_bundle_and_standalone(browser, base_url):
    """Kalt-Offline nach /workitems/: die Aufgaben-Shell rendert IN-PLACE (kanonische
    URL, kein /offline/-Bounce) sowohl das personengebundene Bundle-WorkItem (mit
    Pseudonym) als auch das personlose (anonyme) Offline-WorkItem („ohne Person")."""
    context = browser.new_context(locale="de-DE")
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _do_real_login(page, base_url)
        _seed_workitems(page)
        _wait_for_active_service_worker(page)

        # Precache-Beweis ueber den Cache-INHALT (nicht set_offline).
        cached = _precached_paths(page)
        assert "/offline/workitems/" in cached, f"Aufgaben-Shell nicht im Precache: {cached}"
        assert "/static/js/offline-workitem-list.js" in cached, f"Renderer nicht im Precache: {cached}"

        _go_cold_offline(page, base_url, "/workitems/")
        assert page.url.rstrip("/").endswith("/workitems"), f"URL nicht kanonisch: {page.url}"
        assert "/offline/" not in page.url, f"Offline-Bounce statt In-Place: {page.url}"

        page.locator("[data-testid='offline-workitem-list']").wait_for(state="visible", timeout=10000)
        page.get_by_role("table", name="Offen", exact=True).wait_for(state="visible", timeout=10000)
        # Beide Aufgaben als Zeilen: Bundle-WorkItem + anonymes.
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=offline-workitem-row]').length === 2",
            timeout=10000,
        )
        bundle_row = page.locator(f"[data-testid='offline-workitem-row'][data-pk='{WI_BUNDLE_PK}']")
        anon_row = page.locator(f"[data-testid='offline-workitem-row'][data-pk='{WI_ANON_PK}']")
        bundle_row.wait_for(state="visible", timeout=10000)
        anon_row.wait_for(state="visible", timeout=10000)
        # Bundle-WorkItem traegt den Pseudonym-Link; das anonyme „ohne Person".
        bundle_row.locator("[data-testid='offline-workitem-client-link']").wait_for(state="visible", timeout=10000)
        assert anon_row.get_by_text("ohne Person").is_visible(), "Anonymes WorkItem muss 'ohne Person' markiert sein"
    finally:
        with suppress(Exception):
            page.context.set_offline(False)
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()


def test_cold_offline_zeitstrom_renders_chronicle_including_anonymous(browser, base_url):
    """Kalt-Offline nach /timeline/: die Zeitstrom-Shell rendert IN-PLACE die lokale Chronik
    chronologisch (neueste zuerst) — inkl. des personlosen (anonymen) Eintrags,
    der als „Anonym" markiert ist; kein /offline/-Bounce."""
    context = browser.new_context(locale="de-DE")
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _do_real_login(page, base_url)
        _seed_events(page)
        _wait_for_active_service_worker(page)

        cached = _precached_paths(page)
        assert "/offline/timeline/" in cached, f"Zeitstrom-Shell nicht im Precache: {cached}"
        assert "/static/js/offline-zeitstrom.js" in cached, f"Renderer nicht im Precache: {cached}"

        _go_cold_offline(page, base_url, "/timeline/")
        assert page.url == f"{base_url}/timeline/", f"URL nicht kanonisch: {page.url}"
        assert "/offline/" not in page.url, f"Offline-Bounce statt In-Place: {page.url}"

        page.locator("[data-testid='offline-zeitstrom']").wait_for(state="visible", timeout=10000)
        # Beide Eintraege als Chronik-Zeilen (Bundle-Event + anonymer).
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=offline-zeitstrom-row]').length === 2",
            timeout=10000,
        )
        anon_row = page.locator(f"[data-testid='offline-zeitstrom-row'][data-pk='{EV_ANON_PK}']")
        bundle_row = page.locator(f"[data-testid='offline-zeitstrom-row'][data-pk='{EV_BUNDLE_PK}']")
        anon_row.wait_for(state="visible", timeout=10000)
        bundle_row.wait_for(state="visible", timeout=10000)
        assert anon_row.get_by_text("Anonym", exact=True).is_visible(), "Anonymer Event muss 'Anonym' markiert sein"
        # Chronologisch: der Mai-Anonym-Eintrag steht VOR dem Maerz-Bundle-Eintrag.
        rows = page.locator("[data-testid='offline-zeitstrom-row']")
        assert rows.nth(0).get_attribute("data-pk") == EV_ANON_PK, "Neuester Eintrag (Mai) muss zuerst stehen"
    finally:
        with suppress(Exception):
            page.context.set_offline(False)
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()


def test_zeitstrom_date_and_type_match_online_and_cold_offline(browser, base_url, e2e_env):
    day, person_id, type_id, other_type_id, matching_id = _shell(
        e2e_env,
        """
from datetime import datetime, time, timedelta
from uuid import uuid4

from django.utils import timezone

from core.models import Client, DocumentType, Event, User

staff = User.objects.get(username='miriam')
suffix = uuid4().hex[:8]
person = Client.objects.create(facility=staff.facility, contact_stage='identified',
                               pseudonym=f'E2E-Chronik-{suffix}', created_by=staff)
kind = DocumentType.objects.create(facility=staff.facility, name=f'E2E-Chronik-Kontakt-{suffix}')
other_kind = DocumentType.objects.create(facility=staff.facility, name=f'E2E-Chronik-Termin-{suffix}')
day = timezone.localdate() - timedelta(days=1)
start = timezone.make_aware(datetime.combine(day, time.min))

def add_contact(document_type, occurred_at):
    return Event.objects.create(facility=staff.facility, client=person, created_by=staff,
                                document_type=document_type, occurred_at=occurred_at)

matching = add_contact(kind, start + timedelta(minutes=30))
add_contact(kind, start - timedelta(minutes=1))
add_contact(other_kind, start + timedelta(hours=12))
print(day.isoformat(), person.pk, kind.pk, other_kind.pk, matching.pk)
""",
    )[-1].split()

    try:
        # A browser in a different time zone must use the application's date boundary.
        with browser.new_context(locale="de-DE", timezone_id="America/Los_Angeles") as context:
            page = context.new_page()
            _do_real_login(page, base_url)
            _wait_for_active_service_worker(page)
            assert _cache_client_bundle(page, person_id)["ok"]
            path = f"/timeline/?date={day}&time_filter=all&doc_type={type_id}"

            page.goto(f"{base_url}{path}", wait_until="domcontentloaded")
            online_row = page.locator("#feed-list").get_by_test_id("event-card-toggle")
            expect(online_row).to_have_count(1)
            expect(online_row).to_have_attribute("aria-controls", f"event-detail-{matching_id}")

            _go_cold_offline(page, base_url, path)
            offline_row = page.get_by_test_id("offline-zeitstrom-row")
            expect(offline_row).to_have_count(1)
            expect(offline_row).to_have_attribute("data-pk", matching_id)
    finally:
        _shell(
            e2e_env,
            "from core.models import Client, DocumentType, Event;"
            f" Event.objects.filter(client_id={person_id!r}).delete();"
            f" Client.objects.filter(pk={person_id!r}).delete();"
            f" DocumentType.objects.filter(pk__in={[type_id, other_type_id]!r}).delete()",
        )


def test_cold_offline_home_opens_the_local_chronicle(browser, base_url):
    """The installed app starts at / without a connection: the chronicle opens in place (Refs #2991)."""
    context = browser.new_context(locale="de-DE")
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _do_real_login(page, base_url)
        _seed_events(page)
        _wait_for_active_service_worker(page)

        _go_cold_offline(page, base_url, "/")
        assert page.url == f"{base_url}/", f"URL not kept: {page.url}"
        page.locator("[data-testid='offline-zeitstrom']").wait_for(state="visible", timeout=10000)
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=offline-zeitstrom-row]').length === 2",
            timeout=10000,
        )
        assert not page.get_by_test_id("offline-home").count(), "neutral offline page instead of the chronicle"
    finally:
        with suppress(Exception):
            page.context.set_offline(False)
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()


def test_online_root_serves_start_and_time_stream_stays_reachable(browser, base_url):
    context = browser.new_context(locale="de-DE")
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _do_real_login(page, base_url)
        _wait_for_active_service_worker(page)

        page.goto(f"{base_url}/", wait_until="domcontentloaded")
        page.get_by_test_id("operational-dashboard").wait_for(state="visible")
        assert not page.get_by_test_id("zeitstrom-head").count()
        gone = page.goto(f"{base_url}/?time_filter=all", wait_until="domcontentloaded")
        assert gone.status == 404, gone.status
        assert page.url == f"{base_url}/?time_filter=all"
        page.goto(f"{base_url}/timeline/?time_filter=all", wait_until="domcontentloaded")
        page.get_by_test_id("zeitstrom-head").wait_for(state="visible")
        assert not page.get_by_test_id("offline-zeitstrom").count()
    finally:
        with suppress(Exception):
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()
