// Refs #3316: the offline inbox finds no task by the id of an account the
// facility may not name, exactly like the online inbox.
import { beforeAll, beforeEach, expect, it, vi } from "vitest";

const components = {};
const HIDDEN = "41";
const VISIBLE = "7";

function task(pk, assignee, visible) {
    return {
        pk,
        title: pk,
        status: "open",
        priority: "normal",
        item_type: "task",
        due_date: null,
        created_at: "2026-12-01T09:00:00+00:00",
        assigned_to_pk: assignee,
        assigned_to_visible: visible,
        can_edit: true,
        can_change_status: true,
        localStatus: "clean",
    };
}

const TASKS = [
    task("hidden-task", HIDDEN, false),
    task("visible-task", VISIBLE, true),
    task("open-task", null, false),
    // Created offline: the store marks an assignee the roster names as visible.
    { ...task("local-task", VISIBLE, true), localStatus: "new" },
    // Without the store's marker no assignee id finds a task.
    { ...task("unmarked-task", VISIBLE, undefined), localStatus: "new" },
];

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
    await import("../../src/static/js/offline-workitem-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(() => {
    window.offlineStore = {
        getOfflineFacility: vi.fn(async () => ({ userPk: "9", assignableUsers: [{ pk: VISIBLE, name: "Team" }] })),
        listOfflineWorkItemsAggregated: vi.fn(async () => TASKS),
    };
});

async function found(query) {
    window.history.replaceState(null, "", "/workitems/" + query);
    const list = components.offlineWorkItemList();
    await list.load();
    return list.filteredTasks.map((item) => item.pk).sort();
}

it("finds nothing by the id of a hidden assignee", async () => {
    expect(await found("?assigned_to=" + HIDDEN)).toEqual([]);
});

it("finds the tasks of a visible assignee by its id", async () => {
    expect(await found("?assigned_to=" + VISIBLE)).toEqual(["local-task", "visible-task"]);
});

it("keeps the hidden assignee's task in the unfiltered list", async () => {
    expect(await found("?assigned_to=all")).toEqual([
        "hidden-task",
        "local-task",
        "open-task",
        "unmarked-task",
        "visible-task",
    ]);
});
