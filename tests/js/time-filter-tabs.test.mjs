// Header selection (date + shift): the native shift <select> keeps the filter
// state in sync, the navigation links follow the shift, and on small screens
// the date/shift trigger opens a sheet that closes on Escape or outside tap and
// returns focus to the trigger.

import { readFileSync } from "node:fs";

import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/time-filter-tabs.js");
    await import("../../src/static/js/focus-management.js");
});

const PAGE = `
<button id="zeitstrom-selection-trigger" aria-expanded="false" aria-controls="zeitstrom-selection" data-live-label="läuft">
  <span data-sheet-date>Fr, 23. Oktober</span>
  <span data-sheet-shift>Ganzer Tag</span>
  <span data-sheet-range></span>
</button>
<div id="zeitstrom-selection-backdrop" class="hidden" data-sheet-backdrop></div>
<div id="zeitstrom-selection" class="hidden md:flex" data-sheet>
  <button type="button" data-sheet-close>Schließen</button>
  <a id="prev" data-date-nav-link href="?date=2026-10-22&time_filter=old">prev</a>
  <a id="today" href="/timeline/">today</a>
  <select id="zeitstrom-shift-select" class="time-filter-tab" data-zeitstrom-time-filter="all">
    <option value="all" data-label="Ganzer Tag" data-range="" data-href="?date=2026-10-23&time_filter=all" selected>Ganzer Tag</option>
    <option value="night" data-label="Nachtdienst" data-range="22:00–06:00 (+1)" data-live="1" data-href="?date=2026-10-23&time_filter=night">Nachtdienst</option>
  </select>
</div>`;

function choose(value, { navigate = false } = {}) {
    const select = document.getElementById("zeitstrom-shift-select");
    if (navigate) select.dataset.navigate = "1";
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
    return select;
}

beforeEach(() => {
    document.body.innerHTML = PAGE;
    window.__navigated = null;
    window.__zeitstromNavigate = (url) => {
        window.__navigated = url;
    };
});

describe("shift select keeps the filter state in sync", () => {
    it("writes the chosen shift into the data attribute read by the request config", () => {
        const select = choose("night");
        expect(select.dataset.zeitstromTimeFilter).toBe("night");
    });

    it("moves the shift parameter of the date links along", () => {
        choose("night");
        expect(document.getElementById("prev").getAttribute("href")).toContain("time_filter=night");
        expect(document.getElementById("prev").getAttribute("href")).toContain("date=2026-10-22");
        choose("all");
        expect(document.getElementById("prev").getAttribute("href")).toContain("time_filter=all");
    });

    it("leaves links without the date-link marker alone", () => {
        choose("night");
        expect(document.getElementById("today").getAttribute("href")).toBe("/timeline/");
    });

    it("updates the mobile trigger text with shift, window and running marker", () => {
        choose("night");
        expect(document.querySelector("[data-sheet-shift]").textContent).toBe("Nachtdienst");
        expect(document.querySelector("[data-sheet-range]").textContent).toBe("22:00–06:00 (+1) · läuft");
        // Paper leaves out that the shift is running (Refs #3368).
        expect(document.querySelector("[data-sheet-range] > .no-print").textContent).toBe(" · läuft");
        choose("all");
        expect(document.querySelector("[data-sheet-shift]").textContent).toBe("Ganzer Tag");
        expect(document.querySelector("[data-sheet-range]").textContent).toBe("");
    });
});

describe("type filters of the feed", () => {
    // Take the real link from the template: a click on it reloads the page
    // with its address, so it has to carry the choices made since then.
    // Refs #3354.
    const template = readFileSync("src/templates/core/zeitstrom/index.html", "utf8");

    function typeFilter(href) {
        const link = template.match(/<a href="[^"]*"\s+data-testid="zeitstrom-filter-chip"[^>]*>/)[0];
        document.body.insertAdjacentHTML("beforeend", `${link}Kontakte</a>`);
        const chip = document.querySelector('[data-testid="zeitstrom-filter-chip"]');
        chip.setAttribute("href", href);
        return chip;
    }

    function query(link) {
        return Object.fromEntries(new URLSearchParams(link.getAttribute("href").slice(1)));
    }

    function chooseDocumentType(value) {
        const [id] = template.match(/<select id="[^"]*" name="doc_type"/)[0].match(/(?<=id=")[^"]*/);
        document.body.insertAdjacentHTML(
            "beforeend",
            `<select id="${id}" name="doc_type"><option value="">Alle</option><option value="9">Beratung</option></select>`,
        );
        const select = document.getElementById(id);
        select.value = value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        select.remove();
    }

    it("follow the chosen shift like the date links", () => {
        const chip = typeFilter("?date=2026-10-23&type=events&time_filter=night&doc_type=7");

        for (const shift of ["all", "night"]) {
            choose(shift);
            expect(query(chip)).toEqual({
                date: "2026-10-23",
                type: "events",
                time_filter: shift,
                doc_type: "7",
            });
        }
    });

    it("follow the chosen documentation type", () => {
        const chip = typeFilter("?date=2026-10-23&type=events&time_filter=night");
        const unfiltered = query(chip);

        chooseDocumentType("9");
        expect(query(chip)).toEqual({ ...unfiltered, doc_type: "9" });
        chooseDocumentType("");
        expect(query(chip)).toEqual(unfiltered);
    });

    it("moves the chosen documentation type along in the date links", () => {
        const previousDay = document.getElementById("prev");
        const unfiltered = query(previousDay);

        chooseDocumentType("9");
        expect(query(previousDay)).toEqual({ ...unfiltered, doc_type: "9" });
        chooseDocumentType("");
        expect(query(previousDay)).toEqual(unfiltered);
    });
});

