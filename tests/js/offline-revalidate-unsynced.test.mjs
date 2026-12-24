// Refs #3316: a fresh server answer replaces the stored person even while
// local edits wait. The stored copy may name an account the facility no
// longer may see; `saveClientBundle` keeps every unsent edit (Refs #1353).
import Dexie from "dexie";
import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";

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
    window.offlineClient = store;
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/offline-client-view.js");
    await import("../../src/static/js/conflict-resolver.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(async () => {
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await store.purgeAll();
    delete global.fetch;
});

afterEach(() => vi.restoreAllMocks());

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

// Refs #3330: online, keeping the server's version fetches the person at once
// (offline-discarded-edit-reload.test.mjs); offline, the next sync does.
it("restores the server's record after the conflicting local edit is discarded offline", async () => {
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
    const offline = vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    await resolver.keepServer();
    offline.mockRestore();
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

async function openView() {
    const view = components.offlineClientView();
    view.$el = document.createElement("div");
    view._pk = PK;
    await view.load();
    expect(view.available).toBe(true);
    return view;
}

it("shows only still readable fields after a conflict and a fresh bundle", async () => {
    vi.spyOn(store, "applyClientRevocations").mockResolvedValue({ status: "ok" });
    vi.spyOn(store, "isRevocationPending").mockResolvedValue(false);
    const visible = { slug: "note", name: "Note", field_type: "text", show_in_read_views: true };
    const hidden = { slug: "private", name: "Private", field_type: "text", show_in_read_views: false };
    const before = bundle("Staff");
    before.document_types = [{ pk: "contact", fields: [visible, hidden] }];
    Object.assign(before.events[0], {
        document_type_pk: "contact",
        updated_at: before.generated_at,
        can_edit: true,
        data_fields: { note: "initial", private: "retained" },
        hidden_read_slugs: ["private"],
    });
    await store.saveClientBundle(before, '"before"');
    const view = await openView();
    const event = view.data.events[0];
    view.startEdit(event);
    view.editValues.note = "local";

    const after = bundle("Staff");
    after.document_types = [{ pk: "contact", fields: [visible] }];
    Object.assign(after.events[0], { document_type_pk: "contact", data_fields: { note: "server" } });
    const serverState = { data_json: { note: "server" }, updated_at: after.generated_at };
    global.fetch = serverWith(after, '"after"').mockResolvedValueOnce(
        Response.json({ error: "conflict", server_state: serverState }, { status: 409 })
    );
    await view.saveEdit(event);

    const reopened = await openView();
    expect(reopened.data.documentTypes).toEqual(after.document_types);
    const conflict = reopened.data.events[0];
    expect(conflict.is_conflict).toBe(true);
    expect(conflict.data_fields_pairs).toEqual([{ slug: "note", label: "Note", value_fmt: "local" }]);
    expect((await store.getOfflineEvent(STORED)).data.formData).toEqual({ note: "local", private: "retained" });

    const resolver = components.conflictResolver();
    resolver.eventPk = STORED;
    await resolver.load();
    global.fetch.mockResolvedValueOnce(Response.json({}, { headers: { "X-Offline-Replay-Result": "saved" } }));
    await resolver.keepLocal();
    expect(resolver.resolved).toBe(true);
    const posted = new URLSearchParams(global.fetch.mock.lastCall[1].body);
    expect(posted.get("private")).toBe("retained");
    expect(posted.get("note")).toBe("local");

    // The sent draft stays stored until the next bundle and must not show the field again.
    expect((await store.getOfflineEvent(STORED)).localStatus).toBe("clean");
    const sent = (await openView()).data.events[0];
    expect(sent.data_fields_pairs).toEqual([{ slug: "note", label: "Note", value_fmt: "local" }]);
});
