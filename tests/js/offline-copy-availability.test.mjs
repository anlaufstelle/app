// Refs #3358: a stored person copy only counts as available offline while its
// layout version, its key and its expiry allow opening it without a network.
import { readFileSync } from "node:fs";
import { webcrypto } from "node:crypto";
import { JSDOM } from "jsdom";
import { IDBFactory, IDBKeyRange } from "fake-indexeddb";
import Dexie from "dexie";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { allowSlowKeyDerivation } from "./_key_derivation_limits.mjs";

allowSlowKeyDerivation();

const read = (name) => readFileSync(`src/static/js/${name}.js`, "utf8");
const scripts = ["url-patterns", "csrf-utils", "crypto", "offline-db", "offline-bundles", "offline-revocations", "offline-store", "offline-client"]
    .map(read);

const PASSPHRASE = "correct horse battery";
const SALT = "c2FsdHNhbHRzYWx0";
const PERSON = "11111111-1111-4111-8111-111111111111";
const EVENT = "22222222-2222-4222-8222-222222222222";
const HOUR = 3600_000;
const LIMIT = 20;
const OUTDATED = ["in an old version", "expired", "unreadable"];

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
    await w.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    return w;
}

const pk = (index) => `aaaaaaaa-aaaa-4aaa-8aaa-${String(index).padStart(12, "0")}`;

function bundle(w, person, { version = w.offlineStore.BUNDLE_SCHEMA_VERSION, at = Date.now() - HOUR, events = [] } = {}) {
    return {
        schema_version: version,
        generated_at: new Date(at).toISOString(),
        ttl: 172800,
        expires_at: new Date(at + 48 * HOUR).toISOString(),
        client: { pk: person, pseudonym: "Falke", is_active: true, last_contact: null },
        cases: [], events, workitems: [], document_types: [], assignable_users: [],
    };
}

function reply(status, body = null) {
    return {
        status, ok: status === 200, redirected: false, url: "",
        headers: { get: (name) => (status === 200 && name.toLowerCase() === "etag" ? '"new"' : null) },
        json: async () => body,
    };
}

const requested = (w) => w.fetch.mock.calls
    .map(([url]) => /bundle\/client\/([0-9a-f-]+)/.exec(String(url))?.[1]).filter(Boolean);
const answerWithBundles = (w) => w.fetch.mockImplementation(async (url) =>
    reply(200, bundle(w, /bundle\/client\/([0-9a-f-]+)/.exec(String(url))[1], { at: Date.now() })));

async function storeCopy(w, state, person = PERSON) {
    const current = w.offlineStore.BUNDLE_SCHEMA_VERSION;
    const options = {
        valid: {},
        "in an old version": { version: current - 1 },
        expired: { at: Date.now() - 49 * HOUR },
        unreadable: {},
    }[state];
    await w.offlineStore.saveClientBundle(bundle(w, person, options), '"old"');
    if (state === "unreadable") {
        await w.crypto_session.clearSessionKey();
        await w.crypto_session.deriveSessionKey("another passphrase", SALT);
    }
}

async function storeCopies(w, state, count, offset = 0) {
    for (let i = offset; i < offset + count; i += 1) await storeCopy(w, state, pk(i));
}

const storeUnsentChange = (w, person = PERSON) => w.offlineStore.saveOfflineEdit({
    pk: EVENT, clientPk: person, localStatus: "modified",
    data: { formData: { note: "local" }, expectedUpdatedAt: "2026-12-01T09:00:00+00:00" },
});

async function inventory(w) {
    const { clients, cases, events, queue } = w.offlineStore.db;
    return Promise.all([clients, cases, events, queue].map((table) => table.toArray()));
}

function components(w, ...modules) {
    const factories = {};
    w.Alpine = { data: (name, factory) => { factories[name] = factory; } };
    for (const name of modules) w.eval(read(name));
    w.document.dispatchEvent(new w.Event("alpine:init"));
    return factories;
}

