// Resolving a conflict sends exactly the inputs of the edit form (Refs #3352).
//
// The merge view also shows the status of a task and the stored files of a
// contact. Neither is an input of the edit form, and the server refuses a
// filled value it has no field for. The bodies recorded in conflict_replay.json
// are the ones the server tests post
// (src/tests/offline/test_offline_removed_fields.py). Real store, real crypto
// and the real replay; only the network and the revocation check are replaced.
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const RECORDED = JSON.parse(readFileSync("src/tests/data/conflict_replay.json", "utf8"));
const PK = "11111111-1111-4111-8111-111111111111";
const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const URLS = { task: `/workitems/${PK}/edit/`, contact: `/events/${PK}/edit/` };

let factory;
let answer;

const saved = () => ({
    redirected: false,
    status: 200,
    headers: new Headers({ "X-Offline-Replay-Result": "saved" }),
    json: async () => ({}),
});
const refused = () => ({
    redirected: false,
    status: 422,
    headers: new Headers(),
    json: async () => ({ error: "invalid", errors: { title: [{ message: "", code: "field_unavailable" }] } }),
});

beforeEach(async () => {
    vi.resetModules();
    delete window.offlineStore;
    delete window.offlineEdit;
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: true });
    window.csrfUtils = { fromMeta: () => "csrf-token", refresh: async () => "csrf-token" };
    window.Alpine = {
        data: (name, build) => {
            if (name === "conflictResolver") factory = build;
        },
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await importOfflineStoreModules();
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/conflict-resolver.js");
    document.dispatchEvent(new Event("alpine:init"));
    window.offlineStore.isRevocationPending = async () => false;
    window.offlineStore.applyClientRevocations = async () => ({ status: "ok" });
    window.syncOrchestrator = undefined;
    answer = saved;
    window.fetch = vi.fn(async () => answer());
    globalThis.fetch = window.fetch;
});

afterEach(async () => {
    await window.offlineStore.db.delete();
});

function draftRecord(kind, localStatus, formData) {
    return {
        pk: PK,
        clientPk: PK_CLIENT,
        occurredAt: "",
        localStatus,
        data: {
            ...(kind === "task" ? { kind: "workitem" } : {}),
            formData,
            expectedUpdatedAt: localStatus === "conflict" ? "2026-10-09T09:00:00+00:00" : RECORDED.updated_at,
            serverState: RECORDED[kind].server_state,
        },
    };
}

async function openConflict(kind, formData = RECORDED[kind].draft) {
    await window.offlineStore.saveOfflineEdit(draftRecord(kind, "conflict", formData));
    const component = factory();
    component.eventPk = PK;
    await component.load();
    expect(component.error).toBe("");
    return component;
}

async function resolve(component, kind, choice) {
    if (choice === "local") return component.keepLocal();
    const fromServer = (row) => choice === "server" || RECORDED[kind].mixed.includes(row.key);
    for (const row of component.diffRows) row.choice = fromServer(row) ? "server" : "local";
    return component.keepMerged();
}

function sentBody() {
    expect(window.fetch).toHaveBeenCalledTimes(1);
    const [url, options] = window.fetch.mock.calls[0];
    return { url, inputs: [...new URLSearchParams(options.body)] };
}

const byName = (inputs) => [...inputs].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));

describe.each(["task", "contact"])("conflict of a %s", (kind) => {
    it.each(["server", "local", "mixed"])("sends the recorded inputs for the choice %s", async (choice) => {
        const component = await openConflict(kind);
        await resolve(component, kind, choice);

        const sent = sentBody();
        expect(sent.url).toBe(URLS[kind]);
        expect(byName(sent.inputs)).toEqual(byName(RECORDED[kind].sent[choice]));
        expect(component.resolved).toBe(true);
    });

    it("keeps what is only shown out of the stored draft", async () => {
        // A refused draft stays on the device; its values are listed and exported there.
        answer = refused;
        const component = await openConflict(kind);
        await resolve(component, kind, "server");

        const { data, localStatus } = await window.offlineStore.getOfflineEvent(PK);
        expect(localStatus).toBe("dead");
        expect(data.formData).not.toHaveProperty("status");
        expect(data.formData).not.toHaveProperty("scan");
        expect(data.formData).toHaveProperty(kind === "task" ? "title" : "note");
    });

    it("leaves out what older scripts stored in a merged draft", async () => {
        const { server_state: serverState, draft, sent } = RECORDED[kind];
        const shown = kind === "task" ? { status: serverState.status } : { scan: serverState.data_json.scan };
        const record = draftRecord(kind, "modified", { ...draft, ...shown });
        await window.offlineStore.saveOfflineEdit(record);

        expect((await window.offlineEdit.replayModifiedEvent(record)).status).toBe("synced");

        expect(byName(sentBody().inputs)).toEqual(byName(sent.local));
    });
});

it("still shows the status and the stored file for comparison", async () => {
    const task = await openConflict("task");
    expect(task.diffRows.find((row) => row.key === "status").serverFmt).toBe("in_progress");
    const contact = await openConflict("contact");
    expect(contact.diffRows.map((row) => row.key)).toContain("scan");
});

it("sends a documentation field named status with a new task", async () => {
    // Only an edit carries the task's own status; in a new task the key is a field of the type.
    const formData = { ...RECORDED.task.draft, document_type: "type", status: "waiting" };
    await window.offlineEdit.markWorkItemNew("", formData, { pk: PK });

    await window.offlineEdit.replayModifiedEvent(await window.offlineStore.getOfflineEvent(PK));

    expect(sentBody()).toMatchObject({ url: "/workitems/new/" });
    expect(sentBody().inputs).toContainEqual(["status", "waiting"]);
});
