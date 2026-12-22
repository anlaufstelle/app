// A value entered offline for a field that was removed before the transfer
// (Refs #3352). The server refuses it with 422 and the code
// "field_unavailable". The entry must stay on the device with the value, name
// its own reason under "Nicht übertragbar" and can be sent without the value
// on purpose. Real store, crypto, queue and components; only the network and
// the revocation check are replaced. The answers match the server contract in
// src/tests/offline/test_offline_removed_fields.py.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const PK_EVENT = "11111111-1111-4111-8111-111111111111";
const TOKEN = "2026-11-01T10:00:00+00:00";
const VALUE = "Synthetic draft 4711";
const REASON = "The field no longer exists";

const NOTE = { slug: "note", name: "Note", field_type: "text" };
const KEPT = { slug: "kept", name: "Kept", field_type: "text" };

const factories = {};
let store;
let person;

function onLine(value) {
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: value });
}

function validity() {
    return {
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        ttl: 3600,
    };
}

// The type keeps its key; only its fields change between two snapshots.
function saveFacility(fields) {
    return store.saveFacilityBundle({
        ...validity(),
        schema_version: store.FACILITY_BUNDLE_SCHEMA_VERSION,
        features: ["clients", "workitems"],
        workitem_document_types: [{ pk: "task-type", name: "Request", fields: fields }],
        assignable_users: [{ pk: "7", name: "Team" }],
    });
}

function savePerson(documentTypes) {
    return store.saveClientBundle({
        ...validity(),
        schema_version: store.BUNDLE_SCHEMA_VERSION,
        client: { pk: PK_CLIENT, data_fields: {}, field_metadata: [] },
        document_types: documentTypes,
        events: [
            {
                pk: PK_EVENT,
                occurred_at: "2026-11-01T09:00:00+00:00",
                updated_at: TOKEN,
                document_type_pk: "contact-type",
                document_type_name: "Counselling",
                data_fields: { note: "stored", kept: "stored" },
                can_edit: true,
            },
        ],
        cases: [],
        workitems: [],
        assignable_users: [],
    });
}

const contactType = (fields) => [{ pk: "contact-type", name: "Counselling", fields: fields }];

function refusal(...names) {
    const errors = Object.fromEntries(names.map((name) => [name, [{ message: "", code: "field_unavailable" }]]));
    return new Response(JSON.stringify({ error: "invalid", errors: errors }), { status: 422 });
}

function saved() {
    return new Response(JSON.stringify({ status: "saved" }), {
        status: 200,
        headers: { "X-Offline-Replay-Result": "saved" },
    });
}

// Answers like the server without the field "note": refuse a filled value, store the rest.
function serverWithoutNote() {
    const post = vi.fn(async (_url, options) =>
        new URLSearchParams(String(options.body)).get("note") ? refusal("note") : saved(),
    );
    vi.stubGlobal("fetch", post);
    return post;
}

const sentBody = (post, call = 0) => new URLSearchParams(String(post.mock.calls[call][1].body));
const sentKey = (post, call = 0) => new Headers(post.mock.calls[call][1].headers).get("X-Idempotency-Key");

function mount(name, dataset = {}) {
    const root = document.createElement("div");
    Object.assign(root.dataset, dataset);
    document.body.append(root);
    const component = factories[name]();
    component.$el = root;
    component.$root = root;
    return component;
}

async function openList() {
    const list = mount("conflictList", { reasonInvalid: "Rejected", reasonFieldUnavailable: REASON });
    list.init();
    await list.load();
    return list;
}

async function openTaskForm() {
    window.history.replaceState(null, "", "/workitems/new/");
    const form = mount("offlineWorkItemCreate");
    await form.init();
    return form;
}

async function openPerson() {
    person = mount("offlineClientView", { pk: PK_CLIENT, deadReasonFieldUnavailable: REASON });
    person.init();
    person._reconcile = vi.fn(async () => {});
    await person.load();
    return person;
}

// Fill the open task form, then take the field away before or after saving.
async function makeTask({ removeBeforeSave }) {
    onLine(false);
    await saveFacility([NOTE, KEPT]);
    const form = await openTaskForm();
    form.wiValues.title = "Offline task";
    form.editValues.note = VALUE;
    form.editValues.kept = "stays";
    if (removeBeforeSave) await saveFacility([KEPT]);
    await form.saveCreate();
    expect(form.saved).toBe(true);
    if (!removeBeforeSave) await saveFacility([KEPT]);
    onLine(true);
    const [row] = await store.listModifiedEvents();
    return row;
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
    await import("../../src/static/js/offline-create.js");
    await import("../../src/static/js/offline-client-view.js");
    await import("../../src/static/js/conflict-list.js");
    document.dispatchEvent(new Event("alpine:init"));
    store = window.offlineStore;
    window.offlineClient = store;
    // Replay classification assumes a previously validated revocation list.
    store.isRevocationPending = async () => false;
    store.applyClientRevocations = async () => ({ status: "ok" });
    for (const table of ["events", "clients", "facility", "queue"]) await store.db[table].clear();
});

