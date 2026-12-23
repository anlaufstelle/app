// Refs #3349: a person answer that was requested before the stored copy was
// invalidated, removed or replaced by a newer server copy must not bring the
// older state back. Pages share one IndexedDB like two tabs of one browser.
import { readFileSync } from "node:fs";
import { webcrypto } from "node:crypto";
import { JSDOM } from "jsdom";
import { IDBFactory, IDBKeyRange } from "fake-indexeddb";
import FDBObjectStore from "fake-indexeddb/lib/FDBObjectStore";
import Dexie from "dexie";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { allowSlowKeyDerivation } from "./_key_derivation_limits.mjs";

allowSlowKeyDerivation();

const scripts = ["url-patterns", "csrf-utils", "crypto", "offline-db", "offline-bundles", "offline-revocations", "offline-store", "offline-client"]
    .map((name) => readFileSync(`src/static/js/${name}.js`, "utf8"));

const PASSPHRASE = "correct horse battery";
const SALT = "c2FsdHNhbHRzYWx0";
const PERSON = "11111111-1111-4111-8111-111111111111";
const EVENT = "22222222-2222-4222-8222-222222222222";
const TASK = "33333333-3333-4333-8333-333333333333";
const LOCAL_TASK = "44444444-4444-4444-8444-444444444444";
const HOUR = 3600_000;

let pages;

async function page() {
    const dom = new JSDOM('<body data-offline-key-max-age="43200"></body>', {
        url: "https://example.test/", runScripts: "outside-only",
    });
    pages.push(dom);
    const w = dom.window;
    // Keep boot work out of the controlled request sequence.
    w.document.addEventListener("DOMContentLoaded", (event) => event.stopImmediatePropagation(), true);
    Object.defineProperty(w.document, "readyState", { value: "loading", configurable: true });
    Object.defineProperty(w, "crypto", { value: webcrypto });
    Object.assign(w, { Dexie, TextEncoder, TextDecoder, Headers, structuredClone, indexedDB: Dexie.dependencies.indexedDB, IDBKeyRange });
    w.fetch = vi.fn(async (url) => { throw new Error(`unplanned request ${url}`); });
    for (const script of scripts) w.eval(script);
    await w.crypto_session.ready();
    if (!w.crypto_session.hasSessionKey()) await w.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    return w;
}

// Two tabs share the database; "same tab" runs both requests in one page.
async function tabs(mode) {
    const first = await page();
    return [first, mode === "two tabs" ? await page() : first];
}

function deferred() {
    let resolve;
    const promise = new Promise((done) => { resolve = done; });
    return { promise, resolve };
}

function reply(status, body = null, etag = null, headers = {}) {
    const all = { ...headers, etag };
    return {
        status,
        ok: status >= 200 && status < 300,
        redirected: false,
        url: "",
        headers: { get: (name) => all[name.toLowerCase()] ?? null },
        json: async () => body,
    };
}

// A server copy of the person. `at` is the server time the copy was made.
function bundle(w, { at, title, status = "open", expiresAt = null, eventNote = "server" }) {
    const generated = new Date(at);
    return {
        schema_version: w.offlineStore.BUNDLE_SCHEMA_VERSION,
        generated_at: generated.toISOString(),
        ttl: 172800,
        expires_at: expiresAt || new Date(generated.getTime() + 48 * HOUR).toISOString(),
        client: { pk: PERSON, pseudonym: "Falke", is_active: true, last_contact: null },
        cases: [],
        events: [{
            pk: EVENT,
            occurred_at: "2026-12-01T09:00:00+00:00",
            created_at: "2026-12-01T09:00:00+00:00",
            updated_at: "2026-12-01T09:00:00+00:00",
            data_fields: { note: eventNote },
        }],
        workitems: [{
            pk: TASK,
            title: title,
            status: status,
            priority: "normal",
            item_type: "task",
            assigned_to_pk: "",
            updated_at: generated.toISOString(),
        }],
        document_types: [],
        assignable_users: [],
    };
}

// Start a request whose answer the test releases later.
async function startLate(w, starter) {
    const answer = deferred();
    w.fetch.mockImplementationOnce(() => answer.promise);
    const calls = w.fetch.mock.calls.length;
    const run = (starter === "take"
        ? w.offlineClient.takeClientOffline(PERSON)
        : w.offlineStore.revalidateCachedClient(PERSON)
    ).catch((error) => error);
    await vi.waitFor(() => expect(w.fetch.mock.calls.length).toBe(calls + 1));
    return { answer, run };
}

async function stored(w) {
    return {
        client: await w.offlineStore.db.clients.get(PERSON),
        events: await w.offlineStore.db.events.where("clientPk").equals(PERSON).toArray(),
    };
}

async function expectPersonGone(w) {
    const { client, events } = await stored(w);
    expect(client).toBeUndefined();
    expect(events.filter((row) => row.localStatus === "clean")).toEqual([]);
    expect(await w.offlineStore.getOfflineClient(PERSON)).toBeNull();
}

// A request started after the invalidation is authorized anew and may store the person.
async function expectFreshTakeStores(w) {
    w.fetch.mockResolvedValueOnce(reply(200, bundle(w, { at: Date.now(), title: "Fresh" }), '"fresh"'));
    await w.offlineClient.takeClientOffline(PERSON);
    const person = await w.offlineStore.getOfflineClient(PERSON);
    expect(person.workitems.map((task) => task.title)).toEqual(["Fresh"]);
}

async function storeLocalChanges(w) {
    await w.offlineStore.saveOfflineEdit({
        pk: EVENT, clientPk: PERSON, localStatus: "modified",
        data: { formData: { note: "local" }, expectedUpdatedAt: "2026-12-01T09:00:00+00:00" },
    });
    await w.offlineStore.saveOfflineEdit({
        pk: LOCAL_TASK, clientPk: PERSON, localStatus: "new",
        data: { kind: "workitem", formData: { title: "Local task", item_type: "task", priority: "normal" } },
    });
}

