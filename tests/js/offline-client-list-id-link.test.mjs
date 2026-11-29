import { beforeAll, describe, expect, it, vi } from "vitest";

// Refs #2946: the offline person list mirrors components/_list_id.html for its ID link.
const factories = {};

beforeAll(async () => {
    window.Alpine = {
        data: vi.fn((name, factory) => {
            factories[name] = factory;
        }),
    };
    await import("../../src/static/js/offline-client-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

async function loadRows(rows) {
    window.offlineFormFields = { formatTs: () => "" };
    window.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => rows) };
    const component = factories.offlineClientList();
    component.$el = document.createElement("div");
    await component.load();
    return component.clients;
}

describe("offline person list ID link", () => {
    it("shows the first eight characters and names the pseudonym", async () => {
        const [row] = await loadRows([{ pk: "0f8fad5b-d9cb-469f-a165-70867728950e", pseudonym: "Pseudonym A" }]);

        expect(row.idShort).toBe("0f8fad5b…");
        expect(row.idLabel).toBe("0f8fad5b · Pseudonym A");
        expect(row.href).toBe("/clients/0f8fad5b-d9cb-469f-a165-70867728950e/");
    });

    it("keeps a short ID unchanged", async () => {
        const [row] = await loadRows([{ pk: "42", pseudonym: "B" }]);

        expect(row.idShort).toBe("42");
        expect(row.idLabel).toBe("42 · B");
    });
});
