// Refs #3330: an account that became a system account is named by no offline
// view as soon as any stored server copy says so. Person copies and the
// facility copy are fetched one after the other and either request can fail,
// so one of them may still carry the old list of accounts.
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
    BOTH, closeBrowser, CURRENT_ASSIGNMENT, facilityCopy, fillStorage, HIDDEN, HIDDEN_NAME, HOUR, ME, mount, ONLY_VISIBLE,
    openPage, PASSPHRASE, PERSON, personCopy, reply, resetBrowser, SALT, serverTask, settle, TASK, VISIBLE, VISIBLE_NAME,
} from "./_offline_tabs.mjs";

const EDIT = `/workitems/${TASK}/edit/`;
const DOSSIER = `/clients/${PERSON}/`;

beforeEach(resetBrowser);
afterEach(closeBrowser);

const names = (users) => users.map((user) => user.name);

// Before the promotion both copies name the account and the task shows it.
async function storeOldCopies(w, now) {
    await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - 2 * HOUR, users: BOTH }), '"facility-old"');
    await w.offlineStore.saveClientBundle(
        personCopy(w, { at: now - 2 * HOUR, users: BOTH, tasks: [serverTask({ assigned_to_visible: true })] }), '"person-old"',
    );
}

// The sync after the promotion: one copy is replaced, the request for the other one is refused.
async function syncPersonOnly(w, now) {
    w.fetch.mockResolvedValueOnce(reply(200, personCopy(w, { at: now, users: ONLY_VISIBLE }), '"person-new"'));
    expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");
    w.fetch.mockResolvedValueOnce(reply(429));
    expect(await w.offlineStore.revalidateCachedFacility()).toBe("ratelimited");
}

async function syncFacilityOnly(w, now) {
    w.fetch.mockResolvedValueOnce(reply(429));
    expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("ratelimited");
    w.fetch.mockResolvedValueOnce(reply(200, facilityCopy({ at: now, users: ONLY_VISIBLE }), '"facility-new"'));
    expect(await w.offlineStore.revalidateCachedFacility()).toBe("refreshed");
}

const SYNCS = [["only the person copy is new", syncPersonOnly], ["only the facility copy is new", syncFacilityOnly]];

function announceSync(w) {
    w.dispatchEvent(new w.CustomEvent("offline-sync-finished", { detail: { facilityRevalidation: "ratelimited" } }));
    w.syncOrchestrator.broadcast({ type: "sync-finished", facilityRevalidation: "ratelimited" });
}

describe.each(SYNCS)("after a promotion, %s", (_label, sync) => {
    it("the task filter does not offer the account", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await storeOldCopies(w, now);
        const list = await mount(w, "offlineWorkItemList");
        expect(names(list.assignableUsers)).toContain(HIDDEN_NAME);
        await sync(w, now);
        announceSync(w);
        await settle();
        expect(names(list.assignableUsers)).toEqual(names(ONLY_VISIBLE));
        const reopened = await mount(w, "offlineWorkItemList");
        expect(names(reopened.assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("a chosen filter finds no task of the account any more", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/?assigned_to=" + HIDDEN);
        await storeOldCopies(w, now);
        const list = await mount(w, "offlineWorkItemList");
        expect(list.filteredTasks).toHaveLength(1);
        await sync(w, now);
        announceSync(w);
        await settle();
        expect(list.filteredTasks).toEqual([]);
        expect(list.workitems).toHaveLength(1);
    });

    it("a new task cannot be assigned to the account", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/new/");
        await storeOldCopies(w, now);
        await sync(w, now);
        const form = await mount(w, "offlineWorkItemCreate");
        expect(names(form.assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("the edit form keeps the assignment without its name", async () => {
        const now = Date.now();
        const w = await openPage(EDIT);
        await storeOldCopies(w, now);
        await sync(w, now);
        const form = await mount(w, "offlineWorkItemCreate");
        expect(form.wiValues.assigned_to).toBe(HIDDEN);
        expect(names(form.assignableUsers)).toEqual([...names(ONLY_VISIBLE), CURRENT_ASSIGNMENT]);
    });

    it.each(["same tab", "other tab"])("the open record and its form drop the name and keep the draft (%s)", async (where) => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        const syncing = where === "same tab" ? w : await openPage("/");
        await storeOldCopies(w, now);
        const record = await mount(w, "offlineClientView", { pk: PERSON });
        expect(record.data.workitems[0].assigned_to_name).toBe(HIDDEN_NAME);
        record.startEditWorkItem(record.data.workitems[0]);
        record.wiValues.title = "Unsent draft";
        await sync(syncing, now);
        announceSync(syncing);
        await settle();
        expect(record.available).toBe(true);
        expect(record.data.workitems[0].assigned_to_name).not.toBe(HIDDEN_NAME);
        expect(names(record.assignableUsers)).not.toContain(HIDDEN_NAME);
        expect(record.wiValues.title).toBe("Unsent draft");
        expect(record.data.workitems[0].editing).toBe(true);
    });

    it("a confirmation of the older copy with HTTP 304 does not bring the name back", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await storeOldCopies(w, now);
        await sync(w, now);
        w.fetch.mockResolvedValue(reply(304));
        expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");
        expect(await w.offlineStore.revalidateCachedFacility()).toBe("not-modified");
        const list = await mount(w, "offlineWorkItemList");
        const record = await mount(w, "offlineClientView", { pk: PERSON });
        expect(names(list.assignableUsers)).not.toContain(HIDDEN_NAME);
        expect(names(record.assignableUsers)).not.toContain(HIDDEN_NAME);
        expect(record.data.workitems[0].assigned_to_name).not.toBe(HIDDEN_NAME);
    });
});

describe("the newer copy is gone", () => {
    it.each(["removed", "unreadable", "expired"])("an older facility copy does not name the account again (person copy %s)", async (how) => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await storeOldCopies(w, now);
        await syncPersonOnly(w, now);
        if (how === "removed") {
            await w.offlineStore.removeOfflineClient(PERSON);
        } else if (how === "unreadable") {
            const row = await w.offlineStore.db.clients.get(PERSON);
            row.data.ct = row.data.ct.slice(0, 16);
            await w.offlineStore.db.clients.put(row);
        } else {
            // A copy that names nobody new, but whose own 48 hours are over.
            const expired = personCopy(w, { at: now, users: ONLY_VISIBLE });
            await w.offlineStore.saveClientBundle({ ...expired, expires_at: new Date(now - 1000).toISOString() }, '"expired"');
        }
        const list = await mount(w, "offlineWorkItemList");
        expect(names(list.assignableUsers)).not.toContain(HIDDEN_NAME);
        const form = await mount(w, "offlineWorkItemCreate");
        expect(names(form.assignableUsers)).not.toContain(HIDDEN_NAME);
    });
});

describe("copies made within one millisecond", () => {
    it.each([
        ["the later person copy adds the account", "123456", ONLY_VISIBLE, "123999", BOTH, true],
        ["the later facility copy adds the account", "123999", BOTH, "123456", ONLY_VISIBLE, true],
        ["the later person copy leaves the account out", "123456", BOTH, "123999", ONLY_VISIBLE, false],
        ["the later facility copy leaves the account out", "123999", ONLY_VISIBLE, "123456", BOTH, false],
    ])("%s", async (_label, facilityMicros, facilityUsers, personMicros, personUsers, expected) => {
        const w = await openPage("/workitems/?assigned_to=" + HIDDEN);
        const second = new Date(Date.now() - HOUR).toISOString().slice(0, 19);
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: `${second}.${facilityMicros}+00:00`, users: facilityUsers }));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: `${second}.${personMicros}+00:00`, users: personUsers, tasks: [] }));
        await w.offlineStore.saveOfflineEdit({
            pk: TASK, clientPk: PERSON, localStatus: "new",
            data: { kind: "workitem", formData: { title: "Local task", assigned_to: HIDDEN }, canEdit: true },
        });
        const list = await mount(w, "offlineWorkItemList");
        expect(list.filteredTasks.map((task) => task.pk)).toEqual(expected ? [TASK] : []);
    });
});