function personList(w, persons, testid = "client-row") {
    for (const person of persons) {
        const row = w.document.createElement("div");
        row.dataset.testid = testid;
        row.dataset.pk = person;
        w.document.body.append(row);
    }
    const messages = [];
    w.addEventListener("offline-feedback", (event) => messages.push(event.detail));
    const bulk = components(w, "client-row-offline").bulkOfflineTake();
    bulk._labelRatelimited = "Rate limit reached.";
    return { bulk, messages };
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

describe("state of a stored copy", () => {
    it.each(OUTDATED)("a copy that is %s is not available, needs an update and is left as it is", async (state) => {
        const w = await page();
        await storeCopy(w, state);
        await storeUnsentChange(w);
        const before = await inventory(w);

        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(false);
        expect(await w.offlineStore.countOfflineClients()).toBe(0);
        expect(await w.offlineStore.isClientCopyOutdated(PERSON)).toBe(true);

        expect(await inventory(w)).toEqual(before);
    });

    it("a valid copy is available and needs no update", async () => {
        const w = await page();
        await storeCopy(w, "valid");

        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(true);
        expect(await w.offlineStore.countOfflineClients()).toBe(1);
        expect(await w.offlineStore.isClientCopyOutdated(PERSON)).toBe(false);
    });

    it("a person without a copy is neither available nor in need of an update", async () => {
        const w = await page();
        await storeCopy(w, "valid", pk(1));

        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(false);
        expect(await w.offlineStore.isClientCopyOutdated(PERSON)).toBe(false);
    });

    it("without a key a copy is not available, but nothing says that it needs an update", async () => {
        const w = await page();
        await storeCopy(w, "valid");
        await w.crypto_session.clearSessionKey();

        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(false);
        expect(await w.offlineStore.isClientCopyOutdated(PERSON)).toBe(false);
        expect(await w.offlineStore.db.clients.count()).toBe(1);
    });

    it("a switched off module hides an outdated copy", async () => {
        const w = await page();
        await storeCopy(w, "in an old version");
        await w.offlineStore.saveFacilityBundle({
            schema_version: w.offlineStore.FACILITY_BUNDLE_SCHEMA_VERSION,
            generated_at: new Date().toISOString(), expires_at: new Date(Date.now() + HOUR).toISOString(),
            features: [], navigation: { client_modules: true },
        });

        expect(await w.offlineStore.isClientCopyOutdated(PERSON)).toBe(false);
    });

    it("counts only the available copies and still knows the stored ones", async () => {
        const w = await page();
        await storeCopies(w, "valid", 2);
        await storeCopy(w, "in an old version", pk(2));
        await storeCopy(w, "expired", pk(3));

        expect(await w.offlineStore.countOfflineClients()).toBe(2);
        expect(await w.offlineStore.countOfflineClients({ stored: true })).toBe(4);
    });
});

describe("taking persons offline", () => {
    it.each(OUTDATED)("a copy that is %s is replaced and unsent changes stay", async (state) => {
        const w = await page();
        await storeCopy(w, state);
        await storeUnsentChange(w);
        answerWithBundles(w);

        const taken = await w.offlineClient.takeClientOffline(PERSON);

        expect(taken.survivingEdits).toBe(1);
        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(true);
        expect((await w.offlineStore.db.events.get(EVENT)).localStatus).toBe("modified");
    });

    it("HTTP 429 keeps the outdated copy and unsent changes, and a later take succeeds", async () => {
        const w = await page();
        await storeCopy(w, "in an old version");
        await storeUnsentChange(w);
        const before = await inventory(w);
        w.fetch.mockResolvedValueOnce(reply(429));

        await expect(w.offlineClient.takeClientOffline(PERSON)).rejects.toMatchObject({ status: 429 });

        expect(await inventory(w)).toEqual(before);
        expect(await w.offlineStore.isClientCopyOutdated(PERSON)).toBe(true);
        answerWithBundles(w);
        await w.offlineClient.takeClientOffline(PERSON);
        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(true);
        expect((await w.offlineStore.db.events.get(EVENT)).localStatus).toBe("modified");
    });

    it.each(["in an old version", "expired"])("copies that are %s do not use up the limit", async (state) => {
        const w = await page();
        await storeCopies(w, state, LIMIT);
        answerWithBundles(w);

        await w.offlineClient.takeClientOffline(PERSON);

        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(true);
    });

    it("the limit still stops a new person before the request, one below it does not", async () => {
        const w = await page();
        await storeCopies(w, "valid", LIMIT - 1);
        answerWithBundles(w);
        await w.offlineClient.takeClientOffline(pk(LIMIT));

        await expect(w.offlineClient.takeClientOffline(PERSON)).rejects.toMatchObject({ name: "OfflineLimitError" });

        expect(requested(w)).toEqual([pk(LIMIT)]);
    });

    it("an outdated copy can be taken again while the limit is reached", async () => {
        const w = await page();
        await storeCopies(w, "valid", LIMIT);
        await storeCopy(w, "in an old version");
        answerWithBundles(w);

        await w.offlineClient.takeClientOffline(PERSON);

        expect(await w.offlineStore.isClientOffline(PERSON)).toBe(true);
    });
});

describe("take all listed persons", () => {
    it.each(["client-row", "column-row"])("skips available persons and takes outdated and missing ones (%s)", async (testid) => {
        const w = await page();
        await storeCopy(w, "valid", pk(1));
        await storeCopy(w, "in an old version", pk(2));
        const { bulk, messages } = personList(w, [pk(1), pk(2), pk(3)], testid);
        answerWithBundles(w);

        await bulk.takeAll();

        expect(requested(w).sort()).toEqual([pk(2), pk(3)]);
        expect(await w.offlineStore.countOfflineClients()).toBe(3);
        expect(messages.at(-1)).toEqual({ text: "Offline mitgenommen: 2. Bereits offline: 1.", type: "info" });
    });

    it("does not report outdated copies as offline when the server answers HTTP 429", async () => {
        const w = await page();
        await storeCopies(w, "in an old version", 2);
        const { bulk, messages } = personList(w, [pk(0), pk(1)]);
        w.fetch.mockImplementation(async () => reply(429));

        await bulk.takeAll();

        expect(requested(w)).toHaveLength(1);
        expect(messages.at(-1)).toEqual({ text: "Offline mitgenommen: 0. Rate limit reached.", type: "error" });
        expect(await w.offlineStore.db.clients.count()).toBe(2);
    });

    it("renews outdated copies before new persons use up the limit", async () => {
        const w = await page();
        await storeCopies(w, "valid", LIMIT - 1);
        await storeCopy(w, "in an old version", pk(90));
        const { bulk, messages } = personList(w, [pk(80), pk(90)]);
        answerWithBundles(w);

        await bulk.takeAll();

        expect(requested(w)).toEqual([pk(90)]);
        expect(await w.offlineStore.countOfflineClients()).toBe(LIMIT);
        expect(messages.at(-1).text).toBe("Offline mitgenommen: 1. Offline-Limit von 20 Personen erreicht.");
    });
});

describe("display", () => {
    const row = (w) => Object.assign(components(w, "client-row-offline").clientRowOffline(), { _pk: PERSON });
    const badge = (w) => Object.assign(
        components(w, "offline-form-fields", "offline-client-badge").offlineClientBadge(), { _pk: PERSON });

    it.each([["list row", row], ["person page", badge]])("the %s shows an outdated copy as such and deletes nothing", async (_name, create) => {
        const w = await page();
        await storeCopy(w, "in an old version");
        await storeUnsentChange(w);
        const before = await inventory(w);
        const component = create(w);

        await component.refresh();

        expect([component.isOffline, component.needsUpdate]).toEqual([false, true]);
        expect(await inventory(w)).toEqual(before);
    });

    it.each([["list row", row], ["person page", badge]])("the button of the %s takes an outdated copy again", async (_name, create) => {
        const w = await page();
        await storeCopy(w, "in an old version");
        const component = create(w);
        await component.refresh();
        answerWithBundles(w);

        await component.toggleOffline();

        expect(requested(w)).toEqual([PERSON]);
        expect([component.isOffline, component.needsUpdate]).toEqual([true, false]);
    });

    it.each([["list row", row], ["person page", badge]])("the %s drops both labels when the store cannot be read", async (_name, create) => {
        const w = await page();
        const component = create(w);
        component.needsUpdate = true;
        w.offlineClient.isClientOffline = async () => { throw new Error("StoreUnavailable"); };

        await component.refresh();

        expect([component.isOffline, component.needsUpdate]).toEqual([false, false]);
    });

    it("the count is reported again when a background sync has finished", async () => {
        const w = await page();
        await storeCopy(w, "valid");
        const counts = [];
        w.addEventListener("offline-clients-count", (event) => counts.push(event.detail.count));

        w.dispatchEvent(new w.CustomEvent("offline-sync-finished"));

        await vi.waitFor(() => expect(counts).toEqual([1]));
    });
});

// The revocation list has to reach every copy on the device, also those that
// cannot be opened any more.
describe("revocation check with an outdated copy only", () => {
    async function pageWithSync() {
        const w = await page();
        w.document.body.insertAdjacentHTML("beforeend", "<div data-offline-revocation-pending hidden></div>");
        w.eval(read("sync-orchestrator"));
        await storeCopy(w, "in an old version");
        w.fetch.mockReset();
        w.fetch.mockImplementation(async () => reply(200, {
            revocations: [PERSON], server_time: new Date().toISOString(), retention_seconds: 345600,
        }));
        return w;
    }

    it("still runs when a page starts and removes a revoked person", async () => {
        const w = await pageWithSync();

        await w.syncOrchestrator._startupRevocationCheck();

        expect(await w.offlineStore.db.clients.count()).toBe(0);
    });

    it("still shows that the check is pending", async () => {
        const w = await pageWithSync();

        await w.offlineStore.isRevocationPending(true);

        expect(w.document.querySelector("[data-offline-revocation-pending]").hidden).toBe(false);
    });
});
