/*
 * Reine (this-freie) Helfer fuer die Offline-Erfassung/-Bearbeitung von
 * Ereignis-Formularfeldern -- Refs #1519 (W1-C, #1499).
 *
 * PURE Extraktion aus offline-client-view.js (verhaltensneutral): die
 * einzige this-Abhaengigkeit der urspruenglichen `_fieldDescriptor`-Methode
 * (`this._fileNote`) wandert als dritter Parameter herein -- `_fileNote`
 * selbst nutzte `this` nie und wird hier unveraendert durchgereicht. Kein
 * Alpine.data()-Bestandteil, nur ein window-Export (CSP-konform, analog
 * csrf-utils.js/url-patterns.js).
 *
 * Refs #1828: zusaetzlich das Zuhause der frueheren Spiegel-Paare aus
 * offline-client-view.js und offline-create.js -- Datums-Input-Helfer
 * (nowLocalInput/todayInput/maxWorkItemDateInput), WorkItem-Form-Helfer
 * (emptyWorkItemValues/workItemFormData) und der Datei-Marker-Text
 * (fileNote). Templates, die einen der Konsumenten laden, laden diese
 * Datei davor.
 *
 * Steht (Refs #1499) im Service-Worker-APP_SHELL (s. sw.js). Der
 * zugehoerige CACHE_NAME-Bump liegt gesammelt in GENAU EINEM Commit
 * fuer die ganze Reihe -- nicht einer pro Datei.
 */
