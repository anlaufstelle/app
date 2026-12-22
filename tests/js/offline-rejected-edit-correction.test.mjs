// An edit the server rejected during the background replay ("dead", reason
// "invalid") must stay correctable on the person's offline view: the edit
// button is offered when the person was allowed to edit the event before, the
// form is prefilled with the stored values and shows the rejected fields, and
// saving turns the entry back into a sendable change that goes out exactly
// once. Real store, real crypto, real bundle read and the real component; only
// the network and the revocation check are replaced.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";

import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const PK_CLIENT = "99999999-9999-4999-8999-999999999999";
const PK_EVENT = "11111111-1111-4111-8111-111111111111";
const PK_OTHER = "22222222-2222-4222-8222-222222222222";
const PK_TASK = "44444444-4444-4444-8444-444444444444";
const TOKEN = "2026-11-01T10:00:00+00:00";

let factory;
let component;
let store;

function onLine(value) {
    Object.defineProperty(window.navigator, "onLine", { configurable: true, value: value });
}

const DURATION = { slug: "dauer", name: "Dauer", field_type: "number" };

function bundle({ canEdit = true, fields = [DURATION] } = {}) {
    return {
        client: { pk: PK_CLIENT, data_fields: {}, field_metadata: [] },
        document_types: [
            {
                pk: "dt1",
                name: "Counselling",
                fields: fields,
            },
        ],
        events: [
            {
                pk: PK_EVENT,
                occurred_at: "2026-11-01T09:00:00+00:00",
                updated_at: TOKEN,
                document_type_pk: "dt1",
                document_type_name: "Counselling",
                data_fields: { dauer: "5" },
                can_edit: canEdit,
            },
            {
                pk: PK_OTHER,
                occurred_at: "2026-11-01T08:00:00+00:00",
                updated_at: TOKEN,
                document_type_pk: "dt1",
                document_type_name: "Counselling",
                data_fields: { dauer: "3" },
                can_edit: canEdit,
            },
        ],
        cases: [],
        workitems: [
            {
                pk: PK_TASK,
                title: "Call back",
                item_type: "task",
                priority: "normal",
                status: "open",
                due_date: "",
                remind_at: "",
                recurrence: "none",
                assigned_to_pk: "",
                updated_at: TOKEN,
                can_edit: canEdit,
            },
        ],
        assignable_users: [],
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600 * 1000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
    };
}

function rejection(errors) {
    return { redirected: false, status: 422, json: async () => ({ error: "invalid", errors: errors }) };
}

function saved() {
    return {
        redirected: false,
        status: 200,
        headers: new Headers({ "X-Offline-Replay-Result": "saved" }),
    };
}

