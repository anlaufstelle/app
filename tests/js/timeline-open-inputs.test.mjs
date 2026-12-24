// Input on the timeline and handover pages that is not stored, during background refreshes (Refs #3355).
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
