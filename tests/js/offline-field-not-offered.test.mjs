// An offline edit of a contact whose form did not offer every field
// (Refs #3374). A field can be hidden while the edit is made and be available
// again before the transfer. The server can only keep its value if the device
// says which fields the form offered: an emptied selection has no input of its
// own. The correction form must not turn a field the draft never had into an
// emptied one. Real store, crypto, bundle, replay and components; only the
// network and the revocation check are replaced. The input name matches the
// server contract in src/tests/test_fields_not_offered.py.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const PK_EVENT = "11111111-1111-4111-8111-111111111111";
const URL_EDIT = `/events/${PK_EVENT}/edit/`;
const OFFERED = "_offered_fields";
const OPTIONS = [{ slug: "a", label: "A" }, { slug: "b", label: "B" }];

const KEPT = { slug: "kept", name: "Kept", field_type: "text" };
const HIDDEN = [
    { slug: "note", name: "Note", field_type: "text" },
    { slug: "flag", name: "Flag", field_type: "boolean" },
    { slug: "choices", name: "Choices", field_type: "multi_select", options: OPTIONS },
];
const STORED = { kept: "old", note: "Synthetic value 4711", flag: true, choices: ["a", "b"] };

const factories = {};
let person;
let store;

function onLine(value) {
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: value });
}

// A copy names the values of the fields it offers, like the server does.
function savePerson(fields, updatedAt = "2026-11-01T10:00:00+00:00") {
    return store.saveClientBundle({
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
        client: { pk: PK_CLIENT, data_fields: {}, field_metadata: [] },
        document_types: [{ pk: "contact-type", name: "Counselling", fields: fields }],
        events: [
            {
                pk: PK_EVENT,
                occurred_at: "2026-11-01T09:00:00+00:00",
                updated_at: updatedAt,
                document_type_pk: "contact-type",
                document_type_name: "Counselling",
                data_fields: Object.fromEntries(fields.map(({ slug }) => [slug, STORED[slug]])),
                can_edit: true,
            },
        ],
        cases: [],
        workitems: [],
        assignable_users: [],
    });
}

const saved = () =>
    new Response(JSON.stringify({ status: "saved" }), { status: 200, headers: { "X-Offline-Replay-Result": "saved" } });
const refused = (code) =>
    new Response(JSON.stringify({ error: "invalid", errors: { kept: [{ message: "", code: code }] } }), { status: 422 });

function answerWith(answer) {
    const post = vi.fn(async () => answer());
    vi.stubGlobal("fetch", post);
    return post;
}

function sentBody(post) {
    expect(post).toHaveBeenCalledTimes(1);
    const [url, options] = post.mock.calls[0];
    expect(url).toBe(URL_EDIT);
    return new URLSearchParams(String(options.body));
}

const offered = (body) => body.getAll(OFFERED).sort();

function mount(name, dataset) {
    const root = document.createElement("div");
    Object.assign(root.dataset, dataset);
    document.body.append(root);
    const component = factories[name]();
    component.$el = root;
    return component;
}

async function openPerson() {
    person?.destroy();
    person = mount("offlineClientView", { pk: PK_CLIENT });
    person.init();
    person._reconcile = vi.fn(async () => {});
    await person.load();
    return person.data.events[0];
}

// Opens the edit form, changes the given values and saves them offline.
async function edit(values) {
    onLine(false);
    const contact = await openPerson();
    expect(contact.can_edit_ui).toBe(true);
    person.startEdit(contact);
    Object.assign(person.editValues, values);
    await person.saveEdit(contact);
    expect(person.editError).toBe("");
    onLine(true);
}

async function transfer(answer = saved) {
    const post = answerWith(answer);
    await window.offlineEdit.replayAllModifiedEvents();
    return post;
}

// The edit is made while the fields are hidden and refused at the first
// transfer. The copy that arrives in between offers them again.
async function refusedDraft() {
    await savePerson([KEPT]);
    await edit({ kept: "first" });
    await transfer(() => refused("max_length"));
    await savePerson([KEPT, ...HIDDEN]);
}