function openRecordView(w) {
    let create;
    w.Alpine = { data: (_name, factory) => { create = factory; } };
    for (const name of ["offline-form-fields", "offline-client-view"]) {
        w.eval(readFileSync(`src/static/js/${name}.js`, "utf8"));
    }
    w.document.dispatchEvent(new w.Event("alpine:init"));
    return Object.assign(create(), { _pk: PERSON });
}

beforeEach(() => {
    Dexie.dependencies.indexedDB = new IDBFactory();
    Dexie.dependencies.IDBKeyRange = IDBKeyRange;
    pages = [];
});

afterEach(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20));
    for (const dom of pages) { dom.window.offlineStore.db.close(); dom.window.close(); }
    vi.restoreAllMocks();
});

describe("late answer after the person was invalidated", () => {
    it.each([
        [401, "take", "two tabs"],
        [404, "take", "two tabs"],
        [410, "take", "two tabs"],
        [404, "take", "same tab"],
        [404, "revalidate", "same tab"],
        [404, "revalidate", "two tabs"],
    ])("an answer requested before HTTP %s (%s, %s) does not restore the person", async (status, starter, mode) => {
        const [a, b] = await tabs(mode);
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, starter);

        b.fetch.mockResolvedValueOnce(reply(status));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        await expectPersonGone(b);

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
        await expectFreshTakeStores(b);
    });

    it("an answer requested before the revocation list removed the person does not restore it (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");

        b.fetch.mockResolvedValueOnce(reply(200, {
            revocations: [PERSON], server_time: new Date().toISOString(), retention_seconds: 345600,
        }));
        expect((await b.offlineStore.applyClientRevocations()).purgedClients).toBe(1);

        // The answer was built before the person was anonymized.
        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Before anonymization" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
    });

    it.each(["same tab", "two tabs"])("an answer requested before the expiry cleanup does not restore the person after a 304 (%s)", async (mode) => {
        const [a, b] = await tabs(mode);
        const start = Date.now();
        // The stored copy expires soon; the 304 confirms it without extending it.
        await a.offlineStore.saveClientBundle(
            bundle(a, { at: start - 48 * HOUR, title: "Stored", expiresAt: new Date(start + 300).toISOString() }),
            '"stored"',
        );
        const late = await startLate(a, "take");

        b.fetch.mockResolvedValueOnce(reply(304, null, '"stored"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");
        await new Promise((resolve) => setTimeout(resolve, 400));
        await b.offlineStore.purgeExpired();
        await expectPersonGone(b);

        // Made before the cleanup, valid for another 48 hours.
        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
        await expectFreshTakeStores(b);
    });

    // Before the answer arrives, the key check of every encryption already
    // refuses the write (guard). Between encryption and the write transaction
    // only the store itself can tell that the copy was wiped.
    it.each(["before the answer arrives", "between encryption and write"])("an answer requested before logout in another tab does not store the person (wipe %s)", async (moment) => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");

        // The same wipe the logout form runs before it posts.
        const logout = async () => {
            await b.crypto_session.wipeOfflineState();
            expect(await b.offlineStore.db.clients.count()).toBe(0);
        };
        if (moment === "before the answer arrives") {
            await logout();
        } else {
            const db = a.offlineStore.db;
            const transaction = db.transaction.bind(db);
            vi.spyOn(db, "transaction").mockImplementationOnce(async (...args) => {
                await logout();
                return transaction(...args);
            });
        }

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        expect(await a.offlineStore.db.clients.count()).toBe(0);
        expect(await a.offlineStore.db.events.count()).toBe(0);
    });

    it("an answer requested before the person was removed from the device does not add it again (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "revalidate");

        await b.offlineClient.removeClientFromOffline(PERSON);
        await expectPersonGone(b);

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
    });

    it("a late 304 restores nothing after a purge and keeps a newer copy (guard)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');

        let late = await startLate(a, "revalidate");
        b.fetch.mockResolvedValueOnce(reply(404));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        late.answer.resolve(reply(304, null, '"stored"'));
        await late.run;
        await expectPersonGone(a);

        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        late = await startLate(a, "revalidate");
        b.fetch.mockResolvedValueOnce(reply(200, bundle(b, { at: start, title: "Newer", status: "in_progress" }), '"newer"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");
        late.answer.resolve(reply(304, null, '"stored"'));
        await late.run;
        expect((await a.offlineStore.getOfflineClient(PERSON)).workitems.map((task) => task.title)).toEqual(["Newer"]);
        expect((await a.offlineStore.db.clients.get(PERSON)).etag).toBe('"newer"');
    });
});

