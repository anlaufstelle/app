import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import Dexie from "dexie";
import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

const SALT = "c2FsdHNhbHRzYWx0";

beforeAll(async () => {
    window.Dexie = globalThis.Dexie = Dexie;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.ready();
    await importOfflineStoreModules();
});

let navigations;
let nativeSubmit;

beforeEach(() => {
    vi.resetModules();
    document.body.innerHTML = '<meta name="csrf-token" content="login-token">'
        + '<form id="login-form" method="post"><input name="username" value="miriam"><input name="password" value="pw"></form>';
    delete document.body.dataset.userId;
    vi.spyOn(window.offlineStore, "revalidateCachedFacility").mockResolvedValue({ ok: true });
    nativeSubmit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => {});
    // Record navigations instead of letting jsdom report "not implemented".
    navigations = [];
    vi.stubGlobal("location", {
        search: "",
        pathname: "/login/",
        set href(value) { navigations.push(value); },
        get href() { return "http://localhost/login/"; },
    });
    vi.spyOn(console, "warn").mockImplementation(() => {});
});
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

// ``crypto_session`` is frozen, so failures come from the real derivation:
// an undecodable salt makes it throw, a key wipe in between revokes the attempt.
function stubFetch(loginResponse, { salt = SALT, beforeSalt } = {}) {
    vi.stubGlobal("fetch", vi.fn(async (url, options = {}) => {
        if (options.method === "POST" && String(url).includes("/auth/offline-key-salt/")) {
            if (beforeSalt) await beforeSalt();
            return { ok: true, json: async () => ({ salt, home_url: "/", offline_key_max_age: 3600 }) };
        }
        if (options.method === "POST") return loginResponse;
        return { ok: true, text: async () => '<meta name="csrf-token" content="fresh">' };
    }));
}

async function submitLogin() {
    await import("../../src/static/js/auth-bootstrap.js");
    document.getElementById("login-form").dispatchEvent(new Event("submit", { cancelable: true }));
}

const accepted = { status: 302, type: "opaqueredirect", ok: false };
// The answer to the scripted submit of a password change; a redirect is no success there (Refs #3356).
const passwordChanged = { status: 204, type: "basic", ok: true };

describe("login after the server accepted the credentials", () => {
    it("navigates home instead of re-posting when derivation throws after sign-in", async () => {
        stubFetch(accepted, { salt: "!!!" });
        await submitLogin();
        await vi.waitFor(() => expect(navigations).toEqual(["/"]));
        expect(nativeSubmit).not.toHaveBeenCalled();
        expect(console.warn).toHaveBeenCalled();
    });

    it("leaves the login page after sign-in even on NoSessionKeyError", async () => {
        // Another tab wipes the key while this login is deriving it.
        stubFetch(accepted, { beforeSalt: () => window.crypto_session.clearSessionKey() });
        await submitLogin();
        await vi.waitFor(() => expect(navigations).toEqual(["/"]));
        expect(nativeSubmit).not.toHaveBeenCalled();
    });

    it("does not re-post when the salt response is not JSON", async () => {
        vi.stubGlobal("fetch", vi.fn(async (url, options = {}) => {
            if (options.method === "POST" && String(url).includes("/auth/offline-key-salt/")) {
                return { ok: true, json: async () => { throw new SyntaxError("Unexpected token <"); } };
            }
            if (options.method === "POST") return accepted;
            return { ok: true, text: async () => '<meta name="csrf-token" content="fresh">' };
        }));
        await submitLogin();
        await vi.waitFor(() => expect(navigations).toEqual(["/"]));
        expect(nativeSubmit).not.toHaveBeenCalled();
    });
});

describe("password change after the server accepted the new password", () => {
    it("navigates home instead of re-posting the spent form when derivation fails", async () => {
        document.body.innerHTML = '<meta name="csrf-token" content="page-token">'
            + '<form id="password-change-form" method="post"><input name="new_password1" value="pw"></form>';
        vi.spyOn(window.offlineStore, "countUnsyncedEvents").mockResolvedValue(0);
        vi.spyOn(window.offlineStore, "purgeAll").mockResolvedValue();
        stubFetch(passwordChanged, { salt: "!!!" });
        await import("../../src/static/js/auth-bootstrap.js");
        document.getElementById("password-change-form").dispatchEvent(new Event("submit", { cancelable: true }));
        await vi.waitFor(() => expect(navigations).toEqual(["/"]));
        expect(nativeSubmit).not.toHaveBeenCalled();
    });
});

const retryMessage = "Please try again.";
const rateLimitMessage = "Wait a moment before trying again.";

