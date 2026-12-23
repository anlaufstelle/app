// Refs #3316: a local task without a server counterpart has no server marker
// for its assignee. Whether the facility may name the assignee then follows
// the server's roster; without that evidence the offline inbox finds the task
// by no assignee id. Covered: a task edited offline that the server completed
// meanwhile, a personless task, and a task whose person copy is gone.
import Dexie from "dexie";
import { beforeAll, beforeEach, expect, it, vi } from "vitest";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const components = {};
let store;

const PASSPHRASE = "correct horse battery";
const SALT = "c2FsdHNhbHRzYWx0";
const PK = "11111111-1111-4111-8111-111111111111";
const GONE_PERSON = "22222222-2222-4222-8222-222222222222";
const KEPT = "44444444-4444-4444-8444-444444444444";
const COMPLETED = "55555555-5555-4555-8555-555555555555";
const CREATED = "66666666-6666-4666-8666-666666666666";
const PERSONLESS = "77777777-7777-4777-8777-777777777777";
const ORPHANED = "88888888-8888-4888-8888-888888888888";
const HIDDEN = "41";
const VISIBLE = "7";

beforeAll(async () => {
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    window.Alpine = {
        data: (name, factory) => { components[name] = factory; },
        addInitSelector: vi.fn(),
        directive: vi.fn(),
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await importOfflineStoreModules();
    store = window.offlineStore;
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-create.js");
    await import("../../src/static/js/offline-workitem-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(async () => {
    await window.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    await store.purgeAll();
    window.offlineStore = store;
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

function personBundle(workitems) {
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

function localTask(pk, clientPk, assignee, localStatus) {
    return {
        pk,
        clientPk,
        localStatus,
        data: { kind: "workitem", formData: { title: "Task", assigned_to: assignee }, canEdit: true },
    };
}

function facilityBundle() {
    return {
        schema_version: 2,
        features: ["clients", "workitems"],
        navigation: { client_modules: true },
        assignable_users: [{ pk: VISIBLE, name: "Team" }],
        user_pk: "9",
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        ttl: 3600,
    };
}

async function storeTasks() {
    await store.saveFacilityBundle(facilityBundle());
    await store.saveClientBundle(personBundle([serverTask(KEPT), serverTask(COMPLETED)]));
    // The form keeps the hidden assignee of a task edited only in its title.
    await store.saveOfflineEdit(localTask(COMPLETED, PK, HIDDEN, "modified"));
    await store.saveOfflineEdit(localTask(CREATED, PK, VISIBLE, "new"));
    await store.saveOfflineEdit(localTask(PERSONLESS, "", HIDDEN, "new"));
    await store.saveOfflineEdit(localTask(ORPHANED, GONE_PERSON, HIDDEN, "modified"));
    // A second server copy: meanwhile someone completed the edited task.
    await store.saveClientBundle(personBundle([serverTask(KEPT)]));
}

async function found(query) {
    window.history.replaceState(null, "", "/workitems/" + query);
    const list = components.offlineWorkItemList();
    await list.load();
    expect(list.failed).toBe(false);
    return list.filteredTasks.map((task) => task.pk).sort();
}

it("marks every local assignee by the roster", async () => {
    await storeTasks();

    const tasks = Object.fromEntries(
        (await store.listOfflineWorkItemsAggregated()).map((task) => [
            task.pk,
            [task.assigned_to_pk, task.assigned_to_visible],
        ])
    );

    expect(tasks).toEqual({
        [KEPT]: [HIDDEN, false],
        [COMPLETED]: [HIDDEN, false],
        [CREATED]: [VISIBLE, true],
        [PERSONLESS]: [HIDDEN, false],
        [ORPHANED]: [HIDDEN, false],
    });
});

it("finds no local task by the id of a hidden assignee", async () => {
    await storeTasks();

    expect(await found("?assigned_to=" + HIDDEN)).toEqual([]);
    expect(await found("?assigned_to=" + VISIBLE)).toEqual([CREATED]);
    expect(await found("?assigned_to=all")).toEqual([KEPT, COMPLETED, CREATED, PERSONLESS, ORPHANED].sort());
});

it("finds no local task by an assignee id without a roster", async () => {
    await store.saveOfflineEdit(localTask(PERSONLESS, "", VISIBLE, "new"));

    const [task] = await store.listOfflineWorkItemsAggregated();
    expect([task.pk, task.assigned_to_visible]).toEqual([PERSONLESS, false]);
});

const older = new Date(Date.now() - 3600_000).toISOString();
const newer = new Date(Date.now() - 1800_000).toISOString();
const team = [{ pk: VISIBLE, name: "Team" }];
const expired = { generated_at: newer, expires_at: new Date(Date.now() - 1000).toISOString() };

it.each([
    ["newer facility adds the account", older, [], { generated_at: newer, assignable_users: team }, true],
    ["newer facility drops the account", older, team, { generated_at: newer, assignable_users: [] }, false],
    ["newer person adds the account", newer, team, { generated_at: older, assignable_users: [] }, true],
    ["newer person drops the account", newer, [], { generated_at: older, assignable_users: team }, false],
    ["equal times, only person names it", newer, team, { generated_at: newer, assignable_users: [] }, false],
    // Refs #3330: at an equal server time the list stored last decides, never the intersection.
    ["equal times, only facility names it", newer, [], { generated_at: newer, assignable_users: team }, true],
    ["equal times, both name it", newer, team, { generated_at: newer, assignable_users: team }, true],
    ["missing person time", undefined, team, { generated_at: newer, assignable_users: [] }, false],
    ["invalid facility time", older, team, { generated_at: "invalid", assignable_users: [] }, false],
    ["unknown times, both name it", "invalid", team, { generated_at: undefined, assignable_users: team }, true],
    ["no facility copy", older, team, null, true],
    ["no facility roster", older, team, { generated_at: newer, assignable_users: undefined }, true],
    ["no person roster", newer, undefined, { generated_at: older, assignable_users: team }, true],
    // Refs #3330: once the latest list ran out, an older one does not name the account again.
    ["expired facility drops the account", older, team, { ...expired, assignable_users: [] }, false],
    ["expired facility adds the account", older, [], { ...expired, assignable_users: team }, false],
])("filters local and reassigned tasks in both views: %s", async (_, personTime, users, facility, visible) => {
    await store.saveClientBundle({
        ...personBundle([serverTask(KEPT)]),
        generated_at: personTime,
        assignable_users: users,
    });
    if (facility) await store.saveFacilityBundle({ ...facilityBundle(), ...facility });
    await store.saveOfflineEdit(localTask(CREATED, PK, VISIBLE, "new"));
    await store.saveOfflineEdit(localTask(KEPT, PK, VISIBLE, "modified"));

    const { workitems } = await store.getOfflineClient(PK);
    expect.soft(Object.fromEntries(workitems.map(task => [task.pk, task.assigned_to_visible]))).toEqual({
        [KEPT]: visible,
        [CREATED]: visible,
    });
    expect(await found("?assigned_to=" + VISIBLE)).toEqual(visible ? [KEPT, CREATED] : []);
    expect(await found("?assigned_to=all")).toEqual([KEPT, CREATED]);
});

it("keeps an unchanged assignee hidden even when a newer facility roster names it", async () => {
    await store.saveClientBundle({ ...personBundle([serverTask(KEPT)]), generated_at: older });
    await store.saveFacilityBundle({
        ...facilityBundle(),
        generated_at: newer,
        assignable_users: [{ pk: HIDDEN, name: "New" }],
    });
    await store.saveOfflineEdit(localTask(KEPT, PK, HIDDEN, "modified"));

    expect((await store.getOfflineClient(PK)).workitems[0].assigned_to_visible).toBe(false);
    expect(await found("?assigned_to=" + HIDDEN)).toEqual([]);
    expect(await found("?assigned_to=all")).toEqual([KEPT]);
});

it.each([
    ["personless", PERSONLESS, "", "new"],
    ["orphaned", ORPHANED, GONE_PERSON, "modified"],
])("uses the latest list of accounts for %s tasks", async (_, pk, clientPk, status) => {
    // Refs #3330: the younger person copy decides, although the task has no person.
    await store.saveFacilityBundle({ ...facilityBundle(), generated_at: older });
    await store.saveClientBundle({
        ...personBundle([]),
        generated_at: newer,
        assignable_users: [{ pk: HIDDEN, name: "Other" }],
    });
    await store.saveOfflineEdit(localTask(pk, clientPk, VISIBLE, status));
    expect(await found("?assigned_to=" + VISIBLE)).toEqual([]);

    await store.saveOfflineEdit(localTask(pk, clientPk, HIDDEN, status));
    expect(await found("?assigned_to=" + HIDDEN)).toEqual([pk]);
    expect(await found("?assigned_to=all")).toEqual([pk]);
});
