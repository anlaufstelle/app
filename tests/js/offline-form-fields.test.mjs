// Refs #1519/#1828: Reine (this-freie) Helfer der Offline-Formularschicht
// (window.offlineFormFields). Die Feld-Helfer (fieldDescriptor/initialValue/
// buildFormData) waren bisher nur indirekt abgedeckt; die mit #1828 hierher
// konsolidierten frueheren Spiegel-Paare aus offline-client-view.js und
// offline-create.js (Datums-Inputs, WorkItem-Defaults, Datei-Marker-Text)
// werden direkt gepinnt.
import { describe, it, expect, beforeAll, afterEach, vi } from "vitest";

let helpers;

beforeAll(async () => {
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    helpers = window.offlineFormFields;
});

afterEach(() => {
    vi.useRealTimers();
    delete document.body.dataset.appTimezone;
});

describe("Link fields", () => {
    it("uses a native URL input and keeps the URL as a string for replay", () => {
        const url = "https://example.org/?a=1&b=2";
        const field = helpers.fieldDescriptor(
            {slug: "website", field_type: "link", is_required: true},
            {data_fields: {website: url}}
        );
        expect(field).toMatchObject({isPlainInput: true, isRequired: true, inputType: "url"});
        expect(helpers.buildFormData([field], {website: url})).toEqual({website: url});
        expect(helpers.linkHref(url)).toBe(url);
    });

    it.each([
        "//example.org", "https:///example.org", "javascript:alert(1)",
        "ftp://example.org", "https://example.org:65536", "https://example.org\\path",
        "https://example.org/a\x00b", "https://example.org/a b", "https://intranet", ""
    ])("does not link invalid cached values (%j)", (value) => {
        expect(helpers.linkHref(value)).toBeNull();
    });
});

describe("Datums-Input-Helfer (frueher Spiegel-Paare, Refs #1323/#1398)", () => {
    it("nowLocalInput liefert den datetime-local-Wert mit Padding", () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date(2026, 7, 5, 9, 4));
        expect(helpers.nowLocalInput()).toBe("2026-08-05T09:04");
    });

    it("preselects the time and date in the application time zone", () => {
        document.body.dataset.appTimezone = "Europe/Berlin";
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-08-05T22:04:59Z"));
        expect(helpers.nowLocalInput()).toBe("2026-08-06T00:04");
    });

    it("todayInput liefert das heutige Datum als date-Input-Wert", () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date(2026, 0, 31, 23, 59));
        expect(helpers.todayInput()).toBe("2026-01-31");
    });

    it("maxWorkItemDateInput liefert den 31.12. des Folgejahrs", () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date(2026, 7, 25));
        expect(helpers.maxWorkItemDateInput()).toBe("2027-12-31");
    });
});

describe("WorkItem-Form-Helfer (Feldnamen 1:1 zur Server-WorkItemForm)", () => {
    it("emptyWorkItemValues traegt exakt die WorkItemForm-Defaults", () => {
        expect(helpers.emptyWorkItemValues()).toEqual({
            item_type: "task",
            title: "",
            priority: "normal",
            due_date: "",
            due_time: "",
            remind_at: "",
            recurrence: "none",
            assigned_to: "",
        });
    });

    it("emptyWorkItemValues liefert pro Aufruf ein frisches Objekt", () => {
        expect(helpers.emptyWorkItemValues()).not.toBe(helpers.emptyWorkItemValues());
    });

    it("workItemFormData uebernimmt genau die acht Formularfelder", () => {
        const wiValues = {
            item_type: "hint",
            title: "T",
            priority: "urgent",
            due_date: "2026-09-01",
            due_time: "09:23",
            remind_at: "2026-08-30",
            recurrence: "none",
            assigned_to: "u-1",
            editing: true, // Komponenten-Zustand darf NICHT in den Replay-POST
        };
        expect(helpers.workItemFormData(wiValues)).toEqual({
            item_type: "hint",
            title: "T",
            priority: "urgent",
            due_date: "2026-09-01",
            due_time: "09:23",
            remind_at: "2026-08-30",
            recurrence: "none",
            assigned_to: "u-1",
        });
    });
});

describe("fileNote (Datei-Marker-Anzeigetext)", () => {
    it("einzelne Datei mit/ohne Namen", () => {
        expect(helpers.fileNote({ __file__: true, name: "a.pdf" })).toBe("Datei vorhanden (a.pdf)");
        expect(helpers.fileNote({ __file__: true })).toBe("Datei vorhanden");
    });

    it("Mehrfach-Marker mit Zaehler", () => {
        expect(helpers.fileNote({ __files__: true, count: 3 })).toBe("Dateien vorhanden (3)");
        expect(helpers.fileNote({ __files__: true })).toBe("Dateien vorhanden (0)");
    });

    it("kein Marker -> 'Keine Datei'", () => {
        expect(helpers.fileNote(null)).toBe("Keine Datei");
        expect(helpers.fileNote(undefined)).toBe("Keine Datei");
    });
});

