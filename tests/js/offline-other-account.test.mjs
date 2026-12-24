// Two accounts on one device (Refs #3361). X writes offline, the key of X is
// gone after an idle lock or its expiry, and Y signs in. The key of Y opens
// nothing of X, but the key of X has not ended: password and salt are the same
// when X signs in again. Unsent work of X stays untouched until then. Only an
// ended key of the same account deletes content and leaves a line. Real store,
// crypto, queue and components; only the network and the revocation check are
// replaced. The marks of the accounts and the answers match the server contract
// in src/tests/offline/test_offline_other_account.py.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { DERIVATION_WAIT, allowSlowKeyDerivation } from "./_key_derivation_limits.mjs";
import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

allowSlowKeyDerivation();

const X = { password: "synthetic key X", salt: "c2FsdHNhbHRzYWx0", account: "account-x", state: "x1" };
const Y = { password: "synthetic key Y", salt: "bmV3LXNhbHQtMTIzNDU2", account: "account-y", state: "y1" };
// The same accounts after a move, a new role or a new password.
const X_AFTER_THE_END = { ...X, salt: "bW92ZWQtc2FsdC0xMjM0", state: "x2" };
// The server computes the marks with its own key. Replacing that key gives the
// same account other marks; password and salt, and with them the key of the
// device, stay as they are.
const renamed = (account) => ({ ...account, account: account.account + "-renamed", state: account.state + "-renamed" });
// A server or a page of an earlier version names nobody.
const unnamed = ({ password, salt }) => ({ password, salt });

const FACILITY = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const PK_EVENT = "66666666-6666-4666-8666-666666666666";
const PK_TASK = "77777777-7777-4777-8777-777777777777";
const STATUS_URL = `/partials/workitems/${PK_TASK}/status/`;
const VALUE = "synthetic-draft-4711";

const factories = {};
let store;

const signIn = ({ password, salt, account, state }) =>
    window.crypto_session.deriveSessionKey(password, salt, undefined, { account, keyState: state });

function person() {
    return {
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
        client: { pk: PK_CLIENT, data_fields: {}, field_metadata: [] },
        document_types: [],
        events: [],
        cases: [],
        workitems: [],
        assignable_users: [],
    };
}

const FORM = { "content-type": "application/x-www-form-urlencoded" };
const queue = (url, body) => window.offlineQueue.enqueueRequest(url, "POST", new URLSearchParams(body).toString(), FORM);
const queueForm = () => queue("/workitems/new/", { title: VALUE });
const queueStatus = (status = "done") => queue(STATUS_URL, { status, note: VALUE });
const writeTask = () => window.offlineEdit.markWorkItemNew("", { title: VALUE });
const writeContact = () => window.offlineEdit.markEventNew(PK_CLIENT, "contact-type", { note: VALUE });
async function refused(write) {
    const { pk } = await write();
    await store.markEventDead(pk, "invalid", "{}");
}

const WAITING = [
    ["a waiting form", queueForm],
    ["a waiting status change", queueStatus],
    ["a task without a person", writeTask],
    ["a contact of a person", writeContact],
    ["a refused entry", () => refused(writeTask)],
];

const rows = async () => ({ events: await store.db.events.toArray(), queue: await store.db.queue.toArray() });
const readable = async () => JSON.stringify([await store.listDecrypted("events"), await store.listDecrypted("queue")]);

function serverAnswers(response) {
    const post = vi.fn(async () => response());
    vi.stubGlobal("fetch", post);
    return post;
}
const saved = () => new Response(JSON.stringify({ status: "saved" }), {
    status: 200,
    headers: { "X-Offline-Replay-Result": "saved" },
});
const somebodyElse = () => new Response(JSON.stringify({ error: "other_account" }), {
    status: 401,
    headers: { "X-Offline-Replay-Result": "other-account" },
});
// Like the server: an entry stated for anybody but the account signed in waits.
function serverOf(account) {
    const post = vi.fn(async (_url, options) => {
        const stated = new Headers(options.headers).get("X-Offline-Account");
        return stated && stated !== account.account ? somebodyElse() : saved();
    });
    vi.stubGlobal("fetch", post);
    return post;
}
const statedAccounts = (post) => post.mock.calls.map(([, options]) => new Headers(options.headers).get("X-Offline-Account"));

async function sendAll() {
    await window.offlineQueue.replayQueue();
    await window.offlineEdit.replayAllModifiedEvents();
}

// Everything a page does by itself while Y works: clean-up, transfer, lists, counts.
async function pagesOf(account) {
    await signIn(account);
    await store.purgeExpired(Date.now());
    await sendAll();
    await openList();
    await store.listTallyQueueState();
    await store.listOfflineWorkItemsAggregated();
}