(function () {
    "use strict";

    // Read own descriptors: reactive proxies intercept `hasOwnProperty` lookups (Refs #2520).
    function getFieldValue(data, slug) {
        const property = data && Object.getOwnPropertyDescriptor(data, slug);
        return property && Object.hasOwn(property, "value") ? property.value : property?.get?.call(data);
    }

    // Keep slug lookups in JavaScript; Alpine CSP binds the fixed `value` property (Refs #2520).
    function bindFieldValue(field, values) {
        Object.defineProperty(field, "value", {
            enumerable: true,
            get() {
                return getFieldValue(values, field.slug);
            },
            set(value) {
                values[field.slug] = value;
            },
        });
        return field;
    }

    function linkHref(value) {
        if (
            typeof value !== "string" || value.length > 2048
            || !/^https?:\/\/[^/?#]/i.test(value)
            || /[\s\\\x00-\x1f\x7f]/.test(value)
        ) return null;
        try {
            const { hostname } = new URL(value);
            if (hostname.includes(".") || hostname.startsWith("[") || hostname === "localhost") return value;
        } catch {
            return null;
        }
        return null;
    }

    // Refs #1519: 1:1 aus offline-client-view.js `_fieldDescriptor(f, ev)`
    // extrahiert. `fileNote` ersetzt `this._fileNote` (dritter Parameter).
    function fieldDescriptor(f, ev, fileNote) {
        const t = f.field_type;
        const isFile = t === "file";
        const cur = getFieldValue(ev.data_fields, f.slug) ?? null;
        return {
            slug: f.slug,
            name: f.name,
            fieldType: t,
            helpText: f.help_text || "",
            error: "",
            isRequired: Boolean(f.is_required),
            options: f.options || [],
            isFile: isFile,
            fileNote: isFile ? fileNote(cur) : "",
            isTextarea: t === "textarea",
            isBoolean: t === "boolean",
            isSelect: t === "select",
            isMultiSelect: t === "multi_select",
            isPlainInput: ["text", "number", "date", "time", "link"].includes(t),
            inputStep: t === "time" ? "1" : null,
            inputType: t === "link" ? "url" : ["number", "date", "time"].includes(t) ? t : "text",
            inputPattern: t === "link" ? "[Hh][Tt][Tt][Pp][Ss]?://[^\\/?#\\s]\\S*" : null,
            minValue: t === "number" && f.min_value !== null && f.min_value !== undefined ? f.min_value : null,
            maxValue: t === "number" && f.max_value !== null && f.max_value !== undefined ? f.max_value : null,
            // Refs #2783: the slug keys the measurement; null keeps the attribute off the input.
            stopwatch: t === "number" && f.stopwatch_enabled ? f.slug : null,
        };
    }

    // Refs #1519: 1:1 aus offline-client-view.js `_initialValue(fieldType,
    // current)` extrahiert -- war bereits pure (kein this).
    function initialValue(fieldType, current) {
        if (fieldType === "boolean") {
            // "on" comes from a form filled online and stored on the device (Refs #3350).
            return current === true || ["true", "1", "on"].includes(current);
        }
        if (fieldType === "multi_select") {
            if (Array.isArray(current)) return current.slice();
            if (current === null || current === undefined || current === "") return [];
            return [String(current)];
        }
        if (current === null || current === undefined) return "";
        if (fieldType === "select" && Array.isArray(current) && current.length === 1) return String(current[0]);
        // File-Marker o.ae. sind nicht editierbar -> leerer Initialwert.
        if (typeof current === "object") return "";
        return String(current);
    }

    function emptyDetails(documentType) {
        const values = Object.create(null);
        const fields = (documentType?.fields || []).map((field) => {
            const descriptor = fieldDescriptor(field, {data_fields: {}}, fileNote);
            if (!descriptor.isFile) {
                values[field.slug] = initialValue(field.field_type, null);
            }
            return bindFieldValue(descriptor, values);
        });
        return {fields, values};
    }

    // Refs #1519: 1:1 aus der skip-isFile-Schleife in offline-client-view.js
    // `saveCreate()` extrahiert.
    function buildFormData(fields, values) {
        const formData = Object.create(null);
        for (const f of fields) {
            // FILE-Felder sind offline nicht erfassbar (kein Blob im Cache).
            if (f.isFile) continue;
            formData[f.slug] = getFieldValue(values, f.slug);
        }
        return formData;
    }

    // The types behind the values of ``buildFormData``; a field can change its type
    // before the transfer (Refs #3386). They stay beside the values of a contact.
    function fieldTypes(fields) {
        const types = Object.create(null);
        for (const f of fields) if (!f.isFile) types[f.slug] = f.fieldType;
        return types;
    }

    // Refs #1323/#1828: aktueller Zeitpunkt als datetime-local-Wert
    // (YYYY-MM-DDTHH:MM).
    function nowLocalInput() {
        return dateTimeInput(new Date());
    }

    // Refs #2545: Django CharField(strip=True) uses Python's whitespace set.
    // Keep this table in sync with str.isspace(), including C0 separators but not FEFF.
    const PYTHON_WHITESPACE = "\u0009\u000a\u000b\u000c\u000d\u001c\u001d\u001e\u001f\u0020\u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000";
    const PYTHON_WHITESPACE_SET = new Set(PYTHON_WHITESPACE);

    // Refs #2625: two explicit index scans instead of an end-anchored regex.
    // "[ws]+$" retried every inner whitespace run from each start position,
    // which is quadratic for a long pasted run. Every table entry is a single
    // UTF-16 code unit, so scanning code units is exact.
    function normalizeWorkItemTitle(title) {
        const value = title || "";
        let start = 0;
        let end = value.length;
        while (start < end && PYTHON_WHITESPACE_SET.has(value[start])) start++;
        while (end > start && PYTHON_WHITESPACE_SET.has(value[end - 1])) end--;
        return value.slice(start, end);
    }

    // Refs #1398/#1828: heutiges Datum als date-Input-Wert (YYYY-MM-DD) --
    // untere Datumsschranke fuer WorkItem due_date/remind_at
    // (min_workitem_date).
    function todayInput() {
        return nowLocalInput().slice(0, 10);
    }

    // Refs #1398/#708/#1828: obere Datumsschranke -- 31.12. des Folgejahrs
    // (max_workitem_date). Werte-Spiegel der WorkItemForm.
    function maxWorkItemDateInput(today = todayInput()) {
        return Number(today.slice(0, 4)) + 1 + "-12-31";
    }

    // Only the stored date itself may fall outside the normal range (e.g. a recurring task).
    function workItemFormState(task = {}) {
        const min = todayInput();
        const max = maxWorkItemDateInput(min);
        const due = task.due_date?.slice(0, 10) || "";
        const remind = task.remind_at?.slice(0, 10) || "";
        return {
            wiValues: {
                item_type: task.item_type || "task",
                title: task.title || "",
                priority: task.priority || "normal",
                due_date: due,
                due_time: task.due_time?.slice(0, 5) || "",
                remind_at: remind,
                recurrence: task.recurrence || "none",
                assigned_to: task.assigned_to_pk || "",
            },
            wiDates: {
                min, max,
                dueMin: due && due < min ? due : min,
                dueMax: due > max ? due : max,
                remindMin: remind && remind < min ? remind : min,
                remindMax: remind > max ? remind : max,
            },
        };
    }

    // Refs #1398/#1828: WorkItemForm-Feldnamen 1:1 aus den flachen
    // Komponenten-Werten (der Replay POSTet sie flach an /workitems/new/
    // bzw. /workitems/<pk>/edit/) -- Komponenten-Zustand jenseits der acht
    // Formularfelder bleibt draussen.
    function workItemFormData(wiValues) {
        const formData = {
            item_type: wiValues.item_type,
            title: normalizeWorkItemTitle(wiValues.title),
            priority: wiValues.priority,
            due_date: wiValues.due_date,
            remind_at: wiValues.remind_at,
            recurrence: wiValues.recurrence,
            assigned_to: wiValues.assigned_to,
        };
        // Refs #3179: a record stored before the due time existed carries no
        // such key; omitting it keeps the server's time, while "" clears it.
        if (wiValues.due_time !== undefined && wiValues.due_time !== null) {
            formData.due_time = wiValues.due_time;
        }
        return formData;
    }

    // Refs #2720: lastError only ever holds the JSON the replay wrote
    // (field name -> error codes). Anything else is ignored so neither
    // input values nor server free text can show up here.
    function rejectedFieldsText(lastError) {
        if (typeof lastError !== "string" || !lastError) return "";
        let parsed;
        try {
            parsed = JSON.parse(lastError);
        } catch (_e) {
            return "";
        }
        if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") return "";
        const token = /^[A-Za-z_][A-Za-z0-9_-]*$/;
        const parts = [];
        for (const field of Object.keys(parsed)) {
            const codes = parsed[field];
            if (!token.test(field) || !Array.isArray(codes) || !codes.length) continue;
            if (codes.some((code) => typeof code !== "string" || !token.test(code))) continue;
            parts.push(detailSlug(field) + " (" + codes.join(", ") + ")");
        }
        if (!parts.length) return "";
        return (document.body.dataset.i18nServerRejected || "Vom Server abgelehnt: {fields}").replace("{fields}", parts.join("; "));
    }

    // The fields every task has; a type's field of the same name is sent as "detail_<slug>".
    const TASK_FIELDS = Object.keys(workItemFormData({due_time: ""}));

    function detailName(slug) {
        return TASK_FIELDS.includes(slug) ? "detail_" + slug : slug;
    }

    // An unticked checkbox is ``false``, the same as "not filled in"; the text "false" is input.
    function isFilled(value) {
        // Old drafts can hold a file marker; it is never sent and carries no input.
        if (value && typeof value === "object") return Array.isArray(value) && value.length > 0;
        return ![undefined, null, false].includes(value) && String(value).trim() !== "";
    }

    // The names of the type's values in a stored task, without the task's own fields.
    function detailNames(formData) {
        return Object.keys(formData || {}).filter((name) =>
            name !== "document_type" && !name.startsWith("_") && !TASK_FIELDS.includes(name));
    }

    // Slugs hold no underscores, so no field has such a name and the server always refuses it.
    const PREVIOUS = "__previous";

    // The types the values were entered in, one "<input name>:<field type>" each (Refs #3350).
    const FIELD_TYPES = "_field_types";

    function fieldTypeList(entries) {
        return entries.filter(({type}) => type).map(({name, type}) => name + ":" + type);
    }

    function detailSlug(name) {
        const field = name.replace(/__previous\d*$/, "");
        const own = field.startsWith("detail_") ? field.slice("detail_".length) : "";
        return TASK_FIELDS.includes(own) ? own : field;
    }

    const CHOICE_TYPES = ["select", "multi_select"];
    const PLAIN_TYPES = ["text", "textarea", "link", "number", "date", "time"];

    function isCalendarDate(value) {
        const date = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(value + "T00:00:00Z") : null;
        return date !== null && !Number.isNaN(date.getTime()) && date.toISOString().startsWith(value);
    }

    /*
     * Refs #3350: whether a field of type ``to`` holds a value entered as
     * ``from`` without changing it. A date or a number is text as it stands,
     * but not every text is a number, and a ticked box or an option says
     * nothing without its field. Mirrors ``_carries`` in _json_contracts.py.
     */
    function carriesValue(value, from, to) {
        if (from === to) return true;
        if (!PLAIN_TYPES.includes(from)) return false;
        const text = String(value);
        if (to === "textarea") return true;
        if (to === "text") return !/[\r\n]/.test(text);
        if (from !== "text" && from !== "textarea") return false;
        if (to === "link") return linkHref(text) !== null;
        if (to === "number") return /^(?:0|-?[1-9]\d*)$/.test(text) && Number.isSafeInteger(Number(text));
        if (to === "date") return isCalendarDate(text);
        if (to === "time") return /^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(text);
        return false;
    }

    // The type of a value whose draft does not name it: from before the update.
    function guessedType(value, field) {
        if (value === true) return "boolean";
        if (Array.isArray(value)) return "multi_select";
        if (field?.isBoolean && ["true", "1", "on"].includes(value)) return "boolean";
        const offered = field?.options?.some((option) => option.value === value);
        if (offered) return field.fieldType;
        return /[\r\n]/.test(String(value)) ? "textarea" : "text";
    }

    /*
     * Refs #3386: the entry of a contact draft that its field cannot show any
     * more, because the field has another type now; otherwise null. A draft from
     * before the types were recorded has none; an option that is no longer
     * offered is then no sign of another type, and the server names it.
     */
    function entryOfOtherType(field, value, type) {
        const to = field.fieldType;
        if (field.isFile || !isFilled(value) || type === to) return null;
        const entry = {value, type: type || guessedType(value, field)};
        if (!CHOICE_TYPES.includes(to)) return carriesValue(value, entry.type, to) ? null : entry;
        if (!type && typeof value === "string") return null;
        const fits = CHOICE_TYPES.includes(entry.type) && (to === "multi_select" || [].concat(value).length === 1);
        return fits ? null : entry;
    }

    /*
     * Split the entries of one slug, oldest first, into the value the field
     * shows and the rest. An entry of the field's own type comes first, so a
     * value returns once its type does; otherwise the latest suitable one. Of
     * a selection the options still offered stay, the others go to the rest.
     */
    function placeEntries(field, entries) {
        const typed = entries.map((entry) => ({...entry, type: entry.type || guessedType(entry.value, field)}));
        const to = field.fieldType;
        if (!CHOICE_TYPES.includes(to)) {
            const fits = typed.filter((entry) => carriesValue(entry.value, entry.type, to));
            const chosen = fits.filter((entry) => entry.type === to).pop() || fits.pop();
            return {value: chosen?.value, kept: chosen?.kept, rest: typed.filter((entry) => entry !== chosen)};
        }
        const offered = new Set(field.options.map((option) => option.value));
        const picked = new Set();
        const rest = [];
        let isKept = false;
        for (const entry of typed.reverse()) {
            const options = CHOICE_TYPES.includes(entry.type) ? [].concat(entry.value) : [];
            const kept = options.filter((option) => offered.has(option));
            // A single selection takes one option, never a part of several.
            const takes = to === "multi_select" ? kept : kept.length === 1 && options.length === 1 && !picked.size ? kept : [];
            takes.forEach((option) => picked.add(option));
            if (takes.length) isKept ||= entry.kept;
            const left = takes.length ? options.filter((option) => !takes.includes(option)) : entry.value;
            if (isFilled(left)) rest.unshift({...entry, value: left});
        }
        return {value: to === "multi_select" ? [...picked] : [...picked][0], kept: isKept, rest};
    }

    /*
     * Refs #3350: document type and additional fields of a task that has not
     * been sent yet, shared by the dossier and by the standalone form. The
     * component supplies ``facility``, ``unsentWorkItem`` (whether the open form
     * holds such a task), ``workItemErrorId`` and ``wiError``.
     *
     * A type or field can go away or change its type while a form is open or a
     * task waits. A filled value that no field holds any more is then kept in
     * the draft: the server names it and the person decides. Only a deliberate
     * change of the document type leaves values behind.
     */
    function withWorkItemDetails(component, options = {}) {
        const {fields, values, prefix} = {
            fields: "editFields", values: "editValues", prefix: "offline-create-input-", ...options,
        };

        function show(form, documentType) {
            const details = emptyDetails(documentType);
            details.fields.forEach((field) => {
                const entries = getFieldValue(form._otherDetails, field.slug);
                if (!entries) return;
                const {value, kept, rest} = placeEntries(field, entries);
                if (value !== undefined) details.values[field.slug] = initialValue(field.fieldType, value);
                field.isKept = Boolean(kept);
                // The field exists, but it cannot hold these.
                form._otherDetails[field.slug] = rest.map((entry) => ({...entry, lost: true}));
            });
            for (const entry of Object.values(form._otherDetails).flat()) entry.kept ||= entry.lost;
            form._shownFields = JSON.stringify(documentType?.fields || []);
            form[fields] = details.fields;
            form[values] = details.values;
        }

        /*
         * Put the open fields' values aside before other fields are shown.
         * ``lost``: a value that finds no field has to be sent. ``kept``: that
         * holds for every later change of the type as well.
         */
        function putAside(form, lost, kept = false) {
            for (const field of form[fields]) {
                if (field.isFile || !isFilled(field.value)) continue;
                addEntry(form, field.slug, {
                    value: field.value, type: field.fieldType,
                    lost: lost || field.isKept === true, kept: kept || field.isKept === true,
                });
            }
        }

        function addEntry(form, slug, entry) {
            form._otherDetails[slug] = [...(getFieldValue(form._otherDetails, slug) || []), entry];
        }

        function focus(form, selector) {
            const move = () => form.$el?.querySelector?.(selector)?.focus();
            move();
            // Fields that were just replaced exist only after the next render.
            form.$nextTick?.(move);
        }

        const details = {
            [fields]: [],
            [values]: {},
            workitemDocumentType: "",
            workitemTypeMissing: false,
            workitemTypeWithdrawn: false,
            _taskDraft: {},
            _openedUnknown: false,
            // Values by slug that no open field holds, oldest first.
            _otherDetails: Object.create(null),
            _shownFields: "[]",

            get workitemDocumentTypes() {
                return this.facility?.workitemDocumentTypes || [];
            },
            get showWorkitemDocumentType() {
                return this.unsentWorkItem && this.workitemDocumentTypes.length > 0;
            },
            // The facility uses types for tasks, but this person may choose none.
            get workitemTypeForbidden() {
                return this.unsentWorkItem && !this.workitemDocumentTypes.length &&
                    this.facility?.workitemTypeRequired === true;
            },
            // No copy of the facility on this device, or one from before the choice existed.
            get workitemTypesUnknown() {
                return this.unsentWorkItem && !this.workitemDocumentTypes.length &&
                    typeof this.facility?.workitemTypeRequired !== "boolean";
            },
            get offersOnlineDetails() {
                return !this.showWorkitemDocumentType && !this.workitemTypeForbidden;
            },
            // The missing type is reported in the form error line; the choice points to it.
            get workitemTypeErrorId() {
                return this.workitemTypeMissing ? this.workItemErrorId : null;
            },
            get showKeptDetails() {
                return this.unsentWorkItem && Object.values(this._otherDetails).flat().some((entry) => entry.lost);
            },

            clearWorkItemDetails() {
                this[fields] = [];
                this[values] = {};
                this.workitemDocumentType = "";
                this.workitemTypeMissing = false;
                this.workitemTypeWithdrawn = false;
                this._taskDraft = {};
                this._otherDetails = Object.create(null);
                this._shownFields = "[]";
            },
            // ``draft`` is the form data of a waiting task, empty for a new one.
            openWorkItemDetails(draft = {}) {
                this.clearWorkItemDetails();
                if (!this.unsentWorkItem) return;
                this._taskDraft = draft || {};
                this._openedUnknown = this.workitemTypesUnknown;
                if (this._openedUnknown) return;
                const types = this.workitemDocumentTypes;
                const stored = draft?.document_type || "";
                const selected = types.find((type) => type.pk === stored) || (!stored && types.length === 1 ? types[0] : null);
                this.workitemDocumentType = selected?.pk || "";
                // Oldest first: a value of the field's earlier type came before the current one.
                const recorded = new Map([].concat(this._taskDraft[FIELD_TYPES] || []).map((item) => item.split(":")));
                const isOlder = (name) => Number(name.includes(PREVIOUS));
                for (const name of detailNames(this._taskDraft).sort((a, b) => isOlder(b) - isOlder(a))) {
                    const value = this._taskDraft[name];
                    if (isFilled(value)) addEntry(this, detailSlug(name), {value, type: recorded.get(name), lost: true});
                }
                show(this, selected);
                if (stored && !selected && !this._usesNoTypes()) this._withdrawWorkItemType();
            },
            _usesNoTypes() {
                return !this.showWorkitemDocumentType && !this.workitemTypeForbidden;
            },
            _withdrawWorkItemType() {
                this.workitemTypeWithdrawn = true;
                this._reportMissingType();
            },
            _reportMissingType() {
                const texts = document.body.dataset;
                this.workitemTypeMissing = this.showWorkitemDocumentType;
                this.wiError = this.workitemTypeForbidden
                    ? texts.i18nTypeForbidden || "Für Aufgaben steht Ihnen kein Dokumentationstyp zur Verfügung. Die Aufgabe lässt sich deshalb nicht speichern."
                    : this.workitemTypeWithdrawn
                        ? texts.i18nTypeWithdrawn || "Der gewählte Dokumentationstyp steht nicht mehr zur Verfügung. Bitte einen anderen wählen. Ihre Angaben bleiben erhalten."
                        : texts.i18nSelectType || "Bitte einen Dokumentationstyp wählen.";
            },
            onWorkitemTypeChange() {
                this.wiError = "";
                this.workitemTypeMissing = false;
                putAside(this, this.workitemTypeWithdrawn, this.workitemTypeWithdrawn);
                this.workitemTypeWithdrawn = false;
                show(this, this.workitemDocumentTypes.find((type) => type.pk === this.workitemDocumentType));
            },
            // Bring an open form in line with the catalogue that was just read.
            syncWorkItemTypes() {
                if (!this.unsentWorkItem || this.workitemTypesUnknown) return;
                if (this._openedUnknown) {
                    this.openWorkItemDetails(this._taskDraft);
                    return;
                }
                const types = this.workitemDocumentTypes;
                const selected = types.find((type) => type.pk === this.workitemDocumentType);
                if (selected) {
                    if (JSON.stringify(selected.fields || []) === this._shownFields) return;
                    putAside(this, true);
                    show(this, selected);
                } else if (this._usesNoTypes()) {
                    // Tasks need no type here any more; filled values have no field either.
                    putAside(this, true);
                    if (this.workitemTypeWithdrawn) this.wiError = "";
                    this.workitemDocumentType = "";
                    this.workitemTypeWithdrawn = false;
                    this.workitemTypeMissing = false;
                    show(this, null);
                } else if (this.workitemDocumentType) {
                    this.workitemDocumentType = "";
                    this._withdrawWorkItemType();
                } else if (!this.workitemTypeWithdrawn && types.length === 1) {
                    this.workitemDocumentType = types[0].pk;
                    show(this, types[0]);
                }
            },
            // The catalogue can change while a form is open: read it once more before saving.
            async refreshWorkItemTypes() {
                if (!this.unsentWorkItem) return;
                const facility = await window.offlineStore?.getOfflineFacility?.();
                // Without a readable copy the open form keeps the one it was built from.
                if (facility) this.facility = facility;
                this.syncWorkItemTypes();
            },
            validateTaskDetails() {
                if (this.workitemTypeForbidden || (this.showWorkitemDocumentType && !this.workitemDocumentType)) {
                    this._reportMissingType();
                    if (this.workitemTypeMissing) focus(this, "[data-offline-workitem-document-type]");
                    return false;
                }
                this.workitemTypeMissing = false;
                for (const field of this[fields]) {
                    if (!field.isRequired || (!field.isFile && field.value?.length !== 0 && field.value)) {
                        field.error = "";
                        continue;
                    }
                    field.error = field.isFile
                        ? this.$root?.dataset.wiFileRequired || "Bitte online speichern."
                        : this.$root?.dataset.wiFieldRequired || "Dieses Feld ist erforderlich.";
                }
                const firstError = this[fields].find((field) => field.error);
                if (!firstError) return true;
                focus(this, "[data-testid='" + prefix + CSS.escape(firstError.slug) + "']");
                return false;
            },
            // Every value to store with its input name and its type. A value whose
            // field holds something else now gets a name of its own. An unticked
            // box is left out: a field of another type would take "false" as text.
            _detailEntries() {
                const shown = new Set(this[fields].map((field) => field.slug));
                const entries = this[fields].filter((field) => !field.isFile && field.value !== false).map((field) => (
                    {name: detailName(field.slug), value: field.value, type: field.fieldType}));
                for (const [slug, others] of Object.entries(this._otherDetails)) {
                    others.filter((entry) => entry.lost).forEach((entry, index) => {
                        const suffix = shown.has(slug) || index ? PREVIOUS + (index || "") : "";
                        entries.push({name: detailName(slug) + suffix, value: entry.value, type: entry.type});
                    });
                }
                return entries;
            },
            // The form data to store. ``undefined`` removes a value of the earlier draft.
            workItemDetailData() {
                const data = workItemFormData(this.wiValues);
                if (!this.unsentWorkItem || this.workitemTypesUnknown) return data;
                for (const name of detailNames(this._taskDraft)) data[name] = undefined;
                const entries = this._detailEntries();
                for (const {name, value} of entries) data[name] = value;
                // Lets a later correction and the server recognise a field whose type changed.
                data[FIELD_TYPES] = fieldTypeList(entries);
                data.document_type = this.workitemDocumentType || undefined;
                return data;
            },
        };
        // Descriptors, not a spread: the getters have to stay live.
        return Object.defineProperties(component, Object.getOwnPropertyDescriptors(details));
    }

    function validateWorkItemForm(values, root, focus = true) {
        if (focus && window.appDateFields && !window.appDateFields.validate(root)) return false;
        const owner = root?.closest?.("[x-data]") || root;
        const messages = owner?.dataset || {};
        const errors = {};
        const title = normalizeWorkItemTitle(values.title);
        if (!title) {
            errors.title = messages.wiTitleRequired || "Bitte einen Titel angeben.";
        } else if (Array.from(title).length > 200) {
            errors.title = messages.wiTitleTooLong || "Der Titel darf höchstens 200 Zeichen enthalten.";
        }
        if (values.remind_at && values.due_date && values.remind_at > values.due_date) {
            errors.remind_at = messages.wiReminderAfterDue || "Die Erinnerung muss vor oder am Fälligkeitstag liegen.";
        }
        // Refs #3179: same rule as the server; the time is never cleared silently.
        if (values.due_time && !values.due_date) {
            errors.due_time = messages.wiTimeWithoutDate ||
                "Eine Uhrzeit ist nur zusammen mit einem Fälligkeitsdatum möglich. Bitte ein Datum angeben oder die Uhrzeit leeren.";
        }
        let firstInvalid = null;
        const fieldsRoot = root?.closest?.("form") || owner;
        fieldsRoot?.querySelectorAll?.("[data-wi-field]").forEach(input => {
            const message = errors[input.dataset.wiField];
            const errorId = input.dataset.wiErrorId;
            const error = document.getElementById(errorId);
            if (error) {
                error.textContent = message || "";
                error.hidden = !message;
            }
            // A field's own help text stays described next to its error.
            const describedBy = [message ? errorId : "", input.dataset.wiHelpId || ""].filter(Boolean).join(" ");
            if (describedBy) input.setAttribute("aria-describedby", describedBy);
            else input.removeAttribute("aria-describedby");
            if (message) {
                input.setAttribute("aria-invalid", "true");
                firstInvalid ||= input;
            } else {
                input.removeAttribute("aria-invalid");
            }
        });
        if (focus) firstInvalid?.focus();
        return Object.keys(errors).length === 0;
    }

    // Refs #1828: Anzeigetext fuer FILE-Feld-Marker (fieldDescriptor-
    // Callback). Im Create-Kontext nie sichtbar (das Partial rendert fuer
    // FILE-Felder einen statischen Hinweis), aber fieldDescriptor erwartet
    // einen Callback fuer isFile-Felder.
    function fileNote(cur) {
        if (cur && cur.__file__) return "Datei vorhanden" + (cur.name ? " (" + cur.name + ")" : "");
        if (cur && cur.__files__) return "Dateien vorhanden (" + (cur.count || 0) + ")";
        return "Keine Datei";
    }

    let timestampFormatter;
    let timestampTimeZone;
    function dateTimeInput(date) {
        const timeZone = appTimeZone(document.body, null);
        if (!timestampFormatter || timestampTimeZone !== timeZone) {
            timestampTimeZone = timeZone;
            timestampFormatter = new Intl.DateTimeFormat("en-CA", {
                timeZone: timeZone || undefined,
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit", hourCycle: "h23",
            });
        }
        const parts = Object.fromEntries(timestampFormatter.formatToParts(date).map(({type, value}) => [type, value]));
        return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
    }

    function wallTimeInput(value) {
        if (!value) return "";
        const d = value instanceof Date ? value : new Date(value);
        if (Number.isNaN(d.getTime())) return "";
        // Queued contacts already carry a wall-clock time in the application zone.
        const wallTime = typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/.test(value);
        return wallTime ? value.slice(0, 16) : dateTimeInput(d);
    }

    function formatTs(value) {
        const input = wallTimeInput(value);
        return input ? window.appDateFields?.format(input, "datetime-local", window.appDateFields.language()) || input : "";
    }

    // Refs #2982, #2985: display text of a point in time as the online pages
    // render it with Django's DATETIME_FORMAT and DATE_FORMAT, in the
    // application time zone: German "j. F Y H:i" / "j. F Y", English
    // "N j, Y, P" / "N j, Y" (AP month abbreviations; "P" leaves out zero
    // minutes and says "midnight" and "noon").
    const EN_MONTHS = ["Jan.", "Feb.", "March", "April", "May", "June", "July", "Aug.", "Sept.", "Oct.", "Nov.", "Dec."];
    const germanMonth = new Intl.DateTimeFormat("de", {month: "long", timeZone: "UTC"});

    function displayParts(value) {
        const calendarDate = typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
        const input = calendarDate ? `${value}T00:00` : wallTimeInput(value);
        const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(input || "");
        if (!match) return null;
        const [year, month, day, hour, minute] = match.slice(1).map(Number);
        return {year, month, day, hour, minute};
    }

    function displayLanguage() {
        return window.appDateFields?.language?.() === "en" ? "en" : "de";
    }

    function displayDate({year, month, day}, language) {
        if (language === "en") return `${EN_MONTHS[month - 1]} ${day}, ${year}`;
        return `${day}. ${germanMonth.format(Date.UTC(2000, month - 1, 1))} ${year}`;
    }

    function englishTime(hour, minute) {
        if (minute === 0 && hour === 0) return "midnight";
        if (minute === 0 && hour === 12) return "noon";
        const clock = hour % 12 || 12;
        return `${minute ? `${clock}:${String(minute).padStart(2, "0")}` : clock} ${hour > 11 ? "p.m." : "a.m."}`;
    }

    function formatDateTimeText(value) {
        const parts = value ? displayParts(value) : null;
        if (!parts) return "";
        const language = displayLanguage();
        if (language === "en") return `${displayDate(parts, language)}, ${englishTime(parts.hour, parts.minute)}`;
        const pad = (number) => String(number).padStart(2, "0");
        return `${displayDate(parts, language)} ${pad(parts.hour)}:${pad(parts.minute)}`;
    }

    function formatDateText(value) {
        const parts = value ? displayParts(value) : null;
        return parts ? displayDate(parts, displayLanguage()) : "";
    }

    function wallClockStatus(localInput, timeZone) {
        const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2})(?::\d{2}(?:\.\d{1,3})?)?$/.exec(localInput || "");
        if (!match) return "";
        const wallTime = match[1];
        const base = Date.parse(wallTime + "Z");
        if (!Number.isFinite(base)) return "";

        try {
            const format = new Intl.DateTimeFormat("en-CA", {
                timeZone, hourCycle: "h23",
                year: "numeric", month: "2-digit", day: "2-digit",
                hour: "2-digit", minute: "2-digit",
            });
            const project = (ms) => {
                const {year, month, day, hour, minute} = Object.fromEntries(
                    format.formatToParts(ms).map(({type, value}) => [type, value])
                );
                return `${year}-${month}-${day}T${hour}:${minute}`;
            };
            const day = 24 * 60 * 60 * 1000;
            // Probe both sides of a change, then round-trip the possible UTC offsets.
            const offsets = new Set([base - day, base, base + day].map(
                (ms) => Date.parse(project(ms) + "Z") - ms
            ));
            const matches = [...offsets].filter((offset) => project(base - offset) === wallTime).length;
            if (matches > 1) return "ambiguous";
            return matches ? "" : "nonexistent";
        } catch (_error) {
            // The server validates during replay if the device lacks timezone data.
            return "";
        }
    }

    function checkEventWallClock(component, timeInputSelector) {
        const root = component.$el;
        const status = wallClockStatus(component.createOccurredAt, appTimeZone(root));
        component.showDstFold = status === "ambiguous";
        const foldMissing = component.showDstFold && !["0", "1"].includes(component.occurredAtFold);
        component.dstError = foldMissing ? window.offlineFormFields.dstAmbiguousMessage
            : status === "nonexistent" ? window.offlineFormFields.dstNonexistentMessage : "";
        if (!component.showDstFold) component.occurredAtFold = "";
        if (!component.dstError) return true;

        const timeInput = root.querySelector(timeInputSelector);
        if (foldMissing) {
            // Alpine reveals the selector on the next render tick.
            const focus = () => (root.querySelector("[data-offline-occurred-fold]") || timeInput)?.focus();
            if (component.$nextTick) component.$nextTick(focus);
            else focus();
        } else {
            timeInput?.focus();
        }
        return false;
    }

    // Refs #2187: Liest die App-Zeitzone (``data-app-timezone``) aus dem
    // Formular-Kontext. Alpine bindet ``$el`` an das Element, auf dem der
    // ausgefuehrte Ausdruck steht — bei ``@submit.prevent="saveCreate"`` also
    // an das FORMULAR, das das Attribut selbst traegt. Ein reines
    // ``querySelector`` (nur Nachfahren) griffe dort ins Leere und der
    // "UTC"-Fallback wuerde die Rueckfallstunden-Pruefung still entschaerfen.
    // Deshalb zuerst ``closest`` (schliesst das Element selbst ein), dann
    // ``querySelector`` fuer den Fall, dass ``$el`` die x-data-Wurzel ist.
    function appTimeZone(el, fallback = "UTC") {
        if (!el) return fallback;
        const host =
            (el.closest && el.closest("[data-app-timezone]")) ||
            (el.querySelector && el.querySelector("[data-app-timezone]"));
        return (host && host.dataset && host.dataset.appTimezone) || fallback;
    }

    function formatDate(value) {
        if (!value) return "";
        const d = new Date(value);
        if (Number.isNaN(d.getTime())) return "";
        const calendarDate = typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value);
        return window.appDateFields.format(calendarDate ? value : dateTimeInput(d).slice(0, 10), "date", window.appDateFields.language());
    }

    // Refs #3179: a task's due day with its optional time of day, as online:
    // "Heute · 09:05 Uhr" there, "10.12.2026 · 09:05 Uhr" here. ``timeLabel`` is
    // the translated "{time} Uhr" from the page; without it German is used.
    function formatDueTime(value, timeLabel) {
        if (!value) return "";
        return (timeLabel || "{time} Uhr").replace("{time}", String(value).slice(0, 5));
    }

    function formatDue(dueDate, dueTime, timeLabel) {
        const day = formatDate(dueDate);
        const time = day ? formatDueTime(dueTime, timeLabel) : "";
        return time ? day + " · " + time : day;
    }

    // Selection labels are display-only; the underlying slug array stays
    // intact for conflict resolution and replay (Refs #2520).
    function formatValue(v, options, booleanLabels, kind) {
        if (v === null || v === undefined) return "";
        const labels = new Map((Array.isArray(options) ? options : []).map((option) => [option.value, option.label]));
        if (Array.isArray(v)) {
            return v.map((value) => labels.has(value) ? labels.get(value) : String(value)).join("\n");
        }
        if (typeof v === "object") {
            if (v.__file__) return "[Datei: " + (v.name || "") + "]";
            return JSON.stringify(v);
        }
        if (typeof v === "boolean" && booleanLabels) return v ? booleanLabels.yes : booleanLabels.no;
        if (labels.has(v)) return labels.get(v);
        if (["date", "time", "datetime-local"].includes(kind)) {
            return window.appDateFields.format(String(v), kind, window.appDateFields.language());
        }
        return String(v);
    }

    /*
     * Refs #3330: the key epoch a view read its data with, and whether it still
     * holds. Every sign-in, also of the same account, gives a new one. Without
     * keyEpoch (an older crypto.js) nothing can be compared.
     */
    async function sessionEpoch() {
        const session = window.crypto_session;
        if (typeof session?.keyEpoch !== "function") return null;
        try {
            return (await session.keyEpoch()) || null;
        } catch (_e) {
            return null;
        }
    }

    async function sameSession(epoch) {
        if (typeof window.crypto_session?.keyEpoch !== "function") return true;
        return (await sessionEpoch()) === (epoch || null);
    }

    /*
     * Refs #3330: a tab hidden during a sync and a page restored with "Back"
     * missed the messages of other tabs. `callback` runs when such a page is
     * shown again; the returned function removes both listeners.
     */
    function onShown(callback) {
        const onPageShow = (event) => {
            if (event.persisted) callback();
        };
        const onVisibility = () => {
            if (document.visibilityState === "visible") callback();
        };
        window.addEventListener("pageshow", onPageShow);
        document.addEventListener("visibilitychange", onVisibility);
        return () => {
            window.removeEventListener("pageshow", onPageShow);
            document.removeEventListener("visibilitychange", onVisibility);
        };
    }

    /*
     * Refs #3330: labels for the assignee of a task, as options for
     * `formatValue`. The shared list of accounts names an account; any other
     * one, hidden or unknown, shows as "Nicht verfügbar", never by its internal
     * ID. The values themselves stay as they are.
     */
    async function assigneeOptions(values) {
        const users = (await window.offlineStore?.getAccountList?.()) || [];
        const names = new Map(users.map((user) => [String(user.pk), user.name]));
        const unavailable = document.body.dataset.i18nAccountUnavailable || "Nicht verfügbar";
        return values
            .filter((value) => value !== undefined && value !== null && value !== "")
            .map((value) => ({ value: value, label: names.get(String(value)) || unavailable }));
    }

    window.offlineFormFields = {
        assigneeOptions: assigneeOptions,
        sessionEpoch: sessionEpoch,
        sameSession: sameSession,
        onShown: onShown,
        getFieldValue: getFieldValue,
        bindFieldValue: bindFieldValue,
        linkHref: linkHref,
        fieldDescriptor: fieldDescriptor,
        initialValue: initialValue,
        buildFormData: buildFormData,
        fieldTypes: fieldTypes,
        entryOfOtherType: entryOfOtherType,
        emptyDetails: emptyDetails,
        nowLocalInput: nowLocalInput,
        todayInput: todayInput,
        maxWorkItemDateInput: maxWorkItemDateInput,
        emptyWorkItemValues: () => workItemFormState().wiValues,
        workItemFormState: workItemFormState,
        workItemFormData: workItemFormData,
        validateWorkItemForm: validateWorkItemForm,
        rejectedFieldsText: rejectedFieldsText,
        withWorkItemDetails: withWorkItemDetails,
        wallClockStatus: wallClockStatus,
        isAmbiguousWallClock: (value, zone) => wallClockStatus(value, zone) === "ambiguous",
        checkEventWallClock: checkEventWallClock,
        appTimeZone: appTimeZone,
        fileNote: fileNote,
        wallTimeInput: wallTimeInput,
        formatTs: formatTs,
        formatDate: formatDate,
        formatDueTime: formatDueTime,
        formatDue: formatDue,
        formatDateTimeText: formatDateTimeText,
        formatDateText: formatDateText,
        formatValue: formatValue,
    };
})();
