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
            return current === true || current === "true" || current === "1";
        }
        if (fieldType === "multi_select") {
            if (Array.isArray(current)) return current.slice();
            if (current === null || current === undefined || current === "") return [];
            return [String(current)];
        }
        if (current === null || current === undefined) return "";
        // File-Marker o.ae. sind nicht editierbar -> leerer Initialwert.
        if (typeof current === "object") return "";
        return String(current);
    }

    function emptyDetails(documentType) {
        const values = Object.create(null);
        const fields = (documentType?.fields || []).map((field) => {
            const descriptor = fieldDescriptor(field, {data_fields: {}}, fileNote);
            if (!descriptor.isFile) values[field.slug] = initialValue(field.field_type);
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

    window.offlineFormFields = {
        getFieldValue: getFieldValue,
        bindFieldValue: bindFieldValue,
        linkHref: linkHref,
        fieldDescriptor: fieldDescriptor,
        initialValue: initialValue,
        buildFormData: buildFormData,
        emptyDetails: emptyDetails,
        nowLocalInput: nowLocalInput,
        todayInput: todayInput,
        maxWorkItemDateInput: maxWorkItemDateInput,
        emptyWorkItemValues: () => workItemFormState().wiValues,
        workItemFormState: workItemFormState,
        workItemFormData: workItemFormData,
        validateWorkItemForm: validateWorkItemForm,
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