async function openList() {
    const root = document.createElement("div");
    Object.assign(root.dataset, { labelNoticed: "Noticed:", labelRecorded: "Recorded:", labelActionFailed: "Failed" });
    document.body.append(root);
    const list = factories.conflictList();
    list.$el = root;
    list.init();
    await list.load();
    return list;
}

const counts = async () => ({
    conflicts: await store.countConflictEvents(),
    dead: await store.countDeadEvents(),
    queue: await store.countQueueByStatus(),
    toSend: await store.hasReplayableWork(),
    unsynced: await store.hasUnsyncedData(),
});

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
    document.body.dataset.facilityId = FACILITY;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.ready();
    await signIn(X);
    await importOfflineStoreModules();
    store = window.offlineStore;
    store.isRevocationPending = async () => false;
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-queue.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/conflict-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

afterEach(async () => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    await new Promise((resolve) => setTimeout(resolve, 0));
    await store.db.delete();
    await new Promise((resolve) => {
        const request = indexedDB.deleteDatabase("anlaufstelle-crypto");
        request.onsuccess = request.onerror = request.onblocked = resolve;
    });
    document.body.replaceChildren();
});

describe("the marks of an entry", () => {
    it("come from the key it is encrypted with and hold no content", async () => {
        await writeTask();
        await queueForm();
        const stored = await rows();

        for (const row of [...stored.events, ...stored.queue]) {
            expect(row.data).toMatchObject({ account: "account-x", keyState: "x1" });
        }
        expect(JSON.stringify(stored)).not.toContain(VALUE);
    });

    it("come from the answer the sign-in page gets", async () => {
        document.body.innerHTML = '<meta name="csrf-token" content="login-token"><form id="login-form" method="post">'
            + '<input name="username" value="y"><input name="password" value="synthetic key Y"></form>';
        const signedIn = vi.spyOn(store, "revalidateCachedFacility").mockResolvedValue({ ok: true });
        vi.stubGlobal("fetch", vi.fn(async (url, options = {}) => {
            if (String(url).includes("/auth/offline-key-salt/")) {
                const answer = { salt: Y.salt, account: Y.account, key_state: Y.state, home_url: "/", offline_key_max_age: 3600 };
                return { ok: true, json: async () => answer };
            }
            if (options.method === "POST") return { status: 302, type: "opaqueredirect", ok: false };
            return { ok: true, text: async () => '<meta name="csrf-token" content="fresh">' };
        }));
        await import("../../src/static/js/auth-bootstrap.js");

        document.getElementById("login-form").dispatchEvent(new Event("submit", { cancelable: true }));
        await vi.waitFor(() => expect(signedIn).toHaveBeenCalledOnce(), DERIVATION_WAIT);
        await writeTask();

        expect((await rows()).events[0].data).toMatchObject({ account: "account-y", keyState: "y1" });
    });

    it("are left out when the server names no account", async () => {
        await signIn(unnamed(X));
        await writeTask();

        expect((await rows()).events[0].data).not.toHaveProperty("account");
        expect((await rows()).events[0].data).not.toHaveProperty("keyState");
    });
});

