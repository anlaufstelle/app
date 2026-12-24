// Refs #1476 (R10): Der Offline-Notiz-Export (conflict-list.js exportNote)
// schreibt entschluesselte Art.-9-PII als Klartext-Datei — er muss eine
// BEWUSSTE, protokollierte Aktion sein: erst Bestaetigung/Hinweis, dann
// Audit-Meldung (best-effort ueber die Offline-Replay-Queue), dann Download.
//
// conflict-list.js registriert die Alpine-Komponente ueber
// ``Alpine.data("conflictList", factory)`` im ``alpine:init``-Event. Wir fangen
// die Factory mit einem Alpine-Stub ab und treiben ``exportNote`` direkt.
import { describe, it, expect, beforeAll, beforeEach, afterEach, vi } from "vitest";

let factory;

beforeAll(async () => {
    window.Alpine = {
        data: (name, fn) => {
            if (name === "conflictList") factory = fn;
        },
    };
    // Refs #1828: der Audit-Endpunkt kommt aus url-patterns.js (ENDPOINTS) —
    // wie auf der echten Seite (offline_base.html) VOR conflict-list.js laden.
    await import("../../src/static/js/url-patterns.js");
    // Refs #1828: die gemeinsamen Formatter kommen aus offline-form-fields.js —
    // wie im Template VOR conflict-list.js laden.
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/conflict-list.js");
    document.dispatchEvent(new Event("alpine:init"));
    // URL.createObjectURL fehlt in jsdom -> stubben.
    window.URL.createObjectURL = vi.fn(() => "blob:stub");
    window.URL.revokeObjectURL = vi.fn();
});

function makeComponent() {
    const c = factory();
    c._confirmExportText = "warn";
    c._labelExported = "done";
    c._labelActionFailed = "fail";
    return c;
}

let enqueue;

