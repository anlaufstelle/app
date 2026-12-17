// Refs #3316: the stored task list carries the server's marker for an
// assignee the facility may not name; a task reassigned offline counts as
// visible, because the roster offers only accounts the facility may name.
import Dexie from "dexie";
import { beforeAll, beforeEach, expect, it } from "vitest";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

let store;

const PASSPHRASE = "correct horse battery";
const SALT = "c2FsdHNhbHRzYWx0";
const PK = "11111111-1111-4111-8111-111111111111";
const KEPT = "44444444-4444-4444-8444-444444444444";
const MOVED = "55555555-5555-4555-8555-555555555555";
const HIDDEN = "41";
const VISIBLE = "7";

beforeAll(async () => {
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await importOfflineStoreModules();
    store = window.offlineStore;
});

beforeEach(async () => {
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await store.purgeAll();
});

function serverTask(pk) {
    return {
        pk,
        title: "Task",
        status: "open",
        priority: "normal",
        item_type: "task",
        assigned_to_pk: HIDDEN,
        assigned_to_visible: false,
        can_edit: true,
        can_change_status: true,
        updated_at: "2026-12-01T09:00:00+00:00",
    };
}

function localEdit(pk, assignee) {
    return {
        pk,
        clientPk: PK,
        localStatus: "modified",
        data: { kind: "workitem", formData: { title: "Task", assigned_to: assignee }, canEdit: true },
    };
}

it("keeps the marker of an unchanged assignee and clears it for a new one", async () => {
    await store.saveClientBundle({
        client: { pk: PK, pseudonym: "Falke", is_active: true, last_contact: null },
        cases: [],
        events: [],
        workitems: [serverTask(KEPT), serverTask(MOVED)],
        document_types: [],
        assignable_users: [{ pk: VISIBLE, name: "Team" }],
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
    });
    await store.saveOfflineEdit(localEdit(KEPT, HIDDEN));
    await store.saveOfflineEdit(localEdit(MOVED, VISIBLE));

    const tasks = Object.fromEntries(
        (await store.listOfflineWorkItemsAggregated()).map((task) => [
            task.pk,
            [task.assigned_to_pk, task.assigned_to_visible, task.localStatus],
        ])
    );

    expect(tasks).toEqual({
        [KEPT]: [HIDDEN, false, "modified"],
        [MOVED]: [VISIBLE, true, "modified"],
    });
});

function bundleWith(workitems) {
    return {
        client: { pk: PK, pseudonym: "Falke", is_active: true, last_contact: null },
        cases: [],
        events: [],
        workitems,
        document_types: [],
        assignable_users: [{ pk: VISIBLE, name: "Team" }],
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
    };
}

it("keeps a hidden local assignee hidden after the server assigned someone else", async () => {
    const GONE = "99";
    await store.saveClientBundle(bundleWith([serverTask(KEPT), serverTask(MOVED)]));
    // The form keeps the hidden assignee of a task edited only in its title.
    await store.saveOfflineEdit(localEdit(KEPT, HIDDEN));
    // An account picked from an earlier roster that the facility may no longer name.
    await store.saveOfflineEdit(localEdit(MOVED, GONE));
    // A second server copy: meanwhile the task went to an account the facility may name.
    const reassigned = Object.assign(serverTask(KEPT), { assigned_to_pk: VISIBLE, assigned_to_visible: true });
    const moved = Object.assign(serverTask(MOVED), { assigned_to_pk: VISIBLE, assigned_to_visible: true });
    await store.saveClientBundle(bundleWith([reassigned, moved]));

    const tasks = Object.fromEntries(
        (await store.listOfflineWorkItemsAggregated()).map((task) => [
            task.pk,
            [task.assigned_to_pk, task.assigned_to_visible, task.localStatus],
        ])
    );

    expect(tasks).toEqual({
        [KEPT]: [HIDDEN, false, "modified"],
        [MOVED]: [GONE, false, "modified"],
    });
});
