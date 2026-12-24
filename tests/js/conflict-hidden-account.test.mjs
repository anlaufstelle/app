// Refs #3330: the comparison after HTTP 409 names the assignee of a task by
// the shared rule. An account the facility may not see appears in neither
// column, and its internal id does not appear either: two different ids or one
// id next to a name would still tell which record belongs to it.
import { afterEach, beforeEach, expect, it } from "vitest";

import {
    BOTH, closeBrowser, facilityCopy, HIDDEN, HIDDEN_NAME, HOUR, mount, ONLY_VISIBLE, openPage, PERSON, personCopy, resetBrowser,
    TASK, VISIBLE,
} from "./_offline_tabs.mjs";

beforeEach(resetBrowser);
afterEach(closeBrowser);

const task = (assignee, title) => ({
    title, item_type: "task", priority: "normal", due_date: "", due_time: "", remind_at: "", recurrence: "none", assigned_to: assignee,
});

async function openConflict(local, server) {
    const now = Date.now();
    const w = await openPage(`/offline/conflicts/${TASK}/`);
    // The person copy is older than the promotion, the facility copy is current.
    await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: BOTH }));
    await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: ONLY_VISIBLE }));
    await w.offlineStore.saveOfflineEdit({
        pk: TASK, clientPk: PERSON, localStatus: "modified",
        data: { kind: "workitem", formData: task(local, "Local title"), expectedUpdatedAt: "2026-12-01T09:00:00+00:00" },
    });
    await w.offlineStore.saveConflictState(TASK, {
        ...task(server, "Server title"), status: "open", updated_at: "2026-12-02T09:00:00+00:00",
    });
    const resolver = await mount(w, "conflictResolver", { eventPk: TASK });
    expect(resolver.error).toBe("");
    return { w, resolver, row: resolver.diffRows.find((entry) => entry.key === "assigned_to") };
}

it.each([
    ["both versions", HIDDEN, HIDDEN],
    ["the local version", HIDDEN, VISIBLE],
    ["the server version", VISIBLE, HIDDEN],
])("a hidden assignee in %s is shown without name and id", async (_label, local, server) => {
    const { row } = await openConflict(local, server);
    const shown = [row.localFmt, row.serverFmt].map(String);
    for (const text of shown) {
        expect(text).not.toContain(HIDDEN);
        expect(text).not.toContain(HIDDEN_NAME);
    }
    // The hidden account is still marked as set, unlike a task without assignee.
    for (const [index, assignee] of [local, server].entries()) {
        if (assignee === HIDDEN) expect(shown[index]).not.toBe("");
    }
});

it("keeping the own version still sends the unchanged assignment", async () => {
    const { w, resolver } = await openConflict(HIDDEN, HIDDEN);
    let sent;
    w.offlineStore.applyClientRevocations = async () => ({ status: "ok" });
    w.offlineStore.isRevocationPending = async () => false;
    w.offlineEdit.replayModifiedEvent = async (record) => { sent = record.data.formData; return { status: "synced" }; };
    await resolver.keepLocal();
    expect(sent.assigned_to).toBe(HIDDEN);
});

it("the note of a rejected task names no hidden account", async () => {
    const now = Date.now();
    const w = await openPage("/offline/conflicts/");
    await w.offlineStore.saveClientBundle(personCopy(w, { at: now - HOUR, users: BOTH }));
    await w.offlineStore.saveFacilityBundle(facilityCopy({ at: now, users: ONLY_VISIBLE }));
    await w.offlineStore.saveOfflineEdit({
        pk: TASK, clientPk: PERSON, localStatus: "modified",
        data: { kind: "workitem", formData: task(HIDDEN, "Local title") },
    });
    await w.offlineStore.markEventDead(TASK, "invalid", "{}");
    const list = await mount(w, "conflictList");
    const [item] = list.deadEvents;
    expect(item.noteText).toContain("Local title");
    expect(item.noteText).not.toMatch(new RegExp(`assigned_to: *${HIDDEN}\\b`));
});