describe("handover mode navigates instead of swapping", () => {
    it("opens the option's address on change", () => {
        choose("night", { navigate: true });
        expect(window.__navigated).toBe("?date=2026-10-23&time_filter=night");
    });

    it("does not navigate in feed mode", () => {
        choose("night");
        expect(window.__navigated).toBeNull();
    });
});

describe("mobile sheet", () => {
    const trigger = () => document.getElementById("zeitstrom-selection-trigger");
    const sheet = () => document.getElementById("zeitstrom-selection");
    const backdrop = () => document.getElementById("zeitstrom-selection-backdrop");

    it("opens on tap and exposes the state", () => {
        trigger().click();
        expect(trigger().getAttribute("aria-expanded")).toBe("true");
        expect(sheet().classList.contains("hidden")).toBe(false);
        expect(backdrop().classList.contains("hidden")).toBe(false);
        expect(sheet().getAttribute("role")).toBe("dialog");
        expect(sheet().getAttribute("aria-modal")).toBe("true");
    });

    it("moves focus into the sheet", () => {
        trigger().focus();
        trigger().click();
        expect(sheet().contains(document.activeElement)).toBe(true);
    });

    it("closes on Escape and returns focus to the trigger", () => {
        trigger().click();
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        expect(trigger().getAttribute("aria-expanded")).toBe("false");
        expect(sheet().classList.contains("hidden")).toBe(true);
        expect(document.activeElement).toBe(trigger());
    });

    it("closes on a tap outside the sheet", () => {
        trigger().click();
        backdrop().click();
        expect(trigger().getAttribute("aria-expanded")).toBe("false");
        expect(backdrop().classList.contains("hidden")).toBe(true);
        expect(document.activeElement).toBe(trigger());
    });

    it("closes with the close button", () => {
        trigger().click();
        document.querySelector("[data-sheet-close]").click();
        expect(trigger().getAttribute("aria-expanded")).toBe("false");
    });

    it("closes after a shift was chosen", () => {
        trigger().click();
        choose("night");
        expect(trigger().getAttribute("aria-expanded")).toBe("false");
    });

    it("keeps the returned focus when the filtered feed is swapped", () => {
        // Use the actual template control: its opt-out governs the global
        // afterSwap focus handler after the sheet has returned focus.
        // Refs #2655.
        const template = readFileSync("src/templates/core/zeitstrom/index.html", "utf8");
        const control = template.match(/<button[^>]*id="zeitstrom-selection-trigger"[\s\S]*?<\/button>/)[0];
        trigger().outerHTML = control;
        trigger().click();
        choose("night");
        expect(document.activeElement).toBe(trigger());
        const feed = document.createElement("div");
        feed.id = "feed-list";
        document.body.appendChild(feed);
        feed.dispatchEvent(new CustomEvent("htmx:afterSwap", {
            bubbles: true,
            detail: { target: feed },
        }));
        expect(document.activeElement).toBe(trigger());
    });

    it("ignores Escape while closed", () => {
        const spy = vi.fn();
        trigger().addEventListener("focus", spy);
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        expect(spy).not.toHaveBeenCalled();
    });
});


describe("selection focus contract", () => {
    it("wraps Tab and Shift-Tab inside the open sheet", () => {
        document.getElementById("zeitstrom-selection-trigger").click();
        const first = document.querySelector("[data-sheet-close]");
        const last = document.getElementById("zeitstrom-shift-select");
        last.focus();
        last.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true }));
        expect(document.activeElement).toBe(first);
        first.dispatchEvent(new KeyboardEvent("keydown", { key: "Tab", shiftKey: true, bubbles: true, cancelable: true }));
        expect(document.activeElement).toBe(last);
    });

    it("keeps desktop shift focus after the feed swap", () => {
        const template = readFileSync("src/templates/core/zeitstrom/index.html", "utf8");
        const control = template.match(/<select[^>]*id="zeitstrom-shift-select"[\s\S]*?<\/select>/)[0];
        document.getElementById("zeitstrom-shift-select").outerHTML = control;
        const select = document.getElementById("zeitstrom-shift-select");
        select.focus();
        choose("all");
        const feed = document.createElement("div");
        feed.id = "feed-list";
        document.body.appendChild(feed);
        feed.dispatchEvent(new CustomEvent("htmx:afterSwap", { bubbles: true, detail: { target: feed } }));
        expect(document.activeElement).toBe(select);
    });
});
