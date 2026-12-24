// Refs #3330: an account that became a system account is named by no offline
// view as soon as any stored server copy says so. Person copies and the
// facility copy are fetched one after the other and either request can fail,
// so one of them may still carry the old list of accounts.
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import {
    BOTH, closeBrowser, CURRENT_ASSIGNMENT, facilityCopy, HIDDEN, HIDDEN_NAME, HOUR, ME, mount, ONLY_VISIBLE, openPage,
    PASSPHRASE, PERSON, personCopy, reply, resetBrowser, SALT, serverTask, settle, TASK, VISIBLE,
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
        const { generatedAt: _dropped, ...earlier } = await w.offlineStore.db.facility.get("self");
        await w.offlineStore.db.facility.clear();
        await w.offlineStore.db.facility.put(earlier);
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(ONLY_VISIBLE));
        await w.offlineStore.saveClientBundle(personCopy(w, { at: now, users: BOTH }));
        expect(names((await w.offlineStore.getOfflineFacility()).assignableUsers)).toEqual(names(BOTH));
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
