// Input on the timeline and handover pages that is not stored, during background refreshes (Refs #3355).
import { readFileSync } from "node:fs";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const OWN_TEXT = "Bitte den Schlüssel aus dem Tresor nehmen.";
const STORED_TEXT = "Der Schlüssel liegt im Büro.";
let navigate;
let watcher;

beforeAll(async () => {
    window.__ZEITSTROM_WATCH_TEST__ = true;
    await import("../../src/static/js/zeitstrom-filter-state.js");
    await import("../../src/static/js/zeitstrom-live-watch.js");
});

function answer(body, etag) {
    const isJson = typeof body !== "string";
    const headers = { "content-type": isJson ? "application/json" : "text/html", etag };
    return {
        status: 200,
        ok: true,
        redirected: false,
        url: "",
        headers: { get: (name) => headers[name.toLowerCase()] || null },
        json: async () => body,
        text: async () => body,
    };
}

function renderPage(content) {
    document.body.innerHTML = `
        <main id="zeitstrom-live-watch" data-page-scope="scope" data-tally-topology="&quot;topology-0&quot;"
              data-watch-url="/watch/" data-feed-url="/feed/" data-tally-counts-url="/tally-counts/"
              data-kpi-url="/kpi/" data-bans-url="/bans/" data-handover-note-url="/handover/note/">
            <form id="zeitstrom-filter-state">
                <input name="date" value="2026-08-16">
                <input name="time_filter" value="early">
                <input name="type" value="">
                <input name="doc_type" value="">
                <input name="view" value="">
            </form>
            ${content}
        </main>`;
}

function expired() {
    return { ...answer({ login_url: "/login/" }, ""), status: 401, ok: false };
}

function watch(fetch) {
    watcher = window.createZeitstromLiveWatch(document.getElementById("zeitstrom-live-watch"), {
        fetch,
        navigate,
        random: () => 0.5,
    });
}

// Every round reports the same region as changed once more, with a new validator.
function watchWith(component, html) {
    let round = 0;
    watch(async (url) => {
        if (new URL(url, "https://example.test").pathname === "/watch/") {
            round += 1;
            const validator = `"${component}-${round}"`;
            return answer({ components: [component], validators: { [component]: validator } }, `"page-${round}"`);
        }
        return answer(html, `"${component}-${round}"`);
    });
    return () => watcher.checkNow();
}

beforeEach(() => {
    vi.useFakeTimers();
    Object.defineProperty(document, "readyState", { configurable: true, value: "complete" });
    Object.defineProperty(document, "visibilityState", { configurable: true, value: "visible" });
    delete window.htmx;
    navigate = vi.fn();
});

afterEach(() => {
    watcher.stop();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    delete window.unsavedInput;
    document.body.innerHTML = "";
});

describe("text of a handover note that the server sent back", () => {
    // The text arrives as the default value of the field, so nothing looks edited; the server marks the region.
    const comparison = `<div id="handover-note"><div data-testid="handover-note-comparison" data-unsaved-note>
        <div data-testid="handover-note-conflict"><p data-testid="handover-note-conflict-stored">${STORED_TEXT}</p></div>
        <form><input type="hidden" name="base_revision" value="revision-1">
            <textarea name="note">${OWN_TEXT}</textarea>
            <button type="submit" data-testid="handover-note-conflict-overwrite">Ersetzen</button>
            <button type="submit" name="discard" value="1" data-testid="handover-note-conflict-discard">Verwerfen</button>
        </form></div></div>`;
    const plain = `<div id="handover-note"><form><textarea name="note">${STORED_TEXT}</textarea></form></div>`;

    it("stays through two refreshes although the field has lost the focus", async () => {
        renderPage(comparison);
        const refresh = watchWith("handover_note", plain);

        await refresh();
        await refresh();

        expect(document.querySelector("#handover-note textarea").value).toBe(OWN_TEXT);
        expect(document.querySelector('[data-testid="handover-note-conflict-stored"]')).not.toBeNull();
        expect(document.querySelector('[data-testid="handover-note-conflict-discard"]')).not.toBeNull();
    });

    it("no longer holds back the refresh once it was discarded", async () => {
        renderPage(comparison);
        const refresh = watchWith("handover_note", plain.replace(STORED_TEXT, "Neuer Stand"));
        await refresh();
        // The answer to the discard button replaces the whole region.
        document.getElementById("handover-note").outerHTML = plain;

        await refresh();

        expect(document.querySelector("#handover-note textarea").value).toBe("Neuer Stand");
    });
});