describe("another account signs in while entries wait", () => {
    it.each(WAITING)("leaves %s as it is", async (_label, write) => {
        const post = serverAnswers(saved);
        await store.saveClientBundle(person());
        await write();
        const before = await rows();
        await window.crypto_session.clearSessionKey();

        await pagesOf(Y);

        expect(await rows()).toEqual(before);
        expect(await readable()).not.toContain(VALUE);
        expect(post).not.toHaveBeenCalled();
        // The first account finds everything again, as if nobody had been there.
        await signIn(X);
        expect(await readable()).toContain(VALUE);
    });

    it.each(WAITING.slice(0, 4))("sends %s when the first account is back", async (_label, write) => {
        await write();
        await pagesOf(Y);
        const post = serverAnswers(saved);

        await signIn(X);
        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(statedAccounts(post)).toEqual(["account-x"]);
        expect(new URLSearchParams(post.mock.calls[0][1].body).toString()).toContain(VALUE);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("shows a refused entry to the first account again, to correct or discard it", async () => {
        await refused(writeTask);
        await pagesOf(Y);
        await signIn(X);

        const list = await openList();

        expect(list.notices).toEqual([]);
        expect(list.deadEvents).toHaveLength(1);
        await store.discardDeadEvent(list.deadEvents[0].pk);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("tells the second account neither a loss nor an entry", async () => {
        for (const [, write] of WAITING) await write();
        await pagesOf(Y);

        const list = await openList();

        expect([list.notices, list.conflictEvents, list.deadEvents, list.queueConflict, list.queueDead].flat()).toEqual([]);
    });

    // As before: blocked for the second account, so the idle lock still keeps the
    // data and no page of the second account starts a transfer for them.
    it("counts the entries as blocked for the second account and as waiting for the first", async () => {
        await writeTask();
        const { pk } = await writeContact();
        await store.saveConflictState(pk, {});
        await queueForm();
        const own = {
            conflicts: 1, dead: 0, queue: { total: 1, pending: 1, blocked: 0 }, toSend: true, unsynced: true,
        };
        expect(await counts()).toEqual(own);

        await pagesOf(Y);
        expect(await counts()).toEqual({
            conflicts: 0, dead: 2, queue: { total: 1, pending: 0, blocked: 1 }, toSend: false, unsynced: true,
        });

        await signIn(X);
        expect(await counts()).toEqual(own);
    });

    it("shows a waiting tally of the first account as one that cannot be assigned", async () => {
        await queue("/partials/tally/increment/", { document_type: PK_TASK });
        await pagesOf(Y);

        const state = await store.listTallyQueueState();

        expect(state).toMatchObject({ pending: 0, blocked: 1, unassignedBlocked: 1 });
    });

    it("keeps its own entries apart from those of the first account", async () => {
        await queueForm();
        await writeTask();
        await signIn(Y);
        await writeTask();
        const post = serverAnswers(saved);

        await sendAll();

        expect(statedAccounts(post)).toEqual(["account-y"]);
        const left = await rows();
        expect([left.queue.length, left.events.filter((row) => row.localStatus === "new").length]).toEqual([1, 1]);
    });

    it("loses the local entries when the second account signs out on purpose", async () => {
        await writeTask();
        await signIn(Y);

        await window.crypto_session.wipeOfflineState();

        expect(await store.hasUnsyncedData()).toBe(false);
    });
});

describe("what the second account does with the same record", () => {
    const edit = () => window.offlineEdit.markEventModified(PK_EVENT, { note: VALUE }, { expectedUpdatedAt: "t" });

    it("cannot save over an edit of the first account", async () => {
        await edit();
        const before = await rows();
        await signIn(Y);

        await expect(
            window.offlineEdit.markEventModified(PK_EVENT, { note: "other" }, { expectedUpdatedAt: "t" }),
        ).rejects.toThrow();

        expect(await rows()).toEqual(before);
    });

    it("queues its status change beside the one of the first account", async () => {
        await queueStatus("done");
        const [first] = (await rows()).queue;
        await signIn(Y);

        await queueStatus("open");
        await queueStatus("done");

        const { queue: stored } = await rows();
        expect(stored).toHaveLength(2);
        expect(stored.find((row) => row.id === first.id)).toEqual(first);
        expect(await store.listDecrypted("queue")).toHaveLength(1);
    });

    it("keeps the entries of the first account when the server refuses the person", async () => {
        await store.saveClientBundle(person());
        await writeContact();
        const before = (await rows()).events;
        await signIn(Y);
        await store.saveClientBundle(person());
        serverAnswers(() => new Response("", { status: 404 }));

        expect(await store.revalidateCachedClient(PK_CLIENT)).toBe("purged");

        expect(await store.db.clients.count()).toBe(0);
        expect((await rows()).events).toEqual(before);
    });

    it("still removes its own entries when the server refuses the person", async () => {
        await store.saveClientBundle(person());
        await writeContact();
        serverAnswers(() => new Response("", { status: 404 }));

        await store.revalidateCachedClient(PK_CLIENT);

        expect((await rows()).events).toEqual([]);
    });
});

describe("a page of the first account that stayed open", () => {
    it.each([
        ["discard an entry", () => refused(writeTask), (key) => store.discardDeadEvent(key)],
        ["discard a comparison", writeTask, (key) => store.discardOfflineEdit(key)],
        ["discard a form", queueForm, (key) => store.discardQueueEntry(key)],
        ["release a form", queueForm, (key) => store.retryQueueEntry(key)],
        ["release an entry", () => refused(writeTask), (key) => store.retryDeadEvent(key)],
        ["export a form", queueForm, (key) => store.getQueuedForm(key)],
    ])("cannot %s once the second account is signed in", async (_label, write, act) => {
        await write();
        const before = await rows();
        const [row] = [...before.events, ...before.queue];
        await signIn(Y);

        await Promise.resolve(act(row.pk || row.id)).catch(() => {});

        expect(await rows()).toEqual(before);
    });

    it("exports no text that it still shows", async () => {
        await refused(writeTask);
        const list = await openList();
        vi.stubGlobal("confirm", () => true);
        const createFile = vi.fn(() => "blob:synthetic");
        Object.assign(URL, { createObjectURL: createFile, revokeObjectURL: () => {} });
        vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

        await signIn(Y);
        await list.exportNote(list.deadEvents[0]);
        expect([createFile.mock.calls.length, list.feedback]).toEqual([0, "Failed"]);

        await signIn(X);
        await list.exportNote(list.deadEvents[0]);
        expect(createFile).toHaveBeenCalledTimes(1);
    });

    it("says that the action failed", async () => {
        await refused(writeTask);
        const list = await openList();
        vi.stubGlobal("confirm", () => true);
        await signIn(Y);

        await list.discardDeadEvent(list.deadEvents[0].pk);

        expect([list.feedback, list.feedbackIsError]).toEqual(["Failed", true]);
        expect((await rows()).events).toHaveLength(1);
    });
});

describe("a sign-in of the second account while a transfer runs", () => {
    // The first page has opened all entries. The first answer comes after the sign-in.
    function signsInMeanwhile(answer) {
        const post = vi.fn(async () => {
            await signIn(Y);
            return answer();
        });
        vi.stubGlobal("fetch", post);
        return post;
    }

    it.each([
        ["waiting forms", queueForm],
        ["tasks", writeTask],
    ])("stops before the next of the %s", async (_label, write) => {
        await write();
        await write();
        const post = signsInMeanwhile(saved);

        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(await readable()).not.toContain(VALUE);
        await signIn(X);
        const left = await rows();
        expect([...left.queue, ...left.events.filter((row) => row.localStatus === "new")]).toHaveLength(1);
    });

    it.each([
        ["a form", queueForm, () => new Response("{}", { status: 409 })],
        ["a form", queueForm, () => new Response("{}", { status: 422 })],
        ["a form", queueForm, () => new Response("", { status: 503 })],
        ["a task", writeTask, () => new Response("{}", { status: 422 })],
        ["a task", writeTask, () => new Response("", { status: 404 })],
    ])("never writes %s back with the key of the second account", async (_label, write, answer) => {
        await write();
        const before = await rows();
        signsInMeanwhile(answer);

        await sendAll();

        expect(await rows()).toEqual(before);
    });

    // The session changes before the new key is stored: only the server sees it.
    it.each([
        ["a form", queueForm],
        ["a task", writeTask],
        ["an edited task", () => window.offlineEdit.markWorkItemModified(PK_TASK, { title: VALUE }, { expectedUpdatedAt: "t" })],
    ])("leaves %s as it is when the server names another account", async (_label, write) => {
        await write();
        await write();
        const before = await rows();
        const post = serverAnswers(somebodyElse);

        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(statedAccounts(post)).toEqual(["account-x"]);
        expect(await rows()).toEqual(before);
    });
});

describe("the key of the first account ends as well", () => {
    it.each(WAITING)("leaves a line for %s, for the first account only", async (_label, write) => {
        await store.saveClientBundle(person());
        await write();
        await pagesOf(Y);
        expect((await openList()).notices).toEqual([]);

        await pagesOf(X_AFTER_THE_END);

        expect((await openList()).notices).toHaveLength(1);
        const stored = await rows();
        expect([...stored.events, ...stored.queue].map((row) => row.data)).toEqual([undefined]);

        // The second account neither sees nor discards the line.
        await pagesOf(Y);
        expect((await openList()).notices).toEqual([]);
        const [table, row] = stored.events.length ? ["events", stored.events[0]] : ["queue", stored.queue[0]];
        await store.discardNotice(table, row.pk || row.id).catch(() => {});
        expect(await rows()).toEqual(stored);

        await signIn(X_AFTER_THE_END);
        await store.discardNotice(table, row.pk || row.id);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("saves a new edit of a record whose old edit is lost", async () => {
        const edit = (note) => window.offlineEdit.markEventModified(PK_EVENT, { note }, { expectedUpdatedAt: "t" });
        await edit(VALUE);
        await signIn(X_AFTER_THE_END);

        await edit("new");

        expect((await store.getOfflineEvent(PK_EVENT)).data.formData.note).toBe("new");
        expect((await openList()).notices).toHaveLength(1);
    });
});

describe("the server names the same account differently; password and salt are the same", () => {
    const SAME = renamed(X);
    const OTHER = renamed(Y);
    const edit = (note) => window.offlineEdit.markEventModified(PK_EVENT, { note }, { expectedUpdatedAt: "t" });
    const editTask = () => window.offlineEdit.markWorkItemModified(PK_TASK, { title: VALUE }, { expectedUpdatedAt: "t" });
    const refusedForm = async () => {
        await queueForm();
        await store.db.queue.toCollection().modify({ localStatus: "dead" });
    };

    it.each(WAITING.slice(0, 4))("still sends %s, stated for the account signed in now", async (_label, write) => {
        await write();
        await window.crypto_session.clearSessionKey();
        await signIn(SAME);
        expect(await readable()).toContain(VALUE);
        const post = serverOf(SAME);

        await sendAll();

        expect(statedAccounts(post)).toEqual(["account-x-renamed"]);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("counts the entries as its own and starts the transfer by itself", async () => {
        await writeTask();
        const { pk } = await writeContact();
        await store.saveConflictState(pk, {});
        await queueForm();
        const own = await counts();
        expect(own).toMatchObject({ conflicts: 1, dead: 0, queue: { pending: 1, blocked: 0 }, toSend: true });

        await signIn(SAME);

        expect(await counts()).toEqual(own);
    });

    it.each([
        ["discard a refused entry", () => refused(writeTask), (key) => store.discardDeadEvent(key), ({ events }) => events.length === 0],
        ["discard a comparison", writeTask, (key) => store.discardOfflineEdit(key), ({ events }) => events.length === 0],
        ["discard a form", queueForm, (key) => store.discardQueueEntry(key), ({ queue: left }) => left.length === 0],
        ["release a form", refusedForm, (key) => store.retryQueueEntry(key), ({ queue: left }) => left[0].localStatus === null],
        ["release a refused entry", () => refused(writeTask), (key) => store.retryDeadEvent(key),
            ({ events }) => events[0].localStatus === "new"],
        ["save a new edit of a record", () => edit(VALUE), () => edit("new"),
            async () => (await store.getOfflineEvent(PK_EVENT)).data.formData.note === "new"],
    ])("can still %s", async (_label, write, act, done) => {
        await write();
        const before = await rows();
        const [row] = [...before.events, ...before.queue];
        await signIn(SAME);

        await act(row.pk || row.id);

        expect(await done(await rows())).toBe(true);
    });

    it("exports the text of a refused entry", async () => {
        await refused(writeTask);
        await signIn(SAME);
        const list = await openList();
        vi.stubGlobal("confirm", () => true);
        const createFile = vi.fn(() => "blob:synthetic");
        Object.assign(URL, { createObjectURL: createFile, revokeObjectURL: () => {} });
        vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

        await list.exportNote(list.deadEvents[0]);

        expect(createFile).toHaveBeenCalledTimes(1);
    });

    // What the server answers is written back to the entry with the key that opened it.
    it.each([
        ["a refused form", queueForm, () => new Response("{}", { status: 422 }),
            async () => (await rows()).queue[0].localStatus === "dead" && (await store.listDecrypted("queue")).length === 1],
        ["a refused task", writeTask, () => new Response("{}", { status: 422 }),
            async () => (await store.listDeadEvents()).length === 1],
        ["a task whose address is gone", writeTask, () => new Response("", { status: 404 }),
            async () => (await store.listDeadEvents()).length === 1],
        ["a confirmed edit", editTask,
            () => new Response(JSON.stringify({ status: "saved", updated_at: "2026-01-01T00:00:00Z" }), {
                status: 200, headers: { "X-Offline-Replay-Result": "saved" },
            }),
            async () => (await store.db.events.get(PK_TASK)).localStatus === "clean"],
    ])("records the answer of the server for %s", async (_label, write, answer, recorded) => {
        await write();
        await signIn(SAME);
        serverAnswers(answer);

        await sendAll();

        expect(await recorded()).toBe(true);
        expect(await readable()).toContain(VALUE);
    });

    // The purge after a withdrawn access must not spare own entries either.
    it("still removes its own entries when the server refuses the person", async () => {
        await store.saveClientBundle(person());
        await writeContact();
        await signIn(SAME);
        serverAnswers(() => new Response("", { status: 404 }));

        expect(await store.revalidateCachedClient(PK_CLIENT)).toBe("purged");

        expect((await rows()).events).toEqual([]);
    });

    it("still shows and discards the line of a lost entry", async () => {
        await queueForm();
        await writeTask();
        await pagesOf(X_AFTER_THE_END);
        expect(await store.listNotices()).toHaveLength(2);

        // The other account still learns nothing of it.
        await pagesOf(OTHER);
        const notices = await rows();
        expect(await store.listNotices()).toEqual([]);
        for (const row of notices.events) await store.discardNotice("events", row.pk).catch(() => {});
        for (const row of notices.queue) await store.discardNotice("queue", row.id).catch(() => {});
        expect(await rows()).toEqual(notices);

        await signIn(renamed(X_AFTER_THE_END));
        const lines = await store.listNotices();
        expect(lines).toHaveLength(2);
        for (const line of lines) await store.discardNotice(line.table, line.key);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("writes no content into the line of a lost entry", async () => {
        await queueForm();
        await writeTask();
        await pagesOf(X_AFTER_THE_END);

        const stored = await rows();
        expect([...stored.events, ...stored.queue].map((row) => row.data)).toEqual([undefined, undefined]);
        await window.crypto_session.clearSessionKey();
        expect(JSON.stringify(stored)).not.toContain(VALUE);
    });

    it.each(WAITING)("still opens nothing of %s for another account", async (_label, write) => {
        await store.saveClientBundle(person());
        await write();
        const before = await rows();
        const [row] = [...before.events, ...before.queue];
        const post = serverOf(OTHER);

        await pagesOf(OTHER);
        for (const act of [
            store.discardDeadEvent, store.discardOfflineEdit, store.retryDeadEvent,
            store.discardQueueEntry, store.retryQueueEntry, store.getQueuedForm,
        ]) {
            await Promise.resolve(act(row.pk || row.id)).catch(() => {});
        }

        expect(await rows()).toEqual(before);
        expect(await readable()).not.toContain(VALUE);
        expect(post).not.toHaveBeenCalled();
        expect((await counts()).toSend).toBe(false);
    });

    it.each([
        ["a form", queueForm],
        ["a task", writeTask],
        ["an edited task", editTask],
    ])("leaves %s as it is when the session belongs to somebody else by then", async (_label, write) => {
        await write();
        await write();
        await signIn(SAME);
        const before = await rows();
        // The session changes before the new key is stored: only the server sees it.
        const post = serverOf(OTHER);

        await sendAll();

        expect(post).toHaveBeenCalledTimes(1);
        expect(statedAccounts(post)).toEqual(["account-x-renamed"]);
        expect(await rows()).toEqual(before);
    });

    it.each([
        ["a form", queueForm, () => new Response("{}", { status: 422 })],
        ["a task", writeTask, () => new Response("{}", { status: 422 })],
    ])("never writes %s back with the key of somebody who signs in meanwhile", async (_label, write, answer) => {
        await write();
        await signIn(SAME);
        const before = await rows();
        vi.stubGlobal("fetch", vi.fn(async () => {
            await signIn(OTHER);
            return answer();
        }));

        await sendAll();

        expect(await rows()).toEqual(before);
    });

    // Nothing proves whose such an entry is: the key does not open it, and the
    // marks of both sides come from different server keys. It is kept, never
    // deleted, and no line claims a loss.
    it("keeps an entry whose key has ended as well", async () => {
        await queueForm();
        await writeTask();
        const before = await rows();

        await pagesOf(renamed(X_AFTER_THE_END));

        expect(await rows()).toEqual(before);
        expect(await store.listNotices()).toEqual([]);
    });
});

describe("entries that name no account", () => {
    it.each(WAITING)("keeps %s, whoever signs in", async (_label, write) => {
        await signIn(unnamed(X));
        await store.saveClientBundle(person());
        await write();
        const before = await rows();
        const content = ({ events, queue: requests }) => [...events, ...requests].map((row) => row.data);

        for (const account of [Y, X_AFTER_THE_END, unnamed(Y)]) await pagesOf(account);

        const after = await rows();
        expect(content(after)).toEqual(content(before));
        // Blocked for the automatic transfer, as before, and no line.
        expect([...after.events, ...after.queue]).toMatchObject([{ localStatus: "dead", keyRotated: true }]);
        expect((await openList()).notices).toEqual([]);
        await signIn(X);
        expect(await readable()).toContain(VALUE);
    });

    it("can be released and sent by the first account", async () => {
        await signIn(unnamed(X));
        await queueForm();
        await pagesOf(Y);
        const post = serverAnswers(saved);

        await signIn(X);
        await store.retryQueueEntry((await rows()).queue[0].id);
        await sendAll();

        expect(new URLSearchParams(post.mock.calls[0][1].body).get("title")).toBe(VALUE);
        // The entry names nobody, but the key that opens it does.
        expect(statedAccounts(post)).toEqual(["account-x"]);
    });

    it("states nobody as long as the page itself knows no account", async () => {
        await signIn(unnamed(X));
        await queueForm();
        const post = serverAnswers(saved);

        await sendAll();

        expect(statedAccounts(post)).toEqual([null]);
        expect(await store.hasUnsyncedData()).toBe(false);
    });

    it("is never saved over", async () => {
        const edit = (note) => window.offlineEdit.markEventModified(PK_EVENT, { note }, { expectedUpdatedAt: "t" });
        await signIn(unnamed(X));
        await edit(VALUE);
        await signIn(Y);

        await expect(edit("other")).rejects.toThrow();

        await signIn(X);
        expect(await readable()).toContain(VALUE);
    });
});

describe("several readers and writers", () => {
    it("keeps a new status change next to one that cannot be read", async () => {
        await signIn(unnamed(X));
        await queueStatus("done");
        await signIn(unnamed(Y));

        await queueStatus("open");

        const { queue: stored } = await rows();
        expect(stored).toHaveLength(2);
        expect(stored.filter((row) => row.keyRotated)).toHaveLength(1);
        expect((await store.listDecrypted("queue")).filter((row) => row.localStatus !== "dead")).toHaveLength(1);
    });

    it("leaves one status change when two are queued at the same time", async () => {
        await queueStatus("done");

        await Promise.all([queueStatus("open"), queueStatus("done")]);

        expect((await rows()).queue).toHaveLength(1);
    });

    it("sends the rest of the forms when one of them is discarded meanwhile", async () => {
        for (const title of ["first", "discarded", "last"]) await queue("/workitems/new/", { title });
        const sent = [];
        vi.stubGlobal("fetch", vi.fn(async (_url, { body }) => {
            sent.push(new URLSearchParams(body).get("title"));
            if (sent.length === 1) await store.discardQueueEntry((await rows()).queue[1].id);
            return saved();
        }));

        await window.offlineQueue.replayQueue();

        expect(sent).toEqual(["first", "last"]);
        expect(await store.db.queue.count()).toBe(0);
    });

    it("leaves one line per entry", async () => {
        await writeTask();
        await queueForm();
        await signIn(X_AFTER_THE_END);

        await Promise.all(["events", "events", "queue", "queue"].map((table) => store.listDecrypted(table)));

        expect((await openList()).notices).toHaveLength(2);
        expect([await store.db.events.count(), await store.db.queue.count()]).toEqual([1, 1]);
    });
});

// The key of the second account runs out while it decides: its mark is still
// stored, but the key opens nothing any more. Nothing proves then whose an
// entry with marks is, so nothing deletes or discards it.
function storedKeyChanges(change) {
    return new Promise((resolve, reject) => {
        const request = indexedDB.open("anlaufstelle-crypto", 1);
        request.onerror = () => reject(request.error);
        request.onsuccess = () => {
            const db = request.result;
            const tx = db.transaction(db.objectStoreNames[0], "readwrite");
            change(tx.objectStore(db.objectStoreNames[0]));
            tx.oncomplete = () => {
                db.close();
                resolve();
            };
            tx.onerror = () => reject(tx.error);
        };
    });
}
// No input for longer than the idle limit; no check has run since.
const idleLimitPasses = () => storedKeyChanges((meta) => meta.put({ key: "lastActivity", ts: Date.now() - 24 * 3600e3 }));
const lifetimePasses = () => storedKeyChanges((meta) => {
    const read = meta.get("sessionKey");
    read.onsuccess = () => meta.put({ ...read.result, createdAt: 1, checkedAt: 2, expiresAt: 3 });
});
const KEY_RUNS_OUT = [
    ["the idle limit passes", idleLimitPasses],
    ["the lifetime passes", lifetimePasses],
];
const KEY_GONE = [...KEY_RUNS_OUT, ["no key is left", () => window.crypto_session.clearSessionKey()]];
const refusesPerson = () => new Response("", { status: 404 });

describe("the key of the second account runs out while it decides", () => {
    it.each(KEY_RUNS_OUT)("keeps the entries of the first account when the server refuses the person and %s", async (_label, passes) => {
        await store.saveClientBundle(person());
        await writeContact();
        const before = (await rows()).events;
        await signIn(Y);
        await store.saveClientBundle(person());
        serverAnswers(async () => {
            await passes();
            return refusesPerson();
        });

        expect(await store.revalidateCachedClient(PK_CLIENT)).toBe("purged");

        expect(await store.db.clients.count()).toBe(0);
        expect((await rows()).events).toEqual(before);
        await signIn(X);
        expect(await readable()).toContain(VALUE);
    });

    it.each(KEY_RUNS_OUT)("keeps them as well when a whole round refreshes the persons and %s", async (_label, passes) => {
        await store.saveClientBundle(person());
        await writeContact();
        const before = (await rows()).events;
        await signIn(Y);
        serverAnswers(async () => {
            await passes();
            return refusesPerson();
        });

        await store.revalidateCachedClients();

        expect((await rows()).events).toEqual(before);
    });

    it.each(KEY_RUNS_OUT)("still removes its own entries when the server refuses the person and %s", async (_label, passes) => {
        await signIn(Y);
        await store.saveClientBundle(person());
        await writeContact();
        serverAnswers(async () => {
            await passes();
            return refusesPerson();
        });

        await store.revalidateCachedClient(PK_CLIENT);

        expect((await rows()).events).toEqual([]);
    });

    const DECISIONS = [
        ["discard an entry", () => refused(writeTask), (key) => store.discardDeadEvent(key)],
        ["discard a comparison", writeTask, (key) => store.discardOfflineEdit(key)],
        ["discard a form", queueForm, (key) => store.discardQueueEntry(key)],
        ["release a form", queueForm, (key) => store.retryQueueEntry(key)],
    ];
    it.each(KEY_GONE.flatMap(([gone, end]) => DECISIONS.map(([label, write, act]) => [label, gone, write, act, end])))(
        "lets a page of the first account not %s once the second signed in and %s",
        async (_label, _gone, write, act, end) => {
            await write();
            const before = await rows();
            const [row] = [...before.events, ...before.queue];
            await signIn(Y);
            await end();

            await Promise.resolve(act(row.pk || row.id)).catch(() => {});

            expect(await rows()).toEqual(before);
            await signIn(X);
            expect(await readable()).toContain(VALUE);
        },
    );

    it.each(KEY_GONE)("exports no text of the first account once the second signed in and %s", async (_label, end) => {
        await refused(writeTask);
        const list = await openList();
        vi.stubGlobal("confirm", () => true);
        const createFile = vi.fn(() => "blob:synthetic");
        Object.assign(URL, { createObjectURL: createFile, revokeObjectURL: () => {} });
        vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
        await signIn(Y);
        await end();

        await list.exportNote(list.deadEvents[0]);

        expect([createFile.mock.calls.length, list.feedback]).toEqual([0, "Failed"]);
    });
});

describe("a refusal of the person without any key", () => {
    // A record view compares its copy with the server without asking for the key first.
    it("keeps the entries of another account", async () => {
        await store.saveClientBundle(person());
        await writeContact();
        const before = (await rows()).events;
        await signIn(Y);
        await window.crypto_session.clearSessionKey();
        serverAnswers(refusesPerson);

        expect(await store.revalidateCachedClient(PK_CLIENT, { storedOnly: true })).toBe("purged");

        expect(await store.db.clients.count()).toBe(0);
        expect((await rows()).events).toEqual(before);
        await signIn(X);
        expect(await readable()).toContain(VALUE);
    });

    it("still removes entries that name no account, as before", async () => {
        await signIn(unnamed(X));
        await store.saveClientBundle(person());
        await writeContact();
        await window.crypto_session.clearSessionKey();
        serverAnswers(refusesPerson);

        await store.revalidateCachedClient(PK_CLIENT);

        expect((await rows()).events).toEqual([]);
    });
});

describe("a sign-in of the first account while the second decides", () => {
    it("keeps the entries of the first account when the refusal of the person answers the second", async () => {
        await store.saveClientBundle(person());
        await writeContact();
        const before = (await rows()).events;
        await signIn(Y);
        await store.saveClientBundle(person());
        serverAnswers(async () => {
            await signIn(X);
            return refusesPerson();
        });

        await store.revalidateCachedClient(PK_CLIENT);

        expect((await rows()).events).toEqual(before);
        expect(await readable()).toContain(VALUE);
    });

    it("keeps the status change of the first account when the second replaces its own", async () => {
        await queueStatus("done");
        const [first] = (await rows()).queue;
        await signIn(Y);
        // The new status change is encrypted with the key of the second account;
        // the first signs in before the waiting ones are replaced.
        const encrypt = window.crypto.subtle.encrypt.bind(window.crypto.subtle);
        let signedIn = false;
        vi.spyOn(window.crypto.subtle, "encrypt").mockImplementation(async (...args) => {
            const sealed = await encrypt(...args);
            if (!signedIn) {
                signedIn = true;
                await signIn(X);
            }
            return sealed;
        });

        await queueStatus("open");

        const { queue: stored } = await rows();
        expect(stored).toHaveLength(2);
        expect(stored.find((row) => row.id === first.id)).toEqual(first);
    });
});
