// An offline edit of a contact whose form did not offer every field
// (Refs #3374). A field can be hidden while the edit is made and be available
// again before the transfer. The server can only keep its value if the device
// says which fields the form offered: an emptied selection has no input of its
// own. The correction form must not turn a field the draft never had into an
// emptied one. Real store, crypto, bundle, replay and components; only the
// network and the revocation check are replaced. The input name matches the
// server contract in src/tests/test_fields_not_offered.py.
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const PK_EVENT = "11111111-1111-4111-8111-111111111111";
const URL_EDIT = `/events/${PK_EVENT}/edit/`;
const TASK = {
    pk: "22222222-2222-4222-8222-222222222222", title: "Call back", item_type: "task", priority: "normal",
    status: "open", due_date: "2030-01-02", due_time: "09:05", remind_at: "", recurrence: "none",
    assigned_to_pk: "", updated_at: "2026-11-01T10:00:00+00:00", can_edit: true,
};
const OFFERED = "_offered_fields";
const OPTIONS = [{ slug: "a", label: "A" }, { slug: "b", label: "B" }];

const KEPT = { slug: "kept", name: "Kept", field_type: "text" };
const HIDDEN = [
    { slug: "note", name: "Note", field_type: "text" },
    { slug: "flag", name: "Flag", field_type: "boolean" },
    { slug: "choices", name: "Choices", field_type: "multi_select", options: OPTIONS },
];
const STORED = { kept: "old", note: "Synthetic value 4711", flag: true, choices: ["a", "b"] };
// One field of every type; src/tests/test_fields_not_offered.py posts the recorded inputs.
const RECORDED = JSON.parse(readFileSync("src/tests/data/removed_entry_replay.json", "utf8"));
const EVERY_TYPE = Object.keys(RECORDED.entries).map((slug) => ({
    slug, name: slug, field_type: slug.replace("-", "_"), options: OPTIONS,
}));

const factories = {};
let person;
let store;

function onLine(value) {
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: value });
}