describe("the shared list of accounts", () => {
    const stored = (w) => w.offlineStore.db.facility.get("roster");

    it("goes when its 48 hours are over and leaves nobody nameable", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - 49 * HOUR, users: BOTH }));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - 50 * HOUR, users: BOTH }));
        expect(await stored(w)).toBeTruthy();
        await w.offlineStore.purgeExpired();
        expect(await stored(w)).toBeUndefined();
        const list = await mount(w, "offlineWorkItemList");
        expect(list.assignableUsers).toEqual([]);
    });

    it("stays while it is valid", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await storeOldCopies(w, now);
        await w.offlineStore.purgeExpired();
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(BOTH));
    });

    it("goes with the sign-out", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await storeOldCopies(w, now);
        await w.offlineStore.purgeAll();
        expect(await stored(w)).toBeUndefined();
    });

    it.each([401, 404, 410])("goes with a facility copy refused with HTTP %s until a fetch succeeds", async (status) => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        await storeOldCopies(w, now);
        w.fetch.mockResolvedValueOnce(reply(status));
        expect(await w.offlineStore.revalidateCachedFacility()).toBe("purged");
        expect(await stored(w)).toBeUndefined();
        expect((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers).toEqual([]);
        w.fetch.mockResolvedValueOnce(reply(200, personCopy(w, { at: now, users: ONLY_VISIBLE }), '"person-new"'));
        expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("refreshed");
        expect(names((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("is not replaced by an older copy stored later", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: ONLY_VISIBLE }));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: BOTH }));
        expect(names((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers)).toEqual(names(ONLY_VISIBLE));
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("takes the list of a facility copy written before the shared list until a newer copy is stored", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE }));
        await asLeftByEarlierVersion(w);
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(ONLY_VISIBLE));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now, users: BOTH }));
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(BOTH));
    });
});

// A device written by a version without the shared list: no shared row, no
// mark that this device keeps one, and a facility copy without the plaintext
// server time. Every copy still carries its own list.
async function asLeftByEarlierVersion(w) {
    const db = w.offlineStore.db;
    await db.facility.delete("roster");
    await db.meta.delete("sharedRoster");
    const facility = await db.facility.get("self");
    if (facility) {
        const { generatedAt: _dropped, ...earlier } = facility;
        await db.facility.put(earlier);
    }
}

