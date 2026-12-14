// Refs #1828: Verhaltens-Pin der Offline-Fallback-Kette und der drei
// Flash-Responses des Service Workers VOR der Konsolidierung auf
// SHELL_ROUTES/_serveShell()/_flashResponse() — echter sw.js-Code im
// VM-Kontext (Muster sw-tally.test.mjs). Die Reihenfolge-Semantik der Kette
// (u.a. WORKITEM_NEW vor WORKITEM_LIST, HX-Partial-Banner VOR den Shells)
// wird hier als beobachtbares Verhalten festgenagelt; die E2E-Suiten
// (test_sw_robustness/test_pwa_offline) laufen erst im Integrationsfenster.
import { readFileSync } from "node:fs";
import vm from "node:vm";

import { describe, expect, it, vi } from "vitest";

const SW_SOURCE = readFileSync("src/static/js/sw.js", "utf8");
const URL_PATTERNS_SOURCE = readFileSync("src/static/js/url-patterns.js", "utf8");
const ORIGIN = "https://example.test";
const UUID = "11111111-2222-3333-4444-555555555555";

function workerContext(fetchImpl, cachesImpl, clientsImpl, source = SW_SOURCE) {
    const handlers = {};
    const queued = [];
    class FakeMessageChannel {
        constructor() {
            this.port1 = { onmessage: null };
            this.port2 = { peer: this.port1 };
        }
    }
    const context = {
        URL,
        URLSearchParams,
        Request,
        Response,
        Headers,
        AbortSignal,
        AbortController,
        Promise,
        setTimeout,
        clearTimeout,
        MessageChannel: FakeMessageChannel,
        crypto: { randomUUID: vi.fn(() => "minted-sw-key") },
        fetch: fetchImpl,
        caches: cachesImpl,
        console,
    };
    context.self = context;
    context.location = { origin: ORIGIN };
    context.addEventListener = (type, callback) => {
        handlers[type] = callback;
    };
    context.clients = clientsImpl || {
        get: async () => ({
            postMessage(payload, ports) {
                queued.push(payload);
                queueMicrotask(() => ports[0].peer.onmessage({ data: { type: "QUEUE_ACK" } }));
            },
        }),
        matchAll: async () => [],
        claim: () => {},
    };
    context.importScripts = () => {
        vm.runInContext(URL_PATTERNS_SOURCE, sandbox);
    };
    const sandbox = vm.createContext(context);
    vm.runInContext(source, sandbox);
    return { handlers, queued };
}

function dispatchFetch(handler, request) {
    let responsePromise = null;
    handler({
        request,
        clientId: "client-1",
        respondWith(value) {
            responsePromise = Promise.resolve(value);
        },
    });
    return responsePromise;
}

// Cache-Stub: liefert fuer bekannte String-Keys eine markierte Response.
function cachesWith(entries) {
    return {
        match: vi.fn(async (key) => {
            const name = (typeof key === "string" ? key : key.url).replace("?shell_language=de", "");
            const value = entries[name] || entries[new URL(name, ORIGIN).href];
            return value ? new Response("cached:" + value) : undefined;
        }),
        open: vi.fn(async () => ({
            keys: async () => [],
            put: async () => {},
            delete: async () => true,
            addAll: async () => {},
        })),
        keys: async () => [],
        delete: async () => true,
    };
}

const offlineFetch = () => vi.fn(async () => Promise.reject(new TypeError("offline")));

function navRequest(url, headers) {
    return new Request(url, { headers: { Accept: "text/html", ...headers } });
}

const ALL_SHELLS = {
    "/offline/": "fallback-home",
    "/offline/client-shell/": "client-shell",
    "/offline/conflict-shell/": "conflict-shell",
    "/offline/event-shell/": "event-shell",
    "/offline/workitem-shell/": "workitem-shell",
    "/offline/clients/": "client-list-shell",
    "/offline/workitems/": "workitem-list-shell",
    "/offline/timeline/": "zeitstrom-shell",
};

async function offlineNavigate(url, entries = ALL_SHELLS, headers = {}, fetchImpl = offlineFetch()) {
    const { handlers } = workerContext(fetchImpl, cachesWith(entries));
    // This route contract starts after the authenticated page reports DE.
    let languageTask;
    handlers.message({ data: { type: "SET_SHELL_LANGUAGE", language: "de" }, waitUntil: value => { languageTask = value; } });
    await languageTask;
    const response = await dispatchFetch(handlers.fetch, navRequest(url, headers));
    return { status: response.status, body: await response.text(), response };
}

