(() => {
    "use strict";

    const states = new WeakMap();

    function notify(form, message) {
        const status = form.querySelector("[data-live-offline-status]");
        if (!status) return;
        status.textContent = message || "";
        status.hidden = !message;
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
                status.hidden = true;
            }, {once: true});
        }
        field.focus();
    }

    function eventTimeIsValid(form, data) {
        const time = data.get("occurred_at");
        const status = window.offlineFormFields.wallClockStatus(time, window.offlineFormFields.appTimeZone(form));
        const notice = form.querySelector("[data-live-offline-status]");
        if (status === "nonexistent") {
            notify(form, form.dataset.localTimeMissing);
            feedback(form.elements.namedItem("occurred_at"), notice);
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

    function takeFormData(data) {
        const values = Object.create(null);
        for (const [name, value] of data) {
            if (typeof value !== "string") continue;
            if (name in values) values[name] = [].concat(values[name], value);
            else values[name] = value;
        }
        return values;
    }

    async function save(form, data, state, fingerprint, saveAndContinue) {
        const isEvent = form.dataset.liveOfflineCreate === "event";
        const client = data.get("client") || "";
        data.delete("csrfmiddlewaretoken");
        data.delete("client");
        data.delete("_save_and_new");

        try {
            form.setAttribute("aria-busy", "true");
            let record;
            if (isEvent) {
                const type = data.get("document_type") || "";
                const options = {
                    occurredAt: data.get("occurred_at") || "",
                    occurredAtFold: data.get("occurred_at_fold") || "",
                    casePk: data.get("case") || "",
                    documentTypeName: form.elements.namedItem("document_type")?.selectedOptions?.[0]?.textContent?.trim() || "",
                };
                for (const key of ["document_type", "occurred_at", "occurred_at_fold", "case"]) data.delete(key);
                record = await window.offlineEdit.markEventNew(client, type, takeFormData(data), options);
            } else {
                record = await window.offlineEdit.markWorkItemNew(client, takeFormData(data));
            }
            state.pk = record?.pk;
            state.saved = fingerprint;
            notify(form, form.dataset.localSaved);
            if (navigator.onLine) window.syncOrchestrator?.requestSync?.("form-capture");
            if (isEvent && saveAndContinue) {
                const next = new URL(form.action || location.href, location.origin);
                next.search = "";
                next.searchParams.set("document_type", form.elements.namedItem("document_type").value);
                location.assign(next);
            }
        } catch (_error) {
            notify(form, form.dataset.localError);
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
        if (navigator.onLine !== false && !state.saved) return;
        const data = new FormData(form);
        const fingerprint = JSON.stringify([...data].filter(([, value]) => typeof value === "string"));
        if (state.saving || (state.saved && state.saved === fingerprint)) {
            event.preventDefault();
            if (state.saved === fingerprint && navigator.onLine) window.syncOrchestrator?.requestSync?.("form-capture");
            return;
        }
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