describe("two valid answers", () => {
    it.each(["same tab", "two tabs"])("an older 200 that arrives last does not replace the newer server copy (%s)", async (mode) => {
        const [a, b] = await tabs(mode);
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "revalidate");

        b.fetch.mockResolvedValueOnce(reply(200, bundle(b, { at: start - 1000, title: "Newer", status: "in_progress" }), '"newer"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");

        late.answer.resolve(reply(200, bundle(a, { at: start - 5000, title: "Older", status: "open" }), '"older"'));
        await late.run;

        const person = await a.offlineStore.getOfflineClient(PERSON);
        expect(person.workitems.map((task) => [task.title, task.status])).toEqual([["Newer", "in_progress"]]);
        expect((await a.offlineStore.db.clients.get(PERSON)).etag).toBe('"newer"');
    });

    it("an older 200 that arrives after a 304 confirmed the newer copy does not replace it (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");

        b.fetch.mockResolvedValueOnce(reply(200, bundle(b, { at: start - 1000, title: "Newer", status: "in_progress" }), '"newer"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");
        b.fetch.mockResolvedValueOnce(reply(304, null, '"newer"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");

        late.answer.resolve(reply(200, bundle(a, { at: start - 5000, title: "Older", status: "open" }), '"older"'));
        await late.run;

        const person = await a.offlineStore.getOfflineClient(PERSON);
        expect(person.workitems.map((task) => [task.title, task.status])).toEqual([["Newer", "in_progress"]]);
        expect((await a.offlineStore.db.clients.get(PERSON)).etag).toBe('"newer"');
    });

    it("the newer copy wins when the answers arrive in order (guard)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "revalidate");
        late.answer.resolve(reply(200, bundle(a, { at: start - 5000, title: "Older" }), '"older"'));
        expect(await late.run).toBe("refreshed");

        b.fetch.mockResolvedValueOnce(reply(200, bundle(b, { at: start - 1000, title: "Newer", status: "in_progress" }), '"newer"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");

        const person = await a.offlineStore.getOfflineClient(PERSON);
        expect(person.workitems.map((task) => [task.title, task.status])).toEqual([["Newer", "in_progress"]]);
    });
});

describe("unsent local changes of the person", () => {
    it("survive the expiry cleanup and a late answer, which does not restore the person (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(
            bundle(a, { at: start - 48 * HOUR, title: "Stored", expiresAt: new Date(start + 300).toISOString() }),
            '"stored"',
        );
        await storeLocalChanges(a);
        const late = await startLate(a, "take");

        await new Promise((resolve) => setTimeout(resolve, 400));
        await b.offlineStore.purgeExpired();

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        expect(await a.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        const kept = await a.offlineStore.db.events.where("clientPk").equals(PERSON).toArray();
        expect(kept.map((row) => [row.pk, row.localStatus]).sort()).toEqual([[EVENT, "modified"], [LOCAL_TASK, "new"]]);
        expect((await a.offlineStore.getOfflineEvent(EVENT)).data.formData).toEqual({ note: "local" });
    });

    it("are removed with the person on HTTP 404 and a late answer brings back neither (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        await storeLocalChanges(a);
        const late = await startLate(a, "take");

        b.fetch.mockResolvedValueOnce(reply(404));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        expect(await b.offlineStore.db.events.count()).toBe(0);

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late", eventNote: "server copy" }), '"late"'));
        await late.run;

        expect(await a.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        expect(await a.offlineStore.db.events.count()).toBe(0);
    });

    it("stay unsent while the newer server copy is kept against a late older answer (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        await storeLocalChanges(a);
        const late = await startLate(a, "revalidate");

        b.fetch.mockResolvedValueOnce(reply(200, bundle(b, { at: start - 1000, title: "Newer", status: "in_progress" }), '"newer"'));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");

        late.answer.resolve(reply(200, bundle(a, { at: start - 5000, title: "Older", status: "open" }), '"older"'));
        await late.run;

        const person = await a.offlineStore.getOfflineClient(PERSON);
        expect(person.workitems.map((task) => [task.title, task.status, task.localStatus])).toEqual([
            ["Local task", "open", "new"],
            ["Newer", "in_progress", "clean"],
        ]);
        expect((await a.offlineStore.getOfflineEvent(EVENT)).localStatus).toBe("modified");
        expect((await a.offlineStore.getOfflineEvent(EVENT)).data.formData).toEqual({ note: "local" });
    });
});

describe("request markers", () => {
    const markers = async (w) => (await w.offlineStore.db.meta.toArray())
        .filter((row) => String(row.key).startsWith("clientRequest:"));

    it("a take whose answer was discarded asks once more and stores the new answer (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");

        b.fetch.mockResolvedValueOnce(reply(404));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");

        a.fetch.mockResolvedValueOnce(reply(200, bundle(a, { at: Date.now(), title: "Asked again" }), '"again"'));
        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        const taken = await late.run;

        expect(taken.client.pk).toBe(PERSON);
        expect(a.fetch).toHaveBeenCalledTimes(2);
        expect((await a.offlineStore.getOfflineClient(PERSON)).workitems.map((task) => task.title)).toEqual(["Asked again"]);
        expect(await markers(a)).toEqual([]);
    });

    it("a take discarded twice gives the usual failure and stores nothing (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const first = deferred();
        const second = deferred();
        a.fetch.mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise);
        const run = a.offlineClient.takeClientOffline(PERSON).catch((error) => error);
        await vi.waitFor(() => expect(a.fetch).toHaveBeenCalledTimes(1));

        b.fetch.mockResolvedValueOnce(reply(404));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        first.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await vi.waitFor(() => expect(a.fetch).toHaveBeenCalledTimes(2));

        b.fetch.mockResolvedValueOnce(reply(404));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        second.resolve(reply(200, bundle(a, { at: start, title: "Late again" }), '"late"'));

        expect((await run).name).toBe("BundleDiscardedError");
        await expectPersonGone(a);
        expect(await markers(a)).toEqual([]);
    });

    it("a discarded revalidation answer is reported and not counted as refreshed (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const answer = deferred();
        a.fetch.mockImplementationOnce(() => answer.promise);
        const batch = a.offlineStore.revalidateCachedClients();
        await vi.waitFor(() => expect(a.fetch).toHaveBeenCalledTimes(1));

        await b.offlineClient.removeClientFromOffline(PERSON);
        answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));

        expect(await batch).toEqual({ purged: 0, refreshed: 0, total: 1, ratelimited: false, archived: false });
        const single = await startLate(a, "revalidate");
        await b.offlineClient.removeClientFromOffline(PERSON);
        single.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        expect(await single.run).toBe("discarded");
        await expectPersonGone(a);
    });

    it("an answer for another person is not stored under the request's marker", async () => {
        const [a] = await tabs("same tab");
        const request = await a.offlineStore.beginClientRequest(PERSON);
        const other = bundle(a, { at: Date.now(), title: "Other" });
        other.client = { ...other.client, pk: "55555555-5555-4555-8555-555555555555" };

        expect((await a.offlineStore.saveClientBundle(other, '"other"', request)).stored).toBe(false);
        expect(await a.offlineStore.db.clients.count()).toBe(0);
    });

    it("no marker stays behind after 200, 304, 404 or a network error", async () => {
        const [a] = await tabs("same tab");
        const start = Date.now();
        a.fetch.mockResolvedValueOnce(reply(200, bundle(a, { at: start - HOUR, title: "Taken" }), '"taken"'));
        await a.offlineClient.takeClientOffline(PERSON);
        a.fetch.mockResolvedValueOnce(reply(304, null, '"taken"'));
        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");
        a.fetch.mockRejectedValueOnce(new TypeError("offline"));
        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("error");
        a.fetch.mockResolvedValueOnce(reply(200, bundle(a, { at: start, title: "Refreshed" }), '"refreshed"'));
        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");
        a.fetch.mockResolvedValueOnce(reply(404));
        expect((await a.offlineClient.takeClientOffline(PERSON).catch((error) => error)).status).toBe(404);
        a.fetch.mockResolvedValueOnce(reply(404));
        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");

        expect(await markers(a)).toEqual([]);
    });

    it("the cleanup removes markers older than an hour and keeps newer ones and other control rows", async () => {
        const [a] = await tabs("same tab");
        const now = Date.now();
        await a.offlineStore.db.meta.bulkPut([
            { key: `clientRequest:${PERSON}:old`, value: { startedAt: now - HOUR - 1 } },
            { key: `clientRequest:${PERSON}:hour`, value: { startedAt: now - HOUR + 1 } },
            { key: "clientRequest:66666666-6666-4666-8666-666666666666:broken" },
            { key: "revocationReplayState", value: { pending: false, attempt: 1 } },
        ]);

        await a.offlineStore.purgeExpired(now);

        expect((await a.offlineStore.db.meta.toArray()).map((row) => row.key).sort()).toEqual([
            `clientRequest:${PERSON}:hour`,
            "revocationReplayState",
        ]);
    });

    it("the expiry cleanup keeps a copy stored again after it was read (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(
            bundle(a, { at: start - 48 * HOUR, title: "Stored", expiresAt: new Date(start - 1000).toISOString() }),
            '"stored"',
        );
        const remove = b.offlineStore.removeOfflineClient;
        vi.spyOn(b.offlineStore, "removeOfflineClient").mockImplementationOnce(async (...args) => {
            await a.offlineStore.saveClientBundle(bundle(a, { at: start, title: "Renewed" }), '"renewed"');
            return remove(...args);
        });

        await b.offlineStore.purgeExpired();

        expect((await b.offlineStore.getOfflineClient(PERSON)).workitems.map((task) => task.title)).toEqual(["Renewed"]);
    });

    it("a discarded late answer deletes no unsent change kept by the removal (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        await storeLocalChanges(a);
        const late = await startLate(a, "revalidate");

        await b.offlineClient.removeClientFromOffline(PERSON);
        const kept = await b.offlineStore.db.events.toArray();
        expect(kept.map((row) => [row.pk, row.localStatus]).sort()).toEqual([[EVENT, "modified"], [LOCAL_TASK, "new"]]);

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        expect(await late.run).toBe("discarded");

        expect(await a.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        expect(await a.offlineStore.db.events.toArray()).toEqual(kept);
    });
});

