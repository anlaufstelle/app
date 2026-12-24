(() => {
    "use strict";

    const dialog = document.getElementById("document-type-switch");
    const picker = document.querySelector("select[name='document_type'][hx-target]");
    if (!dialog || !picker || !window.htmx) return;

    const form = picker.form;
    const fields = form?.querySelector(picker.getAttribute("hx-target"));
    if (!fields) return;
    const loading = form.querySelector("[data-type-switch-loading]");
    const error = form.querySelector("[data-type-switch-error]");
    const articleButtons = form.querySelectorAll("[data-article-save]");
    // Refs #3043: the save buttons of the create pages; the contact form binds its own state.
    const saveButtons = form.querySelectorAll("[data-type-switch-save]");
    const typeHint = form.querySelector("[data-article-type-hint]");
    const list = document.getElementById("document-type-switch-fields");
    const marker = 'input[name="__article_fields_type"]';
    const typeOf = (root) => root.querySelector(marker)?.value
        ?? root.querySelector("[data-loaded-document-type]")?.dataset.loadedDocumentType;
    let loadedType = typeOf(fields) ?? picker.value;
    const initialType = loadedType;
    // Server-rendered values count as input when they come from a template, a saved record
    // (the series entry carries the last contact over) or a rejected save.
    const prefilled = form.hasAttribute("data-autosave-template-prefilled")
        || form.hasAttribute("data-autosave-server-prefilled")
        || form.hasAttribute("data-type-switch-prefilled")
        || fields.querySelector("[data-submitted-values]")
        || document.querySelector("[data-quick-template-choices] [aria-current='true']");
    let requestedType = null;
    let request = null;
    let pending = null;
    let transfer = null;

    picker.setAttribute("hx-sync", "this:replace");

    // Point a locked save button at the visible reason, or drop the reference.
    function describe(button, reason) {
        if (reason?.id) button.setAttribute("aria-describedby", reason.id);
        else button.removeAttribute("aria-describedby");
    }

    function update() {
        const busy = request !== null || pending !== null;
        const reason = request !== null ? loading : null;
        // The status region stays in the tree; setting its text announces the loading.
        loading.textContent = request === null ? "" : loading.dataset.loadingText || "";
        fields.setAttribute("aria-busy", String(request !== null));
        // An article without a loaded type cannot be saved; the hint says so while none is chosen.
        // After a failed load the buttons are free again like the others: the submit guard below
        // refuses the stale type and shows the error with its retry button.
        if (typeHint) typeHint.hidden = Boolean(picker.value);
        for (const button of articleButtons) {
            button.disabled = busy || !loadedType;
            describe(button, reason ?? (picker.value ? null : typeHint));
        }
        for (const button of saveButtons) {
            button.disabled = busy;
            describe(button, reason);
        }
    }

    function fieldMap(root) {
        return new Map([...root.querySelectorAll("[data-field-slug]")].map((field) => [field.dataset.fieldSlug, field]));
    }

    // date-input-i18n.js submits date and time fields through a hidden input next to an unnamed text input.
    const kind = (control) => control.dataset.appDateKind ?? control.type;

    function controls(field) {
        return [...(field?.querySelectorAll(
            "input[name]:not([type=hidden]), input[name][data-app-date-transport], select[name], textarea[name]"
        ) ?? [])];
    }

    function isChoice(control) {
        return control.type === "checkbox" || control.type === "radio";
    }

    function hasInput(control) {
        const countPrefill = prefilled && loadedType === initialType;
        if (isChoice(control)) return control.checked !== control.defaultChecked || (countPrefill && control.checked);
        if (control.type === "file") return control.files.length > 0;
        if (control.type === "hidden") {
            return Boolean(control.value) && (countPrefill || control.value !== control.dataset.appDateStepBase);
        }
        if (control.tagName === "SELECT") {
            const defaultOption = [...control.options].find((option) => option.defaultSelected) ?? control.options[0];
            return Boolean(control.value) && (countPrefill || control.value !== defaultOption?.value);
        }
        return Boolean(control.value) && (countPrefill || control.value !== control.defaultValue);
    }

    function matchingControl(old, candidates, switching) {
        // Replacement and removal controls address attachment entries from the old type.
        if (switching && old.closest("[data-entry-id]")) return undefined;
        return candidates.find((next) => next.name === old.name && kind(next) === kind(old)
            && (!isChoice(old) || next.value === old.value)
            && (next.tagName !== "SELECT" || !old.value || [...next.options].some((option) => option.value === old.value)));
    }

    function changes(fragment, switching) {
        const nextFields = fieldMap(fragment);
        const lost = [];
        for (const [slug, field] of fieldMap(fields)) {
            const candidates = controls(nextFields.get(slug));
            if (controls(field).some((input) => hasInput(input) && !matchingControl(input, candidates, switching))) {
                lost.push(field.dataset.fieldLabel);
            }
        }
        // Refs #3386: the question about removed fields goes away with the fields of the old type.
        for (const item of fields.querySelectorAll("[data-removed-field]")) {
            if (!item.querySelector("[name='_discarded_fields']")?.checked) lost.push(item.dataset.removedLabel);
        }
        return lost;
    }

    function restore(previousFields, switching) {
        for (const [slug, field] of fieldMap(fields)) {
            const candidates = controls(field);
            for (const old of controls(previousFields.get(slug))) {
                const next = matchingControl(old, candidates, switching);
                if (!next) continue;
                if (isChoice(old)) next.checked = old.checked;
                else if (old.type === "file") next.files = old.files;
                else {
                    if (next.matches("[x-app-date], [data-app-date-transport]")) {
                        next.dataset.appDateStepBase ??= next.defaultValue;
                    }
                    next.value = old.value;
                }
            }
        }
    }

    picker.addEventListener("htmx:beforeRequest", (event) => {
        request = event.detail.xhr;
        requestedType = picker.value;
        error.hidden = true;
        update();
    });

    fields.addEventListener("htmx:beforeSwap", (event) => {
        const {xhr, serverResponse} = event.detail;
        if (xhr !== request) {
            event.detail.shouldSwap = false;
            return;
        }
        if (xhr.status !== 200) {
            event.detail.shouldSwap = false;
            error.hidden = false;
            return;
        }
        const fragment = document.createElement("template");
        fragment.innerHTML = serverResponse;
        if (requestedType !== picker.value || typeOf(fragment.content) !== requestedType) {
            event.detail.shouldSwap = false;
            error.hidden = false;
            return;
        }
        const switching = loadedType !== requestedType;
        const lost = changes(fragment.content, switching);
        transfer = {previousFields: fieldMap(fields), switching};
        if (!lost.length) return;

        event.detail.shouldSwap = false;
        pending = serverResponse;
        list.replaceChildren(...lost.map((label) => {
            const item = document.createElement("li");
            item.textContent = label;
            return item;
        }));
        dialog.returnValue = "";
        dialog.showModal();
    });

    fields.addEventListener("htmx:afterSwap", () => {
        if (transfer) restore(transfer.previousFields, transfer.switching);
        transfer = null;
        loadedType = typeOf(fields) ?? picker.value;
        update();
    });

    picker.addEventListener("htmx:afterRequest", (event) => {
        const {xhr, successful} = event.detail;
        if (xhr !== request) return;
        request = null;
        if (!successful) error.hidden = false;
        update();
    });

    dialog.addEventListener("close", () => {
        const response = pending;
        pending = null;
        if (dialog.returnValue === "change") {
            window.htmx.swap(fields, response, {swapStyle: "innerHTML", settleDelay: 0});
        } else {
            transfer = null;
            picker.value = loadedType;
        }
        picker.focus({preventScroll: true});
        update();
    });

    form.querySelector("[data-type-switch-retry]").addEventListener("click", (event) => {
        event.preventDefault();
        picker.focus({preventScroll: true});
        window.htmx.trigger(picker, "change");
    });

    form.addEventListener("submit", (event) => {
        if (event.submitter?.value === "load_fields" || event.submitter?.value === "confirm_type"
            || event.submitter?.value === "keep_type") return;
        if (!request && !pending && picker.value === loadedType) return;
        event.preventDefault();
        if (!request && !pending) error.hidden = false;
    }, true);

    update();
})();