describe("Feld-Helfer (Refs #1519, bisher nur indirekt abgedeckt)", () => {
    const fileField = { slug: "anhang", name: "Anhang", field_type: "file" };

    it("fieldDescriptor ruft fileNote nur fuer FILE-Felder", () => {
        const ev = { data_fields: { anhang: { __file__: true, name: "x" } } };
        const desc = helpers.fieldDescriptor(fileField, ev, helpers.fileNote);
        expect(desc.isFile).toBe(true);
        expect(desc.fileNote).toBe("Datei vorhanden (x)");

        const textDesc = helpers.fieldDescriptor(
            { slug: "notiz", name: "Notiz", field_type: "text" },
            { data_fields: {} },
            helpers.fileNote
        );
        expect(textDesc.isFile).toBe(false);
        expect(textDesc.fileNote).toBe("");
        expect(textDesc.isPlainInput).toBe(true);
        expect(textDesc.inputType).toBe("text");
    });

    it("initialValue normalisiert boolean/multi_select/Objekt-Marker", () => {
        expect(helpers.initialValue("boolean", "true")).toBe(true);
        expect(helpers.initialValue("boolean", "0")).toBe(false);
        expect(helpers.initialValue("multi_select", ["a"])).toEqual(["a"]);
        expect(helpers.initialValue("multi_select", "a")).toEqual(["a"]);
        expect(helpers.initialValue("multi_select", "")).toEqual([]);
        expect(helpers.initialValue("text", { __file__: true })).toBe("");
        expect(helpers.initialValue("text", 5)).toBe("5");
    });

    it("buildFormData ueberspringt FILE-Felder", () => {
        const fields = [
            { slug: "notiz", isFile: false },
            { slug: "anhang", isFile: true },
        ];
        expect(helpers.buildFormData(fields, { notiz: "n", anhang: "x" })).toEqual({ notiz: "n" });
    });
});

// Refs #1828: gemeinsame Anzeige-Formatierung (de-DE) — vorher sieben
// verstreute toLocaleString-/Datei-Marker-Varianten in sechs Dateien.
// Leere und unparsbare Werte ergeben "" (die Aufrufer setzen ihren eigenen
// Platzhalter wie "–" dahinter).
describe("Formatter formatTs/formatDate/formatValue", () => {
    it("formatTs: date and time in German application format", () => {
        const out = helpers.formatTs("2026-08-05T09:04:00");
        expect(out).toContain("05.08.2026");
        expect(out).toContain("09:04");
    });

    it("shows a server timestamp and a queued wall clock value at the same local time", () => {
        document.body.dataset.appTimezone = "Europe/Berlin";
        expect(helpers.formatTs("2026-08-05T22:04:59Z")).toBe("06.08.2026 00:04");
        expect(helpers.formatTs("2026-08-06T00:04:59")).toBe("06.08.2026 00:04");
        expect(helpers.formatDate("2026-08-06")).toBe("06.08.2026");
    });

    it("formatTs akzeptiert auch Date-Instanzen (Badge-Aufrufer)", () => {
        const out = helpers.formatTs(new Date(2026, 7, 5, 9, 4));
        expect(out).toContain("05.08.2026");
        expect(out).toContain("09:04");
    });

    it("formatTs: leer/ungueltig -> ''", () => {
        expect(helpers.formatTs("")).toBe("");
        expect(helpers.formatTs(null)).toBe("");
        expect(helpers.formatTs(undefined)).toBe("");
        expect(helpers.formatTs("garbage")).toBe("");
    });

    it("formatDate: date in German application format", () => {
        expect(helpers.formatDate("2026-08-05")).toBe("05.08.2026");
    });

    it("formatDate: leer/ungueltig -> ''", () => {
        expect(helpers.formatDate("")).toBe("");
        expect(helpers.formatDate(null)).toBe("");
        expect(helpers.formatDate("garbage")).toBe("");
    });

    it("formatValue: Datei-Marker, Objekte, null, Primitive", () => {
        expect(helpers.formatValue({ __file__: true, name: "a.pdf" })).toBe("[Datei: a.pdf]");
        expect(helpers.formatValue({ __file__: true })).toBe("[Datei: ]");
        expect(helpers.formatValue({ k: 1 })).toBe('{"k":1}');
        expect(helpers.formatValue(null)).toBe("");
        expect(helpers.formatValue(undefined)).toBe("");
        expect(helpers.formatValue(5)).toBe("5");
        expect(helpers.formatValue("x")).toBe("x");
    });
});

describe("Selection arrays across offline form initialization and submission", () => {
    it.each([[], ["a"], ["b", "a"], ["a", "b", "a"], ["comma,value", "quote'value"]])(
        "preserves values, type and order for %j",
        (...items) => {
            const current = items;
            const field = { slug: "selection", field_type: "multi_select", options: [] };
            const descriptor = helpers.fieldDescriptor(field, { data_fields: { selection: current } }, helpers.fileNote);
            const initial = helpers.initialValue(field.field_type, current);
            expect(Array.isArray(initial)).toBe(true);
            expect(initial).toEqual(current);
            expect(initial).not.toBe(current);
            const formData = helpers.buildFormData([descriptor], { selection: initial });
            expect(JSON.parse(JSON.stringify(formData))).toEqual({ selection: current });
        },
    );
});


describe("Own field slug values", () => {
    it.each(["constructor", "__proto__", "toString", "hasOwnProperty"])("preserves %s in submitted JSON", (slug) => {
        const result = helpers.buildFormData([{ slug, isFile: false }], { [slug]: ["a", "b", "a"] });
        expect(JSON.parse(JSON.stringify(result))).toEqual({ [slug]: ["a", "b", "a"] });
    });

    it.each(["constructor", "__proto__", "toString", "hasOwnProperty"])("ignores inherited form values for %s", (slug) => {
        const result = helpers.buildFormData([{ slug, isFile: false }], {});
        expect(result[slug]).toBeUndefined();
        const desc = helpers.fieldDescriptor({ slug, field_type: "file" }, { data_fields: {} }, (value) => value);
        expect(desc.fileNote).toBeNull();
    });
});