describe("further invalidations", () => {
    it("an answer requested before the copy expired on reading does not restore the person (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(
            bundle(a, { at: start - 48 * HOUR, title: "Stored", expiresAt: new Date(start + 300).toISOString() }),
            '"stored"',
        );
        const late = await startLate(a, "take");

        await new Promise((resolve) => setTimeout(resolve, 400));
        expect(await b.offlineStore.getOfflineClient(PERSON, true)).toEqual({ unavailableReason: "expired" });

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
        await expectFreshTakeStores(b);
    });

    // Refs #3358: an old layout alone keeps a running request valid, an expiry does not.
    it("an answer requested before a copy of an old version expired does not restore the person (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        const old = bundle(a, { at: start - 49 * HOUR, title: "Stored" });
        await a.offlineStore.saveClientBundle({ ...old, schema_version: old.schema_version - 1 }, '"stored"');
        const late = await startLate(a, "take");

        expect(await b.offlineStore.getOfflineClient(PERSON)).toBeNull();
        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
        await expectFreshTakeStores(b);
    });

    it("an answer requested before a new key made the copy unreadable is not stored (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");

        // A role change derives a new key; the stored copy cannot be read any more.
        await b.crypto_session.clearSessionKey();
        await b.crypto_session.deriveSessionKey("another passphrase", SALT);
        expect(await b.offlineStore.getOfflineClient(PERSON)).toBeNull();
        expect(await b.offlineStore.db.clients.get(PERSON)).toBeUndefined();

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        expect(await a.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        expect(await a.offlineStore.db.events.count()).toBe(0);
    });

    // The idle wipe runs the same wipeOfflineState as the logout above.
    it.each(["facility archived", "password change"])("an answer requested before the wipe on %s in another tab does not store the person (wipe between encryption and write)", async (reason) => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");

        const wipe = async () => {
            if (reason === "facility archived") {
                b.fetch.mockResolvedValueOnce(reply(403, null, null, { "x-facility-archived": "1" }));
                expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("archived");
            } else {
                // What the password change form runs before it posts.
                await Promise.all([b.crypto_session.clearSessionKey(), b.offlineStore.purgeAll()]);
            }
            expect(await b.offlineStore.db.clients.count()).toBe(0);
        };
        const db = a.offlineStore.db;
        const transaction = db.transaction.bind(db);
        vi.spyOn(db, "transaction").mockImplementationOnce(async (...args) => {
            await wipe();
            return transaction(...args);
        });

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        expect(await a.offlineStore.db.clients.count()).toBe(0);
        expect(await a.offlineStore.db.events.count()).toBe(0);
    });
});

