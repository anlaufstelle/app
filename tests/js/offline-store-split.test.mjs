// Refs #1838 (Integrator-Auflage 1): Der 4-Datei-Split teilt die privaten
// Krypto-/DB-Helfer ueber einen VERBRAUCHBAREN internen Kanal
// (window.__offlineStoreInternals). Diese Suite pinnt die
// Sicherheits-Invarianten der Konstruktion — sonst schuetzt sie nur per
// Konvention:
//   (a) Nach dem Laden aller vier Dateien ist der Slot komplett abgeraeumt.
//   (b) Die Fassade window.offlineStore traegt EXAKT die Vor-Split-Keys —
//       insbesondere keine Krypto-Primitive/Interna (R8/#1476: ein
//       Fassaden-Export der Internals waere ein Entschluesselungs-Orakel).
//   (c) Die Module bleiben nach dem Abraeumen voll funktionsfaehig
//       (Closure-Referenzen, kein Spaet-Zugriff auf den Slot).
//
// Echter Stack wie offline-store-aad.test.mjs: Dexie + echte WebCrypto.
import Dexie from "dexie";
import { beforeAll, describe, expect, it, vi } from "vitest";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

let store;

// Öffentliche Fassade seit dem Split, ergänzt um dokumentierte APIs.
// toEqual sichert die vereinbarten Keys in beide Richtungen ab.
const EXPECTED_FACADE_KEYS = [
    "db",
    "putEncrypted",
    "getDecrypted",
    "listDecrypted",
    "listNotices",
    "discardNotice",
    "deleteRow",
    "deleteConfirmedDraft",
    "purgeAll",
    "purgeExpired",
    "purgeExpiredBundles",
    "count",
    "getMetaValue",
    "setMetaValue",
    "saveClientBundle",
    "getOfflineClient",
    "listOfflineClients",
    "listOfflineClientsDetailed",
    "listOfflineEventsAggregated",
    "listOfflineWorkItemsAggregated",
    "removeOfflineClient",
    "removeUnreadableClient",
    "removeRefusedClient",
    "beginClientRequest",
    "endClientRequest",
    "isClientOffline",
    "isClientCopyOutdated",
    "countOfflineClients",
    "revalidateCachedClient",
    "revalidateCachedClients",
    "saveFacilityBundle",
    "getOfflineFacility",
    "getAccountList",
    "allowsCachedClients",
    "isModuleEnabled",
    "revalidateCachedFacility",
    "pageFacilityId",
    "applyClientRevocations",
    "isRevocationPending",
    "saveOfflineEdit",
    "getOfflineEvent",
    "listModifiedEvents",
    "listConflicts",
    "countUnsyncedEvents",
    "countConflictEvents",
    "countDeadEvents",
    "hasUnsyncedEventsFor",
    "countUnsyncedEventsFor",
    "hasUnsyncedData",
    "hasReplayableWork",
    "updateEventLocalStatus",
    "saveConflictState",
    "clearOfflineEdit",
    "discardOfflineEdit",
    "assertOwnRow",
    "claimForTransfer",
    "markEventDead",
    "listDeadEvents",
    "retryDeadEvent",
    "unavailableFieldNames",
    "facilityRefusal",
    "saveQueueEntryInFacility",
    "discardDeadEvent",
    "listQueueEntries",
    "listTallyQueueState",
    "enqueueStatusChange",
    "retryQueueEntry",
    "retryQueueEntryWithoutUnavailableFields",
    "getQueuedForm",
    "reapplyQueueEntryWithServerVersion",
    "discardQueueEntry",
    "countQueueByStatus",
    "ensurePersistentStorage",
    "getStorageEstimate",
    "getPersistStatus",
    "TTL_MS",
    "MAX_OFFLINE_CLIENTS",
    "BUNDLE_SCHEMA_VERSION",
    "FACILITY_BUNDLE_SCHEMA_VERSION",
];

// Refs #1994: Beleg-Zaehler fuer den Harness-Selbsttest weiter unten. Sie
// werden genau um den Harness-Aufruf herum erhoben — spaetere Registrierungen
// (Teil-Lade-Szenarien, crypto.js) duerfen sie nicht verfaelschen.
let harnessDclRegistrations;
let harnessPagehideRegistrations;
let readyStateAfterHarness;