async function loadModules() {
    vi.resetModules();
    delete window.offlineStore;
    delete window.offlineEdit;
    delete window.offlineClient;
    window.Dexie = Dexie;
    globalThis.Dexie = Dexie;
    onLine(true);
    window.csrfUtils = {
        fromMeta: vi.fn(() => "csrf-token"),
        refresh: vi.fn(async () => "fresh-csrf-token"),
    };
    window.URL_PATTERNS = { extractClientPk: () => PK_CLIENT };
    window.Alpine = {
        addInitSelector: vi.fn(),
        directive: vi.fn(),
        data: (name, fn) => {
            if (name === "offlineClientView") factory = fn;
        },
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.deriveSessionKey("correct horse battery", "c2FsdHNhbHRzYWx0");
    await importOfflineStoreModules();
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-edit.js");
    await import("../../src/static/js/offline-client-view.js");
    document.dispatchEvent(new Event("alpine:init"));
    store = window.offlineStore;
    window.URL_PATTERNS = { extractClientPk: () => PK_CLIENT };
    window.offlineClient = store;
    // Replay classification assumes a previously validated revocation list.
    store.isRevocationPending = async () => false;
    store.applyClientRevocations = vi.fn(async () => ({ status: "ok" }));
}

async function openPerson(options) {
    await store.saveClientBundle(bundle(options));
    const root = document.createElement("div");
    root.setAttribute("data-pk", PK_CLIENT);
    document.body.append(root);
    component = factory();
    component.$el = root;
    component.init();
    component._reconcile = vi.fn(async () => {});
    await component.load();
}

function eventByPk(pk) {
    return component.data.events.find((e) => e.pk === pk);
}

function taskByPk(pk) {
    return component.data.workitems.find((w) => w.pk === pk);
}

// What the background replay does to a stored edit the server rejects: the
// edit is made through the form code path (markEventModified), the replay
// answers 422 and marks it dead.
async function makeRejectedEdit() {
    onLine(false);
    await openPerson();
    component.startEdit(eventByPk(PK_EVENT));
    component.editValues.dauer = "11";
    await component.saveEdit(eventByPk(PK_EVENT));
    onLine(true);
    vi.stubGlobal(
        "fetch",
        vi.fn(async () => rejection({ dauer: [{ message: "Wert 11 (Klientin Muster).", code: "max_value" }] })),
    );
    await window.offlineEdit.replayAllModifiedEvents();
    vi.unstubAllGlobals();
    await component.load();
}

beforeEach(async () => {
    await loadModules();
    await store.db.events.clear();
    await store.db.clients.clear();
});

afterEach(() => {
    if (component && typeof component.destroy === "function") component.destroy();
    component = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
});

describe("a rejected creation that was edited before its first replay", () => {
    it("keeps a local task read-only until an explicit retry", async () => {
        onLine(false);
        await openPerson();
        const draft = await window.offlineEdit.markWorkItemNew(PK_CLIENT, { title: "First" });
        await window.offlineEdit.markWorkItemModified(draft.pk, { title: "Edited" }, { canEdit: true });
        await store.markEventDead(draft.pk, "invalid", "{}");
        await component.load();
        expect(taskByPk(draft.pk).can_edit_ui).toBe(false);
        expect(await store.retryDeadEvent(draft.pk)).toBe("new");
    });

    it.each(["task", "event"])("keeps create metadata if a previously open %s form saves after rejection", async kind => {
        onLine(false);
        const edit = window.offlineEdit;
        const draft = kind === "task"
            ? await edit.markWorkItemNew(PK_CLIENT, { title: "First", document_type: "dt1", note: "Keep" })
            : await edit.markEventNew(PK_CLIENT, "dt1", { note: "First" }, { casePk: "case-A" });
        await store.markEventDead(draft.pk, "invalid", "{}");
        const updated = kind === "task"
            ? await edit.markWorkItemModified(draft.pk, { title: "Edited" })
            : await edit.markEventModified(draft.pk, { note: "Edited" });
        expect(updated.localStatus).toBe("new");
        expect(updated.clientPk).toBe(PK_CLIENT);
        expect(updated.data.idempotencyKey).toBe(draft.data.idempotencyKey);
        expect(updated.data).toMatchObject(kind === "task"
            ? { formData: { title: "Edited", document_type: "dt1", note: "Keep" } }
            : { formData: { note: "Edited" }, documentTypePk: "dt1", casePk: "case-A" });

        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        onLine(true);
        await edit.replayAllModifiedEvents();
        await edit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);
        expect(post.mock.calls[0][0]).toBe(kind === "task" ? "/workitems/new/" : "/events/new/");
        expect(new Headers(post.mock.calls[0][1].headers).get("X-Idempotency-Key")).toBe(draft.data.idempotencyKey);
    });
});

