// Header search on a list page (Refs #2946): typing filters the list through the
// hidden term of its toolbar, the dropdown of the global search opens only on
// request, arrow keys move through the options while focus stays in the field.

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const factories = {};

beforeAll(async () => {
    window.Alpine = { data: vi.fn((name, factory) => { factories[name] = factory; }), store: vi.fn() };
    await import("../../src/static/js/alpine/base-layout.js");
    document.dispatchEvent(new Event("alpine:init"));
});

function mount({ list = true, term = "" } = {}) {
    document.body.innerHTML = `
      <div id="root" data-option-prefix="opt-" data-status-none="Keine Ergebnisse" data-status-count="{count} Vorschläge">
        <input id="field" ${list ? "data-list-search" : ""}>
        <div role="listbox"></div>
      </div>
      ${list ? `<form id="client-filters"><input type="hidden" name="q" value="${term}" data-list-search-query></form>` : ""}`;
    const state = factories.globalSearch();
    state.$root = document.getElementById("root");
    state.$refs = { input: document.getElementById("field") };
    state.init();
    return state;
}
const hidden = () => document.querySelector("[data-list-search-query]");
const type = (state, value, extra = {}) => state.setQ({ target: { value }, ...extra });
const key = (state, name) => {
    const event = { key: name, preventDefault: vi.fn() };
    state.onKey(event);
    return event;
};
function receive(state, count) {
    const hits = Array.from({ length: count }, () => '<a role="option" href="#">Hit</a>').join("");
    state.listbox().innerHTML = hits + '<a role="option" href="#">Alle</a>';
    state.$root.dispatchEvent(new Event("htmx:afterSwap", { bubbles: true }));
}

beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("htmx", { trigger: vi.fn() });
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("on a list page", () => {
    it("starts with the term of the list and keeps the dropdown closed on focus", () => {
        const state = mount({ term: "Anna" });
        state.focus();
        expect(state.q).toBe("Anna");
        expect(state.hasResults).toBe(false);
    });

    it("filters the list after a pause, once per changed term, without opening the dropdown", () => {
        const state = mount();
        type(state, "An");
        type(state, "Ann");
        expect(htmx.trigger).not.toHaveBeenCalled();
        vi.advanceTimersByTime(300);
        expect(hidden().value).toBe("Ann");
        expect(htmx.trigger).toHaveBeenCalledExactlyOnceWith(hidden(), "list-search");
        type(state, "Ann");
        vi.advanceTimersByTime(300);
        expect(htmx.trigger).toHaveBeenCalledOnce();
        expect(state.hasResults).toBe(false);
    });

    it("submits the list toolbar immediately and closes unselected global results", () => {
        const state = mount();
        const event = { currentTarget: document.createElement("form"), preventDefault: vi.fn() };
        event.currentTarget.setAttribute("data-local-search", "");
        state.$refs.input.value = "Anna";
        type(state, "Anna");
        state.toggleGlobal();

        state.submitSearch(event);
        vi.advanceTimersByTime(400);

        expect(event.preventDefault).toHaveBeenCalledOnce();
        expect(hidden().value).toBe("Anna");
        expect(htmx.trigger).toHaveBeenCalledExactlyOnceWith(hidden(), "list-search");
        expect(state.hasResults).toBe(false);
    });

    it("sends nothing twice when the pause already filtered the list (Refs #2993)", () => {
        const state = mount();
        const event = { currentTarget: document.createElement("form"), preventDefault: vi.fn() };
        event.currentTarget.setAttribute("data-local-search", "");
        state.$refs.input.value = "Anna";
        type(state, "Anna");
        vi.advanceTimersByTime(300);

        state.submitSearch(event);

        expect(event.preventDefault).toHaveBeenCalledOnce();
        expect(htmx.trigger).toHaveBeenCalledOnce();
    });

    it("lets the search form submit natively without HTMX", () => {
        const state = mount();
        const event = { currentTarget: document.createElement("form"), preventDefault: vi.fn() };
        event.currentTarget.setAttribute("data-local-search", "");
        vi.stubGlobal("htmx", undefined);
        type(state, "Anna");

        state.submitSearch(event);
        vi.advanceTimersByTime(400);
        expect(event.preventDefault).not.toHaveBeenCalled();
    });

    it("waits for a finished IME composition", () => {
        const state = mount();
        type(state, "に", { isComposing: true });
        vi.advanceTimersByTime(300);
        expect(htmx.trigger).not.toHaveBeenCalled();
        type(state, "日本");
        vi.advanceTimersByTime(300);
        expect(hidden().value).toBe("日本");
    });

    it("offers the global search from two characters and loads it on request only", () => {
        const state = mount();
        type(state, "A");
        expect(state.showGlobalHint).toBe(false);
        expect(key(state, "ArrowDown").preventDefault).not.toHaveBeenCalled();
        type(state, "An");
        expect(state.showGlobalHint).toBe(true);
        expect(key(state, "ArrowDown").preventDefault).toHaveBeenCalled();
        vi.advanceTimersByTime(0);
        expect(state.hasResults).toBe(true);
        expect(htmx.trigger).toHaveBeenCalledWith(state.$refs.input, "global-search");
        state.toggleGlobal();
        expect(state.hasResults).toBe(false);
    });

    it("keeps an opened dropdown in step with the term and closes it below two characters", () => {
        const state = mount();
        type(state, "An");
        state.toggleGlobal();
        vi.advanceTimersByTime(0);
        htmx.trigger.mockClear();
        type(state, "Ann");
        vi.advanceTimersByTime(400);
        expect(htmx.trigger).toHaveBeenCalledWith(state.$refs.input, "global-search");
        type(state, "A");
        expect(state.hasResults).toBe(false);
    });

    it("keeps the term on Escape because it filters the list", () => {
        const state = mount({ term: "Anna" });
        state.toggleGlobal();
        state.escape();
        expect(state.q).toBe("Anna");
        expect(state.hasResults).toBe(false);
    });

    it("follows a term changed by chips or saved views unless the user is typing", () => {
        const state = mount({ term: "Anna" });
        hidden().value = "";
        document.body.dispatchEvent(new Event("htmx:afterSettle", { bubbles: true }));
        expect(state.q).toBe("");
        state.$refs.input.focus();
        hidden().value = "Server";
        document.body.dispatchEvent(new Event("htmx:afterSettle", { bubbles: true }));
        expect(state.q).toBe("");
    });

    it("replaces the address for requests of the term and leaves other requests alone", () => {
        mount();
        const update = (elt) => {
            const event = new CustomEvent("htmx:beforeHistoryUpdate", {
                bubbles: true,
                detail: { history: { type: "push" }, requestConfig: { elt } },
            });
            document.body.dispatchEvent(event);
            return event.detail.history.type;
        };
        expect(update(hidden())).toBe("replace");
        expect(update(document.getElementById("client-filters"))).toBe("push");
    });
});

