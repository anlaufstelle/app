/*
 * Alpine-Komponenten fuer den Offline-Toggle auf der Klientel-Liste
 * (Refs #618). Auf Alpine.data() registriert fuer den
 * @alpinejs/csp Build (Refs #672).
 */
(function () {
    "use strict";

    const gettext = window.gettext || ((message) => message);

    // Refs #2630: upper bound for waiting on a registration retry. The bundle
    // is already stored when the retry is awaited, so a hanging /sw.js request
    // must not keep the click busy or hold back the message.
    const WORKER_RETRY_WAIT_MS = 4000;

    // Resolves true when the promise settled in time, false on timeout.
    function settledWithin(promise, ms) {
        return new Promise((resolve) => {
            const timer = setTimeout(() => resolve(false), ms);
            const done = () => {
                clearTimeout(timer);
                resolve(true);
            };
            promise.then(done, done);
        });
    }

    function notify(text, type) {
        window.dispatchEvent(
            new CustomEvent("offline-feedback", { detail: { text: text, type: type } })
        );
    }

    document.addEventListener("alpine:init", () => {
        Alpine.data("clientOfflineToast", () => ({
            message: "",
            messageType: "info",
            init() {
                window.addEventListener("offline-feedback", (ev) => {
                    this.message = ev.detail.text;
                    this.messageType = ev.detail.type || "info";
                    setTimeout(() => {
                        this.message = "";
                    }, 6000);
                });
            },
            // CSP-konforme Wrapper
            get isMessageNotError() {
                return this.messageType !== "error";
            },
            get isMessageError() {
                return this.messageType === "error";
            },
            get hasMessage() {
                return this.message !== "";
            },
            get toastClass() {
                return this.messageType === "error"
                    ? "border-red-400 bg-red-50 text-red-800"
                    : "border-green-500 bg-green-50 text-green-900";
            },
        }));

        Alpine.data("clientRowOffline", () => ({
            isOffline: false,
            // Refs #3358: a stored copy that cannot be opened offline any more.
            needsUpdate: false,
            busy: false,
            _pk: "",
            _labelTake: "",
            _labelRemove: "",
            _confirmRemoveText: "",
            _labelKeptEdits: "",
            // Refs #2630: the last feedback claimed offline availability; a
            // later registration failure takes that claim back.
            _claimTimer: null,
            _onWorkerStatus: null,
            init() {
                this._onWorkerStatus = () => {
                    if (this._claimTimer === null) return;
                    if (window.offlineWorker && window.offlineWorker.isUnavailable && window.offlineWorker.isUnavailable()) {
                        clearTimeout(this._claimTimer);
                        this._claimTimer = null;
                        notify(
                            document.body.dataset.i18nOfflineWorkerUnavailable || gettext("Person lokal gespeichert, aber Offline-Seiten sind auf diesem Gerät derzeit nicht verfügbar."),
                            "error"
                        );
                    }
                };
                window.addEventListener("offline-worker-status", this._onWorkerStatus);
                this._pk = this.$el.dataset.pk || "";
                this._labelTake = this.$el.dataset.labelTake || "";
                this._labelRemove = this.$el.dataset.labelRemove || "";
                // Refs #1351/#1385 (M8/Task 4): i18n-Text kommt aus dem Template
                // (data-*-Attribut), kein hartkodiertes deutsches JS-Literal
                // fuer eine neue Meldung.
                this._confirmRemoveText = this.$el.dataset.confirmRemoveText || "";
                this._labelKeptEdits = this.$el.dataset.labelKeptEdits || "";
            },
            // Refs #2630: Alpine calls this when the row is removed (e.g. an HTMX
            // list swap); the window listener must not outlive the row.
            destroy() {
                window.removeEventListener("offline-worker-status", this._onWorkerStatus);
                clearTimeout(this._claimTimer);
                this._claimTimer = null;
            },
            get notOffline() {
                return !this.isOffline;
            },
            get offlineToggleLabel() {
                return this.isOffline ? this._labelRemove : this._labelTake;
            },
            async refresh() {
                if (!window.offlineClient) return;
                try {
                    this.isOffline = await window.offlineClient.isClientOffline(this._pk);
                    this.needsUpdate = !this.isOffline && await window.offlineClient.isClientCopyOutdated(this._pk);
                } catch (_e) {
                    this.isOffline = false;
                    this.needsUpdate = false;
                }
            },
            async toggleOffline() {
                if (this.busy) return;
                // Refs #1325: Ohne sicheren Kontext (HTTPS/localhost) fehlt
                // WebCrypto → kein Offline-Schluessel. Klaren Hinweis zeigen
                // statt still nichts zu tun.
                if (window.crypto_session && !window.crypto_session.isSupported()) {
                    notify(
                        (document.body.dataset.i18nInsecureOffline || "Offline hier nicht verfügbar — keine sichere Verbindung. Offline-Daten benötigen HTTPS (oder localhost)."),
                        "error"
                    );
                    return;
                }
                if (!window.offlineClient) {
                    notify(
                        (document.body.dataset.i18nInactiveOffline || "Die Offline-Funktion ist nicht aktiv. Bitte melden Sie sich erneut an."),
                        "error"
                    );
                    return;
                }
                this.busy = true;
                try {
                    if (this.isOffline) {
                        // Refs #1351/#1385 (M8/Task 4): S1-Invariante — das
                        // Entfernen loescht ungesyncte Events NICHT (nur den
                        // Server-Spiegel), aber der Nutzer soll das VORHER
                        // wissen statt es stillschweigend anzunehmen.
                        if (window.offlineStore && window.offlineStore.countUnsyncedEventsFor) {
                            const n = await window.offlineStore.countUnsyncedEventsFor(this._pk);
                            if (n > 0 && this._confirmRemoveText) {
                                const msg = this._confirmRemoveText.replace("{count}", String(n));
                                if (!window.confirm(msg)) return;
                            }
                        }
                        await window.offlineClient.removeClientFromOffline(this._pk);
                        notify((document.body.dataset.i18nOfflineRemoved || "Aus Offline-Cache entfernt."), "info");
                    } else {
                        // Refs #2630: a failed registration is retried now, in parallel
                        // to the bundle request; its result decides the message.
                        const workerRetry = window.offlineWorker && window.offlineWorker.retry
                            ? window.offlineWorker.retry()
                            : Promise.resolve();
                        const bundle = await window.offlineClient.takeClientOffline(this._pk);
                        const retrySettled = await settledWithin(workerRetry, WORKER_RETRY_WAIT_MS);
                        // Refs #2630: without a registered worker (failed registration)
                        // offline pages cannot be served; do not claim availability.
                        // A retry still running after the wait is not confirmed either.
                        const workerUnavailable = !retrySettled || Boolean(
                            window.offlineWorker && window.offlineWorker.isUnavailable && window.offlineWorker.isUnavailable()
                        );
                        let msg = workerUnavailable
                            ? (document.body.dataset.i18nOfflineWorkerUnavailable || gettext("Person lokal gespeichert, aber Offline-Seiten sind auf diesem Gerät derzeit nicht verfügbar."))
                            : (document.body.dataset.i18nOfflineClientAvailable || gettext("Person ist jetzt offline verfügbar."));
                        if (bundle && bundle.survivingEdits > 0 && this._labelKeptEdits) {
                            // Refs #1351/#1385: Re-Take-Rueckmeldung — ueberlebende
                            // ungesyncte Aenderungen wurden NICHT durch den
                            // frischen Bundle-Spiegel ueberschrieben.
                            msg += " " + this._labelKeptEdits.replace("{count}", String(bundle.survivingEdits));
                        }
                        if (bundle && bundle.persistDenied) {
                            // Refs #1356: dezenter Hinweis, wenn der Browser
                            // keinen dauerhaften Speicher gewaehrt hat (kein
                            // Blocker fuer die Mitnahme selbst).
                            msg +=
                                " " + (document.body.dataset.i18nTakeDenied || "Der Browser gewährt keinen dauerhaften Speicher. Bei Speicherdruck können Offline-Daten verloren gehen.");
                        }
                        notify(msg, workerUnavailable ? "error" : "info");
                        // The claim is only watched for as long as the toast is shown.
                        clearTimeout(this._claimTimer);
                        this._claimTimer = workerUnavailable
                            ? null
                            : setTimeout(() => {
                                this._claimTimer = null;
                            }, 6000);
                    }
                    await this.refresh();
                } catch (e) {
                    if (e && e.name === "NoSessionKeyError") {
                        notify((document.body.dataset.i18nOfflineKeyInactive || gettext("Offline-Schlüssel nicht aktiv — bitte neu anmelden.")), "error");
                    } else if (e && e.name === "OfflineLimitError") {
                        notify((document.body.dataset.i18nTakeLimit || "Offline-Limit von {limit} Personen erreicht.").replace("{limit}", window.offlineStore.MAX_OFFLINE_CLIENTS), "error");
                    } else if (e && e.name === "QuotaExceededError") {
                        // Refs #1414: Speicher voll — sichtbar melden statt
                        // still verschlucken. Der alte Bundle-Stand bleibt
                        // dank atomarem saveClientBundle-Write erhalten.
                        notify(
                            (document.body.dataset.i18nTakeQuota || "Speicher voll — Offline-Mitnahme nicht möglich. Bitte lokalen Speicher freigeben und erneut versuchen."),
                            "error"
                        );
                    } else {
                        notify((document.body.dataset.i18nTakeFailed || "Offline-Mitnahme fehlgeschlagen. Bitte erneut versuchen."), "error");
                    }
                    // eslint-disable-next-line no-console
                    console.error("[client-row-offline]", e);
                } finally {
                    this.busy = false;
                }
            },
        }));

        // Refs #1326: Sammel-Mitnahme — alle aktuell gelisteten Personen offline
        // laden (bis zum MAX_OFFLINE_CLIENTS-Limit). Liest die pks aus den
        // gerenderten Zeilen; bereits offline verfuegbare werden uebersprungen,
        // nicht mehr verwendbare Kopien erneut geholt (Refs #3358).
        Alpine.data("bulkOfflineTake", () => ({
            busy: false,
            _labelRatelimited: "",
            init() {
                // Refs #1351/#1384: i18n-Text fuers 429-Feedback kommt aus
                // dem Template (data-*-Attribut), kein hartcodiertes
                // deutsches JS-Literal fuer eine neue Meldung.
                this._labelRatelimited = this.$el.dataset.labelRatelimited || "";
            },
            async takeAll() {
                if (this.busy) return;
                if (window.crypto_session && !window.crypto_session.isSupported()) {
                    notify(
                        (document.body.dataset.i18nInsecureOffline || "Offline hier nicht verfügbar — keine sichere Verbindung. Offline-Daten benötigen HTTPS (oder localhost)."),
                        "error"
                    );
                    return;
                }
                if (!window.offlineClient) {
                    notify(document.body.dataset.i18nInactiveOffline || "Die Offline-Funktion ist nicht aktiv. Bitte melden Sie sich erneut an.", "error");
                    return;
                }
                this.busy = true;
                try {
                    const pks = [];
                    // Refs #3358: the table with a personal column selection has its own rows.
                    document.querySelectorAll('[data-testid="client-row"], [data-testid="column-row"]').forEach((r) => {
                        if (r.dataset && r.dataset.pk) pks.push(r.dataset.pk);
                    });
                    let taken = 0;
                    let skipped = 0;
                    // Refs #3358: renew outdated copies first. They may be taken
                    // at the limit, and new persons must not use it up before.
                    const outdated = [];
                    const missing = [];
                    for (const pk of pks) {
                        if (await window.offlineClient.isClientOffline(pk)) skipped += 1;
                        else if (await window.offlineClient.isClientCopyOutdated(pk)) outdated.push(pk);
                        else missing.push(pk);
                    }
                    let limited = false;
                    // Refs #1351/#1384: bulkOfflineTake bricht bei 429
                    // (Bundle-Rate-Limit, M3-Handoff) ab, statt die restliche
                    // Liste stumm einzeln durchzuprobieren und das
                    // Ratelimit-Budget weiter zu verbrennen.
                    let ratelimited = false;
                    // Refs #1356: ueber alle mitgenommenen Personen gesammelt —
                    // der Hinweis erscheint hoechstens einmal in der Summary,
                    // nicht pro Person.
                    let persistDenied = false;
                    for (const pk of outdated.concat(missing)) {
                        try {
                            const bundle = await window.offlineClient.takeClientOffline(pk);
                            if (bundle && bundle.persistDenied) persistDenied = true;
                            taken += 1;
                        } catch (e) {
                            if (e && e.name === "OfflineLimitError") {
                                limited = true;
                                break;
                            }
                            if (e && e.name === "NoSessionKeyError") {
                                notify(document.body.dataset.i18nOfflineKeyInactive || "Offline-Schlüssel nicht aktiv — bitte neu anmelden.", "error");
                                return;
                            }
                            if (e && e.name === "QuotaExceededError") {
                                // Refs #1414: Speicher voll — die Sammel-
                                // Mitnahme abbrechen und sichtbar melden;
                                // weitere Takes wuerden ebenfalls scheitern.
                                notify(
                                    (document.body.dataset.i18nTakeQuota || "Speicher voll — Offline-Mitnahme nicht möglich. Bitte lokalen Speicher freigeben und erneut versuchen."),
                                    "error"
                                );
                                return;
                            }
                            if (e && e.name === "BundleFetchError" && e.status === 429) {
                                ratelimited = true;
                                break;
                            }
                            // Sonstige Fehler: diese Person ueberspringen, weiter.
                        }
                    }
                    if (window.offlineClient.refreshCountBadge) {
                        await window.offlineClient.refreshCountBadge();
                    }
                    let msg = (document.body.dataset.i18nTakeCount || "Offline mitgenommen: {count}.").replace("{count}", taken);
                    if (skipped) msg += " " + (document.body.dataset.i18nTakeSkipped || "Bereits offline: {count}.").replace("{count}", skipped);
                    if (limited) {
                        // Refs #1828: das Limit lebt nur noch in offline-store.js —
                        // kein hartes ``|| 20``-Fallback-Duplikat mehr.
                        msg += " " + (document.body.dataset.i18nTakeLimit || "Offline-Limit von {limit} Personen erreicht.").replace("{limit}", window.offlineStore.MAX_OFFLINE_CLIENTS);
                    }
                    if (ratelimited && this._labelRatelimited) {
                        msg += " " + this._labelRatelimited;
                    }
                    if (persistDenied) {
                        msg +=
                            " " + (document.body.dataset.i18nTakeDenied || "Der Browser gewährt keinen dauerhaften Speicher. Bei Speicherdruck können Offline-Daten verloren gehen.");
                    }
                    notify(msg, limited || ratelimited ? "error" : "info");
                } finally {
                    this.busy = false;
                }
            },
        }));
    });
})();
