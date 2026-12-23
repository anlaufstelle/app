// Refs #3356: the script cannot read where a redirect leads. A password change
// sent with an ended session, or before the second factor, is redirected as
// well, and the script took it for a success: it deleted unsent entries, taken
// persons and the offline key, although the password was still the old one.
// Only the server's own answer to the scripted submit counts as a success.
import Dexie from "dexie";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { DERIVATION_WAIT, allowSlowKeyDerivation } from "./_key_derivation_limits.mjs";
import { importOfflineStoreModules } from "./_offline_store_modules.mjs";

allowSlowKeyDerivation();

const OLD_PASSWORD = "old test password";
const SALT = "c2FsdHNhbHRzYWx0";
const PERSON = "11111111-1111-4111-8111-111111111111";
const UNSENT = "33333333-3333-4333-8333-333333333333";
const PATH = "/password-change/";

// What the browser hands over for any redirect, wherever it leads.
const redirected = { status: 0, type: "opaqueredirect", ok: false };
const changed = { status: 204, type: "basic", ok: true };

let store;
let navigations;
let nativeSubmit;
let confirmed;

beforeAll(async () => {
    window.Dexie = globalThis.Dexie = Dexie;
    await import("../../src/static/js/url-patterns.js");
    await import("../../src/static/js/crypto.js");
    await window.crypto_session.ready();
    await importOfflineStoreModules();
    await import("../../src/static/js/offline-queue.js");
    store = window.offlineStore;
});

beforeEach(async () => {
    vi.resetModules();
    await window.crypto_session.deriveSessionKey(OLD_PASSWORD, SALT);
    await store.purgeAll();
    await store.saveClientBundle({
        client: { pk: PERSON, pseudonym: "Falke", is_active: true, last_contact: null },
        cases: [], events: [], workitems: [], document_types: [], assignable_users: [],
        generated_at: new Date().toISOString(),
        expires_at: new Date(Date.now() + 3600_000).toISOString(),
        ttl: 3600,
        schema_version: store.BUNDLE_SCHEMA_VERSION,
    }, '"etag"');
    await store.saveOfflineEdit({ pk: UNSENT, clientPk: PERSON, localStatus: "new", data: { note: "unsent" } });
    await window.offlineQueue.enqueueRequest("/workitems/new/", "POST", "title=unsent", {
        "Content-Type": "application/x-www-form-urlencoded",
    });

    document.body.innerHTML = `<meta name="csrf-token" content="page-token">
        <div data-auth-errors data-retry-message="retry" data-rate-limit-message="wait"></div>
        <form id="password-change-form" method="post" action="${PATH}" data-unsynced-confirm-text="{count} pending">
            <input name="old_password" type="password" value="${OLD_PASSWORD}">
            <input name="new_password1" type="password" value="new test password">
        </form>`;
    delete document.body.dataset.userId;
    const form = document.getElementById("password-change-form");
    form.requestSubmit = () => form.dispatchEvent(new Event("submit", { cancelable: true }));
    confirmed = vi.spyOn(window, "confirm").mockReturnValue(true);
    nativeSubmit = vi.spyOn(HTMLFormElement.prototype, "submit").mockImplementation(() => {});
    vi.spyOn(store, "revalidateCachedFacility").mockResolvedValue({ ok: true });
    navigations = [];
    vi.stubGlobal("location", {
        search: "",
        pathname: PATH,
        set href(value) { navigations.push(value); },
        get href() { return `http://localhost${PATH}`; },
    });
});

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

function answer(passwordChange) {
    vi.stubGlobal("fetch", vi.fn(async (url, options = {}) => {
        if (options.method !== "POST") return { ok: true, text: async () => '<meta name="csrf-token" content="fresh">' };
        if (String(url).includes("/auth/offline-key-salt/")) {
            return { ok: true, json: async () => ({ salt: SALT, home_url: "/system/", offline_key_max_age: 3600 }) };
        }
        return passwordChange;
    }));
}

const posts = () => fetch.mock.calls.filter(([, options]) => options && options.method === "POST");

async function submitTheForm() {
    await import("../../src/static/js/auth-bootstrap.js");
    document.getElementById("password-change-form").dispatchEvent(new Event("submit", { cancelable: true }));
    await vi.waitFor(() => expect(navigations).toHaveLength(1), DERIVATION_WAIT);
}

async function stored() {
    return {
        person: Boolean(await store.db.clients.get(PERSON)),
        events: await store.countUnsyncedEvents(),
        queue: (await store.countQueueByStatus()).total,
    };
}

describe("a password change that the server redirected", () => {
    it("keeps unsent entries, taken persons and the key, and opens the page again", async () => {
        answer(redirected);

        await submitTheForm();

        // Confirmed for the password change, which did not take place.
        expect(confirmed).toHaveBeenCalledExactlyOnceWith("2 pending");
        expect(await stored()).toEqual({ person: true, events: 1, queue: 1 });
        expect(window.crypto_session.hasSessionKey()).toBe(true);
        // The server decides there again: sign-in, second factor or the form.
        expect(navigations).toEqual([PATH]);
        expect(posts()).toHaveLength(1);
        expect(nativeSubmit).not.toHaveBeenCalled();
    });

    it("leaves the entries readable after signing in again with the old password", async () => {
        answer(redirected);
        await submitTheForm();

        await window.crypto_session.clearSessionKey();
        await window.crypto_session.deriveSessionKey(OLD_PASSWORD, SALT);

        expect((await store.getOfflineEvent(UNSENT)).data).toEqual({ note: "unsent" });
        expect((await store.getOfflineClient(PERSON)).client.pseudonym).toBe("Falke");
    });

    it("keeps the entries also if they could not be counted, so nobody was asked", async () => {
        vi.spyOn(store, "countUnsyncedEvents").mockRejectedValueOnce(new Error("no count"));
        answer(redirected);

        await submitTheForm();

        expect(confirmed).not.toHaveBeenCalled();
        expect(await stored()).toEqual({ person: true, events: 1, queue: 1 });
    });
});

describe("a password change that the server carried out", () => {
    it("deletes what the old key encrypted, derives the new key and goes on", async () => {
        answer(changed);

        await submitTheForm();

        expect(await stored()).toEqual({ person: false, events: 0, queue: 0 });
        expect(window.crypto_session.hasSessionKey()).toBe(true);
        expect(navigations).toEqual(["/system/"]);
        expect(posts().map(([url]) => new URL(url, "http://localhost").pathname)).toEqual([PATH, "/auth/offline-key-salt/"]);
        expect(nativeSubmit).not.toHaveBeenCalled();
    });

    it("asks the server for an answer the script can read", async () => {
        answer(changed);

        await submitTheForm();

        expect(posts()[0][1].headers).toEqual({ "X-Scripted-Submit": "1" });
    });
});
