// Refs #3179: the optional due time offline. The task list keeps the online
// order (all-day tasks first within a day, then by time) — the expected order is
// shared with src/tests/test_workitem_due_time_order.py, which pins it against the
// database. The offline form refuses a time without a due date at the time field,
// like the server, and never clears the time silently.
import { readFileSync } from "node:fs";

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const ORDER = JSON.parse(readFileSync("src/tests/data/workitem_due_order.json", "utf8"));
const components = {};

beforeAll(async () => {
    window.Alpine = {
        data: (name, factory) => { components[name] = factory; },
        addInitSelector: vi.fn(),
        directive: vi.fn(),
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-create.js");
    await import("../../src/static/js/offline-client-view.js");
    await import("../../src/static/js/offline-workitem-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(() => {
    document.body.innerHTML = "";
    document.documentElement.lang = "de";
    window.history.replaceState(null, "", "/workitems/?assigned_to=all");
    window.offlineEdit = {
        markWorkItemModified: vi.fn(async () => ({ pk: "edited-task" })),
        markWorkItemNew: vi.fn(async () => ({ pk: "new-task" })),
    };
});

afterEach(() => {
    vi.useRealTimers();
});

function isoDay(offset) {
    const day = new Date(Date.UTC(2026, 11, 10 + offset));
    return day.toISOString().slice(0, 10);
}

async function inboxWith(tasks, root) {
    window.offlineStore = {
        getOfflineFacility: vi.fn(async () => ({ userPk: "7", assignableUsers: [] })),
        listOfflineWorkItemsAggregated: vi.fn(async () => tasks),
    };
    const inbox = components.offlineWorkItemList();
    inbox.$el = root || document.createElement("div");
    inbox.$root = root;
    await inbox.load();
    return inbox;
}

describe("the offline task list with due times", () => {
    it("uses the online order: all-day tasks first within a day, then by time, across days", async () => {
        vi.useFakeTimers({ toFake: ["Date"] });
        vi.setSystemTime(new Date(2026, 11, 10, 16, 0));
        // Reverse the shared set so the input order cannot produce the result.
        const tasks = [...ORDER.tasks].reverse().map((spec, index) => ({
            pk: "task-" + index,
            title: spec.title,
            status: "open",
            priority: spec.priority,
            due_date: spec.day === null ? null : isoDay(spec.day),
            due_time: spec.time,
            created_at: "2026-12-01T10:00:00+00:00",
        }));
        const inbox = await inboxWith(tasks);
        expect(inbox.openRows.map(row => row.title)).toEqual(ORDER.expected);
    });

    it("shows the time next to the date in the page language and nothing without a time", async () => {
        vi.useFakeTimers({ toFake: ["Date"] });
        vi.setSystemTime(new Date(2026, 11, 10, 16, 0));
        const tasks = [
            { pk: "a", title: "timed", status: "open", due_date: "2026-12-10", due_time: "09:05" },
            { pk: "b", title: "all-day", status: "open", due_date: "2026-12-10", due_time: null },
        ];
        const german = await inboxWith(tasks);
        expect(german.openRows.map(row => row.dueDateLabel)).toEqual(["10.12.2026", "10.12.2026 · 09:05 Uhr"]);

        document.documentElement.lang = "en";
        const root = document.createElement("div");
        root.dataset.dueTimeLabel = "{time}";
        const english = await inboxWith(tasks, root);
        expect(english.openRows.map(row => row.dueDateLabel)).toEqual(["2026-12-10", "2026-12-10 · 09:05"]);
    });

    it("keeps a task due today with a past time out of the overdue filter", async () => {
        vi.useFakeTimers({ toFake: ["Date"] });
        vi.setSystemTime(new Date(2026, 11, 10, 16, 0));
        window.history.replaceState(null, "", "/workitems/?assigned_to=all&due=overdue");
        const inbox = await inboxWith([
            { pk: "a", title: "today 9", status: "open", due_date: "2026-12-10", due_time: "09:00" },
            { pk: "b", title: "yesterday 23:59", status: "open", due_date: "2026-12-09", due_time: "23:59" },
        ]);
        expect(inbox.openRows.map(row => row.title)).toEqual(["yesterday 23:59"]);
    });
});

describe("the offline person record with due times", () => {
    async function recordWith(workitems, root) {
        window.offlineClient = { getOfflineClient: vi.fn(async () => ({ workitems, assignableUsers: [], lastSynced: Date.now() })) };
        window.offlineStore = { getOfflineFacility: vi.fn(async () => null) };
        const view = components.offlineClientView();
        view.$el = root || document.createElement("div");
        view.$root = root;
        view._pk = "client-1";
        await view.load();
        return view.data.workitems.map(wi => wi.due_date_fmt);
    }

    it("shows a task without a time exactly as before and adds the time only where one is set", async () => {
        const workitems = [
            { pk: "a", title: "all-day", status: "open", due_date: "2026-12-10", due_time: null },
            { pk: "b", title: "legacy record", status: "open", due_date: "2026-12-10" },
            { pk: "c", title: "timed", status: "open", due_date: "2026-12-10", due_time: "09:05:00" },
            { pk: "d", title: "no deadline", status: "open", due_date: null, due_time: null },
        ];
        expect(await recordWith(workitems)).toEqual(["10.12.2026", "10.12.2026", "10.12.2026 · 09:05 Uhr", ""]);

        document.documentElement.lang = "en";
        const root = document.createElement("div");
        root.dataset.dueTimeLabel = "{time}";
        expect(await recordWith(workitems, root)).toEqual(["2026-12-10", "2026-12-10", "2026-12-10 · 09:05", ""]);
    });
});

describe("the offline task form with a due time", () => {
    function form(kind) {
        const c = components[kind]();
        const root = document.createElement("div");
        root.innerHTML = ["title", "due_date", "due_time", "remind_at"].map(field =>
            `<input id="test-${field}" data-wi-field="${field}" data-wi-error-id="error-${field}"` +
            (field === "due_time" ? ' data-wi-help-id="help-due_time"' : "") + `>
            <p id="error-${field}" role="alert" hidden></p>`).join("") + '<p id="help-due_time"></p>';
        document.body.append(root);
        c.$el = root;
        c.wiValues = window.offlineFormFields.emptyWorkItemValues();
        c.wiValues.title = "Termin";
        c.data = { workitems: [] };
        c.load = vi.fn(async () => {});
        c._pk = "client-1";
        return c;
    }

    it.each([
        ["offlineWorkItemCreate", c => c.saveCreate()],
        ["offlineClientView", c => c.saveCreateWorkItem()],
    ])("%s refuses a time without a due date at the time field and keeps both values", async (kind, save) => {
        const c = form(kind);
        c.$el.dataset.wiTimeWithoutDate = "Localized time needs a date";
        Object.assign(c.wiValues, { due_date: "", due_time: "09:00" });
        await save(c);
        expect(window.offlineEdit.markWorkItemNew).not.toHaveBeenCalled();
        expect(c.wiValues.due_time).toBe("09:00");
        const input = c.$el.querySelector('[data-wi-field="due_time"]');
        expect(input.getAttribute("aria-invalid")).toBe("true");
        expect(input.getAttribute("aria-describedby")).toBe("error-due_time help-due_time");
        expect(document.getElementById("error-due_time").textContent).toBe("Localized time needs a date");

        Object.assign(c.wiValues, { due_date: "2030-01-02" });
        c.clearWorkItemErrors();
        expect(input.hasAttribute("aria-invalid")).toBe(false);
        expect(input.getAttribute("aria-describedby")).toBe("help-due_time");
        await save(c);
        expect(window.offlineEdit.markWorkItemNew).toHaveBeenCalledOnce();
        expect(window.offlineEdit.markWorkItemNew.mock.calls[0][1]).toMatchObject({
            due_date: "2030-01-02", due_time: "09:00",
        });
    });

    it.each(["offlineClientView", "offlineWorkItemCreate"])("%s preserves each stored date independently", async kind => {
        vi.useFakeTimers({ toFake: ["Date"] });
        vi.setSystemTime(new Date(2026, 11, 10, 16, 0));
        const c = form(kind);
        const task = { pk: "recurring", title: "Follow-up", due_date: "2028-07-14", remind_at: "2028-07-13" };
        if (kind === "offlineClientView") c.startEditWorkItem(task);
        else {
            c.workitem = task;
            c.prefillEdit();
        }
        expect(c.wiDates).toMatchObject({
            min: "2026-12-10", max: "2027-12-31", dueMax: "2028-07-14", remindMax: "2028-07-13",
        });
        if (kind === "offlineClientView") c.startCreateWorkItem();
        else c.reset();
        expect(c.wiDates).toMatchObject({ dueMax: "2027-12-31", remindMax: "2027-12-31" });
    });

    it("prefills the stored time when a task is edited offline", async () => {
        const pk = "fdc05a79-401d-4d09-8bd0-bafde804f247";
        window.history.replaceState(null, "", `/workitems/${pk}/edit/`);
        window.offlineStore = {
            getOfflineFacility: vi.fn(async () => ({ userPk: "7", assignableUsers: [{ pk: "7", name: "Team" }] })),
            listOfflineWorkItemsAggregated: vi.fn(async () => [
                { pk, title: "Termin", status: "open", can_edit: true, updated_at: "v", due_date: "2030-01-02", due_time: "07:30" },
            ]),
        };
        const c = components.offlineWorkItemCreate();
        c.$el = document.createElement("div");
        await c.init();
        expect(c.wiValues.due_time).toBe("07:30");
        await c.saveCreate();
        expect(window.offlineEdit.markWorkItemModified.mock.calls[0][1]).toMatchObject({
            due_date: "2030-01-02", due_time: "07:30",
        });
    });

    it("omits the time for a record stored before the time existed", () => {
        // The server keeps a stored time when the field is missing; "" would clear it.
        const legacy = { item_type: "task", title: "T", priority: "normal", due_date: "2030-01-02", remind_at: "", recurrence: "none", assigned_to: "" };
        const formData = window.offlineFormFields.workItemFormData(legacy);
        expect(Object.hasOwn(formData, "due_time")).toBe(false);
        expect(formData.due_date).toBe("2030-01-02");
    });

    it("sends an emptied time so the server clears it", () => {
        const values = { ...window.offlineFormFields.emptyWorkItemValues(), title: "T", due_date: "2030-01-02", due_time: "" };
        const formData = window.offlineFormFields.workItemFormData(values);
        expect(Object.hasOwn(formData, "due_time")).toBe(true);
        expect(formData.due_time).toBe("");
    });
});
