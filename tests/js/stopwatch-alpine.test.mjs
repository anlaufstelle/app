// Stopwatch directive in the shipped Alpine CSP build (Refs #2783): the offline
// form renders its fields with x-for, the online form swaps them in with htmx.
import { beforeAll, beforeEach, expect, it } from "vitest";

const MIN = 60000;
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
const rows = () => document.querySelectorAll("[data-stopwatch]");
let sw;

beforeAll(async () => {
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/stopwatch.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/alpine-csp.min.js");
    sw = window.stopwatch;
    await settle();
});

beforeEach(() => {
    window.localStorage.clear();
    document.body.innerHTML = "";
});

function descriptor(template) {
    const base = { name: template.slug, help_text: "", is_required: false, options: [], min_value: null, max_value: null };
    const field = window.offlineFormFields.fieldDescriptor({ ...base, ...template }, { data_fields: [] }, () => "");
    return { ...field, value: "" };
}

it("describes the stopwatch of an offline field by its slug, and only for number fields with the option", () => {
    expect(descriptor({ slug: "dauer", field_type: "number", stopwatch_enabled: true }).stopwatch).toBe("dauer");
    expect(descriptor({ slug: "menge", field_type: "number", stopwatch_enabled: false }).stopwatch).toBeNull();
    expect(descriptor({ slug: "menge", field_type: "number" }).stopwatch).toBeNull();
    expect(descriptor({ slug: "notiz", field_type: "text", stopwatch_enabled: true }).stopwatch).toBeNull();
});

it("adds the stopwatch to the right field of the offline form and hands the minutes to its model", async () => {
    sw.store("dauer", sw.begin(Date.now() - 23 * MIN));
    window.Alpine.data("offlineFields", () => ({
        editFields: [
            descriptor({ slug: "dauer", field_type: "number", stopwatch_enabled: true }),
            descriptor({ slug: "menge", field_type: "number", stopwatch_enabled: false }),
            descriptor({ slug: "notiz", field_type: "text", stopwatch_enabled: false }),
        ],
    }));
    // The input line of core/clients/_offline_event_fields.html.
    document.body.innerHTML = `<form x-data="offlineFields"><template x-for="field in editFields" :key="field.slug"><div>
        <template x-if="field.isPlainInput">
            <input :type="field.inputType" x-model="field.value" :id="'offline-create-field-' + field.slug"
                   x-stopwatch :data-stopwatch-slug="field.stopwatch">
        </template></div></template></form>`;
    await settle();

    expect(rows().length).toBe(1);
    expect(rows()[0].previousElementSibling.id).toBe("offline-create-field-dauer");
    document.querySelector('[data-testid="stopwatch-stop"]').click();
    await settle();

    const fields = window.Alpine.$data(document.querySelector("form")).editFields;
    expect(String(fields[0].value)).toBe("23");
    expect(String(fields[1].value)).toBe("");
});

it("hands the minutes of a running measurement to the offline save handler when the form is saved", async () => {
    sw.store("dauer", sw.begin(Date.now() - 47 * MIN));
    let seenBySave = null;
    window.Alpine.data("offlineSave", () => ({
        editFields: [descriptor({ slug: "dauer", field_type: "number", stopwatch_enabled: true })],
        // Stands in for saveCreate(), which reads the bound values, not the DOM.
        saveCreate() {
            seenBySave = String(this.editFields[0].value);
        },
    }));
    document.body.innerHTML = `<form x-data="offlineSave" @submit.prevent="saveCreate">
        <template x-for="field in editFields" :key="field.slug"><div>
            <input :type="field.inputType" x-model="field.value" x-stopwatch :data-stopwatch-slug="field.stopwatch">
        </div></template><button type="submit">Speichern</button></form>`;
    await settle();

    document.querySelector("button[type=submit]").click();
    await settle();

    expect(seenBySave).toBe("47");
    expect(sw.load("dauer")).toBeNull();
});

it("follows the fields of the online form when htmx swaps them and leaves no timer row behind", async () => {
    window.Alpine.data("plainFields", () => ({}));
    const input = '<input type="number" name="dauer" value="15" x-stopwatch data-stopwatch-slug="dauer">';
    document.body.innerHTML = `<form><div id="dynamic-fields"><div x-data="plainFields">${input}</div></div></form>`;
    await settle();
    expect(rows().length).toBe(1);
    document.querySelector('[data-testid="stopwatch-start"]').click();

    document.getElementById("dynamic-fields").innerHTML = `<div x-data="plainFields">${input}</div>`;
    await settle();

    expect(rows().length).toBe(1);
    expect(document.querySelector('[data-testid="stopwatch-start"]').hidden).toBe(true);
    expect(document.querySelector('[data-testid="stopwatch-pause"]').hidden).toBe(false);
});

it("also reaches a marked field outside any Alpine component", async () => {
    document.body.innerHTML = '<form><input type="number" name="dauer" x-stopwatch data-stopwatch-slug="dauer"></form>';
    await settle();

    expect(rows().length).toBe(1);
});
