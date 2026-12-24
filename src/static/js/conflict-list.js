/*
 * Alpine-Komponente fuer die Konflikt-Liste (Refs #618).
 * Auf Alpine.data() registriert fuer den @alpinejs/csp Build (Refs #672).
 *
 * Refs #1351/#1385 (M8/Task 4): Erweitert um zwei zusaetzliche Sichten neben
 * den bestehenden Event-Konflikten:
 *   - "Wartet auf Entscheidung" (localStatus "conflict"): Event-Konflikte
 *     (bestehend, verlinkt weiter zum Feld-Diff-Resolver) + generische
 *     Queue-Konflikte (WorkItem-409 o.ae., kein Diff verfuegbar — nur
 *     Retry/Verwerfen).
 *   - "Nicht übertragbar" (localStatus "dead"): permanent fehlgeschlagene
 *     Event-Replays (deadReason-Text, Retry/Verwerfen/Export) + Queue-Rows
 *     (deadReason-Text, Retry/Verwerfen, Export for forms).
 * An entry with a value whose field is gone (Refs #3352) can also be sent
 * without that value. The button says so, and the page points to the export.
 * An entry from another facility can only be exported or discarded. For one
 * whose facility is unknown the person decides whether to save it here. What
 * nobody can read any more is a line without content (all Refs #3361).
 * Export (ENT-OFFL-16 "lokale Notiz exportieren"): der entschluesselte
 * formData-Inhalt eines dead Events als Blob-Textdatei
 * `offline-notiz-<pk>.txt`. Verwerfen ist die einzige destruktive Aktion und
 * daher als einzige mit `confirm()` bestaetigungspflichtig (S1).
 */
