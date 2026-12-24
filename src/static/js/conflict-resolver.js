/*
 * Conflict Resolver UI (Stage 3, Refs #575, #572).
 *
 * Provides an Alpine.js component that renders a side-by-side diff between
 * a locally-edited event and the current server state, plus three resolution
 * actions:
 *
 *   1. Keep local    — re-submits the local value with the fresh
 *                      `updated_at` token from the server.
 *   2. Keep server   — drops the local edit and removes the IndexedDB
 *                      record so the offline cache reflects the server.
 *   3. Merge manually — user picks per field which version wins; the
 *                      resulting merged object is sent with the fresh
 *                      token.
 *
 * The component reads/writes IndexedDB via `window.offlineStore` and
 * `window.offlineEdit`; it never talks to the network itself except via
 * `offlineEdit.replayModifiedEvent`.
 */
(function () {
    "use strict";

    const gettext = window.gettext || ((message) => message);

    // Refs #1396: In-Place-Rendern an /offline/conflicts/<pk>/ ohne
    // Django-Kontext — die event-pk aus dem Pfad ziehen (der SW serviert dort
    // offline den pk-losen conflict-shell, dessen data-event-pk leer ist).
    // Muster analog offline-client-view.js::_pkFromPath. Refs #1828: die
    // UUID-Extraktion lebt zentral in url-patterns.js (extractConflictPk,
    // vitest-gepinnt auch fuer nackte pathname-Eingaben) statt als Regex-Kopie.
    function _pkFromPath() {
        var path = (window.location && window.location.pathname) || "";
        var patterns = window.URL_PATTERNS;
        return (patterns && patterns.extractConflictPk(path)) || "";
    }

    function _asList(dataJson) {
        // Turn a flat slug→value dict into an ordered list we can render.
        // Sort for deterministic output across browsers.
        if (!dataJson || typeof dataJson !== "object") return [];
        return Object.keys(dataJson)
            .sort()
            .map((slug) => ({ slug: slug, value: dataJson[slug] }));
    }

    // Refs #1828: gemeinsamer Formatter (offline-form-fields.js) — der
    // Export auf window.conflictResolverUtils.formatValue bleibt als
    // Contract fuer conflict-list.js (_buildNoteText) und Tests bestehen.
    function _formatValue(v, options) {
        return window.offlineFormFields.formatValue(v, options);
    }

    function _diffKeys(localData, serverData) {
        const keys = new Set([
            ...Object.keys(localData || {}),
            ...Object.keys(serverData || {}),
        ]);
        return Array.from(keys).sort();
    }

    // Refs #575: Pro-Feld-Aufloesung eines Konflikts. Fuer jeden diff-Key
    // gewinnt entweder der lokale oder der Server-Wert, gesteuert ueber
    // ``perFieldChoice[key]`` ("local" | "server", Default "local"). Dieselbe
    // reine Funktion deckt alle drei UI-Modi ab: "keep local" (alle Keys
    // "local"), "keep server" (alle "server") und "merge manually" (gemischt).
    // Herausgezogen aus ``keepMerged`` als testbare Export-Oberflaeche
    // (Refs #1479, TST-01) — verhaltensidentisch.
    function _mergeByChoice(diffKeys, perFieldChoice, localData, serverData) {
        const merged = Object.create(null);
        const fieldValue = window.offlineFormFields.getFieldValue;
        for (const key of diffKeys) {
            const choice = fieldValue(perFieldChoice, key) || "local";
            merged[key] = fieldValue(choice === "server" ? serverData : localData, key);
        }
        return merged;
    }

    // The merge view also lists the status of a task and the stored files of a
    // contact. The edit form has no input for either: neither may enter the
    // draft, or the server refuses it as a value without a field (Refs #3352).
    function _draftValues(values, isWorkItem) {
        if (isWorkItem) return window.offlineFormFields.workItemFormData(values);
        const isFileMarker = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
        return Object.fromEntries(Object.entries(values).filter(([, value]) => !isFileMarker(value)));
    }

    /*
     * Alpine.data factory — used as ``x-data="conflictResolver"`` mit
     * ``data-event-pk="<uuid>"`` (CSP-friendly). Refs #672.
     */
    function buildResolver() {
        return {
            loading: true,
            error: "",
            statusMessage: "",
            authPendingKind: null,
            eventPk: "",
            _reasonText: {},
            localData: {},
            serverData: {},
            mergedData: {},
            documentTypeName: "",
            updatedAt: "",
            resolving: false,
            resolved: false,
            diffKeys: [],
            diffRows: [],

            init() {
                const ds = this.$el.dataset;
                this.eventPk = ds.eventPk || _pkFromPath();
                // Why the server refused the entry for good (Refs #3361).
                this._reasonText = {
                    "not-found": ds.reasonNotFound || "",
                    invalid: ds.reasonInvalid || "",
                    "field-unavailable": ds.reasonFieldUnavailable || "",
                    "legal-hold": ds.reasonLegalHold || "",
                    "other-facility": ds.reasonOtherFacility || "",
                };
            },

            // CSP-konforme Wrapper-Methoden
            get hasError() {
                return this.error !== "";
            },
            get isUnresolved() {
                return !this.resolved;
            },
            get hasDiffKeys() {
                return this.diffKeys.length > 0;
            },
            get showError() {
                return !this.loading && this.error !== "";
            },
            get showResolved() {
                return !this.loading && this.error === "" && this.resolved;
            },
            get showForm() {
                return !this.loading && this.error === "" && !this.resolved;
            },

            async load() {
                this.loading = true;
                try {
                    await window.crypto_session?.awaitReady?.();
                    if (!window.offlineStore) {
                        this.error = (document.body.dataset.i18nOfflineStorageUnavailable || gettext("Offline-Speicher nicht verfügbar."));
                        return;
                    }
                    const record = await window.offlineStore.getOfflineEvent(this.eventPk);
                    if (!record) {
                        this.error = (document.body.dataset.i18nConflictAbsent || "Kein lokaler Konflikt-Datensatz gefunden.");
                        return;
                    }
                    if (record.localStatus !== "conflict") {
                        this.error = (document.body.dataset.i18nConflictInactive || "Dieses Ereignis ist nicht im Konfliktstatus.");
                        return;
                    }
                    const envelope = record.data || {};
                    const isWorkItem = envelope.kind === "workitem";
                    this.localData = isWorkItem
                        ? window.offlineFormFields.workItemFormData(envelope.formData || {})
                        : envelope.formData || {};
                    const serverState = envelope.serverState || {};
                    this.serverData = isWorkItem
                        ? { ...window.offlineFormFields.workItemFormData(serverState), status: serverState.status }
                        : serverState.data_json || {};
                    const fieldOptions = { ...(serverState.field_options || {}) };
                    // Refs #3330: both columns name the assignee by the shared list of accounts.
                    if (isWorkItem) {
                        fieldOptions.assigned_to = await window.offlineFormFields.assigneeOptions([
                            this.localData.assigned_to, this.serverData.assigned_to,
                        ]);
                    }
                    const fieldValue = window.offlineFormFields.getFieldValue;
                    this.documentTypeName = serverState.document_type_name || envelope.documentTypeName || "";
                    this.updatedAt = serverState.updated_at || "";
                    this.diffKeys = _diffKeys(this.localData, this.serverData);
                    // Bind fixed row properties: CSP rejects some computed field slugs (Refs #2520).
                    this.diffRows = this.diffKeys.map((key) => {
                        const localValue = fieldValue(this.localData, key);
                        const serverValue = fieldValue(this.serverData, key);
                        const options = fieldValue(fieldOptions, key);
                        const hasDiff = localValue !== serverValue;
                        return {
                            key: key,
                            // Without an own version the server value is kept either way (Refs #3374).
                            choice: hasDiff && localValue !== undefined ? "local" : "server",
                            localFmt: _formatValue(localValue, options),
                            serverFmt: _formatValue(serverValue, options),
                            hasDiff: hasDiff,
                            diffClass: hasDiff ? "bg-yellow-50" : "",
                        };
                    });
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[conflict-resolver] load failed", e);
                    this.error = (document.body.dataset.i18nConflictLoad || "Der Konflikt konnte nicht geladen werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.loading = false;
                }
            },

            formatValue(v) {
                return _formatValue(v);
            },

            async keepLocal() {
                return this._keepChoice(this.localData);
            },

            // Refs #2528: approval and POST must belong to the same exclusive run.
            async _keepChoice(formData) {
                if (this.resolving || this.resolved) return;
                this.resolving = true;
                this.statusMessage = "";
                this.authPendingKind = null;
                try {
                    const resolve = async () => {
                        const record = await window.offlineStore.getOfflineEvent(this.eventPk);
                        if (!record) return { status: "missing" };
                        const data = record.data || {};
                        data.expectedUpdatedAt = this.updatedAt;
                        data.formData = _draftValues(formData, data.kind === "workitem");
                        // The comparison showed these stored values, so emptying one
                        // later is a decision of the person again (Refs #3374).
                        if (data.unknownFields) {
                            data.unknownFields = data.unknownFields.filter(
                                (slug) => window.offlineFormFields.getFieldValue(this.serverData, slug) === undefined
                            );
                        }
                        record.data = data;
                        record.localStatus = "modified";
                        await window.offlineStore.saveOfflineEdit(record);
                        let current;
                        try {
                            const check = await window.offlineStore.applyClientRevocations?.();
                            if (check?.status === "auth-pending") return check;
                            if (check?.status !== "ok" ||
                                await window.offlineStore.isRevocationPending?.() !== false) {
                                return { status: "revocation-pending" };
                            }
                            // The fresh list may have purged the captured record.
                            current = await window.offlineStore.getOfflineEvent(this.eventPk);
                            if (!current) return { status: "missing" };
                        } catch (_e) {
                            return { status: "revocation-pending" };
                        }
                        const replay = await window.offlineEdit.replayModifiedEvent(current);
                        // A metadata failure at the POST gate is not a network failure.
                        if (replay?.status === "network-error" &&
                            await window.offlineStore.isRevocationPending()) {
                            return { status: "revocation-pending" };
                        }
                        return replay;
                    };
                    const result = window.syncOrchestrator?.runExclusive
                        ? await window.syncOrchestrator.runExclusive(resolve)
                        : await resolve();
                    this._markResult(result);
                } finally {
                    this.resolving = false;
                }
            },

            async keepServer() {
                this.resolving = true;
                try {
                    // "Server wins" → discard the local edit entirely.
                    const clientPk = await window.offlineStore.discardOfflineEdit(this.eventPk);
                    if (window.offlineEdit && window.offlineEdit.refreshCounts) {
                        window.offlineEdit.refreshCounts();
                    }
                    this.resolved = true;
                    // Refs #3330: the edit had replaced the server's record in the
                    // person copy; online it is fetched at once, not on a later sync.
                    if (clientPk && navigator.onLine) {
                        try {
                            await window.offlineStore.revalidateCachedClient(clientPk, { storedOnly: true });
                        } catch (_e) {
                            // The next sync fetches it.
                        }
                    }
                } catch (_e) {
                    // Refs #3361: somebody else is signed in now; the entry stays.
                    this.error = document.body.dataset.i18nConflictUnknown || "Unbekannter Fehler beim Replay.";
                } finally {
                    this.resolving = false;
                }
            },

            async keepMerged() {
                const choices = Object.fromEntries(this.diffRows.map((row) => [row.key, row.choice]));
                const merged = _mergeByChoice(this.diffKeys, choices, this.localData, this.serverData);
                return this._keepChoice(merged);
            },

            _markResult(result) {
                if (!result) {
                    this.error = (document.body.dataset.i18nConflictUnknown || "Unbekannter Fehler beim Replay.");
                    return;
                }
                if (result.status === "synced") {
                    this.resolved = true;
                    return;
                }
                if (result.status === "auth-pending") {
                    // The shared notice also carries the password-change warning.
                    this.authPendingKind = result.kind || "login";
                    return;
                }
                if (result.status === "revocation-pending") {
                    this.statusMessage = (document.body.dataset.i18nRevocationPending || "Synchronisation wartet auf Widerrufsprüfung");
                    return;
                }
                if (result.status === "missing") {
                    this.statusMessage = (document.body.dataset.i18nConflictMissing || "Der lokale Datensatz ist nicht mehr verfügbar. Bitte die Konfliktübersicht neu laden.");
                    return;
                }
                if (result.status === "conflict") {
                    // The server changed again in the meantime. Reload the
                    // component state from the refreshed IndexedDB entry.
                    this.error = (document.body.dataset.i18nOfflineConflictChanged || gettext("Der Server wurde erneut geändert. Bitte den Konflikt nochmals prüfen."));
                    this.load();
                    return;
                }
                if (result.status === "offline" || result.status === "network-error") {
                    this.error = (document.body.dataset.i18nConflictNetwork || "Keine Netzwerkverbindung — der Konflikt wurde lokal gespeichert.");
                    return;
                }
                if (result.status === "dead" && this._reasonText[result.deadReason]) {
                    this.error = this._reasonText[result.deadReason];
                    return;
                }
                this.error = (document.body.dataset.i18nConflictReplay || "Synchronisation fehlgeschlagen ({status}).").replace("{status}", result.status || "?");
            },
        };
    }

    // Helpers exposed for tests and tooling:
    window.conflictResolverUtils = {
        diffKeys: _diffKeys,
        formatValue: _formatValue,
        asList: _asList,
        // Refs #1479 (TST-01): reine Merge-Aufloesung fuer den JS-Unit-Runner.
        mergeByChoice: _mergeByChoice,
    };

    document.addEventListener("alpine:init", () => {
        Alpine.data("conflictResolver", buildResolver);
    });
})();
