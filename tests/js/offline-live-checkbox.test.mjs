/* A checkbox set in the online contact form while the network was gone (Refs #3386).
 *
 * The online form hands over what a browser submits: "on". Editing the entry
 * again without a network has to show the checkbox as set, otherwise saving
 * sends "false" although nobody touched it.
 */
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

let factory;

beforeAll(async () => {
    window.Alpine = {
        addInitSelector: vi.fn(), directive: vi.fn(),
        data: (name, value) => { if (name === "offlineClientView") factory = value; },
    };
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-live-create.js");
    await import("../../src/static/js/offline-client-view.js");
    document.dispatchEvent(new Event("alpine:init"));
    Object.defineProperty(navigator, "onLine", { configurable: true, value: false });
});

afterEach(() => {
    document.body.innerHTML = "";
    delete window.offlineEdit;
});

/** What the online form stores on the device for the given checkbox. */
async function capture(checkbox) {
    document.body.innerHTML = `<form data-live-offline-create="event" data-local-saved="Saved">
        <input name="client" value="client-1">
        <select name="document_type"><option value="type-1" selected>Contact</option></select>
        <input name="occurred_at" value="2026-12-01T10:00">
        ${checkbox}
        <p role="status" data-live-offline-status></p>
    </form>`;
    const markEventNew = vi.fn().mockResolvedValue({ pk: "event-1" });
    window.offlineEdit = { markEventNew };
    document.querySelector("form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(markEventNew).toHaveBeenCalledTimes(1));
    return { ...markEventNew.mock.calls[0][2] };
}

/** Open the entry in the offline person record and save it unchanged. */
async function saveUnchanged(dataFields) {
    const entry = {
        pk: "event-1", document_type_pk: "type-1", occurred_at: "2026-12-01T10:00", updated_at: "",
        data_fields: dataFields, was_new: true, is_local_copy: true,
    };
    const markEventModified = vi.fn().mockResolvedValue({ localStatus: "new" });
    window.offlineEdit = { markEventModified };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    component.load = vi.fn();
    component.data = {
        events: [entry],
        documentTypes: [{ pk: "type-1", name: "Contact", fields: [{ slug: "flag", name: "Flag", field_type: "boolean" }] }],
    };
    component.startEdit(entry);
    const shown = component.editValues.flag;
    await component.saveEdit(entry);
    expect(markEventModified).toHaveBeenCalledTimes(1);
    return { shown, sent: markEventModified.mock.calls[0][1].flag };
}

describe("Checkbox of the online form in the offline editor", () => {
    it("stays set", async () => {
        const stored = await capture('<input type="checkbox" name="flag" checked>');
        expect(stored).toEqual({ flag: "on" });

        expect(await saveUnchanged(stored)).toEqual({ shown: true, sent: true });
    });

    it("stays unset if it was not ticked", async () => {
        const stored = await capture('<input type="checkbox" name="flag">');
        expect(stored).toEqual({});

        expect((await saveUnchanged(stored)).shown).toBe(false);
    });
});