(function () {
    "use strict";

    document.addEventListener("alpine:init", () => {
        Alpine.data("conflictList", () => ({
            loading: true,
            conflictEvents: [],
            deadEvents: [],
            queueConflict: [],
            queueDead: [],
            notices: [],
            feedback: "",
            feedbackType: "info",
            _reasonText: {},
            _confirmDiscardText: "",
            _labelRetried: "",
            _labelDiscarded: "",
            _labelActionFailed: "",
            // Refs #1398 (P3): Fallback-Label fuer WorkItem-Records (der
            // Diskriminator ``kind:"workitem"`` liegt im ``data``-Envelope).
            _labelWorkItem: "",
            // Refs #3361: kind of a waiting request, without its content.
            _labelContact: "",
            _labelTally: "",
            // Refs #3386: the one input of a contact that belongs to a module, not to a field.
            _labelBillable: "",
            _labelExportReport: "",
            _labelEntry: "",
            _labelContactOrTask: "",
            _labelRecorded: "",
            _labelNoticed: "",
            // Refs #1419: uebersetzte Status-Anzeigenamen + Labels fuer die
            // Status-Konflikt-Darstellung (Dein Status vs. Server-Stand).
            _statusText: {},
            _labelYourStatus: "",
            _labelServerStatus: "",
            // Refs #1476 (R10): Bestaetigungs-/Hinweis- + Erfolgstext fuer den
            // Klartext-Export einer Offline-Notiz.
            _confirmExportText: "",
            _labelExported: "",

            init() {
                const ds = this.$el.dataset;
                this._reasonText = {
                    "not-found": ds.reasonNotFound || "",
                    invalid: ds.reasonInvalid || "",
                    "field-unavailable": ds.reasonFieldUnavailable || "",
                    "legal-hold": ds.reasonLegalHold || "",
                    "other-facility": ds.reasonOtherFacility || "",
                    "facility-unknown": ds.reasonFacilityUnknown || "",
                    forbidden: ds.reasonForbidden || "",
                    "unexpected-response": ds.reasonUnexpectedResponse || "",
                };
                this._labelWorkItem = ds.labelWorkitem || "";
                this._labelContact = ds.labelContact || "";
                this._labelTally = ds.labelTally || "";
                this._labelBillable = ds.labelBillable || "";
                this._labelExportReport = ds.labelExportReport || "";
                this._labelEntry = ds.labelEntry || "";
                this._labelContactOrTask = ds.labelContactOrTask || "";
                this._labelRecorded = ds.labelRecorded || "";
                this._labelNoticed = ds.labelNoticed || "";
                this._confirmDiscardText = ds.confirmDiscard || "";
                this._labelRetried = ds.labelRetried || "";
                this._labelDiscarded = ds.labelDiscarded || "";
                this._labelActionFailed = ds.labelActionFailed || "";
                this._statusText = {
                    open: ds.statusOpen || "",
                    in_progress: ds.statusInProgress || "",
                    done: ds.statusDone || "",
                    dismissed: ds.statusDismissed || "",
                };
                this._labelYourStatus = ds.labelYourStatus || "";
                this._labelServerStatus = ds.labelServerStatus || "";
                this._confirmExportText = ds.confirmExport || "";
                this._labelExported = ds.labelExported || "";
                // Refs #1351/#1385: Cross-Tab-Refresh — ein Sync in Tab A
                // (BroadcastChannel liefert dessen eigenen Lauf nicht an sich
                // selbst zurueck) aktualisiert die Liste in Tab B ohne Polling.
                if (window.syncOrchestrator && window.syncOrchestrator.onMessage) {
                    window.syncOrchestrator.onMessage((msg) => {
                        if (msg && msg.type === "sync-finished") this.load();
                    });
                }
            },

            // CSP-konforme Getter (keine Ausdruecke/Methodenaufrufe mit
            // Argumenten in x-show/x-text/x-if erlaubt, Refs #693).
            get hasConflictEvents() {
                return this.conflictEvents.length > 0;
            },
            get hasDeadEvents() {
                return this.deadEvents.length > 0;
            },
            get hasQueueConflict() {
                return this.queueConflict.length > 0;
            },
            get hasQueueDead() {
                return this.queueDead.length > 0;
            },
            get hasPending() {
                return this.hasConflictEvents || this.hasQueueConflict;
            },
            get hasNotices() {
                return this.notices.length > 0;
            },
            get hasDead() {
                return this.hasDeadEvents || this.hasQueueDead || this.hasNotices;
            },
            get showEmpty() {
                return !this.loading && !this.hasPending && !this.hasDead;
            },
            get showList() {
                return !this.loading && (this.hasPending || this.hasDead);
            },
            get hasFeedback() {
                return this.feedback !== "";
            },
            get feedbackIsError() {
                return this.feedbackType === "error";
            },
            get feedbackClass() {
                return this.feedbackType === "error"
                    ? "bg-red-50 text-red-800 border border-red-200"
                    : "bg-green-50 text-green-900 border border-green-200";
            },

            async load() {
                this.loading = true;
                try {
                    await window.crypto_session?.awaitReady?.();
                    if (!window.offlineStore) return;
                    const conflicts = await window.offlineStore.listConflicts();
                    this.conflictEvents = conflicts.map((r) => this._eventItem(r, false));
                    const dead = await window.offlineStore.listDeadEvents();
                    // Refs #3330: the note names the assignee of a task by the shared list of accounts.
                    const assignees = await window.offlineFormFields.assigneeOptions(
                        dead.filter((r) => r.data?.kind === "workitem").map((r) => r.data.formData?.assigned_to),
                    );
                    this.deadEvents = dead.map((r) => this._eventItem(r, true, assignees));
                    const queue = await window.offlineStore.listQueueEntries();
                    this.queueConflict = queue
                        .filter((q) => q.localStatus === "conflict")
                        .map((q) => this._queueItem(q, false));
                    this.queueDead = queue
                        .filter((q) => q.localStatus === "dead")
                        .map((q) => this._queueItem(q, true));
                    // Last: reading the lists above turns what has become
                    // unreadable into notices (Refs #3361).
                    this.notices = ((await window.offlineStore.listNotices?.()) || []).map((n) => this._noticeItem(n));
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[conflict-list]", e);
                } finally {
                    this.loading = false;
                }
            },

            // Refs #3361: a waiting request kept its address and its time. For an
            // entry of the offline views both were part of the lost content; there
            // only the moment the loss was noticed is known.
            _noticeItem(n) {
                const time = window.offlineFormFields.formatTs(n.createdAt || n.noticedAt);
                return {
                    id: n.table + ":" + n.key,
                    table: n.table,
                    key: n.key,
                    label: n.table === "queue" ? this._kindLabel(n.url) : this._labelContactOrTask,
                    timeText: time ? ((n.createdAt ? this._labelRecorded : this._labelNoticed) + " " + time).trim() : "",
                };
            },

            // Refs #3361: what a refusal because of the facility leaves to decide.
            _facilityChoice(reason) {
                const refused = reason === "other-facility" || reason === "facility-unknown";
                return { canSaveHere: reason === "facility-unknown", canRetry: !refused };
            },

            _eventItem(r, isDead, assignees) {
                const data = r.data || {};
                // Refs #1828: gemeinsamer Formatter (offline-form-fields.js);
                // leer/unparsbar -> "".
                const lastEditedAtFmt = window.offlineFormFields.formatTs(data.lastEditedAt);
                // Refs #1398 (P3): WorkItem-Records tragen keinen
                // ``documentTypeName`` (kein DocumentType) — sonst faelschlich als
                // „Ereignis" gelabelt. Der WorkItem-Titel aus dem Envelope ist die
                // aussagekraeftigste Bezeichnung, mit „Aufgabe" als Fallback.
                const isWorkItem = data.kind === "workitem";
                const label = isWorkItem
                    ? (data.formData && data.formData.title) || this._labelWorkItem
                    : data.documentTypeName || "Ereignis";
                const item = {
                    pk: r.pk,
                    documentTypeName: label,
                    lastEditedAtFmt: lastEditedAtFmt,
                    reasonText: "",
                    noteText: "",
                    fieldErrors: [],
                    hasFieldErrors: false,
                    canSendWithoutFields: false,
                    showEditCorrectionHint: false,
                    ...this._facilityChoice(""),
                };
                if (isDead) {
                    item.canSendWithoutFields =
                        (window.offlineStore?.unavailableFieldNames?.(data) || []).length > 0;
                    const reason = item.canSendWithoutFields
                        ? "field-unavailable"
                        : window.offlineStore?.facilityRefusal?.(data) || data.deadReason;
                    Object.assign(item, this._facilityChoice(reason));
                    item.otherFacility = reason === "other-facility";
                    item.reasonText = this._reasonText[reason] || "";
                    item.noteText = this._buildNoteText(data.formData || {}, isWorkItem ? assignees : null);
                    // The reason already says what a refusal because of the facility means.
                    item.fieldErrors = item.canRetry ? this._deadFieldErrors(data.lastError) : [];
                    item.hasFieldErrors = item.fieldErrors.length > 0;
                    // Refs #2720: A rejected edit of an existing event or task cannot
                    // be changed in this list; "Erneut versuchen" resends it
                    // unchanged. The correction route is the person's offline view,
                    // where the edit form replaces the failed entry. Not offered for
                    // events that were never created on the server (re-editing
                    // those would target a missing record), nor for an event whose
                    // stored edit does not carry the server's edit permission (the
                    // person's view would not offer "Bearbeiten" either). Events
                    // and tasks both keep that permission in the stored edit.
                    // Refs #3350: a refused new task of a person can be corrected there,
                    // too, if the refusal names a field.
                    item.showEditCorrectionHint = reason === "invalid" && (data.wasNew === true
                        ? isWorkItem && Boolean(r.clientPk) && item.hasFieldErrors
                        : data.canEdit === true);
                }
                return item;
            },

            // Refs #2187: lastError darf ausschliesslich das vom Replay
            // erzeugte JSON aus Feldnamen und maschinenlesbaren Codes
            // verlassen. Unerwartete Formen bleiben fail-closed unsichtbar,
            // damit weder Eingabewerte noch Server-Freitext erscheinen.
            _deadFieldErrors(lastError) {
                if (typeof lastError !== "string" || !lastError) return [];
                let parsed;
                try {
                    parsed = JSON.parse(lastError);
                } catch (_e) {
                    return [];
                }
                if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") return [];
                const rows = [];
                for (const field of Object.keys(parsed)) {
                    const codes = parsed[field];
                    if (!/^[A-Za-z0-9_][A-Za-z0-9_-]*$/.test(field) || !Array.isArray(codes) || !codes.length) {
                        continue;
                    }
                    if (codes.some((code) => typeof code !== "string" || !/^[A-Za-z_][A-Za-z0-9_-]*$/.test(code))) {
                        continue;
                    }
                    const unavailable = codes.every((code) => code === "field_unavailable");
                    const row = this._unavailableField(field);
                    rows.push(unavailable ? row : { key: field, text: row.text + " (" + codes.join(", ") + ")" });
                }
                return rows;
            },

            // Refs #3352: the reason already says what happened, so the name is
            // enough. Task forms send a detail field that shares its key with a
            // task column as "detail_<key>", and a value whose field changed its
            // type as "<key>__previous" (Refs #3350).
            _unavailableField(name) {
                if (name === "_is_billable") return { key: name, text: this._labelBillable || name };
                return { key: name, text: name.replace(/^detail_/, "").replace(/__previous\d*$/, "") };
            },

            // Refs #3361: names what the person wrote. The address of the request
            // says nothing to them, and the content stays encrypted.
            _kindLabel(url) {
                const patterns = window.URL_PATTERNS;
                const is = (...names) => names.some((name) => patterns?.matchesPath?.(patterns[name], url || ""));
                if (is("WORKITEM_NEW", "WORKITEM_EDIT", "WORKITEM_STATUS")) return this._labelWorkItem;
                if (is("EVENT_NEW", "EVENT_EDIT")) return this._labelContact;
                if (is("TALLY_INCREMENT")) return this._labelTally;
                if (is("OFFLINE_AUDIT_NOTE_EXPORT")) return this._labelExportReport;
                return this._labelEntry;
            },

            _queueItem(q, isDead) {
                const item = {
                    id: q.id,
                    label: this._kindLabel(q.url),
                    createdAtFmt: window.offlineFormFields.formatTs(q.createdAt),
                    reasonText: "",
                    // Refs #1419/#1390/#1465: CSP-Alpine erlaubt in
                    // x-if/x-show/x-text nur einfache Property-Pfade — alle
                    // Darstellungswerte hier vorberechnen. `canReapply` schaltet
                    // "Erneut anwenden" fuer JEDE 409-Row mit server_state frei
                    // (Status wie Edit); `isStatusConflict`/`serverSummaryText`
                    // steuern nur die jeweilige Detail-Zeile.
                    canReapply: false,
                    isStatusConflict: false,
                    missingToken: false,
                    yourStatusText: "",
                    serverStatusText: "",
                    serverSummaryText: "",
                    serverUpdatedAtFmt: "",
                    fieldErrors: [],
                    canSendWithoutFields: false,
                    canExport: false,
                    ...this._facilityChoice(""),
                };
                if (isDead) {
                    item.reasonText = this._reasonText[q.deadReason] || "";
                    item.fieldErrors = (q.unavailableFields || []).map((name) => this._unavailableField(name));
                    item.canSendWithoutFields = q.deadReason === "field-unavailable";
                    item.canExport = q.isForm === true;
                    item.otherFacility = q.deadReason === "other-facility";
                    Object.assign(item, this._facilityChoice(q.deadReason));
                }
                const ci = q.conflictInfo;
                if (!isDead && ci && ci.serverState && ci.serverState.updated_at) {
                    item.canReapply = true;
                    item.missingToken = ci.conflictError === "missing-token";
                    item.label = ci.serverState.title || this._labelWorkItem;
                    item.serverUpdatedAtFmt = window.offlineFormFields.formatTs(ci.serverState.updated_at);
                    if (ci.isStatus) {
                        item.isStatusConflict = true;
                        item.yourStatusText =
                            this._labelYourStatus +
                            " " +
                            (this._statusText[ci.intendedStatus] || ci.intendedStatus || "");
                        item.serverStatusText =
                            this._labelServerStatus +
                            " " +
                            (this._statusText[ci.serverState.status] || ci.serverState.status || "");
                    } else {
                        // Refs #1390: Edit-Konflikt (WORKITEM_EDIT via generische
                        // Queue) — Server-Stand als Kurzfassung (Titel + Status).
                        const st = this._statusText[ci.serverState.status] || ci.serverState.status || "";
                        item.serverSummaryText =
                            this._labelServerStatus +
                            " " +
                            (ci.serverState.title || "") +
                            (st ? " (" + st + ")" : "");
                    }
                }
                return item;
            },

            // Refs ENT-OFFL-16: entschluesselter formData-Inhalt als lesbarer
            // "Feld: Wert"-Text — teilt sich `formatValue`/`asList` mit dem
            // bestehenden Konflikt-Resolver (window.conflictResolverUtils,
            // conflict-resolver.js), damit Datei-Marker/Objekte identisch
            // dargestellt werden.
            // Refs #3330: `assignees` labels the assignee of a task (offlineFormFields.assigneeOptions).
            _buildNoteText(formData, assignees) {
                const utils = window.conflictResolverUtils;
                const list =
                    utils && utils.asList
                        ? utils.asList(formData)
                        : Object.keys(formData || {})
                              .sort()
                              .map((slug) => ({ slug: slug, value: formData[slug] }));
                const fmt = (utils && utils.formatValue) || ((v) => (v == null ? "" : String(v)));
                // The recorded field types are for the transfer only (Refs #3350).
                return list
                    .filter((pair) => pair.slug !== "_field_types")
                    .map((pair) => pair.slug + ": " + fmt(pair.value, pair.slug === "assigned_to" && assignees ? assignees : undefined))
                    .join("\n");
            },

            // Refs #1828: gemeinsames Skelett der fuenf Listen-Aktionen —
            // Aktion ausfuehren, Liste neu laden, Banner-Zaehler auffrischen,
            // Erfolg/Fehler in der Feedback-Zeile melden. ``confirm`` gilt
            // NUR fuer das Verwerfen: es ist die einzige destruktive Aktion
            // und deshalb als einzige bestaetigungspflichtig (S1-Regel im
            // Dateikopf).
            async _act(op, label, opts) {
                if (opts && opts.confirm && !window.confirm(this._confirmDiscardText)) return;
                try {
                    await op();
                    await this.load();
                    this._refreshCounts();
                    this._setFeedback(label, "info");
                } catch (_e) {
                    this._setFeedback(this._labelActionFailed, "error");
                }
            },

            async retryDeadEvent(pk) {
                await this._act(() => window.offlineStore.retryDeadEvent(pk), this._labelRetried);
            },

            // Refs #3352: send a refused entry without the values that have no
            // field any more, and start the sync like "Erneut anwenden".
            async sendDeadEventWithoutFields(pk) {
                await this._act(async () => {
                    await window.offlineStore.retryDeadEvent(pk, { withoutUnavailableFields: true });
                    await this._startSync(window.offlineEdit?.replayAllModifiedEvents);
                }, this._labelRetried);
            },

            async sendQueueEntryWithoutFields(id) {
                await this._act(async () => {
                    await window.offlineStore.retryQueueEntryWithoutUnavailableFields(id);
                    await this._startSync(window.offlineQueue?.replayQueue);
                }, this._labelRetried);
            },

            // Refs #3361: the person decides that a task whose facility is not
            // known belongs here. "Here" is the facility this page belongs to;
            // without knowing it, nothing is released.
            async _facilityHere() {
                const store = window.offlineStore;
                let pk = await store.pageFacilityId();
                if (!pk) {
                    await store.revalidateCachedFacility();
                    pk = await store.pageFacilityId();
                }
                if (!pk) throw new Error("FacilityUnknown");
                return pk;
            },

            async saveDeadEventHere(pk) {
                await this._act(async () => {
                    await window.offlineStore.retryDeadEvent(pk, { facilityPk: await this._facilityHere() });
                    await this._startSync(window.offlineEdit?.replayAllModifiedEvents);
                }, this._labelRetried);
            },

            async saveQueueEntryHere(id) {
                await this._act(async () => {
                    await window.offlineStore.saveQueueEntryInFacility(id, await this._facilityHere());
                    await this._startSync(window.offlineQueue?.replayQueue);
                }, this._labelRetried);
            },

            // Pages without syncOrchestrator (base.html) replay directly.
            async _startSync(replay) {
                if (window.syncOrchestrator && window.syncOrchestrator.requestSync) {
                    window.syncOrchestrator.requestSync();
                } else if (replay) {
                    await replay();
                }
            },

            async discardDeadEvent(pk) {
                await this._act(async () => {
                    const clientPk = await window.offlineStore.discardDeadEvent(pk);
                    // Not awaited: the list does not show the record.
                    this._reloadPerson(clientPk);
                }, this._labelDiscarded, {
                    confirm: true,
                });
            },

            // Refs #3330: the discarded edit had replaced the server's record of
            // the entry. Online the person is fetched at once; other unsent
            // entries stay. A failed fetch is repeated by the next sync.
            async _reloadPerson(clientPk) {
                if (!clientPk || !navigator.onLine) return;
                try {
                    await window.offlineStore.revalidateCachedClient(clientPk, { storedOnly: true });
                } catch (_e) {
                    // The copy stays as it is.
                }
            },

            async discardNotice(item) {
                await this._act(() => window.offlineStore.discardNotice(item.table, item.key), this._labelDiscarded, {
                    confirm: true,
                });
            },

            async retryQueueEntry(id) {
                await this._act(() => window.offlineStore.retryQueueEntry(id), this._labelRetried);
            },

            // Refs #1419: Aufloesung eines Status-Konflikts — Token auf den
            // im Dialog gezeigten Server-Stand setzen, Row reaktivieren und
            // den Sync sofort anstossen (statt auf das naechste
            // online-Event zu warten). Faellt auf den direkten replayQueue
            // zurueck, wenn der Sync-Orchestrator (base.html) nicht geladen ist.
            async reapplyQueueEntry(id) {
                await this._act(async () => {
                    await window.offlineStore.reapplyQueueEntryWithServerVersion(id);
                    await this._startSync(window.offlineQueue?.replayQueue);
                }, this._labelRetried);
            },

            async discardQueueEntry(id) {
                await this._act(() => window.offlineStore.discardQueueEntry(id), this._labelDiscarded, {
                    confirm: true,
                });
            },

            // Refs ENT-OFFL-16 / #1476 (R10): Blob-Download, keine
            // Netzwerkanfrage — der Text stammt bereits entschluesselt aus
            // `item.noteText` (in load() vorbereitet). Da hier entschluesselte
            // Art.-9-PII als Klartext-Datei die App verlaesst, ist der Export
            // eine BEWUSSTE Aktion: erst ein expliziter Hinweis/Bestaetigung,
            // dann eine Audit-Meldung (online direkt, offline ueber die
            // Replay-Queue), dann der Download.
            async exportNote(item) {
                if (!window.confirm(this._confirmExportText)) return;
                try {
                    // Refs #3361: the list of a tab that stayed open still holds
                    // the text after another account has signed in.
                    await window.offlineStore?.assertOwnRow("events", item.pk);
                } catch (_e) {
                    this._setFeedback(this._labelActionFailed, "error");
                    return;
                }
                // Refs #3361: the report is recorded in the facility of this page. It
                // must not name a record of another one.
                this._downloadNote(item.otherFacility ? "" : item.pk, item.pk, item.noteText);
            },

            // Refs #3352: the same deliberate, logged export for a refused form.
            // Its content is decrypted only after the confirmation.
            async exportQueueEntry(id) {
                if (!window.confirm(this._confirmExportText)) return;
                try {
                    const { url, formData } = await window.offlineStore.getQueuedForm(id);
                    // A creation has no record on the server yet.
                    const pk = new URL(url, window.location.origin).pathname.match(/\/([0-9a-f-]{36})\//i)?.[1] || "";
                    const otherFacility = this.queueDead.some((item) => item.id === id && item.otherFacility);
                    const assignees = await window.offlineFormFields.assigneeOptions([formData.assigned_to]);
                    this._downloadNote(otherFacility ? "" : pk, pk || "entwurf-" + id, this._buildNoteText(formData, assignees));
                } catch (_e) {
                    this._setFeedback(this._labelActionFailed, "error");
                }
            },

            _downloadNote(pk, fileKey, text) {
                this._auditNoteExport(pk);
                try {
                    const blob = new Blob([text || ""], { type: "text/plain" });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement("a");
                    a.href = url;
                    a.download = "offline-notiz-" + fileKey + ".txt";
                    document.body.appendChild(a);
                    a.click();
                    a.remove();
                    URL.revokeObjectURL(url);
                    this._setFeedback(this._labelExported, "info");
                } catch (_e) {
                    this._setFeedback(this._labelActionFailed, "error");
                }
            },

            // Refs #1476 (R10): Den Export als Audit-Ereignis melden. BEST-
            // EFFORT: der Export selbst darf am Protokoll nie scheitern (kein
            // await, Fehler verschluckt). Ueber die Offline-Replay-Queue, damit
            // die Meldung auch offline nicht verloren geht — sie wird beim
            // naechsten Online-Kontakt an /api/v1/offline/audit/note-export/
            // gesendet (revisionssicherer AuditLog-Eintrag serverseitig).
            _auditNoteExport(pk) {
                try {
                    if (window.offlineQueue && window.offlineQueue.enqueueRequest) {
                        window.offlineQueue
                            .enqueueRequest(
                                // Refs #1828: Endpunkt zentral in url-patterns.js
                                // (ENDPOINTS, konsistent zur Allowlist-Regex).
                                window.URL_PATTERNS.ENDPOINTS.AUDIT_NOTE_EXPORT,
                                "POST",
                                JSON.stringify({ event_pk: pk || "" }),
                                { "content-type": "application/json", "hx-request": "true" }
                            )
                            .catch(() => {});
                    }
                } catch (_e) {
                    /* best-effort — Protokoll darf den Export nicht blockieren */
                }
            },

            // Refs #1468: Konfliktlisten-Aktionen mutieren IndexedDB ueber
            // offlineStore-Primitive, die KEINE Count-CustomEvents feuern — hier
            // nach load() die Banner-Zaehler explizit auffrischen (analog
            // offline-queue.js::_updateQueueCount + offline-edit.js::_fireCountEvent).
            // Ohne das bleibt der base.html-Banner-Zaehler bis zur naechsten
            // Navigation/dem naechsten Sync stale (reapplyQueueEntry ist ueber
            // requestSync/replayQueue schon abgedeckt).
            _refreshCounts() {
                if (window.offlineQueue && window.offlineQueue.refreshCount) {
                    window.offlineQueue.refreshCount();
                }
                if (window.offlineEdit && window.offlineEdit.refreshCounts) {
                    window.offlineEdit.refreshCounts();
                }
            },

            _setFeedback(text, type) {
                this.feedback = text || "";
                this.feedbackType = type || "info";
            },
        }));
    });
})();
