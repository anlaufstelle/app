"""E2E: Offline-Personenliste an /clients/ — In-Place-Shell, Suche/Filter, Dossier.

Refs #1536 (#1499). Deckt die neue Kern-Journey der Welle ab:
offline rendert der Service Worker die kanonische Personenliste ``/clients/``
IN-PLACE aus der precachten, pk-losen Shell (OfflineClientListShellView) — kein
Bounce mehr auf die ``/offline/``-Home. ``offline-client-list.js`` liest die
offline mitgenommenen Personen aus der verschluesselten
IndexedDB (``listOfflineClientsDetailed``) und rendert die gewohnte
``role=table``-Liste inkl. client-seitiger Suche + Stufe-/Alter-Filter.

Test-Technik (bewusst, s. Suite-Konventionen + Memory „Playwright-SW-Offline-
Luecke"):

* **Precache-Beweis ueber Cache-INHALT, nicht ``set_offline``.** Sobald ein SW
  eine Seite kontrolliert, fuellt der Stale-While-Revalidate-Pfad den Runtime-
  Cache mit jedem angefragten Asset — ``set_offline`` allein wuerde die Shell
  also auch dann liefern, wenn sie NICHT pre-cached waere (falsch-gruen). Der
  Nachweis, dass ``/offline/clients/`` + ``offline-client-list.js`` wirklich im
  Install-Precache liegen (= nach einem CACHE_NAME-Bump v20->v21 sofort offline
  verfuegbar), erfolgt daher ueber die direkte Inspektion des ``caches``-
  Inhalts (``_precached_paths``).
* **Kalt-Runtime-Cache.** ``_isolate_http_cache`` (CDP ``clearBrowserCache`` +
  ``setCacheDisabled``) leert den HTTP-/Renderer-Cache und laesst nur den
  SW-Precache (CacheStorage) + die IndexedDB-Bundles stehen — exakt der Zustand
  eines PWA-Kaltstarts nach dem v21-Bump: die Person-Bundles ueberleben (IDB),
  der Runtime-Cache ist leer, die Shell MUSS aus dem Precache kommen.
* **Scoped, stabile Selektoren.** Klicks laufen ueber ``[data-testid=client-row]
  [data-pk=<uuid>] [data-testid=client-detail-link]`` (scoped per data-pk statt
  ueber ``.first`` — Selector-Stability-Guard).

Helfer sind aus ``test_offline_android_journeys.py`` / ``test_pwa_offline.py``
KOPIERT (etablierte Konvention dieser Suite: dateilokal statt geteilt).

WICHTIG: E2E seriell ausfuehren (RAM-Limit der Container) — nicht
parallelisieren.
"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path

import pytest
from playwright.sync_api import expect

from ._axe import _AXE_RUN, AXE_TAGS, AxeResult, _normalise, assert_within_baseline
from ._helpers import do_real_login as _do_real_login
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# Seed-Spezifikationen: drei Personen mit bekannten Pseudonymen/Stufen/Altern.
# Feste UUIDs (8-4-4-4-12, lowercase hex) — matchen CLIENT_DETAIL_RE fuer den
# In-Place-Detail-Shell beim Dossier-Klick. „Clara" ist serverseitig
# deaktiviert (is_active=False) und fehlt wie in der Online-Liste (#2984).

ANTON_PK = "aaaaaaaa-0000-4000-8000-000000000001"
BERTA_PK = "bbbbbbbb-0000-4000-8000-000000000002"
CLARA_PK = "cccccccc-0000-4000-8000-000000000003"

SEED_CLIENTS = [
    {
        "pk": ANTON_PK,
        "pseudonym": "Anton-01",
        "contact_stage": "identified",
        "contact_stage_display": "Nur Pseudonym",
        "age_cluster": "u18",
        "age_cluster_display": "Unter 18",
        "last_contact": "2026-07-01T09:30:00+00:00",
        "is_active": True,
    },
    {
        "pk": BERTA_PK,
        "pseudonym": "Berta-02",
        "contact_stage": "qualified",
        "contact_stage_display": "Mit Zusatzangaben",
        "age_cluster": "27_plus",
        "age_cluster_display": "27+",
        "last_contact": None,  # kontaktlos -> "–" in der Liste
        "is_active": True,
    },
    {
        "pk": CLARA_PK,
        "pseudonym": "Clara-03",
        "contact_stage": "identified",
        "contact_stage_display": "Nur Pseudonym",
        "age_cluster": "18_26",
        "age_cluster_display": "18–26",
        "last_contact": "2026-06-15T14:00:00+00:00",
        "is_active": False,  # deaktiviert -> nicht in der Liste
    },
]


# ---------------------------------------------------------------------------
# Browser-Helfer (kopiert aus test_offline_android_journeys.py /
# test_pwa_offline.py — dateilokal, s. Modul-Docstring).


def _isolate_http_cache(page):
    """Kaltstart-Isolation (Chromium/CDP): HTTP-Disk-/Renderer-Cache leeren UND
    deaktivieren, damit die offline gerenderte Shell zwingend aus dem
    SW-Precache (CacheStorage) statt aus dem Runtime-Cache der zuvor online
    geladenen Seiten kommt. CacheStorage + IndexedDB sind davon unberuehrt
    (Memory „Playwright-SW-Offline-Luecke"). Chromium-only wie die gesamte
    Offline-Suite (#1418)."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    cdp.send("Network.clearBrowserCache")
    cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})


