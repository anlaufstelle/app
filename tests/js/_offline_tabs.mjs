// Pages of one browser for tests about stored offline copies: every page has
// its own window and its own scripts, all share one IndexedDB and one channel
// between tabs. `mount` creates an Alpine component and connects the window
// events its template subscribes to, so an update reaches it as in the browser.
import { readFileSync } from "node:fs";
import { webcrypto } from "node:crypto";
import { JSDOM } from "jsdom";
import { IDBFactory, IDBKeyRange } from "fake-indexeddb";
import FDBObjectStore from "fake-indexeddb/lib/FDBObjectStore";
import Dexie from "dexie";
import { vi } from "vitest";

const SCRIPTS = [
    "url-patterns", "csrf-utils", "crypto", "date-input-i18n", "offline-form-fields", "offline-db", "offline-bundles",
    "offline-revocations", "offline-store", "offline-client", "offline-queue", "offline-edit", "offline-create", "offline-workitem-list",
    "offline-client-view", "conflict-list", "conflict-resolver", "sync-orchestrator",
].map((name) => [name, readFileSync(`src/static/js/${name}.js`, "utf8")]);

const TEMPLATES = {
    offlineEventCreate: "core/events/offline_create.html",
    offlineWorkItemList: "core/workitems/offline_workitem_list.html",
    offlineWorkItemCreate: "core/workitems/offline_create.html",
    offlineClientView: "core/clients/offline_detail.html",
    conflictList: "core/events/conflict_list.html",
    conflictResolver: "core/events/conflict_review.html",
};

export const HOUR = 3600_000;
export const PERSON = "11111111-1111-4111-8111-111111111111";
export const TASK = "33333333-3333-4333-8333-333333333333";
export const HIDDEN = "41";
export const HIDDEN_NAME = "Former Colleague";
export const VISIBLE = "7";
export const VISIBLE_NAME = "Team";
export const ME = "9";
export const CURRENT_ASSIGNMENT = "Current assignment";
export const BOTH = [{ pk: VISIBLE, name: VISIBLE_NAME }, { pk: HIDDEN, name: HIDDEN_NAME }];
export const ONLY_VISIBLE = [{ pk: VISIBLE, name: VISIBLE_NAME }];

export const PASSPHRASE = "correct horse battery";
export const SALT = "c2FsdHNhbHRzYWx0";

let pages = [];
let channels = [];

export function resetBrowser() {
    Dexie.dependencies.indexedDB = new IDBFactory();
    Dexie.dependencies.IDBKeyRange = IDBKeyRange;
    pages = [];
    channels = [];
}

export async function closeBrowser() {
    await new Promise((resolve) => setTimeout(resolve, 20));
    channels = [];
    for (const dom of pages) { dom.window.offlineStore.db.close(); dom.window.close(); }
    vi.restoreAllMocks();
}

function channelClass() {
    return class {
        constructor(name) { this.name = name; channels.push(this); }
        postMessage(data) {
            for (const other of channels) {
                if (other !== this && other.name === this.name) setTimeout(() => other.onmessage?.({ data: structuredClone(data) }), 0);
            }
        }
        close() { channels = channels.filter((other) => other !== this); }
    };
}

// The sign-in page loads fewer scripts than the other pages; the one that runs the sync is missing.
function scriptsOf(path) {
    if (path !== "/login/") return SCRIPTS;
    const source = readFileSync("src/templates/auth/login.html", "utf8");
    const loaded = new Set([...source.matchAll(/'js\/([\w-]+?)(?:\.min)?\.js'/g)].map((match) => match[1]));
    return SCRIPTS.filter(([name]) => loaded.has(name));
}