describe("server time of a copy", () => {
    const at = (w, generatedAt, title) => ({ ...bundle(w, { at: Date.now(), title }), generated_at: generatedAt });
    const title = async (w) => (await w.offlineStore.getOfflineClient(PERSON)).workitems[0].title;

    it.each([
        ["one microsecond older", "2026-12-21T10:00:00.000002+00:00", "2026-12-21T10:00:00.000001+00:00", "First"],
        ["one microsecond newer", "2026-12-21T10:00:00.000001+00:00", "2026-12-21T10:00:00.000002+00:00", "Second"],
        ["the same time", "2026-12-21T10:00:00.000001+00:00", "2026-12-21T10:00:00.000001+00:00", "Second"],
        ["older in another offset", "2026-12-21T11:00:00.5+01:00", "2026-12-21T10:00:00.4Z", "First"],
        ["newer in another offset", "2026-12-21T10:00:00Z", "2026-12-21T09:00:00.000001-01:00", "Second"],
        ["unreadable", "2026-12-21T10:00:00.000002+00:00", "21.12.2026 10:00", "Second"],
    ])("an answer %s than the stored copy decides by the server time", async (_case, first, second, kept) => {
        const [a] = await tabs("same tab");
        await a.offlineStore.saveClientBundle(at(a, first, "First"), '"first"');

        const result = await a.offlineStore.saveClientBundle(at(a, second, "Second"), '"second"');

        expect(result.stored).toBe(kept === "Second");
        expect(await title(a)).toBe(kept);
        expect((await a.offlineStore.db.clients.get(PERSON)).etag).toBe(kept === "First" ? '"first"' : '"second"');
    });

    it("a copy stored before the server time was kept is replaced by any answer", async () => {
        const [a] = await tabs("same tab");
        await a.offlineStore.saveClientBundle(at(a, "2026-12-21T10:00:00.000002+00:00", "First"), '"first"');
        await a.offlineStore.db.clients.update(PERSON, { generatedAt: undefined });

        await a.offlineStore.saveClientBundle(at(a, "2026-12-21T09:00:00+00:00", "Second"), '"second"');

        expect(await title(a)).toBe("Second");
        expect((await a.offlineStore.db.clients.get(PERSON)).generatedAt).toBe("2026-12-21T09:00:00+00:00");
    });
});

describe("copies changed during a run", () => {
    const SECOND = "77777777-7777-4777-8777-777777777777";
    const second = (w, title) => {
        const copy = bundle(w, { at: Date.now() - HOUR, title });
        return { ...copy, client: { ...copy.client, pk: SECOND } };
    };

    it("the revalidation run skips a person removed while an earlier person was fetched (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        await a.offlineStore.saveClientBundle(bundle(a, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
        await a.offlineStore.saveClientBundle(second(a, "Second"), '"second"');
        const answer = deferred();
        a.fetch.mockImplementationOnce(() => answer.promise)
            .mockResolvedValueOnce(reply(200, second(a, "Second again"), '"again"'));
        const run = a.offlineStore.revalidateCachedClients();
        await vi.waitFor(() => expect(a.fetch).toHaveBeenCalledTimes(1));

        const later = String(a.fetch.mock.calls[0][0]).includes(PERSON) ? SECOND : PERSON;
        await b.offlineClient.removeClientFromOffline(later);
        answer.resolve(reply(304, null, '"stored"'));

        expect(await run).toEqual({ purged: 0, refreshed: 0, total: 2, ratelimited: false, archived: false });
        expect(a.fetch).toHaveBeenCalledTimes(1);
        expect(await a.offlineStore.db.clients.get(later)).toBeUndefined();
    });

    it("an expired copy read in one tab does not remove a copy stored again meanwhile (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(
            bundle(a, { at: start - 48 * HOUR, title: "Stored", expiresAt: new Date(start - 1000).toISOString() }),
            '"stored"',
        );
        const clients = b.offlineStore.db.clients;
        const get = clients.get.bind(clients);
        vi.spyOn(clients, "get").mockImplementationOnce(async (...args) => {
            const row = await get(...args);
            await a.offlineStore.saveClientBundle(bundle(a, { at: start, title: "Renewed" }), '"renewed"');
            return row;
        });

        expect(await b.offlineStore.getOfflineClient(PERSON, true)).toEqual({ unavailableReason: "expired" });

        expect((await b.offlineStore.getOfflineClient(PERSON)).workitems.map((task) => task.title)).toEqual(["Renewed"]);
    });
});