afterEach(() => {
    person?.destroy();
    person = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
});

describe("a task from the offline creation page", () => {
    it.each([
        ["while the form was open", true],
        ["after it was stored", false],
    ])("keeps the value and names the reason when the field was removed %s", async (_label, removeBeforeSave) => {
        const task = await makeTask({ removeBeforeSave });
        const post = serverWithoutNote();

        await window.offlineEdit.replayAllModifiedEvents();

        expect(post).toHaveBeenCalledTimes(1);
        expect(sentBody(post).get("note")).toBe(VALUE);
        const row = await store.getOfflineEvent(task.pk);
        expect(row.localStatus).toBe("dead");
        expect(row.data.formData).toMatchObject({ note: VALUE, kept: "stays" });
        const [item] = (await openList()).deadEvents;
        expect(item.noteText).toContain(VALUE);
        expect(item.reasonText).toBe(REASON);
    });

    it("sends the rest once after the person decided to save without the value", async () => {
        const task = await makeTask({ removeBeforeSave: false });
        const post = serverWithoutNote();
        await window.offlineEdit.replayAllModifiedEvents();
        const list = await openList();

        expect(list.deadEvents[0].canSendWithoutFields).toBe(true);
        await list.sendDeadEventWithoutFields(task.pk);
        await window.offlineEdit.replayAllModifiedEvents();

        expect(post).toHaveBeenCalledTimes(2);
        expect(sentBody(post, 1).has("note")).toBe(false);
        expect(sentBody(post, 1).get("kept")).toBe("stays");
        // The same key lets the server recognise a repeated creation.
        expect(sentKey(post, 1)).toBe(sentKey(post, 0));
        expect(await store.getOfflineEvent(task.pk)).toBeNull();
    });

    // The first sync after an update can still run with the previous scripts.
    it("recognises a refusal that the previous version stored as invalid", async () => {
        const task = await makeTask({ removeBeforeSave: false });
        await store.markEventDead(task.pk, "invalid", JSON.stringify({ note: ["field_unavailable"] }));
        const list = await openList();

        expect(list.deadEvents[0]).toMatchObject({
            reasonText: REASON, canSendWithoutFields: true, showEditCorrectionHint: false,
            fieldErrors: [{ key: "note", text: "note" }],
        });
        const post = serverWithoutNote();
        await list.sendDeadEventWithoutFields(task.pk);
        expect(sentBody(post).has("note")).toBe(false);
        expect(await store.getOfflineEvent(task.pk)).toBeNull();
    });

    it("keeps the value through an unchanged retry", async () => {
        const task = await makeTask({ removeBeforeSave: false });
        serverWithoutNote();
        await window.offlineEdit.replayAllModifiedEvents();
        await (await openList()).retryDeadEvent(task.pk);
        await window.offlineEdit.replayAllModifiedEvents();

        const row = await store.getOfflineEvent(task.pk);
        expect(row.localStatus).toBe("dead");
        expect(row.data.formData.note).toBe(VALUE);
    });

    // The replay drops "description" from tasks stored before task types had
    // fields. With a task type it is an ordinary field that is still offered.
    it("sends a field with the slug of the removed description column", async () => {
        onLine(false);
        await saveFacility([{ slug: "description", name: "Description", field_type: "text" }]);
        const form = await openTaskForm();
        form.wiValues.title = "Offline task";
        form.editValues.description = VALUE;
        await form.saveCreate();
        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);

        await window.offlineEdit.replayAllModifiedEvents();

        expect(sentBody(post).get("document_type")).toBe("task-type");
        expect(sentBody(post).get("description")).toBe(VALUE);
    });
});