beforeAll(async () => {
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    const docSpy = vi.spyOn(document, "addEventListener");
    const winSpy = vi.spyOn(window, "addEventListener");
    try {
        await importOfflineStoreModules();
        harnessDclRegistrations = docSpy.mock.calls.filter((c) => c[0] === "DOMContentLoaded").length;
        harnessPagehideRegistrations = winSpy.mock.calls.filter((c) => c[0] === "pagehide").length;
    } finally {
        docSpy.mockRestore();
        winSpy.mockRestore();
    }
    readyStateAfterHarness = document.readyState;
    store = window.offlineStore;
});

describe("#1838 — Verbrauchs-Slot des offline-store-Verbunds", () => {
    it("(a) der interne Kanal ist nach dem Laden komplett abgeraeumt", () => {
        expect(window.__offlineStoreInternals).toBeUndefined();
        expect("__offlineStoreInternals" in window).toBe(false);
    });

    it("(b) die Fassade traegt exakt die dokumentierten Keys — keine Interna", () => {
        expect(Object.keys(store).sort()).toEqual([...EXPECTED_FACADE_KEYS].sort());
    });

    it("(b) Krypto-Primitive sind ueber die Fassade nicht erreichbar (R8)", () => {
        expect(store.encryptPayload).toBeUndefined();
        expect(store.decryptPayload).toBeUndefined();
        expect(store._crypto).toBeUndefined();
        expect(store._aad).toBeUndefined();
        expect(store._internals).toBeUndefined();
        expect(store.take).toBeUndefined();
        // Kein Fassaden-Key beginnt mit "_" (die Interna-Namenskonvention).
        expect(Object.keys(store).filter((k) => k.startsWith("_"))).toEqual([]);
    });

    it("(c) der Verbund bleibt nach dem Abraeumen voll funktionsfaehig", async () => {
        // Verschluesselter Schreib-/Lese-Roundtrip NACH dem Slot-Abraeumen:
        // putEncrypted/listDecrypted leben in offline-db.js und brauchen die
        // Krypto-Closure aus dem laengst konsumierten Einmal-Handshake.
        const id = await store.putEncrypted("queue", {
            url: "/split-pin/",
            createdAt: Date.now(),
            retryAfter: 0,
            localStatus: null,
            data: { method: "POST", body: "split=1", headers: {} },
        });
        const rows = await store.listDecrypted("queue", (r) => r.url === "/split-pin/");
        expect(rows).toHaveLength(1);
        expect(rows[0].data).toEqual({ method: "POST", body: "split=1", headers: {} });
        await store.deleteRow("queue", id);
    });

    it("overlays queued status changes only while their task version is current", async () => {
        const pk = "11111111-1111-4111-8111-111111111111";
        const url = `/partials/workitems/${pk}/status/`;
        const createdAt = Date.now();
        const writeStatus = expected => store.enqueueStatusChange({
            url, createdAt, data: { method: "POST", body: `status=done&expected_updated_at=${expected}` },
        });
        try {
            await store.saveOfflineEdit({
                pk, localStatus: "clean",
                data: { kind: "workitem", canEdit: true, expectedUpdatedAt: "v1", formData: { title: "Standalone" } },
            });
            await writeStatus("outdated");
            expect(await store.listOfflineWorkItemsAggregated()).toMatchObject([{ pk, statusChange: true, status: "open" }]);
            await writeStatus("v1");
            expect(await store.listOfflineWorkItemsAggregated()).toMatchObject([
                { pk, statusChange: true, status: "done", completed_at: createdAt },
            ]);
            await store.db.queue.where("url").equals(url).modify({ localStatus: "conflict" });
            expect(await store.listOfflineWorkItemsAggregated()).toMatchObject([{ pk, statusChange: true, status: "open" }]);
        } finally {
            await store.db.queue.where("url").equals(url).delete();
            await store.clearOfflineEdit(pk);
        }
    });

    it("stores the confirmed version without clearing a newer local edit", async () => {
        const pk = "22222222-1111-4111-8111-111111111111";
        const replayed = { kind: "workitem", expectedUpdatedAt: "v1", formData: { title: "First edit" } };
        const otherEdit = { ...replayed, formData: { title: "Other edit" } };
        const confirmed = { updatedAt: "v2", previousData: replayed };
        try {
            await store.saveOfflineEdit({ pk, localStatus: "modified", data: otherEdit });
            await store.updateEventLocalStatus(pk, "clean", confirmed);
            // The newer edit stays unsent; Refs #2983: it now builds on the confirmed version.
            expect(await store.getOfflineEvent(pk)).toMatchObject({
                localStatus: "modified", data: { ...otherEdit, expectedUpdatedAt: "v2" },
            });

            await store.saveOfflineEdit({ pk, localStatus: "modified", data: replayed });
            await store.updateEventLocalStatus(pk, "clean", confirmed);
            expect(await store.getOfflineEvent(pk)).toMatchObject({ localStatus: "clean", data: { expectedUpdatedAt: "v2" } });
        } finally {
            await store.clearOfflineEdit(pk);
        }
    });

    // Refs #2983 (B6): an edit made while the replay was in flight builds on the
    // version just sent; it must carry the confirmed token, or its own replay
    // would report a conflict with the person's previous save.
    it("moves a newer local edit onto the confirmed version only when it shares the sent token", async () => {
        const pk = "22222222-2222-4222-8222-222222222222";
        const replayed = { kind: "workitem", expectedUpdatedAt: "v1", formData: { title: "First edit" } };
        const confirmed = { updatedAt: "v2", previousData: replayed };
        try {
            const newer = { ...replayed, formData: { title: "Second edit" } };
            await store.saveOfflineEdit({ pk, localStatus: "modified", data: newer });
            await store.updateEventLocalStatus(pk, "clean", confirmed);
            expect(await store.getOfflineEvent(pk)).toMatchObject({
                localStatus: "modified", data: { formData: { title: "Second edit" }, expectedUpdatedAt: "v2" },
            });

            const unrelated = { ...replayed, expectedUpdatedAt: "v9", formData: { title: "Other base" } };
            await store.saveOfflineEdit({ pk, localStatus: "modified", data: unrelated });
            await store.updateEventLocalStatus(pk, "clean", confirmed);
            expect(await store.getOfflineEvent(pk)).toMatchObject({ localStatus: "modified", data: unrelated });

            await store.saveOfflineEdit({ pk, localStatus: "conflict", data: newer });
            await store.updateEventLocalStatus(pk, "clean", confirmed);
            expect(await store.getOfflineEvent(pk)).toMatchObject({ localStatus: "conflict", data: { expectedUpdatedAt: "v1" } });
        } finally {
            await store.clearOfflineEdit(pk);
        }
    });

    it.each(["current", "stale", "modified", "linked"])(
        "refreshes a clean standalone after status replay (%s local envelope)", async (condition) => {
            await import("../../src/static/js/offline-queue.js");
            const pk = "33333333-1111-4111-8111-111111111111";
            const url = `/partials/workitems/${pk}/status/`;
            const previousVersion = "2026-10-08T10:00:00.000001+00:00";
            const confirmedVersion = "2026-10-08T10:01:00.000002+00:00";
            const revocationCheck = vi.spyOn(store, "isRevocationPending").mockResolvedValue(false);
            vi.stubGlobal("csrfUtils", { fromMeta: () => "current-csrf" });
            vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
                pk, updated_at: confirmedVersion,
                workitem_status: { status: "in_progress", completed_at: null, assigned_to_pk: "7" },
            }), { headers: { "X-Offline-Replay-Result": "saved" } })));
            const original = {
                pk, clientPk: condition === "linked" ? "person" : "",
                localStatus: condition === "modified" ? "modified" : "clean",
                data: {
                    kind: "workitem", canEdit: true,
                    expectedUpdatedAt: condition === "stale" ? confirmedVersion : previousVersion,
                    formData: { title: "Standalone", assigned_to: "" },
                },
            };
            try {
                await store.saveOfflineEdit(original);
                await window.offlineQueue.enqueueRequest(url, "POST",
                    new URLSearchParams({ status: "in_progress", expected_updated_at: previousVersion }).toString(), {});
                await window.offlineQueue.replayQueue();
                expect(await store.db.queue.where("url").equals(url).count()).toBe(0);

                if (condition === "current") {
                    expect(await store.listOfflineWorkItemsAggregated()).toMatchObject([
                        { pk, status: "in_progress", updated_at: confirmedVersion, assigned_to_pk: "7", localStatus: "clean" },
                    ]);
                    expect((await store.db.events.get(pk)).data).not.toHaveProperty("status");
                    await import("../../src/static/js/offline-edit.js");
                    await window.offlineEdit.markWorkItemModified(pk, { title: "Revised", assigned_to: "7" });
                    expect(await store.listOfflineWorkItemsAggregated()).toMatchObject([
                        { pk, title: "Revised", status: "in_progress", updated_at: confirmedVersion, localStatus: "modified" },
                    ]);
                } else {
                    expect(await store.getOfflineEvent(pk)).toMatchObject(original);
                }
            } finally {
                revocationCheck.mockRestore();
                vi.unstubAllGlobals();
                await store.db.queue.where("url").equals(url).delete();
                await store.clearOfflineEdit(pk);
            }
        }
    );

    it("(d) online-Fallback treibt Widerruf + Revalidierung ueber die Fassade", async () => {
        // Regression: the online listener used identifiers from unrelated IIFE
        // scopes when central sync was absent. Its catch block swallowed the
        // ReferenceError, disabling revocation purges on reconnect. Exercise the
        // listener through the store facade to cover revocation and revalidation.
        delete window.syncOrchestrator;
        const origApply = store.applyClientRevocations;
        const origReval = store.revalidateCachedClients;
        const applySpy = vi.fn(async () => ({ status: "ok" }));
        const revalSpy = vi.fn(async () => {});
        store.applyClientRevocations = applySpy;
        store.revalidateCachedClients = revalSpy;
        try {
            window.dispatchEvent(new Event("online"));
            await vi.waitFor(() => {
                expect(applySpy).toHaveBeenCalledTimes(1);
                expect(revalSpy).toHaveBeenCalledTimes(1);
            });
        } finally {
            store.applyClientRevocations = origApply;
            store.revalidateCachedClients = origReval;
        }
    });
});

