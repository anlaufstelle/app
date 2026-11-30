import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const markup = `
    <nav data-testid="offline-nav-desktop">
        <a data-offline-nav-key="zeitstrom" data-offline-nav-url="/timeline/" href="/timeline/">Timeline</a>
        <a data-offline-nav-key="clients" data-offline-nav-url="/clients/">People</a>
        <a data-offline-nav-key="workitems" data-offline-nav-url="/workitems/" hidden>Tasks</a>
        <a data-offline-nav-key="cases" data-offline-nav-url="/cases/" hidden>Cases</a>
    </nav>
    <div data-offline-create-wrapper hidden>
        <a data-offline-primary-create="event" data-offline-create-url="/events/new/" hidden>Contact</a>
        <a data-offline-primary-create="workitem" data-offline-create-url="/workitems/new/" hidden>Task</a>
    </div>
    <a data-offline-client-back href="/clients/">Back</a>`;

beforeAll(async () => {
    await import("../../src/static/js/offline-shell.js");
});

beforeEach(() => {
    document.body.setAttribute("data-offline-shell", "");
    document.body.innerHTML = markup;
    window.crypto_session = { hasSessionKey: () => true };
    window.history.replaceState(null, "", "/clients/0f8fad5b-d9cb-469f-a165-70867728950e/");
});

function selector(attribute, value) {
    return document.querySelector(`[data-offline-${attribute}="${value}"]`);
}

describe("the shared offline frame", () => {
    it("marks the person section active and hides roles and facilities' unavailable entries", async () => {
        window.offlineStore = { getOfflineFacility: async () => ({
            navigation: { links: ["clients", "workitems"], create: ["event"] },
            features: ["handover"], documentTypes: [{ is_active: true }], assignableUsers: [],
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("primary-create", "event").hidden).toBe(false));
        expect(selector("nav-key", "clients").getAttribute("aria-current")).toBe("page");
        expect(selector("nav-key", "cases").hasAttribute("href")).toBe(false);
        expect(selector("nav-key", "workitems").hidden).toBe(true);
        expect(selector("primary-create", "workitem").hidden).toBe(true);
    });

    it.each(["/timeline/", "/timeline/?date=2026-11-29", "/"])("marks the Zeitstrom entry active at %s", async (path) => {
        window.history.replaceState(null, "", path);
        window.offlineStore = { getOfflineFacility: async () => ({ navigation: { links: [] } }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "zeitstrom").getAttribute("aria-current")).toBe("page"));
        expect(selector("nav-key", "clients").hasAttribute("aria-current")).toBe(false);
    });

    it("does not mark the Zeitstrom entry active at the former page address", async () => {
        window.history.replaceState(null, "", "/zeitstrom/");
        window.offlineStore = { getOfflineFacility: async () => ({ navigation: { links: [] } }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "clients").getAttribute("href")).toBe("/clients/"));
        expect(selector("nav-key", "zeitstrom").hasAttribute("aria-current")).toBe(false);
    });

    it("keeps a safe return link to the original committed list query", () => {
        history.replaceState({ offlineClientBack: "/clients/?q=Existing&age=u18" }, "");
        document.dispatchEvent(new Event("DOMContentLoaded"));
        expect(document.querySelector("[data-offline-client-back]").getAttribute("href")).toBe("/clients/?q=Existing&age=u18");
        history.replaceState({ offlineClientBack: "https://elsewhere.test/clients/?q=private" }, "");
        document.dispatchEvent(new Event("DOMContentLoaded"));
        expect(document.querySelector("[data-offline-client-back]").getAttribute("href")).toBe("/clients/");
    });

    it("keeps the people link when the key is locked and exposes no private action", async () => {
        window.crypto_session = { hasSessionKey: () => false };
        window.offlineStore = { getOfflineFacility: vi.fn() };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "clients").getAttribute("href")).toBe("/clients/"));
        expect(window.offlineStore.getOfflineFacility).not.toHaveBeenCalled();
        expect(document.querySelector("[data-offline-create-wrapper]").hidden).toBe(true);
    });
});
