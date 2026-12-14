import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const components = {};
const pk = "fdc05a79-401d-4d09-8bd0-bafde804f247";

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
    window.history.replaceState(null, "", "/workitems/");
    document.body.innerHTML = "";
    window.offlineStore = {
        getOfflineFacility: vi.fn(async () => ({ userPk: "7", assignableUsers: [{ pk: "7", name: "Team" }] })),
        listOfflineWorkItemsAggregated: vi.fn(async () => []),
    };
    window.offlineEdit = {
        markWorkItemModified: vi.fn(async () => ({})),
        markWorkItemNew: vi.fn(async () => ({})),
    };
    window.offlineQueue = { enqueueRequest: vi.fn(async () => {}) };
});

describe("the offline work-item form", () => {
    it("queues the selected task document type and additional values for replay", async () => {
        window.history.replaceState(null, "", "/workitems/new/");
        window.offlineStore.getOfflineFacility.mockResolvedValue({
            userPk: "7", assignableUsers: [{pk: "7", name: "Team"}],
            workitemDocumentTypes: [{pk: "dt1", name: "Team", fields: [
                {slug: "code", name: "Code", field_type: "text", is_required: true},
                {slug: "priority", name: "Priority", field_type: "text"},
                {slug: "recurrence", name: "Recurrence", field_type: "text"},
            ]}],
        });
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("form");
        await form.init();
        expect(form.workitemDocumentType).toBe("dt1");
        form.wiValues.title = "Prepare";
        form.wiValues.priority = "urgent";
        form.editValues.priority = "normal";
        form.editValues.recurrence = "monthly";
        form.editValues.code = "desk";

        await form.saveCreate();

        expect(window.offlineEdit.markWorkItemNew).toHaveBeenCalledWith("", expect.objectContaining({
            title: "Prepare", document_type: "dt1", code: "desk",
            priority: "urgent", recurrence: "none", detail_priority: "normal", detail_recurrence: "monthly",
        }));
    });

    it.each(["", "person-a"])("updates the local record at the canonical edit address (person %s)", async clientPk => {
        window.history.replaceState(null, "", `/workitems/${pk}/edit/?back=%2Fworkitems%2F%3Fpriority%3Durgent`);
        window.offlineStore.listOfflineWorkItemsAggregated.mockResolvedValue([
            { pk, clientPk, title: "Original", status: "open", can_edit: true, updated_at: "version", assigned_to_pk: "7" },
        ]);
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("div");
        await form.init();
        expect(form.showForm).toBe(true);
        expect(form.wiValues.title).toBe("Original");
        expect(form.backUrl).toBe("/workitems/?priority=urgent");
        form.wiValues.title = "Edited";
        form.wiValues.priority = "urgent";
        await form.saveCreate();
        expect(window.offlineEdit.markWorkItemModified).toHaveBeenCalledWith(
            pk, expect.objectContaining({ title: "Edited", priority: "urgent", assigned_to: "7" }),
            { clientPk, expectedUpdatedAt: "version", canEdit: true },
        );
        expect(window.offlineEdit.markWorkItemNew).not.toHaveBeenCalled();
        expect(form.saved).toBe(true);
    });

    it("offers a review instead of promising automatic sync for a blocked save", () => {
        const form = components.offlineWorkItemCreate();
        form.trackWrite({ pk, localStatus: "dead" });
        expect(form.syncProblem).toBe(true);
        expect(form.syncWaiting).toBe(false);
    });

    it("shows the read-only explanation and refuses direct submission without edit rights", async () => {
        window.history.replaceState(null, "", `/workitems/${pk}/edit/?back=https://example.test/workitems/`);
        window.offlineStore.listOfflineWorkItemsAggregated.mockResolvedValue([{ pk, can_edit: false, title: "Read only" }]);
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("div");
        await form.init();
        expect(form.backUrl).toBe("/workitems/");
        expect(form.showAssistantGate).toBe(true);
        expect(form.editForbidden).toBe(true);
        expect(form.showForm).toBe(false);
        await form.saveCreate();
        expect(window.offlineEdit.markWorkItemModified).not.toHaveBeenCalled();
        expect(window.offlineEdit.markWorkItemNew).not.toHaveBeenCalled();
    });
});