describe("Offline-Fallback-Kette (Navigationen ohne Netz)", () => {
    it("serves a known local page during an upstream outage and preserves an explicit maintenance response", async () => {
        const url = `${ORIGIN}/clients/?stage=qualified`;
        const outage = await offlineNavigate(url, ALL_SHELLS, {}, async () => new Response("proxy error", { status: 503 }));
        expect(outage.body).toBe("cached:client-list-shell");
        const maintenance = await offlineNavigate(url, ALL_SHELLS, {}, async () =>
            new Response("maintenance", { status: 503, headers: { "Retry-After": "60" } }));
        expect(maintenance.body).toBe("maintenance");
    });

    it("allows the HTTP cache for static assets with a content hash", async () => {
        const path = "/static/js/offline-edit.min.012345abcdef.js";
        const source = SW_SOURCE.replace("/static/js/offline-edit.min.js", path);
        const addAll = vi.fn(async () => {});
        const { handlers } = workerContext(offlineFetch(), { open: async () => ({ addAll }) }, undefined, source);
        let install;
        handlers.install({ waitUntil: job => { install = job; } });
        await install;
        expect(addAll.mock.calls[0][0]).toContain(path);
    });

    it("precaches both localized neutral shell variants without account credentials", async () => {
        const addAll = vi.fn(async () => {});
        const { handlers } = workerContext(offlineFetch(), { open: async () => ({ addAll }) });
        let install;
        handlers.install({ waitUntil: job => { install = job; } });
        await install;
        const files = addAll.mock.calls[0][0];
        const shells = files.filter(file => file instanceof Request && file.url.includes("?shell_language="));
        expect(shells).toHaveLength(Object.keys(ALL_SHELLS).length * 2 + 2);
        expect(shells.every(request => request.credentials === "omit")).toBe(true);
        expect(files.find(file => file.url === `${ORIGIN}/static/js/offline-shell.js`)?.cache).toBe("reload");
    });

    // Refs #2789: with the task module switched off, the authenticated task
    // shells answer 404. One credentialed shell would make addAll reject the
    // whole install, so every shell entry, bare or localized, omits cookies.
    it("precaches every shell entry, including the bare task shells, without account credentials", async () => {
        const addAll = vi.fn(async () => {});
        const { handlers } = workerContext(offlineFetch(), { open: async () => ({ addAll }) });
        let install;
        handlers.install({ waitUntil: job => { install = job; } });
        await install;
        const files = addAll.mock.calls[0][0];
        const shellEntries = files.filter(file =>
            new URL(typeof file === "string" ? file : file.url, ORIGIN).pathname.startsWith("/offline/"));
        const credentialed = shellEntries.filter(file => !(file instanceof Request) || file.credentials !== "omit");
        expect(credentialed).toEqual([]);
        const bare = shellEntries.map(file => file.url).filter(url => !url.includes("?"));
        expect(bare).toEqual(expect.arrayContaining([
            `${ORIGIN}/offline/workitem-shell/`,
            `${ORIGIN}/offline/workitems/`,
            `${ORIGIN}/offline/`,
            `${ORIGIN}/offline/conflicts/`,
        ]));
        // An older HTTP cache entry must not pin the previous offline code in the new worker.
        for (const script of ["offline-workitem-list.js", "offline-edit.min.js"]) {
            const asset = files.find(file => file.url === `${ORIGIN}/static/js/${script}`);
            expect(asset?.cache).toBe("reload");
        }
    });

    it("repairs missing bare task shells without account credentials", async () => {
        const addAll = vi.fn(async () => {});
        const cache = { match: async () => undefined, addAll, put: async () => {} };
        const { handlers } = workerContext(offlineFetch(), {
            open: async () => cache,
            match: async () => undefined,
            keys: async () => [],
            delete: async () => true,
        });
        let task;
        handlers.message({ data: { type: "CHECK_PRECACHE" }, waitUntil: value => { task = value; } });
        await task;
        const requested = addAll.mock.calls.flatMap(call => call[0]);
        const bareTaskShell = requested.find(file => typeof file !== "string" && file.url === `${ORIGIN}/offline/workitems/`);
        expect(bareTaskShell?.credentials).toBe("omit");
        expect(requested).not.toContain("/offline/workitems/");
    });
    it("HX-Partial-GET bekommt das kompakte Banner, NIE eine Voll-Shell", async () => {
        const { status, body } = await offlineNavigate(`${ORIGIN}/clients/`, ALL_SHELLS, {
            "HX-Request": "true",
        });
        expect(status).toBe(200);
        expect(body).toContain('data-testid="offline-partial-banner"');
        expect(body).not.toContain("cached:");
    });

    it("Client-Detail wird IN-PLACE mit dem pk-losen Client-Shell beantwortet", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/clients/${UUID}/`);
        expect(body).toBe("cached:client-shell");
    });

    it("Client-Detail ohne gecachten Shell faellt auf /offline/ zurueck", async () => {
        const entries = { ...ALL_SHELLS };
        delete entries["/offline/client-shell/"];
        const { body } = await offlineNavigate(`${ORIGIN}/clients/${UUID}/`, entries);
        expect(body).toBe("cached:fallback-home");
    });

    it("Konflikt-Review bekommt den Konflikt-Shell", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/offline/conflicts/${UUID}/`);
        expect(body).toBe("cached:conflict-shell");
    });

    it("/events/new/ bekommt den Event-Create-Shell", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/events/new/`);
        expect(body).toBe("cached:event-shell");
    });

    it("/workitems/new/ bekommt den WorkItem-Create-Shell (VOR der Listen-Stufe)", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/workitems/new/`);
        expect(body).toBe("cached:workitem-shell");
    });

    it("/workitems/<pk>/edit/ bekommt dieselbe neutrale Aufgabenmaske", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/workitems/${UUID}/edit/?back=%2Fworkitems%2F`);
        expect(body).toBe("cached:workitem-shell");
    });

    it("/clients/ bekommt den Personenlisten-Shell", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/clients/`);
        expect(body).toBe("cached:client-list-shell");
    });

    it("/workitems/ bekommt den Aufgaben-Listen-Shell", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/workitems/`);
        expect(body).toBe("cached:workitem-list-shell");
    });

    it("serves the chronology at its canonical URL with filters", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/timeline/?date=2026-11-29`);
        expect(body).toBe("cached:zeitstrom-shell");
    });

    it("serves the chronology at the home URL, the installed app's start URL", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/`);
        expect(body).toBe("cached:zeitstrom-shell");
    });

    it("serves the chronology at the home URL with a saved filter link", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/?date=2026-11-29&time_filter=all`);
        expect(body).toBe("cached:zeitstrom-shell");
    });

    it("keeps the former page address and the second home address on the neutral offline page", async () => {
        for (const path of ["/zeitstrom/", "/start/", "/timeline/extra/"]) {
            const { body } = await offlineNavigate(`${ORIGIN}${path}`);
            expect(body).toBe("cached:fallback-home");
        }
    });

    it("sonstige URLs: erst der URL-genaue Cache-Treffer …", async () => {
        const entries = { ...ALL_SHELLS, [`${ORIGIN}/offline/conflicts/`]: "conflict-list" };
        const { body } = await offlineNavigate(`${ORIGIN}/offline/conflicts/`, entries);
        expect(body).toBe("cached:conflict-list");
    });

    it("… sonst die /offline/-Home", async () => {
        const { body } = await offlineNavigate(`${ORIGIN}/statistics/`);
        expect(body).toBe("cached:fallback-home");
    });
});

