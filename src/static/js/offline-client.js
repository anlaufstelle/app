/*
 * Offline-Client Helper (Stage 2, Refs #574, #572).
 *
 * Thin orchestration layer on top of offline-store.js:
 *   - takeClientOffline(pk): fetch server bundle, save it encrypted.
 *   - removeClientFromOffline(pk): drop all locally cached records.
 *   - isClientOffline(pk): boolean (for UI badges).
 *   - isClientCopyOutdated(pk): boolean, a stored copy has to be taken again.
 *   - getLocallyCachedClients(): list of {pk, lastSynced} for the banner, or
 *     null when the local store cannot be read.
 *
 * The module never persists plaintext — saveClientBundle handles encryption
 * through the session key. If the browser has no session key (e.g. after a
 * Clear-Site-Data logout), takeClientOffline throws so the UI can tell the
 * user to re-authenticate instead of silently failing.
 */
(function () {
    "use strict";

    function _store() {
        if (!window.offlineStore) {
            throw new Error("OfflineStoreNotLoaded");
        }
        return window.offlineStore;
    }

    // Refs #1408: die gemeinsame CSRF-Logik lebt in csrf-utils.js
    // (window.csrfUtils). Zur CALL-Zeit aufloesen und tolerant bleiben, falls
    // das Util wider Erwarten fehlt (kein Crash) — dann null wie beim leeren Meta.
    function _csrfFromMeta() {
        return window.csrfUtils ? window.csrfUtils.fromMeta() : null;
    }

    // Refs #1828: Endpunkt-Literal zentral in url-patterns.js (ENDPOINTS);
    // base.html laedt url-patterns.js vor diesem Modul.
    function _bundleUrl(clientPk) {
        return window.URL_PATTERNS.ENDPOINTS.clientBundle(clientPk);
    }

    async function _emitCountEvent() {
        try {
            const count = await _store().countOfflineClients();
            window.dispatchEvent(
                new CustomEvent("offline-clients-count", { detail: { count: count } })
            );
        } catch (error) {
            // Refs #2626: not fatal for the caller, but never silent: consumers
            // stop showing an old number until a read succeeds again.
            // eslint-disable-next-line no-console
            console.warn("[offline-client] client count unavailable", error);
            window.dispatchEvent(new CustomEvent("offline-count-unknown", { detail: { source: "clients" } }));
        }
    }

    // Refs #3358: HTTP 404 and 410 say that the person may no longer be on the
    // device. A 404 of a switched off module says nothing about the person.
    async function _dropRefused(store, clientPk, response) {
        if (response.status !== 404 && response.status !== 410) return;
        if (response.headers.get("X-Offline-Module-Disabled") === "clients") return;
        try {
            await store.removeRefusedClient(clientPk);
        } catch (error) {
            // eslint-disable-next-line no-console
            console.warn("[offline-client] refused copy not removed", error);
        }
        await _emitCountEvent();
    }

    async function _fetchAndStore(store, clientPk) {
        // Refs #1828: das Limit lebt nur noch in offline-store.js
        // (window.offlineStore.MAX_OFFLINE_CLIENTS) statt als zweite Kopie hier.
        // Refs #3358: the limit counts available copies and applies to new
        // persons only; a stored copy can be taken again, outdated or not.
        if (
            (await store.countOfflineClients()) >= store.MAX_OFFLINE_CLIENTS &&
            !(await store.isClientOffline(clientPk)) &&
            !(await store.isClientCopyOutdated(clientPk))
        ) {
            const err = new Error(
                "Offline-Cache-Limit erreicht (" + store.MAX_OFFLINE_CLIENTS + " Klientel)."
            );
            err.name = "OfflineLimitError";
            throw err;
        }

        const csrf = _csrfFromMeta();
        const headers = { Accept: "application/json" };
        if (csrf) headers["X-CSRFToken"] = csrf;

        // Refs #3349: marker before the request, see offline-bundles.js. If it
        // cannot be stored (full device), the server is still asked and its
        // refusal is reported; a copy is not stored without a marker.
        let request = null;
        let markerError = null;
        try {
            request = await store.beginClientRequest(clientPk);
        } catch (error) {
            markerError = error;
        }
        try {
            const response = await fetch(_bundleUrl(clientPk), {
                method: "GET",
                credentials: "same-origin",
                headers: headers,
            });
            if (!response.ok) {
                await _dropRefused(store, clientPk, response);
                const err = new Error("BundleFetchFailed:" + response.status);
                err.name = "BundleFetchError";
                err.status = response.status;
                throw err;
            }
            if (markerError) throw markerError;
            const bundle = await response.json();
            // Refs #1410 (a): Content-ETag der Erst-Mitnahme mitspeichern, damit die
            // spaetere periodische Revalidierung bedingt (If-None-Match) fragen und
            // bei unveraendertem Bundle einen 304 (statt vollem Re-Download) bekommen
            // kann.
            const etag = response.headers.get("ETag");
            const saveResult = await store.saveClientBundle(bundle, etag, request);
            return { bundle: bundle, saveResult: saveResult };
        } finally {
            await store.endClientRequest(request);
        }
    }

    async function takeClientOffline(clientPk) {
        if (!window.crypto_session) {
            throw new Error("CryptoSessionNotLoaded");
        }
        await window.crypto_session.awaitReady?.();
        if (!window.crypto_session.hasSessionKey()) {
            const err = new Error("NoSessionKey");
            err.name = "NoSessionKeyError";
            throw err;
        }

        // Refs #1356: Einmalige Anfrage um dauerhaften Speicher (Eviction-
        // Schutz). Ergebnis wird von offlineStore selbst gecacht; eine
        // Verweigerung oder ein Fehler hier darf die Mitnahme NIE blockieren.
        let persisted = null;
        try {
            persisted = await window.offlineStore.ensurePersistentStorage();
        } catch (_e) {
            // Geschluckt — siehe Kommentar oben.
        }

        const store = _store();
        let taken = await _fetchAndStore(store, clientPk);
        // Refs #3349: the answer was discarded because the copy was invalidated
        // after the request started or a newer copy is stored. One new request
        // is authorized anew; if it is discarded as well, the caller shows its
        // usual failure message.
        if (taken.saveResult && taken.saveResult.stored === false) {
            taken = await _fetchAndStore(store, clientPk);
        }
        if (taken.saveResult && taken.saveResult.stored === false) {
            const err = new Error("BundleDiscarded");
            err.name = "BundleDiscardedError";
            throw err;
        }
        const { bundle, saveResult } = taken;
        await _emitCountEvent();
        // Refs #2730: the bundle is saved; do not hold its notice behind the
        // exclusive revocation lock. The sync-orchestrator still checks and reports
        // pending revocations, and replay keeps its own mandatory check.
        window.syncOrchestrator?.requestRevocationCheck?.();
        // Refs #1356: Aufrufer (Badge/Listen-Toggle) haengen bei Verweigerung
        // einen dezenten Hinweis an ihre Erfolgsmeldung. `null` (API fehlt/
        // Fehler) zaehlt NICHT als Verweigerung.
        bundle.persistDenied = persisted === false;
        // Refs #1351/#1385 (M8/Task 4): Re-Take-Rueckmeldung — wie viele
        // ungesyncte Aenderungen dieses (Re-)Takes ueberlebt haben (Aufrufer
        // zeigt ggf. "<N> lokale Aenderungen beibehalten").
        bundle.survivingEdits = (saveResult && saveResult.survivingEdits) || 0;
        return bundle;
    }

    async function removeClientFromOffline(clientPk) {
        await _store().removeOfflineClient(clientPk);
        await _emitCountEvent();
    }

    async function isClientOffline(clientPk) {
        try {
            return await _store().isClientOffline(clientPk);
        } catch (_e) {
            return false;
        }
    }

    // Like isClientOffline: an unreadable store claims nothing.
    async function isClientCopyOutdated(clientPk) {
        try {
            return await _store().isClientCopyOutdated(clientPk);
        } catch (_e) {
            return false;
        }
    }

    async function getOfflineClient(clientPk, includeStatus = false) {
        return _store().getOfflineClient(clientPk, includeStatus);
    }

    // Resolves to the list, or to null when the local store cannot be read.
    // Refs #2626: null means "unknown" and must not be shown as "no persons";
    // the read failure is logged and reported like the client counter.
    async function getLocallyCachedClients() {
        try {
            return await _store().listOfflineClients();
        } catch (error) {
            // eslint-disable-next-line no-console
            console.warn("[offline-client] locally cached clients unavailable", error);
            window.dispatchEvent(new CustomEvent("offline-count-unknown", { detail: { source: "clients" } }));
            return null;
        }
    }

    async function refreshCountBadge() {
        await _emitCountEvent();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", refreshCountBadge);
    } else {
        refreshCountBadge();
    }
    // A finished sync may have renewed or removed copies (Refs #3358).
    window.addEventListener("offline-sync-finished", refreshCountBadge);

    window.offlineClient = {
        takeClientOffline: takeClientOffline,
        removeClientFromOffline: removeClientFromOffline,
        isClientOffline: isClientOffline,
        isClientCopyOutdated: isClientCopyOutdated,
        getOfflineClient: getOfflineClient,
        getLocallyCachedClients: getLocallyCachedClients,
        refreshCountBadge: refreshCountBadge,
    };
})();