describe("an online task form queued by the service worker", () => {
    async function enqueueForm() {
        const body = new URLSearchParams({ title: "Offline task", document_type: "task-type", note: VALUE, kept: "stays" });
        await window.offlineQueue.enqueueRequest("/workitems/new/", "POST", body.toString(), {
            "content-type": "application/x-www-form-urlencoded",
        });
    }

    it("keeps the entry, names the reason and leaves nothing readable in the row", async () => {
        await enqueueForm();
        const post = serverWithoutNote();

        await window.offlineQueue.replayQueue();

        expect(sentBody(post).get("note")).toBe(VALUE);
        const [item] = (await openList()).queueDead;
        const stored = await store.getDecrypted("queue", item.id);
        expect(new URLSearchParams(stored.data.body).get("note")).toBe(VALUE);
        const { data: _encrypted, ...readable } = await store.db.queue.get(item.id);
        expect(JSON.stringify(readable)).not.toContain(VALUE);
        expect(JSON.stringify(readable)).not.toContain("note");
        expect(item.reasonText).toBe(REASON);
    });

    it("sends the rest once after the person decided to save without the value", async () => {
        await enqueueForm();
        const post = serverWithoutNote();
        await window.offlineQueue.replayQueue();
        const list = await openList();

        expect(list.queueDead[0].canSendWithoutFields).toBe(true);
        await list.sendQueueEntryWithoutFields(list.queueDead[0].id);
        await window.offlineQueue.replayQueue();

        expect(post).toHaveBeenCalledTimes(2);
        expect(sentBody(post, 1).has("note")).toBe(false);
        expect(sentBody(post, 1).get("kept")).toBe("stays");
        expect(sentKey(post, 1)).toBe(sentKey(post, 0));
        expect(await store.count("queue")).toBe(0);
    });

    it("names the field without the prefix of a renamed detail", async () => {
        await window.offlineQueue.enqueueRequest(
            "/workitems/new/", "POST", "title=Offline+task&detail_priority=" + VALUE + "&2nd-note=x",
            { "content-type": "application/x-www-form-urlencoded" },
        );
        const post = vi.fn(async () => refusal("detail_priority", "2nd-note"));
        vi.stubGlobal("fetch", post);
        await window.offlineQueue.replayQueue();
        const list = await openList();
        expect(list.queueDead[0].fieldErrors.map((field) => field.text)).toEqual(["priority", "2nd-note"]);

        post.mockImplementation(async () => saved());
        await list.sendQueueEntryWithoutFields(list.queueDead[0].id);
        expect([...sentBody(post, 1).keys()]).toEqual(["title"]);
    });

    it("forgets the fields when a retry is refused for another reason", async () => {
        await enqueueForm();
        serverWithoutNote();
        await window.offlineQueue.replayQueue();
        await (await openList()).retryQueueEntry((await store.listQueueEntries())[0].id);
        vi.stubGlobal("fetch", vi.fn(async () => new Response(
            JSON.stringify({ errors: { title: [{ code: "max_length" }] } }), { status: 422 },
        )));
        await window.offlineQueue.replayQueue();

        const list = await openList();
        const [item] = list.queueDead;
        expect(item).toMatchObject({ reasonText: "Rejected", canSendWithoutFields: false, canExport: true });
        expect(item.fieldErrors).toEqual([]);
        await list.sendQueueEntryWithoutFields(item.id);
        expect(list.feedbackType).toBe("error");
        expect(new URLSearchParams((await store.getDecrypted("queue", item.id)).data.body).get("note")).toBe(VALUE);
    });

    it("exports forms only, after a confirmation and without technical inputs", async () => {
        await window.offlineQueue.enqueueRequest("/partials/tally/increment/", "POST", "document_type=x", {});
        await window.offlineQueue.enqueueRequest(
            `/events/${PK_EVENT}/edit/`, "POST",
            new URLSearchParams({ csrfmiddlewaretoken: "secret", expected_updated_at: TOKEN, note: VALUE, empty: "" }).toString(),
            { "content-type": "application/x-www-form-urlencoded" },
        );
        vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 422 })));
        await window.offlineQueue.replayQueue();
        const list = await openList();
        expect(list.queueDead.map((item) => item.canExport)).toEqual([false, true]);
        vi.spyOn(window.HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
        window.URL.createObjectURL = vi.fn(() => "blob:stub");
        window.URL.revokeObjectURL = vi.fn();
        const audit = vi.spyOn(window.offlineQueue, "enqueueRequest").mockResolvedValue();
        const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);

        await list.exportQueueEntry(list.queueDead[1].id);
        expect(window.URL.createObjectURL).not.toHaveBeenCalled();
        expect(audit).not.toHaveBeenCalled();

        confirm.mockReturnValue(true);
        await list.exportQueueEntry(list.queueDead[1].id);
        expect(await window.URL.createObjectURL.mock.calls[0][0].text()).toBe("note: " + VALUE);
        expect(JSON.parse(audit.mock.calls[0][2])).toEqual({ event_pk: PK_EVENT });
    });

    it("offers the value as a text file", async () => {
        await enqueueForm();
        serverWithoutNote();
        await window.offlineQueue.replayQueue();
        const list = await openList();
        vi.spyOn(window, "confirm").mockReturnValue(true);
        vi.spyOn(window.HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
        window.URL.createObjectURL = vi.fn(() => "blob:stub");
        window.URL.revokeObjectURL = vi.fn();

        await list.exportQueueEntry(list.queueDead[0].id);

        const [blob] = window.URL.createObjectURL.mock.calls[0];
        expect(await blob.text()).toContain("note: " + VALUE);
    });
});

