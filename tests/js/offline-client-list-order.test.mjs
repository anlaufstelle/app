// Refs #2983, decision 6: the offline person list keeps the order of the online
// list. The server sorts by the database default collation, which on the shipped
// image (Alpine/musl PostgreSQL) compares code points. The expected order is shared
// with src/tests/test_person_list_order_parity.py, which pins it against the database.
import { readFileSync } from "node:fs";

import { beforeAll, describe, expect, it, vi } from "vitest";

const EXPECTED = JSON.parse(readFileSync("src/tests/data/person_list_order.json", "utf8")).ascending;
const factories = {};

beforeAll(async () => {
    window.Alpine = { data: vi.fn((name, factory) => { factories[name] = factory; }) };
    await import("../../src/static/js/offline-client-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

function shuffled(values) {
    // Fixed permutation, independent of the expected order.
    return values.map((value, index) => [(index * 7 + 3) % values.length, value])
        .sort((a, b) => a[0] - b[0]).map(([, value]) => value);
}

async function listAt(url) {
    window.history.replaceState(null, "", url);
    window.crypto_session = { hasSessionKey: () => true };
    window.offlineFormFields = { formatTs: () => "" };
    const rows = shuffled(EXPECTED).map((pseudonym, index) => ({ pk: String(index).padStart(2, "0"), pseudonym }));
    window.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => rows) };
    const component = factories.offlineClientList();
    component.$el = document.createElement("div");
    await component.load();
    return component.filteredClients.map(person => person.pseudonym);
}

describe("offline person list order", () => {
    it("uses the online order for the default list", async () => {
        expect(await listAt("/clients/")).toEqual(EXPECTED);
    });

    it("uses the online order when sorting by pseudonym in both directions", async () => {
        expect(await listAt("/clients/?sort=own:base:pseudonym")).toEqual(EXPECTED);
        expect(await listAt("/clients/?sort=-own:base:pseudonym")).toEqual([...EXPECTED].reverse());
    });

    it("differs from a language-aware collator, which the server does not apply", () => {
        const collated = [...EXPECTED].sort(new Intl.Collator("de", { numeric: true }).compare);
        expect(collated).not.toEqual(EXPECTED);
        expect(collated.indexOf("anna")).toBeLessThan(collated.indexOf("Zora"));
    });
});
