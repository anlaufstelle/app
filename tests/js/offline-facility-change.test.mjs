// Offline work of an account that moves to another facility (Refs #3361).
// Every transfer states the facility its entry was written in. The server
// refuses an entry from another facility with 422 and the code
// "other_facility"; the entry stays on the device with its own reason.
// The move also ends the offline key. What was not sent before is unreadable
// after the next sign-in, and the person has to learn about it. A changed role
// ends the key the same way. Real store, crypto, queue and components; only
// the network and the revocation check are replaced. The answers match the
// server contract in src/tests/offline/test_offline_facility_change.py.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const OLD_FACILITY = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const NEW_FACILITY = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb";
const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const PK_TASK = "77777777-7777-4777-8777-777777777777";
const PASSPHRASE = "correct horse battery";
const OLD_SALT = "c2FsdHNhbHRzYWx0";
const NEW_SALT = "bmV3LXNhbHQtMTIzNDU2";
const VALUE = "synthetic-draft-4711";
const REASON = "Written in another facility";
const UNKNOWN_REASON = "Facility not known";

const factories = {};
let store;

// What the server tells about the key at the sign-in: always the same account,
// and a state that changes with the salt.
const marks = (salt) => ({ account: "account-x", keyState: "state-" + salt });

function validity() {
    return {
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        ttl: 3600,
    };
}

// The page and the stored form data both belong to the facility of the account.
function atFacility(pk) {
    document.body.dataset.facilityId = pk;
    return store.saveFacilityBundle({
        ...validity(),
        schema_version: store.FACILITY_BUNDLE_SCHEMA_VERSION,
        facility_pk: pk,
        features: ["clients", "workitems"],
        workitem_document_types: [],
        assignable_users: [{ pk: "7", name: "Team" }],
    });
}

function savePerson() {
    return store.saveClientBundle({
        ...validity(),
        schema_version: store.BUNDLE_SCHEMA_VERSION,
        client: { pk: PK_CLIENT, data_fields: {}, field_metadata: [] },
        document_types: [],
        events: [],
        cases: [],
        workitems: [],
        assignable_users: [],
    });
}

function serverAnswers(response) {
    const post = vi.fn(async () => response());
    vi.stubGlobal("fetch", post);
    return post;
}

const refusal = () =>
    new Response(JSON.stringify({ error: "invalid", errors: { __all__: [{ message: "", code: "other_facility" }] } }), {
        status: 422,
    });

const saved = () => new Response(JSON.stringify({ status: "saved" }), {
    status: 200,
    headers: { "X-Offline-Replay-Result": "saved" },
});

const statedFacility = (post) => new Headers(post.mock.calls[0][1].headers).get("X-Offline-Facility");

async function openList() {
    const root = document.createElement("div");
    Object.assign(root.dataset, {
        reasonInvalid: "Rejected",
        reasonOtherFacility: REASON,
        reasonFacilityUnknown: UNKNOWN_REASON,
        labelWorkitem: "Task",
        labelContact: "Contact",
        labelTally: "Tally",
        labelContactOrTask: "Contact or task",
        labelRecorded: "Recorded:",
        labelNoticed: "Noticed:",
        labelActionFailed: "Failed",
    });
    document.body.append(root);
    const list = factories.conflictList();
    list.$el = root;
    list.init();
    await list.load();
    return list;
}

const writeTask = (client = "") => window.offlineEdit.markWorkItemNew(client, { title: VALUE });
const writeContact = (client = "") => window.offlineEdit.markEventNew(client, "contact-type", { note: VALUE });
const queueForm = (url) =>
    window.offlineQueue.enqueueRequest(typeof url === "string" ? url : "/workitems/new/", "POST", new URLSearchParams({ title: VALUE }).toString(), {
        "content-type": "application/x-www-form-urlencoded",
    });

async function sendAll() {
    await window.offlineQueue.replayQueue();
    await window.offlineEdit.replayAllModifiedEvents();
}

beforeEach(async () => {
    vi.resetModules();
    for (const name of ["offlineStore", "offlineEdit", "offlineQueue", "offlineClient", "syncOrchestrator"]) {
        delete window[name];
    }
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: true });
    window.csrfUtils = { fromMeta: () => "csrf-token", refresh: async () => "csrf-token" };
    window.Alpine = {
        addInitSelector: vi.fn(),
        directive: vi.fn(),
        data: (name, factory) => {
            factories[name] = factory;
        },
    };
    // A page keeps the facility it was opened in, also when the account signs in elsewhere meanwhile.
    document.body.dataset.facilityId = OLD_FACILITY;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.ready();
    await window.crypto_session.deriveSessionKey(PASSPHRASE, OLD_SALT, undefined, marks(OLD_SALT));
    await importOfflineStoreModules();
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-queue.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/conflict-list.js");
    document.dispatchEvent(new Event("alpine:init"));
    store = window.offlineStore;
    window.offlineClient = store;
    store.isRevocationPending = async () => false;
    await store.purgeAll();
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
    delete document.body.dataset.facilityId;
});

