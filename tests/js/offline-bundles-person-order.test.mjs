// Refs #2983, decision 6: the offline person picker (listOfflineClientsDetailed)
// lists the cached people in the order of the online person list. The expected
// order is shared with src/tests/test_person_list_order_parity.py.
import { readFileSync } from "node:fs";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";
import Dexie from "dexie";

const EXPECTED = JSON.parse(readFileSync("src/tests/data/person_list_order.json", "utf8")).ascending;
let store;

beforeAll(async () => {
    window.Dexie = globalThis.Dexie = Dexie;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await importOfflineStoreModules();
    store = window.offlineStore;
});

beforeEach(async () => {
    await store.purgeAll();
});

function bundle(pk, pseudonym) {
    return {
        client: { pk, pseudonym, is_active: true, last_contact: null },
        cases: [],
        events: [],
        workitems: [],
        document_types: [],
        assignable_users: [],
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
    };
}

function personKey(index) {
    return `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`;
}

describe("offline person picker order", () => {
    it("lists the cached people in the online order", async () => {
        // Store in reverse order so the reader has to sort.
        for (const [index, pseudonym] of [...EXPECTED].reverse().entries()) {
            await store.saveClientBundle(bundle(personKey(index), pseudonym));
        }
        const listed = await store.listOfflineClientsDetailed();
        expect(listed.map(person => person.pseudonym)).toEqual(EXPECTED);
    });
});
