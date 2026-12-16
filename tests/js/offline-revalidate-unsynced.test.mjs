// Refs #3316: a fresh server answer replaces the stored person even while
// local edits wait. The stored copy may name an account the facility no
// longer may see; `saveClientBundle` keeps every unsent edit (Refs #1353).
import Dexie from "dexie";
import { beforeAll, beforeEach, expect, it, vi } from "vitest";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

let store;
const components = {};

const PASSPHRASE = "correct horse battery";
const SALT = "c2FsdHNhbHRzYWx0";
const PK = "11111111-1111-4111-8111-111111111111";
const STORED = "22222222-2222-4222-8222-222222222222";
const UNSENT = "33333333-3333-4333-8333-333333333333";

beforeAll(async () => {
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    window.Alpine = { data: (name, factory) => { components[name] = factory; } };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await importOfflineStoreModules();
    store = window.offlineStore;
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/conflict-resolver.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(async () => {
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await store.purgeAll();
    delete global.fetch;
});

function bundle(name) {
    return {
        client: { pk: PK, pseudonym: "Falke", is_active: true, last_contact: null },
        cases: [],
        events: [
            {
                pk: STORED,
                occurred_at: "2026-12-01T09:00:00+00:00",
                created_at: "2026-12-01T09:00:00+00:00",
                created_by_display: name,
                data_fields: {},
            },
        ],
        workitems: [],
        document_types: [],
        assignable_users: [{ pk: 7, display_name: name }],
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
    };
}

it("takes the server's account names and keeps the unsent edit", async () => {
    await store.saveClientBundle(bundle("Named Person"), '"before"');
    await store.saveOfflineEdit({ pk: UNSENT, clientPk: PK, localStatus: "new", data: { note: "local" } });
    global.fetch = vi.fn(
        async () =>
            new Response(JSON.stringify(bundle("Nicht verfügbar")), {
                status: 200,
                headers: { "Content-Type": "application/json", ETag: '"after"' },
            })
    );

    expect(await store.revalidateCachedClient(PK)).toBe("refreshed");

    const cached = await store.getOfflineClient(PK);
    expect(JSON.stringify(cached)).not.toContain("Named Person");
    expect(cached.assignableUsers).toEqual([{ pk: 7, display_name: "Nicht verfügbar" }]);
    expect(cached.events.find((event) => event.pk === STORED).created_by_display).toBe("Nicht verfügbar");
    const unsent = await store.getOfflineEvent(UNSENT);
    expect(unsent.localStatus).toBe("new");
    expect(unsent.data).toEqual({ note: "local" });
    expect((await store.db.clients.get(PK)).etag).toBe('"after"');
});

// The server answers like the bundle endpoint: 304 for its current ETag, else the bundle.
function serverWith(body, etag) {
    return vi.fn(async (_url, options) =>
        options.headers["If-None-Match"] === etag
            ? new Response(null, { status: 304 })
            : new Response(JSON.stringify(body), {
                  status: 200,
                  headers: { "Content-Type": "application/json", ETag: etag },
              })
    );
}

it("restores the server's record after the conflicting local edit is discarded", async () => {
    await store.saveClientBundle(bundle("Named Person"), '"before"');
    await store.saveOfflineEdit({ pk: STORED, clientPk: PK, localStatus: "modified", data: { note: "local" } });
    await store.saveConflictState(STORED, { note: "server" });
    global.fetch = serverWith(bundle("Nicht verfügbar"), '"after"');

    expect(await store.revalidateCachedClient(PK)).toBe("refreshed");
    expect((await store.getOfflineEvent(STORED)).localStatus).toBe("conflict");

    const resolver = components.conflictResolver();
    resolver.$el = document.createElement("div");
    resolver.$el.dataset.eventPk = STORED;
    resolver.init();
    await resolver.keepServer();
    expect(resolver.resolved).toBe(true);
    expect(await store.getOfflineEvent(STORED)).toBeFalsy();

    expect(await store.revalidateCachedClient(PK)).toBe("refreshed");

    const restored = (await store.getOfflineClient(PK)).events.find((event) => event.pk === STORED);
    expect(restored.created_by_display).toBe("Nicht verfügbar");
    expect((await store.getOfflineEvent(STORED)).localStatus).toBe("clean");
    // With the record stored, the server's ETag is kept and the next answer is 304.
    expect(await store.revalidateCachedClient(PK)).toBe("not-modified");
    expect((await store.getOfflineClient(PK)).events.map((event) => event.pk)).toEqual([STORED]);
});

it("keeps the server's ETag while only locally created records wait", async () => {
    await store.saveClientBundle(bundle("Named Person"), '"before"');
    await store.saveOfflineEdit({ pk: UNSENT, clientPk: PK, localStatus: "new", data: { note: "local" } });
    global.fetch = serverWith(bundle("Nicht verfügbar"), '"after"');

    expect(await store.revalidateCachedClient(PK)).toBe("refreshed");
    expect(await store.revalidateCachedClient(PK)).toBe("not-modified");
});