// Refs #3358: HTTP 404 and 410 on a take remove the stored copy, unless changes
// for the person still wait on the device.
describe("a refused take", () => {
    const OTHER = "77777777-7777-4777-8777-777777777777";
    const forOther = (w) => {
        const copy = bundle(w, { at: Date.now() - HOUR, title: "Other" });
        return { ...copy, client: { ...copy.client, pk: OTHER }, events: [], workitems: [] };
    };
    const storePerson = (w) =>
        w.offlineStore.saveClientBundle(bundle(w, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
    const tables = (w) => Promise.all(
        ["clients", "cases", "events", "queue"].map((name) => w.offlineStore.db[name].toArray()));
    const enqueue = (w, url, body) => w.offlineStore.putEncrypted("queue", {
        url, createdAt: Date.now(), attempts: 0, retryAfter: 0, data: { method: "POST", body, headers: {} },
    });
    async function refuse(w, status = 404, headers = {}) {
        w.fetch.mockResolvedValueOnce(reply(status, null, null, headers));
        const failure = await w.offlineClient.takeClientOffline(PERSON).catch((error) => error);
        expect(failure).toMatchObject({ name: "BundleFetchError", status });
    }

    it.each([404, 410])("HTTP %s removes the copy at once and reports the new count", async (status) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await a.offlineStore.saveClientBundle(forOther(a), '"other"');
        const counts = [];
        a.addEventListener("offline-clients-count", (event) => counts.push(event.detail.count));

        await refuse(a, status);

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
        expect(await a.offlineStore.isClientOffline(OTHER)).toBe(true);
        expect(counts).toEqual([1]);
    });

    it.each([401, 403, 429, 500])("HTTP %s keeps the copy", async (status) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        const before = await tables(a);

        await refuse(a, status);

        expect(await tables(a)).toEqual(before);
    });

    it("HTTP 404 of a switched off module says nothing about the person", async () => {
        const [a, b] = await tabs("two tabs");
        await storePerson(a);
        const before = await tables(a);
        const running = await b.offlineStore.beginClientRequest(PERSON);

        await refuse(a, 404, { "x-offline-module-disabled": "clients" });

        expect(await tables(a)).toEqual(before);
        expect(await b.offlineStore.db.meta.get(running)).toBeDefined();
    });

    it.each([404, 410])("HTTP %s changes nothing while local changes wait", async (status) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await storeLocalChanges(a);
        const before = await tables(a);

        await refuse(a, status);

        expect(await tables(a)).toEqual(before);
    });

    it.each(["conflict", "dead"])("a local change in state %s counts as waiting", async (localStatus) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await a.offlineStore.saveOfflineEdit({
            pk: EVENT, clientPk: PERSON, localStatus, data: { formData: { note: "local" } },
        });

        await refuse(a);

        expect(await a.offlineStore.isClientOffline(PERSON)).toBe(true);
    });

    it.each([
        ["a new contact of the person", "/events/new/", `client=${PERSON}`],
        ["an edited contact of the person", `/events/${EVENT}/edit/`, "note=local"],
        ["the status of a task of the person", `/partials/workitems/${TASK}/status/`, "status=done"],
    ])("a waiting request keeps the copy: %s", async (_case, url, body) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await enqueue(a, url, body);
        const before = await tables(a);

        await refuse(a);

        expect(await tables(a)).toEqual(before);
    });

    it("a waiting request of another person does not keep the copy", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await enqueue(a, "/events/new/", `client=${OTHER}`);

        await refuse(a);

        expect((await stored(a)).client).toBeUndefined();
        expect(await a.offlineStore.db.queue.count()).toBe(1);
    });

    it.each(["edit", "request"])("a change saved in another tab right before the removal is seen (%s)", async (kind) => {
        const [a, b] = await tabs("two tabs");
        await storePerson(a);
        const db = a.offlineStore.db;
        const transaction = db.transaction.bind(db);
        const seen = [];
        vi.spyOn(db, "transaction").mockImplementation(async (...args) => {
            // Only the removal opens the events table for writing here.
            const names = args.slice(1, -1).flat().map((table) => table.name);
            if (names.includes("events") && !seen.length) {
                seen.push(true);
                if (kind === "edit") await storeLocalChanges(b);
                else await enqueue(b, "/events/new/", `client=${PERSON}`);
            }
            return transaction(...args);
        });

        await refuse(a);

        expect(seen).toEqual([true]);
        expect(await b.offlineStore.isClientOffline(PERSON)).toBe(true);
        expect(await b.offlineStore.db[kind === "edit" ? "events" : "queue"].count()).toBe(kind === "edit" ? 2 : 1);
    });

    it.each([
        [404, "without", null],
        [410, "without", null],
        [404, "with", ["Stored"]],
        [410, "with", ["Stored"]],
    ])("after HTTP %s a take started before in another tab stores nothing (%s local changes)", async (status, changes, kept) => {
        const [a, b] = await tabs("two tabs");
        await storePerson(a);
        if (changes === "with") await storeLocalChanges(a);
        const late = await startLate(a, "take");

        await refuse(b, status);
        // The discarded take asks once more and is refused as well.
        a.fetch.mockResolvedValueOnce(reply(status));
        late.answer.resolve(reply(200, bundle(a, { at: Date.now(), title: "Late" }), '"late"'));

        expect(await late.run).toMatchObject({ name: "BundleFetchError", status });
        const person = await b.offlineStore.getOfflineClient(PERSON);
        expect(person && person.workitems.filter((task) => task.localStatus === "clean").map((task) => task.title)).toEqual(kept);
        expect(await b.offlineStore.db.events.where("localStatus").notEqual("clean").count()).toBe(kept ? 2 : 0);
    });

    it("a running take of another person stays valid", async () => {
        const [a, b] = await tabs("two tabs");
        const other = await a.offlineStore.beginClientRequest(OTHER);

        await refuse(b);

        expect((await a.offlineStore.saveClientBundle(forOther(a), '"other"', other)).stored).toBe(true);
    });
});