describe("an entry written in the old facility", () => {
    it.each([
        ["a task", writeTask],
        ["a contact", writeContact],
        ["a queued form", queueForm],
    ])("states that facility when %s is sent from the new one", async (_label, write) => {
        await atFacility(OLD_FACILITY);
        await write();
        await atFacility(NEW_FACILITY);
        const post = serverAnswers(saved);

        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(statedFacility(post)).toBe(OLD_FACILITY);
    });

    it.each([
        ["a task", "/workitems/", async () => window.offlineEdit.markWorkItemModified(PK_TASK, { title: VALUE }, { expectedUpdatedAt: "t" })],
        ["a contact", "/events/", async () => window.offlineEdit.markEventModified(PK_TASK, { note: VALUE }, { expectedUpdatedAt: "t" })],
        ["the status of a task", "/workitems/", async () => window.offlineQueue.enqueueRequest(
            `/partials/workitems/${PK_TASK}/status/`, "POST", "status=done", { "content-type": "application/x-www-form-urlencoded" })],
        ["the report of an export", "/api/", async () => window.offlineQueue.enqueueRequest(
            window.URL_PATTERNS.ENDPOINTS.AUDIT_NOTE_EXPORT, "POST", "{}", { "content-type": "application/json" })],
    ])("states it for a change of %s, too", async (_label, path, write) => {
        await write();
        await atFacility(NEW_FACILITY);
        const post = serverAnswers(saved);

        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(post.mock.calls[0][0]).toContain(path);
        expect(statedFacility(post)).toBe(OLD_FACILITY);
    });

    it.each([
        ["a task", writeTask, (pk) => window.offlineEdit.markWorkItemModified(pk, { title: "Corrected" })],
        ["a contact", writeContact, (pk) => window.offlineEdit.markEventModified(pk, { note: "Corrected" })],
    ])("stays there when %s is corrected before the transfer", async (_label, write, correct) => {
        const { pk } = await write();
        document.body.dataset.facilityId = NEW_FACILITY;
        await correct(pk);
        const post = serverAnswers(saved);

        await sendAll();

        expect(new URLSearchParams(post.mock.calls[0][1].body).toString()).toContain("Corrected");
        expect(statedFacility(post)).toBe(OLD_FACILITY);
    });

    it("keeps the facility inside the encrypted content only", async () => {
        await writeTask();
        await queueForm();

        const rows = [...(await store.db.events.toArray()), ...(await store.db.queue.toArray())];

        expect(rows).toHaveLength(2);
        expect(JSON.stringify(rows)).not.toContain(OLD_FACILITY);
    });
});

describe("a page that is the same for every account", () => {
    beforeEach(() => atFacility(OLD_FACILITY).then(() => delete document.body.dataset.facilityId));

    it("takes the facility from the stored form data", async () => {
        await writeTask();
        const post = serverAnswers(saved);

        await sendAll();

        expect(statedFacility(post)).toBe(OLD_FACILITY);
    });

    it("still knows it after the form data has expired, and leaves them alone", async () => {
        await store.saveFacilityBundle({
            ...validity(),
            expires_at: new Date(Date.now() - 1000).toISOString(),
            schema_version: store.FACILITY_BUNDLE_SCHEMA_VERSION,
            facility_pk: OLD_FACILITY,
        });

        expect(await store.pageFacilityId()).toBe(OLD_FACILITY);
        // The copy and the shared list of accounts it wrote both stay (Refs #3330).
        expect(await store.db.facility.toCollection().primaryKeys()).toEqual(["roster", "self"]);
    });

    it("belongs to the facility it was opened in after a sign-in elsewhere in another tab", async () => {
        expect(await store.pageFacilityId()).toBe(OLD_FACILITY);
        await atFacility(NEW_FACILITY);
        delete document.body.dataset.facilityId;
        await writeTask();
        const post = serverAnswers(saved);

        await sendAll();

        expect(statedFacility(post)).toBe(OLD_FACILITY);
    });

    it("states no facility when none is known, and does not add one later", async () => {
        await store.db.facility.clear();
        const { pk } = await writeTask();
        await atFacility(NEW_FACILITY);
        await window.offlineEdit.markWorkItemModified(pk, { title: "Corrected" });
        const post = serverAnswers(saved);

        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(statedFacility(post)).toBeNull();
    });
});

