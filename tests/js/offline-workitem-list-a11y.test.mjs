import { readFileSync } from "node:fs";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import Alpine from "@alpinejs/csp";

// Mount the real offline task list template with the CSP build of Alpine, so
// the test sees the same live region, handlers and x-if branches as a browser.
const source = readFileSync("src/templates/core/workitems/offline_workitem_list.html", "utf8");
// The view's choice lists, rendered into the option loops of the filters.
const choices = {
    item_type_choices: ["task", "hint"],
    priority_choices: ["urgent", "important", "normal"],
    due_filter_choices: ["overdue", "today", "next7", "none"],
    status_filter_choices: ["open", "in_progress", "done"],
    done_period_choices: ["7", "30", "all"],
};
const content = source.match(/{% block content %}([\s\S]*?){% endblock %}/)[1]
    .replace(/{#[\s\S]*?#}/g, "")
    .replace(/{% for value, label in (\w+) %}([\s\S]*?){% endfor %}/g, (_match, name, body) =>
        choices[name].map(value => body.replaceAll("{{ value }}", value).replaceAll("{{ label }}", value)).join(""))
    .replace(/{% include [^%]*%}/g, "<div></div>")
    .replace(/{% trans (["'])(.*?)\1 %}/g, "$2");
if (content.includes("{%") || content.includes("{{")) {
    throw new Error("The offline task list template uses template syntax this test does not render.");
}

let root;
let store;

function task(pk, overrides = {}) {
    return {
        pk, title: `Task ${pk}`, status: "open", priority: "normal", can_edit: true,
        updated_at: "version", assigned_to_pk: "7", created_at: `2026-12-0${pk.length}`, ...overrides,
    };
}

function announcer() {
    return root.querySelector('[data-testid="offline-workitem-announcer"]');
}

function row(pk) {
    return root.querySelector(`[data-testid="offline-workitem-row"][data-pk="${pk}"]`);
}

async function mount(tasks) {
    store = {
        tasks,
        loadingDuringReads: [],
        getOfflineFacility: vi.fn(async () => ({ userPk: "7", assignableUsers: [{ pk: "7", name: "Team" }] })),
        listOfflineWorkItemsAggregated: vi.fn(async () => {
            store.loadingDuringReads.push(root && Alpine.$data(root).loading);
            return store.tasks.map(item => ({ ...item }));
        }),
    };
    window.offlineStore = store;
    document.body.innerHTML = content;
    root = document.querySelector('[data-testid="offline-workitem-list"]');
    Alpine.initTree(root);
    await vi.waitFor(() => expect(Alpine.$data(root).ready).toBe(true));
    await Alpine.nextTick();
}

function choose(control, value) {
    control.value = value;
    control.dispatchEvent(new Event("change", { bubbles: true }));
}

beforeAll(async () => {
    window.Alpine = Alpine;
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-workitem-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(() => {
    window.history.replaceState(null, "", "/workitems/");
    window.offlineQueue = { enqueueRequest: vi.fn(async () => {
        const queued = store.tasks.find(item => item.pk === "a");
        queued.status = "in_progress";
        queued.statusChange = { status: "in_progress" };
    }) };
});

afterEach(() => {
    Alpine.destroyTree(root);
    document.body.innerHTML = "";
    delete window.offlineStore;
    delete window.offlineQueue;
});

describe("the offline task list for assistive technology", () => {
    it("keeps a live region outside every conditional part of the list", async () => {
        await mount([task("a")]);
        const region = announcer();
        expect(region).not.toBeNull();
        expect(region.getAttribute("role")).toBe("status");
        expect(region.closest("[x-show], [hidden]")).toBeNull();
        expect(region.hidden).toBe(false);
    });

    it("announces how many tasks a filter leaves", async () => {
        await mount([task("a", { priority: "urgent" }), task("bb"), task("ccc")]);
        const priority = root.querySelector('select[name="priority"]');

        choose(priority, "urgent");
        await vi.waitFor(() => expect(announcer().textContent).toBe("1 Aufgabe gefunden."));
        choose(priority, "");
        await vi.waitFor(() => expect(announcer().textContent).toBe("3 Aufgaben gefunden."));
        choose(root.querySelector('select[name="due"]'), "overdue");
        await vi.waitFor(() => expect(announcer().textContent).toBe("Keine Aufgabe gefunden."));
    });

    it("announces the queued status change and keeps the focus in the changed row", async () => {
        await mount([task("a"), task("bb")]);
        const status = row("a").querySelector('[data-testid="offline-workitem-status"]');
        status.focus();

        choose(status, "in_progress");

        await vi.waitFor(() => expect(announcer().textContent).toBe(
            "Offline gespeichert – wird beim nächsten Online-Kontakt synchronisiert."));
        await vi.waitFor(() => expect(row("a").contains(document.activeElement)).toBe(true));
        expect(store.loadingDuringReads.slice(1)).toEqual([false]);
    });

    it("moves the focus to the next task when the changed task leaves the filtered list", async () => {
        window.history.replaceState(null, "", "/workitems/?status=open");
        await mount([task("a"), task("bb")]);
        const status = row("a").querySelector('[data-testid="offline-workitem-status"]');
        status.focus();

        choose(status, "in_progress");

        await vi.waitFor(() => expect(row("a")).toBeNull());
        await vi.waitFor(() => expect(row("bb").contains(document.activeElement)).toBe(true));
    });

    it("refreshes after a sync without hiding the list", async () => {
        await mount([task("a")]);
        window.dispatchEvent(new Event("offline-sync-finished"));
        await vi.waitFor(() => expect(store.listOfflineWorkItemsAggregated).toHaveBeenCalledTimes(2));
        expect(store.loadingDuringReads).toEqual([true, false]);
    });
});