// Refs #3358: which running requests an invalidation leaves valid (guards).
describe("requests that stay valid", () => {
    const OTHER = "77777777-7777-4777-8777-777777777777";

    it("a copy of an old version removed on reading keeps a running take valid (two tabs)", async () => {
        const [a, b] = await tabs("two tabs");
        const start = Date.now();
        const old = bundle(a, { at: start - HOUR, title: "Stored" });
        await a.offlineStore.saveClientBundle({ ...old, schema_version: old.schema_version - 1 }, '"stored"');
        const late = await startLate(a, "take");

        expect(await b.offlineStore.getOfflineClient(PERSON)).toBeNull();
        expect(await b.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        expect(a.fetch).toHaveBeenCalledTimes(1);
        const person = await b.offlineStore.getOfflineClient(PERSON);
        expect(person.workitems.map((task) => task.title)).toEqual(["Late"]);
    });

    it.each([
        ["HTTP 404", async (w) => {
            w.fetch.mockResolvedValueOnce(reply(404));
            await w.offlineStore.revalidateCachedClient(PERSON);
        }],
        ["the revocation list", async (w) => {
            w.fetch.mockResolvedValueOnce(reply(200, {
                revocations: [PERSON], server_time: new Date().toISOString(), retention_seconds: 345600,
            }));
            await w.offlineStore.applyClientRevocations();
        }],
        ["removal by the user", (w) => w.offlineClient.removeClientFromOffline(PERSON)],
        ["the expiry cleanup", (w) => w.offlineStore.purgeExpired(Date.now() + 47.5 * HOUR)],
    ])("%s invalidates only requests for the person concerned", async (reason, invalidate) => {
        const [a, b] = await tabs("two tabs");
        await a.offlineStore.saveClientBundle(bundle(a, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
        const own = await a.offlineStore.beginClientRequest(PERSON);
        const other = await a.offlineStore.beginClientRequest(OTHER);
        if (reason === "the expiry cleanup") {
            // The cleanup runs with a later clock; keep both markers younger than an hour.
            for (const key of [own, other]) {
                await a.offlineStore.db.meta.update(key, { value: { startedAt: Date.now() + 47.5 * HOUR } });
            }
        }

        await invalidate(b);

        expect(await a.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        const left = (await a.offlineStore.db.meta.toArray()).map((row) => row.key);
        expect(left).not.toContain(own);
        expect(left).toContain(other);
    });

    it("a late answer after the module was switched off shows no person", async () => {
        const [a] = await tabs("same tab");
        const start = Date.now();
        await a.offlineStore.saveClientBundle(bundle(a, { at: start - HOUR, title: "Stored" }), '"stored"');
        const late = await startLate(a, "take");
        a.fetch.mockResolvedValueOnce(reply(404, null, null, { "x-offline-module-disabled": "clients" }));
        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("module-disabled");

        late.answer.resolve(reply(200, bundle(a, { at: start, title: "Late" }), '"late"'));
        await late.run;

        expect(await a.offlineStore.getOfflineClient(PERSON, true)).toEqual({ unavailableReason: "module_disabled" });
        expect(await a.offlineStore.isClientOffline(PERSON)).toBe(false);
        expect(await a.offlineStore.countOfflineClients()).toBe(0);
    });

    // An answer written between the two steps would otherwise survive the wipe.
    it("the wipe empties the request markers before the persons", async () => {
        const [a] = await tabs("same tab");
        await a.offlineStore.saveClientBundle(bundle(a, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
        await a.offlineStore.beginClientRequest(PERSON);
        const cleared = [];
        // Dexie empties tables with a delete hook, like the persons, row by row.
        for (const method of ["clear", "delete"]) {
            const original = FDBObjectStore.prototype[method];
            vi.spyOn(FDBObjectStore.prototype, method).mockImplementation(function (...args) {
                cleared.push(this.name);
                return original.apply(this, args);
            });
        }

        await a.offlineStore.purgeAll();

        expect(cleared).toEqual(expect.arrayContaining(["meta", "clients"]));
        expect(cleared.indexOf("meta")).toBeLessThan(cleared.indexOf("clients"));
        expect(await a.offlineStore.db.meta.count()).toBe(0);
        expect(await a.offlineStore.db.clients.count()).toBe(0);
    });
});

// Refs #3358: an open offline record compares its person with the server after
// every synchronization.
describe("an open offline record", () => {
    it("does not store a person again that another tab removed", async () => {
        const [a, b] = await tabs("two tabs");
        await a.offlineStore.saveClientBundle(bundle(a, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
        const view = openRecordView(a);
        a.fetch.mockImplementation(async () => reply(200, bundle(a, { at: Date.now(), title: "Again" }), '"again"'));

        await b.offlineClient.removeClientFromOffline(PERSON);
        await view._reconcile();

        await expectPersonGone(a);
        expect(a.fetch).not.toHaveBeenCalled();
    });

    it("still refreshes a stored person (guard)", async () => {
        const [a] = await tabs("same tab");
        await a.offlineStore.saveClientBundle(bundle(a, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
        const view = openRecordView(a);
        a.fetch.mockResolvedValueOnce(reply(200, bundle(a, { at: Date.now(), title: "Refreshed" }), '"refreshed"'));

        await view._reconcile();

        const person = await a.offlineStore.getOfflineClient(PERSON);
        expect(person.workitems.map((task) => task.title)).toEqual(["Refreshed"]);
    });
});

// Every write aborts its transaction with QuotaExceededError, deletes still pass.
describe("a device without free storage", () => {
    const SECOND = "77777777-7777-4777-8777-777777777777";
    const FULL = "QuotaExceededError";

    // Without write access to its own database the session key is not usable
    // at all. Paths that need the key therefore fill only the offline database.
    function fillStorage(database = null) {
        const spies = ["put", "add"].map((method) => {
            const write = FDBObjectStore.prototype[method];
            return vi.spyOn(FDBObjectStore.prototype, method).mockImplementation(function (...args) {
                const request = write.apply(this, args);
                const transaction = this.transaction;
                if (database && transaction.db.name !== database) return request;
                request.addEventListener("success", () => {
                    if (transaction._state !== "finished") transaction._abort(FULL);
                });
                return request;
            });
        });
        return () => spies.forEach((spy) => spy.mockRestore());
    }

    async function storePerson(w) {
        await w.offlineStore.saveClientBundle(bundle(w, { at: Date.now() - HOUR, title: "Stored" }), '"stored"');
    }

    const titles = async (w) => (await w.offlineStore.getOfflineClient(PERSON)).workitems.map((task) => task.title);
    const bundleRequests = (w) => w.fetch.mock.calls.filter(([url]) => !String(url).includes("revocation"));
    const revocations = (list) => reply(200, {
        revocations: list, server_time: new Date().toISOString(), retention_seconds: 345600,
    });

    it.each(["every database", "the offline database"])("an open offline record is removed on HTTP 404 (writes fail in %s)", async (scope) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        const view = openRecordView(a);
        a.fetch.mockImplementation(async () => reply(404));
        const free = fillStorage(scope === "every database" ? null : a.offlineStore.db.name);

        await view._reconcile();
        free();

        expect(bundleRequests(a)).toHaveLength(1);
        await expectPersonGone(a);
    });

    it("going online on a page without the sync module removes the person on HTTP 404", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        a.fetch.mockImplementation(async (url) => String(url).includes("revocation") ? revocations([]) : reply(404));
        const free = fillStorage(a.offlineStore.db.name);

        a.dispatchEvent(new a.Event("online"));
        await vi.waitFor(() => expect(bundleRequests(a)).toHaveLength(1));
        await vi.waitFor(async () => expect(await a.offlineStore.db.clients.count()).toBe(0));
        free();

        await expectPersonGone(a);
    });

    it.each([401, 404, 410])("one revalidation removes the person and unsent changes on HTTP %s", async (status) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await storeLocalChanges(a);
        a.fetch.mockResolvedValueOnce(reply(status));
        const free = fillStorage();

        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        free();

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
    });

    it("one revalidation wipes the device when the facility is archived", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        a.fetch.mockResolvedValueOnce(reply(403, null, null, { "x-facility-archived": "1" }));
        const free = fillStorage();

        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("archived");
        free();

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
        expect(a.crypto_session.hasSessionKey()).toBe(false);
    });

    it("one revalidation hides the stored persons when the module is off", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        a.fetch.mockResolvedValueOnce(reply(404, null, null, { "x-offline-module-disabled": "clients" }));
        fillStorage();

        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("module-disabled");
        expect(await a.offlineStore.isClientOffline(PERSON)).toBe(false);
    });

    it("the revalidation run removes every person on HTTP 404", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        const copy = bundle(a, { at: Date.now() - HOUR, title: "Second" });
        await a.offlineStore.saveClientBundle({ ...copy, client: { ...copy.client, pk: SECOND }, events: [] }, '"second"');
        a.fetch.mockImplementation(async () => reply(404));
        const free = fillStorage();

        expect(await a.offlineStore.revalidateCachedClients())
            .toEqual({ purged: 2, refreshed: 0, total: 2, ratelimited: false, archived: false });
        free();

        expect(await a.offlineStore.db.clients.count()).toBe(0);
    });

    it.each([
        ["a full device", false],
        ["a device with free storage again", true],
    ])("a person answer without a marker is not stored on %s", async (_case, freed) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        const free = fillStorage();
        const late = await startLate(a, "revalidate");
        if (freed) free();

        late.answer.resolve(reply(200, bundle(a, { at: Date.now(), title: "Newer" }), '"newer"'));

        expect(await late.run).toBe("error");
        free();
        expect(await titles(a)).toEqual(["Stored"]);
        expect((await a.offlineStore.db.clients.get(PERSON)).etag).toBe('"stored"');
    });

    it.each(["take", "revalidate"])("a person removed while a request without a marker runs stays removed (%s, two tabs)", async (starter) => {
        const [a, b] = await tabs("two tabs");
        await storePerson(a);
        const free = fillStorage(a.offlineStore.db.name);
        const late = await startLate(a, starter);
        free();

        b.fetch.mockResolvedValueOnce(reply(404));
        expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        late.answer.resolve(reply(200, bundle(a, { at: Date.now(), title: "Late" }), '"late"'));
        await late.run;

        await expectPersonGone(a);
        await expectFreshTakeStores(b);
    });

    it("an unchanged person is confirmed without a write", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        a.fetch.mockResolvedValueOnce(reply(304, null, '"stored"'));
        const free = fillStorage();

        expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");
        free();

        expect(await titles(a)).toEqual(["Stored"]);
    });

    it("a refused take removes the person", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        a.fetch.mockResolvedValueOnce(reply(404));
        const free = fillStorage(a.offlineStore.db.name);

        await a.offlineClient.takeClientOffline(PERSON).catch(() => {});
        free();

        await expectPersonGone(a);
    });

    it("a take still asks the server and reports its refusal", async () => {
        const [a] = await tabs("same tab");
        a.fetch.mockImplementation(async () => reply(429));
        fillStorage(a.offlineStore.db.name);

        const failure = await a.offlineClient.takeClientOffline(PERSON).catch((error) => error);

        expect(failure).toMatchObject({ name: "BundleFetchError", status: 429 });
        expect(a.fetch).toHaveBeenCalledTimes(1);
    });

    it.each([
        ["a full device", false],
        ["a device with free storage again", true],
    ])("a take reports the full storage once and stores nothing on %s", async (_case, freed) => {
        const [a] = await tabs("same tab");
        const free = fillStorage(a.offlineStore.db.name);
        const late = await startLate(a, "take");
        if (freed) free();

        late.answer.resolve(reply(200, bundle(a, { at: Date.now(), title: "Taken" }), '"taken"'));

        expect(await late.run).toMatchObject({ name: FULL, message: "OfflineQuotaExceeded" });
        expect(a.fetch).toHaveBeenCalledTimes(1);
        free();
        await expectPersonGone(a);
    });

    // Guards: these removals need no write and must stay that way.
    it.each([
        ["removal by the user", (w) => w.offlineClient.removeClientFromOffline(PERSON)],
        ["the expiry cleanup", (w) => w.offlineStore.purgeExpired(Date.now() + 49 * HOUR)],
        ["logout", (w) => w.crypto_session.wipeOfflineState()],
        ["the password change", (w) => Promise.all([w.crypto_session.clearSessionKey(), w.offlineStore.purgeAll()])],
    ])("%s deletes the person (guard)", async (_case, remove) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        const free = fillStorage(a.offlineStore.db.name);

        await remove(a);
        free();

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
    });

    it.each(["expired", "unreadable"])("reading an %s copy deletes it (guard)", async (reason) => {
        const [a] = await tabs("same tab");
        await a.offlineStore.saveClientBundle(
            bundle(a, { at: Date.now() - 49 * HOUR, title: "Stored" }),
            '"stored"',
        );
        if (reason === "unreadable") {
            await a.crypto_session.clearSessionKey();
            await a.crypto_session.deriveSessionKey("another passphrase", SALT);
        }
        const free = fillStorage(a.offlineStore.db.name);

        expect(await a.offlineStore.getOfflineClient(PERSON)).toBeNull();
        free();

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
    });

    // Refs #3358: the check cannot store its own state, but still asks.
    it.each(["every database", "the offline database"])("a revocation list deletes the person and unsent changes when the storage was full before (%s)", async (scope) => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        await storeLocalChanges(a);
        const signals = [];
        a.addEventListener("offline-client-revocations-applied", (event) => signals.push(event.detail.purgedClients));
        a.fetch.mockResolvedValueOnce(revocations([PERSON]));
        const free = fillStorage(scope === "every database" ? null : a.offlineStore.db.name);

        const result = await a.offlineStore.applyClientRevocations();
        free();

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
        // The check itself stays open: nothing may be sent on its result.
        expect(result).toMatchObject({ status: "error", purgedClients: 1 });
        expect(await a.offlineStore.isRevocationPending()).toBe(true);
        expect(signals).toEqual([1]);
    });

    it("a revocation check on a full device reports a rate limit as such", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        a.fetch.mockResolvedValueOnce(reply(429));
        const free = fillStorage(a.offlineStore.db.name);

        expect((await a.offlineStore.applyClientRevocations()).status).toBe("ratelimited");
        free();

        expect(await titles(a)).toEqual(["Stored"]);
    });

    // The check stores its own state before it asks (Refs #2528); storage that
    // fills up afterwards must not keep a revoked person on the device.
    it("a revocation list deletes the person when the storage fills up meanwhile (guard)", async () => {
        const [a] = await tabs("same tab");
        await storePerson(a);
        let free;
        a.fetch.mockImplementationOnce(async () => { free = fillStorage(a.offlineStore.db.name); return revocations([PERSON]); });

        await a.offlineStore.applyClientRevocations();
        free();

        expect(await stored(a)).toEqual({ client: undefined, events: [] });
    });
});
