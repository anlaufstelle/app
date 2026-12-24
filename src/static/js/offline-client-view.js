/*
 * Alpine-Komponente fuer die Offline-Ansicht eines Klientels
 * (Refs #618). Auf Alpine.data() registriert fuer den
 * @alpinejs/csp Build (Refs #672).
 */
(function () {
    "use strict";

    // Refs #1322: In-Place-Rendern an /clients/<pk>/ (oder /offline/clients/<pk>/)
    // ohne Django-Kontext — die Klientel-pk aus dem Pfad ziehen. Refs #1828:
    // die UUID-Extraktion lebt zentral in url-patterns.js (extractClientPk,
    // vitest-gepinnt auch fuer nackte pathname-Eingaben) statt als Regex-Kopie.
    function _pkFromPath() {
        var path = (window.location && window.location.pathname) || "";
        var patterns = window.URL_PATTERNS;
        return (patterns && patterns.extractClientPk(path)) || "";
    }

    // Refs #2688: what an open inline form was prefilled from. A local
    // modification keeps the server token as updated_at, so the token alone
    // misses a change another tab of the same account stored for the entry.
    // Object keys are sorted so a mere reordering of data_fields does not count.
    const EVENT_FINGERPRINT_KEYS = ["localStatus", "document_type_pk", "occurred_at", "data_fields"];
    const WORKITEM_FINGERPRINT_KEYS = [
        "localStatus",
        "item_type",
        "title",
        "priority",
        "due_date",
        "due_time",
        "remind_at",
        "recurrence",
        "assigned_to_pk",
        "draft",
    ];
    // These refusals keep the draft until the person decides, so the card says why.
    const SHOWN_DEAD_REASONS = ["legal-hold", "field-unavailable", "other-facility"];
    function _sortedJson(value) {
        return JSON.stringify(value, (_key, v) =>
            v && typeof v === "object" && !Array.isArray(v)
                ? Object.keys(v)
                      .sort()
                      .reduce((acc, k) => {
                          acc[k] = v[k];
                          return acc;
                      }, {})
                : v
        );
    }
    function _entryFingerprint(entry, keys) {
        return _sortedJson(keys.map((key) => (entry[key] === undefined ? null : entry[key])));
    }
    // What an untouched input holds; the server reads blanks as empty too (Refs #3374).
    function _isBlank(value) {
        if (typeof value === "string") return value.trim() === "";
        return value === undefined || value === null || value === false || (Array.isArray(value) && !value.length);
    }

    // Refs #1828: Die Datums-Input-, WorkItem-Form- und Datei-Marker-Helfer
    // (frueher hier + als Spiegel in offline-create.js) leben genau einmal in
    // offline-form-fields.js (window.offlineFormFields); offline_detail.html
    // laedt die Datei vor diesem Modul.

    document.addEventListener("alpine:init", () => {
        Alpine.data("offlineClientView", () => window.offlineFormFields.withWorkItemDetails({
            loading: true,
            _loadGeneration: 0,
            available: false,
            data: null,
            snapshotAt: "",
            snapshotAtLabel: "",
            unavailableReason: "",
            showCaseSection: false,
            showOnlineAttachments: false,
            _pk: "",
            // Offline-Edit-Zustand (Refs #1111). Welches Event editiert wird,
            // steht als per-Event ``editing``-Flag in ``data.events`` (CSP-konform).
            editFields: [],
            editValues: {},
            editError: "",
            dstError: "",
            showDstFold: false,
            occurredAtFold: "",
            saving: false,
            // Letztes Replay-Resultat zur UI-Spiegelung: "" | "pending" |
            // "synced" | "conflict" | "error".
            lastSyncResult: "",
            lastSyncPk: "",
            lastDeadReasonText: "",
            // Refs #2382: Das Widerrufssignal ist einmalig (kein Zaehler, der
            // regelmaessig wiederkehrt). Trifft es waehrend eines laufenden
            // load() ein, darf es nicht kommentarlos verworfen werden — dieses
            // Flag merkt es vor, load() prueft es nach seinem Abschluss
            // garantiert nach (siehe load()/_onRevocationsApplied unten).
            _revocationCheckPending: false,
            // Refs #2688: key epoch the current ``data`` was read with (see
            // load()); null while nothing is shown.
            _dataKeyEpoch: null,
            // Refs #1323: Offline-Erfassung eines neuen Ereignisses.
            creating: false,
            createDocTypePk: "",
            createDocTypeName: "",
            createOccurredAt: "",
            // Refs #1397: optionale Fall-Zuordnung bei der Offline-Erfassung.
            createCasePk: "",
            // Refs #1351/#1385 (M8/Task 4): deadReason -> lesbarer Text, aus
            // data-*-Attributen gelesen (i18n via {% trans %}, kein
            // hartkodiertes deutsches JS-Literal).
            _deadReasonText: {},
            // Refs #1398 (P3): Offline-WorkItem-Erfassung/-Bearbeitung. `wiValues`
            // traegt die WorkItemForm-Felder flach (Feldnamen wie im Server-Form).
            workitemsEnabled: true,
            creatingWorkItem: false,
            // Refs #3350: the facility's catalogue, read again by every load().
            facility: null,
            // A task the server does not know yet: its type can still be chosen.
            get unsentWorkItem() {
                return this.creatingWorkItem ||
                    Boolean(this.data?.workitems?.some((wi) => wi.editing && wi.was_new));
            },
            get workItemErrorId() {
                return this.creatingWorkItem ? "offline-wi-create-error" : "offline-wi-edit-error";
            },
            wiValues: {},
            wiError: "",
            wiValidationActive: false,
            validateWorkItem() {
                this.wiValidationActive = true;
                return window.offlineFormFields.validateWorkItemForm(this.wiValues, this.$el);
            },
            clearWorkItemErrors() {
                if (this.wiValidationActive) {
                    window.offlineFormFields.validateWorkItemForm(this.wiValues, this.$el, false);
                }
            },
            wiDates: {},
            // Enum-Labels (item_type/priority) fuer die Anzeige — aus data-*
            // (i18n via {% trans %}), Werte gegen die Model-Choices verifiziert.
            _workItemLabels: { itemType: {}, priority: {} },
            init() {
                this._pk = this.$el.dataset.pk || _pkFromPath();
                const ds = this.$el.dataset;
                this._deadReasonText = {
                    "not-found": ds.deadReasonNotFound || "",
                    invalid: ds.deadReasonInvalid || "",
                    "field-unavailable": ds.deadReasonFieldUnavailable || "",
                    "legal-hold": ds.deadReasonLegalHold || "",
                    "other-facility": ds.deadReasonOtherFacility || "",
                    forbidden: ds.deadReasonForbidden || "",
                    "unexpected-response": ds.deadReasonUnexpectedResponse || "",
                };
                this._workItemLabels = {
                    itemType: { task: ds.wiTypeTask || "", hint: ds.wiTypeHint || "" },
                    priority: {
                        normal: ds.wiPrioNormal || "",
                        important: ds.wiPrioImportant || "",
                        urgent: ds.wiPrioUrgent || "",
                    },
                };
                // Refs #1111: Auf die Sync-Zähler von offline-edit.js hören.
                // Spielt der Reconnect-Listener (offline-edit.js) eine offline
                // angelegte Änderung ein, ändert sich der Unsynced-/Konflikt-
                // Zähler — dann die Ansicht aus IndexedDB neu aufbauen, damit
                // Badges/Status (pending → synced/conflict) stimmen.
                this._onCount = this._onCountChange.bind(this);
                window.addEventListener("offline-unsynced-count", this._onCount);
                window.addEventListener("offline-conflict-count", this._onCount);
                window.addEventListener("offline-sync-finished", this._onCount);
                // Refs #2382: Widerruf traf bisher an dieser Ansicht vorbei —
                // applyClientRevocations meldet sein Ergebnis jetzt als eigenes
                // Ereignis (offline-revocations.js), unabhängig vom Unsynced-/
                // Konflikt-Zähler (der Bestand ist ja schon lokal gelöscht).
                this._onRevoked = this._onRevocationsApplied.bind(this);
                window.addEventListener("offline-client-revocations-applied", this._onRevoked);
                // Refs #3330: a page shown again reads what other tabs stored
                // meanwhile, from this device only; open forms stay.
                this._offShown = window.offlineFormFields?.onShown?.(() => {
                    if (!this.loading) this.load({ keepForeignDraft: true });
                });
            },
            destroy() {
                this._offShown?.();
                window.removeEventListener("offline-unsynced-count", this._onCount);
                window.removeEventListener("offline-conflict-count", this._onCount);
                window.removeEventListener("offline-sync-finished", this._onCount);
                window.removeEventListener("offline-client-revocations-applied", this._onRevoked);
            },
            // CSP-konforme Wrapper-Methoden — kein ``data.events.length`` Inline.
            get hasEvents() {
                return Boolean(this.data && this.data.events && this.data.events.length);
            },
            get hasCases() {
                return Boolean(this.data && this.data.cases && this.data.cases.length);
            },
            get contactStageTone() {
                const stage = this.data?.client?.contact_stage;
                if (stage === "qualified") return "bg-purple-100 text-purple-800";
                if (stage === "identified") return "bg-green-100 text-green-800";
                return "bg-canvas text-ink-soft";
            },
            get showExpiredDossier() {
                return this.unavailableReason === "expired";
            },
            get showLockedDossier() {
                return this.unavailableReason === "locked";
            },
            get showModuleDisabled() {
                return this.unavailableReason === "module_disabled";
            },
            get showOnlineDossierLink() {
                return !this.showModuleDisabled;
            },
            get showMissingDossier() {
                return !this.showModuleDisabled && !this.showExpiredDossier && !this.showLockedDossier && !this.showDiscarded;
            },
            get hasWorkitems() {
                return Boolean(this.data && this.data.workitems && this.data.workitems.length);
            },
            get noEvents() {
                return !this.hasEvents;
            },
            get noCases() {
                return !this.hasCases;
            },
            get noWorkitems() {
                return !this.hasWorkitems;
            },
            // Refs #1398 (P3): zuweisbare Nutzer:innen fuers assigned_to-Dropdown.
            // Nur fuer Staff+ befuellt (Server-Bundle) — leer bei Assistenz.
            get assignableUsers() {
                return (this.data && this.data.assignableUsers) || [];
            },
            // Create-Affordanz nur fuer Staff+: das Bundle liefert
            // ``assignable_users`` ausschliesslich fuer Staff+ (Assistenz bekommt
            // eine leere Liste), es ist damit der Bundle-Level-Staff+-Marker.
            // Assistenz sieht so weder Button noch (via can_edit) Edit.
            get canCreateWorkItem() {
                return this.workitemsEnabled && this.assignableUsers.length > 0 && !this.newTaskHeld &&
                    this.data?.client?.can_create_workitem !== false;
            },
            get showLoading() {
                return this.loading && !this.available;
            },
            get showUnavailable() {
                return !this.loading && !this.available;
            },
            get showAvailable() {
                // Refs #2744/#2745: a background refresh must keep the live form
                // attached. Recreating it loses field errors and interrupts a
                // click between pointer down and submit. Unavailable reads still
                // remove the view and discard its draft in _markUnavailable().
                return this.available;
            },
            // Refs #3330: with ``keepForeignDraft`` (a page shown again, a sync
            // signal) a new sign-in, also of the same account, keeps an open
            // task or contact form with its text for copying, and the record
            // stays as it is; _sameSession() refuses saving it. Without a key
            // (sign-out, idle lock, quick exit) the view still closes.
            async load(options) {
                const keepForeignDraft = options?.keepForeignDraft === true;
                const generation = ++this._loadGeneration;
                this.loading = true;
                this.unavailableReason = "";
                let loadKeyEpoch;
                try {
                    // Refs #2745: release the previous session's decrypted view
                    // as soon as its epoch is lost or replaced, before waiting
                    // for key hydration or the potentially slow cache read.
                    if (window.crypto_session) {
                        const initialEpoch = await this._readKeyEpoch();
                        if (generation !== this._loadGeneration) return;
                        const replaced = initialEpoch !== this._dataKeyEpoch &&
                            !(keepForeignDraft && initialEpoch !== null && this._openForms().any);
                        if (initialEpoch === null || replaced) this._markUnavailable();
                    }
                    await window.crypto_session?.awaitReady?.();
                    if (generation !== this._loadGeneration) return;
                    // Hydration can itself expire the key or adopt another
                    // tab's key. Hide the old record before reading that cache.
                    if (window.crypto_session) {
                        const readyEpoch = await this._readKeyEpoch();
                        if (generation !== this._loadGeneration) return;
                        if (readyEpoch === null) {
                            this._markUnavailable("locked");
                            return;
                        }
                        if (readyEpoch !== this._dataKeyEpoch) {
                            if (keepForeignDraft && this._holdForeignDraft()) return;
                            this._markUnavailable();
                        }
                        loadKeyEpoch = readyEpoch;
                    }
                    if (!window.offlineClient) {
                        this._markUnavailable();
                        return;
                    }
                    let cached = await window.offlineClient.getOfflineClient(this._pk, true);
                    if (generation !== this._loadGeneration) return;
                    if (!cached || cached.unavailableReason) {
                        this._markUnavailable(cached?.unavailableReason);
                        return;
                    }
                    // F-04/F-10 (#1110): Defense-in-Depth — niemals ein
                    // abgelaufenes Bundle rendern (veraltetes/anonymisiertes
                    // PII). Der Store verwirft abgelaufene Bundles bereits beim
                    // Lesen; diese zweite Pruefung greift, falls ueber einen
                    // anderen Pfad doch ein Bundle mit `expiresAt` in der
                    // Vergangenheit zurueckkommt.
                    if (this.isExpired(cached.expiresAt)) {
                        this._markUnavailable("expired");
                        return;
                    }
                    if (cached.client) {
                        const fields = cached.client.data_fields || {};
                        const metadata = new Map((cached.client.field_metadata || []).map((field) => [field.slug, field]));
                        const hidden = new Set(cached.client.hidden_read_slugs || []);
                        const readSlugs = Object.keys(fields).filter((slug) => !hidden.has(slug) && metadata.get(slug)?.show_in_read_views !== false);
                        cached.client = Object.assign({}, cached.client, {
                            data_fields_pairs: readSlugs.map((slug) => this.displayField(slug, fields[slug], metadata.get(slug))),
                            has_data_fields: readSlugs.length > 0,
                        });
                    }
                    // Vorab-Formatierung fuer CSP-konforme Templates (Refs #693).
                    if (cached.events) {
                        cached.events = cached.events.map((ev) => {
                            const fields = ev.data_fields || {};
                            const documentType = (cached.documentTypes || []).find((type) => type.pk === ev.document_type_pk);
                            const metadata = new Map((documentType?.fields || []).map((field) => [field.slug, field]));
                            const isUnsynced = ev.localStatus === "modified" || ev.localStatus === "new";
                            const isConflict = ev.localStatus === "conflict";
                            // Refs #1351/#1385 (M8/Task 4): dead-Badge analog
                            // is_conflict — permanent fehlgeschlagener Replay
                            // (Task 2/#1384), noch nicht per Retry/Verwerfen
                            // aufgelöst (Konflikt-Liste).
                            const isDead = ev.localStatus === "dead";
                            // Refs #2720: a background-rejected edit of an existing
                            // event (reason "invalid", not created offline) stays
                            // correctable here, provided the server allowed the
                            // person to edit it (``can_edit`` kept in the envelope).
                            // Other dead entries stay read-only.
                            const isRejectedEdit = isDead && ev.deadReason === "invalid" && ev.was_new !== true;
                            const mayEdit = isDead ? isRejectedEdit && ev.can_edit === true : ev.can_edit || isUnsynced;
                            const hidden = new Set(ev.hidden_read_slugs || []);
                            // A local draft can outlive the permission to read one of its fields.
                            const isLocal = ev.is_local_copy === true || isUnsynced || isConflict || isDead;
                            const readSlugs = Object.keys(fields).filter((slug) => {
                                if (hidden.has(slug)) return false;
                                const show = metadata.get(slug)?.show_in_read_views;
                                return isLocal ? show === true : show !== false;
                            });
                            return Object.assign({}, ev, {
                                // Alpine treats an undefined dotted x-bind as a present disabled attribute.
                                active_legal_hold: Boolean(ev.active_legal_hold),
                                // Refs #2985: the chronicle reads like the online dossier (DATETIME_FORMAT).
                                occurred_at_fmt: window.offlineFormFields.formatDateTimeText(ev.occurred_at),
                                data_fields_pairs: readSlugs.map((slug) => this.displayField(slug, fields[slug], metadata.get(slug))),
                                has_data_fields: readSlugs.length > 0,
                                is_unsynced: isUnsynced,
                                is_conflict: isConflict,
                                is_dead: isDead,
                                dead_reason_text: isDead ? this._deadReasonText[ev.deadReason] || "" : "",
                                shows_dead_reason: isDead && SHOWN_DEAD_REASONS.includes(ev.deadReason),
                                // Refs #1111: Edit-Affordanz + Edit-Form-Sichtbarkeit als
                                // per-Event-Booleans vorberechnen. Der @alpinejs/csp-Build
                                // (Architektur-Guard) verbietet Method-Calls mit Argumenten
                                // in x-if/x-show — daher Flags statt canEditEvent(event)/
                                // isEditing(event). Edit nur wo der Replay durchginge
                                // (can_edit bzw. bereits unsynced), nie bei Konflikt.
                                can_edit_ui: Boolean(mayEdit && !isConflict && !ev.active_legal_hold),
                                editing: false,
                            });
                        });
                    }
                    const facility = await window.offlineStore?.getOfflineFacility?.();
                    const workitemsEnabled = !Array.isArray(facility?.features) || facility.features.includes("workitems");
                    const casesEnabled = !facility?.navigation?.case_modules || facility?.features?.includes("cases");
                    if (generation !== this._loadGeneration) return;
                    if (!casesEnabled) {
                        cached = { ...cached, cases: [] };
                        this.createCasePk = "";
                    }
                    if (!workitemsEnabled) {
                        cached = { ...cached, workitems: [], assignableUsers: [] };
                    }
                    // Refs #1398 (P3): WorkItem-Anzeigefelder vorberechnen
                    // (CSP-Guard verbietet Method-Calls in x-if/x-show — daher
                    // Flags/Labels statt Inline-Ausdruecke, analog Events).
                    if (cached.workitems) {
                        cached.workitems = cached.workitems.map((wi) => {
                            const isUnsynced = wi.localStatus === "modified" || wi.localStatus === "new";
                            const isConflict = wi.localStatus === "conflict";
                            const isDead = wi.localStatus === "dead";
                            return Object.assign({}, wi, {
                                active_legal_hold: Boolean(wi.active_legal_hold),
                                is_unsynced: isUnsynced,
                                is_conflict: isConflict,
                                is_dead: isDead,
                                dead_reason_text: isDead ? this._deadReasonText[wi.deadReason] || "" : "",
                                shows_dead_reason: isDead && SHOWN_DEAD_REASONS.includes(wi.deadReason),
                                // Edit-Affordanz nur wo der Replay durchginge (can_edit
                                // aus dem Bundle bzw. bereits unsynced), nie bei Konflikt.
                                can_edit_ui: Boolean((wi.can_edit || isUnsynced) && !isConflict &&
                                    !wi.active_legal_hold && (!isDead || wi.deadReason === "invalid")),
                                editing: false,
                                item_type_label: this._workItemLabels.itemType[wi.item_type] || "",
                                priority_label: this._workItemLabels.priority[wi.priority] || "",
                                assigned_to_name: this._assignedName(wi.assigned_to_pk, cached.assignableUsers || []),
                                due_date_fmt: window.offlineFormFields.formatDue(
                                    this._dateOnly(wi.due_date), wi.due_time, (this.$root || this.$el)?.dataset?.dueTimeLabel
                                ),
                            });
                        });
                    }
                    // Refs #2688: an open form may only survive a rebuild under
                    // the key it was opened with. Not every key change reaches
                    // this view as a rebuild (an idle wipe or expiry in this
                    // tab only notifies other tabs, the boot gate adopts a key
                    // another tab derived meanwhile, a counter signal during a
                    // running load() is dropped), so compare the epoch instead
                    // of relying on an unavailable phase in between. Read it
                    // after the data: a change during the read then counts as
                    // a change. An unreadable epoch fails closed.
                    const keyEpoch = await this._readKeyEpoch();
                    if (generation !== this._loadGeneration) return;
                    if (window.crypto_session && (!keyEpoch || keyEpoch !== loadKeyEpoch)) {
                        if (keepForeignDraft && keyEpoch && this._holdForeignDraft()) return;
                        this._markUnavailable("locked");
                        return;
                    }
                    if (keyEpoch !== this._dataKeyEpoch) this._discardEditState();
                    // Refs #2688: keep an open inline edit across the rebuild.
                    // The sync counter events also fire with unchanged values
                    // right after page load, and the rebuild above resets every
                    // editing flag, so a form opened just before it vanished
                    // with the user's input (editFields/editValues/wiValues
                    // live on the component and survive anyway). Read the open
                    // entry only now, right before the assignment: a load()
                    // that started while the form was open must not revive it
                    // after saveEdit()/cancelEdit() closed it meanwhile. A
                    // newly held entry keeps a read-only view of the typed
                    // draft while its key, version and content still match.
                    // A missing entry or conflict stays closed, as does one whose
                    // updated_at changed: saving sends that token, so the old
                    // field values would overwrite the newer server state
                    // without the server's conflict check noticing. The same
                    // holds when the local status or the stored values changed
                    // under the same token (another tab saved a local change):
                    // the open entry of the previous rebuild still shows what
                    // the form was prefilled from, so comparing against it
                    // compares against the state at opening time.
                    const sameEntry = (open, keys) => (next) =>
                        next.pk === open.pk &&
                        (next.can_edit_ui || (next.active_legal_hold && !next.is_dead && !next.is_conflict)) &&
                        (next.updated_at || "") === (open.updated_at || "") &&
                        _entryFingerprint(next, keys) === _entryFingerprint(open, keys);
                    const openEvent = ((this.data && this.data.events) || []).find((e) => e.editing);
                    const keepEvent = openEvent && (cached.events || []).find(sameEntry(openEvent, EVENT_FINGERPRINT_KEYS));
                    if (keepEvent) keepEvent.editing = true;
                    const openWorkItem = ((this.data && this.data.workitems) || []).find((w) => w.editing);
                    const keepWorkItem = openWorkItem && (cached.workitems || []).find(sameEntry(openWorkItem, WORKITEM_FINGERPRINT_KEYS));
                    if (keepWorkItem) keepWorkItem.editing = true;
                    this.data = cached;
                    this.workitemsEnabled = workitemsEnabled;
                    // An open form keeps its catalogue if none can be read for a moment.
                    if (facility || !this.unsentWorkItem) this.facility = facility || null;
                    if (this.unsentWorkItem) this.syncWorkItemTypes();
                    else this.clearWorkItemDetails();
                    this._dataKeyEpoch = keyEpoch;
                    this.snapshotAt = cached.generatedAt || (cached.lastSynced ? new Date(cached.lastSynced).toISOString() : "");
                    this.snapshotAtLabel = this.formatTs(this.snapshotAt);
                    this.showOnlineAttachments = facility?.features?.includes("file_vault") === true;
                    this.showCaseSection = Boolean(casesEnabled && (cached.client?.can_view_cases ?? cached.cases?.some((record) => record.title)));
                    this.available = true;
                } catch (e) {
                    if (generation !== this._loadGeneration) return;
                    // eslint-disable-next-line no-console
                    console.error("[offline-viewer]", e);
                    this._markUnavailable();
                } finally {
                    // Refs #2744/#2745: an older read must not publish state
                    // after saving has started a newer read, including errors
                    // and the loading flag. The newest read owns reconciliation.
                    if (generation === this._loadGeneration) {
                        this.loading = false;
                        if (this._revocationCheckPending) {
                            this._revocationCheckPending = false;
                            await this._checkRevocationDiscarded();
                        }
                    }
                }
            },
            // Refs #2688: the view lost its data (key cleared by logout, quick
            // exit or idle wipe in another tab, failed read, expired or deleted
            // bundle). Drop every open form with its unsaved input and release
            // the decrypted record: a later rebuild must not revive a draft of
            // the previous session, possibly for another account signed in on
            // this device meanwhile. Hide the available subtree before clearing
            // data so Alpine removes its descendants before updating their bindings.
            _markUnavailable(reason = "") {
                this.available = false;
                this.unavailableReason = reason;
                this.snapshotAt = "";
                this.snapshotAtLabel = "";
                this.showOnlineAttachments = false;
                this.showCaseSection = false;
                this.data = null;
                this._dataKeyEpoch = null;
                this._discardEditState();
            },
            // Refs #2688: close every open form and drop its unsaved input.
            _discardEditState() {
                this._setEditing(null);
                this._setEditingWorkItem(null);
                this.editFields = [];
                this.editValues = {};
                this.editError = "";
                this.creating = false;
                this.createDocTypePk = "";
                this.createDocTypeName = "";
                this.createOccurredAt = "";
                this.showDstFold = false;
                this.occurredAtFold = "";
                this.dstError = "";
                this.createCasePk = "";
                this.creatingWorkItem = false;
                this.wiValues = {};
                this.wiDates = {};
                this.wiError = "";
                this.wiValidationActive = false;
                this.facility = null;
                this.clearWorkItemDetails();
            },
            // Refs #2688: epoch of the persisted session key; null when there
            // is none or it cannot be read. A crypto session without keyEpoch
            // (e.g. a stale cached script) fails closed as well. Only with no
            // crypto session at all (component tests) does a constant stand
            // in; without it the view cannot decrypt anything anyway.
            // Refs #3330: a form saves only in the session its data was read in;
            // after a new sign-in, also of the same account, the input stays for copying.
            async _sameSession(errorField) {
                if (!window.crypto_session) return true;
                const epoch = await this._readKeyEpoch();
                if (epoch && epoch === this._dataKeyEpoch) return true;
                this[errorField] = this._sessionChangedText();
                return false;
            },
            _sessionChangedText() {
                return (document.body.dataset.i18nSessionChanged || "Inzwischen wurde neu angemeldet. Der Eintrag wurde nicht gespeichert; bitte kopieren Sie Ihren Text und laden Sie die Seite neu.");
            },
            _openForms() {
                const contact = this.creating || Boolean(this.data?.events?.some((e) => e.editing));
                const task = this.creatingWorkItem || Boolean(this.data?.workitems?.some((w) => w.editing));
                return { contact, task, any: contact || task };
            },
            // Refs #3330: an open form of an earlier session stays and says at
            // once why it will not be saved; false when no form is open.
            _holdForeignDraft() {
                const open = this._openForms();
                if (open.contact) this.editError = this._sessionChangedText();
                if (open.task) this.wiError = this._sessionChangedText();
                return open.any;
            },
            async _readKeyEpoch() {
                const session = window.crypto_session;
                if (!session) return "";
                if (typeof session.keyEpoch !== "function") return null;
                try {
                    const epoch = await session.keyEpoch();
                    return typeof epoch === "string" && epoch ? epoch : null;
                } catch (_e) {
                    return null;
                }
            },
            formatTs(iso) {
                // Refs #1828: gemeinsamer Formatter (offline-form-fields.js).
                return window.offlineFormFields.formatTs(iso);
            },
            isExpired(expiresAt) {
                // True, wenn der vom Server gesetzte ISO-Zeitstempel echt in
                // der Vergangenheit liegt. Fehlt/ungueltig -> nicht abgelaufen.
                if (!expiresAt) return false;
                const exp = Date.parse(expiresAt);
                if (Number.isNaN(exp)) return false;
                return exp < Date.now();
            },
            displayField(slug, value, metadata) {
                const field = {
                    slug: slug,
                    label: metadata?.name || slug,
                    value_fmt: this.formatFieldValue(value, metadata?.options, metadata?.field_type),
                };
                if (metadata?.field_type === "link") field.link_href = window.offlineFormFields.linkHref(value);
                return field;
            },
            formatFieldValue(v, options, kind) {
                // Labels affect display only; stored values remain unchanged.
                return window.offlineFormFields.formatValue(v, options, {
                    yes: this.$el.dataset.i18nYes || "",
                    no: this.$el.dataset.i18nNo || "",
                }, kind);
            },
            // Refs #1398: reines Datum (YYYY-MM-DD) lokalisiert formatieren.
            // Leerer/ungueltiger Wert -> leerer String (kein "Invalid Date").
            formatDate(v) {
                // Refs #1828: gemeinsamer Formatter — der bewusste
                // 10-Zeichen-Schnitt (_dateOnly) bleibt HIER beim Aufrufer
                // (offline-workitem-list.js parst dagegen den vollen Wert;
                // Varianten absichtlich nicht vereinheitlicht).
                return window.offlineFormFields.formatDate(this._dateOnly(v));
            },
            _dateOnly(v) {
                return v ? String(v).slice(0, 10) : "";
            },
            _assignedName(pk, users) {
                if (!pk) return "";
                // ``users`` explizit uebergeben, weil load() die Namen VOR
                // ``this.data = cached`` vorberechnet (this.assignableUsers laese
                // sonst den alten/leeren Stand).
                const list = users || this.assignableUsers;
                const u = list.find((x) => x.pk === pk);
                return u ? u.name : "";
            },

            /* ── Offline-Edit (Refs #1111) ─────────────────────────────── */

            // Genau ein Event als „in Bearbeitung" markieren (oder keins bei
            // ``pk === null``). Die per-Event ``editing``-Flags steuern die
            // Edit-Form-Sichtbarkeit (CSP: keine Method-Calls in x-if) und
            // bleiben über den reaktiven ``data.events``-Proxy live.
            _setEditing(pk) {
                for (const e of (this.data && this.data.events) || []) {
                    e.editing = e.pk === pk;
                }
            },
            get showSynced() {
                return this.lastSyncResult === "synced";
            },
            get showPending() {
                return this.lastSyncResult === "pending";
            },
            get showConflictNotice() {
                return this.lastSyncResult === "conflict";
            },
            // Refs #1111: Server-Validierung schlug fehl — der Edit blieb offen
            // (nicht still verworfen). editError traegt die Feldfehler.
            get showInvalid() {
                return this.lastSyncResult === "invalid";
            },
            // Refs #1111: transienter Replay-Fehler (5xx/429/Zugriffsentzug) —
            // der Edit ist NICHT synchronisiert und wurde behalten.
            get showError() {
                return this.lastSyncResult === "error";
            },
            // Refs #1351/#1385 (M8/Task 4): Server hat die Änderung ABGELEHNT
            // (403 — kein transienter Fehler wie showError, sondern eine
            // Rechte-/Sitzungsfrage). Der Edit bleibt lokal erhalten (kein
            // Datenverlust), aber der Nutzer bekommt eine spezifische
            // Erklärung statt des generischen "wird später erneut versucht".
            get showRevoked() {
                return this.lastSyncResult === "revoked";
            },
            // Refs #1351 (M1): Der Server hat das Ziel dauerhaft nicht gefunden
            // (404/410) — kein transienter Fehler (showError) und kein
            // auto-retry. Der Eintrag bleibt erhalten und wartet auf eine
            // manuelle Entscheidung in der Konflikt-/Dead-Letter-Liste.
            get showDead() {
                return this.lastSyncResult === "dead" && !this.lastDeadReasonText;
            },
            // Refs #3352: refused for another reason than a missing record.
            get showDeadReason() {
                return this.lastSyncResult === "dead" && this.lastDeadReasonText !== "";
            },
            // Refs #2382: die Person wurde WÄHREND diese Ansicht offen war
            // serverseitig anonymisiert und lokal vollständig verworfen (nicht
            // nur eine einzelne Änderung abgelehnt wie showRevoked/showDead).
            // Nach dem Neuaufbau (_onRevocationsApplied → load()) ist
            // ``available`` bereits false — der Hinweis erklärt in der dann
            // sichtbaren showUnavailable-Ansicht, WARUM.
            get showDiscarded() {
                return this.lastSyncResult === "discarded";
            },
            get conflictHref() {
                return "/offline/conflicts/" + this.lastSyncPk + "/";
            },

            _findDocType(pk) {
                const dts = (this.data && this.data.documentTypes) || [];
                return dts.find((d) => d.pk === pk) || null;
            },
            // Refs #1519 (W1-C): _fieldDescriptor/_initialValue wurden pure nach
            // offline-form-fields.js extrahiert (window.offlineFormFields,
            // verhaltensneutral). Refs #1828: auch der fileNote-Callback lebt
            // jetzt dort und wird als dritter Parameter durchgereicht.
            startEdit(ev) {
                if (ev.active_legal_hold) return;
                // Refs #2720: a rejected edit opens with the server's field
                // errors (names + codes only, no values) above the form.
                this.editError = ev.is_dead ? this._deadFieldErrorText(ev.last_error) : "";
                this.lastSyncResult = "";
                const dt = this._findDocType(ev.document_type_pk);
                const fields = (dt && dt.fields) || [];
                const descriptors = [];
                const values = Object.create(null);
                for (const f of fields) {
                    const desc = window.offlineFormFields.fieldDescriptor(f, ev, window.offlineFormFields.fileNote);
                    // Refs #3374: a newer copy can offer a field the draft never had. The
                    // device does not know its stored value, so it must not require one.
                    // This holds after an entry too; the draft keeps the field's name.
                    // An entry the server does not have yet has no stored value.
                    desc.isUnknown = !desc.isFile && ev.is_local_copy === true && ev.localStatus !== "new"
                        && (window.offlineFormFields.getFieldValue(ev.data_fields, f.slug) === undefined
                            || (ev.unknown_fields || []).includes(f.slug));
                    desc.hintId = desc.isUnknown ? "offline-edit-hint-" + f.slug : null;
                    if (desc.isUnknown) desc.isRequired = false;
                    const cur = window.offlineFormFields.getFieldValue(ev.data_fields, f.slug);
                    // Refs #3386: the draft holds an entry for the earlier type of the field.
                    desc.previous = ev.is_local_copy === true
                        ? window.offlineFormFields.entryOfOtherType(
                            desc, cur, window.offlineFormFields.getFieldValue(ev.field_types, f.slug))
                        : null;
                    desc.isRetyped = desc.previous !== null;
                    desc.previousText = desc.isRetyped
                        ? [].concat(cur).map((item) => this.formatFieldValue(item, f.options, desc.previous.type)).join(", ")
                        : "";
                    desc.previousId = desc.isRetyped ? "offline-edit-retyped-" + f.slug : null;
                    desc.describedBy = [desc.previousId, desc.hintId].filter(Boolean).join(" ") || null;
                    descriptors.push(window.offlineFormFields.bindFieldValue(desc, values));
                    if (!desc.isFile) {
                        values[f.slug] = window.offlineFormFields.initialValue(f.field_type, desc.isRetyped ? null : cur);
                    }
                }
                this.editFields = descriptors;
                this.editValues = values;
                this._setEditing(ev.pk);
            },
            _deadFieldErrorText(lastError) {
                return window.offlineFormFields.rejectedFieldsText(lastError);
            },
            cancelEdit() {
                this._setEditing(null);
                this.editFields = [];
                this.editValues = {};
                this.editError = "";
            },
            // ── Offline-Erfassung neuer Ereignisse (Refs #1323) ──────────────
            get documentTypeOptions() {
                const dts = (this.data && this.data.documentTypes) || [];
                // Refs #1397: nur AKTIVE Typen zur Erfassung anbieten (wie
                // EventMetaForm). Inaktiv-referenzierte Typen liegen nur zum
                // Rendern bestehender Events im Bundle. ``!== false`` bleibt
                // tolerant gegen ältere Bundles ohne ``is_active``.
                return dts
                    .filter((d) => d.is_active !== false)
                    .map((d) => ({ value: d.pk, label: d.name }));
            },
            get hasDocumentTypes() {
                return this.documentTypeOptions.length > 0;
            },
            // Refs #1397: Fall-Selektor bei der Offline-Erfassung — nur die
            // OFFENEN Fälle dieser Person aus dem Bundle (data.cases sind bereits
            // #1355-sichtbarkeitsgefiltert; online bietet EventMetaForm ebenfalls
            // nur status=OPEN). Der Titel genügt als Label, weil alle Fälle zu
            // genau dieser angezeigten Person gehören.
            get caseOptions() {
                const cases = (this.data && this.data.cases) || [];
                return cases
                    // Preserve the disabled selection in a draft when a hold arrives.
                    .filter((c) => c.status === "open" && (
                        !c.active_legal_hold || (this.creating && c.pk === this.createCasePk)
                    ))
                    .map((c) => ({ value: c.pk, label: c.title }));
            },
            get selectedCaseHeld() {
                return Boolean(this.createCasePk && this.data?.cases?.some(
                    record => record.pk === this.createCasePk && record.active_legal_hold
                ));
            },
            get newTaskHeld() {
                return this.data?.workitemsHeld === true;
            },
            get hasCaseOptions() {
                return this.caseOptions.length > 0;
            },
            _focusAfterRender(selector) {
                this.$nextTick?.(() => this.$root?.querySelector(selector)?.focus());
            },
            startCreate() {
                this.editError = "";
                this.dstError = "";
                this.lastSyncResult = "";
                this._setEditing(null);
                this.editFields = [];
                this.editValues = {};
                this.createDocTypePk = "";
                this.createDocTypeName = "";
                this.createCasePk = "";
                this.createOccurredAt = window.offlineFormFields.nowLocalInput();
                this.showDstFold = false;
                this.occurredAtFold = "";
                this.creating = true;
                this._focusAfterRender("#offline-create-doctype");
            },
            onCreateDocTypeChange() {
                this.editError = "";
                const dt = this._findDocType(this.createDocTypePk);
                const details = window.offlineFormFields.emptyDetails(dt);
                this.editFields = details.fields;
                this.editValues = details.values;
                this.createDocTypeName = dt ? dt.name : "";
            },
            cancelCreate() {
                this.creating = false;
                this.editFields = [];
                this.editValues = {};
                this.createDocTypePk = "";
                this.createDocTypeName = "";
                this.createCasePk = "";
                this.editError = "";
                this.dstError = "";
                this._focusAfterRender('[data-testid="offline-new-event-btn"]');
            },
            get dstAriaInvalid() {
                return Boolean(this.dstError) && !this.showDstFold;
            },

            get dstFoldAriaInvalid() {
                return Boolean(this.dstError) && this.showDstFold;
            },

            onOccurredAtInput() {
                this.dstError = "";
                this.occurredAtFold = "";
                this.showDstFold = window.offlineFormFields.isAmbiguousWallClock(
                    this.createOccurredAt, window.offlineFormFields.appTimeZone(this.$el)
                );
            },

            onFoldChange() {
                this.dstError = "";
            },

            async saveCreate() {
                if (this.selectedCaseHeld) return;
                if (window.appDateFields && !window.appDateFields.validate(this.$el)) return;
                if (this.saving) return;
                this.saving = true;
                this.editError = "";
                this.dstError = "";
                try {
                    if (!(await this._sameSession("editError"))) return;
                    if (!window.offlineEdit || !window.offlineEdit.markEventNew) {
                        this.editError = (document.body.dataset.i18nCreateUnavailable || "Offline-Erfassung nicht verfügbar.");
                        return;
                    }
                    if (!window.offlineFormFields.checkEventWallClock(this, '[data-testid="offline-create-occurred-at"]')) return;
                    if (!this.createDocTypePk) {
                        this.editError = (document.body.dataset.i18nSelectType || "Bitte einen Dokumentationstyp wählen.");
                        return;
                    }
                    // FILE-Felder sind offline nicht erfassbar (kein Blob im
                    // Cache) -- buildFormData ueberspringt sie (Refs #1519).
                    const formData = window.offlineFormFields.buildFormData(this.editFields, this.editValues);
                    const record = await window.offlineEdit.markEventNew(
                        this._pk,
                        this.createDocTypePk,
                        formData,
                        {
                            occurredAt: this.createOccurredAt || "",
                            ...(this.occurredAtFold ? {occurredAtFold: this.occurredAtFold} : {}),
                            documentTypeName: this.createDocTypeName || "",
                            fieldTypes: window.offlineFormFields.fieldTypes(this.editFields),
                            casePk: this.createCasePk || "",
                        }
                    );
                    this.lastSyncPk = record.pk;
                    this.creating = false;
                    this.editFields = [];
                    this.editValues = {};
                    // Sofort den „Nicht synchronisiert"-Status zeigen.
                    await this.load();
                    if (navigator.onLine && window.offlineEdit.replayModifiedEvent) {
                        const result = await this._replayExclusive(record);
                        this._reflectReplay(result);
                        await this._reconcile();
                    } else {
                        this.lastSyncResult = "pending";
                    }
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-viewer] saveCreate", e);
                    this.editError = (document.body.dataset.i18nEntryFailed || "Der Eintrag konnte nicht erfasst werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.saving = false;
                }
            },
            async saveEdit(ev) {
                if (ev.active_legal_hold) return;
                if (window.appDateFields && !window.appDateFields.validate(this.$el)) return;
                if (this.saving) return;
                this.saving = true;
                this.editError = "";
                try {
                    if (!(await this._sameSession("editError"))) return;
                    if (!window.offlineEdit || !window.offlineEdit.markEventModified) {
                        this.editError = (document.body.dataset.i18nEditorUnavailable || "Offline-Editor nicht verfügbar.");
                        return;
                    }
                    const formData = Object.create(null);
                    const fileMarkers = Object.create(null);
                    const fieldTypes = window.offlineFormFields.fieldTypes(this.editFields);
                    for (const f of this.editFields) {
                        if (f.isFile) {
                            // FILE-Felder sind offline nicht editierbar (der Server
                            // haelt bestehende Anhaenge ueber merge_update_payload).
                            // Den vorhandenen Anhang-Marker NUR fuer die Anzeige
                            // bewahren (Refs #1111) — NICHT in formData, damit der
                            // Replay ihn nicht als Formularwert mitschickt.
                            const cur = window.offlineFormFields.getFieldValue(ev.data_fields, f.slug) ?? null;
                            if (cur) fileMarkers[f.slug] = cur;
                            continue;
                        }
                        const value = window.offlineFormFields.getFieldValue(this.editValues, f.slug);
                        if (f.isRetyped && _isBlank(value)) {
                            // Refs #3386: nothing replaces the earlier entry, so it goes out with
                            // its own type. The server names the field and the person decides.
                            formData[f.slug] = f.previous.value;
                            fieldTypes[f.slug] = f.previous.type;
                            continue;
                        }
                        if (f.isUnknown && _isBlank(value)) {
                            // Refs #3374: blank means "not specified" here. An entry the
                            // person removed again leaves the draft, it is no emptied field.
                            if (window.offlineFormFields.getFieldValue(ev.data_fields, f.slug) !== undefined) {
                                formData[f.slug] = undefined;
                            }
                            continue;
                        }
                        formData[f.slug] = value;
                    }
                    const dt = this._findDocType(ev.document_type_pk);
                    const record = await window.offlineEdit.markEventModified(ev.pk, formData, {
                        clientPk: this._pk,
                        occurredAt: ev.occurred_at || "",
                        documentTypeName: ev.document_type_name || (dt && dt.name) || "",
                        documentTypePk: ev.document_type_pk || "",
                        expectedUpdatedAt: ev.updated_at || "",
                        fileMarkers: fileMarkers,
                        fieldTypes: fieldTypes,
                        unknownFields: this.editFields.filter((f) => f.isUnknown).map((f) => f.slug),
                    });
                    this.lastSyncPk = ev.pk;
                    this._setEditing(null);
                    // Sofort den „Nicht synchronisiert"-Status zeigen.
                    await this.load();
                    if (record.localStatus === "dead") return;
                    if (navigator.onLine && window.offlineEdit.replayModifiedEvent) {
                        // Schon online (Offline-Vorschau): direkt replizieren und
                        // das Resultat spiegeln. Offline bleibt es „pending" und
                        // der Reconnect-Listener von offline-edit.js übernimmt.
                        // M6: unter den origin-weiten Lock (siehe _replayExclusive).
                        const result = await this._replayExclusive(record);
                        this._reflectReplay(result);
                        await this._reconcile();
                    } else {
                        this.lastSyncResult = "pending";
                    }
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-viewer] saveEdit", e);
                    this.editError = (document.body.dataset.i18nSaveFailed || "Die Änderung konnte nicht gespeichert werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.saving = false;
                }
            },
            /* ── Offline-WorkItem-Erfassung/-Bearbeitung (Refs #1398 P3) ──── */

            // Genau ein WorkItem als „in Bearbeitung" markieren (analog _setEditing
            // fuer Events; CSP: keine Method-Calls in x-if, daher per-Item-Flag).
            _setEditingWorkItem(pk) {
                for (const w of (this.data && this.data.workitems) || []) {
                    w.editing = w.pk === pk;
                }
            },
            startCreateWorkItem() {
                if (!this.workitemsEnabled || this.newTaskHeld || this.data?.client?.can_create_workitem === false) return;
                this.wiValidationActive = false;
                this.wiError = "";
                this.lastSyncResult = "";
                this._setEditing(null);
                this._setEditingWorkItem(null);
                Object.assign(this, window.offlineFormFields.workItemFormState());
                this.creatingWorkItem = true;
                this.openWorkItemDetails();
                this._focusAfterRender("#offline-wi-create-title");
            },
            cancelCreateWorkItem() {
                this.creatingWorkItem = false;
                this.wiValues = {};
                this.wiError = "";
                this.clearWorkItemDetails();
                this._focusAfterRender('[data-testid="offline-new-workitem-btn"]');
            },
            startEditWorkItem(wi) {
                if (!this.workitemsEnabled || wi.active_legal_hold) return;
                this.wiValidationActive = false;
                // Refs #2720: a rejected edit opens with the server's field errors.
                this.wiError = wi.is_dead ? this._deadFieldErrorText(wi.last_error) : "";
                this.lastSyncResult = "";
                this._setEditing(null);
                this.creating = false;
                this.creatingWorkItem = false;
                Object.assign(this, window.offlineFormFields.workItemFormState(wi));
                this._setEditingWorkItem(wi.pk);
                this.openWorkItemDetails(wi.draft);
            },
            cancelEditWorkItem() {
                this._setEditingWorkItem(null);
                this.wiValues = {};
                this.wiError = "";
                this.clearWorkItemDetails();
            },
            async saveCreateWorkItem() {
                if (!this.workitemsEnabled || this.saving || this.newTaskHeld || this.data?.client?.can_create_workitem === false) return;
                this.saving = true;
                this.wiError = "";
                try {
                    if (!(await this._sameSession("wiError"))) return;
                    if (!window.offlineEdit || !window.offlineEdit.markWorkItemNew) {
                        this.wiError = (document.body.dataset.i18nCreateUnavailable || "Offline-Erfassung nicht verfügbar.");
                        return;
                    }
                    const open = this.creatingWorkItem;
                    await this.refreshWorkItemTypes();
                    // The record can be locked or held while the catalogue is read.
                    if (open !== this.creatingWorkItem || this.newTaskHeld) return;
                    if (!this.validateWorkItem() || !this.validateTaskDetails()) {
                        this.lastSyncResult = "";
                        return;
                    }
                    const record = await window.offlineEdit.markWorkItemNew(this._pk, this.workItemDetailData());
                    this.lastSyncPk = record.pk;
                    this.creatingWorkItem = false;
                    this.wiValues = {};
                    this.clearWorkItemDetails();
                    await this.load();
                    if (navigator.onLine && window.offlineEdit.replayModifiedEvent) {
                        const result = await this._replayExclusive(record);
                        this._reflectReplay(result);
                        await this._reconcile();
                    } else {
                        this.lastSyncResult = "pending";
                    }
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-viewer] saveCreateWorkItem", e);
                    this.wiError = (document.body.dataset.i18nEntryFailed || "Der Eintrag konnte nicht erfasst werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.saving = false;
                }
            },
            async saveEditWorkItem(wi) {
                if (!this.workitemsEnabled || this.saving || wi.active_legal_hold) return;
                this.saving = true;
                this.wiError = "";
                try {
                    if (!(await this._sameSession("wiError"))) return;
                    if (!window.offlineEdit || !window.offlineEdit.markWorkItemModified) {
                        this.wiError = (document.body.dataset.i18nEditorUnavailable || "Offline-Editor nicht verfügbar.");
                        return;
                    }
                    const unsent = this.unsentWorkItem;
                    await this.refreshWorkItemTypes();
                    if (unsent !== this.unsentWorkItem) return;
                    if (!this.validateWorkItem() || !this.validateTaskDetails()) {
                        this.lastSyncResult = "";
                        return;
                    }
                    // Refs #1398 (P3-Review-Handoff #1): clientPk MUSS mit — ein
                    // offline NEU angelegtes (``new``) WorkItem bleibt beim Re-Edit
                    // ``new`` und replayt via /workitems/new/, das ``client`` als
                    // Pflichtfeld braucht (sonst 422-Schleife). Zusaetzlich haengt
                    // das Overlay (r.clientPk === pk) an diesem Feld.
                    const record = await window.offlineEdit.markWorkItemModified(wi.pk, this.workItemDetailData(), {
                        clientPk: this._pk,
                        expectedUpdatedAt: wi.updated_at || "",
                        canEdit: wi.can_edit === true,
                    });
                    this.lastSyncPk = wi.pk;
                    this._setEditingWorkItem(null);
                    this.wiValues = {};
                    this.clearWorkItemDetails();
                    await this.load();
                    if (record.localStatus === "dead") return;
                    if (navigator.onLine && window.offlineEdit.replayModifiedEvent) {
                        const result = await this._replayExclusive(record);
                        this._reflectReplay(result);
                        await this._reconcile();
                    } else {
                        this.lastSyncResult = "pending";
                    }
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-viewer] saveEditWorkItem", e);
                    this.wiError = (document.body.dataset.i18nSaveFailed || "Die Änderung konnte nicht gespeichert werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.saving = false;
                }
            },
            _reflectReplay(result) {
                const status = result && result.status;
                if (status === "synced") this.lastSyncResult = "synced";
                else if (status === "conflict") this.lastSyncResult = "conflict";
                else if (status === "auth-pending") {
                    // The shared authentication notice explains why replay is paused.
                    if (this.lastSyncResult !== "discarded") this.lastSyncResult = "auth-pending";
                }
                else if (status === "invalid") {
                    // Refs #1111: Server-Validierung fehlgeschlagen — Edit bleibt
                    // offen, Feldfehler anzeigen statt still als "synced" zu werten.
                    this.editError = this._formatReplayErrors(result && result.errors);
                    this.lastSyncResult = "invalid";
                } else if (status === "offline" || status === "network-error" || status === "no-key") {
                    // Refs #2385: a revocation that arrived during this
                    // replay (_checkRevocationDiscarded, Refs #2382) has
                    // already fully purged the person — this transient sync
                    // result must not overwrite the "discarded" state with
                    // the misleading "pending" again.
                    if (this.lastSyncResult !== "discarded") this.lastSyncResult = "pending";
                } else if (status === "revoked") {
                    // Refs #1351/#1385 (M8/Task 4): 403 beim Edit-Replay — kein
                    // transienter Fehler, sondern eine Ablehnung (Rechte/Sitzung).
                    // Ein 404/410-"revoked" gibt es seit #1384 nicht mehr (das
                    // Edit wird stattdessen "dead" mit deadReason "not-found");
                    // ein 403 purgt seit #1354 nicht mehr (kann Rate-Limit-/
                    // Proxy-Rauschen sein) — der Edit bleibt lokal erhalten,
                    // eigener erklärender Text statt des generischen showError.
                    this.lastSyncResult = "revoked";
                } else if (status === "dead") {
                    // Refs #1351 (M1): 404/410-Replay — das Edit-/Create-Ziel
                    // existiert serverseitig dauerhaft nicht mehr. Anders als
                    // "error" wird ein dead-Result NICHT automatisch erneut
                    // versucht (nur manuell ueber die Konflikt-/Dead-Letter-
                    // Liste). Eigener Zweig statt des irrefuehrenden generischen
                    // "wird spaeter erneut versucht"-Textes.
                    this.lastSyncResult = "dead";
                    this.lastDeadReasonText =
                        result.deadReason === "not-found" ? "" : this._deadReasonText[result.deadReason] || "";
                } else {
                    // error: transienter Replay-Fehler (5xx/429) — nicht
                    // synchronisiert, Edit bleibt erhalten.
                    this.lastSyncResult = "error";
                }
            },
            _formatReplayErrors(errors) {
                if (!errors || typeof errors !== "object") return (document.body.dataset.i18nInvalidInput || "Eingabe ungültig.");
                const parts = [];
                for (const key of Object.keys(errors)) {
                    const list = errors[key];
                    if (Array.isArray(list)) {
                        parts.push(list.map((e) => (e && e.message) || String(e)).join(" "));
                    } else if (list) {
                        parts.push(String(list));
                    }
                }
                return parts.join(" ") || (document.body.dataset.i18nInvalidInput || "Eingabe ungültig.");
            },
            // Refs #2528, #1351: check revocations inside the same origin-wide
            // lock as this direct replay; no earlier run can authorize it.
            async _replayExclusive(record) {
                const replay = async () => {
                    let currentRecord;
                    try {
                        const result = await window.offlineStore?.applyClientRevocations?.();
                        if (result?.status === "auth-pending") return result;
                        if (result?.status !== "ok") return { status: "network-error" };
                        // Applying the fresh list may have purged the captured record.
                        currentRecord = await window.offlineStore.getOfflineEvent(record.pk);
                        if (!currentRecord) return { status: "network-error" };
                    } catch (_e) {
                        return { status: "network-error" };
                    }
                    return window.offlineEdit.replayModifiedEvent(currentRecord);
                };
                if (window.syncOrchestrator && window.syncOrchestrator.runExclusive) {
                    return window.syncOrchestrator.runExclusive(replay);
                }
                return replay();
            },
            // After a replay round, compare the stored copy with the server and
            // render again. The refresh also runs while unsent or conflicting
            // records wait; it keeps them (Refs #3316). A person removed in another
            // tab stays removed (Refs #3358).
            async _reconcile(loadOptions) {
                try {
                    if (
                        navigator.onLine &&
                        window.offlineStore &&
                        window.offlineStore.revalidateCachedClient
                    ) {
                        await window.offlineStore.revalidateCachedClient(this._pk, { storedOnly: true });
                    }
                } catch (_e) {
                    /* fail-open: Cache behalten */
                }
                await this.load(loadOptions);
            },
            async _onCountChange() {
                // Reentrancy-Schutz: nicht mitten in einem load() neu starten.
                if (this.loading) return;
                await this._reconcile({ keepForeignDraft: true });
            },
            // Refs #2382: das Ereignis nennt aus Datensparsamkeit keine
            // Personen mehr (siehe offline-revocations.js) — ob die gerade
            // offene Person betroffen ist, prueft diese Ansicht daher selbst
            // lokal in IndexedDB nach (_checkRevocationDiscarded), statt einer
            // mitgelieferten pk-Liste zu vertrauen.
            // Reentrancy: laeuft bereits ein load(), wird die Nachpruefung nur
            // vorgemerkt — load() holt sie in seinem finally-Zweig garantiert
            // nach, das einmalige Signal geht so nie verloren.
            async _onRevocationsApplied() {
                if (!this._pk) return;
                if (this.loading) {
                    this._revocationCheckPending = true;
                    return;
                }
                await this._checkRevocationDiscarded();
            },
            // Prueft, ob die gerade offene Person noch im lokalen Bestand ist.
            // Fehlt sie (offline-revocations.js purgt vollstaendig, bevor das
            // Ereignis feuert), war sie die widerrufene Person: eigener
            // "verworfen"-Zustand statt eines erneuten Netzverkehrs (die
            // Person ist bereits vollstaendig geloescht, revalidateCachedClient
            // wie in _reconcile waere unnoetig) plus Neuaufbau per load(). Ist
            // sie noch da, war eine ANDERE Person betroffen — unveraendert.
            async _checkRevocationDiscarded() {
                if (!this._pk || !window.offlineClient) return;
                let cached = null;
                try {
                    cached = await window.offlineClient.getOfflineClient(this._pk);
                } catch (_e) {
                    cached = null;
                }
                if (cached) return;
                this.lastSyncResult = "discarded";
                await this.load();
            },
        }, { fields: "taskFields", values: "taskValues", prefix: "offline-wi-detail-input-" }));
    });
})();