describe("a background-rejected edit of an existing event", () => {
    it("can be edited again, prefilled with the stored values and showing the rejected fields", async () => {
        await makeRejectedEdit();

        const ev = eventByPk(PK_EVENT);
        expect(ev.localStatus).toBe("dead");
        expect(ev.is_dead).toBe(true);
        expect(ev.active_legal_hold).toBe(false);
        expect(ev.can_edit_ui).toBe(true);

        component.startEdit(ev);
        expect(component.editValues.dauer).toBe("11");
        expect(component.editError).toContain("dauer");
        expect(component.editError).toContain("max_value");
        expect(component.editError).not.toContain("Muster");
    });

    it("turns into one sendable change on save, which is sent exactly once", async () => {
        await makeRejectedEdit();
        const ev = eventByPk(PK_EVENT);
        expect(ev.can_edit_ui).toBe(true);
        component.startEdit(ev);
        component.editValues.dauer = "8";
        onLine(false);

        await component.saveEdit(ev);

        const row = await store.db.events.get(PK_EVENT);
        expect(row.localStatus).toBe("modified");
        expect(await store.listDeadEvents()).toEqual([]);
        expect(await store.hasReplayableWork()).toBe(true);

        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        await window.offlineEdit.replayAllModifiedEvents();

        expect(post).toHaveBeenCalledTimes(1);
        expect(post.mock.calls[0][0]).toContain(PK_EVENT);
        expect(await store.hasReplayableWork()).toBe(false);
    });

    it("keeps the edit when the corrected save is rejected again while the form is open", async () => {
        await makeRejectedEdit();
        const ev = eventByPk(PK_EVENT);
        expect(ev.can_edit_ui).toBe(true);
        component.startEdit(ev);
        component.editValues.dauer = "12";
        const post = vi.fn(async () => rejection({ dauer: [{ message: "zu gross", code: "max_value" }] }));
        vi.stubGlobal("fetch", post);

        await component.saveEdit(ev);

        expect(post).toHaveBeenCalledTimes(1);
        expect((await store.db.events.get(PK_EVENT)).localStatus).toBe("modified");
        expect(component.lastSyncResult).toBe("invalid");
    });

    it("offers no edit on a sibling edit that was already sent, while the rejected one stays correctable", async () => {
        onLine(false);
        await openPerson();
        for (const [pk, value] of [
            [PK_EVENT, "11"],
            [PK_OTHER, "4"],
        ]) {
            component.startEdit(eventByPk(pk));
            component.editValues.dauer = value;
            await component.saveEdit(eventByPk(pk));
        }
        onLine(true);
        vi.stubGlobal(
            "fetch",
            vi.fn(async (url) =>
                String(url).includes(PK_EVENT)
                    ? rejection({ dauer: [{ message: "zu gross", code: "max_value" }] })
                    : saved(),
            ),
        );
        await window.offlineEdit.replayAllModifiedEvents();
        vi.unstubAllGlobals();
        await component.load();

        // The rejected edit keeps the correction route ...
        expect(eventByPk(PK_EVENT).localStatus).toBe("dead");
        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(true);
        // ... the sent one is stored as a finished envelope; editing it again would
        // replay the token from before its own save and raise a conflict.
        expect(eventByPk(PK_OTHER).localStatus).toBe("clean");
        expect(eventByPk(PK_OTHER).can_edit_ui).toBe(false);
    });

    it("keeps a value whose field the form no longer offers and sends it with the correction", async () => {
        const note = { slug: "notiz", name: "Notiz", field_type: "text" };
        onLine(false);
        await openPerson({ fields: [DURATION, note] });
        component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "11";
        component.editValues.notiz = "neu";
        await component.saveEdit(eventByPk(PK_EVENT));
        onLine(true);
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => rejection({ dauer: [{ message: "zu gross", code: "max_value" }] })),
        );
        await window.offlineEdit.replayAllModifiedEvents();
        vi.unstubAllGlobals();
        // The note becomes unreadable for the person, so the fresh copy no longer describes it.
        await store.saveClientBundle(bundle());
        await component.load();

        const ev = eventByPk(PK_EVENT);
        expect(ev.can_edit_ui).toBe(true);
        component.startEdit(ev);
        expect(component.editFields.map((field) => field.slug)).toEqual(["dauer"]);
        component.editValues.dauer = "8";
        onLine(false);
        await component.saveEdit(ev);

        expect((await store.getOfflineEvent(PK_EVENT)).data.formData).toMatchObject({ dauer: "8", notiz: "neu" });
        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);
        const body = new URLSearchParams(String(post.mock.calls[0][1].body));
        expect(body.get("dauer")).toBe("8");
        expect(body.get("notiz")).toBe("neu");
    });

    it("carries nothing into a first edit or an edit that was already sent", async () => {
        onLine(false);
        const server = bundle();
        server.events[0].data_fields = { dauer: "5", notiz: "alt" };
        await store.saveClientBundle(server);
        expect((await store.db.events.get(PK_EVENT)).localStatus).toBe("clean");
        await window.offlineEdit.markEventModified(PK_EVENT, { dauer: "6" }, { clientPk: PK_CLIENT });
        expect((await store.getOfflineEvent(PK_EVENT)).data.formData).toEqual({ dauer: "6" });

        // A sent edit stays a clean envelope until a fresh copy replaces it.
        await store.saveOfflineEdit({
            pk: PK_OTHER,
            clientPk: PK_CLIENT,
            localStatus: "clean",
            data: { formData: { dauer: "7", notiz: "alt" }, expectedUpdatedAt: TOKEN, documentTypePk: "dt1" },
        });
        await window.offlineEdit.markEventModified(PK_OTHER, { dauer: "6" }, { clientPk: PK_CLIENT });
        expect((await store.getOfflineEvent(PK_OTHER)).data.formData).toEqual({ dauer: "6" });
    });

    it.each([
        ["boolean", true, "true"],
        ["number", 0, "0"],
    ])("keeps a %s whose field the form no longer offers", async (_type, value, sent) => {
        onLine(false);
        await openPerson();
        await store.saveOfflineEdit({
            pk: PK_EVENT,
            clientPk: PK_CLIENT,
            localStatus: "modified",
            data: {
                formData: { dauer: "11", hidden: value },
                expectedUpdatedAt: TOKEN,
                documentTypePk: "dt1",
                canEdit: true,
            },
        });
        await store.markEventDead(PK_EVENT, "invalid", JSON.stringify({ dauer: ["max_value"] }));
        await component.load();
        component.startEdit(eventByPk(PK_EVENT));
        expect(component.editFields.map((field) => field.slug)).toEqual(["dauer"]);
        component.editValues.dauer = "8";
        await component.saveEdit(eventByPk(PK_EVENT));
        expect((await store.getOfflineEvent(PK_EVENT)).data.formData).toEqual({ dauer: "8", hidden: value });

        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);
        expect(new URLSearchParams(String(post.mock.calls[0][1].body)).get("hidden")).toBe(sent);
    });

    // The form still offers the field, so its empty value is the person's decision.
    it.each([
        ["text", "neu", "", ""],
        ["boolean", true, false, "false"],
    ])("does not bring back the draft value of a %s the person cleared", async (type, before, cleared, sent) => {
        onLine(false);
        await openPerson({ fields: [DURATION, { slug: "answer", name: "Answer", field_type: type }] });
        component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "11";
        component.editValues.answer = before;
        await component.saveEdit(eventByPk(PK_EVENT));
        await store.markEventDead(PK_EVENT, "invalid", JSON.stringify({ dauer: ["max_value"] }));
        await component.load();

        component.startEdit(eventByPk(PK_EVENT));
        expect(component.editValues.answer).toBe(before);
        component.editValues.dauer = "8";
        component.editValues.answer = cleared;
        await component.saveEdit(eventByPk(PK_EVENT));
        expect((await store.getOfflineEvent(PK_EVENT)).data.formData).toEqual({ dauer: "8", answer: cleared });

        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);
        expect(new URLSearchParams(String(post.mock.calls[0][1].body)).get("answer")).toBe(sent);
    });

    it("keeps no file marker that a conflict resolution left in a draft", async () => {
        onLine(false);
        await openPerson();
        await store.saveOfflineEdit({
            pk: PK_EVENT,
            clientPk: PK_CLIENT,
            localStatus: "modified",
            data: {
                formData: { dauer: "11", notiz: "neu", stichworte: ["a", "b"], anhang: { name: "befund.pdf" } },
                expectedUpdatedAt: TOKEN,
                documentTypePk: "dt1",
                canEdit: true,
            },
        });
        await store.markEventDead(PK_EVENT, "invalid", JSON.stringify({ dauer: ["max_value"] }));
        await window.offlineEdit.markEventModified(PK_EVENT, { dauer: "8" }, { clientPk: PK_CLIENT });
        expect((await store.getOfflineEvent(PK_EVENT)).data.formData).toEqual({
            dauer: "8",
            notiz: "neu",
            stichworte: ["a", "b"],
        });

        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);
        const body = new URLSearchParams(String(post.mock.calls[0][1].body));
        expect(body.has("anhang")).toBe(false);
        expect(body.getAll("stichworte")).toEqual(["a", "b"]);
    });

    it("keeps a pending edit but disables editing after a hold is synchronized", async () => {
        onLine(false);
        await openPerson();
        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(true);
        await component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "7";
        await component.saveEdit(eventByPk(PK_EVENT));

        const refreshed = bundle();
        refreshed.events[0].active_legal_hold = true;
        refreshed.events[0].can_edit = false;
        await store.saveClientBundle(refreshed);
        await component.load();

        expect(eventByPk(PK_EVENT).localStatus).toBe("modified");
        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(false);
        expect(eventByPk(PK_OTHER).can_edit_ui).toBe(true);
    });

    it("stays read-only when the person was not allowed to edit the event", async () => {
        // Server says can_edit=false: no edit button before the rejection ...
        onLine(false);
        await openPerson({ canEdit: false });
        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(false);
        // ... and a rejected stored edit (written by an earlier build / another
        // route) does not become editable either.
        const canEditFalse = await store.db.events.get(PK_EVENT);
        expect(canEditFalse.localStatus).toBe("clean");
        await store.saveOfflineEdit({
            pk: PK_EVENT,
            clientPk: PK_CLIENT,
            localStatus: "modified",
            data: {
                formData: { dauer: "11" },
                expectedUpdatedAt: TOKEN,
                documentTypeName: "Counselling",
                documentTypePk: "dt1",
                occurredAt: "2026-11-01T09:00:00+00:00",
                canEdit: false,
            },
        });
        await store.markEventDead(PK_EVENT, "invalid", JSON.stringify({ dauer: ["max_value"] }));
        await component.load();

        const ev = eventByPk(PK_EVENT);
        expect(ev.is_dead).toBe(true);
        expect(ev.can_edit_ui).toBe(false);
    });

    it("is not editable for other dead reasons or when the event was never created on the server", async () => {
        onLine(false);
        await openPerson();
        const envelope = (extra) => ({
            formData: { dauer: "11" },
            expectedUpdatedAt: TOKEN,
            documentTypeName: "Counselling",
            documentTypePk: "dt1",
            occurredAt: "2026-11-01T09:00:00+00:00",
            canEdit: true,
            ...extra,
        });
        await store.saveOfflineEdit({
            pk: PK_EVENT,
            clientPk: PK_CLIENT,
            localStatus: "modified",
            data: envelope(),
        });
        await store.markEventDead(PK_EVENT, "not-found", "404");
        await store.saveOfflineEdit({
            pk: PK_OTHER,
            clientPk: PK_CLIENT,
            localStatus: "new",
            data: envelope({ idempotencyKey: "k" }),
        });
        await store.markEventDead(PK_OTHER, "invalid", JSON.stringify({ dauer: ["max_value"] }));
        await component.load();

        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(false);
        expect(eventByPk(PK_OTHER).is_dead).toBe(true);
        expect(eventByPk(PK_OTHER).can_edit_ui).toBe(false);
    });
});