function renderAuthForm(formId, passwordField, token, error = "") {
    return `<meta name="csrf-token" content="${token}">
        <div data-auth-errors data-retry-message="${retryMessage}" data-rate-limit-message="${rateLimitMessage}">
            ${error ? `<p role="alert">${error}</p>` : ""}
        </div>
        <form id="${formId}" method="post" data-unsynced-confirm-text="{count} pending">
            <input name="csrfmiddlewaretoken" type="hidden" value="${token}">
            <input name="${passwordField}" type="password" autocomplete="current-password"
                ${error ? 'aria-invalid="true" aria-describedby="password-error"' : ""}>
            ${error ? '<span id="password-error">Check your password</span>' : ""}
        </form>`;
}

function attemptSubmit(form, passwordField, password) {
    form.elements.namedItem(passwordField).value = password;
    form.dispatchEvent(new Event("submit", { cancelable: true }));
}

describe.each([
    ["login-form", "password"],
    ["password-change-form", "new_password1"],
])("rejected %s", (formId, passwordField) => {
    it("renders the form errors from one POST and uses the fresh token on a deliberate retry", async () => {
        document.body.innerHTML = renderAuthForm(formId, passwordField, "first-token");
        const purge = vi.spyOn(window.offlineStore, "purgeAll").mockResolvedValue();
        vi.spyOn(window.offlineStore, "countUnsyncedEvents").mockResolvedValue(1);
        vi.spyOn(window.offlineStore, "countQueueByStatus").mockResolvedValue({ total: 0 });
        const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
        const form = document.getElementById(formId);
        vi.spyOn(form, "requestSubmit").mockImplementation(() => {
            form.dispatchEvent(new Event("submit", { cancelable: true }));
        });
        const error = "Your password was incorrect.";
        stubFetch({ status: 200, type: "basic", ok: true,
            text: async () => renderAuthForm(formId, passwordField, "next-token", error) });
        await import("../../src/static/js/auth-bootstrap.js");

        attemptSubmit(form, passwordField, "first-password");
        await vi.waitFor(() => expect(document.querySelector("[role=alert]")?.textContent).toBe(error));
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(fetch.mock.calls[0][1].body.get("csrfmiddlewaretoken")).toBe("first-token");
        expect(document.getElementById(formId)).toBe(form);
        expect(form.elements.namedItem(passwordField).value).toBe("");
        expect(document.getElementById("password-error").textContent).toBe("Check your password");
        expect(document.querySelector('meta[name="csrf-token"]').content).toBe("next-token");

        attemptSubmit(form, passwordField, "second-password");
        await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
        expect(fetch.mock.calls[1][1].body.get("csrfmiddlewaretoken")).toBe("next-token");
        expect(confirm).toHaveBeenCalledTimes(formId === "password-change-form" ? 2 : 0);
        expect(purge).not.toHaveBeenCalled();
        expect(nativeSubmit).not.toHaveBeenCalled();
        expect(navigations).toEqual([]);
    });
});

it("checks pending offline work again if validation prevented the programmatic submit", async () => {
    document.body.innerHTML = renderAuthForm("password-change-form", "new_password1", "page-token");
    vi.spyOn(window.offlineStore, "countUnsyncedEvents").mockResolvedValue(1);
    vi.spyOn(window.offlineStore, "countQueueByStatus").mockResolvedValue({ total: 0 });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    const form = document.getElementById("password-change-form");
    const requestSubmit = vi.spyOn(form, "requestSubmit")
        .mockImplementationOnce(() => {})
        .mockImplementation(() => form.dispatchEvent(new Event("submit", { cancelable: true })));
    stubFetch({ status: 429 });
    await import("../../src/static/js/auth-bootstrap.js");

    attemptSubmit(form, "new_password1", "first-password");
    await vi.waitFor(() => expect(requestSubmit).toHaveBeenCalledTimes(1));
    expect(fetch).not.toHaveBeenCalled();

    attemptSubmit(form, "new_password1", "second-password");
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(nativeSubmit).not.toHaveBeenCalled();
});

describe("login before the server accepts the form", () => {
    it.each([
        ["an empty 429", rateLimitMessage, async () => ({ status: 429 })],
        ["a network failure", retryMessage, async () => { throw new TypeError("network"); }],
        ["a lost response body", retryMessage, async () => ({ status: 200,
            text: async () => { throw new TypeError("body"); } })],
    ])("offers a deliberate retry after %s", async (_failure, message, response) => {
        document.body.innerHTML = renderAuthForm("login-form", "password", "login-token");
        document.querySelector('[name="password"]').value = "first-password";
        vi.stubGlobal("fetch", vi.fn(response));
        await submitLogin();
        await vi.waitFor(() => expect(document.querySelector("[role=alert]")?.textContent).toBe(message));
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(document.querySelector('[name="password"]').value).toBe("");
        expect(nativeSubmit).not.toHaveBeenCalled();
        expect(navigations).toEqual([]);

        attemptSubmit(document.getElementById("login-form"), "password", "second-password");
        await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
        expect(nativeSubmit).not.toHaveBeenCalled();
    });
});
