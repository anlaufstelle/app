// The last releases already used Dexie v5. Exercise the earlier migration
// independently of the v0.99.13 request format (Refs #2989).
import Dexie from "dexie";
import { afterAll, beforeAll, expect, it, vi } from "vitest";
import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const dbName = "anlaufstelle-offline";
const occurredAt = "2026-12-01T10:00:00Z";
const legacyQueue = {
    url: "/events/new/",
    createdAt: Date.now(),
    attempts: 0,
    retryAfter: 0,
    lastError: "",
    idempotencyKey: "legacy-queue-key",
    data: {
        method: "POST",
        body: "note=legacy-queue-note",
        headers: { "content-type": "application/x-www-form-urlencoded" },
    },
};
// The migration must preserve opaque envelopes without decrypting them.
const envelope = { v: 1, iv: "opaque-iv", ct: "opaque-ciphertext" };
const eventV4 = { pk: "legacy-event", clientPk: "legacy-person", localStatus: "new", occurredAt, data: envelope };
const queueV4 = { ...legacyQueue, data: envelope };
let store;
let migrated;

beforeAll(async () => {
    const old = new Dexie(dbName);
    // Use the last schema with an unencrypted event timestamp.
    old.version(4).stores({
        queue: "++id, url, createdAt, retryAfter, localStatus",
        drafts: "formKey, updatedAt",
        meta: "key",
        clients: "pk, lastSynced",
        cases: "pk, clientPk, lastSynced",
        events: "pk, clientPk, occurredAt, localStatus",
        facility: "key",
    });
    let queueId;
    try {
        await old.table("events").add(eventV4);
        queueId = await old.table("queue").add(queueV4);
    } finally {
        old.close();
    }

    vi.stubGlobal("Dexie", Dexie);
    vi.stubGlobal("BroadcastChannel", undefined);
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/csrf-utils.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("legacy-fixture", "c2FsdHNhbHRzYWx0");
    // Load before the store facade exists so startup cannot drain the fixtures.
    await import("../../src/static/js/sync-orchestrator.js");
    await importOfflineStoreModules();
    store = window.offlineStore;
    await store.count("queue"); // Open the database via the production schema and upgrade.
    migrated = {
        version: store.db.verno,
        indexes: store.db.table("events").schema.indexes.map(({ name }) => name),
        event: await store.db.table("events").get(eventV4.pk),
        queue: await store.db.table("queue").get(queueId),
        queueId,
    };
    await store.purgeAll();
    await import("../../src/static/js/offline-queue.js");
});

afterAll(() => {
    store?.db.close();
    vi.unstubAllGlobals();
});

it("upgrades Dexie v4 and preserves queued work and the encrypted event", () => {
    expect(migrated.version).toBe(5);
    expect(migrated.indexes.sort()).toEqual(["clientPk", "localStatus"]);
    expect(migrated.event).toEqual({
        pk: eventV4.pk, clientPk: eventV4.clientPk, localStatus: eventV4.localStatus, data: envelope,
    });
    expect(migrated.event).not.toHaveProperty("occurredAt");
    expect(migrated.queue).toEqual({ ...queueV4, id: migrated.queueId });
});

it("replays a v0.99.13 queue row once with its original payload and key", async () => {
    // Seed the historical row directly. Calling today's enqueue could hide a format mismatch.
    const id = await store.putEncrypted("queue", legacyQueue);
    const stored = await store.db.table("queue").get(id);
    expect(stored.data).toEqual({ v: 1, iv: expect.any(String), ct: expect.any(String) });
    expect(JSON.stringify(stored)).not.toContain(legacyQueue.data.body);

    const csrfMeta = document.createElement("meta");
    csrfMeta.name = "csrf-token";
    csrfMeta.content = "legacy-test-csrf";
    document.head.append(csrfMeta);
    const fetchMock = vi.fn(async (url, request) => {
        if (url === "/api/v1/offline/revocations/" && request.method === "GET") {
            return Response.json({ revocations: [], server_time: new Date().toISOString(), retention_seconds: 3600 });
        }
        if (url === legacyQueue.url && request.method === "POST") {
            return new Response(null, { headers: { "X-Offline-Replay-Result": "saved" } });
        }
        throw new Error(`Unexpected request: ${request.method} ${url}`);
    });
    vi.stubGlobal("fetch", fetchMock);
    try {
        await window.syncOrchestrator.runExclusive(async () => {
            expect((await store.applyClientRevocations()).status).toBe("ok");
            await window.offlineQueue.replayQueue();
            expect(await store.db.table("queue").get(id)).toBeUndefined();
            await window.offlineQueue.replayQueue();
        });
        expect(fetchMock.mock.calls.filter(([, request]) => request.method === "POST")).toHaveLength(1);
        expect(fetchMock).toHaveBeenLastCalledWith(legacyQueue.url, expect.objectContaining({
            method: "POST",
            body: legacyQueue.data.body,
            headers: expect.objectContaining({ "X-Idempotency-Key": legacyQueue.idempotencyKey }),
        }));
    } finally {
        csrfMeta.remove();
    }
});
