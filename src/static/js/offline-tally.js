/*
 * Offline-Strichliste fuer kalten und warmen Zeitstrom (#1912).
 *
 * Der bestaetigte Stand kommt ausschliesslich aus dem verschluesselten
 * Facility-v2-Bundle. Pending/Blocked werden bei jedem Render aus der
 * bestehenden verschluesselten OfflineQueue abgeleitet. Es gibt keinen
 * optimistischen Gesamtzaehler und keine zweite/Klartext-Ablage.
 */
(function () {
    "use strict";

    const TALLY_URL = "/partials/tally/increment/";
    const CONFLICT_URL = "/offline/conflicts/";
    const OFFLINE_QUEUED_HEADER = "X-Offline-Queued";
    const scriptData = (document.currentScript && document.currentScript.dataset) || {};
    const defaultLabels = {
        pending: scriptData.labelPending || "ausstehend: __count__",
        pendingSingular: scriptData.labelPendingSingular || "+1 wird gesendet",
        pendingPlural: scriptData.labelPendingPlural || "+__count__ werden gesendet",
        serverStatus: scriptData.labelServerStatus || "Serverstand: __count__",
        snapshotAt: scriptData.labelSnapshotAt || "Stand: __timestamp__",
        blocked: scriptData.labelBlocked || "nicht übertragbar",
        submitError: scriptData.labelSubmitError || "Erfassung konnte nicht gespeichert werden.",
        countContact: scriptData.labelCountContact || "Kontakt zählen",
        choose: scriptData.labelChoose || "— Bitte auswählen —",
        allDay: scriptData.labelAllDay || "Ganzer Tag",
        localUnknown:
            scriptData.labelLocalUnknown ||
            "Lokal wartende Kontakte konnten nicht gelesen werden. Angezeigt ist der letzte bestätigte Serverstand.",
        retry: scriptData.labelRetry || "Erneut versuchen",
        cancel: scriptData.labelCancel || "Abbrechen",
        close: scriptData.labelClose || "Schließen",
    };

    function store() {
        return window.offlineStore || null;
    }

    async function ready() {
        await window.crypto_session?.awaitReady?.();
    }

    function newIdempotencyKey() {
        if (window.crypto && typeof window.crypto.randomUUID === "function") {
            return window.crypto.randomUUID();
        }
        return "tally-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
    }

    function csrfToken() {
        return window.csrfUtils && window.csrfUtils.fromMeta ? window.csrfUtils.fromMeta() : null;
    }

    function requestOptions(body, idempotencyKey, csrf) {
        const headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Idempotency-Key": idempotencyKey,
            "HX-Request": "true",
            "HX-Target": "#tally-panel",
            Accept: "application/json",
        };
        if (csrf) headers["X-CSRFToken"] = csrf;
        return {
            method: "POST",
            credentials: "same-origin",
            headers: headers,
            body: body,
        };
    }

    async function submitForm(form, submitter) {
        const idempotencyKey = newIdempotencyKey();
        const params = new URLSearchParams(new FormData(form, submitter));
        params.set("document_type", form.dataset.documentType || "");
        params.set("idempotency_key", idempotencyKey);
        // #1910/#1912: Der kalte Snapshot ist an genau dieses autoritative
        // Live-Fenster gebunden. Ein Replay nach dessen Ablauf wird bewusst
        // serverseitig Dead-Letter statt still in die neue Schicht zu zaehlen.
        params.set("date", form.dataset.tallyDate || "");
        params.set("time_filter", form.dataset.tallyTimeFilter || "all");
        params.set("tally_window_start", form.dataset.tallyWindowStart || "");
        params.set("tally_window_end", form.dataset.tallyWindowEnd || "");
        const body = params.toString();
        let csrf = csrfToken();
        // Refs #1966: Die precachte Zeitstrom-Shell traegt kein
        // <meta name="csrf-token"> mehr (es machte die Shell zwischen anonym
        // und angemeldet verschieden). Ohne diesen Nachfass liefe JEDER Submit
        // von der Shell garantiert erst in ein 403 und erst der Retry unten
        // durch — dieselbe Vorstufe haben offline-queue.js und offline-edit.js
        // laengst.
        if (!csrf && window.csrfUtils && window.csrfUtils.refresh) {
            csrf = await window.csrfUtils.refresh();
        }
        let response = await fetch(TALLY_URL, requestOptions(body, idempotencyKey, csrf));
        if (response.status === 403 && window.csrfUtils && window.csrfUtils.refresh) {
            const fresh = await window.csrfUtils.refresh();
            if (fresh && fresh !== csrf) {
                csrf = fresh;
                // Gleicher Body + gleicher Idempotenz-Key auch beim CSRF-Retry.
                response = await fetch(TALLY_URL, requestOptions(body, idempotencyKey, csrf));
            }
        }
        return response;
    }

    function labelSet(element) {
        const data = (element && element.dataset) || {};
        return {
            pending: data.labelPending || defaultLabels.pending,
            pendingSingular: data.labelPendingSingular || defaultLabels.pendingSingular,
            pendingPlural: data.labelPendingPlural || defaultLabels.pendingPlural,
            serverStatus: data.labelServerStatus || defaultLabels.serverStatus,
            snapshotAt: data.labelSnapshotAt || defaultLabels.snapshotAt,
            blocked: data.labelBlocked || defaultLabels.blocked,
            submitError: data.labelSubmitError || defaultLabels.submitError,
            countContact: data.labelCountContact || defaultLabels.countContact,
            localUnknown: data.labelLocalUnknown || defaultLabels.localUnknown,
            retry: data.labelRetry || defaultLabels.retry,
        };
    }

    function rowView(row, queueState, tally, labels) {
        const confirmed = Number(row.confirmed_count) || 0;
        const local = queueState.byDocumentType[row.document_type_id] || { pending: 0, blocked: 0 };
        const pending = Number(local.pending) || 0;
        const blocked = Number(local.blocked) || 0;
        return {
            documentTypeId: row.document_type_id,
            documentTypeName: row.document_type_name,
            mode: row.mode,
            directChoice: row.direct_choice || null,
            fields: (row.direct_choice ? [] : (row.fields || [])).map(function (field) {
                return {
                    inputName: field.input_name || field.slug,
                    name: field.name,
                    minValue: field.min_value,
                    maxValue: field.max_value,
                    choices: field.choices || [],
                    isChoice: Boolean(field.choices?.length),
                };
            }),
            confirmedLabel: replaceCount(labels.serverStatus, confirmed),
            pendingLabel: replaceCount(labels.pending, pending),
            blockedLabel: String(blocked) + " " + labels.blocked,
            hasBlocked: blocked > 0,
            conflictHref: CONFLICT_URL,
            shiftDate: tally.shift_date || "",
            timeFilterId: tally.time_filter ? tally.time_filter.id : "all",
            windowStart: tally.window_start || "",
            windowEnd: tally.window_end || "",
        };
    }

    async function queueState(snapshot) {
        const currentStore = store();
        if (!currentStore || !currentStore.listTallyQueueState) {
            return { byDocumentType: {}, pending: 0, blocked: 0 };
        }
        return currentStore.listTallyQueueState(snapshot);
    }

    function triggersZeitstromChanged(response) {
        if (!response || !response.headers) return false;
        const value = response.headers.get("HX-Trigger-After-Swap") || "";
        return /(^|[,\s{"'])zeitstrom-changed(?=$|[,\s}:"'])/.test(value);
    }

    function notifyZeitstromChanged(response) {
        // #1911: Nur die echte Serverantwort darf den Feed-Refresh
        // autorisieren. Die synthetische SW-Queued-Antwort traegt diesen
        // Header nicht und darf daher keinen bestaetigten Feed vortaeuschen.
        if (triggersZeitstromChanged(response)) {
            document.body.dispatchEvent(new CustomEvent("zeitstrom-changed", { bubbles: true }));
        }
    }

    function offlineTallyForm(event) {
        const detail = (event && event.detail) || {};
        const source = detail.elt || event.target;
        if (!source || !source.matches || !source.closest) return null;
        if (source.matches("[data-offline-tally-form]")) return source;
        return source.closest("[data-offline-tally-form]");
    }

    function syncOfflineTallyIdempotencyKey(event) {
        const form = offlineTallyForm(event);
        if (!form) return;
        const input = form.querySelector('input[name="idempotency_key"]');
        const detail = event.detail || {};
        if (!input || !input.value || !detail.headers || !detail.parameters) return;
        detail.headers["X-Idempotency-Key"] = input.value;
        detail.parameters.idempotency_key = input.value;
    }

    function rotateQueuedOfflineTallyIdempotencyKey(event) {
        const form = offlineTallyForm(event);
        const xhr = event && event.detail && event.detail.xhr;
        if (
            !form ||
            !xhr ||
            xhr.status < 200 ||
            xhr.status >= 300 ||
            typeof xhr.getResponseHeader !== "function" ||
            xhr.getResponseHeader(OFFLINE_QUEUED_HEADER) !== "1"
        ) {
            return;
        }
        const input = form.querySelector('input[name="idempotency_key"]');
        if (input) input.value = newIdempotencyKey();
        window.unsavedInput?.settle(form);
    }

    async function revalidateFacilitySnapshot() {
        if (navigator.onLine === false) return false;
        const currentStore = store();
        if (!currentStore || !currentStore.revalidateCachedFacility) return false;
        await ready();
        const result = await currentStore.revalidateCachedFacility();
        // 304 bestaetigt den bereits verschluesselt gespeicherten Snapshot als
        // autoritativ; bei Fehlern bleibt dagegen der frisch servergerenderte
        // DOM-Stand vorn und wird nie von einem aelteren Cache ueberschrieben.
        return result === "refreshed" || result === "not-modified";
    }

    let warmTallySnapshot = null;

    function warmSnapshotRow(documentTypeId) {
        if (!warmTallySnapshot) return null;
        return (warmTallySnapshot.rows || []).find(function (row) {
            return row.document_type_id === documentTypeId;
        }) || null;
    }

    function typeIdFromRow(row) {
        const testId = row.getAttribute("data-testid") || "";
        return testId.startsWith("tally-row-") ? testId.slice("tally-row-".length) : "";
    }

    function ensureStatus(row, confirmedElement) {
        let status = row.querySelector("[data-offline-tally-status]");
        if (!status) {
            status = document.createElement("span");
            status.setAttribute("data-offline-tally-status", "");
            status.setAttribute("role", "status");
            status.setAttribute("aria-live", "polite");
            status.setAttribute("aria-atomic", "true");
            status.className = "text-[12px] text-ink-muted leading-tight";
            // On the tile itself, below the type name (not next to the count);
            // a blocked link created earlier stays behind the status.
            const blocked = row.querySelector("[data-offline-tally-blocked]");
            if (blocked && blocked.parentElement === row) {
                blocked.insertAdjacentElement("beforebegin", status);
            } else {
                row.appendChild(status);
            }
        }
        return status;
    }

    function replaceCount(template, count) {
        return String(template || "").replace("__count__", String(count)).replace(/^\d+/, String(count));
    }

    function countAriaLabel(confirmedElement, count) {
        const template = count === 1
            ? confirmedElement.dataset.countLabelSingular
            : confirmedElement.dataset.countLabelPlural;
        return template ? replaceCount(template, count) : confirmedElement.getAttribute("aria-label");
    }

    function pendingAriaLabel(confirmedElement, pending, fallback) {
        const template = pending === 1
            ? confirmedElement.dataset.pendingAriaSingular
            : confirmedElement.dataset.pendingAriaPlural;
        return template ? replaceCount(template, pending) : fallback;
    }

    function pendingStatusLabel(pending, labels) {
        return replaceCount(pending === 1 ? labels.pendingSingular : labels.pendingPlural, pending);
    }

    function formattedSnapshotAt(snapshotAt, label) {
        if (typeof snapshotAt !== "string" || snapshotAt === "") return "";
        const date = new Date(snapshotAt);
        if (Number.isNaN(date.getTime())) return "";
        const locale = document.documentElement.lang || navigator.language || "de";
        const timestamp = new Intl.DateTimeFormat(locale, {
            day: "2-digit",
            month: "2-digit",
            year: "numeric",
            hour: "2-digit",
            minute: "2-digit",
        }).format(date);
        return String(label || "").replace("__timestamp__", timestamp);
    }

    function formatTallyWindow(start, end) {
        if (!start || !end) return "";
        const format = window.offlineFormFields?.formatTs;
        return format ? format(start) + " – " + format(end) : "";
    }

    function tallyWindowRange(start, end) {
        return formatTallyWindow(start, end)
            || formattedSnapshotAt(start, "__timestamp__") + " – " + formattedSnapshotAt(end, "__timestamp__");
    }

    function renderOtherWindows(panel, windows, labels) {
        let list = panel.querySelector("[data-other-tally-windows]");
        if (!windows.length) {
            list?.remove();
            return;
        }
        if (!list) {
            list = document.createElement("ul");
            list.dataset.otherTallyWindows = "";
            list.setAttribute("aria-label", panel.dataset.otherWindowLabel || "");
            list.className = "px-4 divide-y divide-subtle";
            panel.append(list);
        }
        list.replaceChildren(...windows.map((window) => {
            const row = document.createElement("li");
            row.className = "py-2 text-[12px] text-ink-muted";
            row.append(tallyWindowRange(window.windowStart, window.windowEnd));
            if (window.pending) row.append(" · " + replaceCount(labels.pending, window.pending));
            if (window.blocked) {
                const link = document.createElement("a");
                link.href = CONFLICT_URL;
                link.className = "font-semibold text-red-700 underline";
                link.textContent = String(window.blocked) + " " + labels.blocked;
                row.append(" · ", link);
            }
            return row;
        }));
    }

    function ensureBlockedLink(row, status) {
        let link = row.querySelector("[data-offline-tally-blocked]");
        if (!link) {
            link = document.createElement("a");
            link.setAttribute("data-offline-tally-blocked", "");
            link.href = CONFLICT_URL;
            // relative + z-10 keeps the link tappable above the stretched tile target.
            link.className = "relative z-10 text-[12px] font-semibold text-red-700 underline";
            if (status && status.parentElement === row) {
                status.insertAdjacentElement("afterend", link);
            } else {
                row.appendChild(link);
            }
        }
        return link;
    }

    // Same slot the server-rendered form uses; created in the panel when the
    // page has none (older markup).
    function numberFormSlot(button) {
        let slot = document.getElementById("tally-number-form-slot");
        if (slot) return slot;
        const panel = button.closest("#tally-panel") || document.getElementById("tally-panel");
        if (!panel) return null;
        slot = document.createElement("div");
        slot.id = "tally-number-form-slot";
        slot.setAttribute("data-hx-no-focus", "");
        panel.appendChild(slot);
        return slot;
    }

    function closeNumberSheet(sheet) {
        if (window.tallyNumberSheet && window.tallyNumberSheet.close) {
            window.tallyNumberSheet.close(sheet);
        } else {
            sheet.remove();
        }
    }

    function renderWarmNumberForm(button, snapshotRow) {
        const row = button.closest('[data-testid^="tally-row-"]');
        const slot = row ? numberFormSlot(button) : null;
        if (!slot || slot.querySelector("[data-offline-tally-number-form]")) return;
        const typeId = String(snapshotRow.document_type_id);
        const nameElement = row.querySelector('[data-testid^="tally-name-"]');
        const sheet = document.createElement("dialog");
        sheet.id = "tally-number-form-" + typeId;
        sheet.setAttribute("open", "");
        sheet.setAttribute("data-tally-number-sheet", "");
        sheet.dataset.documentType = typeId;
        sheet.setAttribute("aria-labelledby", "tally-number-title-" + typeId);
        sheet.className =
            "m-0 p-4 w-full max-w-none fixed inset-x-0 bottom-0 top-auto rounded-t-[16px] md:absolute md:inset-x-auto md:bottom-auto md:w-[360px] md:max-w-[360px] md:rounded-[12px] border border-subtle bg-surface text-ink shadow-xl backdrop:bg-black/40 md:backdrop:bg-transparent z-40";
        const header = document.createElement("div");
        header.className = "flex items-start justify-between gap-3 mb-3";
        const title = document.createElement("h2");
        title.id = "tally-number-title-" + typeId;
        title.className = "text-[15px] font-bold text-ink";
        title.textContent = (nameElement && nameElement.textContent.trim()) || defaultLabels.countContact;
        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.setAttribute("data-tally-number-close", "");
        closeButton.setAttribute("aria-label", defaultLabels.close);
        closeButton.className =
            "md:hidden inline-flex items-center justify-center min-h-[44px] min-w-[44px] -mt-2 -mr-2 rounded-md text-ink-soft";
        closeButton.textContent = "×";
        header.appendChild(title);
        header.appendChild(closeButton);
        sheet.appendChild(header);
        // Like the server-rendered form: name the shift the contact is counted for.
        const shift = document.createElement("p");
        shift.id = "tally-number-shift-" + typeId;
        shift.className = "-mt-2 mb-3 text-[13px] text-ink-soft break-words";
        shift.textContent =
            (warmTallySnapshot.time_filter?.label || defaultLabels.allDay) +
            " · " +
            tallyWindowRange(warmTallySnapshot.window_start, warmTallySnapshot.window_end);
        sheet.setAttribute("aria-describedby", shift.id);
        sheet.appendChild(shift);
        const form = document.createElement("form");
        form.setAttribute("data-offline-tally-number-form", "");
        form.dataset.documentType = snapshotRow.document_type_id;
        form.dataset.tallyDate = warmTallySnapshot.shift_date || "";
        form.dataset.tallyTimeFilter = warmTallySnapshot.time_filter
            ? warmTallySnapshot.time_filter.id
            : "all";
        form.dataset.tallyWindowStart = warmTallySnapshot.window_start || "";
        form.dataset.tallyWindowEnd = warmTallySnapshot.window_end || "";
        form.className = "flex flex-col gap-3";
        (snapshotRow.fields || []).forEach(function (field) {
            const label = document.createElement("label");
            label.className = "text-[12px] font-semibold text-ink-soft";
            const caption = document.createElement("span");
            caption.className = "block mb-1";
            caption.textContent = field.name;
            const choices = field.choices || [];
            const input = document.createElement(choices.length ? "select" : "input");
            if (choices.length) {
                input.add(new Option(defaultLabels.choose, ""));
                for (const [value, text] of choices) input.add(new Option(text, value));
            } else {
                input.type = "number";
                input.step = "1";
                if (field.min_value != null) input.min = String(field.min_value);
                if (field.max_value != null) input.max = String(field.max_value);
            }
            input.required = true;
            input.name = field.input_name || field.slug;
            input.className = "rounded-md border border-subtle bg-surface px-2 py-1.5 text-[13px] max-w-full min-h-[44px] md:min-h-0";
            if (!choices.length) input.classList.add("w-28");
            label.appendChild(caption);
            label.appendChild(input);
            form.appendChild(label);
        });
        const actions = document.createElement("div");
        actions.className = "flex items-center justify-end gap-2";
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.setAttribute("data-tally-number-close", "");
        cancel.className = "btn-secondary min-h-[44px] md:min-h-[36px] px-3 rounded-md text-[13px] font-semibold";
        cancel.textContent = defaultLabels.cancel;
        const submit = document.createElement("button");
        submit.type = "submit";
        submit.className = "btn-primary min-h-[44px] md:min-h-[36px] px-3 rounded-md text-[13px] font-semibold";
        submit.textContent = defaultLabels.countContact;
        actions.appendChild(cancel);
        actions.appendChild(submit);
        form.appendChild(actions);
        form.addEventListener("submit", async function (event) {
            event.preventDefault();
            submit.disabled = true;
            try {
                const response = await submitForm(form);
                if (!response.ok) throw new Error("TallyHTTP" + response.status);
                form.reset();
                notifyZeitstromChanged(response);
                closeNumberSheet(sheet);
                const useSnapshot = await revalidateFacilitySnapshot();
                await refreshOnlinePanel({ useSnapshot: useSnapshot });
            } catch (_error) {
                let message = form.querySelector("[data-offline-tally-form-error]");
                if (!message) {
                    message = document.createElement("p");
                    message.setAttribute("data-offline-tally-form-error", "");
                    message.className = "text-[12px] text-red-700";
                    form.appendChild(message);
                }
                message.textContent = defaultLabels.submitError;
            } finally {
                submit.disabled = false;
            }
        });
        sheet.appendChild(form);
        slot.replaceChildren(sheet);
        if (window.tallyNumberSheet && window.tallyNumberSheet.open) {
            window.tallyNumberSheet.open(sheet, button);
        } else {
            const first = form.querySelector("input, select");
            if (first) first.focus();
        }
    }

    // Refs #2626: unclear local state. One notice per panel (role=alert so the
    // creation is announced); repeated failures do not re-create it.
    function showLocalStateUnknown(panel) {
        if (panel.querySelector("[data-offline-tally-unknown]")) return;
        const labels = labelSet(null);
        const notice = document.createElement("div");
        notice.setAttribute("data-offline-tally-unknown", "");
        notice.setAttribute("role", "alert");
        notice.className = "px-4 py-2 text-[12px] text-red-700 flex flex-wrap items-center gap-2";
        const text = document.createElement("span");
        text.textContent = labels.localUnknown;
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "min-h-[44px] px-3 underline font-semibold";
        retry.textContent = labels.retry;
        retry.addEventListener("click", function () {
            guardedRefresh();
        });
        notice.appendChild(text);
        notice.appendChild(retry);
        panel.insertBefore(notice, panel.firstChild);
    }

    function clearLocalStateUnknown(panel) {
        const notice = panel.querySelector("[data-offline-tally-unknown]");
        if (!notice) return;
        const hadFocus = notice.contains(document.activeElement);
        notice.remove();
        if (hadFocus) {
            // The retry button disappears with the notice: keep focus in the panel.
            if (!panel.hasAttribute("tabindex")) panel.setAttribute("tabindex", "-1");
            panel.focus();
        }
    }

    // Shared error boundary of all event and init callers.
    function guardedRefresh(options) {
        return refreshOnlinePanel(options).catch(function (error) {
            // eslint-disable-next-line no-console
            console.error("[offline-tally] refresh", error);
            const panel = document.getElementById("tally-panel");
            if (panel) showLocalStateUnknown(panel);
        });
    }

    async function refreshOnlinePanel(options) {
        const useSnapshot = Boolean(options && options.useSnapshot);
        const panel = document.getElementById("tally-panel");
        if (!panel) return;
        // Refs #2626: a failing local read must not leave an unhandled
        // rejection nor a silently stale panel. The confirmed server count
        // stays as rendered, nothing local is deleted or replaced by zeros;
        // the panel is flagged as unclear with a retry until a read succeeds.
        let facility;
        let state;
        let activeWindow;
        try {
            await ready();
            const currentStore = store();
            facility = currentStore && currentStore.getOfflineFacility
                ? await currentStore.getOfflineFacility()
                : null;
            const windowStart = panel.dataset.tallyWindowStart;
            const windowEnd = panel.dataset.tallyWindowEnd;
            activeWindow = windowStart && windowEnd ? {
                window_start: windowStart, window_end: windowEnd,
                time_filter: {id: panel.dataset.tallyTimeFilter || "all"},
            } : null;
            state = await queueState(activeWindow);
        } catch (error) {
            // eslint-disable-next-line no-console
            console.warn("[offline-tally] local state unavailable", error);
            showLocalStateUnknown(panel);
            return;
        }
        warmTallySnapshot = facility && facility.tally ? facility.tally : null;
        clearLocalStateUnknown(panel);
        const labels = labelSet(document.currentScript);
        const useActiveSnapshot = useSnapshot && (!activeWindow || (
            Date.parse(activeWindow.window_start) === Date.parse(warmTallySnapshot?.window_start) &&
            Date.parse(activeWindow.window_end) === Date.parse(warmTallySnapshot?.window_end) &&
            activeWindow.time_filter.id === (warmTallySnapshot?.time_filter?.id || "all")
        ));
        const rows = panel.querySelectorAll('[data-testid^="tally-row-"]');
        let assignedPending = 0;
        let assignedBlocked = 0;
        rows.forEach(function (row) {
            const documentTypeId = typeIdFromRow(row);
            const confirmedElement = row.querySelector('[data-testid^="tally-count-"]');
            if (!documentTypeId || !confirmedElement) return;
            if (!confirmedElement.dataset.confirmedCount) {
                confirmedElement.dataset.confirmedCount = confirmedElement.textContent.trim() || "0";
            }
            const snapshotRow = useActiveSnapshot ? warmSnapshotRow(documentTypeId) : null;
            if (snapshotRow) {
                confirmedElement.dataset.confirmedCount = String(Number(snapshotRow.confirmed_count) || 0);
            }
            const confirmed = Number(confirmedElement.dataset.confirmedCount) || 0;
            confirmedElement.textContent = String(confirmed);
            const ariaLabel = countAriaLabel(confirmedElement, confirmed);
            if (ariaLabel) confirmedElement.setAttribute("aria-label", ariaLabel);
            const local = state.byDocumentType[documentTypeId] || { pending: 0, blocked: 0 };
            const pending = Number(local.pending) || 0;
            const blocked = Number(local.blocked) || 0;
            assignedPending += pending;
            assignedBlocked += blocked;
            let status = row.querySelector("[data-offline-tally-status]");
            if (pending > 0) {
                status = ensureStatus(row, confirmedElement);
                status.textContent = pendingStatusLabel(pending, labels);
                status.setAttribute("aria-label", pendingAriaLabel(confirmedElement, pending, status.textContent));
            } else if (status) {
                status.remove();
                status = null;
            }
            confirmedElement.hidden = false;
            const link = ensureBlockedLink(row, status || confirmedElement);
            link.textContent = String(blocked) + " " + labels.blocked;
            link.hidden = blocked === 0;
        });

        // Typ inzwischen deaktiviert/geloescht/unsichtbar: keine Row mehr, die
        // Queue-Aktion bleibt dennoch sichtbar und ueber die bestehende
        // Konflikt-/Dead-Letter-UI explizit loeschbar.
        const otherWindows = state.otherWindows || [];
        renderOtherWindows(panel, otherWindows, labels);
        const oldPending = otherWindows.reduce((total, window) => total + window.pending, 0);
        const oldBlocked = otherWindows.reduce((total, window) => total + window.blocked, 0);
        const orphanPending = Math.max(0, (state.pending || 0) - assignedPending - oldPending);
        const orphanBlocked = Math.max(0, (state.blocked || 0) - assignedBlocked - oldBlocked);
        let orphan = panel.querySelector("[data-offline-tally-orphan]");
        if (!orphan && (orphanPending || orphanBlocked)) {
            orphan = document.createElement("a");
            orphan.setAttribute("data-offline-tally-orphan", "");
            orphan.href = CONFLICT_URL;
            orphan.className = "block px-4 py-2 text-[12px] font-semibold text-red-700 underline";
            panel.appendChild(orphan);
        }
        if (orphan) {
            orphan.textContent =
                replaceCount(labels.pending, orphanPending) +
                " · " +
                String(orphanBlocked) +
                " " +
                labels.blocked;
            orphan.hidden = orphanPending === 0 && orphanBlocked === 0;
        }
    }

    async function reconcileOnlinePanel() {
        const useSnapshot = await revalidateFacilitySnapshot();
        await refreshOnlinePanel({ useSnapshot: useSnapshot });
        window.dispatchEvent(new CustomEvent("offline-tally-reconciled"));
    }

    async function renderRevalidatedSnapshot(detail) {
        // Der zentrale Sync-Orchestrator hat Facility-Bundle und Queue bereits in
        // derselben exklusiven Sequenz versoehnt. Hier nur daraus rendern —
        // kein zweiter Bundle-GET und kein eigener Sync-Rerun.
        const status = detail && detail.facilityRevalidation;
        const useSnapshot = status === "refreshed" || status === "not-modified";
        await refreshOnlinePanel({ useSnapshot: useSnapshot });
        window.dispatchEvent(new CustomEvent("offline-tally-reconciled"));
    }

    document.addEventListener("alpine:init", function () {
        Alpine.data("offlineTally", function () {
            return {
                loading: true,
                rows: [],
                snapshotAtLabel: "",
                tallyWindowLabel: "",
                otherWindows: [],
                blockedCount: 0,
                pendingOutsideRows: 0,
                feedback: "",
                submitting: false,
                conflictHref: CONFLICT_URL,
                _labels: defaultLabels,

                init() {
                    this._labels = labelSet(this.$el);
                    window.addEventListener("offline-queue-count", () => this.load());
                    window.addEventListener("offline-tally-reconciled", () => this.load());
                },

                async load() {
                    this.loading = true;
                    try {
                        await ready();
                        const currentStore = store();
                        const facility = currentStore && currentStore.getOfflineFacility
                            ? await currentStore.getOfflineFacility()
                            : null;
                        const tally = facility && facility.tally;
                        const state = await queueState(tally);
                        this.tallyWindowLabel = formatTallyWindow(tally?.window_start, tally?.window_end);
                        this.otherWindows = (state.otherWindows || []).map((window) => ({
                            key: window.windowStart + window.windowEnd,
                            label: formatTallyWindow(window.windowStart, window.windowEnd),
                            pendingLabel: window.pending ? replaceCount(this._labels.pending, window.pending) : "",
                            blockedLabel: window.blocked ? String(window.blocked) + " " + this._labels.blocked : "",
                        }));
                        this.snapshotAtLabel = tally ? formattedSnapshotAt(tally.snapshot_at, this._labels.snapshotAt) : "";
                        this.rows = tally
                            ? (tally.rows || []).map((row) => rowView(row, state, tally, this._labels))
                            : [];
                        const assignedPending = this.rows.reduce(function (total, row) {
                            const local = state.byDocumentType[row.documentTypeId] || {};
                            return total + (Number(local.pending) || 0);
                        }, 0);
                        const otherPending = (state.otherWindows || []).reduce((total, window) => total + window.pending, 0);
                        const otherBlocked = (state.otherWindows || []).reduce((total, window) => total + window.blocked, 0);
                        this.pendingOutsideRows = Math.max(0, (state.pending || 0) - assignedPending - otherPending);
                        this.blockedCount = Math.max(0, (state.blocked || 0) - otherBlocked);
                    } catch (error) {
                        this.rows = [];
                        this.snapshotAtLabel = "";
                        this.tallyWindowLabel = "";
                        this.otherWindows = [];
                        // Loading failures use the existing unavailable state, not a submit error.
                        // eslint-disable-next-line no-console
                        console.error("[offline-tally] load", error);
                    } finally {
                        this.loading = false;
                    }
                },

                async submit(event) {
                    if (this.submitting) return;
                    const form = event.currentTarget;
                    const submitter = event.submitter;
                    this.submitting = true;
                    this.feedback = "";
                    try {
                        let response;
                        try {
                            response = await submitForm(form, submitter);
                            if (!response.ok) throw new Error("TallyHTTP" + response.status);
                        } catch (_error) {
                            this.feedback = this._labels.submitError;
                            return;
                        }
                        // Refs #2513: an acknowledged write stays successful if UI refresh fails.
                        try {
                            form.reset();
                            notifyZeitstromChanged(response);
                            await revalidateFacilitySnapshot();
                        } catch (error) {
                            // eslint-disable-next-line no-console
                            console.error("[offline-tally] refresh", error);
                        }
                        await this.load();
                    } finally {
                        this.submitting = false;
                    }
                },

                get hasRows() {
                    return !this.loading && this.rows.length > 0;
                },
                get hasSnapshotAt() {
                    return this.snapshotAtLabel !== "";
                },
                get isUnavailable() {
                    return !this.loading && this.rows.length === 0;
                },
                get hasBlocked() {
                    return this.blockedCount > 0;
                },
                get hasPendingOutsideRows() {
                    return this.pendingOutsideRows > 0;
                },
                get blockedLabel() {
                    return String(this.blockedCount) + " " + this._labels.blocked;
                },
                get pendingOutsideRowsLabel() {
                    return replaceCount(this._labels.pending, this.pendingOutsideRows);
                },
                get hasFeedback() {
                    return this.feedback !== "";
                },
            };
        });
    });

    document.addEventListener("htmx:afterSwap", function () {
        guardedRefresh();
    });
    // #1926: Eine synthetische SW-Erfolgsantwort ersetzt absichtlich nur den
    // Flash-Bereich, nicht die Tally-Zeile. Deshalb den Key fuer die naechste
    // servergerenderte Tally-Aktion erst nach dem bestaetigten Queue-ACK
    // rotieren. Header und Body werden beim naechsten HTMX-Request wieder aus
    // derselben Quelle gesetzt. Lokal erzeugte Formulare bleiben per-submit.
    document.addEventListener("htmx:configRequest", syncOfflineTallyIdempotencyKey);
    document.addEventListener("htmx:afterRequest", rotateQueuedOfflineTallyIdempotencyKey);

    // #1938/#2653: the full page submits natively online (POST/redirect). Offline
    // a native POST would leave the page for the worker's queue notice, and a
    // second submit could reuse the server-rendered key, so the second contact
    // would vanish in the replay deduplication. Offline the form is therefore
    // sent in place: the queue notice lands in the flash area and the key is
    // rotated per queue ACK. Any other answer is left to the browser.
    function showWorkerNotice(html) {
        const current = document.getElementById("flash-messages");
        if (!current) return;
        const template = document.createElement("template");
        template.innerHTML = html;
        const incoming = template.content.querySelector("#flash-messages");
        current.replaceChildren(...(incoming ? incoming.childNodes : template.content.childNodes));
    }

    async function submitFullPageFormOffline(form) {
        const input = form.querySelector('input[name="idempotency_key"]');
        const key = input && input.value ? input.value : newIdempotencyKey();
        if (input) input.value = key;
        const csrfInput = form.querySelector('input[name="csrfmiddlewaretoken"]');
        const headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Idempotency-Key": key,
            Accept: "text/html",
        };
        const csrf = (csrfInput && csrfInput.value) || csrfToken();
        if (csrf) headers["X-CSRFToken"] = csrf;
        const button = form.querySelector('button[type="submit"]');
        if (button) button.disabled = true;
        try {
            const response = await fetch(new URL(form.getAttribute("action") || TALLY_URL, window.location.href), {
                method: "POST",
                credentials: "same-origin",
                headers: headers,
                body: new URLSearchParams(new FormData(form)).toString(),
            });
            if (response.headers.get("HX-Retarget") === "#flash-messages") {
                if (response.headers.get(OFFLINE_QUEUED_HEADER) === "1") {
                    if (input) input.value = newIdempotencyKey();
                    window.unsavedInput?.settle(form);
                }
                showWorkerNotice(await response.text());
                return;
            }
            if (response.redirected) {
                window.unsavedInput?.settle(form);
                window.location.assign(response.url);
                return;
            }
        } catch (_error) {
            // Fall through: the browser submits the same key, the server deduplicates.
        } finally {
            if (button) button.disabled = false;
        }
        // No submit event follows here, so say that the numbers are on their way.
        window.unsavedInput?.settle(form);
        HTMLFormElement.prototype.submit.call(form);
    }

    document.addEventListener("submit", function (event) {
        const form = event.target;
        if (!form || !form.matches || !form.matches("form[data-offline-tally-form][data-tally-page-form]")) return;
        if (navigator.onLine !== false) return;
        event.preventDefault();
        submitFullPageFormOffline(form);
    });

    function htmxNumberButton(event) {
        const detail = (event && event.detail) || {};
        const request = detail.requestConfig || {};
        if (String(request.verb || "").toLowerCase() !== "get") return null;
        try {
            const requestedUrl = new URL(request.path || "", window.location.origin);
            if (requestedUrl.origin !== window.location.origin || requestedUrl.pathname !== TALLY_URL) {
                return null;
            }
        } catch (_error) {
            return null;
        }
        const source = detail.elt || request.elt || event.target;
        if (!source || !source.closest) return null;
        return source.closest('[data-testid^="tally-increment-"]');
    }

    function renderHtmxNumberFallback(event) {
        const button = htmxNumberButton(event);
        if (!button) return false;
        const row = button.closest('[data-testid^="tally-row-"]');
        const documentTypeId = row ? typeIdFromRow(row) : "";
        const snapshotRow = warmSnapshotRow(documentTypeId);
        if (!snapshotRow || !["number", "form"].includes(snapshotRow.mode)) return false;
        renderWarmNumberForm(button, snapshotRow);
        if (event.preventDefault) event.preventDefault();
        return true;
    }

    // Lie-Fi: Der SW beantwortet einen fehlgeschlagenen HTMX-GET bewusst mit
    // einem 200-Offline-Banner. Nur dieser eindeutige Sentinel sowie echte
    // Netz-/Timeout-Events duerfen auf das lokale Zahlenformular fallen.
    // Fachliche 403/404 bleiben HTMX-Fehler und werden nie umgedeutet.
    document.addEventListener("htmx:beforeSwap", function (event) {
        const detail = event.detail || {};
        const response = (detail.xhr && detail.xhr.response) || "";
        const isOfflineBanner =
            detail.xhr &&
            detail.xhr.status === 200 &&
            String(response).includes('data-testid="offline-partial-banner"');
        if (isOfflineBanner && renderHtmxNumberFallback(event)) {
            detail.shouldSwap = false;
        }
    });
    document.addEventListener("htmx:sendError", renderHtmxNumberFallback);
    document.addEventListener("htmx:timeout", renderHtmxNumberFallback);

    // Warm geladener NUMBER-Einstieg: htmx wuerde sonst zuerst ein dynamisches
    // GET-Partial holen, das offline nicht existiert. Im Offline-Zustand baut
    // dieser Capture-Handler das Formular aus dem verschluesselten v2-Snapshot
    // und stoppt die HTMX-Netzabhaengigkeit. Ohne geeigneten Snapshot greift er
    // nicht ein (fail-closed).
    document.addEventListener(
        "click",
        function (event) {
            if (navigator.onLine !== false) return;
            const button = event.target.closest('[data-testid^="tally-increment-"]');
            if (!button) return;
            const row = button.closest('[data-testid^="tally-row-"]');
            const documentTypeId = row ? typeIdFromRow(row) : "";
            const snapshotRow = warmSnapshotRow(documentTypeId);
            if (!snapshotRow || !["number", "form"].includes(snapshotRow.mode)) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            renderWarmNumberForm(button, snapshotRow);
        },
        true
    );
    window.addEventListener("offline-queue-count", function () {
        // Jede Queue-Aenderung (auch Event/WorkItem) aktualisiert nur den
        // lokalen, verschluesselt abgeleiteten Pending-/Blocked-Stand. Das
        // Facility-Bundle wird erst nach einem abgeschlossenen Sync neu
        // validiert, damit dieser globale Zaehler nicht das 120/h-Limit leert.
        guardedRefresh();
    });
    // #1916 aktualisiert ausschließlich die autoritativen Count-Spans. Der
    // lokale Renderer setzt danach Pending/Blocked erneut darüber, ohne eine
    // offene NUMBER-Form oder die Row-/Action-Struktur auszutauschen.
    window.addEventListener("zeitstrom:tally-counts-updated", function () {
        guardedRefresh();
    });
    // Dieses Event wird vom spaeter geladenen sync-orchestrator.js sowohl
    // fuer den eigenen Abschluss als auch fuer Cross-Tab-Broadcasts erzeugt.
    // Registrierung vor dessen Script ist gewollt und schliesst das
    // extra_js/base.html-Ladereihenfolge-Race.
    window.addEventListener("offline-sync-finished", function (event) {
        renderRevalidatedSnapshot(event.detail).catch(function (error) {
            // eslint-disable-next-line no-console
            console.error("[offline-tally] sync-finished render", error);
        });
    });

    let fallbackReconcilePromise = null;
    let fallbackOnlineInstalled = false;

    function requestFallbackReconcile() {
        if (fallbackReconcilePromise) return fallbackReconcilePromise;
        fallbackReconcilePromise = reconcileOnlinePanel().finally(function () {
            fallbackReconcilePromise = null;
        });
        return fallbackReconcilePromise;
    }

    function installOrchestratorFallback() {
        if (fallbackOnlineInstalled || window.syncOrchestrator) return;
        fallbackOnlineInstalled = true;
        window.addEventListener("online", requestFallbackReconcile);
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", function () {
            guardedRefresh();
            // In der Produktreihenfolge ist der Sync-Orchestrator jetzt geladen.
            // Nur echte Alt-/Teilseiten ohne ihn erhalten einen eigenen,
            // koaleszierten Online-Fallback.
            installOrchestratorFallback();
        });
    } else {
        guardedRefresh();
        installOrchestratorFallback();
    }

    window.offlineTallyUi = {
        refreshOnlinePanel: refreshOnlinePanel,
        reconcileOnlinePanel: reconcileOnlinePanel,
        renderRevalidatedSnapshot: renderRevalidatedSnapshot,
        submitForm: submitForm,
        renderWarmNumberForm: renderWarmNumberForm,
    };
})();