describe("dropdown", () => {
    it("moves through the options with the arrow keys and opens the marked one with Enter", () => {
        const state = mount();
        type(state, "An");
        state.toggleGlobal();
        receive(state, 2);
        expect(state.status).toBe("2 Vorschläge");
        expect(state.activeId).toBe("");
        key(state, "ArrowDown");
        expect(state.activeId).toBe("opt-0");
        expect(document.getElementById("opt-0").getAttribute("aria-selected")).toBe("true");
        key(state, "ArrowUp");
        expect(state.activeId).toBe("opt-2");
        expect(document.getElementById("opt-0").getAttribute("aria-selected")).toBe("false");
        const click = vi.fn();
        document.getElementById("opt-2").addEventListener("click", click);
        expect(key(state, "Enter").preventDefault).toHaveBeenCalled();
        expect(click).toHaveBeenCalledOnce();
    });

    it("leaves Enter to the form while no option is marked", () => {
        const state = mount();
        type(state, "An");
        state.toggleGlobal();
        receive(state, 1);
        expect(key(state, "Enter").preventDefault).not.toHaveBeenCalled();
    });

    it("announces an empty result and reports the limit inside the dropdown", () => {
        const state = mount();
        type(state, "An");
        state.toggleGlobal();
        receive(state, 0);
        expect(state.status).toBe("Keine Ergebnisse");
        const toast = vi.fn();
        document.body.addEventListener("htmx:responseError", toast);
        state.$refs.input.dispatchEvent(
            new CustomEvent("htmx:responseError", { bubbles: true, detail: { xhr: { status: 429 } } })
        );
        expect(state.limited).toBe(true);
        expect(state.options()).toHaveLength(0);
        expect(toast).not.toHaveBeenCalled();
        state.$refs.input.dispatchEvent(new CustomEvent("htmx:beforeRequest", { bubbles: true, detail: {} }));
        expect(state.limited).toBe(false);
    });
});

describe("on a list page that rendered no toolbar", () => {
    it("falls back to the typing dropdown instead of a dead field", () => {
        document.body.innerHTML = '<div id="root"><input id="field" data-list-search><div role="listbox"></div></div>';
        const state = factories.globalSearch();
        state.$root = document.getElementById("root");
        state.$refs = { input: document.getElementById("field") };
        state.init();
        state.focus();
        type(state, "An");
        vi.advanceTimersByTime(400);
        expect(state.hasResults).toBe(true);
        expect(htmx.trigger).toHaveBeenCalledExactlyOnceWith(state.$refs.input, "global-search");
    });
});

describe("on pages without a list", () => {
    it("opens on focus, clears on Escape and never touches a list", () => {
        const state = mount({ list: false });
        state.focus();
        type(state, "A");
        expect(state.hasResults).toBe(true);
        expect(state.showGlobalHint).toBe(false);
        vi.advanceTimersByTime(1000);
        expect(htmx.trigger).not.toHaveBeenCalled();
        state.escape();
        expect(state.q).toBe("");
    });
});

describe("dropdown with several footer jumps", () => {
    // Refs #3188: the field-template suggestions end with two jumps marked
    // ``data-search-action``; the status counts only the templates above them.
    function receiveWithActions(state, count) {
        const hits = Array.from({ length: count }, () => '<a role="option" href="#">Hit</a>').join("");
        state.listbox().innerHTML =
            hits +
            '<a role="option" href="#" data-search-action>Alle Feldvorlagen-Treffer</a>' +
            '<a role="option" href="#" data-search-action>Überall suchen</a>';
        state.$root.dispatchEvent(new Event("htmx:afterSwap", { bubbles: true }));
    }

    it("announces the hits without the marked footer jumps", () => {
        const state = mount({ list: false });
        type(state, "Dau");
        state.focus();
        receiveWithActions(state, 1);
        expect(state.status).toBe("1 Vorschläge");
        receiveWithActions(state, 0);
        expect(state.status).toBe("Keine Ergebnisse");
    });

    it("reaches both footer jumps with the arrow keys", () => {
        const state = mount({ list: false });
        type(state, "Dau");
        state.focus();
        receiveWithActions(state, 1);
        key(state, "ArrowUp");
        expect(state.activeId).toBe("opt-2");
        key(state, "ArrowUp");
        expect(state.activeId).toBe("opt-1");
    });
});
