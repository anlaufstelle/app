// Refs #3350: a task created in the offline dossier names its document type.
// Covered: the choice with two types, one and none, the check of required
// fields, the transfer, a type that goes away while a draft is open or waits,
// and entries stored before the choice existed. The shipped dossier template,
// the CSP build of Alpine, the encrypted store and the replay are real; only
// the network and the revocation check are replaced.
import { execFileSync } from "node:child_process";
import Alpine from "@alpinejs/csp";
import Dexie from "dexie";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const PERSON = "99999999-9999-4999-8999-999999999999";
const REQUEST = "11111111-1111-4111-8111-111111111111";
const FOLLOW_UP = "22222222-2222-4222-8222-222222222222";
const CODE = { slug: "code", name: "Code", field_type: "text", is_required: true };
const CONSENT = { slug: "consent", name: "Consent", field_type: "boolean" };
const TOPICS = {
    slug: "topics", name: "Topics", field_type: "multi_select",
    options: [{ value: "a", label: "A" }, { value: "b", label: "B" }],
};
const NOTE = { slug: "note", name: "Note", field_type: "text" };
const PRIORITY = { slug: "priority", name: "Own priority", field_type: "text" };
const REQUEST_TYPE = { pk: REQUEST, name: "Confidential request", fields: [CODE, CONSENT, TOPICS, PRIORITY] };
const FOLLOW_UP_TYPE = { pk: FOLLOW_UP, name: "Follow-up", fields: [NOTE] };
const BOTH = [REQUEST_TYPE, FOLLOW_UP_TYPE];

let page;
let standalonePage;
let root;
let store;

beforeAll(async () => {
    [page, standalonePage] = JSON.parse(execFileSync(".venv/bin/python", ["-c", `
import django
django.setup()
from django.template.loader import render_to_string
import json
print(json.dumps([render_to_string(name, {}) for name in ('core/clients/offline_detail.html', 'core/workitems/offline_create.html')]))
`], { encoding: "utf8", env: { ...process.env, PYTHONPATH: "src", DJANGO_SETTINGS_MODULE: "anlaufstelle.settings.test" } }));
    window.Alpine = Alpine;
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    window.csrfUtils = { fromMeta: () => "csrf-token", refresh: async () => "csrf-token" };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await importOfflineStoreModules();
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-messages.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/offline-client-view.js");
    await import("../../src/static/js/offline-create.js");
    document.dispatchEvent(new Event("alpine:init"));
    store = window.offlineStore;
    window.offlineClient = store;
    store.isRevocationPending = async () => false;
    store.applyClientRevocations = async () => ({ status: "ok" });
    // Rendering the templates and deriving the key takes longer than the default limit on a busy computer.
}, 60_000);

function onLine(value) {
    Object.defineProperty(navigator, "onLine", { configurable: true, value });
}

const validity = () => ({
    generated_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 3600_000).toISOString(),
    ttl: 3600,
});

async function storeCatalogue(types, required = true) {
    await store.saveFacilityBundle({
        schema_version: 2,
        features: ["clients", "workitems"],
        assignable_users: [{ pk: "7", name: "Team" }],
        document_types: [],
        workitem_document_types: types,
        ...(required === null ? {} : { workitem_document_type_required: required }),
        ...validity(),
    });
}

async function openDossier() {
    const parsed = new DOMParser().parseFromString(page, "text/html");
    Object.assign(document.body.dataset, parsed.body.dataset);
    root = parsed.querySelector('[data-testid="offline-client-view"]');
    root.dataset.pk = PERSON;
    root.removeAttribute("x-init");
    document.body.replaceChildren(root);
    Alpine.initTree(root);
    await view().load();
    await Alpine.nextTick();
}

async function openStandalone(path) {
    window.history.replaceState(null, "", path);
    const parsed = new DOMParser().parseFromString(standalonePage, "text/html");
    Object.assign(document.body.dataset, parsed.body.dataset);
    root = parsed.querySelector('[data-testid="offline-workitem-create"]');
    document.body.replaceChildren(root);
    Alpine.initTree(root);
    await vi.waitFor(() => expect(view().loading).toBe(false));
    await Alpine.nextTick();
}