const unknown = () =>
    new Response(JSON.stringify({ error: "invalid", errors: { __all__: [{ message: "", code: "facility_unknown" }] } }), {
        status: 422,
    });

describe("a refusal because of the facility", () => {
    it.each([
        ["a task", writeTask, "deadEvents"],
        ["a contact", writeContact, "deadEvents"],
        ["a queued form", queueForm, "queueDead"],
    ])("keeps %s and names the reason after the refusal", async (_label, write, group) => {
        await atFacility(OLD_FACILITY);
        await write();
        serverAnswers(refusal);

        await sendAll();

        const [item] = (await openList())[group];
        expect(item.reasonText).toBe(REASON);
        const table = group === "deadEvents" ? "events" : "queue";
        expect(JSON.stringify(await store.getDecrypted(table, item.pk ?? item.id))).toContain(VALUE);
    });

    it.each([
        ["a task", writeTask, "deadEvents"],
        ["a queued form", queueForm, "queueDead"],
    ])("offers to export or discard %s, but no transfer", async (_label, write, group) => {
        await write();
        serverAnswers(refusal);
        await sendAll();

        const [item] = (await openList())[group];

        expect(item).toMatchObject({ canRetry: false, canSaveHere: false, otherFacility: true, fieldErrors: [] });
        expect(group === "deadEvents" || item.canExport).toBe(true);
    });

    it("recognises a refusal that the previous scripts stored as invalid", async () => {
        const { pk } = await writeTask();
        await store.markEventDead(pk, "invalid", JSON.stringify({ __all__: ["other_facility"] }));

        const [item] = (await openList()).deadEvents;

        expect(item).toMatchObject({ reasonText: REASON, canRetry: false });
    });

    it("keeps the reason of a queued form out of the unencrypted part", async () => {
        await queueForm();
        serverAnswers(refusal);
        await sendAll();

        const [row] = await store.db.queue.toArray();

        expect(row.deadReason).toBe("invalid");
        expect(JSON.stringify(row)).not.toContain("facility");
    });

    it.each([
        ["a task", writeTask, "deadEvents", (list, item) => list.exportNote(item)],
        ["a queued form", () => queueForm(`/workitems/${PK_TASK}/edit/`), "queueDead", (list, item) => list.exportQueueEntry(item.id)],
    ])("reports the export of %s without naming its record", async (_label, write, group, exportItem) => {
        await write();
        serverAnswers(refusal);
        await sendAll();
        const list = await openList();
        vi.stubGlobal("confirm", () => true);
        vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
        Object.assign(URL, { createObjectURL: () => "blob:synthetic", revokeObjectURL: () => {} });

        await exportItem(list, list[group][0]);

        await vi.waitFor(async () => {
            const reports = (await store.listDecrypted("queue")).filter((row) => row.url.includes("note-export"));
            expect(reports.map((row) => row.data.body)).toEqual([JSON.stringify({ event_pk: "" })]);
        });
    });
});

