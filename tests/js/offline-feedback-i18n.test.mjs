import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";
import { describe, expect, it } from "vitest";

const labels = {
    i18nOfflineClientAvailable: "Person is now available offline.",
    i18nOfflineKeyInactive: "Offline key is not active — please sign in again.",
    i18nOfflineStorageUnavailable: "Offline storage is unavailable.",
    i18nOfflineConflictChanged: "The server has changed again. Please review the conflict once more.",
};

function page(module) {
    const dom = new JSDOM("<body></body>", { url: "https://example.test/", runScripts: "outside-only" });
    const w = dom.window;
    Object.assign(w.document.body.dataset, labels);
    const factories = {};
    w.Alpine = { data: (name, build) => { factories[name] = build; } };
    w.eval(readFileSync(`src/static/js/${module}.js`, "utf8"));
    w.document.dispatchEvent(new w.Event("alpine:init"));
    return { dom, w, factories };
}

describe("translated offline feedback", () => {
    it.each(["client-row-offline", "offline-client-badge"])("uses delivered success and key-error labels in %s", async (module) => {
        const { dom, w, factories } = page(module);
        try {
            w.crypto_session = { isSupported: () => true };
            w.offlineClient = {
                takeClientOffline: async () => ({}), isClientOffline: async () => false,
            };
            const component = factories[module === "client-row-offline" ? "clientRowOffline" : "offlineClientBadge"]();
            let feedback;
            w.addEventListener("offline-feedback", (event) => { feedback = event.detail.text; });
            const message = () => module === "client-row-offline" ? feedback : component.message;
            await component.toggleOffline();
            expect(message()).toBe(labels.i18nOfflineClientAvailable);
            w.offlineClient.takeClientOffline = async () => { throw Object.assign(new Error("Missing key"), { name: "NoSessionKeyError" }); };
            await component.toggleOffline();
            expect(message()).toBe(labels.i18nOfflineKeyInactive);
        } finally { dom.window.close(); }
    });

    it("uses delivered storage and repeated-conflict labels", async () => {
        const { dom, w, factories } = page("conflict-resolver");
        try {
            const component = factories.conflictResolver();
            await component.load();
            expect(component.error).toBe(labels.i18nOfflineStorageUnavailable);
            component.load = () => {};
            component._markResult({ status: "conflict" });
            expect(component.error).toBe(labels.i18nOfflineConflictChanged);
        } finally { dom.window.close(); }
    });
});

it("shows English conflict outcomes without a JavaScript catalogue", async () => {
    const { dom, w, factories } = page("conflict-resolver");
    try {
        w.document.documentElement.lang = "en";
        Object.assign(w.document.body.dataset, {
            i18nRevocationPending: "Synchronization waiting for revocation check",
            i18nConflictMissing: "The local record is no longer available. Reload the conflict list.",
            i18nConflictNetwork: "No network connection. The conflict was saved locally.",
        });
        const component = factories.conflictResolver();
        component._markResult({ status: "revocation-pending" });
        expect(component.statusMessage).toBe(w.document.body.dataset.i18nRevocationPending);
        component._markResult({ status: "missing" });
        expect(component.statusMessage).toBe(w.document.body.dataset.i18nConflictMissing);
        component._markResult({ status: "network-error" });
        expect(component.error).toBe(w.document.body.dataset.i18nConflictNetwork);
    } finally { dom.window.close(); }
});

it("shows the translated error when offline creation is unavailable", async () => {
    const { dom, w, factories } = page("offline-create");
    try {
        w.document.documentElement.lang = "en";
        w.document.body.dataset.i18nCreateUnavailable = "Offline entry is unavailable.";
        const component = factories.offlineEventCreate();
        await component.saveCreate();
        expect(component.editError).toBe(w.document.body.dataset.i18nCreateUnavailable);
    } finally { dom.window.close(); }
});

it.each(["client-row-offline", "offline-client-badge"])("shows the English storage-full message in %s", async module => {
    const { dom, w, factories } = page(module);
    try {
        w.document.documentElement.lang = "en";
        w.document.body.dataset.i18nTakeQuota = "Storage is full. Free up local storage and try again.";
        w.crypto_session = { isSupported: () => true };
        w.offlineClient = { takeClientOffline: async () => { throw new w.DOMException("", "QuotaExceededError"); } };
        const component = factories[module === "client-row-offline" ? "clientRowOffline" : "offlineClientBadge"]();
        let feedback;
        w.addEventListener("offline-feedback", event => { feedback = event.detail.text; });
        await component.toggleOffline();
        expect(feedback || component.message).toBe(w.document.body.dataset.i18nTakeQuota);
    } finally { dom.window.close(); }
});
