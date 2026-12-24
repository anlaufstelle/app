// Saving one handover note must not discard the started text of the other (Refs #3355).
//
// The real vendored htmx answers a stubbed XMLHttpRequest in its own jsdom window (pattern of
// history-cache-after-leave.test.mjs), because the point is what its swap does to the other form.
import { readFileSync } from "node:fs";
import { JSDOM, VirtualConsole } from "jsdom";
import { afterEach, describe, expect, it } from "vitest";

const source = (name) => readFileSync(`src/static/js/${name}.js`, "utf8");
const DRAFT = "Entwurf, noch nicht gespeichert";
const EARLY = "2026-06-22/early";
const LATE = "2026-06-22/late";
const NIGHT = "2026-06-21/night";
const NEXT_NIGHT = "2026-06-22/night";

function block(shift, kind, text, { autofocus = "" } = {}) {
    return `<div data-note-shift="${shift}" data-testid="handover-note-${kind}">
        <form method="post" action="/handover/note/" hx-post="/handover/note/" hx-target="#handover-note" hx-swap="outerHTML">
            <input type="hidden" name="time_filter" value="${shift}">
            <label for="handover-note-text-${kind}">Notiz</label>
            <textarea id="handover-note-text-${kind}" name="note" aria-describedby="handover-note-help-${kind}" ${autofocus}>${text}</textarea>
            <p id="handover-note-help-${kind}">Bearbeitung bis …</p>
            <button type="submit">Notiz speichern</button></form></div>`;
}

function comparison(shift, own) {
    return `<div data-note-shift="${shift}" data-testid="handover-note-comparison" data-unsaved-note>
        <p>Fassung der anderen Person</p>
        <form method="post" action="/handover/note/" hx-post="/handover/note/" hx-target="#handover-note" hx-swap="outerHTML">
            <input type="hidden" name="time_filter" value="${shift}">
            <textarea id="handover-note-text-conflict" name="note">${own}</textarea></form></div>`;
}

const closed = (shift, kind) =>
    `<div data-note-shift="${shift}" data-testid="handover-note-${kind}"><p>Bearbeitung war bis … möglich.</p></div>`;

const region = (...blocks) => `<div id="handover-note">${blocks.join("")}</div>`;

let open = [];
let requests;

async function openPage(content) {
    requests = [];
    const dom = new JSDOM(`<!doctype html><html><body>${content}</body></html>`, {
        url: "https://example.test/handover/",
        runScripts: "outside-only",
        virtualConsole: new VirtualConsole(),
    });
    const w = dom.window;
    open.push(w);
    if (w.document.readyState !== "complete") await new Promise((done) => w.addEventListener("load", done));
    // jsdom needs an explicit XPath result type, which browsers default.
    const evaluate = w.XPathExpression.prototype.evaluate;
    w.XPathExpression.prototype.evaluate = function (node, type = 0, result = null) {
        return evaluate.call(this, node, type, result);
    };
    w.XMLHttpRequest = class {
        constructor() {
            this.upload = { addEventListener() {} };
            requests.push(this);
        }
        open(_method, url) {
            this.responseURL = new URL(url, w.location.href).href;
        }
        addEventListener() {}
        overrideMimeType() {}
        setRequestHeader() {}
        send(body) {
            this.body = new URLSearchParams(String(body));
        }
        getResponseHeader() {
            return null;
        }
        getAllResponseHeaders() {
            return "";
        }
        async answer(html, status = 200) {
            Object.assign(this, { status, response: html, responseText: html });
            this.onload();
            await new Promise((done) => w.setTimeout(done, 40)); // htmx settles after 20 ms
        }
    };
    w.eval(source("htmx.min"));
    w.eval(source("handover-note-drafts"));
    w.document.dispatchEvent(new w.Event("DOMContentLoaded"));
    const part = (kind) => w.document.querySelector(`[data-testid="handover-note-${kind}"]`);
    return {
        w,
        part,
        field: (kind) => part(kind).querySelector("textarea"),
        save(kind) {
            const form = part(kind).querySelector("form");
            form.dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
            return requests.at(-1);
        },
    };
}

afterEach(() => {
    open.forEach((w) => w.close());
    open = [];
});

const KINDS = [
    ["current", "previous"],
    ["previous", "current"],
];