// Teil-Lade-Szenarien: eigene Import-Sequenzen, die BEWUSST den
// Makrotask-Fallback von offline-db.js nehmen (readyState bleibt "complete").
// Refs #1994: Der gemeinsame Loader-Helper laeuft seit dem Umbau ueber den
// echten DOMContentLoaded-Pfad und braucht keine Fake-Timer mehr — hier
// bleiben sie, weil genau dieser Fallback-Zweig gepinnt werden soll (die
// Fake-Timer halten den 0ms-Disarm an, bis alle Dateien geladen sind, und
// runAllTimers() feuert ihn danach).
async function loadPartial(files) {
    vi.resetModules();
    vi.useFakeTimers();
    try {
        for (const f of files) {
            await import(/* @vite-ignore */ "../../src/static/js/" + f);
        }
        vi.runAllTimers();
    } finally {
        vi.useRealTimers();
    }
}

describe("#1838 — Fail-loud bei Ausfall eines mittleren Moduls", () => {
    let errorSpy;
    let prevStore;

    async function partialWithSpy(files) {
        errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
        prevStore = window.offlineStore;
        delete window.offlineStore;
        delete window.__offlineStoreInternals;
        await loadPartial(files);
        return errorSpy.mock.calls.map((c) => String(c[0]));
    }

    function restore() {
        errorSpy.mockRestore();
        window.offlineStore = prevStore;
    }

    it("meldet ein fehlendes offline-bundles.js hoerbar (Budget sieht es nicht)", async () => {
        // Review-Befund (major): take() zaehlt Abholungen, nicht Abholer —
        // faellt das MITTLERE Modul aus, laufen alle Guards still durch und
        // die Fassade fehlt lautlos um dessen Exporte. offline-store.js
        // prueft deshalb als letzte Datei je Schwester einen Anker-Export.
        try {
            const messages = await partialWithSpy([
                "offline-db.js",
                "offline-revocations.js",
                "offline-store.js",
            ]);
            expect(window.__offlineStoreInternals).toBeUndefined();
            expect(window.offlineStore.saveClientBundle).toBeUndefined();
            expect(messages.some((m) => m.includes("offline-bundles.js"))).toBe(true);
        } finally {
            restore();
        }
    });

    it("meldet ein fehlendes offline-revocations.js hoerbar", async () => {
        try {
            const messages = await partialWithSpy(["offline-db.js", "offline-bundles.js", "offline-store.js"]);
            expect(window.__offlineStoreInternals).toBeUndefined();
            expect(window.offlineStore.applyClientRevocations).toBeUndefined();
            expect(messages.some((m) => m.includes("offline-revocations.js"))).toBe(true);
        } finally {
            restore();
        }
    });
});