describe("a device updated from a version without the shared list", () => {
    const LOCAL = "44444444-4444-4444-8444-444444444444";

    // The facility copy still names the account, the younger person copy hides it.
    async function promotedBeforeUpdate(w, now) {
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - 2 * HOUR, users: BOTH }), '"facility-old"');
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: ONLY_VISIBLE }), '"person-new"');
        await asLeftByEarlierVersion(w);
    }

    it("the record follows the younger person copy", async () => {
        const w = await openPage(DOSSIER);
        await promotedBeforeUpdate(w, Date.now());
        const record = await mount(w, "offlineClientView", { pk: PERSON });
        expect(names(record.assignableUsers)).toEqual(names(ONLY_VISIBLE));
        expect(record.data.workitems[0].assigned_to_name).not.toBe(HIDDEN_NAME);
    });

    it("the task list, its filter and a local task follow the younger person copy", async () => {
        const w = await openPage("/workitems/?assigned_to=all");
        await promotedBeforeUpdate(w, Date.now());
        await w.offlineStore.saveOfflineEdit({
            pk: LOCAL, clientPk: PERSON, localStatus: "new",
            data: { kind: "workitem", formData: { title: "Local task", assigned_to: HIDDEN }, canEdit: true },
        });
        const tasks = await w.offlineStore.listOfflineWorkItemsAggregated();
        expect(tasks.find((task) => task.pk === LOCAL).assigned_to_visible).toBe(false);
        expect(tasks.find((task) => task.pk === TASK).assigned_to_visible).toBe(false);
        const list = await mount(w, "offlineWorkItemList");
        expect(names(list.assignableUsers)).toEqual(names(ONLY_VISIBLE));
        list.filters.assigned_to = HIDDEN;
        expect(list.filteredTasks).toEqual([]);
    });

    it("forms name only the accounts of the younger person copy", async () => {
        const w = await openPage(EDIT);
        await promotedBeforeUpdate(w, Date.now());
        expect(names(await w.offlineStore.getAccountList())).toEqual(names(ONLY_VISIBLE));
        const form = await mount(w, "offlineWorkItemCreate");
        expect(names(form.assignableUsers)).not.toContain(HIDDEN_NAME);
    });

    // The comparison after HTTP 409: the own version keeps the hidden account,
    // the server's names the visible one.
    it("the conflict view names only the accounts of the younger person copy", async () => {
        const conflict = await openPage(`/offline/conflicts/${TASK}/`);
        await promotedBeforeUpdate(conflict, Date.now());
        const values = (assignee, title) => ({
            title, item_type: "task", priority: "normal", due_date: "", due_time: "", remind_at: "", recurrence: "none",
            assigned_to: assignee,
        });
        await conflict.offlineStore.saveOfflineEdit({
            pk: TASK, clientPk: PERSON, localStatus: "modified",
            data: { kind: "workitem", formData: values(HIDDEN, "Local title"), expectedUpdatedAt: "2026-12-01T09:00:00+00:00" },
        });
        await conflict.offlineStore.saveConflictState(TASK, {
            ...values(VISIBLE, "Server title"), status: "open", updated_at: "2026-12-02T09:00:00+00:00",
        });
        const resolver = await mount(conflict, "conflictResolver", { eventPk: TASK });
        expect(resolver.error).toBe("");
        const row = resolver.diffRows.find((entry) => entry.key === "assigned_to");
        expect(String(row.localFmt)).not.toContain(HIDDEN_NAME);
        expect(String(row.localFmt)).not.toContain(HIDDEN);
        expect(String(row.localFmt)).not.toBe("");
        expect(String(row.serverFmt)).toBe(VISIBLE_NAME);
    });

    it("a confirmation of both copies with HTTP 304 keeps the account hidden", async () => {
        const w = await openPage(DOSSIER);
        await promotedBeforeUpdate(w, Date.now());
        w.fetch.mockResolvedValueOnce(reply(304, null, '"person-new"'));
        expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("not-modified");
        w.fetch.mockResolvedValueOnce(reply(304, null, '"facility-old"'));
        expect(await w.offlineStore.revalidateCachedFacility()).toBe("not-modified");
        expect(names((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("copies made at the same time name only the accounts both lists name", async () => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: BOTH }));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: ONLY_VISIBLE }));
        await asLeftByEarlierVersion(w);
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("without a valid facility copy the record names the accounts of the person copy and offers a new task", async () => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: ONLY_VISIBLE }), '"person"');
        await asLeftByEarlierVersion(w);
        const record = await mount(w, "offlineClientView", { pk: PERSON });
        expect(names(record.assignableUsers)).toEqual(names(ONLY_VISIBLE));
        expect(record.canCreateWorkItem).toBe(true);
    });

    it("the first copy stored after the update decides from then on", async () => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        await promotedBeforeUpdate(w, now);
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: BOTH }));
        expect(names((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers)).toEqual(names(BOTH));
    });

    it.each([401, 404, 410])("a facility copy refused with HTTP %s after the update leaves nobody nameable", async (status) => {
        const w = await openPage(DOSSIER);
        await promotedBeforeUpdate(w, Date.now());
        w.fetch.mockResolvedValueOnce(reply(status));
        expect(await w.offlineStore.revalidateCachedFacility()).toBe("purged");
        expect((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers).toEqual([]);
        expect(await w.offlineStore.getAccountList()).toEqual([]);
    });

    // Once this device kept a shared list, a removed one (unreadable, run out)
    // leaves nobody nameable; the lists of the copies do not stand in. Only a
    // person copy is stored, so no facility copy with its server time tells
    // this device from one written before the shared list: the mark alone does.
    it("a removed shared list does not hand over to the lists of the copies", async () => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: BOTH }));
        expect(await w.offlineStore.db.facility.get("self")).toBeUndefined();
        await w.offlineStore.db.facility.delete("roster");
        expect(await w.offlineStore.getAccountList()).toEqual([]);
        expect((await w.offlineStore.getOfflineClient(PERSON)).assignableUsers).toEqual([]);
    });

    // The younger person copy goes before a copy was stored after the update:
    // its list still counts for the copies that stay.
    const OTHER = "22222222-2222-4222-8222-222222222222";
    const OTHER_TASK = "55555555-5555-4555-8555-555555555555";
    const GONE = [
        ["removed", (w) => w.offlineStore.removeOfflineClient(PERSON)],
        ["refused with HTTP 410", async (w) => {
            w.fetch.mockResolvedValueOnce(reply(410));
            expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
        }],
        ["refused on a new take", (w) => w.offlineStore.removeRefusedClient(PERSON)],
    ];

    it.each(GONE)("older copies do not name the account again once the younger person copy is %s", async (_how, remove) => {
        const now = Date.now();
        const w = await openPage(`/clients/${OTHER}/`);
        const other = personCopy(w, { at: now - 2 * HOUR, users: BOTH, tasks: [serverTask({ pk: OTHER_TASK, assigned_to_visible: true })] });
        await w.offlineStore.saveClientBundle({ ...other, client: { ...other.client, pk: OTHER } }, '"other-old"');
        await promotedBeforeUpdate(w, now);
        await remove(w);
        expect(await w.offlineStore.db.clients.get(PERSON)).toBeUndefined();
        expect(names(await w.offlineStore.getAccountList())).toEqual(names(ONLY_VISIBLE));
        const record = await mount(w, "offlineClientView", { pk: OTHER });
        expect(names(record.assignableUsers)).toEqual(names(ONLY_VISIBLE));
        expect(record.data.workitems[0].assigned_to_name).not.toBe(HIDDEN_NAME);
        // A copy stored afterwards decides as on any other device.
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: BOTH }));
        expect(names(await w.offlineStore.getAccountList())).toEqual(names(BOTH));
    });

    const revocations = (list) => reply(200, {
        revocations: list, server_time: new Date().toISOString(), retention_seconds: 345600,
    });

    // An older person copy that names the account next to the facility copy
    // and the younger person copy of `promotedBeforeUpdate`.
    async function withOlderPerson(w, now) {
        const other = personCopy(w, { at: now - 3 * HOUR, users: BOTH, tasks: [] });
        await w.offlineStore.saveClientBundle({ ...other, client: { ...other.client, pk: OTHER } }, '"other-old"');
        await promotedBeforeUpdate(w, now);
    }

    // Keeping the list only helps the copies that stay. The removal never
    // depends on it: a device that cannot store anything can still delete.
    describe("without free storage", () => {
        const REMOVALS = [
            ...[401, 404, 410].map((status) => [`an answer with HTTP ${status}`, async (w, fill) => {
                fill();
                w.fetch.mockResolvedValueOnce(reply(status));
                expect(await w.offlineStore.revalidateCachedClient(PERSON)).toBe("purged");
            }]),
            // The check stores its own state before it asks (Refs #2528), and
            // cannot store its result afterwards; the person goes all the same.
            ["a revocation", async (w, fill) => {
                w.fetch.mockImplementationOnce(async () => { fill(); return revocations([PERSON]); });
                await w.offlineStore.applyClientRevocations();
            }],
            ["a removal by the user", async (w, fill) => {
                fill();
                await w.offlineStore.removeOfflineClient(PERSON);
            }],
            ["a refused new take", async (w, fill) => {
                fill();
                await w.offlineStore.removeRefusedClient(PERSON);
            }],
            ["the end of its 48 hours", async (w, fill) => {
                fill();
                await w.offlineStore.purgeExpired(Date.now() + 47.5 * HOUR);
            }],
        ];

        it.each(REMOVALS)("%s removes the person copy", async (_how, remove) => {
            const w = await openPage(DOSSIER);
            await withOlderPerson(w, Date.now());
            let free = () => {};
            await remove(w, () => { free = fillStorage(w); });
            free();
            expect(await w.offlineStore.db.clients.get(PERSON)).toBeUndefined();
            // Nothing was stored, so nothing claims that this device keeps the shared list.
            expect(await w.offlineStore.db.meta.get("sharedRoster")).toBeUndefined();
            expect(await w.offlineStore.db.facility.get("roster")).toBeUndefined();
        });
    });

    // The revocation check of a sync runs before the key is asked for. A key
    // that is not loaded hides the lists of the copies, it does not end them:
    // nothing may be decided from what cannot be read at that moment.
    describe("while the key is not loaded", () => {
        const ABSENT = "99999999-9999-4999-8999-999999999999";

        async function lock(w) {
            await w.crypto_session.clearSessionKey();
            expect(w.crypto_session.hasSessionKey()).toBe(false);
        }

        const unlock = (w) => w.crypto_session.deriveSessionKey(PASSPHRASE, SALT);

        async function expectYoungerListStill(w) {
            expect(await w.offlineStore.db.clients.get(PERSON)).toBeDefined();
            expect(names(await w.offlineStore.getAccountList())).toEqual(names(ONLY_VISIBLE));
            const record = await mount(w, "offlineClientView", { pk: PERSON });
            expect(names(record.assignableUsers)).toEqual(names(ONLY_VISIBLE));
            expect(record.canCreateWorkItem).toBe(true);
        }

        it("a revocation list about persons not on this device keeps the accounts nameable", async () => {
            const w = await openPage(DOSSIER);
            await withOlderPerson(w, Date.now());
            await lock(w);
            w.fetch.mockResolvedValueOnce(revocations([ABSENT]));
            expect(await w.offlineStore.applyClientRevocations()).toMatchObject({ status: "ok", purgedClients: 0 });
            await unlock(w);
            await expectYoungerListStill(w);
        });

        it.each([
            ["revoked", (w) => {
                w.fetch.mockResolvedValueOnce(revocations([OTHER]));
                return w.offlineStore.applyClientRevocations();
            }],
            ["removed by the user", (w) => w.offlineStore.removeOfflineClient(OTHER)],
            ["refused on a new take", (w) => w.offlineStore.removeRefusedClient(OTHER)],
        ])("an older person copy that is %s leaves the lists of the copies that stay", async (_how, remove) => {
            const w = await openPage(DOSSIER);
            await withOlderPerson(w, Date.now());
            await lock(w);
            await remove(w);
            await unlock(w);
            expect(await w.offlineStore.db.clients.get(OTHER)).toBeUndefined();
            await expectYoungerListStill(w);
        });

        // The key ends between the facility copy and the person copies: only
        // the older facility list was readable, and it must not become the
        // shared list in place of the younger one that is still stored.
        it("the key ending while the lists are read keeps no part of them", async () => {
            const w = await openPage(DOSSIER);
            await withOlderPerson(w, Date.now());
            const table = w.offlineStore.db.clients;
            const read = table.toArray.bind(table);
            vi.spyOn(table, "toArray").mockImplementationOnce(async () => {
                const rows = await read();
                await lock(w);
                return rows;
            });
            await w.offlineStore.removeOfflineClient(OTHER);
            expect(w.crypto_session.hasSessionKey()).toBe(false);
            await unlock(w);
            expect(await w.offlineStore.db.clients.get(OTHER)).toBeUndefined();
            await expectYoungerListStill(w);
        });

        // The other way round, as when a page starts: the key arrives after
        // the facility copy could not be read. Here that copy is the younger
        // one and hides the account; the lists of the person copies alone
        // would name it again for as long as the shared list lasts.
        it("the key arriving while the lists are read keeps no part of them", async () => {
            const now = Date.now();
            const w = await openPage(DOSSIER);
            const other = personCopy(w, { at: now - 3 * HOUR, users: BOTH, tasks: [] });
            await w.offlineStore.saveClientBundle({ ...other, client: { ...other.client, pk: OTHER } }, '"other-old"');
            await w.offlineStore.saveClientBundle(personCopy(w, { at: now - 2 * HOUR, users: BOTH }), '"person-old"');
            await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE }), '"facility-new"');
            await asLeftByEarlierVersion(w);
            await lock(w);
            const table = w.offlineStore.db.clients;
            const read = table.toArray.bind(table);
            vi.spyOn(table, "toArray").mockImplementationOnce(async () => {
                await unlock(w);
                return read();
            });
            await w.offlineStore.removeOfflineClient(OTHER);
            expect(w.crypto_session.hasSessionKey()).toBe(true);
            expect(await w.offlineStore.db.clients.get(OTHER)).toBeUndefined();
            await expectYoungerListStill(w);
        });
    });
});