def _precached_paths(page):
    """Pfade im SW-Install-Precache (``anlaufstelle-``-CacheStorage-Eintrag).

    Direkt nach ``serviceWorker.ready`` inspiziert — beweist adversarial, dass
    ein Asset PRE-cached ist (nicht bloss zur Laufzeit per SWR nachgezogen)."""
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


def _seed_client_bundle(page, spec):
    """Ein Person-Bundle verschluesselt in die IndexedDB legen (wie eine echte
    Offline-Mitnahme, aber deterministisch: bekannte Pseudonyme/Stufen/Alter
    fuer die Filter-Assertions, gezielt ``is_active=False`` fuer die
    Deaktiviert-Markierung). Schema v2 (``BUNDLE_SCHEMA_VERSION``) -> kein
    List-Gate-Purge."""
    return page.evaluate(
        """async (spec) => {
            if (window.crypto_session.ready) await window.crypto_session.ready();
            const s = window.offlineStore;
            const now = new Date();
            const future = new Date(now.getTime() + 3600e3).toISOString();
            await s.saveClientBundle({
                schema_version: s.BUNDLE_SCHEMA_VERSION,
                generated_at: now.toISOString(),
                ttl: 3600,
                expires_at: future,
                client: {
                    pk: spec.pk,
                    pseudonym: spec.pseudonym,
                    contact_stage: spec.contact_stage,
                    contact_stage_display: spec.contact_stage_display,
                    age_cluster: spec.age_cluster,
                    age_cluster_display: spec.age_cluster_display,
                    last_contact: spec.last_contact,
                    is_active: spec.is_active,
                },
            });
        }""",
        spec,
    )


def _seed_all(page):
    for spec in SEED_CLIENTS:
        _seed_client_bundle(page, spec)


def _row(page, pk):
    return page.locator(f"[data-testid='client-row'][data-pk='{pk}']")


def _prepare_cold_offline_list(page, base_url):
    """Login -> Bundles seeden -> SW aktiv -> Precache-Guard -> Runtime-Cache
    kalt -> offline -> /clients/. Gibt die Seite unter offline gerenderter
    In-Place-Listen-Shell zurueck. Precache-Beweis passiert HIER (Cache-Inhalt),
    NICHT ueber die anschliessende Offline-Navigation."""
    _do_real_login(page, base_url)
    _seed_all(page)
    _wait_for_active_service_worker(page)

    # Precache-Beweis ueber den Cache-INHALT (nicht set_offline): die Shell +
    # ihr Renderer muessen im Install-Precache liegen.
    cached = _precached_paths(page)
    assert "/offline/clients/" in cached, f"Listen-Shell nicht im Precache: {cached}"
    assert "/static/js/offline-client-list.js" in cached, f"offline-client-list.js nicht im Precache: {cached}"

    # Runtime-Cache kalt schalten -> die Shell MUSS jetzt aus dem Precache kommen.
    _isolate_http_cache(page)
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")

    # Kanonische Personenliste offline ansteuern — der SW serviert die pk-lose
    # Shell IN-PLACE (kein /offline/-Redirect).
    page.goto(f"{base_url}/clients/", wait_until="domcontentloaded")
    assert page.url.rstrip("/").endswith("/clients"), f"URL nicht kanonisch: {page.url}"
    assert "/offline/" not in page.url, f"Offline-Bounce statt In-Place: {page.url}"
    page.locator("[data-testid='offline-client-list']").wait_for(state="visible", timeout=10000)