const view = () => Alpine.$data(root);
const find = (testId) => root.querySelector(`[data-testid="${testId}"]`);
const typeSelect = () => root.querySelector("[data-offline-workitem-document-type]");
const detail = (slug) => find("offline-wi-detail-input-" + slug);
const isShown = (element) => Boolean(element) && element.closest('[style*="display: none"]') === null;
// Alpine reveals an x-show element in a later task.
const expectShown = (element, shown = true) => vi.waitFor(() => expect(isShown(element())).toBe(shown));

async function enter(element, value) {
    if (element.type === "checkbox") element.checked = value;
    else if (element.multiple) for (const option of element.options) option.selected = value.includes(option.value);
    else element.value = value;
    element.dispatchEvent(new Event(element.matches("select, [type=checkbox]") ? "change" : "input", { bubbles: true }));
    await Alpine.nextTick();
}

async function openTaskForm(title = "Call back") {
    find("offline-new-workitem-btn").click();
    await Alpine.nextTick();
    await Alpine.nextTick();
    // An element that is not shown yet takes no focus.
    await expectShown(() => find("offline-wi-input-title"));
    await enter(find("offline-wi-input-title"), title);
}

async function save(form = "create") {
    // The submit event runs the component's own check; jsdom has no native one.
    find(`offline-wi-${form}-form`).dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(view().saving).toBe(false));
    await Alpine.nextTick();
}

const tasks = async () => (await store.listModifiedEvents()).map((record) => ({
    ...record, data: { ...record.data, formData: { ...record.data.formData } },
}));
const errorText = (form = "create") => find(`offline-wi-${form}-error`)?.textContent || "";

const saved = () => ({
    redirected: false, status: 200, headers: new Headers({ "X-Offline-Replay-Result": "saved" }), json: async () => ({}),
});
const refused = (errors) => ({
    redirected: false, status: 422, headers: new Headers(), json: async () => ({ error: "invalid", errors }),
});

async function reconnect(answer) {
    const post = vi.fn(async (url) => {
        if (String(url) !== "/workitems/new/") throw new TypeError("No connection to " + url);
        return answer();
    });
    vi.stubGlobal("fetch", post);
    onLine(true);
    await window.offlineEdit.replayAllModifiedEvents();
    onLine(false);
    vi.unstubAllGlobals();
    await view().load?.();
    await Alpine.nextTick();
    return post.mock.calls
        .filter(([url]) => String(url) === "/workitems/new/")
        .map(([, init]) => ({ body: new URLSearchParams(init.body), key: new Headers(init.headers).get("X-Idempotency-Key") }));
}

beforeEach(async () => {
    onLine(false);
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await store.purgeAll();
    await store.saveClientBundle({
        client: { pk: PERSON, pseudonym: "Falke", data_fields: {}, field_metadata: [], can_create_workitem: true },
        document_types: [], events: [], cases: [], workitems: [],
        assignable_users: [{ pk: "7", name: "Team" }],
        schema_version: store.BUNDLE_SCHEMA_VERSION,
        ...validity(),
    });
});

afterEach(() => {
    if (root) Alpine.destroyTree(root);
    root = null;
    vi.unstubAllGlobals();
    document.body.replaceChildren();
});