describe("a background-rejected edit of a task", () => {
    async function makeRejectedTaskEdit() {
        onLine(false);
        await openPerson();
        // Through the form, like the person does it: the view hands the task's
        // server permission to the store.
        component.startEditWorkItem(taskByPk(PK_TASK));
        component.wiValues.title = "Call back tomorrow";
        component.validateWorkItem = () => true;
        await component.saveEditWorkItem(taskByPk(PK_TASK));
        onLine(true);
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => rejection({ title: [{ message: "Titel (Klientin Muster).", code: "max_length" }] })),
        );
        await window.offlineEdit.replayAllModifiedEvents();
        vi.unstubAllGlobals();
        await component.load();
    }

    it("can be edited again, prefilled and showing the rejected fields", async () => {
        await makeRejectedTaskEdit();

        const wi = taskByPk(PK_TASK);
        expect(wi.localStatus).toBe("dead");
        expect(wi.active_legal_hold).toBe(false);
        expect(wi.can_edit_ui).toBe(true);
        component.startEditWorkItem(wi);
        expect(component.wiValues.title).toBe("Call back tomorrow");
        expect(component.wiError).toContain("title");
        expect(component.wiError).toContain("max_length");
        expect(component.wiError).not.toContain("Muster");
    });

    it("keeps the server's edit permission in the stored edit", async () => {
        await makeRejectedTaskEdit();

        const row = await store.getOfflineEvent(PK_TASK);
        expect(row.localStatus).toBe("dead");
        expect(row.data.canEdit).toBe(true);
    });

    it("turns into one sendable change on save, which is sent exactly once", async () => {
        await makeRejectedTaskEdit();
        const wi = taskByPk(PK_TASK);
        component.startEditWorkItem(wi);
        component.wiValues.title = "Call back";
        component.validateWorkItem = () => true;
        onLine(false);

        await component.saveEditWorkItem(wi);

        expect((await store.db.events.get(PK_TASK)).localStatus).toBe("modified");
        expect(await store.listDeadEvents()).toEqual([]);

        onLine(true);
        const post = vi.fn(async () => saved());
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        await window.offlineEdit.replayAllModifiedEvents();

        expect(post).toHaveBeenCalledTimes(1);
        expect(post.mock.calls[0][0]).toContain("/workitems/" + PK_TASK + "/edit/");
    });

    it("stays read-only when the server did not allow the person to edit the task", async () => {
        onLine(false);
        await store.saveClientBundle(bundle({ canEdit: false }));
        await store.saveOfflineEdit({
            pk: PK_TASK,
            clientPk: PK_CLIENT,
            localStatus: "modified",
            data: { kind: "workitem", formData: { title: "x" }, expectedUpdatedAt: TOKEN },
        });
        await store.markEventDead(PK_TASK, "invalid", JSON.stringify({ title: ["max_length"] }));
        const root = document.createElement("div");
        root.setAttribute("data-pk", PK_CLIENT);
        document.body.append(root);
        component = factory();
        component.$el = root;
        component.init();
        await component.load();

        expect(taskByPk(PK_TASK).localStatus).toBe("dead");
        expect(taskByPk(PK_TASK).can_edit_ui).toBe(false);
    });
});

