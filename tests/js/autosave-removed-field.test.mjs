/* A saved contact draft that holds a value for a field the form no longer has (Refs #3386).
 *
 * The device cannot tell a deleted field from one the person may no longer
 * read. It therefore names the field but not its value, and hands the value to
 * the server with the form. The server decides whether it may be shown.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const VALUE = "Synthetic draft 0815";
const listeners = [];
let row;
let tick;

/** The contact form as the server renders it; every field states that it was offered. */
function page(fields, { type = "t1" } = {}) {
    const inputs = Object.entries(fields).map(([slug, html]) =>
        `<input type="hidden" name="_offered_fields" value="${slug}">` +
        `<div data-field-slug="${slug}" data-field-label="Label ${slug}">${html}</div>`).join("");
    return '<main><form data-autosave data-i18n-draft-restored="Draft restored">' +
        `<select name="document_type"><option value=""></option><option value="${type}" selected>Type</option></select>` +
        `<div id="dynamic-fields"><input type="hidden" name="_offered_fields" value="">${inputs}</div></form></main>`;
}

const text = (slug) => `<input type="text" name="${slug}" value="">`;

async function open(html) {
    for (const [type, callback, options] of listeners.splice(0)) document.removeEventListener(type, callback, options);
    vi.resetModules();
    document.body.innerHTML = html;
    await import("../../src/static/js/autosave.js");
    document.dispatchEvent(new Event("DOMContentLoaded"));
    const form = document.querySelector("form");
    await vi.waitFor(() => expect(form.querySelector('[name="_autosave_token"]')).not.toBeNull());
    return form;
}

beforeEach(() => {
    const add = document.addEventListener;
    vi.spyOn(document, "addEventListener").mockImplementation(function (type, callback, options) {
        listeners.push([type, callback, options]);
        return add.call(this, type, callback, options);
    });
    document.body.dataset.userId = "u1";
    window.crypto_session = { hasSessionKey: () => true };
    window.offlineStore = {
        getDecrypted: vi.fn(async () => row),
        listDecrypted: vi.fn(async () => []),
        putEncrypted: vi.fn(async (_table, value) => { row = structuredClone(value); }),
        deleteRow: vi.fn(async () => { row = null; }),
        deleteConfirmedDraft: vi.fn(),
    };
    vi.spyOn(window, "setInterval").mockImplementation((callback) => { tick = callback; return 0; });
    vi.spyOn(document, "readyState", "get").mockReturnValue("loading");
});

afterEach(() => {
    for (const [type, callback, options] of listeners.splice(0)) document.removeEventListener(type, callback, options);
    document.body.innerHTML = "";
    row = undefined;
    vi.restoreAllMocks();
});

const notices = () => [...document.querySelectorAll('[role="status"], [role="alert"]')].map((node) => node.textContent).join(" ");

