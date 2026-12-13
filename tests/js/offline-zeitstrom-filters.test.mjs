import { beforeAll, expect, it, vi } from "vitest";

let factory;
beforeAll(async () => {
    window.Alpine = {data: (_name, build) => { factory = build; }};
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-zeitstrom.js");
    document.dispatchEvent(new Event("alpine:init"));
});

it("filters the local chronicle by application day and document type from the URL", async () => {
    document.body.dataset.appTimezone = "Europe/Berlin";
    window.appDateFields = { format: vi.fn(), language: () => "de" };
    window.offlineStore = { listOfflineEventsAggregated: async () => [
        {pk: "utc", occurred_at: "2026-09-18T22:30:00Z", document_type_pk: "contact", document_type_name: "Kontakt"},
        {pk: "wall", occurred_at: "2026-09-19T08:00", document_type_pk: "contact", document_type_name: "Kontakt"},
        {pk: "other", occurred_at: "2026-09-19T08:00", document_type_pk: "meeting", document_type_name: "Termin"},
        {pk: "old", occurred_at: "2026-09-18T11:00:00Z", document_type_pk: "contact", document_type_name: "Kontakt"},
    ] };
    history.replaceState(null, "", "/timeline/?date=2026-09-19&doc_type=contact");
    const page = factory();

    await page.load();

    expect(page.events.map((row) => row.pk)).toEqual(["utc", "wall"]);
    expect(page.documentTypes).toEqual([
        {value: "contact", label: "Kontakt"}, {value: "meeting", label: "Termin"},
    ]);
    page.selectedType = "";
    page.applyFilters();
    expect(location.search).toBe("?date=2026-09-19");
    expect(page.events.map((row) => row.pk)).toEqual(["utc", "wall", "other"]);
});

it("writes filters chosen under the home address to the timeline address", () => {
    history.replaceState(null, "", "/");
    const page = factory();

    page.clearFilters();
    expect(location.pathname + location.search).toBe("/");

    page.selectedDate = "2026-09-19";
    page.applyFilters();
    expect(location.pathname + location.search).toBe("/timeline/?date=2026-09-19");
});

it("moves a document type filter off the home address as well", () => {
    history.replaceState(null, "", "/?lang=de");
    const page = factory();

    page.clearFilters();
    expect(location.pathname + location.search).toBe("/?lang=de");

    page.selectedType = "contact";
    page.applyFilters();
    expect(location.pathname + location.search).toBe("/timeline/?lang=de&doc_type=contact");
});

it("marks only the protected entries in the timeline", async () => {
    document.body.dataset.appTimezone = "Europe/Berlin";
    window.appDateFields = { format: vi.fn(), language: () => "de" };
    window.offlineStore = { listOfflineEventsAggregated: async () => [
        { pk: "held", occurred_at: "2026-09-19T08:00", active_legal_hold: true },
        { pk: "free", occurred_at: "2026-09-19T09:00" },
    ] };
    history.replaceState(null, "", "/timeline/?date=2026-09-19");
    const page = factory();
    await page.load();
    expect(page.events.map(row => row.activeLegalHold)).toEqual([true, false]);
});