def test_cold_offline_client_list_renders_and_leaves_out_deactivated(browser, base_url):
    """Kalt-Offline nach ``/clients/``: die role=table-Shell rendert die
    mitgenommenen aktiven Personen in Standard-Optik; die serverseitig
    deaktivierte Person fehlt wie in der Online-Liste (Refs #2984: dieselben
    Regeln auf dem jeweiligen Bestand); der Detail-Link fuehrt offline
    in-place ins gecachte Dossier."""
    context = browser.new_context(locale="de-DE")
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _prepare_cold_offline_list(page, base_url)

        # Standard-Optik: die gewohnte role=table-Liste (aria-label „Personen").
        page.get_by_role("table", name="Personen").wait_for(state="visible", timeout=10000)
        # Die beiden aktiven mitgenommenen Personen als Zeilen (kein Filter aktiv).
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 2",
            timeout=10000,
        )
        for pk in (ANTON_PK, BERTA_PK):
            _row(page, pk).wait_for(state="visible", timeout=10000)
        expect(page.locator("#client-list-count")).to_have_text("2 Personen")

        # Deaktivierte Person: nicht in der Liste, wie online.
        expect(_row(page, CLARA_PK)).to_have_count(0)

        # Der Detail-Link zeigt auf die KANONISCHE /clients/<pk>/-URL (In-Place-
        # Dossier, kein /offline/-Split) — das ist der Offline-V2-Vertrag der Liste.
        # Das eigentliche Offline-Dossier-Rendering ist Offline-V2-Detail-Shell-
        # Verhalten und wird von test_offline_android_journeys.py::
        # TestColdStartShellAssets adversarial abgesichert; hier bewusst NICHT
        # nachgefahren (Playwrights ``set_offline`` blockt die SW-eigenen fetch()
        # eines Link-Klicks aus der Shell nicht, s. dortige Harness-Notiz).
        href = _row(page, BERTA_PK).locator("[data-testid='client-detail-link']").get_attribute("href")
        assert href == f"/clients/{BERTA_PK}/", f"Detail-Link nicht kanonisch/in-place: {href!r}"
    finally:
        with suppress(Exception):
            page.context.set_offline(False)
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()


