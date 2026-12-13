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
    window.crypto_session = { hasSessionKey: () => true };
    window.offlineFormFields = { formatTs: () => "", formatDateTimeText: () => "", formatDateText: () => "" };
    window.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => rows) };
    const component = factories.offlineClientList();
    component.$el = document.createElement("div");
    await component.load();
    return component.clients;
}

async function listAt(url, rows, key = true) {
    window.history.replaceState(null, "", url);
    window.crypto_session = { hasSessionKey: () => key };
    window.offlineFormFields = { formatTs: () => "", formatDateTimeText: () => "", formatDateText: () => "" };
    window.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => rows) };
    const component = factories.offlineClientList();
    component.$el = document.createElement("div");
    await component.load();
    return component;
}

describe("offline person list ID link", () => {
    it("shows the first eight characters and names the pseudonym", async () => {
        const [row] = await loadRows([{ pk: "0f8fad5b-d9cb-469f-a165-70867728950e", pseudonym: "Pseudonym A" }]);

        expect(row.idShort).toBe("0f8fad5b…");
        expect(row.idLabel).toBe("0f8fad5b · Pseudonym A");
        expect(row.href).toBe("/clients/0f8fad5b-d9cb-469f-a165-70867728950e/");
    });

    it("labels the last contact with the shared online formats, table and phone card (Refs #2985)", async () => {
        window.crypto_session = { hasSessionKey: () => true };
        window.offlineFormFields = {
            formatTs: () => "numeric",
            formatDateTimeText: value => (value ? `datetime ${value}` : ""),
            formatDateText: value => (value ? `date ${value}` : ""),
        };
        window.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => [
            { pk: "1", pseudonym: "A", lastContact: "2026-10-13T11:00:00Z" },
            { pk: "2", pseudonym: "B", lastContact: null },
        ]) };
        const component = factories.offlineClientList();
        component.$el = document.createElement("div");
        await component.load();
        const [seen, never] = component.clients;
        expect([seen.lastContactLabel, seen.lastContactDateLabel]).toEqual(
            ["datetime 2026-10-13T11:00:00Z", "date 2026-10-13T11:00:00Z"]);
        expect([never.lastContactLabel, never.lastContactDateLabel]).toEqual(["–", ""]);
    });

    it("keeps a short ID unchanged", async () => {
        const [row] = await loadRows([{ pk: "42", pseudonym: "B" }]);

        expect(row.idShort).toBe("42");
        expect(row.idLabel).toBe("42 · B");
    });
});

describe("offline person list filters", () => {
    const people = [
        { pk: "3", pseudonym: "Z_Álex", contactStage: "identified", ageCluster: "u18", lastContact: null },
        { pk: "2", pseudonym: "Ä_Álex", contactStage: "identified", ageCluster: "u18", lastContact: "2026-10-13T11:00:00Z" },
        { pk: "1", pseudonym: "Y_Álex", contactStage: "identified", ageCluster: "u18", lastContact: "2026-10-13T11:00:00Z" },
        { pk: "0", pseudonym: "XY Álex", contactStage: "qualified", ageCluster: "u18" },
    ];

    it("reads q, stage, age and sort from the URL and keeps ties stable and nulls last", async () => {
        const list = await listAt("/clients/?q=_álex&stage=identified&age=u18&sort=-own:base:last_contact", people);
        expect(list.searchQuery).toBe("_álex");
        expect(list.filteredClients.map(person => person.pk)).toEqual(["1", "2", "3"]);
        list.updateFilter({target: { name: "sort", value: "own:base:pseudonym" }});
        // German rules like the online list (Refs #2983): "Ä_Álex" sorts with A, before Y and Z.
        expect(list.filteredClients.map(person => person.pk)).toEqual(["2", "1", "3"]);
    });

    it("does not persist newly typed text when another filter changes", async () => {
        const list = await listAt("/clients/?q=initial", people);
        list.searchQuery = "only in memory";
        list.updateFilter({target: { name: "age", value: "u18" }});
        expect(new URL(location.href).searchParams.get("q")).toBe("initial");
        expect(list.searchQuery).toBe("only in memory");
    });

    it("waits for composition to finish and keeps form submissions in the current document", async () => {
        document.body.innerHTML = `<form data-offline-list-search>
            <input><button type="button" data-offline-search-clear>Clear</button></form>`;
        const list = await listAt("/clients/?q=initial", people);
        list.init();
        try {
            const input = document.querySelector("input");
            expect(input.value).toBe("initial");
            input.value = "neu";
            input.dispatchEvent(new InputEvent("input", { isComposing: true }));
            expect(list.searchQuery).toBe("initial");
            input.dispatchEvent(new Event("compositionend"));
            expect(list.searchQuery).toBe("neu");
            expect(input.form.dispatchEvent(new Event("submit", { cancelable: true }))).toBe(false);
            expect(location.search).toBe("?q=initial");
        } finally {
            list.destroy();
            document.body.replaceChildren();
        }
    });

    it("requires choosing the local list before dropping unsupported filters", async () => {
        const list = await listAt("/clients/?q=_álex&f.test=secret&sort=own:field:test", people);
        expect(list.unsupported).toBe(true);
        expect(list.hasClients).toBe(false);
        list.showLocalStock();
        expect(list.unsupported).toBe(false);
        expect(new URL(location.href).searchParams.get("q")).toBe("_álex");
        expect(new URL(location.href).searchParams.has("f.test")).toBe(false);
        expect(list.hasClients).toBe(true);
    });

    it("distinguishes an unreadable store, empty stock and zero results", async () => {
        const locked = await listAt("/clients/", people, false);
        expect(locked.locked).toBe(true);
        expect(window.offlineStore.listOfflineClientsDetailed).not.toHaveBeenCalled();
        const empty = await listAt("/clients/", []);
        expect(empty.emptyStock).toBe(true);
        const noMatch = await listAt("/clients/?q=unmatched", people);
        expect(noMatch.noMatches).toBe(true);
        expect(noMatch.emptyStock).toBe(false);
        delete window.crypto_session;
    });
});

describe("offline person list result count", () => {
    it("reads its labels from the list root, not from the element showing the count", async () => {
        window.history.replaceState(null, "", "/clients/");
        window.crypto_session = { hasSessionKey: () => true };
        window.offlineFormFields = { formatTs: () => "", formatDateTimeText: () => "", formatDateText: () => "" };
        window.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => [
            { pk: "1", pseudonym: "A" }, { pk: "2", pseudonym: "B" }, { pk: "3", pseudonym: "C", isActive: false },
        ]) };
        const list = factories.offlineClientList();
        list.$el = document.createElement("div");
        list.$el.dataset.resultOneLabel = "1 Person";
        list.$el.dataset.resultCountLabel = "{count} Personen";
        await list.load();
        // Alpine binds $el to the element of each expression: x-text on the count span.
        list.$el = document.createElement("span");

        expect(list.resultMessage).toBe("2 Personen");
        list.searchQuery = "A";
        expect(list.resultMessage).toBe("1 Person");
        delete window.crypto_session;
    });
});