describe("open number form of the tally when its shift changes", () => {
    const panel = `<section id="tally-panel">
        <div id="tally-number-form-slot"><dialog open data-tally-number-sheet data-document-type="type-1">
            <form data-offline-tally-form><input type="number" name="ausgabe" value=""></form></dialog></div>
        <div id="tally-undo-slot"></div></section>`;

    it("stays through two updates and lets the page reload once it is closed", async () => {
        renderPage(panel);
        document.querySelector('[name="ausgabe"]').value = "17";
        const refresh = watchWith("tally_topology", "");

        await refresh();
        await refresh();

        expect(document.querySelector('[name="ausgabe"]')?.value).toBe("17");
        expect(navigate).not.toHaveBeenCalled();

        document.querySelector("[data-tally-number-sheet]").remove();
        await refresh();

        expect(navigate).toHaveBeenCalledOnce();
    });

    it("does not reload a second time after the page has left", async () => {
        renderPage(panel);
        const refresh = watchWith("tally_topology", "");
        await refresh();
        document.querySelector("[data-tally-number-sheet]").remove();

        await refresh();
        await refresh();
        await vi.advanceTimersByTimeAsync(60_000);

        expect(navigate).toHaveBeenCalledOnce();
    });

    it("lets the list and the counters go on while the reload waits", async () => {
        renderPage(`${panel}<span id="tally-count-type-1" data-confirmed-count="2">2</span><div id="feed-list">alt</div>`);
        document.querySelector('[name="ausgabe"]').value = "17";
        let round = 0;
        watch(async (url) => {
            const path = new URL(url, "https://example.test").pathname;
            if (path === "/watch/") {
                round += 1;
                const components = ["feed", "tally_counts", "tally_topology"];
                const validators = Object.fromEntries(components.map((name) => [name, `"${name}-${round}"`]));
                return answer({ components, validators }, `"page-${round}"`);
            }
            if (path === "/feed/") return answer(`<p>Stand ${round}</p>`, `"feed-${round}"`);
            const count = `<span id="tally-count-type-1" data-confirmed-count="${round + 2}">${round + 2}</span>`;
            return answer(count, `"tally_counts-${round}"`);
        });

        for (const [feed, count] of [["Stand 1", "3"], ["Stand 2", "4"]]) {
            await watcher.checkNow();
            expect(document.getElementById("feed-list").textContent).toBe(feed);
            expect(document.getElementById("tally-count-type-1").textContent).toBe(count);
        }
        expect(document.querySelector('[name="ausgabe"]').value).toBe("17");
        expect(navigate).not.toHaveBeenCalled();
    });

    it.each([
        ["the check", "/watch/"],
        ["a follow-up", "/tally-counts/"],
    ])("clears the page at once when %s meets an expired session", async (_name, expiredPath) => {
        renderPage(panel);
        document.querySelector('[name="ausgabe"]').value = "17";
        watch(async (url) => {
            if (new URL(url, "https://example.test").pathname === expiredPath) return expired();
            const components = ["tally_counts", "tally_topology"];
            const validators = Object.fromEntries(components.map((name) => [name, `"${name}-1"`]));
            return answer({ components, validators }, '"page-1"');
        });

        await watcher.checkNow();

        expect(document.getElementById("zeitstrom-live-watch").innerHTML).toBe("");
        expect(navigate.mock.calls).toEqual([["/login/"]]);
        expect(watcher.isStopped()).toBe(true);
    });
});

