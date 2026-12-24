// The server switched the people module off: every tab of the device hides the
// stored persons, not only the tab that heard it, until the next facility copy
// is stored.
import { afterEach, beforeEach, expect, it } from "vitest";

import {
    closeBrowser, facilityCopy, HOUR, ONLY_VISIBLE, openPage, PERSON, personCopy, reply, resetBrowser,
} from "./_offline_tabs.mjs";

beforeEach(resetBrowser);
afterEach(closeBrowser);

async function switchedOff() {
    const a = await openPage(`/clients/${PERSON}/`);
    const b = await openPage(`/clients/${PERSON}/`);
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