describe("started text in the other handover note", () => {
    it.each(KINDS)("stays when the %s note is saved, and never leaves the page", async (saved, other) => {
        const page = await openPage(region(block(EARLY, "previous", "Alt P"), block(LATE, "current", "Alt C")));
        page.field(other).value = DRAFT;
        page.field(saved).value = "Gespeichert";

        const request = page.save(saved);
        const texts = { previous: "Alt P", current: "Alt C", [saved]: "Gespeichert" };
        await request.answer(region(block(EARLY, "previous", texts.previous), block(LATE, "current", texts.current)));

        expect(page.field(other).value).toBe(DRAFT);
        expect(page.field(saved).defaultValue).toBe("Gespeichert");
        const order = [...page.w.document.querySelectorAll("#handover-note > div")].map((part) => part.dataset.testid);
        expect(order).toEqual(["handover-note-previous", "handover-note-current"]);
        expect(request.body.getAll("note")).toEqual(["Gespeichert"]);
        expect(JSON.stringify([{ ...page.w.localStorage }, { ...page.w.sessionStorage }])).not.toContain("Entwurf");
        expect(requests).toHaveLength(1);
    });

    it("can be saved afterwards, once per click", async () => {
        const page = await openPage(region(block(EARLY, "previous", ""), block(LATE, "current", "")));
        page.field("previous").value = DRAFT;
        const answer = region(block(EARLY, "previous", ""), block(LATE, "current", "Neu"));
        await page.save("current").answer(answer);

        const request = page.save("previous");
        expect(requests).toHaveLength(2);
        expect(request.body.getAll("note")).toEqual([DRAFT]);
        await request.answer(region(block(EARLY, "previous", DRAFT), block(LATE, "current", "Neu")));

        expect(page.field("previous").defaultValue).toBe(DRAFT);
        expect(page.w.document.querySelectorAll("#handover-note form")).toHaveLength(2);
    });

    it("follows its shift, whose block shows the state of the server", async () => {
        const page = await openPage(region(block(NIGHT, "previous", ""), block(EARLY, "current", "")));
        page.field("current").value = DRAFT;

        await page
            .save("previous")
            .answer(region(block(EARLY, "previous", "Von anderen geändert"), block(LATE, "current", "")));

        expect(page.field("previous").value).toBe(DRAFT);
        expect(page.field("previous").defaultValue).toBe("Von anderen geändert");
        expect(page.field("current").value).toBe("");
    });

    it.each([
        ["is no longer shown", [block(LATE, "previous", "Neu"), block(NEXT_NIGHT, "current", "")]],
        ["can no longer be edited", [closed(EARLY, "previous"), block(LATE, "current", "Neu")]],
    ])("stays in its own block when its shift %s", async (_name, answer) => {
        const page = await openPage(region(block(EARLY, "previous", ""), block(LATE, "current", "")));
        page.field("previous").value = DRAFT;

        await page.save("current").answer(region(...answer));

        const { document } = page.w;
        const kept = document.querySelector(`[data-note-shift="${EARLY}"] textarea`);
        expect(kept.value).toBe(DRAFT);
        expect(kept.labels).toHaveLength(1);
        expect(document.getElementById(kept.getAttribute("aria-describedby")).closest("form")).toBe(kept.form);
        expect(document.querySelectorAll("[data-note-shift]")).toHaveLength(3);
        const ids = [...document.querySelectorAll("[id]")].map((element) => element.id);
        expect(new Set(ids).size).toBe(ids.length);
    });

    it("stays as an open comparison instead of the block of its shift, and can still be sent", async () => {
        const page = await openPage(region(block(LATE, "current", ""), comparison(EARLY, "Eigene Fassung")));

        await page.save("current").answer(region(block(EARLY, "previous", "Fremd"), block(LATE, "current", "Neu")));

        expect(page.field("comparison").value).toBe("Eigene Fassung");
        expect(page.part("previous")).toBeNull();
        expect(page.field("current").value).toBe("Neu");
        const request = page.save("comparison");
        expect(requests).toHaveLength(2);
        expect(request.body.getAll("note")).toEqual(["Eigene Fassung"]);
    });

    it("keeps the focus while somebody types there and the answer arrives", async () => {
        const page = await openPage(region(block(EARLY, "previous", ""), block(LATE, "current", "")));
        const request = page.save("current");
        const field = page.field("previous");
        field.focus();
        field.value = DRAFT;
        field.setSelectionRange(3, 7);

        await request.answer(
            region(block(EARLY, "previous", ""), block(LATE, "current", "Neu", { autofocus: "autofocus" })),
        );

        const focused = page.w.document.activeElement;
        expect(focused).toBe(page.field("previous"));
        expect([focused.selectionStart, focused.selectionEnd]).toEqual([3, 7]);
    });
});

describe("without started text", () => {
    it("shows the current state of the other note", async () => {
        const page = await openPage(region(block(EARLY, "previous", "Alt"), block(LATE, "current", "")));

        await page.save("current").answer(region(block(EARLY, "previous", "Von anderen geändert"), block(LATE, "current", "Neu")));

        expect(page.field("previous").value).toBe("Von anderen geändert");
    });

    it("leaves the focus to the answer", async () => {
        const page = await openPage(region(block(EARLY, "previous", ""), block(LATE, "current", "")));

        await page.save("current").answer(
            region(block(EARLY, "previous", ""), block(LATE, "current", "Neu", { autofocus: "autofocus" })),
        );

        expect(page.w.document.activeElement).toBe(page.field("current"));
    });

    it("leaves both notes alone when saving fails, and the next answer counts", async () => {
        const page = await openPage(region(block(EARLY, "previous", ""), block(LATE, "current", "")));
        page.field("previous").value = DRAFT;

        await page.save("current").answer("Fehler", 500);
        expect(page.field("previous").value).toBe(DRAFT);

        await page.save("current").answer(region(block(EARLY, "previous", ""), block(LATE, "current", "Neu")));
        expect([page.field("previous").value, page.field("current").value]).toEqual([DRAFT, "Neu"]);
    });
});