describe("a form open in another tab when a replay needs manual retry", () => {
    it.each([
        ["task", "new", "legal-hold"],
        ["event", "new", "legal-hold"],
        ["task", "modified", "legal-hold"],
        ["event", "modified", "legal-hold"],
        ["task", "new", "not-found"],
        ["event", "modified", "not-found"],
    ])("keeps the edited %s (%s) blocked after %s", async (kind, status, reason) => {
        onLine(false);
        await openPerson();
        const edit = window.offlineEdit;
        const task = kind === "task";
        const opts = { clientPk: PK_CLIENT, expectedUpdatedAt: TOKEN };
        let draft;
        if (status === "new") {
            draft = task
                ? await edit.markWorkItemNew(PK_CLIENT, { title: "First" })
                : await edit.markEventNew(PK_CLIENT, "dt1", { dauer: "11" }, { occurredAt: TOKEN });
        } else {
            draft = task
                ? await edit.markWorkItemModified(PK_TASK, { title: "First" }, opts)
                : await edit.markEventModified(PK_EVENT, { dauer: "11" }, { ...opts, documentTypePk: "dt1" });
        }
        await component.load();
        const row = task ? taskByPk(draft.pk) : eventByPk(draft.pk);
        expect(row.can_edit_ui).toBe(true);
        if (task) {
            component.startEditWorkItem(row);
            component.wiValues.title = "Second";
        } else {
            component.startEdit(row);
            component.editValues.dauer = "19";
        }

        const post = vi.fn(async () => reason === "not-found" ? { status: 404 }
            : rejection({ __all__: [{ code: "active_legal_hold" }] }));
        vi.stubGlobal("fetch", post);
        onLine(true);
        await edit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);
        post.mockImplementation(async () => saved());
        if (task) await component.saveEditWorkItem(row);
        else await component.saveEdit(row);

        const blocked = await store.getOfflineEvent(draft.pk);
        expect(blocked).toMatchObject({
            localStatus: "dead",
            data: { deadReason: reason, formData: task ? { title: "Second" } : { dauer: "19" } },
        });
        expect((await edit.replayModifiedEvent(blocked)).status).toBe("dead");
        await edit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(1);

        expect(await store.retryDeadEvent(draft.pk)).toBe(status);
        await edit.replayAllModifiedEvents();
        await edit.replayAllModifiedEvents();
        expect(post).toHaveBeenCalledTimes(2);
        const [url, request] = post.mock.calls[1];
        expect(url).toBe(post.mock.calls[0][0]);
        if (status === "new") expect(new Headers(request.headers).get("X-Idempotency-Key")).toBe(draft.data.idempotencyKey);
        expect(new URLSearchParams(request.body).get(task ? "title" : "dauer")).toBe(task ? "Second" : "19");
    });
});