beforeEach(() => {
    enqueue = vi.fn(() => Promise.resolve());
    window.offlineQueue = { enqueueRequest: enqueue };
    window.URL.createObjectURL.mockClear();
    window.URL.revokeObjectURL.mockClear();
    vi.spyOn(window.HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});

afterEach(() => {
    delete window.offlineQueue;
    vi.restoreAllMocks();
});

describe("R10 — exportNote als bewusste, protokollierte Aktion", () => {
    it("bricht ohne Bestaetigung ab: kein Audit, kein Download", async () => {
        vi.spyOn(window, "confirm").mockReturnValue(false);
        const c = makeComponent();
        await c.exportNote({ pk: "ev-1", noteText: "PII" });
        expect(enqueue).not.toHaveBeenCalled();
        expect(window.URL.createObjectURL).not.toHaveBeenCalled();
    });

    it("nach Bestaetigung: meldet den Export ans Audit-Endpoint und laedt herunter", async () => {
        vi.spyOn(window, "confirm").mockReturnValue(true);
        const c = makeComponent();
        await c.exportNote({ pk: "ev-1", noteText: "PII" });

        expect(enqueue).toHaveBeenCalledTimes(1);
        const [url, method, body, headers] = enqueue.mock.calls[0];
        expect(url).toBe("/api/v1/offline/audit/note-export/");
        expect(method).toBe("POST");
        expect(JSON.parse(body)).toEqual({ event_pk: "ev-1" });
        expect(headers["content-type"]).toBe("application/json");
        expect(headers["hx-request"]).toBe("true");

        expect(window.URL.createObjectURL).toHaveBeenCalledTimes(1);
        expect(c.feedback).toBe("done");
    });

    it("exportiert auch, wenn die Audit-Meldung fehlschlaegt (best-effort)", async () => {
        vi.spyOn(window, "confirm").mockReturnValue(true);
        window.offlineQueue = { enqueueRequest: vi.fn(() => Promise.reject(new Error("boom"))) };
        const c = makeComponent();
        await c.exportNote({ pk: "ev-2", noteText: "PII" });
        await Promise.resolve();
        expect(window.URL.createObjectURL).toHaveBeenCalledTimes(1);
        expect(c.feedback).toBe("done");
    });

    it("exportiert auch ohne geladene Offline-Queue", async () => {
        vi.spyOn(window, "confirm").mockReturnValue(true);
        delete window.offlineQueue;
        const c = makeComponent();
        await c.exportNote({ pk: "ev-3", noteText: "PII" });
        expect(window.URL.createObjectURL).toHaveBeenCalledTimes(1);
        expect(c.feedback).toBe("done");
    });
});

describe("#2187 — PII-freie Feldcodes im Dead-Letter-View-Model", () => {
    function deadItem(lastError) {
        const c = makeComponent();
        c._reasonText = { invalid: "Vom Server als ungültig abgelehnt" };
        return c._eventItem(
            {
                pk: "ev-dead",
                data: {
                    deadReason: "invalid",
                    documentTypeName: "Kontakt",
                    formData: {},
                    lastError,
                },
            },
            true,
        );
    }

    it("gibt Feldnamen und Fehlercodes fuer die Anzeige frei", () => {
        const item = deadItem(JSON.stringify({ occurred_at_fold: ["fold_required"], dauer: ["min_value"] }));
        expect(item.reasonText).toBe("Vom Server als ungültig abgelehnt");
        expect(item.fieldErrors).toEqual([
            { key: "occurred_at_fold", text: "occurred_at_fold (fold_required)" },
            { key: "dauer", text: "dauer (min_value)" },
        ]);
        expect(item.hasFieldErrors).toBe(true);
    });

    it("verwirft ein ungueltiges Feld, behaelt aber valide Geschwister", () => {
        const item = deadItem(
            JSON.stringify({
                occurred_at_fold: ["fold_required"],
                "notiz wert": ["invalid"],
                dauer: ["min_value"],
            }),
        );
        expect(item.fieldErrors).toEqual([
            { key: "occurred_at_fold", text: "occurred_at_fold (fold_required)" },
            { key: "dauer", text: "dauer (min_value)" },
        ]);
        expect(item.hasFieldErrors).toBe(true);
    });

    it("verwirft ein Feld mit ungueltigem Code, behaelt aber valide Geschwister", () => {
        const item = deadItem(
            JSON.stringify({ occurred_at_fold: ["fold_required"], notiz: ["Wert 02:30"], dauer: ["min_value"] }),
        );
        expect(item.fieldErrors).toEqual([
            { key: "occurred_at_fold", text: "occurred_at_fold (fold_required)" },
            { key: "dauer", text: "dauer (min_value)" },
        ]);
        expect(item.hasFieldErrors).toBe(true);
    });

    it("verwirft alle Felder, wenn jedes einzelne ungueltig ist", () => {
        const item = deadItem(JSON.stringify({ "notiz wert": ["invalid"], dauer: ["Wert 02:30"] }));
        expect(item.fieldErrors).toEqual([]);
        expect(item.hasFieldErrors).toBe(false);
    });

    it("behaelt alle Felder, wenn keines ungueltig ist", () => {
        const item = deadItem(JSON.stringify({ occurred_at: ["required"], dauer: ["min_value", "invalid"] }));
        expect(item.fieldErrors).toEqual([
            { key: "occurred_at", text: "occurred_at (required)" },
            { key: "dauer", text: "dauer (min_value, invalid)" },
        ]);
        expect(item.hasFieldErrors).toBe(true);
    });

    it("zeigt ein unbekanntes, aber syntaktisch sicheres Server-Feld", () => {
        const item = deadItem(JSON.stringify({ future_server_field: ["future_error_code"] }));
        expect(item.fieldErrors).toEqual([
            { key: "future_server_field", text: "future_server_field (future_error_code)" },
        ]);
        expect(item.hasFieldErrors).toBe(true);
    });

    it("laesst Dead-Events ohne lastError generisch", () => {
        const item = deadItem("");
        expect(item.fieldErrors).toEqual([]);
        expect(item.hasFieldErrors).toBe(false);
    });

    it.each([
        "kein-json",
        JSON.stringify({ occurred_at_fold: [{ code: "fold_required", value: "02:30" }] }),
        JSON.stringify({ occurred_at_fold: ["fold_required", "Wert 02:30"] }),
        JSON.stringify(["fold_required"]),
    ])("zeigt bei unerwartetem lastError-Inhalt fail-closed nichts an", (lastError) => {
        const item = deadItem(lastError);
        expect(item.fieldErrors).toEqual([]);
        expect(item.hasFieldErrors).toBe(false);
    });
});

// Refs #1828: Verhaltens-Pin der fuenf Listen-Aktionen VOR der Konsolidierung
// auf das gemeinsame _act-Skelett — nur "Verwerfen" ist confirm-pflichtig
// (S1-Regel im Dateikopf), jede Aktion laedt danach neu, frischt die
// Banner-Zaehler auf und meldet Erfolg/Fehler in der Feedback-Zeile.
describe("#1828 — Aktions-Skelett retry/discard/reapply", () => {
    let store;
    let refreshQueueCount;
    let refreshEditCounts;

    function makeActionComponent() {
        const c = factory();
        c._confirmDiscardText = "wirklich?";
        c._labelRetried = "retried";
        c._labelDiscarded = "discarded";
        c._labelActionFailed = "failed";
        return c;
    }

    beforeEach(() => {
        store = {
            listConflicts: vi.fn(async () => []),
            listDeadEvents: vi.fn(async () => []),
            listQueueEntries: vi.fn(async () => []),
            retryDeadEvent: vi.fn(async () => {}),
            discardDeadEvent: vi.fn(async () => {}),
            retryQueueEntry: vi.fn(async () => {}),
            reapplyQueueEntryWithServerVersion: vi.fn(async () => {}),
            discardQueueEntry: vi.fn(async () => {}),
        };
        window.offlineStore = store;
        refreshQueueCount = vi.fn();
        refreshEditCounts = vi.fn();
        window.offlineQueue = { refreshCount: refreshQueueCount };
        window.offlineEdit = { refreshCounts: refreshEditCounts };
        delete window.syncOrchestrator;
    });

    afterEach(() => {
        delete window.offlineStore;
        delete window.offlineEdit;
        delete window.syncOrchestrator;
    });

    it("retryDeadEvent: kein confirm, Erfolg -> reload + Zaehler + retried", async () => {
        const confirmSpy = vi.spyOn(window, "confirm");
        const c = makeActionComponent();
        await c.retryDeadEvent("ev-1");

        expect(confirmSpy).not.toHaveBeenCalled();
        expect(store.retryDeadEvent).toHaveBeenCalledWith("ev-1");
        expect(store.listConflicts).toHaveBeenCalled();
        expect(refreshQueueCount).toHaveBeenCalled();
        expect(refreshEditCounts).toHaveBeenCalled();
        expect(c.feedback).toBe("retried");
        expect(c.feedbackType).toBe("info");
    });

    it("discardDeadEvent: confirm-Abbruch tut nichts", async () => {
        vi.spyOn(window, "confirm").mockReturnValue(false);
        const c = makeActionComponent();
        await c.discardDeadEvent("ev-1");

        expect(store.discardDeadEvent).not.toHaveBeenCalled();
        expect(c.feedback).toBe("");
    });

    it("discardQueueEntry: nach confirm -> discarded-Feedback", async () => {
        vi.spyOn(window, "confirm").mockReturnValue(true);
        const c = makeActionComponent();
        await c.discardQueueEntry(7);

        expect(store.discardQueueEntry).toHaveBeenCalledWith(7);
        expect(c.feedback).toBe("discarded");
        expect(c.feedbackType).toBe("info");
    });

    it("Fehler in der Aktion -> ActionFailed-Feedback (error)", async () => {
        store.retryQueueEntry.mockRejectedValue(new Error("boom"));
        const c = makeActionComponent();
        await c.retryQueueEntry(7);

        expect(c.feedback).toBe("failed");
        expect(c.feedbackType).toBe("error");
    });

    it("reapplyQueueEntry: reaktiviert die Row und stoesst requestSync an", async () => {
        const requestSync = vi.fn();
        window.syncOrchestrator = { requestSync };
        const c = makeActionComponent();
        await c.reapplyQueueEntry(9);

        expect(store.reapplyQueueEntryWithServerVersion).toHaveBeenCalledWith(9);
        expect(requestSync).toHaveBeenCalled();
        expect(c.feedback).toBe("retried");
    });

    it("reapplyQueueEntry ohne Orchestrator: faellt auf replayQueue zurueck", async () => {
        const replayQueue = vi.fn(async () => {});
        window.offlineQueue = { refreshCount: refreshQueueCount, replayQueue };
        const c = makeActionComponent();
        await c.reapplyQueueEntry(9);

        expect(replayQueue).toHaveBeenCalled();
        expect(c.feedback).toBe("retried");
    });
});

it("uses the translated hold notice for rejected events and queue entries", () => {
    const c = makeComponent();
    c.$el = { dataset: { reasonLegalHold: "Hold notice", reasonInvalid: "Invalid" } };
    c.init();
    const event = c._eventItem({ pk: "ev-x", data: { deadReason: "legal-hold", canEdit: true } }, true);
    expect(event.reasonText).toBe("Hold notice");
    expect(event.showEditCorrectionHint).toBe(false);
    expect(c._queueItem({ id: 2, deadReason: "legal-hold" }, true).reasonText).toBe("Hold notice");
    expect(c._queueItem({ id: 3, deadReason: "invalid" }, true).reasonText).toBe("Invalid");
});

describe("#2720 — correction hint for a rejected edit", () => {
    function item(data) {
        const c = makeComponent();
        c._reasonText = { invalid: "Vom Server als ungültig abgelehnt" };
        return c._eventItem({ pk: "ev-x", data: { documentTypeName: "Kontakt", ...data } }, true);
    }

    it("is shown for a rejected edit of an existing event the person may edit", () => {
        expect(
            item({ deadReason: "invalid", canEdit: true, formData: { dauer: "11" } }).showEditCorrectionHint,
        ).toBe(true);
    });

    it("is shown for a rejected edit of a task the person may edit", () => {
        expect(item({ deadReason: "invalid", kind: "workitem", canEdit: true }).showEditCorrectionHint).toBe(true);
    });

    it("is not shown for a task whose stored edit does not carry the permission", () => {
        expect(item({ deadReason: "invalid", kind: "workitem" }).showEditCorrectionHint).toBe(false);
        expect(item({ deadReason: "invalid", kind: "workitem", canEdit: false }).showEditCorrectionHint).toBe(false);
    });

    it("is not shown for an event the person may not edit again", () => {
        expect(item({ deadReason: "invalid" }).showEditCorrectionHint).toBe(false);
        expect(item({ deadReason: "invalid", canEdit: false }).showEditCorrectionHint).toBe(false);
    });

    it("is not shown for a rejected create or another reason", () => {
        expect(item({ deadReason: "invalid", canEdit: true, wasNew: true }).showEditCorrectionHint).toBe(false);
        expect(item({ deadReason: "invalid", kind: "workitem", canEdit: true, wasNew: true }).showEditCorrectionHint).toBe(false);
        expect(item({ deadReason: "not-found", canEdit: true }).showEditCorrectionHint).toBe(false);
    });

    it("is shown for a refused new task of a person once the refusal names a field (#3350)", () => {
        const c = makeComponent();
        const refused = { kind: "workitem", wasNew: true, deadReason: "invalid", lastError: '{"document_type":["required"]}' };
        const hint = (row) => c._eventItem({ pk: "wi", clientPk: "person", ...row }, true).showEditCorrectionHint;
        expect(hint({ data: refused })).toBe(true);
        expect(hint({ data: refused, clientPk: "" })).toBe(false);
        expect(hint({ data: { ...refused, lastError: "{}" } })).toBe(false);
        expect(hint({ data: { ...refused, kind: undefined } })).toBe(false);
    });

    it("is not shown for a conflict entry", () => {
        const c = makeComponent();
        const conflict = c._eventItem({ pk: "ev-c", data: { deadReason: "invalid", canEdit: true } }, false);
        expect(conflict.showEditCorrectionHint).toBe(false);
    });
});

it("names a value by its field, also after the field changed its type", () => {
    // Refs #3350: the earlier value is sent beside the field under a name of its own.
    const names = ["code__previous", "code__previous1", "detail_priority__previous", "detail_priority", "code"];
    expect(names.map((name) => makeComponent()._unavailableField(name))).toEqual([
        { key: "code__previous", text: "code" }, { key: "code__previous1", text: "code" },
        { key: "detail_priority__previous", text: "priority" }, { key: "detail_priority", text: "priority" },
        { key: "code", text: "code" },
    ]);
});

it("names the billable mark and a rejected detail of a task as the person knows them", () => {
    // Refs #3386: neither the internal input name nor the prefix means anything to them.
    const component = makeComponent();
    component._labelBillable = "Billable";
    expect(component._unavailableField("_is_billable")).toEqual({ key: "_is_billable", text: "Billable" });
    const rejected = JSON.stringify({ detail_priority: ["max_value"], code: ["invalid"] });
    expect(component._deadFieldErrors(rejected).map((row) => row.text)).toEqual(["priority (max_value)", "code (invalid)"]);
});

it("exports the values of a task without the recorded field types", () => {
    const text = makeComponent()._buildNoteText({ code__previous: "desk", _field_types: ["code__previous:text"], title: "Call back" });
    expect(text).toBe("code__previous: desk\ntitle: Call back");
});