// The refusal deletes the copy and the shared list. The mark of a device that
// keeps the shared list is a write; where it cannot be stored, both go anyway.
describe.each([
    ["that keeps the shared list", async () => {}],
    ["written before the shared list", asLeftByEarlierVersion],
])("a facility copy refused on a device without free storage %s", (_device, prepare) => {
    it.each([401, 404, 410])("goes with HTTP %s", async (status) => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: BOTH }), '"facility"');
        await prepare(w);
        const free = fillStorage(w);
        w.fetch.mockResolvedValueOnce(reply(status));
        expect(await w.offlineStore.revalidateCachedFacility()).toBe("purged");
        free();
        expect(await w.offlineStore.db.facility.toArray()).toEqual([]);
        expect(await w.offlineStore.getOfflineFacility()).toBeNull();
        expect(await w.offlineStore.getAccountList()).toEqual([]);
    });
});

describe("facility answers that arrive late", () => {
    function deferred() {
        let resolve;
        const promise = new Promise((done) => { resolve = done; });
        return { promise, resolve };
    }

    async function startLate(w) {
        const answer = deferred();
        w.fetch.mockImplementationOnce(() => answer.promise);
        const run = w.offlineStore.revalidateCachedFacility();
        while (!w.fetch.mock.calls.length) await new Promise((resolve) => setTimeout(resolve, 1));
        return { answer, run };
    }

    const type = (name) => [{ pk: "t1", name, is_active: true, fields: [] }];

    it.each([401, 404, 410])("an answer requested before HTTP %s does not restore the copy", async (status) => {
        const now = Date.now();
        const a = await openPage("/workitems/");
        const b = await openPage("/");
        await storeOldCopies(a, now);
        const late = await startLate(a);
        b.fetch.mockResolvedValueOnce(reply(status));
        expect(await b.offlineStore.revalidateCachedFacility()).toBe("purged");
        late.answer.resolve(reply(200, facilityCopy({ at: now - HOUR, users: BOTH }), '"late"'));
        await late.run;
        expect(await a.offlineStore.getOfflineFacility()).toBeNull();
    });

    it("an answer requested before the wipe and a new sign-in does not replace the new copy", async () => {
        const now = Date.now();
        const a = await openPage("/workitems/");
        const b = await openPage("/");
        await storeOldCopies(a, now);
        const late = await startLate(a);
        b.fetch.mockResolvedValueOnce(reply(410));
        expect(await b.offlineStore.revalidateCachedFacility()).toBe("purged");
        await b.offlineStore.purgeAll();
        late.answer.resolve(reply(200, facilityCopy({ at: now - HOUR, users: BOTH }), '"late"'));
        await late.run;
        expect(await b.offlineStore.getOfflineFacility()).toBeNull();
        b.fetch.mockResolvedValueOnce(reply(200, facilityCopy({ at: now, users: ONLY_VISIBLE }), '"fresh"'));
        expect(await b.offlineStore.revalidateCachedFacility()).toBe("refreshed");
        expect(names((await b.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("an older answer does not replace accounts and types of a newer copy", async () => {
        const now = Date.now();
        const a = await openPage("/workitems/");
        const b = await openPage("/");
        await storeOldCopies(a, now);
        const late = await startLate(a);
        b.fetch.mockResolvedValueOnce(reply(200, facilityCopy({ at: now, users: ONLY_VISIBLE, types: type("New type") }), '"new"'));
        expect(await b.offlineStore.revalidateCachedFacility()).toBe("refreshed");
        late.answer.resolve(reply(200, facilityCopy({ at: now - HOUR, users: BOTH, types: type("Old type") }), '"late"'));
        await late.run;
        const stored = await a.offlineStore.getOfflineFacility();
        expect(names(stored.documentTypes)).toEqual(["New type"]);
        expect(names(stored.assignableUsers)).toEqual(names(ONLY_VISIBLE));
        expect((await a.offlineStore.db.facility.get("self")).etag).toBe('"new"');
    });

    it.each([304, 429])("a late HTTP %s leaves a newer copy as it is", async (status) => {
        const now = Date.now();
        const a = await openPage("/workitems/");
        const b = await openPage("/");
        await storeOldCopies(a, now);
        const late = await startLate(a);
        b.fetch.mockResolvedValueOnce(reply(200, facilityCopy({ at: now, users: ONLY_VISIBLE, types: type("New type") }), '"new"'));
        await b.offlineStore.revalidateCachedFacility();
        late.answer.resolve(reply(status));
        await late.run;
        const stored = await a.offlineStore.getOfflineFacility();
        expect(names(stored.documentTypes)).toEqual(["New type"]);
        expect(names(stored.assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });
});

describe.each(SYNCS)("an open view after a promotion, %s", (_label, sync) => {
    it.each(["same tab", "other tab"])("an open edit form drops the name and keeps the draft (%s)", async (where) => {
        const now = Date.now();
        const w = await openPage(EDIT);
        const syncing = where === "same tab" ? w : await openPage("/");
        await storeOldCopies(w, now);
        const form = await mount(w, "offlineWorkItemCreate");
        expect(names(form.assignableUsers)).toContain(HIDDEN_NAME);
        form.wiValues.title = "Unsent draft";
        await sync(syncing, now);
        announceSync(syncing);
        await settle();
        expect(names(form.assignableUsers)).not.toContain(HIDDEN_NAME);
        expect(form.wiValues.title).toBe("Unsent draft");
        expect(form.wiValues.assigned_to).toBe(HIDDEN);
    });

});

// A tab hidden during the sync, or a page left with "Back", missed the message.
const SHOWN = [
    ["a tab shown again", (w) => {
        Object.defineProperty(w.document, "visibilityState", { value: "visible", configurable: true });
        w.document.dispatchEvent(new w.Event("visibilitychange"));
    }],
    ["a page restored with Back", (w) => {
        const event = new w.Event("pageshow");
        Object.defineProperty(event, "persisted", { value: true });
        w.dispatchEvent(event);
    }],
];

describe.each(SHOWN)("%s reads the accounts again and keeps the draft", (_label, show) => {
    it("in the task list", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/");
        await storeOldCopies(w, now);
        const list = await mount(w, "offlineWorkItemList");
        await syncPersonOnly(await openPage("/"), now);
        expect(names(list.assignableUsers)).toContain(HIDDEN_NAME);
        show(w);
        await settle();
        expect(names(list.assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it("in the task form", async () => {
        const now = Date.now();
        const w = await openPage(EDIT);
        await storeOldCopies(w, now);
        const form = await mount(w, "offlineWorkItemCreate");
        form.wiValues.title = "Unsent draft";
        await syncFacilityOnly(await openPage("/"), now);
        show(w);
        await settle();
        expect(names(form.assignableUsers)).toEqual([...names(ONLY_VISIBLE), CURRENT_ASSIGNMENT]);
        expect(form.wiValues.title).toBe("Unsent draft");
    });

    it("in the open record", async () => {
        const now = Date.now();
        const w = await openPage(DOSSIER);
        await storeOldCopies(w, now);
        const record = await mount(w, "offlineClientView", { pk: PERSON });
        record.startEditWorkItem(record.data.workitems[0]);
        record.wiValues.title = "Unsent draft";
        await syncFacilityOnly(await openPage("/"), now);
        show(w);
        await settle();
        expect(record.data.workitems[0].assigned_to_name).not.toBe(HIDDEN_NAME);
        expect(record.wiValues.title).toBe("Unsent draft");
        expect(record.data.workitems[0].editing).toBe(true);
    });
});

// Refs #3350, #3352: reading the accounts again keeps the type and the detail
// values of a new task, also when the same sync removes the field; the value
// of a removed field is stored with the task.
describe("a new task with a type and detail values while the accounts are read again", () => {
    const NOTE = { slug: "note", name: "Note", field_type: "text" };
    const types = (fields) => [{ pk: "wt1", name: "Follow-up", fields }, { pk: "wt2", name: "Other", fields: [] }];
    const withTypes = (copy, fields) => ({ ...copy, workitem_document_types: types(fields), workitem_document_type_required: true });
    const details = (form) => form.taskValues || form.editValues;
    const READ_AGAIN = [["a sync in another tab", (_w, other) => announceSync(other)], ...SHOWN.map(([label, show]) => [label, show])];

    async function openDraft(name, path, now) {
        const w = await openPage(path);
        await w.offlineStore.saveFacilityBundle(withTypes(facilityCopy({ at: now - 2 * HOUR, users: BOTH }), [NOTE]), '"facility-old"');
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - 2 * HOUR, users: BOTH }), '"person-old"');
        const form = await mount(w, name, { pk: PERSON });
        if (name === "offlineClientView") form.startCreateWorkItem();
        form.wiValues.title = "Unsent draft";
        form.workitemDocumentType = "wt1";
        form.onWorkitemTypeChange();
        details(form).note = "typed detail";
        return { w, form };
    }

    // The sync after the promotion in another tab: the person request is refused, the facility copy is new.
    async function promote(now, fields) {
        const other = await openPage("/");
        other.fetch.mockResolvedValueOnce(reply(429));
        expect(await other.offlineStore.revalidateCachedClient(PERSON)).toBe("ratelimited");
        other.fetch.mockResolvedValueOnce(reply(200, withTypes(facilityCopy({ at: now, users: ONLY_VISIBLE }), fields), '"facility-new"'));
        expect(await other.offlineStore.revalidateCachedFacility()).toBe("refreshed");
        return other;
    }

    describe.each([
        ["the task form", "offlineWorkItemCreate", "/workitems/new/"],
        ["the open record", "offlineClientView", DOSSIER],
    ])("%s", (_label, name, path) => {
        it.each(READ_AGAIN)("keeps type and detail value after %s", async (_how, readAgain) => {
            const now = Date.now();
            const { w, form } = await openDraft(name, path, now);
            const other = await promote(now, [NOTE]);
            readAgain(w, other);
            await settle();
            expect(names(form.assignableUsers)).toEqual(names(ONLY_VISIBLE));
            expect(form.wiValues.title).toBe("Unsent draft");
            expect(form.workitemDocumentType).toBe("wt1");
            expect(details(form).note).toBe("typed detail");
        });

        it("stores the value of a field the same sync removed", async () => {
            const now = Date.now();
            const { w, form } = await openDraft(name, path, now);
            announceSync(await promote(now, []));
            await settle();
            expect(names(form.assignableUsers)).toEqual(names(ONLY_VISIBLE));
            expect(form.wiValues.title).toBe("Unsent draft");
            expect(form.workitemDocumentType).toBe("wt1");
            Object.defineProperty(w.navigator, "onLine", { value: false, configurable: true });
            await (form.saveCreateWorkItem || form.saveCreate).call(form);
            const saved = (await w.offlineStore.listOfflineWorkItemsAggregated()).find((row) => row.localStatus === "new");
            expect(saved.draft.title).toBe("Unsent draft");
            expect(saved.draft.document_type).toBe("wt1");
            expect(Object.values(saved.draft)).toContain("typed detail");
        });
    });
});

describe("own tasks after the facility copy ran out", () => {
    const MINE = "55555555-5555-4555-8555-555555555555";
    const TEAM = "66666666-6666-4666-8666-666666666666";

    async function storeTasks(w, now) {
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE }));
        await w.offlineStore.saveClientBundle(personCopy(w, {
            at: now, users: ONLY_VISIBLE, tasks: [
                serverTask({ pk: MINE, assigned_to_pk: ME }),
                serverTask({ pk: TEAM, assigned_to_pk: "" }),
                serverTask({ pk: TASK, assigned_to_pk: VISIBLE, assigned_to_visible: true }),
            ],
        }));
    }

    async function expireFacility(w, now) {
        const old = facilityCopy({ at: now - 49 * HOUR, users: ONLY_VISIBLE });
        await w.offlineStore.db.facility.clear();
        await w.offlineStore.saveFacilityBundle(old);
        await w.offlineStore.purgeExpired();
    }

    it.each([["me", [MINE]], ["mine_team", [MINE, TEAM]]])("an open list keeps the filter %s", async (filter, expected) => {
        const now = Date.now();
        const w = await openPage("/workitems/?assigned_to=" + filter);
        await storeTasks(w, now);
        const list = await mount(w, "offlineWorkItemList");
        const shown = () => list.filteredTasks.map((task) => task.pk).sort();
        expect(shown()).toEqual(expected);
        await expireFacility(w, now);
        announceSync(w);
        await settle();
        expect(list.filters.assigned_to).toBe(filter);
        expect(shown()).toEqual(expected);
        // The next facility copy finds the choice unchanged.
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: ONLY_VISIBLE }));
        announceSync(w);
        await settle();
        expect(list.filters.assigned_to).toBe(filter);
        expect(shown()).toEqual(expected);
    });
});

describe("a sign-in in another tab", () => {
    const signIn = (w, salt) => w.crypto_session.deriveSessionKey("another account", salt);

    async function signInOnLoginPage(w) {
        w.document.body.insertAdjacentHTML("beforeend",
            '<div data-auth-errors></div><form id="login-form" action="/login/">' +
            `<input name="username" value="user"><input name="password" value="${PASSPHRASE}"></form>`);
        w.eval(readFileSync("src/static/js/auth-bootstrap.js", "utf8"));
        const form = w.document.getElementById("login-form");
        form.dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
        for (let round = 0; round < 40 && !w.fetch.mock.calls.some(([url]) => String(url).includes("facility")); round++) await settle();
        for (let round = 0; round < 10; round++) await settle();
    }

    it("updates the open list of another tab", async () => {
        const now = Date.now();
        const open = await openPage("/workitems/");
        await storeOldCopies(open, now);
        const list = await mount(open, "offlineWorkItemList");
        expect(names(list.assignableUsers)).toContain(HIDDEN_NAME);
        // The sign-in page fetches the facility copy after it derived the key.
        const login = await openPage("/login/");
        login.fetch.mockImplementation(async (url) => {
            if (String(url).includes("offline-key-salt")) return reply(200, { salt: SALT, offline_key_max_age: 43200, home_url: "/" });
            if (String(url).includes("facility")) return reply(200, facilityCopy({ at: now, users: ONLY_VISIBLE }), '"new"');
            return reply(String(url).endsWith("/login/") ? 302 : 200);
        });
        await signInOnLoginPage(login);
        await settle();
        expect(names((await login.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(ONLY_VISIBLE));
        expect(names(list.assignableUsers)).toEqual(names(ONLY_VISIBLE));
    });

    it.each(["offlineWorkItemCreate", "offlineClientView"])("mixes no draft with the accounts of the new session (%s)", async (name) => {
        const now = Date.now();
        const w = await openPage(name === "offlineClientView" ? DOSSIER : EDIT);
        await storeOldCopies(w, now);
        const view = await mount(w, name, { pk: PERSON });
        if (name === "offlineClientView") view.startEditWorkItem(view.data.workitems[0]);
        view.wiValues.title = "Draft of the first session";
        const other = await openPage("/");
        await other.offlineStore.purgeAll();
        await signIn(other, "YW5vdGhlcnNhbHQxMjM0");
        const newNames = [{ pk: HIDDEN, name: "Name of the second session" }, { pk: VISIBLE, name: "Second team" }];
        await other.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: newNames, userPk: "12" }));
        await other.offlineStore.saveClientBundle(personCopy(other, { at: now, users: newNames }));
        announceSync(other);
        await settle();
        const draft = view.wiValues?.title === "Draft of the first session";
        const secondSession = names(view.assignableUsers).some((label) => newNames.some((user) => user.name === label));
        expect(draft && secondSession).toBe(false);
    });
});