describe("a new task in the dossier with two document types", () => {
    beforeEach(async () => {
        await storeCatalogue(BOTH);
        await openDossier();
        await openTaskForm();
    });

    it("asks for the type, keeps the input and moves the focus to the choice", async () => {
        await expectShown(() => typeSelect());
        expect([...typeSelect().options].map((option) => option.value)).toEqual(["", REQUEST, FOLLOW_UP]);
        expect(typeSelect().value).toBe("");
        await save();
        expect(await tasks()).toEqual([]);
        expect(errorText()).toBe("Bitte einen Dokumentationstyp wählen.");
        expect(typeSelect().getAttribute("aria-invalid")).toBe("true");
        expect(document.getElementById(typeSelect().getAttribute("aria-describedby")).textContent).toBe(errorText());
        expect(document.activeElement).toBe(typeSelect());
        expect(find("offline-wi-input-title").value).toBe("Call back");
    });

    it("checks the required fields of the chosen type before saving", async () => {
        await enter(typeSelect(), REQUEST);
        await expectShown(() => detail("code"));
        await save();
        expect(await tasks()).toEqual([]);
        expect(document.activeElement).toBe(detail("code"));
        expect(document.getElementById(detail("code").getAttribute("aria-describedby")).textContent)
            .toBe("Dieses Feld ist erforderlich.");
        expect(find("offline-wi-input-title").value).toBe("Call back");
    });

    it("transfers person, type and details exactly once", async () => {
        await enter(typeSelect(), REQUEST);
        await enter(detail("code"), "desk 4711");
        await enter(detail("consent"), true);
        await enter(detail("topics"), ["a", "b"]);
        await enter(detail("priority"), "own value");
        await save();
        const [task] = await tasks();
        const raw = JSON.stringify(await store.db.events.toArray());
        expect(raw).not.toContain("desk 4711");
        expect(raw).not.toContain(REQUEST);

        const [first, ...more] = await reconnect(saved);
        expect(more).toEqual([]);
        expect(first.key).toBe(task.data.idempotencyKey);
        expect(first.body.get("client")).toBe(PERSON);
        expect(first.body.get("title")).toBe("Call back");
        expect(first.body.get("document_type")).toBe(REQUEST);
        expect(first.body.get("code")).toBe("desk 4711");
        expect(first.body.get("consent")).toBe("true");
        expect(first.body.getAll("topics")).toEqual(["a", "b"]);
        expect(first.body.get("priority")).toBe("normal");
        expect(first.body.get("detail_priority")).toBe("own value");
        expect(await reconnect(saved)).toEqual([]);
    });

    it("keeps values when the choice goes back to the first type", async () => {
        await enter(typeSelect(), REQUEST);
        await enter(detail("code"), "desk");
        await enter(typeSelect(), FOLLOW_UP);
        expect(detail("code")).toBeNull();
        await enter(typeSelect(), REQUEST);
        expect(detail("code").value).toBe("desk");
        await enter(typeSelect(), FOLLOW_UP);
        await save();
        // A deliberate change of the type leaves the other type's fields behind, as online.
        expect((await tasks())[0].data.formData).not.toHaveProperty("code");
    });

    it("keeps the input and the focus while the dossier is read again", async () => {
        await enter(typeSelect(), REQUEST);
        await enter(detail("code"), "desk");
        await expectShown(() => detail("code"));
        detail("code").focus();
        await view().load();
        await Alpine.nextTick();
        expect(typeSelect().value).toBe(REQUEST);
        expect(detail("code").value).toBe("desk");
        expect(document.activeElement).toBe(detail("code"));
    });
});

describe("a new task in the dossier with one or no document type", () => {
    it("chooses the only type itself", async () => {
        await storeCatalogue([REQUEST_TYPE]);
        await openDossier();
        await openTaskForm();
        expect(typeSelect().value).toBe(REQUEST);
        await enter(detail("code"), "desk");
        await save();
        const [sent] = await reconnect(saved);
        expect(sent.body.get("document_type")).toBe(REQUEST);
        expect(sent.body.get("code")).toBe("desk");
    });

    it("says that no type is available instead of storing a task the server refuses", async () => {
        await storeCatalogue([]);
        await openDossier();
        await openTaskForm();
        await expectShown(() => typeSelect(), false);
        await expectShown(() => find("offline-wi-no-type"));
        await save();
        expect(await tasks()).toEqual([]);
        expect(errorText()).toBe(find("offline-wi-no-type").textContent.trim());
        expect(find("offline-wi-input-title").value).toBe("Call back");
    });

    it("stores a task without a type where the facility uses none", async () => {
        await storeCatalogue([], false);
        await openDossier();
        await openTaskForm();
        await expectShown(() => find("offline-wi-no-type"), false);
        await expectShown(() => find("offline-wi-unknown-types"), false);
        await save();
        const [sent] = await reconnect(saved);
        expect(sent.body.has("document_type")).toBe(false);
    });

    it.each(["without a facility copy", "with a facility copy from before the update"])(
        "stores the task and explains the missing catalogue %s", async (state) => {
            if (state.startsWith("with a")) await storeCatalogue([], null);
            await openDossier();
            await openTaskForm();
            await expectShown(() => find("offline-wi-unknown-types"));
            await save();
            expect((await tasks())[0].data.formData.title).toBe("Call back");
        },
    );
});

