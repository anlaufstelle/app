// Refs #3330: a local edit replaces the server's record of the event in the
// offline store. When the server refuses the edit and the person discards it,
// the server's record has to come back, although nothing changed on the server
// and it answers the stored ETag with HTTP 304.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
    closeBrowser, fillStorage, HOUR, mount, ONLY_VISIBLE, openPage, PERSON, personCopy, reply, resetBrowser,
} from "./_offline_tabs.mjs";

const EVENT = "22222222-2222-4222-8222-222222222222";
const OTHER_EVENT = "77777777-7777-4777-8777-777777777777";
const STAMP = "2026-12-01T09:00:00+00:00";
const ETAG = '"unchanged"';

beforeEach(resetBrowser);
afterEach(closeBrowser);

const serverEvent = (pk, note) => ({
    pk, occurred_at: STAMP, created_at: STAMP, updated_at: STAMP, can_edit: true, data_fields: { note },
});

// The server keeps its state: it refuses the edit and confirms a known ETag.
function connect(w, refusal) {
    const copy = personCopy(w, {
        at: Date.now() - HOUR, users: ONLY_VISIBLE, tasks: [],
        events: [serverEvent(EVENT, "server"), serverEvent(OTHER_EVENT, "other")],
    });
    w.fetch.mockImplementation(async (url, options = {}) => {
        const path = String(url);
        if (path.includes("/revocations/")) {
            return reply(200, { revocations: [], server_time: new Date().toISOString(), retention_seconds: 345600 });
        }
        if (path.includes("/bundle/client/")) {
            return options.headers?.["If-None-Match"] === ETAG ? reply(304, null, ETAG) : reply(200, copy, ETAG);
        }
        if (path.includes("/bundle/facility/")) return reply(429);
        if (path.includes("/csrf/")) return reply(200, { csrf_token: "token" });
        if (path.includes(`/events/${EVENT}/edit/`)) return reply(refusal.status, refusal.body);
        return reply(404);
    });
    return copy;
}

const REFUSALS = [
    { status: 400, body: { error: "invalid", errors: { note: [{ message: "refused", code: "invalid" }] } } },
    { status: 422, body: { error: "invalid", errors: { note: [{ message: "refused", code: "invalid" }] } } },
];

async function refusedEdit(w, refusal) {
    await w.offlineStore.saveClientBundle(connect(w, refusal), ETAG);
    await w.offlineEdit.markEventModified(EVENT, { note: "local" }, { clientPk: PERSON, expectedUpdatedAt: STAMP });
    await w.offlineEdit.markEventModified(OTHER_EVENT, { note: "unsent" }, { clientPk: PERSON, expectedUpdatedAt: STAMP });
    await w.offlineStore.markEventDead(EVENT, "invalid", JSON.stringify({ note: ["invalid"] }));
    // The sync that brought the refusal also asked for the person: unchanged.
    expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");
}

const notes = async (w) => Object.fromEntries(
    (await w.offlineStore.getOfflineClient(PERSON)).events.map((event) => [event.pk, event.data_fields.note]),
);

describe.each(REFUSALS)("an edit refused with HTTP $status and discarded", (refusal) => {
    it("the next sync restores the server's record", async () => {
        const w = await openPage("/offline/conflicts/");
        await refusedEdit(w, refusal);
        await w.offlineStore.discardDeadEvent(EVENT);
        await w.offlineStore.revalidateCachedClient(PERSON);
        expect(await notes(w)).toEqual({ [EVENT]: "server", [OTHER_EVENT]: "unsent" });
    });

    it("discarding in the conflict list fetches the record at once and keeps other drafts", async () => {
        const w = await openPage("/offline/conflicts/");
        await refusedEdit(w, refusal);
        w.confirm = () => true;
        const list = await mount(w, "conflictList");
        await list.discardDeadEvent(EVENT);
        await vi.waitFor(async () => expect((await notes(w))[EVENT]).toBe("server"), { timeout: 1500 }).catch(() => {});
        expect(await notes(w)).toEqual({ [EVENT]: "server", [OTHER_EVENT]: "unsent" });
    });
});

// Dropping the ETag of the person copy is a write. Where it cannot be stored,
// the entry goes all the same: it must not wait to be sent or discarded again.
describe("on a device without free storage", () => {
    const unsent = async (w) => (await w.offlineStore.db.events.toArray())
        .filter((row) => row.localStatus && row.localStatus !== "clean").map((row) => row.pk);

    it("a discarded edit goes and other drafts stay", async () => {
        const w = await openPage("/offline/conflicts/");
        await refusedEdit(w, REFUSALS[0]);
        const free = fillStorage(w);
        await w.offlineStore.discardDeadEvent(EVENT);
        free();
        expect(await unsent(w)).toEqual([OTHER_EVENT]);
    });

    it("an edit the server took goes after it was sent", async () => {
        const w = await openPage("/offline/conflicts/");
        await refusedEdit(w, REFUSALS[0]);
        const free = fillStorage(w);
        expect(await w.offlineStore.clearOfflineEdit(OTHER_EVENT)).toBe(PERSON);
        free();
        expect(await unsent(w)).toEqual([EVENT]);
    });
});

it("keeping the server's version in a conflict fetches the server's record at once", async () => {
    const w = await openPage(`/offline/conflicts/${EVENT}/`);
    const copy = connect(w, REFUSALS[1]);
    // Another person changed the event after this copy was stored.
    await w.offlineStore.saveClientBundle({ ...copy, events: [serverEvent(EVENT, "before")] }, '"before"');
    await w.offlineEdit.markEventModified(EVENT, { note: "local" }, { clientPk: PERSON, expectedUpdatedAt: STAMP });
    await w.offlineStore.saveConflictState(EVENT, { data_json: { note: "server" }, updated_at: STAMP });
    expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");
    const resolver = await mount(w, "conflictResolver", { eventPk: EVENT });
    expect(resolver.error).toBe("");
    await resolver.keepServer();
    expect(resolver.resolved).toBe(true);
    await vi.waitFor(async () => expect((await notes(w))[EVENT]).toBe("server"), { timeout: 1500 }).catch(() => {});
    expect((await notes(w))[EVENT]).toBe("server");
});