describe("a draft and a new sign-in", () => {
    const signIn = (w, salt) => w.crypto_session.deriveSessionKey("another account", salt);
    const SESSION_CHANGED = "Inzwischen wurde neu angemeldet. Der Eintrag wurde nicht gespeichert; bitte kopieren Sie Ihren Text und laden Sie die Seite neu.";

    // The form of the first session stays open while somebody signs in again elsewhere,
    // after a sign-out with another account or with the same one: its key epoch changed.
    it.each([
        ["offlineWorkItemCreate", "/workitems/new/", ""],
        ["offlineWorkItemCreate", "/workitems/new/", "another account"],
        ["offlineWorkItemCreate", "/workitems/new/", "the same account"],
        ["offlineEventCreate", "/events/new/", ""],
        ["offlineEventCreate", "/events/new/", "another account"],
        ["offlineEventCreate", "/events/new/", "the same account"],
        ["offlineClientView", DOSSIER, ""],
        ["offlineClientView", DOSSIER, "another account"],
        ["offlineClientView", DOSSIER, "the same account"],
    ])("stores a draft only in the session it was written in (%s, %s, new sign-in: %s)", async (name, path, switched) => {
        const now = Date.now();
        const w = await openPage(path);
        const types = [{ pk: "t1", name: "Contact", is_active: true, fields: [] }];
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE, types }));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: ONLY_VISIBLE }), '"copy"');
        const form = await mount(w, name, { pk: PERSON });
        if (name === "offlineClientView") form.startCreateWorkItem();
        if (name === "offlineEventCreate") {
            form.createDocTypePk = "t1";
            form.onCreateDocTypeChange();
        } else {
            form.wiValues.title = "Draft of the first session";
        }
        if (switched) {
            const other = await openPage("/");
            await other.crypto_session.wipeOfflineState();
            await settle();
            if (switched === "another account") await signIn(other, "YW5vdGhlcnNhbHQxMjM0");
            else await other.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
            await other.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: ONLY_VISIBLE, types, userPk: "12" }));
        }
        Object.defineProperty(w.navigator, "onLine", { value: false, configurable: true });
        await (form.saveCreateWorkItem || form.saveCreate).call(form);
        expect(await w.offlineStore.db.events.count()).toBe(switched ? 0 : 1);
        if (!switched) return;
        // The text stays for copying, and the form says why it was not saved.
        if (name === "offlineEventCreate") {
            expect(form.editError).toBe(SESSION_CHANGED);
            expect(form.createDocTypePk).toBe("t1");
        } else {
            expect(form.wiError).toBe(SESSION_CHANGED);
            expect(form.wiValues.title).toBe("Draft of the first session");
        }
    });

    it("the task list changes no status after a new sign-in", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/?assigned_to=all");
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE }));
        await w.offlineStore.saveClientBundle(personCopy(w, {
            at: now - HOUR, users: ONLY_VISIBLE, tasks: [serverTask({ assigned_to_pk: VISIBLE, assigned_to_visible: true })],
        }));
        const list = await mount(w, "offlineWorkItemList");
        expect(list.workitems).toHaveLength(1);
        await (await openPage("/")).crypto_session.deriveSessionKey(PASSPHRASE, SALT);
        const control = w.document.createElement("select");
        control.dataset.pk = TASK;
        control.innerHTML = '<option value="in_progress">x</option>';
        control.value = "in_progress";
        await list.changeStatus({ target: control });
        expect(await w.offlineStore.db.queue.count()).toBe(0);
        expect(list.sessionChanged).toBe(true);
    });

    it("the filter on own tasks does not outlive a new sign-in", async () => {
        const now = Date.now();
        const w = await openPage("/workitems/?assigned_to=me");
        await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE }));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: ONLY_VISIBLE }));
        const list = await mount(w, "offlineWorkItemList");
        expect(list.filters.assigned_to).toBe("me");
        const other = await openPage("/");
        await other.crypto_session.wipeOfflineState();
        await settle();
        await signIn(other, "YW5vdGhlcnNhbHQxMjM0");
        announceSync(other);
        await settle();
        expect(list.userPk).toBe("");
        expect(list.filters.assigned_to).toBe("all");
    });

    // The open record keeps a form of the earlier session as well: its text stays
    // for copying, the form says why, and nothing is saved. Reading the record
    // again when the tab is shown again, the page is restored with "Back" or the
    // sign-in page announces its fetch must not drop the form with its text.
    describe("in the open record", () => {
        const TEXT = "Draft of the first session";
        const EVENT = "22222222-2222-4222-8222-222222222222";
        const STAMP = "2026-12-01T09:00:00+00:00";
        const types = [{ pk: "t1", name: "Contact", is_active: true, fields: [{ slug: "note", name: "Note", field_type: "text" }] }];
        const task = { values: "wiValues", slot: "title", error: "wiError" };
        const contact = { values: "editValues", slot: "note", error: "editError" };
        const FORMS = [
            ["a new task", {
                ...task,
                open: (view) => view.startCreateWorkItem(),
                isOpen: (view) => view.creatingWorkItem,
                save: (view) => view.saveCreateWorkItem(),
            }],
            ["an edited task", {
                ...task,
                open: (view) => view.startEditWorkItem(view.data.workitems[0]),
                isOpen: (view) => Boolean(view.data?.workitems.some((item) => item.editing)),
                save: (view) => view.saveEditWorkItem(view.data.workitems.find((item) => item.editing)),
            }],
            ["a new contact", {
                ...contact,
                open: (view) => {
                    view.startCreate();
                    view.createDocTypePk = "t1";
                    view.onCreateDocTypeChange();
                },
                isOpen: (view) => view.creating,
                save: (view) => view.saveCreate(),
            }],
            ["an edited contact", {
                ...contact,
                open: (view) => view.startEdit(view.data.events[0]),
                isOpen: (view) => Boolean(view.data?.events.some((event) => event.editing)),
                save: (view) => view.saveEdit(view.data.events.find((event) => event.editing)),
            }],
        ];

        async function openForm(form) {
            const now = Date.now();
            const w = await openPage(DOSSIER);
            await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now - HOUR, users: ONLY_VISIBLE, types }));
            const copy = personCopy(w, {
                at: now - HOUR,
                users: ONLY_VISIBLE,
                tasks: [serverTask({ assigned_to_pk: VISIBLE, assigned_to_visible: true })],
                events: [{
                    pk: EVENT, occurred_at: STAMP, updated_at: STAMP, document_type_pk: "t1",
                    document_type_name: "Contact", data_fields: { note: "Server" }, can_edit: true,
                }],
            });
            await w.offlineStore.saveClientBundle({ ...copy, document_types: types }, '"copy"');
            const view = await mount(w, "offlineClientView", { pk: PERSON });
            form.open(view);
            view[form.values][form.slot] = TEXT;
            Object.defineProperty(w.navigator, "onLine", { value: false, configurable: true });
            return { w, view, now };
        }

        // Entries written on this device, as opposed to the server's copy.
        const localEntries = async (w) =>
            (await w.offlineStore.db.events.filter((row) => row.localStatus !== "clean").count()) +
            (await w.offlineStore.db.queue.count());

        const signInAgain = async () => (await openPage("/login/")).crypto_session.deriveSessionKey(PASSPHRASE, SALT);
        async function signOutAndIn(account) {
            const other = await openPage("/");
            await other.crypto_session.wipeOfflineState();
            await settle();
            if (account === "another account") await signIn(other, "YW5vdGhlcnNhbHQxMjM0");
            else await other.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
        }
        const [[, showAgain], [, restoreWithBack]] = SHOWN;
        // The device was put away longer than the idle limit.
        const putAway = (w) => new Promise((resolve, reject) => {
            const request = w.indexedDB.open("anlaufstelle-crypto", 1);
            request.onsuccess = () => {
                const db = request.result;
                const transaction = db.transaction(db.objectStoreNames[0], "readwrite");
                transaction.objectStore(db.objectStoreNames[0]).put({ key: "lastActivity", ts: Date.now() - 24 * HOUR });
                transaction.oncomplete = () => {
                    db.close();
                    resolve();
                };
                transaction.onerror = reject;
            };
            request.onerror = reject;
        });
        // How the new session starts elsewhere, and whether this tab reads the record again.
        const SIGN_INS = [
            ["a sign-in in another tab, this tab staying in front", async () => {
                await signInAgain();
            }, false],
            ["a sign-in in another tab, this tab shown again", async (w) => {
                await signInAgain();
                await settle();
                showAgain(w);
            }, true],
            ["a sign-in in another tab, this page restored with Back", async (w) => {
                await signInAgain();
                restoreWithBack(w);
            }, true],
            ["a sign-in whose page announces the facility copy it fetched", async (_w, now) => {
                const login = await openPage("/login/");
                await login.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
                await login.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: ONLY_VISIBLE, types }));
                new login.BroadcastChannel("anlaufstelle-offline").postMessage({ type: "sync-finished", facilityRevalidation: "refreshed" });
            }, true],
            ["a sign-out and a sign-in of the same account in another tab, this tab staying in front", async () => {
                await signOutAndIn("the same account");
            }, false],
            ["a sign-out and a sign-in of the same account in another tab, this tab shown again", async (w) => {
                await signOutAndIn("the same account");
                await settle();
                showAgain(w);
            }, true],
            ["a sign-out and a sign-in of another account in another tab, this tab shown again", async (w) => {
                await signOutAndIn("another account");
                await settle();
                showAgain(w);
            }, true],
        ];

        describe.each(FORMS)("%s", (_label, form) => {
            it.each(SIGN_INS)("keeps its text, says why and saves nothing after %s", async (_how, signInElsewhere, readsAgain) => {
                const { w, view, now } = await openForm(form);
                await signInElsewhere(w, now);
                await settle();
                expect(form.isOpen(view)).toBe(true);
                expect(view[form.values][form.slot]).toBe(TEXT);
                // Reading the record again tells at once; otherwise saving does.
                if (readsAgain) expect(view[form.error]).toBe(SESSION_CHANGED);
                await form.save(view);
                expect(view[form.error]).toBe(SESSION_CHANGED);
                expect(view[form.values][form.slot]).toBe(TEXT);
                expect(await localEntries(w)).toBe(0);
            });

            // The idle lock still closes the record and releases what it showed.
            it("is closed by the idle lock after a sign-in in another tab", async () => {
                const { w, view } = await openForm(form);
                await signInAgain();
                await settle();
                await putAway(w);
                showAgain(w);
                await settle();
                expect(w.crypto_session.hasSessionKey()).toBe(false);
                expect(view.data).toBeNull();
                expect(view.showLockedDossier).toBe(true);
                expect(await localEntries(w)).toBe(0);
            });

            it.each(SHOWN)("is saved in its own session after %s", async (_how, show) => {
                const { w, view } = await openForm(form);
                show(w);
                await settle();
                expect(form.isOpen(view)).toBe(true);
                expect(view[form.values][form.slot]).toBe(TEXT);
                expect(view[form.error]).toBe("");
                await form.save(view);
                expect(view[form.error]).toBe("");
                expect(await localEntries(w)).toBe(1);
            });
        });
    });
});