describe("Flash-Responses des Schreibpfads", () => {
    it("Multipart-Upload offline -> roter 503-Flash (kein Queueing)", async () => {
        const { handlers, queued } = workerContext(offlineFetch(), cachesWith(ALL_SHELLS));
        const response = await dispatchFetch(
            handlers.fetch,
            new Request(`${ORIGIN}/events/new/`, {
                method: "POST",
                headers: { "Content-Type": "multipart/form-data; boundary=x" },
                body: "--x--",
            })
        );
        expect(response.status).toBe(503);
        expect(response.statusText).toBe("Offline-Upload not supported");
        expect(response.headers.get("HX-Retarget")).toBe("#flash-messages");
        expect(response.headers.get("HX-Reswap")).toBe("outerHTML");
        const body = await response.text();
        expect(body).toContain('id="flash-messages"');
        expect(body).toContain("bg-red-50");
        expect(body).toContain("text-red-800");
        expect(body).toContain("Datei-Uploads erfordern eine Internetverbindung");
        expect(queued).toHaveLength(0);
    });

    it("gequeuter Write -> gelber 200-Flash mit X-Offline-Queued", async () => {
        const { handlers, queued } = workerContext(offlineFetch(), cachesWith(ALL_SHELLS));
        const response = await dispatchFetch(
            handlers.fetch,
            new Request(`${ORIGIN}/events/new/`, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: "titel=x",
            })
        );
        expect(response.status).toBe(200);
        expect(response.headers.get("X-Offline-Queued")).toBe("1");
        expect(response.headers.get("HX-Retarget")).toBe("#flash-messages");
        expect(response.headers.get("HX-Reswap")).toBe("outerHTML");
        const body = await response.text();
        expect(body).toContain("bg-yellow-50");
        expect(body).toContain("text-yellow-800");
        expect(body).toContain("lokal verschlüsselt");
        expect(queued).toHaveLength(1);
    });

    it("gescheiterte Persistenz -> roter 503-Flash mit Grund", async () => {
        const clients = {
            get: async () => ({
                postMessage(payload, ports) {
                    queueMicrotask(() =>
                        ports[0].peer.onmessage({ data: { type: "QUEUE_NACK", reason: "NoSessionKey" } })
                    );
                },
            }),
            matchAll: async () => [],
            claim: () => {},
        };
        const { handlers } = workerContext(offlineFetch(), cachesWith(ALL_SHELLS), clients);
        const response = await dispatchFetch(
            handlers.fetch,
            new Request(`${ORIGIN}/events/new/`, {
                method: "POST",
                headers: { "Content-Type": "application/x-www-form-urlencoded" },
                body: "titel=x",
            })
        );
        expect(response.status).toBe(503);
        expect(response.statusText).toBe("Offline-Queue persistence failed");
        const body = await response.text();
        expect(body).toContain("bg-red-50");
        expect(body).toContain("text-red-800");
        expect(body).toContain("NoSessionKey");
        expect(response.headers.get("X-Offline-Queued")).toBe(null);
    });
});