describe("a type that is no longer available", () => {
    async function openWithCode() {
        await storeCatalogue(BOTH);
        await openDossier();
        await openTaskForm();
        await enter(typeSelect(), REQUEST);
        await enter(detail("code"), "desk");
    }

    it.each(["read again", "saved"])("keeps the open draft for correction when the catalogue is %s", async (moment) => {
        await openWithCode();
        await storeCatalogue([FOLLOW_UP_TYPE]);
        if (moment === "saved") await save();
        else {
            await expectShown(() => find("offline-wi-input-title"));
            find("offline-wi-input-title").focus();
            await view().load();
            await Alpine.nextTick();
            expect(document.activeElement).toBe(find("offline-wi-input-title"));
            await save();
        }
        expect(await tasks()).toEqual([]);
        expect(errorText()).toContain("steht nicht mehr zur Verfügung");
        expect(root.textContent).not.toContain(REQUEST_TYPE.name);
        expect(document.activeElement).toBe(typeSelect());
        expect(detail("code").value).toBe("desk");

        await enter(typeSelect(), FOLLOW_UP);
        expect(errorText()).toBe("");
        await expectShown(() => find("offline-wi-kept-values"));
        await enter(detail("note"), "Second try");
        await save();
        // The value without a field stays in the draft; the server asks what to do with it.
        expect((await tasks())[0].data.formData).toMatchObject({ document_type: FOLLOW_UP, note: "Second try", code: "desk" });
    });

    it("keeps the draft open when no type is left", async () => {
        await openWithCode();
        await storeCatalogue([]);
        await save();
        expect(await tasks()).toEqual([]);
        expect(errorText()).toBe(find("offline-wi-no-type").textContent.trim());
        expect(detail("code").value).toBe("desk");
    });

    it("keeps the draft when the catalogue cannot be read for a moment", async () => {
        await openWithCode();
        await store.db.facility.clear();
        await view().load();
        await Alpine.nextTick();
        expect(typeSelect().value).toBe(REQUEST);
        expect(detail("code").value).toBe("desk");
        await save();
        expect((await tasks())[0].data.formData).toMatchObject({ document_type: REQUEST, code: "desk" });
    });

    it("lets an open draft go without a type once the facility uses none", async () => {
        await openWithCode();
        await enter(detail("code"), "");
        await storeCatalogue([FOLLOW_UP_TYPE]);
        await view().load();
        await storeCatalogue([], false);
        await save();
        expect((await tasks())[0].data.formData).toEqual(expect.objectContaining({ title: "Call back" }));
        expect((await tasks())[0].data.formData).not.toHaveProperty("document_type");
    });

    it("follows a changed field of the chosen type without losing input", async () => {
        await openWithCode();
        await storeCatalogue([{ ...REQUEST_TYPE, fields: [{ ...NOTE, is_required: true }] }, FOLLOW_UP_TYPE]);
        await save();
        expect(await tasks()).toEqual([]);
        expect(document.activeElement).toBe(detail("note"));
        await expectShown(() => find("offline-wi-kept-values"));
        await enter(detail("note"), "New field");
        await save();
        expect((await tasks())[0].data.formData).toMatchObject({ document_type: REQUEST, note: "New field", code: "desk" });
    });

    it("lets the person correct a waiting task the server refused", async () => {
        await openWithCode();
        await save();
        const [stored] = await tasks();
        await storeCatalogue([FOLLOW_UP_TYPE]);
        await reconnect(() => refused({ document_type: [{ message: "Confidential request", code: "invalid_choice" }] }));
        expect((await store.listDeadEvents()).map((record) => record.data.formData.code)).toEqual(["desk"]);
        expect(find("workitem-dead-badge").textContent.trim()).toBe("Nicht übertragbar");
        expect(root.textContent).not.toContain(REQUEST_TYPE.name);

        find("offline-wi-edit-btn-" + stored.pk).click();
        await Alpine.nextTick();
        await Alpine.nextTick();
        expect(errorText("edit")).toContain("steht nicht mehr zur Verfügung");
        expect(find("offline-wi-input-title").value).toBe("Call back");
        await expectShown(() => find("offline-wi-kept-values"));
        await save("edit");
        expect(await tasks()).toEqual([]);
        expect(document.activeElement).toBe(typeSelect());

        await enter(typeSelect(), FOLLOW_UP);
        await enter(detail("note"), "Corrected");
        await save("edit");
        const [sent, ...more] = await reconnect(() => refused({ code: [{ message: "Gone", code: "field_unavailable" }] }));
        expect(more).toEqual([]);
        expect(sent.key).toBe(stored.data.idempotencyKey);
        expect(sent.body.get("document_type")).toBe(FOLLOW_UP);
        expect(sent.body.get("note")).toBe("Corrected");
        expect(sent.body.get("code")).toBe("desk");
        expect((await store.listDeadEvents())[0].data.deadReason).toBe("field-unavailable");

        await store.retryDeadEvent(stored.pk, { withoutUnavailableFields: true });
        const [last] = await reconnect(saved);
        expect(last.body.has("code")).toBe(false);
        expect(last.body.get("note")).toBe("Corrected");
        expect(await reconnect(saved)).toEqual([]);
        expect(await store.listDeadEvents()).toEqual([]);
    });

    it("sends a corrected task without a type once the facility uses none", async () => {
        await openWithCode();
        await enter(typeSelect(), FOLLOW_UP);
        await save();
        const [stored] = await tasks();
        await storeCatalogue([], false);
        await reconnect(() => refused({ document_type: [{ message: "Gone", code: "invalid_choice" }] }));
        find("offline-wi-edit-btn-" + stored.pk).click();
        await Alpine.nextTick();
        await save("edit");
        const [sent] = await reconnect(saved);
        expect(sent.body.has("document_type")).toBe(false);
        expect(sent.body.get("title")).toBe("Call back");
    });
});