describe("Draft value without its field", () => {
    // Drafts of older versions hold no label; the key of the field is all there is.
    beforeEach(() => { row = { data: { document_type: "t1", kept: "stays", note: VALUE } }; });

    it("is named when the draft is restored", async () => {
        const form = await open(page({ kept: text("kept") }));

        expect(form.elements.kept.value).toBe("stays");
        expect(notices()).toContain("note");
    });

    it("does not appear in the notice", async () => {
        await open(page({ kept: text("kept") }));

        // Control today; it must stay true once the notice exists.
        expect(document.querySelector("main").textContent).not.toContain(VALUE);
    });

    it("is sent with the form, so that the server asks about it", async () => {
        const form = await open(page({ kept: text("kept") }));

        const data = new FormData(form);
        expect(data.getAll("note")).toEqual([VALUE]);
        expect(data.getAll("_offered_fields")).toContain("note");
    });

    it("stays in the draft when the person goes on typing", async () => {
        const form = await open(page({ kept: text("kept") }));
        form.elements.kept.value = "edited";
        form.dispatchEvent(new Event("input", { bubbles: true }));
        tick();

        await vi.waitFor(() => expect(row.data.kept).toBe("edited"));
        expect(row.data.note).toBe(VALUE);
    });

    it("is named by its key, never by its label", async () => {
        // The person may have lost the right to read the field; the device cannot tell.
        const first = await open(page({ kept: text("kept"), note: text("note") }));
        first.elements.note.value = "newer value";
        first.dispatchEvent(new Event("input", { bubbles: true }));
        tick();
        await vi.waitFor(() => expect(row.data.note).toBe("newer value"));

        await open(page({ kept: text("kept") }));

        expect(notices()).toContain("note");
        expect(document.querySelector("main").textContent).not.toContain("Label note");
        expect(JSON.stringify(row.data)).not.toContain("Label note");
    });

    it("moves into the field once a later type brings it back", async () => {
        const form = await open(page({ kept: text("kept") }));
        document.getElementById("dynamic-fields").innerHTML = text("note");
        document.dispatchEvent(new CustomEvent("htmx:afterSwap", { detail: {} }));

        expect(form.elements.note.value).toBe(VALUE);
        expect(new FormData(form).getAll("note")).toEqual([VALUE]);
        expect(notices()).not.toContain("note");
    });

    it("can be discarded together with the draft", async () => {
        row = { data: { document_type: "t1", note: VALUE } };
        await open(page({ kept: text("kept") }));

        expect(document.querySelector('[data-testid="autosave-discard"]')).not.toBeNull();
    });
});

describe("Draft of which nothing is left in the form", () => {
    it("names the only value of the draft", async () => {
        row = { data: { document_type: "t1", note: VALUE } };
        const form = await open(page({ kept: text("kept") }));

        expect(notices()).toContain("note");
        expect(new FormData(form).getAll("note")).toEqual([VALUE]);
    });

    it("names the values of a type that is gone", async () => {
        row = { data: { document_type: "t2", note: VALUE } };
        const form = await open(page({ kept: text("kept") }));

        expect(notices()).toContain("note");
        expect(new FormData(form).getAll("note")).toEqual([VALUE]);
    });
});

describe("No notice", () => {
    it.each([["empty text", ""], ["unset checkbox", false], ["empty selection", []]])(
        "for a removed field with %s", async (_name, value) => {
            row = { data: { document_type: "t1", kept: "stays", note: value } };
            const form = await open(page({ kept: text("kept") }));

            expect(notices()).not.toContain("note");
            expect(new FormData(form).has("note")).toBe(false);
        });

    it("while every field is still there", async () => {
        row = { data: { document_type: "t1", kept: "stays", note: VALUE } };
        const form = await open(page({ kept: text("kept"), note: text("note") }));

        expect(form.elements.note.value).toBe(VALUE);
        expect(notices()).toBe("Draft restored");
    });

    it("for a field that arrives with the type of the draft", async () => {
        // The page opens with another type; the fields of the draft's type are loaded afterwards.
        row = { data: { document_type: "t2", note: VALUE } };
        const html = page({ kept: text("kept") }).replace("</select>", '<option value="t2">Other</option></select>');
        document.body.addEventListener("change", (event) => {
            if (event.target.name !== "document_type") return;
            setTimeout(() => {
                document.getElementById("dynamic-fields").innerHTML = page({ note: text("note") }, { type: "t2" })
                    .match(/<div id="dynamic-fields">(.*)<\/div><\/form>/)[1];
                document.dispatchEvent(new CustomEvent("htmx:afterSwap", {
                    detail: { requestConfig: { triggeringEvent: event } },
                }));
            }, 0);
        }, { once: true });

        const form = await open(html);

        await vi.waitFor(() => expect(form.elements.note?.value).toBe(VALUE));
        expect(notices()).not.toContain("note");
        expect(new FormData(form).getAll("note")).toEqual([VALUE]);
    });
});
