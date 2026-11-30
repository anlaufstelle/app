// Refs #2789: a task created offline and sent while the task module is
// switched off gets 404 from /workitems/new/ and lands in the failed changes.
// The task never existed on the server, so "Erneut versuchen" must send it to
// the create route again (deliverable after the module is back on), never to
// the edit route of its local key, which can only answer 404 forever.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const NEW_PK = "44444444-4444-4444-8444-444444444444";
const OLD_PK = "55555555-5555-4555-8555-555555555555";
const CLIENT = "99999999-9999-4999-8999-999999999999";
const TOKEN = "2026-11-01T10:00:00+00:00";

let store;

async function loadModules() {
    vi.resetModules();
    delete window.offlineStore;
    delete window.offlineEdit;
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: true });
    window.csrfUtils = {
        fromMeta: vi.fn(() => "csrf-token"),
        refresh: vi.fn(async () => "fresh-csrf-token"),
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await importOfflineStoreModules();
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-edit.js");
    store = window.offlineStore;
    store.isRevocationPending = async () => false;
}

const moduleOff = () => ({ redirected: false, status: 404, headers: new Headers() });
const saved = () => ({
    redirected: false,
    status: 200,
    headers: new Headers({ "X-Offline-Replay-Result": "saved" }),
    json: async () => ({}),
});

beforeEach(async () => {
    await loadModules();
    await store.db.events.clear();
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe("a task created offline while the task module is off", () => {
    it("goes back to the create route on retry and is delivered once the module is on", async () => {
        await window.offlineEdit.markWorkItemNew(CLIENT, { title: "Rückruf" }, { pk: NEW_PK });
        const created = await store.getOfflineEvent(NEW_PK);
        expect(created.localStatus).toBe("new");
        const key = created.data.idempotencyKey;

        const post = vi.fn(async () => moduleOff());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(post.mock.calls.map((call) => call[0])).toEqual(["/workitems/new/"]);
        const [dead] = await store.listDeadEvents();
        expect(dead.pk).toBe(NEW_PK);
        expect(dead.data.deadReason).toBe("not-found");

        expect(await store.retryDeadEvent(NEW_PK)).toBe("new");

        const resend = vi.fn(async () => saved());
        vi.stubGlobal("fetch", resend);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(resend).toHaveBeenCalledTimes(1);
        const [url, init] = resend.mock.calls[0];
        expect(url).toBe("/workitems/new/");
        expect(url).not.toContain(NEW_PK);
        expect(new Headers(init.headers).get("X-Idempotency-Key")).toBe(key);
        expect(new URLSearchParams(init.body).get("client")).toBe(CLIENT);
        expect(await store.getOfflineEvent(NEW_PK)).toBeFalsy();
    });

    it("keeps a missing existing task on the edit route", async () => {
        await window.offlineEdit.markWorkItemModified(OLD_PK, { title: "Termin" }, { expectedUpdatedAt: TOKEN });
        vi.stubGlobal("fetch", vi.fn(async () => moduleOff()));
        await window.offlineEdit.replayAllModifiedEvents();
        expect((await store.listDeadEvents()).map((record) => record.pk)).toEqual([OLD_PK]);

        expect(await store.retryDeadEvent(OLD_PK)).toBe("modified");

        const resend = vi.fn(async () => saved());
        vi.stubGlobal("fetch", resend);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(resend.mock.calls[0][0]).toBe(`/workitems/${OLD_PK}/edit/`);
    });
});