describe("a task whose facility is not known", () => {
    const kinds = [
        ["a task", "deadEvents", writeTask, (list, item) => list.saveDeadEventHere(item.pk), (list, item) => list.discardDeadEvent(item.pk)],
        ["a queued form", "queueDead", queueForm, (list, item) => list.saveQueueEntryHere(item.id), (list, item) => list.discardQueueEntry(item.id)],
    ];
    const keyOf = (post) => new Headers(post.mock.calls[0][1].headers).get("X-Idempotency-Key");

    // As stored before the update: the entry names no facility.
    async function refusedOnce(write, group) {
        delete document.body.dataset.facilityId;
        await write();
        const post = serverAnswers(unknown);
        await sendAll();
        expect(statedFacility(post)).toBeNull();
        document.body.dataset.facilityId = NEW_FACILITY;
        const list = await openList();
        return { list, item: list[group][0], key: keyOf(post) };
    }

    it.each(kinds)("asks once what should happen to %s", async (_label, group, write) => {
        const { item } = await refusedOnce(write, group);
        expect(item).toMatchObject({ reasonText: UNKNOWN_REASON, canSaveHere: true, canRetry: false });

        const post = serverAnswers(saved);
        await sendAll();

        expect(post).not.toHaveBeenCalled();
    });

    it.each(kinds)("saves %s in the facility of the page after the decision", async (_label, group, write, saveHere) => {
        const { list, item, key } = await refusedOnce(write, group);
        const post = serverAnswers(saved);

        await saveHere(list, item);

        expect(post).toHaveBeenCalledTimes(1);
        expect(statedFacility(post)).toBe(NEW_FACILITY);
        expect(keyOf(post)).toBe(key);
        expect(post.mock.calls[0][1].body).toContain(VALUE);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it.each(kinds)("releases nothing while the facility of the page is not known (%s)", async (_label, group, write, saveHere) => {
        const { list, item } = await refusedOnce(write, group);
        delete document.body.dataset.facilityId;
        const fetched = serverAnswers(() => new Response("", { status: 500 }));

        await saveHere(list, item);

        expect(list.feedbackIsError).toBe(true);
        expect(fetched.mock.calls.every(([url]) => String(url).includes("bundle"))).toBe(true);
        expect((await openList())[group]).toHaveLength(1);
    });

    it.each(kinds)("discards %s only after a confirmation", async (_label, group, write, _saveHere, discard) => {
        const { list, item } = await refusedOnce(write, group);
        const confirm = vi.fn(() => false);
        vi.stubGlobal("confirm", confirm);
        await discard(list, item);
        expect(await store.hasUnsyncedData()).toBe(true);

        confirm.mockReturnValue(true);
        await discard(list, item);

        expect(confirm).toHaveBeenCalledTimes(2);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("cannot be assigned to a facility if the server refused it for another reason", async () => {
        const { pk } = await writeTask();
        await store.markEventDead(pk, "other-facility", JSON.stringify({ __all__: ["other_facility"] }));

        await expect(store.retryDeadEvent(pk, { facilityPk: NEW_FACILITY })).rejects.toThrow("FacilityNotAsked");
    });
});

describe("work that was not sent before the key ended", () => {
    // The first synchronisation after the next sign-in: read, send, tidy up.
    async function signInWithNewKey() {
        await window.crypto_session.deriveSessionKey(PASSPHRASE, NEW_SALT, undefined, marks(NEW_SALT));
        const post = serverAnswers(saved);
        await sendAll();
        await store.purgeExpired(Date.now());
        expect(post).not.toHaveBeenCalled();
    }

    it.each([
        ["a task", writeTask],
        ["a queued form", queueForm],
    ])("shows %s that can no longer be read", async (_label, write) => {
        await write();
        await signInWithNewKey();

        expect(await store.hasUnsyncedData()).toBe(true);
        expect((await openList()).showEmpty).toBe(false);
    });

    it.each([
        ["task", writeTask],
        ["contact", writeContact],
    ])("does not remove a %s for a person without a notice", async (_label, write) => {
        await savePerson();
        await write(PK_CLIENT);
        await signInWithNewKey();

        expect(await store.db.clients.count()).toBe(0);
        expect(await store.hasUnsyncedData()).toBe(true);
        expect((await openList()).showEmpty).toBe(false);
    });

    const writers = [
        ["a task", writeTask, "Contact or task", "Noticed:"],
        ["a contact", writeContact, "Contact or task", "Noticed:"],
        ["a queued form", queueForm, "Task", "Recorded:"],
        ["a queued tally", () => window.offlineQueue.enqueueRequest(
            "/partials/tally/increment/", "POST", `note=${VALUE}`, { "content-type": "application/x-www-form-urlencoded" }), "Tally", "Recorded:"],
    ];

    it.each(writers)("names time and kind of %s, and nothing else is left", async (_label, write, kind, time) => {
        await write();
        await signInWithNewKey();

        const list = await openList();
        const rows = [...(await store.db.events.toArray()), ...(await store.db.queue.toArray())];

        expect(list.notices).toHaveLength(1);
        expect(list.notices[0].label).toBe(kind);
        expect(list.notices[0].timeText).toMatch(new RegExp(`^${time} \\S`));
        expect(rows).toHaveLength(1);
        expect(rows[0].data).toBeUndefined();
        expect(rows[0].clientPk).toBeUndefined();
    });

    it("counts as many entries as the list shows", async () => {
        const counted = {};
        const remember = (event) => { counted[event.type] = event.detail; };
        window.addEventListener("offline-conflict-count", remember);
        window.addEventListener("offline-queue-count", remember);
        await savePerson();
        await writeTask(PK_CLIENT);
        await writeContact();
        await queueForm();
        await signInWithNewKey();

        const list = await openList();

        expect(list.notices).toHaveLength(3);
        await vi.waitFor(() => {
            expect(counted["offline-conflict-count"].count + counted["offline-queue-count"].blocked).toBe(3);
            expect(counted["offline-queue-count"].pending).toBe(0);
        });
        window.removeEventListener("offline-conflict-count", remember);
        window.removeEventListener("offline-queue-count", remember);
    });

    it("discards a line only after a confirmation, and only that one", async () => {
        await writeTask();
        await queueForm();
        await signInWithNewKey();
        const { pk } = await writeTask();
        const list = await openList();
        const confirm = vi.fn(() => false);
        vi.stubGlobal("confirm", confirm);
        const [first] = list.notices;
        await list.discardNotice(first);
        expect(list.notices).toHaveLength(2);

        confirm.mockReturnValue(true);
        await list.discardNotice(first);

        expect(confirm).toHaveBeenCalledTimes(2);
        expect(list.notices).toHaveLength(1);
        await store.discardNotice("events", pk);
        expect(await store.getOfflineEvent(pk)).not.toBeNull();
    });

    it("survives a fresh copy of the person that holds the same record", async () => {
        await savePerson();
        await window.offlineEdit.markEventModified(PK_TASK, { note: VALUE }, { clientPk: PK_CLIENT, expectedUpdatedAt: "t" });
        await signInWithNewKey();
        await store.saveClientBundle({
            ...validity(),
            schema_version: store.BUNDLE_SCHEMA_VERSION,
            client: { pk: PK_CLIENT, data_fields: {}, field_metadata: [] },
            document_types: [],
            events: [{ pk: PK_TASK, occurred_at: validity().generated_at, data_fields: {} }],
            cases: [],
            workitems: [],
            assignable_users: [],
        });

        expect((await openList()).notices).toHaveLength(1);
        expect((await store.getOfflineEvent(PK_TASK)).localStatus).toBe("clean");
    });

    it("stays when the person is removed from the device", async () => {
        await savePerson();
        await writeTask(PK_CLIENT);
        await signInWithNewKey();
        await savePerson();

        await store.removeOfflineClient(PK_CLIENT, { force: true });

        expect((await openList()).notices).toHaveLength(1);
    });

    it("leaves a line when the person is opened instead of synchronised", async () => {
        await savePerson();
        await writeTask(PK_CLIENT);
        await window.crypto_session.deriveSessionKey(PASSPHRASE, NEW_SALT, undefined, marks(NEW_SALT));

        expect(await store.getOfflineClient(PK_CLIENT)).toBeNull();

        expect((await openList()).notices).toHaveLength(1);
    });

    it("replaces the content of an entry that an earlier version only marked", async () => {
        const { pk } = await writeTask();
        await store.db.events.update(pk, { localStatus: "dead", keyRotated: true });
        await window.crypto_session.deriveSessionKey(PASSPHRASE, NEW_SALT, undefined, marks(NEW_SALT));

        expect((await openList()).notices).toHaveLength(1);
        expect((await store.db.events.toArray())[0].data).toBeUndefined();
    });

    it("keeps entries as they are while no key is loaded", async () => {
        await writeTask(PK_CLIENT);
        await queueForm();
        const before = JSON.stringify([await store.db.events.toArray(), await store.db.queue.toArray()]);
        await window.crypto_session.clearSessionKey();

        await openList();
        await store.purgeExpired(Date.now());

        expect(JSON.stringify([await store.db.events.toArray(), await store.db.queue.toArray()])).toBe(before);
    });
});

describe("a sign-in elsewhere while a transfer runs", () => {
    // The page has opened the entry; another tab signs in to the new facility
    // before the server answers.
    function signsInMeanwhile(answer) {
        const post = vi.fn(async () => {
            await window.crypto_session.deriveSessionKey(PASSPHRASE, NEW_SALT, undefined, marks(NEW_SALT));
            return answer();
        });
        vi.stubGlobal("fetch", post);
        return post;
    }

    it.each([
        ["a task", writeTask, refusal],
        ["a queued form", queueForm, refusal],
        ["a queued form", queueForm, () => new Response("", { status: 503 })],
        ["a queued form", queueForm, () => new Response("{}", { status: 409 })],
        ["a task", () => window.offlineEdit.markWorkItemModified(PK_TASK, { title: VALUE }, { expectedUpdatedAt: "t" }),
            () => new Response("{}", { status: 409 })],
    ])("never makes %s readable with the new key", async (_label, write, answer) => {
        await write();
        const post = signsInMeanwhile(answer);

        await sendAll();

        expect(statedFacility(post)).toBe(OLD_FACILITY);
        expect(await store.listDecrypted("events")).toEqual([]);
        expect(await store.listDecrypted("queue")).toEqual([]);
        expect((await openList()).notices).toHaveLength(1);
    });

    it("keeps no line for an entry the server confirmed", async () => {
        await writeTask();
        signsInMeanwhile(saved);

        await sendAll();

        expect(await store.hasUnsyncedData()).toBe(false);
    });
});