describe("a contact draft in the offline person record", () => {
    async function editContact() {
        onLine(false);
        await savePerson(contactType([NOTE, KEPT]));
        await openPerson();
        const contact = person.data.events[0];
        person.startEdit(contact);
        person.editValues.note = VALUE;
        await person.saveEdit(contact);
    }

    async function createContact() {
        onLine(false);
        await savePerson(contactType([NOTE, KEPT]));
        await openPerson();
        person.startCreate();
        person.createDocTypePk = "contact-type";
        person.onCreateDocTypeChange();
        person.editValues.note = VALUE;
        await person.saveCreate();
    }

    it.each([
        ["an edit", editContact, "field", contactType([KEPT])],
        ["a new contact", createContact, "field", contactType([KEPT])],
        ["an edit", editContact, "type", []],
        ["a new contact", createContact, "type", []],
    ])("%s survives another edit after the %s left the description", async (_label, prepare, _missing, types) => {
        await prepare();
        const [draft] = await store.listModifiedEvents();
        await savePerson(types);
        await person.load();

        const contact = person.data.events.find((entry) => entry.pk === draft.pk);
        expect(contact.can_edit_ui).toBe(true);
        person.startEdit(contact);
        expect(person.editFields.map((field) => field.slug)).not.toContain("note");
        await person.saveEdit(contact);

        const row = await store.getOfflineEvent(draft.pk);
        expect(row.localStatus).toBe(draft.localStatus);
        expect(row.data.formData.note).toBe(VALUE);
        expect(row.data.documentTypePk).toBe("contact-type");
    });

    it.each([
        ["an edit", editContact],
        ["a new contact", createContact],
    ])("%s keeps the value and names the reason after the refusal", async (_label, prepare) => {
        await prepare();
        await savePerson(contactType([KEPT]));
        onLine(true);
        const post = serverWithoutNote();

        await window.offlineEdit.replayAllModifiedEvents();

        expect(sentBody(post).get("note")).toBe(VALUE);
        const [item] = (await openList()).deadEvents;
        expect(item.noteText).toContain(VALUE);
        expect(item.reasonText).toBe(REASON);
    });

    it("explains a refusal right after saving online and keeps the value", async () => {
        await savePerson(contactType([NOTE, KEPT]));
        await openPerson();
        const contact = person.data.events[0];
        person.startEdit(contact);
        person.editValues.note = VALUE;
        serverWithoutNote();

        await person.saveEdit(contact);
        await person.load();

        expect(person.showDeadReason).toBe(true);
        expect(person.showDead).toBe(false);
        expect(person.lastDeadReasonText).toBe(REASON);
        expect(person.data.events[0]).toMatchObject({ shows_dead_reason: true, dead_reason_text: REASON, can_edit_ui: false });
        expect((await store.getOfflineEvent(PK_EVENT)).data.formData.note).toBe(VALUE);
    });

    it("sends an edit without the value under a new key and the same version", async () => {
        await editContact();
        await savePerson(contactType([KEPT]));
        onLine(true);
        const post = serverWithoutNote();
        await window.offlineEdit.replayAllModifiedEvents();
        const list = await openList();

        expect(list.deadEvents[0].canSendWithoutFields).toBe(true);
        await list.sendDeadEventWithoutFields(PK_EVENT);
        await window.offlineEdit.replayAllModifiedEvents();

        expect(post).toHaveBeenCalledTimes(2);
        expect(sentBody(post, 1).has("note")).toBe(false);
        expect(sentBody(post, 1).get("expected_updated_at")).toBe(TOKEN);
        expect(sentKey(post, 1)).not.toBe(sentKey(post, 0));
        expect((await store.getOfflineEvent(PK_EVENT)).localStatus).toBe("clean");
    });
});