describe("a stored entry from before the choice or from the online form", () => {
    async function editRefused(formData, errors) {
        const record = await window.offlineEdit.markWorkItemNew(PERSON, formData);
        await openDossier();
        const [sent] = await reconnect(() => refused(errors));
        find("offline-wi-edit-btn-" + record.pk).click();
        await Alpine.nextTick();
        await Alpine.nextTick();
        return { record, sent };
    }

    it("still goes out without a type and asks for one after the refusal", async () => {
        await storeCatalogue(BOTH);
        const { record, sent } = await editRefused(
            { title: "Old draft", item_type: "task", priority: "normal" },
            { document_type: [{ message: "Required", code: "required" }] },
        );
        expect(sent.body.has("document_type")).toBe(false);
        expect(find("offline-wi-input-title").value).toBe("Old draft");
        await expectShown(() => typeSelect());
        await enter(typeSelect(), REQUEST);
        await enter(detail("code"), "desk");
        await save("edit");
        const [again] = await reconnect(saved);
        expect(again.key).toBe(record.data.idempotencyKey);
        expect(again.body.get("document_type")).toBe(REQUEST);
        expect(again.body.get("code")).toBe("desk");
        expect(again.body.get("client")).toBe(PERSON);
    });

    it("keeps its values when the catalogue arrives while it is open", async () => {
        const { record } = await editRefused(
            { title: "Old draft", document_type: REQUEST, code: "desk", removed: "kept" },
            { __all__: [{ message: "Check", code: "invalid" }] },
        );
        await expectShown(() => find("offline-wi-unknown-types"));
        await enter(find("offline-wi-input-title"), "New title");
        await storeCatalogue(BOTH);
        await save("edit");
        const [stored] = await tasks();
        expect(stored.pk).toBe(record.pk);
        expect(stored.data.formData).toMatchObject({ title: "New title", document_type: REQUEST, code: "desk", removed: "kept" });
    });

    it("shows the values the online form stored, also a ticked box and a single selection", async () => {
        await storeCatalogue(BOTH);
        await editRefused(
            { title: "From the online form", document_type: REQUEST, code: "desk", consent: "on", topics: "b", detail_priority: "own" },
            { __all__: [{ message: "Check the details", code: "" }] },
        );
        expect(typeSelect().value).toBe(REQUEST);
        expect(detail("code").value).toBe("desk");
        expect(detail("consent").checked).toBe(true);
        expect([...detail("topics").selectedOptions].map((option) => option.value)).toEqual(["b"]);
        expect(detail("priority").value).toBe("own");
        await save("edit");
        const [sent] = await reconnect(saved);
        expect(sent.body.get("consent")).toBe("true");
        expect(sent.body.get("topics")).toBe("b");
        expect(sent.body.get("detail_priority")).toBe("own");
    });
});

