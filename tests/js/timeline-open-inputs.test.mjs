// Text of the handover note that is not stored during background refreshes (Refs #3355).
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

// Every round reports the same region as changed once more, with a new validator.
function watchWith(component, html) {
    let round = 0;
    const fetch = vi.fn(async (url) => {
        if (new URL(url, "https://example.test").pathname === "/watch/") {
            round += 1;
            const validator = `"${component}-${round}"`;
            return answer({ components: [component], validators: { [component]: validator } }, `"page-${round}"`);
        }
        return answer(html, `"${component}-${round}"`);
    });
    watcher = window.createZeitstromLiveWatch(document.getElementById("zeitstrom-live-watch"), {
        fetch,
        navigate,
        random: () => 0.5,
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
