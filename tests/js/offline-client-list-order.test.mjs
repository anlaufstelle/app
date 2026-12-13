// Refs #2983, decision 6: the offline person list keeps the order of the online
// list. The server compares names with the ICU collation de_natural (German rules,
// numbers by value), the device with Intl.Collator("de", {numeric: true}) and code
// points where the collator sees two names as equal. The expected order is shared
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

async function listAt(url, toStoreRow = (pseudonym, pk) => ({ pk, pseudonym })) {
    window.history.replaceState(null, "", url);
    window.crypto_session = { hasSessionKey: () => true };
    window.offlineFormFields = { formatTs: () => "" };
    const rows = shuffled(EXPECTED).map((pseudonym, index) => toStoreRow(pseudonym, String(index).padStart(2, "0")));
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

    it("compares the stage and age labels with the same rules", async () => {
        const byStage = await listAt("/clients/?sort=own:base:stage",
            (label, pk) => ({ pk, pseudonym: "P" + pk, contactStage: "s" + pk, contactStageDisplay: label }));
        const byAge = await listAt("/clients/?sort=-own:base:age",
            (label, pk) => ({ pk, pseudonym: "P" + pk, ageCluster: "a" + pk, ageClusterDisplay: label }));
        const labelOf = pseudonym => shuffled(EXPECTED)[Number(pseudonym.slice(1))];
        expect(byStage.map(labelOf)).toEqual(EXPECTED);
        expect(byAge.map(labelOf)).toEqual([...EXPECTED].reverse());
    });

    it("breaks a tie on the label by the ascending key in both directions", async () => {
        const rows = (pseudonym, pk) => ({ pk, pseudonym, contactStage: "x", contactStageDisplay: "Gleich" });
        const ascending = await listAt("/clients/?sort=own:base:stage", rows);
        const descending = await listAt("/clients/?sort=-own:base:stage", rows);
        // The store rows carry the keys "00", "01", ... in the shuffled order.
        expect(ascending).toEqual(shuffled(EXPECTED));
        expect(descending).toEqual(shuffled(EXPECTED));
    });
});

it("keeps the person's effective legal hold visible in the list", async () => {
    window.history.replaceState(null, "", "/clients/");
    window.crypto_session = { hasSessionKey: () => true };
    window.offlineFormFields = { formatTs: () => "" };
    window.offlineStore = { listOfflineClientsDetailed: async () => [
        { pk: "A", pseudonym: "A", active_legal_hold: true },
        { pk: "B", pseudonym: "B" },
    ] };
    const page = factories.offlineClientList();
    page.$el = document.createElement("div");
    await page.load();
    expect(page.filteredClients.map(row => row.activeLegalHold)).toEqual([true, false]);
});