describe("text in the search field when the shifts change", () => {
    const list = '<div id="feed-list">Einträge der Frühschicht</div>';
    const search = () => document.querySelector('[name="q"]');

    function renderPageWithSearch(text) {
        renderPage(list);
        document.body.insertAdjacentHTML(
            "afterbegin",
            '<div id="application-header-search"><form><input type="text" name="q" value=""></form></div>',
        );
        search().value = text;
    }

    // What htmx does when somebody chooses another shift; the answer follows with the returned function.
    function chooseShift(value) {
        const select = document.createElement("select");
        select.className = "time-filter-tab";
        select.dataset.zeitstromTimeFilter = value;
        document.getElementById("zeitstrom-live-watch").append(select);
        const parameters = Object.fromEntries(new FormData(document.getElementById("zeitstrom-filter-state")));
        const requestConfig = { elt: select, headers: {}, parameters };
        select.dispatchEvent(new CustomEvent("htmx:configRequest", { bubbles: true, detail: requestConfig }));
        return async (status) => {
            const xhr = { status, getResponseHeader: () => null };
            const detail = { requestConfig, successful: false, xhr };
            select.dispatchEvent(new CustomEvent("htmx:afterRequest", { bubbles: true, detail }));
            await vi.advanceTimersByTimeAsync(0);
        };
    }

    // The early shift is unchanged for the check until another shift is chosen.
    async function openPage() {
        watch(async (url) => {
            const { pathname, searchParams } = new URL(url, "https://example.test");
            if (pathname === "/feed/") return answer(`Einträge: ${searchParams.get("time_filter")}`, '"feed"');
            const late = searchParams.get("time_filter") === "late";
            const validators = late ? { feed: '"feed"', tally_topology: '"topology-late"' } : {};
            return answer({ components: Object.keys(validators), validators }, '"page"');
        });
        watcher.start();
        await vi.advanceTimersByTimeAsync(0);
    }

    it("stays through two updates and lets the page reload once it is empty", async () => {
        renderPageWithSearch("Birke");
        const refresh = watchWith("tally_topology", "");

        await refresh();
        await refresh();

        expect(search().value).toBe("Birke");
        expect(navigate).not.toHaveBeenCalled();
        expect(document.getElementById("feed-list")).not.toBeNull();

        search().value = "";
        await refresh();
        await refresh();

        expect(navigate).toHaveBeenCalledOnce();
    });

    it("does not count blanks as text", async () => {
        renderPageWithSearch("  ");
        const refresh = watchWith("tally_topology", "");

        await refresh();

        expect(navigate).toHaveBeenCalledOnce();
    });

    it("stays when a shift is chosen, and the list follows the choice", async () => {
        renderPageWithSearch("Birke");
        await openPage();

        await chooseShift("late")(409);

        expect(search().value).toBe("Birke");
        expect(document.getElementById("feed-list").textContent).toBe("Einträge: late");
        expect(navigate).not.toHaveBeenCalled();

        search().value = "";
        await watcher.checkNow();

        expect(navigate).toHaveBeenCalledOnce();
        expect(new URL(navigate.mock.calls[0][0]).searchParams.get("time_filter")).toBe("late");
    });

    it("opens the chosen shift with its new times when nothing was typed", async () => {
        renderPageWithSearch("");
        await openPage();

        await chooseShift("late")(409);

        expect(navigate).toHaveBeenCalledOnce();
        expect(new URL(navigate.mock.calls[0][0]).searchParams.get("time_filter")).toBe("late");
    });

    it("does not hold the page back when the session has expired", async () => {
        renderPageWithSearch("Birke");
        watch(async () => expired());

        await watcher.checkNow();

        expect(document.getElementById("zeitstrom-live-watch").innerHTML).toBe("");
        expect(navigate.mock.calls).toEqual([["/login/"]]);
    });

    it("does not hold the page back when choosing a shift meets an expired session", async () => {
        renderPageWithSearch("Birke");
        await openPage();

        await chooseShift("late")(401);

        expect(document.getElementById("zeitstrom-live-watch").innerHTML).toBe("");
        expect(navigate.mock.calls).toEqual([["/login/"]]);
    });
});

