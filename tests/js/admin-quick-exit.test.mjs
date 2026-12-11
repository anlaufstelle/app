import { beforeEach, expect, it, vi } from "vitest";

beforeEach(() => {
    vi.resetModules();
    document.body.innerHTML = "";
    Object.keys(document.body.dataset).forEach((key) => delete document.body.dataset[key]);
});

it("copies the rendered management configuration before the shared consumers initialize", async () => {
    document.body.innerHTML = `<div id="admin-quick-exit-config" hidden
        data-quick-exit-enabled="0" data-quick-exit-button="0" data-quick-exit-revision="123"
        data-quick-exit-scope="facility-a" data-quick-exit-url="https://example.org/weather"
        data-privacy-screen="1" data-quick-exit-logout-url="/support/logout/"
        data-user-id="42" data-session-age="900" data-offline-key-max-age="1800"></div>`;

    await import("../../src/static/js/admin-quick-exit.js");

    expect({ ...document.body.dataset }).toEqual({
        quickExitEnabled: "0",
        quickExitButton: "0",
        quickExitRevision: "123",
        quickExitScope: "facility-a",
        quickExitUrl: "https://example.org/weather",
        privacyScreen: "1",
        quickExitLogoutUrl: "/support/logout/",
        userId: "42",
        sessionAge: "900",
        offlineKeyMaxAge: "1800",
    });
});

it("leaves a page without management configuration alone", async () => {
    document.body.dataset.quickExitEnabled = "0";

    await import("../../src/static/js/admin-quick-exit.js");

    expect({ ...document.body.dataset }).toEqual({ quickExitEnabled: "0" });
});