beforeEach(async () => {
    vi.resetModules();
    for (const name of ["offlineStore", "offlineEdit", "offlineQueue", "offlineClient", "syncOrchestrator"]) {
        delete window[name];
    }
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    onLine(true);
    window.csrfUtils = { fromMeta: () => "csrf-token", refresh: async () => "csrf-token" };
    window.Alpine = {
        addInitSelector: vi.fn(),
        directive: vi.fn(),
        data: (name, factory) => {
            factories[name] = factory;
        },
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await importOfflineStoreModules();
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-queue.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/offline-client-view.js");
    await import("../../src/static/js/conflict-resolver.js");
    document.dispatchEvent(new Event("alpine:init"));
    store = window.offlineStore;
    window.offlineClient = store;
    // Replay classification assumes a previously validated revocation list.
    store.isRevocationPending = async () => false;
    store.applyClientRevocations = async () => ({ status: "ok" });
    for (const table of ["events", "clients", "queue"]) await store.db[table].clear();
});

afterEach(() => {
    person?.destroy();
    person = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
});

describe("the transfer of an edit", () => {
    it("names every field the form offered, also an emptied selection", async () => {
        await savePerson([KEPT, ...HIDDEN]);
        await edit({ note: "", flag: false, choices: [] });

        const body = sentBody(await transfer());

        expect(body.get("note")).toBe("");
        expect(body.get("flag")).toBe("false");
        expect(body.has("choices")).toBe(false);
        expect(offered(body)).toEqual(["", "choices", "flag", "kept", "note"]);
    });

    it("does not name a field that a later copy offers", async () => {
        await savePerson([KEPT]);
        await edit({ kept: "new" });
        await savePerson([KEPT, ...HIDDEN]);

        const body = sentBody(await transfer());

        expect(body.get("kept")).toBe("new");
        for (const { slug } of HIDDEN) expect(body.has(slug)).toBe(false);
        expect(offered(body)).toEqual(["", "kept"]);
    });

    it("names the fields of a draft an older version stored", async () => {
        await store.saveOfflineEdit({
            pk: PK_EVENT, clientPk: PK_CLIENT, occurredAt: "", localStatus: "modified",
            data: { formData: { kept: "new", choices: [] }, expectedUpdatedAt: "2026-11-01T10:00:00+00:00" },
        });

        expect(offered(sentBody(await transfer()))).toEqual(["", "choices", "kept"]);
    });
});

describe("the correction form of a refused edit", () => {
    it("does not send a field the draft never had as emptied", async () => {
        await refusedDraft();
        await edit({ kept: "second" });

        const body = sentBody(await transfer());

        expect(body.get("kept")).toBe("second");
        for (const { slug } of HIDDEN) expect([slug, body.has(slug)]).toEqual([slug, false]);
    });

    it("sends what the person enters in such a field", async () => {
        await refusedDraft();
        await edit({ note: "entered", flag: true, choices: ["b"] });

        const body = sentBody(await transfer());

        expect([body.get("note"), body.get("flag"), body.getAll("choices")]).toEqual(["entered", "true", ["b"]]);
    });

    it("marks such a field and does not require it", async () => {
        await savePerson([KEPT]);
        await edit({ kept: "first" });
        await transfer(() => refused("max_length"));
        const required = [KEPT, ...HIDDEN].map((field) => ({ ...field, is_required: true }));
        await savePerson([...required, { slug: "scan", name: "Scan", field_type: "file" }]);

        const contact = await openPerson();
        person.startEdit(contact);

        const shown = person.editFields.map(({ slug, isUnknown, isRequired }) => [slug, isUnknown, isRequired]);
        expect(shown).toEqual([
            ["kept", false, true], ["note", true, false], ["flag", true, false], ["choices", true, false],
            ["scan", false, false],
        ]);
        expect(person.editFields[1].hintId).toBe("offline-edit-hint-note");
        expect(person.editFields[0].hintId).toBeNull();
    });

    it("reads blanks in such a field as no entry", async () => {
        // The server strips them, so they would empty the stored value.
        await refusedDraft();
        await edit({ note: " \n" });

        expect(sentBody(await transfer()).has("note")).toBe(false);
    });

    it("does not mark a field without a value in a copy of the server", async () => {
        // The server names only stored values, so nothing is unknown here.
        await savePerson([KEPT, { slug: "added", name: "Added", field_type: "text" }]);
        person?.destroy();
        const contact = await openPerson();
        expect(contact.data_fields.added).toBeUndefined();
        person.startEdit(contact);

        expect(person.editFields.map((field) => field.isUnknown)).toEqual([false, false]);
    });

    it("still empties a field the draft had", async () => {
        await savePerson([KEPT, ...HIDDEN]);
        await edit({ kept: "first" });
        await transfer(() => refused("max_length"));
        await edit({ note: "" });

        expect(sentBody(await transfer()).get("note")).toBe("");
    });
});

describe("a conflict with a field the draft never had", () => {
    async function openConflict(draft = { kept: "new" }) {
        await store.saveOfflineEdit({
            pk: PK_EVENT, clientPk: PK_CLIENT, occurredAt: "", localStatus: "conflict",
            data: {
                formData: draft,
                expectedUpdatedAt: "2026-11-01T10:00:00+00:00",
                serverState: { data_json: STORED, field_options: {}, updated_at: "2026-11-01T11:00:00+00:00" },
            },
        });
        const resolver = mount("conflictResolver", { eventPk: PK_EVENT });
        resolver.init();
        await resolver.load();
        expect(resolver.error).toBe("");
        return resolver;
    }

    it.each(["keepLocal", "keepMerged"])("does not empty it with %s", async (action) => {
        const resolver = await openConflict();
        for (const row of resolver.diffRows) row.choice = "local"; // "keep mine" for every row
        const post = answerWith(saved);

        await resolver[action]();

        const body = sentBody(post);
        for (const { slug } of HIDDEN) expect(body.has(slug)).toBe(false);
        expect(offered(body)).toEqual(["", "kept"]);
    });

    it("preselects the server only for a field without an own version", async () => {
        const resolver = await openConflict();
        const post = answerWith(saved);

        expect(resolver.diffRows.map((row) => [row.key, row.choice, row.hasDiff])).toEqual([
            ["choices", "server", true], ["flag", "server", true], ["kept", "local", true], ["note", "server", true],
        ]);
        await resolver.keepMerged();

        const body = sentBody(post);
        expect([body.get("kept"), body.get("note"), body.getAll("choices")]).toEqual(["new", STORED.note, ["a", "b"]]);
    });

    it("keeps the own version preselected for a field the draft emptied", async () => {
        const resolver = await openConflict({ kept: "new", note: "", flag: false, choices: [] });

        expect(resolver.diffRows.every((row) => row.choice === "local")).toBe(true);
    });
});

it("leaves the list out of the text export of a queued form", async () => {
    const form = [["kept", "x"], ["note", ""], [OFFERED, ""], [OFFERED, "kept"], [OFFERED, "note"]];
    await window.offlineQueue.enqueueRequest(URL_EDIT, "POST", new URLSearchParams(form).toString(), {
        "content-type": "application/x-www-form-urlencoded",
    });
    const [{ id }] = await store.db.queue.toArray();

    expect({ ...(await store.getQueuedForm(id)).formData }).toEqual({ kept: "x" });
});

it("no longer names a field the person removed from a queued form", async () => {
    // The field can be available again when the form is sent the second time.
    const form = [["kept", "x"], ["note", "new"], [OFFERED, ""], [OFFERED, "kept"], [OFFERED, "note"]];
    await window.offlineQueue.enqueueRequest(URL_EDIT, "POST", new URLSearchParams(form).toString(), {
        "content-type": "application/x-www-form-urlencoded",
    });
    answerWith(() => refused("field_unavailable"));
    await window.offlineQueue.replayQueue();
    const [{ id }] = await store.db.queue.toArray();
    await store.retryQueueEntryWithoutUnavailableFields(id);
    const post = answerWith(saved);

    await window.offlineQueue.replayQueue();

    const body = sentBody(post);
    expect(body.has("kept")).toBe(false);
    expect(offered(body)).toEqual(["", "note"]);
});