describe("the standalone form", () => {
    const standaloneDetail = (slug) => find("offline-create-input-" + slug);
    const standaloneError = () => find("offline-workitem-create-error")?.textContent || "";

    async function submit() {
        find("offline-workitem-create-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
        await vi.waitFor(() => expect(view().saving).toBe(false));
        await Alpine.nextTick();
    }

    afterEach(() => window.history.replaceState(null, "", "/"));

    it("keeps the input when the chosen type is withdrawn before saving", async () => {
        await storeCatalogue(BOTH);
        await openStandalone("/workitems/new/");
        await enter(find("offline-wi-input-title"), "Call back");
        await enter(typeSelect(), REQUEST);
        await enter(standaloneDetail("code"), "desk");
        await expectShown(() => typeSelect());
        await storeCatalogue([FOLLOW_UP_TYPE]);
        await submit();
        expect(await tasks()).toEqual([]);
        expect(standaloneError()).toContain("steht nicht mehr zur Verfügung");
        expect(standaloneDetail("code").value).toBe("desk");
        expect(document.activeElement).toBe(typeSelect());
    });

    it("says that no type is available", async () => {
        await storeCatalogue([]);
        await openStandalone("/workitems/new/");
        await expectShown(() => find("offline-wi-no-type"));
        await enter(find("offline-wi-input-title"), "Call back");
        await submit();
        expect(await tasks()).toEqual([]);
        expect(standaloneError()).toBe(find("offline-wi-no-type").textContent.trim());
    });

    it("corrects a refused task without a person", async () => {
        await storeCatalogue(BOTH);
        const stored = await window.offlineEdit.markWorkItemNew("", { title: "Call back", document_type: REQUEST, code: "desk" });
        await storeCatalogue([FOLLOW_UP_TYPE]);
        await openStandalone(`/workitems/${stored.pk}/edit/`);
        expect(standaloneError()).toContain("steht nicht mehr zur Verfügung");
        await reconnect(() => refused({ document_type: [{ message: "Gone", code: "invalid_choice" }] }));

        Alpine.destroyTree(root);
        await openStandalone(`/workitems/${stored.pk}/edit/`);
        expect(find("offline-wi-input-title").value).toBe("Call back");
        await expectShown(() => find("offline-wi-kept-values"));
        await enter(typeSelect(), FOLLOW_UP);
        await submit();
        const [sent] = await reconnect(saved);
        expect(sent.key).toBe(stored.data.idempotencyKey);
        expect(sent.body.get("document_type")).toBe(FOLLOW_UP);
        expect(sent.body.get("code")).toBe("desk");
    });
});

// The table of all field types is in offline-task-field-types.test.mjs.
describe.each(["the open dossier form", "a waiting task in the dossier", "the standalone form"])(
    "a field that changes its type under %s", (way) => {
        const standalone = way.startsWith("the standalone");
        const waiting = way.startsWith("a waiting");
        const input = () => find((standalone ? "offline-create-input-" : "offline-wi-detail-input-") + "code");
        const catalogue = (type) => storeCatalogue([{ ...REQUEST_TYPE, fields: [{ ...CODE, field_type: type, is_required: false }] }]);
        let stored;

        async function saveForm() {
            if (!standalone) return save(stored ? "edit" : "create");
            find("offline-workitem-create-form").dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
            await vi.waitFor(() => expect(view().saving).toBe(false));
            return Alpine.nextTick();
        }

        async function openEdit() {
            find("offline-wi-edit-btn-" + stored.pk).click();
            await expectShown(() => find("offline-wi-input-title"));
        }

        // Fill the field as a text, then let the catalogue offer it with another type.
        async function fillAndRetype(type) {
            stored = null;
            await catalogue("text");
            if (standalone) {
                await openStandalone("/workitems/new/");
                await enter(find("offline-wi-input-title"), "Call back");
            } else {
                await openDossier();
                await openTaskForm();
            }
            await enter(input(), "desk 4711");
            if (waiting) {
                await saveForm();
                [stored] = await tasks();
                await reconnect(() => refused({ __all__: [{ message: "Check", code: "" }] }));
            }
            await catalogue(type);
            if (waiting) {
                await view().load();
                await openEdit();
            } else {
                await view().refreshWorkItemTypes();
                await Alpine.nextTick();
            }
        }

        afterEach(() => window.history.replaceState(null, "", "/"));

        it.each(["boolean", "file", "number"])("sends the original text beside the %s field until the person decides", async (type) => {
            await fillAndRetype(type);
            await expectShown(() => find("offline-wi-kept-values"));
            if (type === "boolean") expect(input().checked).toBe(false);
            if (type === "number") expect([input().type, input().value]).toEqual(["number", ""]);
            await saveForm();
            const [sent] = await reconnect(() => refused({ code__previous: [{ message: "Gone", code: "field_unavailable" }] }));
            expect(sent.body.get("code__previous")).toBe("desk 4711");
            expect(sent.body.getAll("_field_types")).toContain("code__previous:text");
            expect(sent.body.get("code") || "").toBe("");
            const [dead] = await store.listDeadEvents();
            expect(dead.data.deadReason).toBe("field-unavailable");
            expect(dead.data.formData.code__previous).toBe("desk 4711");
            expect(JSON.stringify(await store.db.events.toArray())).not.toContain("desk 4711");

            await store.retryDeadEvent(dead.pk, { withoutUnavailableFields: true });
            const [last] = await reconnect(saved);
            expect(last.body.has("code__previous")).toBe(false);
            expect(await store.listDeadEvents()).toEqual([]);
        });

        it("puts the text back when the field is a text again", async () => {
            await fillAndRetype("boolean");
            await expectShown(() => find("offline-wi-kept-values"));
            await catalogue("text");
            await view().refreshWorkItemTypes();
            await Alpine.nextTick();
            expect(input().value).toBe("desk 4711");
            await expectShown(() => find("offline-wi-kept-values"), false);
            await saveForm();
            const [sent] = await reconnect(saved);
            expect(sent.body.get("code")).toBe("desk 4711");
            expect(sent.body.has("code__previous")).toBe(false);
        });
    },
);

it("offers no type for a task the server already has", async () => {
    await storeCatalogue(BOTH);
    await openDossier();
    const task = { pk: "server-task", title: "Existing", can_edit_ui: true };
    view().data.workitems.push(task);
    await Alpine.nextTick();
    find("offline-wi-edit-btn-server-task").click();
    await Alpine.nextTick();
    await expectShown(() => typeSelect(), false);
    await save("edit");
    const [record] = await tasks();
    expect(record.data.formData).not.toHaveProperty("document_type");
});

it("keeps the fields of a contact form apart that is open at the same time", async () => {
    await storeCatalogue(BOTH);
    await openDossier();
    view().data.documentTypes = [{ pk: "contact", name: "Contact", fields: [CODE] }];
    await openTaskForm();
    await enter(typeSelect(), REQUEST);
    await enter(detail("code"), "task value");
    find("offline-new-event-btn").click();
    await Alpine.nextTick();
    await enter(find("offline-create-doctype"), "contact");
    await enter(find("offline-create-input-code"), "contact value");
    expect(detail("code").value).toBe("task value");
    const ids = [...root.querySelectorAll("[id]")].map((element) => element.id);
    expect(ids).toEqual([...new Set(ids)]);
});