// The markup of core/zeitstrom/partials/reload_notice.html without its translations.
const RELOAD_NOTICE = `<template id="timeline-reload-notice"><div data-testid="timeline-reload-notice">
    <p>Diese Seite ist nicht mehr aktuell.</p><button type="button" data-timeline-reload>Neu laden</button></div></template>`;

describe("notice while the reload waits", () => {
    const search = (text) =>
        `<div id="application-header-search"><form><input type="text" name="q" value="${text}"></form></div>`;
    const numbers = '<dialog open data-tally-number-sheet><form><input name="ausgabe"></form></dialog>';
    const note = `<div id="handover-note"><form><textarea name="note">${STORED_TEXT}</textarea></form></div>`;
    const region = () => document.querySelector('#zeitstrom-head + [role="status"]');
    const notice = () => document.querySelector('[data-testid="timeline-reload-notice"]');
    let changed;

    // The server reports the shifts as changed as long as ``changed`` is set.
    function openPage(content) {
        renderPage(`<div id="zeitstrom-head"><h1>Zeitstrom</h1></div>${content}`);
        document.body.insertAdjacentHTML("beforeend", RELOAD_NOTICE);
        changed = true;
        watch(async () => {
            const validators = changed ? { tally_topology: '"topology-1"' } : {};
            return answer({ components: Object.keys(validators), validators }, '"page"');
        });
    }

    it.each([
        ["text in the search field", search("Birke")],
        ["an open number form", numbers],
        ["a cursor in the handover note", note, () => document.querySelector("textarea").focus()],
        ["a started handover note", note, () => { document.querySelector("textarea").value = OWN_TEXT; }],
        ["a refused handover note", note.replace("<form>", "<form data-unsaved-note>")],
    ])("appears for %s and is announced once", async (_name, content, start = () => {}) => {
        openPage(content);
        start();
        expect(region().childNodes).toHaveLength(0);

        await watcher.checkNow();

        expect(region().textContent).toContain("nicht mehr aktuell");
        const changes = new MutationObserver(() => {});
        changes.observe(region(), { childList: true, subtree: true, characterData: true, attributes: true });
        await watcher.checkNow();
        await watcher.checkNow();
        expect(changes.takeRecords()).toEqual([]);
        expect(navigate).not.toHaveBeenCalled();
    });

    it("does not appear when the page can reload at once", async () => {
        openPage(search("") + note);

        await watcher.checkNow();

        expect(notice()).toBeNull();
        expect(navigate).toHaveBeenCalledOnce();
    });

    it("disappears when nothing waits any more, and can come back", async () => {
        openPage(search("Birke"));
        await watcher.checkNow();

        changed = false;
        await watcher.checkNow();
        expect(notice()).toBeNull();
        expect(region()).not.toBeNull();

        changed = true;
        await watcher.checkNow();
        expect(notice()).not.toBeNull();
    });

    it("stays through a check that fails", async () => {
        let fails = false;
        openPage(search("Birke"));
        watcher.stop();
        watch(async () => {
            if (fails) throw new TypeError("network");
            return answer({ components: ["tally_topology"], validators: { tally_topology: '"topology-1"' } }, '"page"');
        });
        await watcher.checkNow();

        fails = true;
        await watcher.checkNow();

        expect(notice()).not.toBeNull();
    });

    it("reloads the chosen shift on demand although text is in the search field", async () => {
        openPage(search("Birke"));
        await watcher.checkNow();

        document.querySelector("[data-timeline-reload]").click();

        expect(navigate).toHaveBeenCalledOnce();
        const url = new URL(navigate.mock.calls[0][0]);
        expect([url.pathname, url.searchParams.get("time_filter")]).toEqual([window.location.pathname, "early"]);
    });

    it("reloads only after a yes when something is not stored", async () => {
        openPage(numbers);
        await watcher.checkNow();
        window.unsavedInput = { confirmLeaving: vi.fn(() => false) };

        document.querySelector("[data-timeline-reload]").click();
        expect(navigate).not.toHaveBeenCalled();
        expect(document.querySelector('[name="ausgabe"]')).not.toBeNull();

        window.unsavedInput.confirmLeaving.mockReturnValue(true);
        document.querySelector("[data-timeline-reload]").click();
        expect(navigate).toHaveBeenCalledOnce();
    });
});

