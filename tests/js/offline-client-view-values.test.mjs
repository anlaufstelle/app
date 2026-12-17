import { afterEach, beforeAll, expect, it, vi } from "vitest";

let factory;
beforeAll(async () => {
    window.Alpine = { addInitSelector: vi.fn(), directive: vi.fn(), data: (name, value) => { if (name === "offlineClientView") factory = value; } };
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-client-view.js");
    document.dispatchEvent(new Event("alpine:init"));
});

it("renders option and translated boolean labels without changing stored values or ISO dates", async () => {
    const fields = [
        { slug: "kind", name: "Kind", field_type: "select", options: [{ value: "other", label: "Other label" }] },
        { slug: "flags", name: "Flags", field_type: "multi_select", options: [{ value: "a", label: "Option A" }] },
    ];
    const values = { kind: "other", flags: ["a", "unknown", "a"], active: false, enabled: true, date: "2026-10-14", time: "13:45", unknown: "retired", empty: null };
    const cached = { documentTypes: [{ pk: "type-1", fields }], events: [{ pk: "event-1", document_type_pk: "type-1", data_fields: values }], lastSynced: Date.now() };
    const before = JSON.parse(JSON.stringify(values));
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    const component = factory();
    component.$el = document.createElement("div");
    component.$el.dataset.i18nYes = "Translated yes";
    component.$el.dataset.i18nNo = "Translated no";
    component._pk = "client-1";
    await component.load();
    expect(component.available).toBe(true);
    expect(component.data.events[0].data_fields_pairs).toEqual([
        { slug: "kind", label: "Kind", value_fmt: "Other label" },
        { slug: "flags", label: "Flags", value_fmt: "Option A\nunknown\nOption A" },
        { slug: "active", label: "active", value_fmt: "Translated no" },
        { slug: "enabled", label: "enabled", value_fmt: "Translated yes" },
        { slug: "date", label: "date", value_fmt: "2026-10-14" },
        { slug: "time", label: "time", value_fmt: "13:45" },
        { slug: "unknown", label: "unknown", value_fmt: "retired" },
        { slug: "empty", label: "empty", value_fmt: "" },
    ]);
    expect(values).toEqual(before);
});


afterEach(() => { document.documentElement.lang = ""; document.body.innerHTML = ""; });

it("renders typed person fields with metadata and preserves their values", async () => {
    const cached = {
        client: {
            data_fields: { "client-notes": "Private note", flags: ["a"] },
            field_metadata: [
                { slug: "client-notes", name: "Notes", field_type: "textarea" },
                { slug: "flags", name: "Flags", field_type: "multi_select", options: [{ value: "a", label: "First" }] },
            ],
        },
        events: [],
        lastSynced: Date.now(),
    };
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    await component.load();
    expect(component.data.client.data_fields_pairs).toEqual([
        { slug: "client-notes", label: "Notes", value_fmt: "Private note" },
        { slug: "flags", label: "Flags", value_fmt: "First" },
    ]);
    expect(component.data.client.has_data_fields).toBe(true);
    expect(cached.client.data_fields.flags).toEqual(["a"]);
});

it.each(["de", "en"])("formats offline date/time displays in app language %s without changing stored values", async language => {
    document.documentElement.lang = language;
    const values = { date: "2026-10-14", time: "13:45:17", text: "2026-10-14" };
    const cached = {
        documentTypes: [{ pk: "type-1", fields: [
            { slug: "date", name: "Date", field_type: "date" },
            { slug: "time", name: "Time", field_type: "time" },
            { slug: "text", name: "Text", field_type: "text" },
        ] }],
        events: [{ pk: "event-1", document_type_pk: "type-1", occurred_at: "2026-10-14T13:45:00", data_fields: values }],
        lastSynced: Date.now(),
    };
    const before = JSON.parse(JSON.stringify(cached));
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    await component.load();
    const display = language === "de" ? "14.10.2026" : "2026-10-14";
    expect(component.data.events[0].data_fields_pairs).toEqual([
        { slug: "date", label: "Date", value_fmt: display },
        { slug: "time", label: "Time", value_fmt: "13:45:17" },
        { slug: "text", label: "Text", value_fmt: "2026-10-14" },
    ]);
    // Refs #2985: the chronicle reads like the online dossier (DATETIME_FORMAT), field values keep the input format.
    expect(component.data.events[0].occurred_at_fmt).toBe(
        language === "de" ? "14. Oktober 2026 13:45" : "Oct. 14, 2026, 1:45 p.m.");
    expect(window.offlineFormFields.formatDate("2026-10-14")).toBe(display);
    expect(window.offlineFormFields.formatTs(new Date(2026, 9, 14, 13, 45))).toBe(display + " 13:45");
    expect(values).toEqual(before.events[0].data_fields);
    expect(cached.events[0].occurred_at).toBe(before.events[0].occurred_at);
});