def test_cold_offline_client_list_search_and_filters(browser, base_url):
    """Client-seitige Such-Paritaet ueber die gecachten Personen: Pseudonym-
    Substringsuche, Stufe-Filter und Alter-Filter blenden rein lokal (kein
    Netz/HTMX) die passenden Zeilen ein; ohne Treffer erscheint „Keine
    Personen für diese Filter gefunden" (#2984)."""
    context = browser.new_context(locale="de-DE", viewport={"width": 390, "height": 844})
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _prepare_cold_offline_list(page, base_url)
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 2",
            timeout=10000,
        )

        search = page.locator("[data-testid='offline-client-search']")
        search.wait_for(state="visible", timeout=10000)

        # Pseudonym-Substringsuche (case-insensitive) -> nur Anton bleibt.
        search.fill("anton")
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 1",
            timeout=10000,
        )
        _row(page, ANTON_PK).wait_for(state="visible", timeout=10000)

        # Ohne Treffer -> Leerzustand.
        search.fill("zzz-kein-treffer")
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 0",
            timeout=10000,
        )
        expect(page.get_by_text("Keine Personen für diese Filter gefunden")).to_be_visible()

        # Suche leeren -> wieder beide aktiven.
        search.fill("")
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 2",
            timeout=10000,
        )

        # Stufe-Filter (Rohwert, wie online) -> nur die qualifizierte Person.
        page.select_option("[data-testid='offline-client-stage-filter']", value="qualified")
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 1",
            timeout=10000,
        )
        _row(page, BERTA_PK).wait_for(state="visible", timeout=10000)
        page.select_option("[data-testid='offline-client-stage-filter']", value="")
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 2",
            timeout=10000,
        )

        # Alter-Filter (Cluster-Rohwert) -> nur die u18-Person.
        page.select_option("[data-testid='offline-client-age-filter']", value="u18")
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 1",
            timeout=10000,
        )
        _row(page, ANTON_PK).wait_for(state="visible", timeout=10000)
        filters = f"{base_url}/clients/?q=Anton&stage=identified&age=u18&sort=-own%3Abase%3Alast_contact"
        page.goto(filters, wait_until="domcontentloaded")
        expect(search).to_have_value("Anton")
        expect(page.get_by_test_id("client-row")).to_have_count(1)
        expect(page.locator("#client-list-count")).to_have_text("1 Person")
        search.fill("kein lokaler Treffer")
        expect(page.get_by_text("Keine Personen für diese Filter gefunden")).to_be_visible()
        expect(page).to_have_url(filters)
        search.fill("Anton")
        detail_link = _row(page, ANTON_PK).get_by_test_id("client-detail-link")
        expect(detail_link).to_have_attribute("href", f"/clients/{ANTON_PK}/")
        expect(detail_link).to_be_visible()
        detail_link.press("Enter")
        expect(page.get_by_test_id("offline-client-view")).to_be_visible()
        page.go_back(wait_until="domcontentloaded")
        expect(page).to_have_url(filters)
        expect(detail_link).to_be_visible()
        expect(search).to_have_value("Anton")

        detail_link.press("Enter")
        expect(page.get_by_test_id("offline-client-view")).to_be_visible()
        page.get_by_test_id("back-link").press("Enter")
        expect(page).to_have_url(filters)
        expect(detail_link).to_be_visible()

        page.goto(f"{base_url}/clients/?saved={ANTON_PK}&f.example=x", wait_until="domcontentloaded")
        expect(page.get_by_test_id("offline-client-unsupported")).to_be_visible()
        page.get_by_role("button", name="Lokalen Bestand anzeigen").click()
        expect(page.get_by_test_id("client-row")).to_have_count(2)
    finally:
        with suppress(Exception):
            page.context.set_offline(False)
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()


AXE_SOURCE = Path(__file__).resolve().parents[2] / "static" / "js" / "vendor" / "axe.min.js"


def test_cold_offline_client_list_is_accessible_and_touchable_on_a_phone(browser, base_url):
    """The offline list at 390 px reads as a table with rows and keeps 44 px targets.

    The footer links are left out, as on every other page (they stay small by design). axe is
    injected as an init script before going offline (the vendored file is not part of the
    precache, and an init script is not subject to the page's CSP).
    """
    context = browser.new_context(locale="de-DE", viewport={"width": 390, "height": 844})
    context.add_init_script(script=AXE_SOURCE.read_text())
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        _prepare_cold_offline_list(page, base_url)
        page.wait_for_function(
            "() => document.querySelectorAll('[data-testid=client-row]').length === 2 && !!window.axe",
            timeout=10000,
        )
        page.locator("[data-testid='card-remove-offline-btn']").first.wait_for(state="visible", timeout=10000)
        metrics = page.evaluate(
            """() => ({scroll: document.documentElement.scrollWidth, viewport: document.documentElement.clientWidth,
                small: Array.from(document.querySelectorAll(
                    '#main-content a[href], #main-content button:not(:disabled), #main-content select, ' +
                    '#main-content input:not([type=hidden])'))
                    .filter(el => el.checkVisibility() && !el.closest('footer')).map(el => {
                    const r = el.getBoundingClientRect();
                    return {name: (el.getAttribute('aria-label') || el.textContent || el.name || '').trim()
                        .replace(/\\s+/g, ' ').slice(0, 50), testid: el.getAttribute('data-testid'),
                        width: Math.round(r.width), height: Math.round(r.height)};
                }).filter(r => r.width < 44 || r.height < 44)})"""
        )
        violations = page.evaluate(_AXE_RUN, [None, list(AXE_TAGS)])
        result = AxeResult(url=page.url, violations=[_normalise(v) for v in violations])
        assert metrics["scroll"] <= metrics["viewport"], metrics
        assert_within_baseline("offline_clients_390", result, {})
        assert not metrics["small"], f"targets below 44 px: {metrics['small']}"
    finally:
        with suppress(Exception):
            page.context.set_offline(False)
            page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
        context.close()
