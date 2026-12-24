// Refs #3368: the sort select of the offline person list reorders the rows on the page.
// The shipped template and the shipped Alpine build run together, so a select that lost its
// binding is found here as well; the order itself has its own tests in
// offline-client-list-order.test.mjs.
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";

import { JSDOM } from "jsdom";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// Starting Django takes more than the 10 s that Vitest allows a hook on a busy machine.
const subprocessTimeout = 40_000;
let html;
let dom;
let win;

beforeAll(() => {
    // Render the shipped template with the context of its view; no database or server is needed.
    const page = execFileSync(".venv/bin/python", ["-c", `
import django
django.setup()
from django.template.loader import render_to_string
from core.views.offline import OfflineClientListShellView as View
print(render_to_string(View.template_name, View.extra_context))
`], {
        encoding: "utf8", timeout: subprocessTimeout,
        env: { ...process.env, PYTHONPATH: "src", DJANGO_SETTINGS_MODULE: "anlaufstelle.settings.test" },
    });
    const parsed = new JSDOM(page);
    html = parsed.window.document.querySelector('[data-testid="offline-client-list"]').outerHTML;
    parsed.window.close();
}, subprocessTimeout + 5_000);

const PEOPLE = [
    { pk: "1", pseudonym: "Birke", ageCluster: "18_26", ageClusterDisplay: "A", lastContact: "2026-10-12T09:00:00Z" },
    { pk: "2", pseudonym: "Ahorn", ageCluster: "27_plus", ageClusterDisplay: "C", lastContact: "2026-10-14T09:00:00Z" },
    { pk: "3", pseudonym: "Eiche", ageCluster: "u18", ageClusterDisplay: "B", lastContact: null },
];

function shownOrder() {
    return [...win.document.querySelectorAll('[data-testid="client-row"]')].map(row => row.dataset.pseudonym);
}

async function choose(value) {
    const select = win.document.getElementById("list-sort");
    select.value = value;
    expect(select.value).toBe(value);
    select.dispatchEvent(new win.Event("change", { bubbles: true }));
    await win.Alpine.nextTick();
}

beforeEach(async () => {
    dom = new JSDOM(html, { runScripts: "outside-only", url: "https://localhost/clients/" });
    win = dom.window;
    win.crypto_session = { hasSessionKey: () => true };
    win.offlineStore = { listOfflineClientsDetailed: vi.fn(async () => structuredClone(PEOPLE)) };
    for (const script of ["offline-form-fields.js", "offline-client-list.js", "alpine-csp.min.js"]) {
        win.eval(readFileSync(`src/static/js/${script}`, "utf8"));
    }
    await vi.waitFor(() => expect(shownOrder()).toHaveLength(PEOPLE.length));
});

afterEach(() => {
    dom.window.close();
});

describe("sort select of the offline person list", () => {
    it("starts with the default order", () => {
        expect(win.document.getElementById("list-sort").value).toBe("");
        expect(shownOrder()).toEqual(["Ahorn", "Birke", "Eiche"]);
    });

    it("reorders the rows with every choice and returns to the default order", async () => {
        const orders = {
            "-own:base:pseudonym": ["Eiche", "Birke", "Ahorn"],
            "own:base:last_contact": ["Birke", "Ahorn", "Eiche"],
            "-own:base:last_contact": ["Ahorn", "Birke", "Eiche"],
            "own:base:pseudonym": ["Ahorn", "Birke", "Eiche"],
        };
        for (const [value, order] of Object.entries(orders)) {
            await choose(value);
            expect(shownOrder(), value).toEqual(order);
            // Kept for the next visit, without loading the page or the store again.
            expect(new URL(win.location.href).searchParams.get("sort")).toBe(value);
        }
        await choose("-own:base:pseudonym");
        await choose("");
        expect(shownOrder()).toEqual(["Ahorn", "Birke", "Eiche"]);
        expect(win.location.search).toBe("");
        expect(win.offlineStore.listOfflineClientsDetailed).toHaveBeenCalledOnce();
    });
});
