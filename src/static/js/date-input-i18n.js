/** Application-language date entry, with native ISO fallback (Refs #2603, #710). */
(function () {
    "use strict";
    const fields = new WeakMap();
    const kinds = ["date", "time", "datetime-local"];

    function language(element = document.documentElement) {
        return (element.closest?.("[data-date-language]")?.dataset.dateLanguage || document.documentElement.lang || "de").split("-")[0];
    }

    function parse(value, kind, language) {
        if (value === "") return "";
        let date = value;
        let time = "";
        if (kind === "datetime-local") {
            const parts = value.split(" ");
            if (parts.length !== 2) return null;
            [date, time] = parts;
        } else if (kind === "time") time = value;
        if (kind !== "time") {
            const match = language === "de" ? /^(\d{2})\.(\d{2})\.(\d{4})$/.exec(date) : /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
            if (!match) return null;
            const [year, month, day] = language === "de" ? [match[3], match[2], match[1]] : match.slice(1);
            const y = Number(year), m = Number(month), d = Number(day);
            const leap = y % 4 === 0 && (y % 100 !== 0 || y % 400 === 0);
            const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
            if (y < 1 || m < 1 || m > 12 || d < 1 || d > days[m - 1]) return null;
            date = `${year}-${month}-${day}`;
        }
        if (kind !== "date") {
            const match = /^(\d{2}):(\d{2})(?::(\d{2})(\.\d{1,3})?)?$/.exec(time);
            if (!match || Number(match[1]) > 23 || Number(match[2]) > 59 || Number(match[3] || 0) > 59) return null;
        }
        return kind === "date" ? date : kind === "time" ? time : `${date}T${time}`;
    }

    function format(value, kind, language) {
        if (!value) return "";
        if (kind === "time") return value;
        const [date, time] = value.split("T");
        const parts = date.split("-");
        const display = language === "de" && parts.length === 3 ? `${parts[2]}.${parts[1]}.${parts[0]}` : date;
        return kind === "datetime-local" && time ? `${display} ${time}` : display;
    }

    function numeric(value, kind) {
        if (kind === "date") return Date.parse(value + "T00:00:00Z") / 86400000;
        if (kind === "datetime-local") return Date.parse(value + "Z") / 1000;
        const [h, m, s = "0"] = value.split(":");
        return Number(h) * 3600 + Number(m) * 60 + Number(s);
    }

    function addPicker(control, visible, transport, kind, fieldLanguage) {
        const picker = document.createElement("input");
        picker.type = kind;
        if (picker.type !== kind) return null;

        const button = document.createElement("button");
        button.type = "button";
        button.className = "app-date-picker-button";
        button.dataset.appDatePickerButton = "";
        if (visible.id) button.id = visible.id + "__picker";
        const labels = {
            date: ["Kalender öffnen", "Open calendar"],
            time: ["Uhrzeit auswählen", "Choose a time"],
            "datetime-local": ["Datum und Uhrzeit auswählen", "Choose date and time"],
        };
        const label = transport.getAttribute("data-date-picker-" + kind) || labels[kind][fieldLanguage === "de" ? 0 : 1];
        button.setAttribute("aria-label", label);
        button.title = label;
        button.textContent = "▾";

        picker.className = "app-date-picker-input";
        // Only the visible field can validate exceptions for unchanged dates.
        picker.setAttribute("form", "");
        picker.dataset.appDatePickerInput = "";
        picker.setAttribute("aria-label", label);
        picker.setAttribute("aria-hidden", "true");
        picker.tabIndex = -1;
        control.append(button, picker);

        function close() {
            delete picker.dataset.inline;
            picker.setAttribute("aria-hidden", "true");
            picker.tabIndex = -1;
            visible.focus();
        }
        picker.addEventListener("input", event => event.stopPropagation());
        picker.addEventListener("change", event => {
            event.stopPropagation();
            visible.value = format(picker.value, kind, fieldLanguage);
            visible.dispatchEvent(new Event("change", { bubbles: true }));
            close();
        });
        picker.addEventListener("keydown", event => {
            if (event.key === "Escape") {
                event.stopPropagation();
                close();
            }
        });
        button.addEventListener("click", () => {
            if (Object.hasOwn(picker.dataset, "inline")) {
                close();
                return;
            }
            picker.value = parse(visible.value, kind, fieldLanguage) ?? transport.value;
            // Gecko opens a calendar for datetime-local and has no standalone time popup.
            const needsTimeControl = /Firefox\//.test(navigator.userAgent) && kind !== "date";
            if (!needsTimeControl && typeof picker.showPicker === "function") {
                try {
                    picker.showPicker();
                    return;
                } catch (error) {
                    if (!(error instanceof DOMException)) throw error;
                }
            }
            picker.dataset.inline = "";
            picker.removeAttribute("aria-hidden");
            picker.tabIndex = 0;
            picker.focus();
            if (needsTimeControl && kind === "datetime-local") picker.showPicker?.();
        });
        return { update() {
            for (const attr of ["min", "max", "step", "disabled", "readonly"]) {
                if (transport.hasAttribute(attr)) picker.setAttribute(attr, transport.getAttribute(attr));
                else picker.removeAttribute(attr);
            }
            if (transport.dataset.dateMinWhenChanged) picker.min = transport.dataset.dateMinWhenChanged;
            if (transport.dataset.dateMaxWhenChanged) picker.max = transport.dataset.dateMaxWhenChanged;
            // Use the same step origin as the text field even after repeated picks.
            picker.defaultValue = transport.dataset.appDateStepBase;
            button.disabled = picker.disabled || picker.readOnly;
        } };
    }

    function enhance(transport) {
        if (fields.has(transport)) return fields.get(transport);
        const restored = transport.dataset.appDateTransport === "true";
        const kind = transport.dataset.appDateKind || transport.type;
        if (!kinds.includes(kind)) return null;
        transport.dataset.appDateKind = kind;
        // A history snapshot retains markup, but not the clone's listeners.
        if (transport.previousElementSibling?.matches("[data-app-date-visible], [data-app-date-control]")) {
            transport.previousElementSibling.remove();
        }
        const fieldLanguage = language(transport);
        const initialISO = transport.value || transport.getAttribute("value") || "";
        const focused = document.activeElement;
        const moveFocus = focused === transport || (transport.autofocus && focused === document.body);
        transport.dataset.appDateStepBase ??= initialISO;
        const visible = transport.cloneNode(false);
        // Keep labels and accessibility metadata on the visible control only.
        for (const attr of [...visible.attributes]) {
            if (/^(x-|:|@)/.test(attr.name) || attr.name === "name") visible.removeAttribute(attr.name);
        }
        visible.removeAttribute("data-app-date-transport");
        if (restored && visible.id) visible.id = visible.id.replace(/__iso$/, "");
        for (const attr of ["data-testid", "data-wi-field"]) {
            const key = "data-app-original-" + attr.slice(5);
            if (transport.hasAttribute(attr)) transport.setAttribute(key, transport.getAttribute(attr));
            if (transport.hasAttribute(key)) visible.setAttribute(attr, transport.getAttribute(key));
        }
        visible.type = "text";
        visible.autocomplete = "off";
        visible.placeholder = (kind === "time" ? transport.dataset.dateTimePlaceholder : transport.dataset.datePlaceholder) || "";
        visible.value = format(transport.value || transport.getAttribute("value") || "", kind, fieldLanguage);
        visible.dataset.appDateVisible = "true";
        const control = document.createElement("span");
        control.className = "app-date-control";
        control.dataset.appDateControl = "";
        control.append(visible);
        const picker = addPicker(control, visible, transport, kind, fieldLanguage);
        let draft = parse(visible.value, kind, fieldLanguage) === null;
        let lastTransport = transport.value;
        const valueObserver = new MutationObserver(() => update());
        valueObserver.observe(transport, { attributes: true, attributeFilter: ["value"] });
        const form = transport.form;
        const reset = () => queueMicrotask(() => {
            transport.value = initialISO;
            transport.dispatchEvent(new Event("input", { bubbles: true }));
            update(true);
        });
        const state = { visible, transport, kind, sync, update, destroy() {
            valueObserver.disconnect();
            form?.removeEventListener("reset", reset);
            fields.delete(transport);
            fields.delete(visible);
            control.remove();
        } };
        fields.set(transport, state);
        fields.set(visible, state);
        if (!restored) transport.id = transport.id ? transport.id + "__iso" : "";
        transport.type = "hidden";
        transport.removeAttribute("autofocus");
        transport.dataset.appDateTransport = "true";
        transport.removeAttribute("data-testid");
        transport.removeAttribute("data-wi-field");
        transport.before(control);
        visible.addEventListener("input", sync);
        visible.addEventListener("change", () => {
            sync();
            transport.dispatchEvent(new Event("change", { bubbles: true }));
        });
        form?.addEventListener("reset", reset);
        update();
        if (moveFocus) visible.focus();
        return state;

        function update(force = false) {
            for (const attr of ["min", "max", "step", "disabled", "readonly", "required", "aria-invalid", "aria-describedby"]) {
                if (transport.hasAttribute(attr)) visible.setAttribute(attr, transport.getAttribute(attr));
                else visible.removeAttribute(attr);
            }
            picker?.update();
            if (force || (!draft && document.activeElement !== visible) || transport.value !== lastTransport) {
                visible.value = format(transport.value, kind, fieldLanguage);
                draft = false;
            }
            lastTransport = transport.value;
            validateValue(false);
        }

        function validateValue(write) {
            const iso = parse(visible.value, kind, fieldLanguage);
            let message = "";
            if (iso === null) message = transport.dataset.dateInvalid || "Invalid date or time.";
            else if (!iso && visible.required) message = transport.dataset.dateRequired || "This field is required.";
            else if (iso) {
                // Compare numeric wall clocks, never browser-locale or timezone conversions.
                const n = numeric(iso, kind);
                const min = iso === transport.min ? transport.min : transport.dataset.dateMinWhenChanged || transport.min;
                const max = iso === transport.max ? transport.max : transport.dataset.dateMaxWhenChanged || transport.max;
                if (min && n < numeric(min, kind)) message = transport.dataset.msgTooEarly || transport.dataset.dateRange || "Value is too early.";
                else if (max && n > numeric(max, kind)) message = transport.dataset.msgTooLate || transport.dataset.dateRange || "Value is too late.";
                else if (transport.step !== "any") {
                    const step = Number(transport.step || (kind === "date" ? 1 : 60));
                    const base = numeric(transport.min || transport.dataset.appDateStepBase || (kind === "date" ? "1970-01-01" : kind === "time" ? "00:00" : "1970-01-01T00:00"), kind);
                    const remainder = Math.abs((n - base) / step - Math.round((n - base) / step));
                    if (step > 0 && remainder > 0.000001) message = transport.dataset.dateStep || "Invalid time precision.";
                }
            }
            visible.setCustomValidity(message);
            if (write) {
                // Invalid text must never submit or replay the last valid ISO value.
                transport.value = iso ?? "";
                draft = Boolean(message);
                lastTransport = transport.value;
                transport.dispatchEvent(new Event("input", { bubbles: true }));
            }
            return !message;
        }
        function sync() { return validateValue(true); }
    }

    function validate(root) {
        const form = root?.closest?.("form") || root;
        const invalid = [...(form?.querySelectorAll?.("[data-app-date-visible]") || [])].find(input => !input.disabled && !input.checkValidity());
        if (invalid) { invalid.focus(); invalid.reportValidity(); return false; }
        return true;
    }

    function setISO(input, value) {
        const state = fields.get(input);
        if (state) { state.transport.value = value; state.update(true); }
        else input.value = value;
    }
    window.appDateFields = { language, parse, format, enhance, validate, setISO };
    document.addEventListener("htmx:oobBeforeSwap", event => {
        const { target, fragment } = event.detail;
        const active = document.activeElement;
        if (!active?.matches("[data-app-date-picker-button]") || !target.contains(active)) return;
        const id = active.previousElementSibling.id;
        if (!id) return;
        const replacement = fragment.querySelector("#" + CSS.escape(id));
        // HTMX restores focus by ID before Alpine initializes the replacement.
        if (replacement) enhance(replacement);
    });
    document.addEventListener("submit", event => {
        if (!event.target.noValidate && !validate(event.target)) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    document.addEventListener("alpine:init", () => {
        // The directive owns the visible control; x-model stays on the ISO transport.
        Alpine.addInitSelector(() => "[x-app-date]");
        Alpine.directive("app-date", (el, _binding, { effect, cleanup }) => {
            let state;
            const refresh = () => {
                state ||= enhance(el);
                state?.update();
            };
            const observer = new MutationObserver(refresh);
            observer.observe(el, { attributes: true, attributeFilter: ["type", "min", "max", "step", "disabled", "readonly", "required", "aria-invalid", "aria-describedby"] });
            queueMicrotask(() => effect(() => {
                const modelValue = el._x_model?.get();
                if (modelValue !== undefined && state) el.value = modelValue ?? "";
                refresh();
            }));
            cleanup(() => { observer.disconnect(); state?.destroy(); });
        });
    });
})();