export async function openPage(path = "/") {
    const dom = new JSDOM('<body data-offline-key-max-age="43200"></body>', {
        url: "https://example.test" + path, runScripts: "outside-only",
    });
    pages.push(dom);
    const w = dom.window;
    w.components = {};
    w.Alpine = { data: (name, factory) => { w.components[name] = factory; }, addInitSelector() {}, directive() {} };
    // Keep boot work out of the controlled request sequence.
    w.document.addEventListener("DOMContentLoaded", (event) => event.stopImmediatePropagation(), true);
    Object.defineProperty(w.document, "readyState", { value: "loading", configurable: true });
    Object.defineProperty(w, "crypto", { value: webcrypto });
    Object.assign(w, {
        Dexie, TextEncoder, TextDecoder, Headers, structuredClone, IDBKeyRange,
        indexedDB: Dexie.dependencies.indexedDB, BroadcastChannel: channelClass(),
    });
    w.fetch = vi.fn(async (url) => { throw new Error(`unplanned request ${url}`); });
    for (const [, source] of scriptsOf(path)) w.eval(source);
    w.document.dispatchEvent(new w.Event("alpine:init"));
    await w.crypto_session.ready();
    if (!w.crypto_session.hasSessionKey()) await w.crypto_session.deriveSessionKey(PASSPHRASE, SALT);
    return w;
}

export async function mount(w, name, dataset = {}) {
    const component = w.components[name]();
    const root = w.document.createElement("div");
    Object.assign(root.dataset, { wiCurrentAssignment: CURRENT_ASSIGNMENT }, dataset);
    Object.assign(component, { $el: root, $root: root, $nextTick: async (callback) => callback?.() });
    const source = readFileSync(`src/templates/${TEMPLATES[name]}`, "utf8");
    for (const [, event, method] of source.matchAll(/@([a-z-]+)\.window="(\w+)"/g)) {
        w.addEventListener(event, (detail) => component[method](detail));
    }
    await component.init?.();
    if (component.load) await component.load();
    return component;
}

// A device without free storage: every write to the offline database aborts
// its transaction with QuotaExceededError, deletes still pass. The key keeps
// its own database, without which it could not be used at all. Returns the
// function that frees the storage again.
export function fillStorage(w) {
    const database = w.offlineStore.db.name;
    const spies = ["put", "add"].map((method) => {
        const write = FDBObjectStore.prototype[method];
        return vi.spyOn(FDBObjectStore.prototype, method).mockImplementation(function (...args) {
            const request = write.apply(this, args);
            const transaction = this.transaction;
            if (transaction.db.name !== database) return request;
            request.addEventListener("success", () => {
                if (transaction._state !== "finished") transaction._abort("QuotaExceededError");
            });
            return request;
        });
    });
    return () => spies.forEach((spy) => spy.mockRestore());
}

// Let the messages between tabs and the reads they start come to rest.
export async function settle() {
    for (let round = 0; round < 6; round++) await new Promise((resolve) => setTimeout(resolve, 15));
}

export function reply(status, body = null, etag = null, headers = {}) {
    const all = { ...headers, etag };
    return {
        status, ok: status >= 200 && status < 300, redirected: false, url: "",
        headers: { get: (name) => all[name.toLowerCase()] ?? null },
        json: async () => body,
        text: async () => "",
    };
}

function times(at) {
    const generated = typeof at === "string" ? at : new Date(at).toISOString();
    return {
        generated_at: generated,
        expires_at: new Date(Date.parse(generated) + 48 * HOUR).toISOString(),
        ttl: 172800,
    };
}

export function facilityCopy({ at, users, types = [], userPk = ME }) {
    return {
        schema_version: 2,
        features: ["clients", "workitems"],
        navigation: { client_modules: true },
        document_types: types,
        assignable_users: users,
        user_pk: userPk,
        ...times(at),
    };
}

export function serverTask(values = {}) {
    return {
        pk: TASK, title: "Call back", status: "open", priority: "normal", item_type: "task",
        assigned_to_pk: HIDDEN, assigned_to_visible: false, can_edit: true, can_change_status: true,
        updated_at: "2026-12-01T09:00:00+00:00", ...values,
    };
}

export function personCopy(w, { at, users, tasks = [serverTask()], events = [] }) {
    return {
        schema_version: w.offlineStore.BUNDLE_SCHEMA_VERSION,
        client: { pk: PERSON, pseudonym: "Falke", is_active: true, last_contact: null, can_create_workitem: true },
        cases: [], events, workitems: tasks, document_types: [], assignable_users: users, ...times(at),
    };
}
