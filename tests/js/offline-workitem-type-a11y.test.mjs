import { readFileSync } from "node:fs";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import Alpine from "@alpinejs/csp";

// Mount the real partials of the offline task form with the CSP build of
// Alpine: the document type choice, the additional field loop and the form
// error line. Template tags without a client-side meaning are dropped.
function plain(source) {
    return source
        .replace(/{#[\s\S]*?#}/g, "")
        .replace(/{% (?:load|app_date_attrs|stopwatch_attrs)[^%]*%}/g, "")
        .replace(/{% trans (["'])(.*?)\1 %}/g, "$2")
        .replace(/{{ \w+\|default:'([^']*)' }}/g, "$1")
        .replaceAll("{{ id_prefix }}", "offline-workitem-create");
}

const typeBlock = plain(readFileSync("src/templates/core/clients/_offline_workitem_fields.html", "utf8")
    .match(/{% if allow_type %}([\s\S]*?){% endif %}/)[1]);
const fieldLoop = plain(readFileSync("src/templates/core/clients/_offline_event_fields.html", "utf8"));
const errorLine = plain(readFileSync("src/templates/core/workitems/offline_create.html", "utf8")
    .match(/<template x-if="wiError">[\s\S]*?<\/template>/)[0]);
for (const part of [typeBlock, fieldLoop, errorLine]) {
    if (part.includes("{%") || part.includes("{{")) throw new Error("Unrendered template syntax in the offline task form.");
}

let root;

function form() {
    return Alpine.$data(root);
}

function describedText(element) {
    return (element.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean)
        .map(id => document.getElementById(id)?.textContent.trim() || "").join(" ");
}

beforeAll(async () => {
    window.Alpine = Alpine;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-create.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(async () => {
    window.history.replaceState(null, "", "/workitems/new/");
    document.body.dataset.i18nSelectType = "Bitte einen Dokumentationstyp wählen.";
    window.offlineStore = {
        getOfflineFacility: vi.fn(async () => ({
            userPk: "7", assignableUsers: [{ pk: "7", name: "Team" }],
            workitemDocumentTypes: [
                { pk: "dt1", name: "Request", fields: [
                    { slug: "code", name: "Code", field_type: "text", is_required: true },
                    { slug: "channel", name: "Channel", field_type: "select", is_required: true,
                        options: [{ value: "phone", label: "Phone" }] },
                ] },
                { pk: "dt2", name: "Note", fields: [] },
                { pk: "dt3", name: "Consent", fields: [
                    { slug: "consent", name: "Consent", field_type: "boolean", is_required: true },
                ] },
            ],
        })),
        allowsCachedClients: vi.fn(async () => false),
    };
    document.body.innerHTML = `<form x-data="offlineWorkItemCreate" novalidate>${typeBlock}${fieldLoop}${errorLine}</form>`;
    root = document.querySelector("form");
    Alpine.initTree(root);
    await vi.waitFor(() => expect(form().loading).toBe(false));
    await Alpine.nextTick();
});

afterEach(() => {
    Alpine.destroyTree(root);
    document.body.innerHTML = "";
    delete document.body.dataset.i18nSelectType;
    delete window.offlineStore;
});

describe("the document type of an offline task", () => {
    it("is marked as required for assistive technology", () => {
        const select = root.querySelector("[data-offline-workitem-document-type]");
        expect(select.required || select.getAttribute("aria-required") === "true").toBe(true);
    });

    it("links its missing choice to the error message and clears the link after a choice", async () => {
        const select = root.querySelector("[data-offline-workitem-document-type]");
        expect(form().validateTaskDetails()).toBe(false);
        await Alpine.nextTick();
        expect(select.getAttribute("aria-invalid")).toBe("true");
        expect(describedText(select)).toBe("Bitte einen Dokumentationstyp wählen.");

        select.value = "dt2";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        await Alpine.nextTick();
        expect(select.hasAttribute("aria-invalid")).toBe(false);
        expect(select.hasAttribute("aria-describedby")).toBe(false);
    });

    it("drops its error state when a later save fails on another field", async () => {
        window.offlineEdit = {};
        try {
            const select = root.querySelector("[data-offline-workitem-document-type]");
            form().wiValues.title = "Call back";
            await form().saveCreate();
            await Alpine.nextTick();
            expect(select.getAttribute("aria-invalid")).toBe("true");

            form().wiValues.title = "";
            await form().saveCreate();
            await Alpine.nextTick();
            expect(select.hasAttribute("aria-invalid")).toBe(false);
            const ids = (select.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean);
            expect(ids.filter(id => !document.getElementById(id))).toEqual([]);
        } finally {
            delete window.offlineEdit;
        }
    });
});

describe("the additional fields of an offline task", () => {
    it("mark each missing required value as invalid and describe it by its message", async () => {
        const select = root.querySelector("[data-offline-workitem-document-type]");
        select.value = "dt1";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        await Alpine.nextTick();

        expect(form().validateTaskDetails()).toBe(false);
        await Alpine.nextTick();
        for (const slug of ["code", "channel"]) {
            const field = root.querySelector(`#offline-create-field-${slug}`);
            expect(field.getAttribute("aria-invalid")).toBe("true");
            expect(describedText(field)).toBe("Dieses Feld ist erforderlich.");
        }

        form().editFields.find(field => field.slug === "code").value = "desk";
        form().editFields.find(field => field.slug === "channel").value = "phone";
        expect(form().validateTaskDetails()).toBe(true);
        await Alpine.nextTick();
        for (const slug of ["code", "channel"]) {
            const field = root.querySelector(`#offline-create-field-${slug}`);
            expect(field.hasAttribute("aria-invalid")).toBe(false);
            expect(describedText(field)).toBe("");
        }
    });

    it("link a required checkbox to its message until it is ticked", async () => {
        const select = root.querySelector("[data-offline-workitem-document-type]");
        select.value = "dt3";
        select.dispatchEvent(new Event("change", { bubbles: true }));
        await Alpine.nextTick();

        const box = root.querySelector("#offline-create-field-consent");
        expect(box.type).toBe("checkbox");
        expect(box.required || box.getAttribute("aria-required") === "true").toBe(true);
        expect(form().validateTaskDetails()).toBe(false);
        await Alpine.nextTick();
        expect(box.getAttribute("aria-invalid")).toBe("true");
        expect(describedText(box)).toBe("Dieses Feld ist erforderlich.");

        box.click();
        await Alpine.nextTick();
        expect(form().validateTaskDetails()).toBe(true);
        await Alpine.nextTick();
        expect(box.hasAttribute("aria-invalid")).toBe(false);
        expect(describedText(box)).toBe("");
    });
});
