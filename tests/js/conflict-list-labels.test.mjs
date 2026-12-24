// The conflict list names what a waiting request is about (Refs #3361). Its
// address ("POST /workitems/new/") says nothing to the person, and the content
// stays encrypted, so the line shows the kind and the time only.
import { beforeAll, describe, expect, it } from "vitest";

const UUID = "77777777-7777-4777-8777-777777777777";
let factory;

beforeAll(async () => {
    window.Alpine = {
        data: (name, build) => {
            if (name === "conflictList") factory = build;
        },
    };
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/conflict-list.js");
    document.dispatchEvent(new Event("alpine:init"));
});

function listItem(url, isDead) {
    const list = factory();
    list.$el = document.createElement("div");
    Object.assign(list.$el.dataset, {
        labelWorkitem: "Task",
        labelContact: "Contact",
        labelTally: "Tally",
        labelExportReport: "Report of an export",
        labelEntry: "Entry",
    });
    list.init();
    return list._queueItem({ id: 1, url, method: "POST", createdAt: Date.UTC(2026, 6, 1, 10, 0) }, isDead);
}

describe("a waiting request in the conflict list", () => {
    it.each([
        ["/workitems/new/", "Task"],
        [`/workitems/${UUID}/edit/`, "Task"],
        [`/partials/workitems/${UUID}/status/`, "Task"],
        ["/events/new/", "Contact"],
        [`/events/${UUID}/edit/`, "Contact"],
        ["/partials/tally/increment/", "Tally"],
        ["/api/v1/offline/audit/note-export/", "Report of an export"],
        ["/unknown/", "Entry"],
        [undefined, "Entry"],
    ])("names the kind of %s", (url, label) => {
        for (const isDead of [true, false]) {
            const item = listItem(url, isDead);
            expect(item.label).toBe(label);
            expect(item.createdAtFmt).toContain("2026");
        }
    });
});