describe("#1994 — der Harness durchlaeuft den echten DOMContentLoaded-Pfad", () => {
    // Selbsttest des gemeinsamen Loaders (_offline_store_modules.mjs): Solange
    // er den Verbund bei readyState "complete" importierte, lief JEDE Suite
    // dieses Helfers ueber den Makrotask-Fallback von offline-db.js — der
    // Browser-Zweig (DOMContentLoaded + pagehide) war in ~30 Suiten nie aktiv
    // und nur hier im Einzel-Pin unten abgedeckt. Die Zaehler stammen aus
    // beforeAll und belegen, welchen Zweig offline-db.js beim Laden GENOMMEN
    // hat — nicht bloss, dass am Ende aufgeraeumt war (das gilt in beiden
    // Welten und wuerde den Unterschied verschlucken).
    it("offline-db.js registriert beim Laden die DCL- und pagehide-Entwaffnung", () => {
        expect(harnessDclRegistrations).toBe(1);
        expect(harnessPagehideRegistrations).toBe(1);
    });

    it("nimmt das erzwungene readyState nach dem Laden wieder zurueck", () => {
        // Sonst saehen spaeter geladene Module (autosave.js, offline-tally.js
        // — beide verzweigen selbst auf readyState) faelschlich einen
        // laufenden Parse und wuerden ihre init() nie ausfuehren.
        expect(readyStateAfterHarness).not.toBe("loading");
        expect(document.readyState).not.toBe("loading");
    });
});

