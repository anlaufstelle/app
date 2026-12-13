/*
 * Alpine-Komponenten fuer die pk-losen Offline-Create-Shells:
 *   - offlineEventCreate     (Event,    /events/new/,    Refs #1521)
 *   - offlineWorkItemCreate  (WorkItem, /workitems/new/ and /workitems/<pk>/edit/)
 * Beide unter #1499. Auf Alpine.data() registriert fuer den
 * @alpinejs/csp-Build (Refs #672).
 *
 * Der Service Worker serviert die Shells offline IN-PLACE an ihren
 * kanonischen URLs. Beide Komponenten lesen das PERSONENLOSE
 * Facility-Meta-Bundle (getOfflineFacility: DocumentTypes/Feld-Schema/
 * assignable_users) und die bereits offline mitgenommenen Personen
 * (listOfflineClientsDetailed) aus IndexedDB und legen via markEventNew /
 * markWorkItemNew (offline-edit.js) einen neuen Eintrag in die Offline-Queue.
 * KEIN Online-Dispatch hier — der Startup-Drain repliziert beim naechsten
 * Online-Kontakt.
 *
 * Die reinen Feld-Helfer (Event) stammen aus offline-form-fields.js
 * (window.offlineFormFields); der geteilte Event-Feld-Loop lebt im Partial
 * _offline_event_fields.html, der WorkItem-Feld-Loop im bestehenden
 * _offline_workitem_fields.html (beide auch von offline_detail.html includet).
 */
