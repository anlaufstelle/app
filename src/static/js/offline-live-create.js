(() => {
    "use strict";

    const states = new WeakMap();

    // The region stays in the tree while empty; only its text changes, so each message is announced.
    function notify(form, message) {
        const status = form.querySelector("[data-live-offline-status]");
        if (!status) return;
        status.textContent = message || "";
    }

    function feedback(field, status) {
        if (!field || !status) return;
        field.setAttribute("aria-invalid", "true");
        const description = field.getAttribute("aria-describedby") || "";
        if (!description.split(/\s+/).includes(status.id)) {
            field.setAttribute("aria-describedby", [description, status.id].filter(Boolean).join(" "));
            field.addEventListener("change", () => {
                field.removeAttribute("aria-invalid");
                if (description) field.setAttribute("aria-describedby", description);
                else field.removeAttribute("aria-describedby");
                status.textContent = "";
            }, {once: true});
        }
        field.focus();
    }

    function eventTimeIsValid(form, data) {
        const time = data.get("occurred_at");
        // UTC has no clock changes; without the app zone the device zone is the closer guess.
        const timeZone = window.offlineFormFields.appTimeZone(form, null) || undefined;
        const status = window.offlineFormFields.wallClockStatus(time, timeZone);
        const notice = form.querySelector("[data-live-offline-status]");
        if (status === "nonexistent") {
            notify(form, form.dataset.localTimeMissing);
            const timeInput = form.elements.namedItem("occurred_at");
            const visible = timeInput?.previousElementSibling?.querySelector("[data-app-date-visible]");
            feedback(visible || timeInput, notice);
            return false;
        }

        if (status === "ambiguous" && !["0", "1"].includes(data.get("occurred_at_fold"))) {
            let fold = form.elements.namedItem("occurred_at_fold");
            if (!fold) {
                const template = form.querySelector("[data-live-offline-fold]");
                if (!template) return false;
                template.before(template.content.cloneNode(true));
                fold = form.elements.namedItem("occurred_at_fold");
                const timeInput = form.elements.namedItem("occurred_at");
                timeInput.addEventListener("change", () => { fold.value = ""; });
            }
            notify(form, form.dataset.localTimeAmbiguous);
            feedback(fold, notice);
            return false;
        }
        if (status !== "ambiguous") data.delete("occurred_at_fold");
        return true;
    }

    function formParts(form) {
        const status = form.querySelector("[data-live-offline-status]");
        const again = form.querySelector("[data-live-offline-again]");
        return [...form.children].filter(part => !part.contains(status) && !part.contains(again));
    }

    // Like the offline-opened form: once stored locally, the entry is done. A
    // further submit would store or post a second entry, so only a fresh form
    // remains. The fields leave the tab order and editing, so no correction
    // can look saved; every further attempt lands on the way to a fresh form.
    // Runs again on each attempt: type switches and person changes free the
    // buttons.
    function showSaved(form) {
        for (const button of form.querySelectorAll('button[type="submit"], input[type="submit"], button:not([type])')) {
            button.disabled = true;
        }
        const status = form.querySelector("[data-live-offline-status]");
        const again = form.querySelector("[data-live-offline-again]");
        for (const part of formParts(form)) {
            part.setAttribute("inert", "");
            part.classList.add("opacity-60");
        }
        if (!again) return;
        again.hidden = false;
        if (status?.id) again.setAttribute("aria-describedby", status.id);
        again.focus();
    }

    function takeFormData(data) {
        const values = Object.create(null);
        for (const [name, value] of data) {
            if (typeof value !== "string") continue;
            if (name in values) values[name] = [].concat(values[name], value);
            else values[name] = value;
        }
        return values;
    }

    const INPUT_TYPES = {url: "link", number: "number", date: "date", time: "time"};

    // The field type an input stands for (Refs #3350). Only a yes/no box has no value of its own.
    function fieldType(input) {
        if (input.type === "checkbox") return input.hasAttribute("value") ? "multi_select" : "boolean";
        if (input.matches("select")) return input.multiple ? "multi_select" : "select";
        return input.matches("textarea") ? "textarea" : INPUT_TYPES[input.type] || "text";
    }

    // What the offline form records too: a field can change its type before the transfer.
    function fieldTypes(form, data) {
        const types = {};
        for (const name of new Set(data.keys())) {
            const input = form.querySelector(`[name="${CSS.escape(name)}"]`);
            // A removed field sends its value hidden, which says nothing about its type.
            if (input && !input.hasAttribute("data-removed-value")) types[name] = fieldType(input);
        }
        return types;
    }

    async function save(form, data, state, fingerprint, saveAndContinue) {
        const isEvent = form.dataset.liveOfflineCreate === "event";
        const client = data.get("client") || "";
        const type = data.get("document_type") || "";
        data.delete("csrfmiddlewaretoken");
        data.delete("client");
        data.delete("_save_and_new");
        for (const list of ["_offered_fields", "_removed_fields", "_withheld_fields", "_discarded_fields"]) {
            data.delete(list);
        }

        const focused = document.activeElement;
        const locked = formParts(form).filter(part => !part.hasAttribute("inert"));
        for (const part of locked) part.setAttribute("inert", "");
        const draft = isEvent && window.autosave?.holdSubmissionDraft?.(form, data.get("_autosave_token"));
        try {
            form.setAttribute("aria-busy", "true");
            let record;
            if (isEvent) {
                if (draft) await draft.pending;
                const options = {
                    occurredAt: data.get("occurred_at") || "",
                    occurredAtFold: data.get("occurred_at_fold") || "",
                    casePk: data.get("case") || "",
                    documentTypeName: form.elements.namedItem("document_type")?.selectedOptions?.[0]?.textContent?.trim() || "",
                    ...(draft ? {confirmedDraft: draft.confirmedDraft} : {}),
                };
                for (const key of ["document_type", "occurred_at", "occurred_at_fold", "case"]) data.delete(key);
                options.fieldTypes = fieldTypes(form, data);
                record = await window.offlineEdit.markEventNew(client, type, takeFormData(data), options);
            } else {
                // Only a document type brings fields whose type can change.
                for (const [name, kind] of type ? Object.entries(fieldTypes(form, data)) : []) {
                    data.append("_field_types", name + ":" + kind);
                }
                record = await window.offlineEdit.markWorkItemNew(client, takeFormData(data));
            }
            state.pk = record?.pk;
            state.saved = fingerprint;
            notify(form, form.dataset.localSaved);
            showSaved(form);
            if (navigator.onLine) window.syncOrchestrator?.requestSync?.("form-capture");
            if (isEvent && saveAndContinue) {
                const next = new URL(form.action || location.href, location.origin);
                next.search = "";
                next.searchParams.set("document_type", type);
                location.assign(next);
            }
        } catch (_error) {
            notify(form, form.dataset.localError);
            if (!state.saved) {
                draft?.release?.();
                for (const part of locked) part.removeAttribute("inert");
                if (form.contains(focused)) focused.focus();
            }
        } finally {
            state.saving = false;
            form.removeAttribute("aria-busy");
        }
    }

    window.addEventListener("offline-write-result", (event) => {
        const form = document.querySelector("form[data-live-offline-create]");
        const result = event.detail;
        if (!form || !result?.pk || states.get(form)?.pk !== result.pk) return;
        if (result.status === "synced") notify(form, form.dataset.localConfirmed);
        if (result.status === "conflict") notify(form, form.dataset.localSyncProblem);
        if (["dead", "revoked"].includes(result.status)) notify(form, form.dataset.localRejected);
    });

    document.addEventListener("submit", (event) => {
        const form = event.target;
        if (event.defaultPrevented || !form.matches?.("form[data-live-offline-create]")) return;
        const state = states.get(form) || {saving: false, saved: ""};
        if (navigator.onLine !== false && !state.saved && !state.saving) return;
        if (state.saving || state.saved) {
            event.preventDefault();
            if (state.saved) showSaved(form);
            if (state.saved && navigator.onLine) window.syncOrchestrator?.requestSync?.("form-capture");
            return;
        }
        const data = new FormData(form);
        const fingerprint = JSON.stringify([...data].filter(([, value]) => typeof value === "string"));
        if (navigator.onLine !== false) return;

        event.preventDefault();
        if ([...data.values()].some((value) => typeof value !== "string" && value.size > 0)) {
            notify(form, form.dataset.localUploadUnavailable);
            return;
        }
        if (form.dataset.liveOfflineCreate === "event" && !eventTimeIsValid(form, data)) return;
        state.saving = true;
        states.set(form, state);
        void save(form, data, state, fingerprint, event.submitter?.name === "_save_and_new");
    });
})();