describe("the offline work-item inbox", () => {
    it("keeps stale cached rows hidden after the facility disables work items", async () => {
        window.offlineStore.getOfflineFacility.mockResolvedValue({ features: ["handover"] });
        const inbox = components.offlineWorkItemList();
        inbox.$el = document.createElement("div");
        await inbox.load();
        expect(inbox.moduleDisabled).toBe(true);
        expect(inbox.ready).toBe(false);
        expect(window.offlineStore.listOfflineWorkItemsAggregated).not.toHaveBeenCalled();
    });
    it("uses the online mine/team, priority, due and status semantics on the local rows", async () => {
        window.history.replaceState(null, "", "/workitems/?priority=urgent&due=none");
        window.offlineStore.listOfflineWorkItemsAggregated.mockResolvedValue([
            { pk, title: "Mine", can_edit: true, status: "open", priority: "urgent", assigned_to_pk: "7" },
            { pk: "team", title: "Team", status: "in_progress", priority: "urgent", assigned_to_pk: "" },
            { pk: "other", title: "Other", status: "open", priority: "urgent", assigned_to_pk: "8" },
            { pk: "due", title: "With due date", status: "open", priority: "urgent", due_date: "2026-10-29" },
            { pk: "normal", title: "Normal", status: "open", priority: "normal" },
        ]);
        const inbox = components.offlineWorkItemList();
        inbox.$root = document.createElement("div");
        await inbox.load();
        expect(inbox.openRows.map(row => row.title)).toEqual(["Mine"]);
        expect(inbox.inProgressRows.map(row => row.title)).toEqual(["Team"]);
        expect(inbox.openRows[0].editHref).toContain(`/workitems/${pk}/edit/?back=`);
    });

    it("keeps older cached bundles visible and includes dismissed tasks in the selected archive", async () => {
        window.history.replaceState(null, "", "/workitems/?status=done&done_period=all");
        window.offlineStore.getOfflineFacility.mockResolvedValue({ assignableUsers: [] });
        window.offlineStore.listOfflineWorkItemsAggregated.mockResolvedValue([
            { pk, title: "Archived", status: "dismissed", assigned_to_pk: "8", due_date: "2026-10-29" },
        ]);
        const inbox = components.offlineWorkItemList();
        inbox.$root = document.createElement("div");
        inbox.$root.dataset.doneLabel = "Erledigt";
        await inbox.load();
        expect(inbox.filters.assigned_to).toBe("all");
        expect(inbox.groups[0].key).toBe("done");
        expect(inbox.groups[0].title).toBe("Erledigt");
        expect(inbox.groups[0].rows[0]).toMatchObject({ title: "Archived", statusDismissed: true });
    });

    it("queues an allowed status change with its version and person reference", async () => {
        window.offlineStore.listOfflineWorkItemsAggregated.mockResolvedValue([
            { pk, title: "Team", status: "open", can_edit: false, can_change_status: true,
                updated_at: "version", clientPk: "person-a" },
        ]);
        const inbox = components.offlineWorkItemList();
        inbox.$root = document.createElement("div");
        inbox.$root.dataset.confirmDone = "Status wirklich ändern?";
        const confirm = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
        await inbox.load();
        await inbox.changeStatus({ target: { dataset: { pk }, value: "done" } });
        expect(confirm).toHaveBeenCalledWith("Status wirklich ändern?");
        expect(window.offlineQueue.enqueueRequest).not.toHaveBeenCalled();
        await inbox.changeStatus({ target: { dataset: { pk }, value: "done" } });
        const [url, method, body] = window.offlineQueue.enqueueRequest.mock.calls[0];
        expect(url).toBe(`/partials/workitems/${pk}/status/`);
        expect(method).toBe("POST");
        expect(Object.fromEntries(new URLSearchParams(body))).toEqual({
            status: "done", expected_updated_at: "version", client: "person-a",
        });
    });
});

describe("offline task holds", () => {
    it("excludes only people who cannot receive a new task, including a direct link", async () => {
        window.history.replaceState(null, "", "/workitems/new/?client=" + pk);
        window.offlineStore.listOfflineClientsDetailed = async () => [
            { pk, pseudonym: "Held", active_legal_hold: true, can_create_workitem: false, workitems_held: true },
            { pk: "other", pseudonym: "Related", active_legal_hold: true, can_create_workitem: true },
            { pk: "old", pseudonym: "Previous bundle" },
        ];
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("form");
        await form.init();
        expect(form.clientOptions.map(o => o.value)).toEqual(["other", "old"]);
        expect(form.clientPk).toBe("");
        expect(form.requestedClientHeld).toBe(true);
        expect(form.showForm).toBe(false);
        form.wiValues.title = "Never detach";
        await form.saveCreate();
        expect(window.offlineEdit.markWorkItemNew).not.toHaveBeenCalled();
    });

    it("keeps a disabled person-specific link out of standalone creation without reporting a hold", async () => {
        window.history.replaceState(null, "", "/workitems/new/?client=" + pk);
        window.offlineStore.listOfflineClientsDetailed = async () => [
            { pk, pseudonym: "Related", active_legal_hold: true, can_create_workitem: false, workitems_held: false },
        ];
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("form");
        await form.init();

        expect(form.protectedRecord).toBe(false);
        expect(form.showForm).toBe(false);
        form.wiValues.title = "Never detach";
        await form.saveCreate();
        expect(window.offlineEdit.markWorkItemNew).not.toHaveBeenCalled();
    });

    it.each([false, true])("does not detach a bookmarked task without the requested person (read error %s)", async (readError) => {
        window.history.replaceState(null, "", "/workitems/new/?client=" + pk);
        window.offlineStore.listOfflineClientsDetailed = readError
            ? vi.fn().mockRejectedValue(new Error("unavailable"))
            : vi.fn().mockResolvedValue([]);
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("form");
        await form.init();

        expect(form.showUnavailable).toBe(true);
        expect(form.showForm).toBe(false);
        form.wiValues.title = "Never detach";
        await form.saveCreate();
        expect(window.offlineEdit.markWorkItemNew).not.toHaveBeenCalled();
        expect(form.onlineCreateHref).toBe(`/workitems/new/?client=${pk}`);
    });

    it("renders a held task read-only even when a local overlay has older permissions", async () => {
        const task = { pk, status: "open", active_legal_hold: true, can_edit: true,
            can_change_status: true, updated_at: "2026-11-02T10:00:00Z" };
        window.offlineStore.listOfflineWorkItemsAggregated.mockResolvedValue([task]);
        const inbox = components.offlineWorkItemList();
        inbox.$root = document.createElement("div");
        await inbox.load();
        expect(inbox.openRows[0]).toMatchObject({
            activeLegalHold: true, editHref: "", readOnly: true, canChangeStatus: false,
        });
        window.history.replaceState(null, "", "/workitems/" + pk + "/edit/");
        const form = components.offlineWorkItemCreate();
        form.$el = document.createElement("form");
        await form.init();
        expect(form.showForm).toBe(false);
        expect(form.editForbidden).toBe(true);
    });
});