// A copy names the values of the fields it offers, like the server does.
function savePerson(fields, updatedAt = "2026-11-01T10:00:00+00:00", tasks = []) {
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
        workitems: tasks,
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

function sentBody(post, target = URL_EDIT) {
    expect(post).toHaveBeenCalledTimes(1);
    const [url, options] = post.mock.calls[0];
    expect(url).toBe(target);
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
async function refusedDraft(fields = HIDDEN) {
    await savePerson([KEPT]);
    await edit({ kept: "first" });
    await transfer(() => refused("max_length"));
    await savePerson([KEPT, ...fields]);
}

// A fresh page: every script starts anew, only the database and the key stay.
async function loadPage() {
    person?.destroy();
    person = null;
    document.body.innerHTML = "";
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
}

beforeEach(async () => {
    await loadPage();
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

    it("treats a field as new in an entry the server does not have yet", async () => {
        // No stored value can exist, so nothing is kept and a required field stays required.
        onLine(false);
        await savePerson([KEPT]);
        const { pk } = await window.offlineEdit.markEventNew(PK_CLIENT, "contact-type", { kept: "first" });
        await savePerson([KEPT, { ...HIDDEN[0], is_required: true }]);
        await openPerson();
        person.startEdit(person.data.events.find((contact) => contact.pk === pk));

        expect(person.editFields.map((field) => [field.slug, field.isUnknown, field.isRequired, field.hintId])).toEqual([
            ["kept", false, false, null], ["note", false, true, null],
        ]);
    });

    it("still empties a field the draft had", async () => {
        await savePerson([KEPT, ...HIDDEN]);
        await edit({ kept: "first" });
        await transfer(() => refused("max_length"));
        await edit({ note: "" });

        expect(sentBody(await transfer()).get("note")).toBe("");
    });
});

describe("the correction form of a refused task", () => {
    const URL_TASK = `/workitems/${TASK.pk}/edit/`;
    const INPUTS = [
        "assigned_to", "due_date", "due_time", "expected_updated_at", "item_type", "priority", "recurrence",
        "remind_at", "title",
    ];

    async function editTask(values) {
        onLine(false);
        await openPerson();
        const task = person.data.workitems.find((item) => item.pk === TASK.pk);
        expect(task.can_edit_ui).toBe(true);
        person.startEditWorkItem(task);
        const shown = { ...person.wiValues };
        Object.assign(person.wiValues, values);
        await person.saveEditWorkItem(task);
        expect(person.wiError).toBe("");
        onLine(true);
        return shown;
    }

    it("always holds every input, so an emptied one is the person's decision", async () => {
        await savePerson([KEPT], undefined, [TASK]);
        await editTask({ title: "First" });
        await transfer(() => refused("max_length"));
        await savePerson([KEPT, ...HIDDEN], undefined, [TASK]);
        await loadPage();
        expect(await editTask({ due_time: "" })).toMatchObject({ title: "First", due_time: "09:05" });

        const body = sentBody(await transfer(), URL_TASK);

        expect([...body.keys()].sort()).toEqual(INPUTS);
        expect(body.get("due_time")).toBe("");
    });

    it("shows the time of the copy if the draft is older than the time field", async () => {
        const formData = {
            item_type: "task", title: "First", priority: "normal", due_date: "2030-01-02", remind_at: "",
            recurrence: "none", assigned_to: "",
        };
        await store.saveOfflineEdit({
            pk: TASK.pk, clientPk: PK_CLIENT, occurredAt: "", localStatus: "modified",
            data: { kind: "workitem", formData, expectedUpdatedAt: TASK.updated_at, canEdit: true },
        });
        await savePerson([KEPT], undefined, [TASK]);
        const shown = await editTask({ title: "Second" });

        expect(sentBody(await transfer(), URL_TASK).get("due_time")).toBe("09:05");
        expect(shown).toMatchObject({ title: "First", due_time: "09:05" });
    });
});

describe("an entry in such a field that the person removes again", () => {
    const entered = Object.fromEntries(Object.entries(RECORDED.entries).map(([slug, entry]) => [slug, entry.entered]));
    const removed = Object.fromEntries(Object.entries(RECORDED.entries).map(([slug, entry]) => [slug, entry.removed]));
    const draft = async () => (await store.getOfflineEvent(PK_EVENT)).data;
    const byName = (pairs) => [...pairs].sort((a, b) => (a.join() < b.join() ? -1 : 1));

    it("sends the recorded inputs, none of them for the removed entries", async () => {
        await refusedDraft(EVERY_TYPE);
        await edit({ kept: "second", ...entered });
        await transfer(() => refused("max_length"));
        await loadPage();
        await edit({ kept: "third", ...removed });

        expect(byName(sentBody(await transfer()))).toEqual(byName(RECORDED.sent));
    });

    it.each(EVERY_TYPE)("is not sent as an emptied $slug field", async (field) => {
        await refusedDraft([field]);
        await edit({ [field.slug]: entered[field.slug] });
        await edit({ [field.slug]: removed[field.slug] });

        expect((await draft()).formData).toEqual({ kept: "first" });
        const body = sentBody(await transfer());
        expect(body.has(field.slug)).toBe(false);
        expect(offered(body)).toEqual(["", "kept"]);
    });

    it("keeps the hint, the entry and the optional input until then", async () => {
        const fields = EVERY_TYPE.map((field) => ({ ...field, is_required: true }));
        await refusedDraft(fields);
        await edit(entered);
        await transfer(() => refused("max_length"));
        await loadPage();

        for (let round = 0; round < 2; round += 1) {
            const contact = await openPerson();
            person.startEdit(contact);
            expect({ ...person.editValues }).toEqual({ kept: "first", ...entered });
            for (const field of person.editFields.slice(1)) {
                expect([field.slug, field.isUnknown, field.isRequired]).toEqual([field.slug, true, false]);
                expect(field.hintId).toBe(`offline-edit-hint-${field.slug}`);
            }
            // A further refusal and a newer copy change nothing.
            await transfer(() => refused("max_length"));
            await savePerson([KEPT, ...fields], "2026-11-01T12:00:00+00:00");
        }
    });

    it("sends the entry as long as it stays", async () => {
        await refusedDraft(EVERY_TYPE);
        await edit(entered);
        await transfer(() => refused("max_length"));
        await loadPage();
        await edit({ kept: "second" });

        const body = sentBody(await transfer());

        for (const [slug, value] of Object.entries(entered)) {
            expect([slug, body.getAll(slug)]).toEqual([slug, [value].flat().map(String)]);
        }
        expect(offered(body)).toEqual(["", "kept", ...Object.keys(entered)].sort());
    });

    it("is not sent when the draft was still waiting for its first transfer", async () => {
        await savePerson([KEPT]);
        await edit({ kept: "first" });
        await savePerson([KEPT, ...HIDDEN]);
        await edit({ note: "entered" });
        await edit({ note: "" });

        expect(sentBody(await transfer()).has("note")).toBe(false);
    });

    it("is not sent when the field was missing from the form in between", async () => {
        await refusedDraft();
        await edit({ note: "entered" });
        await savePerson([KEPT]);
        await edit({ kept: "second" });
        expect((await draft()).formData).toEqual({ kept: "second", note: "entered" });
        await savePerson([KEPT, ...HIDDEN]);
        await edit({ note: "" });

        expect(sentBody(await transfer()).has("note")).toBe(false);
    });

    it("does not remove what another tab entered in the meantime", async () => {
        await refusedDraft();
        onLine(false);
        const contact = await openPerson(); // shows the field empty
        person.startEdit(contact);
        const other = mount("offlineClientView", { pk: PK_CLIENT });
        other.init();
        await other.load();
        other.startEdit(other.data.events[0]);
        other.editValues.note = "entered";
        await other.saveEdit(other.data.events[0]);
        other.destroy();
        await person.saveEdit(contact);

        expect((await draft()).formData).toEqual({ kept: "first", note: "entered" });
    });

    it("still sends an emptied field whose value the draft had", async () => {
        await savePerson([KEPT, HIDDEN[0]]);
        await edit({ kept: "first" });
        await transfer(() => refused("max_length"));
        await savePerson([KEPT, ...HIDDEN]);
        await edit({ note: "entered", flag: true });
        await edit({ note: "", flag: false });

        const body = sentBody(await transfer());

        expect([body.get("note"), body.has("flag")]).toEqual(["", false]);
    });

    it("treats a draft from before the update as before", async () => {
        await savePerson([KEPT, ...HIDDEN]);
        await store.saveOfflineEdit({
            pk: PK_EVENT, clientPk: PK_CLIENT, occurredAt: "", localStatus: "modified",
            data: {
                formData: { kept: "first", note: "entered" }, documentTypePk: "contact-type",
                expectedUpdatedAt: "2026-11-01T10:00:00+00:00",
            },
        });
        await edit({ note: "" });

        expect(sentBody(await transfer()).get("note")).toBe("");
    });

    it("names the fields only in the encrypted part of the draft", async () => {
        const output = ["log", "info", "warn", "error"].map((level) => vi.spyOn(console, level));
        await refusedDraft();
        await edit({ note: "entered" });
        await edit({ note: "" });

        const row = await store.db.events.get(PK_EVENT);
        expect(Object.keys(row).sort()).toEqual(["clientPk", "data", "localStatus", "pk"]);
        expect(Object.keys(row.data).sort()).toEqual(["ct", "iv", "v"]);
        expect((await draft()).unknownFields).toEqual(["note", "flag", "choices"]);
        expect(JSON.stringify(output.flatMap((spy) => spy.mock.calls))).not.toContain("entered");
    });

    describe("after a conflict", () => {
        async function resolve(serverValues, action, choice) {
            await refusedDraft();
            await edit({ note: "entered" });
            const answer = { server_state: { data_json: serverValues, updated_at: "2026-11-01T11:00:00+00:00" } };
            await transfer(() => new Response(JSON.stringify(answer), { status: 409 }));
            const resolver = mount("conflictResolver", { eventPk: PK_EVENT });
            resolver.init();
            await resolver.load();
            expect(resolver.error).toBe("");
            for (const row of resolver.diffRows) row.choice = choice;
            // Refused once more, so that the draft opens in the form again.
            answerWith(() => refused("max_length"));
            await resolver[action]();
            await loadPage();
        }

        it.each([["keepLocal", "local"], ["keepMerged", "local"], ["keepMerged", "server"]])(
            "is sent as emptied once the comparison showed the stored value (%s, %s)",
            async (action, choice) => {
                await resolve({ kept: "old", note: STORED.note }, action, choice);
                const contact = await openPerson();
                person.startEdit(contact);
                const note = person.editFields.find((field) => field.slug === "note");
                expect([note.value, note.isUnknown]).toEqual([choice === "server" ? STORED.note : "entered", false]);
                await edit({ note: "" });

                expect(sentBody(await transfer()).get("note")).toBe("");
            },
        );

        it("is not sent if the comparison did not name the field", async () => {
            await resolve({ kept: "old" }, "keepLocal", "local");
            await edit({ note: "" });

            expect(sentBody(await transfer()).has("note")).toBe(false);
        });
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

it("keeps a documentation field named next in the text export of a queued form", async () => {
    // No form with documentation fields sends a return address (Refs #3386).
    const form = [["kept", "x"], ["next", "Synthetic value 4711"], [OFFERED, "kept"], [OFFERED, "next"]];
    await window.offlineQueue.enqueueRequest(URL_EDIT, "POST", new URLSearchParams(form).toString(), {
        "content-type": "application/x-www-form-urlencoded",
    });
    const [{ id }] = await store.db.queue.toArray();

    expect({ ...(await store.getQueuedForm(id)).formData }).toEqual({ kept: "x", next: "Synthetic value 4711" });
});

describe("a field whose type changes while a contact waits", () => {
    // Refs #3386: the types travel beside the values, like those of a task (Refs #3350).
    const LABELLED = [{ value: "a", label: "A" }, { value: "b", label: "B" }];
    const TYPED = [
        KEPT,
        { slug: "note", name: "Note", field_type: "textarea" },
        { slug: "flag", name: "Flag", field_type: "boolean" },
        { slug: "choices", name: "Choices", field_type: "multi_select", options: LABELLED },
    ];
    const as = (slug, fieldType, extra = {}) =>
        TYPED.map((field) => (field.slug === slug ? { ...field, field_type: fieldType, ...extra } : field));

    async function reopen() {
        const contact = await openPerson();
        person.startEdit(contact);
        return Object.fromEntries(person.editFields.map((field) => [field.slug, field]));
    }

    it("sends the types an edit was made with", async () => {
        await savePerson(TYPED);
        await edit({ note: "entered" });
        await savePerson(as("flag", "text"));

        const body = sentBody(await transfer());

        expect(body.getAll("_field_types").sort()).toEqual(["choices:multi_select", "flag:boolean", "kept:text", "note:textarea"]);
    });

    it("sends the types of a new contact", async () => {
        await savePerson(TYPED);
        await window.offlineEdit.markEventNew(PK_CLIENT, "contact-type", { note: "entered" }, { fieldTypes: { note: "textarea" } });

        const body = sentBody(await transfer(), "/events/new/");

        expect(body.getAll("_field_types")).toEqual(["note:textarea"]);
    });

    it("keeps the types out of the values that are shown and compared", async () => {
        await savePerson(TYPED);
        await edit({ note: "entered" });
        const contact = await openPerson();

        expect(Object.keys(contact.data_fields).sort()).toEqual(["choices", "flag", "kept", "note"]);
    });

    it.each([
        ["note", "boolean", {}, { note: "entered" }, "entered", "textarea", false],
        ["flag", "text", {}, { flag: true }, "true", "boolean", ""],
        ["note", "number", {}, { note: "007" }, "007", "textarea", ""],
        ["choices", "text", {}, { choices: ["a", "b"] }, "a,b", "multi_select", ""],
        ["choices", "select", { options: LABELLED }, { choices: ["a", "b"] }, "a,b", "multi_select", ""],
    ])("keeps %s for a %s field that cannot hold it", async (slug, fieldType, extra, values, sent, sentType, empty) => {
        await savePerson(TYPED);
        await edit(values);
        await savePerson(as(slug, fieldType, extra));

        const shown = (await reopen())[slug];
        expect(shown.isRetyped).toBe(true);
        expect(shown.value).toBe(empty);
        await edit({ kept: "second" });

        const body = sentBody(await transfer());
        expect(body.getAll(slug).join(",")).toBe(sent);
        expect(body.getAll("_field_types")).toContain(`${slug}:${sentType}`);
        expect(body.get("kept")).toBe("second");
    });

    it("sends the new entry instead once the person makes one", async () => {
        await savePerson(TYPED);
        await edit({ note: "about seven" });
        await savePerson(as("note", "number"));
        await edit({ note: "7" });

        const body = sentBody(await transfer());
        expect(body.getAll("note")).toEqual(["7"]);
        expect(body.getAll("_field_types")).toContain("note:number");
        expect((await reopen()).note.isRetyped).toBe(false);
    });

    it.each([
        ["note", "text", {}, { note: "entered" }, "entered"],
        ["note", "number", {}, { note: "42" }, "42"],
        ["choices", "select", { options: LABELLED }, { choices: ["b"] }, "b"],
    ])("takes over %s in a %s field that holds it", async (slug, fieldType, extra, values, value) => {
        await savePerson(TYPED);
        await edit(values);
        await savePerson(as(slug, fieldType, extra));

        const shown = (await reopen())[slug];
        expect([shown.isRetyped, shown.value]).toEqual([false, value]);
    });

    it("names the earlier entry where the person is asked for a new one", async () => {
        await savePerson(TYPED);
        await edit({ note: "about seven", choices: ["a", "b"] });
        await savePerson(as("note", "number").map((field) =>
            field.slug === "choices" ? { ...field, field_type: "select" } : field));

        const { note, choices, flag } = await reopen();
        expect([note.previousText, choices.previousText, flag.previousText]).toEqual(["about seven", "A, B", ""]);
        expect(note.describedBy).toBe("offline-edit-retyped-note");
        expect(flag.describedBy).toBeNull();
    });

    it("recognizes the type of a draft from before the update by its value", async () => {
        await savePerson(as("flag", "text"));
        await store.saveOfflineEdit({
            pk: PK_EVENT, clientPk: PK_CLIENT, occurredAt: "", localStatus: "modified",
            data: { formData: { kept: "new", flag: true }, documentTypePk: "contact-type", canEdit: true,
                expectedUpdatedAt: "2026-11-01T10:00:00+00:00" },
        });

        expect((await reopen()).flag.isRetyped).toBe(true);
        await edit({ kept: "second" });
        const body = sentBody(await transfer());
        expect([body.get("flag"), body.getAll("_field_types")]).toEqual(["true", expect.arrayContaining(["flag:boolean"])]);
    });
});