describe("#1838 — Slot-Entwaffnung im Parser-Pfad (DOMContentLoaded)", () => {
    it("laesst das Abhol-Fenster offen und entwaffnet erst bei DOMContentLoaded", async () => {
        // Verify-Pass zu c6d451bd: Ein setTimeout(0)-Disarm feuerte im echten
        // Browser (Parser spinnt das Event-Loop beim Warten auf parser-
        // blockierende Schwester-Scripts, v.a. unter dem cache-first-SW)
        // ZWISCHEN den Script-Tags und entwaffnete den Slot VOR den
        // Abholern. Der Browser-Anker ist DOMContentLoaded — es feuert erst
        // nach ALLEN parser-blockierenden Scripts. Dieser Pin simuliert den
        // Parser-Pfad (readyState "loading"): der Slot muss ein take()
        // beliebig spaet VOR DOMContentLoaded noch bedienen und danach weg
        // sein.
        const prevStore = window.offlineStore;
        const readyStateDesc = Object.getOwnPropertyDescriptor(Document.prototype, "readyState");
        Object.defineProperty(document, "readyState", { configurable: true, value: "loading" });
        try {
            delete window.offlineStore;
            delete window.__offlineStoreInternals;
            vi.resetModules();
            await import("../../src/static/js/offline-db.js");

            // Abhol-Fenster: auch nach echten Event-Loop-Luecken (Makrotasks,
            // wie sie SW-Cache-Roundtrips zwischen Script-Tags erzeugen)
            // bleibt der Slot bedienbar — genau hier starb die
            // setTimeout(0)-Variante.
            await new Promise((resolve) => setTimeout(resolve, 5));
            expect(window.__offlineStoreInternals).toBeDefined();
            const handed = window.__offlineStoreInternals.take();
            expect(handed).not.toBeNull();
            expect(typeof handed.putEncrypted).toBe("function");

            document.dispatchEvent(new Event("DOMContentLoaded"));
            expect(window.__offlineStoreInternals).toBeUndefined();
        } finally {
            if (readyStateDesc) {
                Object.defineProperty(document, "readyState", { configurable: true, value: undefined });
                delete document.readyState;
            }
            window.offlineStore = prevStore;
        }
    });
});

describe("#1838 — Slot-Selbstentwaffnung ohne offline-store.js", () => {
    it("entwaffnet sich budget-unabhaengig, wenn die letzte Datei nicht laedt", async () => {
        // Integrationsfenster-Befund (PoC-belegt): Vor der Haertung lag das
        // Abraeumen AUSSCHLIESSLICH in offline-store.js — fiel genau diese
        // Datei aus, blieb der Slot samt _crypto (R8-Entschluesselungs-
        // Orakel mit frei waehlbarem AAD) unbefristet auf window. Jetzt
        // schliesst der setTimeout(0)-Makrotask aus offline-db.js die Luecke.
        const prevStore = window.offlineStore;
        try {
            delete window.offlineStore;
            delete window.__offlineStoreInternals;
            await loadPartial(["offline-db.js", "offline-bundles.js", "offline-revocations.js"]);

            expect(window.__offlineStoreInternals).toBeUndefined();
            expect("__offlineStoreInternals" in window).toBe(false);
        } finally {
            window.offlineStore = prevStore;
        }
    });
});