describe("list while a chosen shift is loaded with text in the search field", () => {
    class ShiftRequest extends EventTarget {
        static sent = [];

        constructor() {
            super();
            this.upload = new EventTarget();
            ShiftRequest.sent.push(this);
        }

        open() {}
        overrideMimeType() {}
        setRequestHeader() {}
        abort() {}
        send() {}
        getResponseHeader() {
            return null;
        }
        getAllResponseHeaders() {
            return "";
        }
    }

    // htmx itself decides with the rules of base.html what a 409 without content does to the list.
    async function chooseShift(load) {
        renderPage(`<div id="zeitstrom-head"></div>
            <select class="time-filter-tab" hx-get="/feed/" hx-trigger="change" hx-include="#zeitstrom-filter-state"
                hx-target="#feed-list" hx-swap="innerHTML"
                data-zeitstrom-time-filter="late"><option>late</option></select>
            <div id="feed-list"><p>Einträge der Frühschicht</p></div>`);
        document.body.insertAdjacentHTML(
            "afterbegin",
            `<div id="application-header-search"><input name="q" value="Birke"></div>${RELOAD_NOTICE}`,
        );
        const evaluate = XPathExpression.prototype.evaluate;
        vi.spyOn(XPathExpression.prototype, "evaluate").mockImplementation(function (node, type = 0, result = null) {
            return evaluate.call(this, node, type, result);
        });
        ShiftRequest.sent = [];
        vi.stubGlobal("XMLHttpRequest", ShiftRequest);
        const { default: htmx } = await import("htmx.org");
        const base = readFileSync("src/templates/base.html", "utf8");
        htmx.config.responseHandling = JSON.parse(/name="htmx-config" content='([^']+)'/.exec(base)[1]).responseHandling;
        watch(load);
        watcher.start();
        await import("../../src/static/js/htmx-errors.js");
        await vi.advanceTimersByTimeAsync(0);
        htmx.process(document.body);

        document.querySelector("select").dispatchEvent(new Event("change", { bubbles: true }));
        expect(ShiftRequest.sent).toHaveLength(1);
        const [request] = ShiftRequest.sent;
        Object.assign(request, { status: 409, response: "", responseText: "" });
        request.onload();
        await vi.advanceTimersByTimeAsync(0);
    }

    const list = () => document.getElementById("feed-list").textContent;
    const reported = { components: ["feed", "tally_topology"], validators: { feed: '"feed"', tally_topology: '"late"' } };
    const isForLate = (url) => new URL(url, "https://example.test").searchParams.get("time_filter") === "late";

    it("keeps its rows until the new ones are there", async () => {
        let bring;
        await chooseShift(async (url) => {
            if (!isForLate(url)) return answer({ components: [], validators: {} }, '"page"');
            if (url.includes("/watch/")) return answer(reported, '"page"');
            return new Promise((resolve) => { bring = resolve; });
        });

        expect(list()).toBe("Einträge der Frühschicht");

        bring(answer("Einträge der Spätschicht", '"feed"'));
        await vi.advanceTimersByTimeAsync(0);
        expect(list()).toBe("Einträge der Spätschicht");
    });

    it("keeps its rows and says that they are out of date when the check fails", async () => {
        await chooseShift(async (url) => {
            if (!isForLate(url)) return answer({ components: [], validators: {} }, '"page"');
            throw new TypeError("network");
        });

        expect(list()).toBe("Einträge der Frühschicht");
        expect(document.querySelector('[role="status"] [data-testid="timeline-reload-notice"]')).not.toBeNull();
        expect(document.getElementById("htmx-error-toast")).toBeNull();
        expect(navigate).not.toHaveBeenCalled();
    });
});
