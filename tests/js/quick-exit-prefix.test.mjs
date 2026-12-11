import { afterEach, expect, it, vi } from "vitest";

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    delete window.crypto_session;
    delete window.csrfUtils;
    delete window.getCsrfToken;
});

it("obtains a real CSRF token from the mounted endpoint before sending the logout beacon", async () => {
    document.body.innerHTML = `
        <div data-quick-exit-slot hidden><button id="quick-exit-button">Leave</button></div>
        <main>Private content</main>
        <div id="privacy-screen" hidden><div id="privacy-screen-panel">
            <p id="privacy-screen-title">Resume</p><button id="privacy-screen-resume">Resume</button>
        </div></div>`;
    document.body.dataset.offlineShell = "";
    document.body.dataset.csrfUrl = "/support/api/v1/offline/csrf/";
    document.body.dataset.quickExitLogoutUrl = "/support/logout/";
    window.localStorage.clear();
    const fetchToken = vi.fn(async (url) => ({
        ok: url === "/support/api/v1/offline/csrf/",
        json: async () => ({ csrftoken: "TOKEN/FRESH" }),
    }));
    vi.stubGlobal("fetch", fetchToken);
    const replace = vi.fn();
    Object.defineProperty(window, "location", {
        configurable: true,
        value: { href: "http://localhost/support/offline/clients/", replace },
    });
    const beacon = vi.fn(() => true);
    Object.defineProperty(navigator, "sendBeacon", { configurable: true, value: beacon });
    window.crypto_session = {
        clearSessionKey: async () => ({ persisted: true }),
        hasPersistedSessionKey: async () => false,
    };
    await import("../../src/static/js/csrf.js");
    await import("../../src/static/js/csrf-utils.js");
    await import("../../src/static/js/quick-exit.js");

    await window.quickExit.trigger();

    expect(fetchToken).toHaveBeenCalledWith(
        "/support/api/v1/offline/csrf/",
        expect.objectContaining({ method: "GET", credentials: "same-origin" })
    );
    expect(beacon).toHaveBeenCalledWith("/support/logout/", expect.any(Blob));
    const body = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.readAsText(beacon.mock.calls[0][1]);
    });
    expect(body).toBe("csrfmiddlewaretoken=TOKEN%2FFRESH");
    expect(beacon.mock.invocationCallOrder[0]).toBeLessThan(replace.mock.invocationCallOrder[0]);
});
