// The server switched the people module off: every tab of the device hides the
// stored persons, not only the tab that heard it, until the next facility copy
// is stored.
import { afterEach, beforeEach, expect, it } from "vitest";

import {
    closeBrowser, facilityCopy, HOUR, ONLY_VISIBLE, openPage, PERSON, personCopy, reply, resetBrowser,
} from "./_offline_tabs.mjs";

const DOSSIER = `/clients/${PERSON}/`;

beforeEach(resetBrowser);
afterEach(closeBrowser);

async function switchedOff() {
    const a = await openPage(DOSSIER);
    const b = await openPage(DOSSIER);
    await a.offlineStore.saveClientBundle(personCopy(a, { at: Date.now() - HOUR, users: ONLY_VISIBLE }), '"copy"');
    expect(await b.offlineStore.getOfflineClient(PERSON)).not.toBeNull();
    a.fetch.mockResolvedValueOnce(reply(404, null, null, { "x-offline-module-disabled": "clients" }));
    expect(await a.offlineStore.revalidateCachedClient(PERSON)).toBe("module-disabled");
    return { a, b };
}

it("a module switched off in one tab hides the persons in another", async () => {
    const { b } = await switchedOff();
    expect(await b.offlineStore.getOfflineClient(PERSON, true)).toEqual({ unavailableReason: "module_disabled" });
    expect(await b.offlineStore.isClientOffline(PERSON)).toBe(false);
    expect(await b.offlineStore.allowsCachedClients()).toBe(false);
});

it("the next facility copy shows the persons again in every tab", async () => {
    const { a, b } = await switchedOff();
    await b.offlineStore.saveFacilityBundle(facilityCopy({ at: Date.now(), users: ONLY_VISIBLE }));
    expect(await a.offlineStore.getOfflineClient(PERSON)).not.toBeNull();
    expect(await b.offlineStore.getOfflineClient(PERSON)).not.toBeNull();
});

// The module is on again, but the facility copy did not change: its fetch
// failed while the module was off, and the next one confirms it with HTTP 304.
// A person answer tells the module is on.
it.each([
    ["confirmed with HTTP 304", () => reply(304), "not-modified"],
    ["stored anew", (w) => reply(200, personCopy(w, { at: Date.now(), users: ONLY_VISIBLE }), '"copy-new"'), "refreshed"],
])("a person copy %s shows the persons again in every tab and after a reload", async (_label, answer, result) => {
    const a = await openPage(DOSSIER);
    await a.offlineStore.saveFacilityBundle(facilityCopy({ at: Date.now() - HOUR, users: ONLY_VISIBLE }), '"facility"');
    const { b } = await switchedOff();
    a.fetch.mockResolvedValueOnce(reply(429));
    expect(await a.offlineStore.revalidateCachedFacility()).toBe("ratelimited");
    const reloaded = await openPage(DOSSIER);
    reloaded.fetch.mockResolvedValueOnce(answer(reloaded));
    expect(await reloaded.offlineStore.revalidateCachedClient(PERSON)).toBe(result);
    reloaded.fetch.mockResolvedValueOnce(reply(304));
    expect(await reloaded.offlineStore.revalidateCachedFacility()).toBe("not-modified");
    for (const tab of [a, b, reloaded, await openPage(DOSSIER)]) {
        expect(await tab.offlineStore.allowsCachedClients()).toBe(true);
        expect(await tab.offlineStore.getOfflineClient(PERSON)).not.toBeNull();
    }
});

// An answer to a person request started before the module was switched off
// says nothing about the module now.
it.each([
    ["HTTP 304", () => reply(304), "not-modified"],
    ["a new copy", (w) => reply(200, personCopy(w, { at: Date.now(), users: ONLY_VISIBLE }), '"copy-late"'), "discarded"],
])("a late person answer with %s keeps the persons hidden", async (_label, answer, result) => {
    const a = await openPage(DOSSIER);
    const b = await openPage(DOSSIER);
    await a.offlineStore.saveClientBundle(personCopy(a, { at: Date.now() - HOUR, users: ONLY_VISIBLE }), '"copy"');
    let resolve;
    a.fetch.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    const late = a.offlineStore.revalidateCachedClient(PERSON);
    while (!a.fetch.mock.calls.length) await new Promise((done) => setTimeout(done, 1));
    b.fetch.mockResolvedValueOnce(reply(404, null, null, { "x-offline-module-disabled": "clients" }));
    expect(await b.offlineStore.revalidateCachedClient(PERSON)).toBe("module-disabled");
    resolve(answer(a));
    expect(await late).toBe(result);
    expect(await a.offlineStore.allowsCachedClients()).toBe(false);
    expect(await b.offlineStore.getOfflineClient(PERSON)).toBeNull();
});
