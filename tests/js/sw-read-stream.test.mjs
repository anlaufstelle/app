// A read deadline must not cut off a response whose headers have arrived.
import { readFileSync } from "node:fs";
import vm from "node:vm";

import { expect, it } from "vitest";

const ORIGIN = "https://example.test";
const source = readFileSync("src/static/js/sw.js", "utf8")
    .replace("const READ_FETCH_TIMEOUT_MS = 8000;", "const READ_FETCH_TIMEOUT_MS = 30;");
const patterns = readFileSync("src/static/js/url-patterns.js", "utf8");

function readResponse(fetchImpl, headers = { Accept: "text/html" }) {
    const handlers = {};
    const context = {
        URL, URLSearchParams, Request, Response, Headers, AbortSignal, AbortController,
        Promise, setTimeout, clearTimeout, console, fetch: fetchImpl,
        caches: { match: async () => undefined, open: async () => ({ keys: async () => [], put: async () => {} }) },
        clients: { matchAll: async () => [], get: async () => null },
        location: { origin: ORIGIN },
        addEventListener: (name, handler) => { handlers[name] = handler; },
    };
    context.self = context;
    context.importScripts = () => vm.runInContext(patterns, sandbox);
    const sandbox = vm.createContext(context);
    vm.runInContext(source, sandbox);
    let response;
    handlers.fetch({
        request: new Request(ORIGIN + "/events/", { headers }),
        respondWith: value => { response = value; },
        waitUntil: () => {},
    });
    return response;
}

it("keeps the complete table when the body takes longer than the header deadline", async () => {
    const original = await readResponse(async (_request, { signal }) => new Response(new ReadableStream({
        start(controller) {
            controller.enqueue(new TextEncoder().encode("<html><body>"));
            const timer = setTimeout(() => {
                signal.removeEventListener("abort", abort);
                controller.enqueue(new TextEncoder().encode("<table><tr><td>Complete</td></tr></table></body></html>"));
                controller.close();
            }, 80);
            function abort() { clearTimeout(timer); controller.error(signal.reason); }
            signal.addEventListener("abort", abort, { once: true });
        },
    }), { headers: { "Content-Type": "text/html" } }));
    expect(await original.text()).toContain("<td>Complete</td>");
});

it("still falls back when no response headers arrive", async () => {
    const response = await readResponse((_request, { signal }) => new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), { once: true });
    }), { "HX-Request": "true" });
    expect(await response.text()).toContain('data-testid="offline-partial-banner"');
});