describe("legal holds during offline work", () => {
    it("retains a rejected draft without offering edits or retrying automatically", async () => {
        onLine(false);
        await openPerson();
        component._deadReasonText["legal-hold"] = "Hold notice";
        component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "11";
        await component.saveEdit(eventByPk(PK_EVENT));
        onLine(true);
        const post = vi.fn(async () => rejection({
            __all__: [{ code: "active_legal_hold", message: "Private reference" }],
        }));
        vi.stubGlobal("fetch", post);
        await window.offlineEdit.replayAllModifiedEvents();
        await window.offlineEdit.replayAllModifiedEvents();
        await component.load();
        const ev = eventByPk(PK_EVENT);
        expect(post).toHaveBeenCalledTimes(1);
        expect(ev.localStatus).toBe("dead");
        expect(ev.dead_reason_text).toBe("Hold notice");
        expect(ev.can_edit_ui).toBe(false);
        expect(ev.data_fields.dauer).toBe("11");
        expect(ev.last_error).not.toContain("Private reference");
        expect(eventByPk(PK_OTHER).can_edit_ui).toBe(true);
        await store.retryDeadEvent(PK_EVENT);
        expect(await store.listModifiedEvents()).toHaveLength(1);
    });

    it("applies a refreshed hold to the person, the draft in the timeline and task actions", async () => {
        onLine(false);
        await openPerson();
        const original = bundle();
        original.assignable_users = [{ pk: "7", name: "Team" }];
        await store.saveClientBundle(original);
        await component.load();
        expect(component.canCreateWorkItem).toBe(true);
        component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "12";
        await component.saveEdit(eventByPk(PK_EVENT));
        const latest = bundle();
        latest.assignable_users = original.assignable_users;
        latest.client.active_legal_hold = true;
        latest.client.can_create_workitem = false;
        latest.events[0].active_legal_hold = true;
        latest.events[0].can_edit = false;
        latest.workitems[0].active_legal_hold = true;
        latest.workitems[0].can_edit = false;
        await store.saveClientBundle(latest);
        await component.load();
        const [person] = await store.listOfflineClientsDetailed();
        expect(person.active_legal_hold).toBe(true);
        expect(person.can_create_workitem).toBe(false);
        expect(component.canCreateWorkItem).toBe(false);
        component.startCreateWorkItem();
        expect(component.creatingWorkItem).toBe(false);
        const feed = await store.listOfflineEventsAggregated();
        expect(feed.find(e => e.pk === PK_EVENT)).toMatchObject({
            active_legal_hold: true, can_edit: false, data_fields: { dauer: "12" },
        });
        expect(feed.find(e => e.pk === PK_OTHER).active_legal_hold).not.toBe(true);
        expect(component.data.workitems[0].can_edit_ui).toBe(false);
        // The lifted hold arrives with a later server copy; an older one is
        // no longer stored over a newer copy (Refs #3349).
        const lifted = bundle();
        lifted.assignable_users = original.assignable_users;
        await store.saveClientBundle(lifted);
        await component.load();
        expect(component.canCreateWorkItem).toBe(true);
        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(true);
    });

    it("reads a queued refusal from the encrypted payload and leaves other reasons alone", async () => {
        await store.db.queue.clear();
        try {
            const id = await store.putEncrypted("queue", {
                url: "/workitems/new/", createdAt: Date.now(), localStatus: "dead", deadReason: "invalid",
                data: { method: "POST", rejectedByHold: true, body: "title=Keep" },
            });
            const [entry] = await store.listQueueEntries();
            expect(entry.deadReason).toBe("legal-hold");
            expect(entry).not.toHaveProperty("body");
            expect(JSON.stringify(await store.db.queue.get(id))).not.toContain("rejectedByHold");
            await store.retryQueueEntry(id);
            const [retry] = await store.listQueueEntries();
            expect(retry.deadReason).not.toBe("legal-hold");
            expect(retry.localStatus).toBeNull();
        } finally {
            await store.db.queue.clear();
        }
    });
});