(function () {
    "use strict";

    // Refs #1521: geordnete Kontaktstufen (niedrig -> hoch). Wert-Spiegel von
    // core.services.events.CONTACT_STAGE_ORDER (== Client.ContactStage-Werte);
    // die Divergenz zu CONTACT_STAGE_CHOICES ist serverseitig nur kommentiert.
    // Der Vorfilter ist WEICH — die harte Durchsetzung bleibt der Server
    // (_validate_contact_stage -> 422 beim Replay).
    const CONTACT_STAGE_ORDER = ["identified", "qualified"];

    // Numerischer Index einer Kontaktstufe (hoeher = qualifizierter); -1 fuer
    // unbekannt/leer. Spiegel von services.events.stage_index.
    function _stageIndex(stage) {
        return CONTACT_STAGE_ORDER.indexOf(stage);
    }

    // Refs #1828: Die frueheren Spiegel-Helfer von offline-client-view.js
    // (_nowLocalInput/_fileNote/_todayInput/_maxWorkItemDateInput/
    // _emptyWorkItemValues/_workItemFormData) leben jetzt genau einmal in
    // offline-form-fields.js (window.offlineFormFields) — beide
    // Create-Templates laden die Datei vor diesem Modul.
    const saveResultState = {
        lastSavedPk: "",
        syncWaiting: true,
        syncConfirmed: false,
        syncProblem: false,
        trackWrite(record) {
            this.lastSavedPk = record?.pk || "";
            this.syncWaiting = true;
            this.syncConfirmed = false;
            this.syncProblem = false;
        },
        onWriteResult(event) {
            const result = event.detail;
            if (!result || !this.lastSavedPk || result.pk !== this.lastSavedPk) return;
            this.syncConfirmed = result.status === "synced";
            this.syncProblem = ["conflict", "dead", "revoked"].includes(result.status);
            this.syncWaiting = !this.syncConfirmed && !this.syncProblem;
        },
    };

    document.addEventListener("alpine:init", () => {
        Alpine.data("offlineEventCreate", () => ({
            ...saveResultState,
            loading: true,
            // Facility-Meta-Bundle (getOfflineFacility) bzw. null, wenn nicht
            // vorbereitet/abgelaufen.
            facility: null,
            // Offline mitgenommene Personen (listOfflineClientsDetailed).
            clients: [],
            // Auswahl: "" == anonym ("ohne Person"), sonst Klient-pk.
            clientPk: "",
            clientsEnabled: true,
            casePk: "",
            caseOptions: [],
            _caseSelectionGeneration: 0,
            createDocTypePk: "",
            createBillable: false,
            createDocTypeName: "",
            createOccurredAt: "",
            // Feld-Deskriptoren + flache Werte (slug -> value) fuer den Loop.
            editFields: [],
            editValues: {},
            editError: "",
            dstError: "",
            showDstFold: false,
            occurredAtFold: "",
            saving: false,
            saved: false,
            savedAndContinuing: false,

            async init() {
                this.createOccurredAt = window.offlineFormFields.nowLocalInput();
                try {
                    // Refs #1524 (#1499): Auf die eager Krypto-Hydration
                    // warten, BEVOR aus dem verschluesselten Store gelesen wird.
                    // Ohne dieses await liest der Kalt-Offline-Shell-Load das
                    // Facility-Bundle waehrend die IndexedDB-Schluessel-Hydration
                    // (crypto.js `initialLoad`) noch laeuft → TRANSIENT-Decrypt →
                    // null → faelschlich der "nicht vorbereitet"-Edge-Fallback,
                    // obwohl das Bundle gecacht ist. Spiegel von
                    // offline-client-view.js `load()`.
                    await window.crypto_session?.awaitReady?.();
                    const store = window.offlineStore;
                    if (store && store.getOfflineFacility) {
                        this.facility = await store.getOfflineFacility();
                    }
                    this.clientsEnabled = await store?.allowsCachedClients?.() ?? true;
                    if (this.clientsEnabled && store && store.listOfflineClientsDetailed) {
                        this.clients = (await store.listOfflineClientsDetailed()) || [];
                    }
                    const params = new URLSearchParams(location.search);
                    const requestedType = params.get("document_type");
                    if (this.documentTypeOptions.some((type) => type.value === requestedType)) {
                        this.createDocTypePk = requestedType;
                        this.onCreateDocTypeChange();
                    }
                    const client = params.get("client");
                    if (this.clientOptions.some((record) => record.value === client)) {
                        this.clientPk = client;
                        await this.onClientChange();
                    }
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-create] init", e);
                }
                this.loading = false;
            },

            // ── Sichtbarkeit ────────────────────────────────────────────────
            get hasDocumentTypes() {
                return this.documentTypeOptions.length > 0;
            },
            get showUnavailable() {
                return !this.loading && !this.saved && !this.hasDocumentTypes;
            },
            get showForm() {
                return !this.loading && !this.saved && this.hasDocumentTypes;
            },

            // ── Katalog ─────────────────────────────────────────────────────
            get documentTypeOptions() {
                const dts = (this.facility && this.facility.documentTypes) || [];
                // Refs #1397: nur AKTIVE Typen zur Erfassung anbieten; ``!== false``
                // bleibt tolerant gegen aeltere Bundles ohne ``is_active``.
                return dts
                    .filter((d) => d.is_active !== false)
                    .map((d) => ({ value: d.pk, label: d.name }));
            },
            _findDocType(pk) {
                const dts = (this.facility && this.facility.documentTypes) || [];
                return dts.find((d) => d.pk === pk) || null;
            },

            // ── Kontaktstufen-Vorfilter (weich) ─────────────────────────────
            get _requiredStageIndex() {
                const dt = this._findDocType(this.createDocTypePk);
                const stage = (dt && dt.min_contact_stage) || "";
                return stage ? _stageIndex(stage) : -1;
            },
            // "ohne Person" ist gesperrt, sobald der Typ eine Mindeststufe fordert.
            get anonymousBlocked() {
                return this._requiredStageIndex >= 0;
            },
            get showSaveAndNext() {
                return Boolean(this.createDocTypePk) && !this.anonymousBlocked;
            },
            get showBillable() {
                return Boolean(this.createDocTypePk) && Boolean(this.facility?.features?.includes("time_budget"));
            },

            get clientOptions() {
                const req = this._requiredStageIndex;
                return (this.clients || [])
                    .filter((c) => req < 0 || _stageIndex(c.contactStage) >= req)
                    .map((c) => ({ value: c.pk, label: c.pseudonym || c.pk }));
            },

            async onClientChange() {
                const generation = ++this._caseSelectionGeneration;
                this.caseOptions = [];
                this.casePk = "";
                const facility = this.facility;
                if (!this.clientPk || (facility?.navigation?.case_modules && !facility.features?.includes("cases"))) return;
                try {
                    const cached = await window.offlineStore?.getOfflineClient?.(this.clientPk);
                    if (generation !== this._caseSelectionGeneration) return;
                    this.caseOptions = (cached?.cases || [])
                        .filter((record) => record.status === "open" && record.title && !record.active_legal_hold)
                        .map((record) => ({value: record.pk, label: record.title}));
                } catch (_error) {
                    // A missing cached dossier cannot authorize a case selection.
                }
            },

            onCreateDocTypeChange() {
                this.editError = "";
                const dt = this._findDocType(this.createDocTypePk);
                this.createDocTypeName = dt ? dt.name : "";
                this.createBillable = Boolean(dt?.default_billable);
                const details = window.offlineFormFields.emptyDetails(dt);
                this.editFields = details.fields;
                this.editValues = details.values;
                // Eine jetzt (Kontaktstufe) nicht mehr waehlbare Personwahl
                // zuruecksetzen — weiche UX, kein stiller Zwang.
                if (this.clientPk && !this.clientOptions.some((o) => o.value === this.clientPk)) {
                    this.clientPk = "";
                    void this.onClientChange();
                }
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

            async saveCreate(event) {
                if (window.appDateFields && !window.appDateFields.validate(this.$el)) return;
                if (this.saving) return;
                this.editError = "";
                this.dstError = "";
                this.savedAndContinuing = false;
                this.saving = true;
                try {
                    if (!window.offlineEdit || !window.offlineEdit.markEventNew) {
                        this.editError = (document.body.dataset.i18nCreateUnavailable || "Offline-Erfassung nicht verfügbar.");
                        return;
                    }
                    if (!window.offlineFormFields.checkEventWallClock(this, '[data-testid="offline-event-create-occurred-at"]')) return;
                    if (!this.createDocTypePk) {
                        this.editError = (document.body.dataset.i18nSelectType || "Bitte einen Dokumentationstyp wählen.");
                        return;
                    }
                    // Weicher Vorfilter: Typ mit Mindeststufe braucht eine Person
                    // (Server lehnt anonym sonst mit 422 ab).
                    if (this.anonymousBlocked && !this.clientPk) {
                        this.editError = (document.body.dataset.i18nPersonRequired || "Dieser Dokumentationstyp erfordert eine zugeordnete Person.");
                        return;
                    }
                    // FILE-Felder sind offline nicht erfassbar (kein Blob im
                    // Cache) -- buildFormData ueberspringt sie (Refs #1519).
                    const formData = window.offlineFormFields.buildFormData(this.editFields, this.editValues);
                    if (this.showBillable) formData._is_billable = this.createBillable;
                    const record = await window.offlineEdit.markEventNew(
                        this.clientPk || "",
                        this.createDocTypePk,
                        formData,
                        {
                            occurredAt: this.createOccurredAt || "",
                            ...(this.occurredAtFold ? {occurredAtFold: this.occurredAtFold} : {}),
                            documentTypeName: this.createDocTypeName || "",
                            ...(this.caseOptions.some((item) => item.value === this.casePk) ? {casePk: this.casePk} : {}),
                        }
                    );
                    // KEIN Online-Dispatch hier: der Startup-Drain/Sync-
                    // Sync-Orchestrator repliziert beim naechsten Online-Kontakt.
                    if (event?.submitter?.value === "next" && !this.anonymousBlocked) {
                        const documentType = this.createDocTypePk;
                        this.reset();
                        this.createDocTypePk = documentType;
                        this.onCreateDocTypeChange();
                        this.savedAndContinuing = true;
                    } else {
                        this.saved = true;
                    }
                    this.trackWrite(record);
                    if (navigator.onLine) window.syncOrchestrator?.requestSync?.("offline-form");
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-create] saveCreate", e);
                    this.editError = (document.body.dataset.i18nEntryFailed || "Der Eintrag konnte nicht erfasst werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.saving = false;
                }
            },

            reset() {
                this.saved = false;
                this.savedAndContinuing = false;
                this.showDstFold = false;
                this.occurredAtFold = "";
                this.editError = "";
                this.dstError = "";
                this.clientPk = "";
                void this.onClientChange();
                this.createDocTypePk = "";
                this.createBillable = false;
                this.createDocTypeName = "";
                this.editFields = [];
                this.editValues = {};
                this.createOccurredAt = window.offlineFormFields.nowLocalInput();
            },
        }));

        // ── Refs #1522: pk-lose WorkItem-Create-Shell ───────────────────────
        // Spiegel von offlineEventCreate fuer den WorkItem-Track. STAFF+-GATE:
        // das personenlose Facility-Bundle liefert `assignableUsers` NUR fuer
        // Staff+ (Assistenz bekommt []). canCreateWorkItem = assignableUsers>0
        // ist damit der Bundle-Level-Staff+-Marker — bei leerem Roster wird die
        // GESAMTE Form ausgeblendet (Assistenz-Hinweis), weil ein trotzdem
        // gequeuetes Assistant-WorkItem gegen den StaffRequiredMixin-Create-View
        // zu 403 "revoked" replayt (Risiko #7 der Design-Spec).
        Alpine.data("offlineWorkItemCreate", () => ({
            ...saveResultState,
            editPk: window.URL_PATTERNS?.WORKITEM_EDIT.test(window.location.pathname)
                ? window.location.pathname.split("/")[2].toLowerCase()
                : "",
            workitem: null,
            moduleDisabled: false,
            clientRoster: [],
            requestedClientBlocked: false,
            requestedClientHeld: false,
            loading: true,
            // Facility-Meta-Bundle (getOfflineFacility) bzw. null, wenn nicht
            // vorbereitet/abgelaufen.
            facility: null,
            // Offline mitgenommene Personen (listOfflineClientsDetailed).
            clients: [],
            // Auswahl: "" == Standalone ("ohne Person"), sonst Klient-pk.
            // WorkItems kennen keine Kontaktstufen-Anforderung — "ohne Person"
            // ist immer erlaubt (kein DocType-Vorfilter wie bei Events).
            clientPk: "",
            clientsEnabled: true,
            // WorkItemForm-Felder flach (Feldnamen wie im Server-Form); das
            // geteilte Partial _offline_workitem_fields.html bindet an wiValues.*.
            wiValues: {},
            workitemDocumentType: "",
            workitemTypeMissing: false,
            editFields: [],
            editValues: {},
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
            // HTML5-Datumsgrenzen (heute / 31.12. Folgejahr), spiegeln
            // WorkItemForm.min_workitem_date/max_workitem_date. Server-clean()
            // bleibt Autoritaet (422 beim Replay -> graceful).
            wiDateMin: "",
            wiDateMax: "",
            wiDueMin: "",
            wiRemindMin: "",
            saving: false,
            saved: false,

            async init() {
                this.wiDateMin = window.offlineFormFields.todayInput();
                this.wiDateMax = window.offlineFormFields.maxWorkItemDateInput();
                this.wiDueMin = this.wiDateMin;
                this.wiRemindMin = this.wiDateMin;
                this.wiValues = window.offlineFormFields.emptyWorkItemValues();
                if (this.editing && this.$el?.dataset.wiEditTitle) {
                    document.title = this.$el.dataset.wiEditTitle;
                }
                const client = this.requestedClient;
                this.requestedClientBlocked = this.creating && Boolean(client);
                try {
                    // Refs #1524 (#1499): siehe offlineEventCreate.init —
                    // erst auf die Krypto-Hydration warten, dann lesen (sonst
                    // zeigt der Kalt-Offline-WorkItem-Shell-Load faelschlich den
                    // Unavailable-Fallback statt Form bzw. Assistenz-Gate).
                    await window.crypto_session?.awaitReady?.();
                    const store = window.offlineStore;
                    if (store && store.getOfflineFacility) {
                        this.facility = await store.getOfflineFacility();
                    }
                    this.clientsEnabled = await store?.allowsCachedClients?.() ?? true;
                    if (this.creating && this.workitemDocumentTypes.length === 1) {
                        this.workitemDocumentType = this.workitemDocumentTypes[0].pk;
                        this.onWorkitemTypeChange();
                    }
                    this.moduleDisabled = Array.isArray(this.facility?.features) && !this.facility.features.includes("workitems");
                    if (this.moduleDisabled) {
                        this.loading = false;
                        return;
                    }
                    if (this.editing) {
                        const rows = await store?.listOfflineWorkItemsAggregated();
                        this.workitem = rows?.find(row => row.pk === this.editPk) || null;
                        if (this.workitem) {
                            this.prefillEdit();
                            if (this.workitem.clientPk && !this.facility?.assignableUsers?.length) {
                                const localClient = await store.getOfflineClient?.(this.workitem.clientPk);
                                this.clientRoster = localClient?.assignableUsers || [];
                            }
                        }
                    } else {
                        const people = this.clientsEnabled ? await store?.listOfflineClientsDetailed?.() ?? [] : [];
                        this.clients = people.filter(row => row.can_create_workitem !== false && !row.workitems_held);
                        // Keep a bookmarked task attached to the requested person.
                        const requested = people.find(row => row.pk === client);
                        this.requestedClientHeld = this.canCreateWorkItem && requested?.workitems_held === true;
                        if (this.clients.includes(requested)) {
                            this.requestedClientBlocked = false;
                            this.clientPk = client;
                        }
                    }
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-create] init workitem", e);
                }
                this.loading = false;
            },

            get showClientPicker() {
                return this.creating && this.clientsEnabled;
            },
            get requestedClient() {
                return new URLSearchParams(location.search).get("client") || "";
            },
            get onlineCreateHref() {
                const client = this.requestedClient;
                return client ? `/workitems/new/?${new URLSearchParams({ client })}` : "/workitems/new/";
            },

            get workitemDocumentTypes() {
                return this.facility?.workitemDocumentTypes || [];
            },
            get showWorkitemDocumentType() {
                return this.creating && this.workitemDocumentTypes.length > 0;
            },
            // The missing type is reported in the form error line; the choice points to it.
            get workitemTypeErrorId() {
                return this.workitemTypeMissing ? "offline-workitem-create-error" : null;
            },
            onWorkitemTypeChange() {
                this.wiError = "";
                this.workitemTypeMissing = false;
                const selected = this.workitemDocumentTypes.find((type) => type.pk === this.workitemDocumentType);
                const details = window.offlineFormFields.emptyDetails(selected);
                this.editFields = details.fields;
                this.editValues = details.values;
            },
            validateTaskDetails() {
                this.workitemTypeMissing = this.showWorkitemDocumentType && !this.workitemDocumentType;
                if (this.workitemTypeMissing) {
                    this.wiError = document.body.dataset.i18nSelectType;
                    this.$el.querySelector("[data-offline-workitem-document-type]")?.focus();
                    return false;
                }
                for (const field of this.editFields) {
                    if (!field.isRequired || (!field.isFile && field.value?.length !== 0 && field.value)) {
                        field.error = "";
                        continue;
                    }
                    field.error = field.isFile
                        ? this.$root?.dataset.wiFileRequired || "Bitte online speichern."
                        : this.$root?.dataset.wiFieldRequired || "Dieses Feld ist erforderlich.";
                }
                const firstError = this.editFields.find((field) => field.error);
                if (!firstError) return true;
                this.$el.querySelector("[data-testid='offline-create-input-" + CSS.escape(firstError.slug) + "']")?.focus();
                return false;
            },

            get editing() {
                return Boolean(this.editPk);
            },
            get creating() {
                return !this.editing;
            },
            get backUrl() {
                try {
                    const back = new URL(new URLSearchParams(location.search).get("back") || "", location.origin);
                    if (back.origin === location.origin && back.pathname === "/workitems/") {
                        return back.pathname + back.search;
                    }
                } catch (_e) {
                    // Fall back to the inbox if the return address is invalid.
                }
                return "/workitems/";
            },
            prefillEdit() {
                const task = this.workitem;
                const dueDate = task.due_date?.slice(0, 10) || "";
                const remindAt = task.remind_at?.slice(0, 10) || "";
                this.wiValues = {
                    item_type: task.item_type || "task",
                    title: task.title || "",
                    priority: task.priority || "normal",
                    due_date: dueDate,
                    due_time: task.due_time?.slice(0, 5) || "",
                    remind_at: remindAt,
                    recurrence: task.recurrence || "none",
                    assigned_to: task.assigned_to_pk || "",
                };
                this.wiDueMin = dueDate && dueDate < this.wiDateMin ? dueDate : this.wiDateMin;
                this.wiRemindMin = remindAt && remindAt < this.wiDateMin ? remindAt : this.wiDateMin;
                this.wiDateMax = [this.wiDateMax, dueDate, remindAt].sort().at(-1);
            },

            // ── Staff+-Gate ─────────────────────────────────────────────────
            // Zuweisbare Nutzer:innen fuers assigned_to-Dropdown (Partial bindet
            // an assignableUsers). Nur fuer Staff+ befuellt — leer bei Assistenz.
            get assignableUsers() {
                const users = this.facility?.assignableUsers?.length ? this.facility.assignableUsers : this.clientRoster;
                const assigned = this.workitem?.assigned_to_pk;
                return assigned && !users.some(user => user.pk === assigned)
                    ? [...users, { pk: assigned, name: this.$el.dataset.wiCurrentAssignment }]
                    : users;
            },
            // Bundle-Level-Staff+-Marker (s. Kopf-Kommentar).
            get canCreateWorkItem() {
                return this.assignableUsers.length > 0;
            },
            get hasFacility() {
                return this.facility !== null;
            },

            // ── Sichtbarkeit ────────────────────────────────────────────────
            // Kein Bundle offline vorhanden -> Edge-Fallback (einmal online
            // oeffnen). Unterscheidet sich absichtlich vom Assistenz-Gate:
            // dort IST ein Bundle da, es fehlt nur die Staff+-Berechtigung.
            get showUnavailable() {
                return !this.moduleDisabled && !this.loading && !this.saved && (
                    !(this.editing ? this.workitem : this.hasFacility) ||
                    (this.canCreateWorkItem && this.requestedClientBlocked && !this.requestedClientHeld)
                );
            },
            get showAssistantGate() {
                return !this.moduleDisabled && !this.loading && !this.saved && !this.protectedRecord &&
                    !this.showUnavailable && !this.showForm;
            },
            get showForm() {
                return !this.moduleDisabled && !this.loading && !this.saved && !this.requestedClientBlocked &&
                    (this.editing ? this.canEditWorkItem : this.canCreateWorkItem);
            },
            get canEditWorkItem() {
                const task = this.workitem;
                return task?.can_edit === true && !task.active_legal_hold && !task.statusChange &&
                    !["conflict", "dead"].includes(task.localStatus);
            },
            get showConflictLink() {
                return this.workitem?.statusChange || ["conflict", "dead"].includes(this.workitem?.localStatus);
            },
            get protectedRecord() {
                return this.requestedClientHeld || this.workitem?.active_legal_hold === true;
            },
            get editForbidden() {
                return this.editing && (this.protectedRecord || this.workitem?.can_edit !== true);
            },

            // ── Person-Picker ───────────────────────────────────────────────
            get clientOptions() {
                return (this.clients || []).map((c) => ({ value: c.pk, label: c.pseudonym || c.pk }));
            },

            async saveCreate() {
                if (window.appDateFields && !window.appDateFields.validate(this.$el)) return;
                if (this.moduleDisabled || this.saving || this.requestedClientBlocked || (this.editing && !this.showForm)) return;
                this.saving = true;
                // The type choice points to the error line, so both are cleared together.
                this.wiError = "";
                this.workitemTypeMissing = false;
                try {
                    if (!window.offlineEdit) {
                        this.wiError = (document.body.dataset.i18nCreateUnavailable || "Offline-Erfassung nicht verfügbar.");
                        return;
                    }
                    if (!this.validateWorkItem() || !this.validateTaskDetails()) {
                        this.saved = false;
                        return;
                    }
                    // clientPk leer == Standalone (WorkItemForm.client ist
                    // optional; replayNewWorkItem laesst `client` dann weg).
                    // KEIN Online-Dispatch hier: der Startup-Drain repliziert
                    // beim naechsten Online-Kontakt.
                    const values = {
                        ...window.offlineFormFields.workItemFormData(this.wiValues),
                        ...(this.showWorkitemDocumentType ? {
                            ...window.offlineFormFields.buildFormData(this.editFields, this.editValues),
                            document_type: this.workitemDocumentType,
                        } : {}),
                    };
                    let record;
                    if (this.editing) {
                        const task = this.workitem;
                        record = await window.offlineEdit.markWorkItemModified(task.pk, values, {
                            clientPk: task.clientPk || "",
                            expectedUpdatedAt: task.updated_at || "",
                            canEdit: true,
                        });
                    } else {
                        record = await window.offlineEdit.markWorkItemNew(this.clientPk || "", values);
                    }
                    this.trackWrite(record);
                    this.saved = true;
                    if (navigator.onLine) window.syncOrchestrator?.requestSync?.("offline-form");
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-create] saveCreate workitem", e);
                    this.wiError = (document.body.dataset.i18nEntryFailed || "Der Eintrag konnte nicht erfasst werden. Bitte versuchen Sie es erneut.");
                } finally {
                    this.saving = false;
                }
            },

            reset() {
                this.saved = false;
                this.wiValidationActive = false;
                this.wiError = "";
                this.workitemTypeMissing = false;
                this.clientPk = "";
                this.wiValues = window.offlineFormFields.emptyWorkItemValues();
                this.workitemDocumentType = this.workitemDocumentTypes.length === 1 ? this.workitemDocumentTypes[0].pk : "";
                this.onWorkitemTypeChange();
                this.wiDueMin = this.wiDateMin;
                this.wiRemindMin = this.wiDateMin;
            },
        }));
    });
})();