it("hides configured, inactive and orphaned read fields while retaining offline edit values", async () => {
    const values = { visible: "Shown", hidden: "Editable", retired: "Retained" };
    const fields = [
        { slug: "visible", name: "Visible", field_type: "text", show_in_read_views: true },
        { slug: "hidden", name: "Hidden", field_type: "text", show_in_read_views: false },
    ];
    const cached = {
        client: { data_fields: values, field_metadata: fields, hidden_read_slugs: ["retired"] },
        documentTypes: [{ pk: "type-1", fields }],
        events: [{ pk: "event-1", document_type_pk: "type-1", data_fields: values, hidden_read_slugs: ["retired"], can_edit: true }],
        lastSynced: Date.now(),
    };
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    await component.load();
    for (const owner of [component.data.client, component.data.events[0]]) {
        expect(owner.data_fields_pairs).toEqual([{ slug: "visible", label: "Visible", value_fmt: "Shown" }]);
        expect(owner.data_fields).toEqual(values);
    }
    component.startEdit(component.data.events[0]);
    expect(component.editValues.hidden).toBe("Editable");
    expect(component.editFields.map(field => field.slug)).toContain("hidden");
});

it("does not show an empty read section when every stored value is hidden", async () => {
    const cached = {
        client: { data_fields: { hidden: "Kept" }, hidden_read_slugs: ["hidden"] },
        events: [{ pk: "event-1", data_fields: { hidden: "Kept" }, hidden_read_slugs: ["hidden"] }],
        lastSynced: Date.now(),
    };
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    await component.load();
    for (const owner of [component.data.client, component.data.events[0]]) {
        expect(owner.data_fields_pairs).toEqual([]);
        expect(owner.has_data_fields).toBe(false);
        expect(owner.data_fields.hidden).toBe("Kept");
    }
});

it("links only valid and visible typed URLs on cached person and event details", async () => {
    const url = "https://example.org/?a=1&b=2";
    const values = { website: url, invalid: "javascript:legacy()", hidden: url, notes: url };
    const fields = [
        { slug: "website", name: "Website", field_type: "link" },
        { slug: "invalid", name: "Invalid", field_type: "link" },
        { slug: "hidden", name: "Hidden", field_type: "link", show_in_read_views: false },
        { slug: "notes", name: "Notes", field_type: "text" },
    ];
    const cached = {
        client: { data_fields: values, field_metadata: fields },
        documentTypes: [{ pk: "type-1", fields }],
        events: [{ pk: "event-1", document_type_pk: "type-1", data_fields: values }],
        lastSynced: Date.now(),
    };
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    await component.load();
    for (const owner of [component.data.client, component.data.events[0]]) {
        expect(owner.data_fields_pairs).toEqual([
            { slug: "website", label: "Website", value_fmt: url, link_href: url },
            { slug: "invalid", label: "Invalid", value_fmt: "javascript:legacy()", link_href: null },
            { slug: "notes", label: "Notes", value_fmt: url },
        ]);
    }
});

it("keeps stale person tasks out of the offline view when the facility disables them", async () => {
    const cached = {
        workitems: [{ pk: "task-1", title: "Saved task" }],
        assignableUsers: [{ pk: "staff-1" }],
        lastSynced: Date.now(),
    };
    window.offlineClient = { getOfflineClient: vi.fn(async () => cached) };
    window.offlineStore = { getOfflineFacility: vi.fn(async () => ({ features: ["handover"] })) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client-1";
    await component.load();
    expect(component.hasWorkitems).toBe(false);
    expect(component.canCreateWorkItem).toBe(false);
    expect(component.data.workitems).toEqual([]);
    expect(cached.workitems[0].title).toBe("Saved task");

    window.offlineStore.getOfflineFacility.mockResolvedValue(null);
    await component.load();
    expect(component.hasWorkitems).toBe(true);
    expect(component.canCreateWorkItem).toBe(true);
    delete window.offlineStore;
});

it.each(["new", "modified", "conflict", "dead"])("requires current read permission for %s fields", async localStatus => {
    const fields = [{ slug: "hidden", show_in_read_views: false }, { slug: "unspecified" }];
    const data = { hidden: "hidden", unspecified: "unknown", removed: "removed" };
    window.offlineClient = { getOfflineClient: async () => ({
        documentTypes: [{ pk: "contact", fields }],
        events: [{ pk: "event", localStatus, document_type_pk: "contact", data_fields: data }],
    }) };
    const component = factory();
    component.$el = document.createElement("div");
    component._pk = "client";
    await component.load();
    expect(component.data.events[0].data_fields_pairs).toEqual([]);
    expect(component.data.events[0].has_data_fields).toBe(false);
});