describe("a new hold on an offline person", () => {
    function protection() {
        const updated = bundle();
        updated.client.active_legal_hold = true;
        updated.client.can_create_workitem = false;
        updated.cases = [{ pk: "case-A", title: "Record", active_legal_hold: true, status: "open" }];
        updated.events[0].active_legal_hold = true;
        updated.events[0].can_edit = false;
        updated.workitems[0].active_legal_hold = true;
        updated.workitems[0].can_edit = false;
        return updated;
    }

    it("keeps the typed event in view across a hold and release before any local save", async () => {
        onLine(false);
        await openPerson();
        component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "47";
        onLine(true);
        await store.saveClientBundle(protection());
        await component.load();
        const held = eventByPk(PK_EVENT);
        expect(held.active_legal_hold).toBe(true);
        expect(held.can_edit_ui).toBe(false);
        expect(held.editing).toBe(true);
        expect(component.editValues.dauer).toBe("47");
        await component.saveEdit(held);
        expect(await store.listModifiedEvents()).toHaveLength(0);
        await store.saveClientBundle(bundle());
        await component.load();
        expect(eventByPk(PK_EVENT).editing).toBe(true);
        expect(eventByPk(PK_EVENT).can_edit_ui).toBe(true);
        expect(component.editValues.dauer).toBe("47");
    });

    it("keeps the typed task in view across a hold and release before any local save", async () => {
        onLine(false);
        await openPerson();
        component.startEditWorkItem(taskByPk(PK_TASK));
        component.wiValues.title = "My draft";
        onLine(true);
        await store.saveClientBundle(protection());
        await component.load();
        const held = taskByPk(PK_TASK);
        expect(held.active_legal_hold).toBe(true);
        expect(held.can_edit_ui).toBe(false);
        expect(held.editing).toBe(true);
        expect(component.wiValues.title).toBe("My draft");
        await component.saveEditWorkItem(held);
        expect(await store.listModifiedEvents()).toHaveLength(0);
        await store.saveClientBundle(bundle());
        await component.load();
        expect(taskByPk(PK_TASK).editing).toBe(true);
        expect(taskByPk(PK_TASK).can_edit_ui).toBe(true);
        expect(component.wiValues.title).toBe("My draft");
    });

    it("keeps an open new task local when the person becomes protected", async () => {
        onLine(false);
        await openPerson();
        component.startCreateWorkItem();
        component.wiValues.title = "Local task";
        await store.saveClientBundle(protection());
        await component.load();
        expect(component.newTaskHeld).toBe(true);
        await component.saveCreateWorkItem();
        expect(component.creatingWorkItem).toBe(true);
        expect(component.wiValues.title).toBe("Local task");
        expect(await store.listModifiedEvents()).toHaveLength(0);
        await store.saveClientBundle(bundle());
        await component.load();
        expect(component.newTaskHeld).toBe(false);
        expect(component.wiValues.title).toBe("Local task");
    });

    it("does not turn a new contact into an independent one if its case becomes held", async () => {
        onLine(false);
        await openPerson();
        component.startCreate();
        component.createCasePk = "case-A";
        component.createDocTypePk = "dt1";
        component.onCreateDocTypeChange();
        component.editValues.dauer = "31";
        await store.saveClientBundle(protection());
        await component.load();
        expect(component.selectedCaseHeld).toBe(true);
        expect(component.caseOptions).toEqual([{ value: "case-A", label: "Record" }]);
        await component.saveCreate();
        expect(component.creating).toBe(true);
        expect(component.createCasePk).toBe("case-A");
        expect(component.editValues.dauer).toBe("31");
        expect(await store.listModifiedEvents()).toHaveLength(0);
        component.cancelCreate();
        component.startCreate();
        expect(component.caseOptions).toEqual([]);
        expect(component.selectedCaseHeld).toBe(false);
    });

    it("does not attach typed text to another version even when the new version is held", async () => {
        onLine(false);
        await openPerson();
        component.startEdit(eventByPk(PK_EVENT));
        component.editValues.dauer = "49";
        const fresh = protection();
        fresh.events[0].updated_at = "2026-11-02T10:00:00+00:00";
        await store.saveClientBundle(fresh);
        await component.load();
        expect(eventByPk(PK_EVENT).editing).toBe(false);
        expect(eventByPk(PK_EVENT).data_fields.dauer).toBe("5");
    });

    it("blocks only a direct person hold for a task with no server counterpart", async () => {
        onLine(false);
        await openPerson();
        const task = await window.offlineEdit.markWorkItemNew(PK_CLIENT, { title: "Local task" });
        await store.saveClientBundle(protection());
        await component.load();
        expect(taskByPk(task.pk)).toMatchObject({
            title: "Local task", active_legal_hold: true, can_edit_ui: false,
        });
        expect((await store.listOfflineWorkItemsAggregated()).find(w => w.pk === task.pk))
            .toMatchObject({ title: "Local task", active_legal_hold: true, can_edit: false });
        const inherited = bundle();
        inherited.client.active_legal_hold = true;
        inherited.client.can_create_workitem = true;
        await store.saveClientBundle(inherited);
        await component.load();
        expect(taskByPk(task.pk).active_legal_hold).not.toBe(true);
        expect(taskByPk(task.pk).can_edit_ui).toBe(true);
        expect((await store.listOfflineWorkItemsAggregated()).find(w => w.pk === task.pk).can_edit).toBe(true);
        expect((await store.getOfflineEvent(task.pk)).data.formData.title).toBe("Local task");
    });

    it("protects only locally created contacts assigned to a held case in the dossier and feed", async () => {
        onLine(false);
        await openPerson();
        const local = await window.offlineEdit.markEventNew(PK_CLIENT, "dt1", { dauer: "12" }, { casePk: "case-A" });
        const free = await window.offlineEdit.markEventNew(PK_CLIENT, "dt1", { dauer: "7" });
        const fresh = protection();
        await store.saveClientBundle(fresh);
        await component.load();
        expect(eventByPk(local.pk)).toMatchObject({ active_legal_hold: true, can_edit_ui: false });
        expect(eventByPk(free.pk)).toMatchObject({ active_legal_hold: false, can_edit_ui: true });
        const feed = await store.listOfflineEventsAggregated();
        expect(feed.find(e => e.pk === local.pk).active_legal_hold).toBe(true);
        expect(feed.find(e => e.pk === free.pk).active_legal_hold).not.toBe(true);
        fresh.cases[0].active_legal_hold = false;
        await store.saveClientBundle(fresh);
        await component.load();
        expect(eventByPk(local.pk).can_edit_ui).toBe(true);
        expect((await store.getOfflineEvent(local.pk)).data.formData.dauer).toBe("12");
    });

    it.each(["dossier", "feed"])("keeps a local case contact read-only with a previous version 4 bundle in the %s", async (view) => {
        onLine(false);
        await openPerson();
        const local = await window.offlineEdit.markEventNew(PK_CLIENT, "dt1", { dauer: "12" }, { casePk: "case-A" });
        const free = await window.offlineEdit.markEventNew(PK_CLIENT, "dt1", { dauer: "7" });
        await store.saveClientBundle(protection());
        const row = await store.getDecrypted("clients", PK_CLIENT);
        delete row.data.heldCases;
        await store.putEncrypted("clients", row);

        await component.load();
        const events = view === "dossier" ? component.data.events : await store.listOfflineEventsAggregated();
        expect(events.find(event => event.pk === local.pk)).toMatchObject({ active_legal_hold: true, can_edit: false });
        expect(events.find(event => event.pk === free.pk).active_legal_hold).not.toBe(true);
        expect((await store.getOfflineEvent(local.pk)).data.formData.dauer).toBe("12");
    });

    it("distinguishes a case hold from a task creation restriction in the dossier", async () => {
        onLine(false);
        await openPerson();
        const snapshot = bundle();
        snapshot.client.active_legal_hold = true;
        snapshot.client.can_create_workitem = false;
        snapshot.client.workitems_held = false;
        await store.saveClientBundle(snapshot);
        await component.load();

        expect(component.newTaskHeld).toBe(false);
        expect(component.canCreateWorkItem).toBe(false);
    });

    it("distinguishes a case hold from a task creation restriction for unsynced tasks", async () => {
        onLine(false);
        await openPerson();
        const task = await window.offlineEdit.markWorkItemNew(PK_CLIENT, { title: "Local task" });
        const snapshot = bundle();
        snapshot.client.active_legal_hold = true;
        snapshot.client.can_create_workitem = false;
        snapshot.client.workitems_held = false;
        await store.saveClientBundle(snapshot);
        await component.load();

        expect(taskByPk(task.pk)).toMatchObject({ active_legal_hold: false, can_edit_ui: true });
        expect((await store.listOfflineWorkItemsAggregated()).find(workitem => workitem.pk === task.pk))
            .toMatchObject({ active_legal_hold: false, can_edit: true });
    });
});
