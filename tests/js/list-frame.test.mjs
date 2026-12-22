// List frame (Refs #2946): the sort selection of phones sends its form, a
// reloading list is marked busy, a failed reload keeps the rows and offers the
// same request again, and a removed chip hands focus to a control that stays.

import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/filter-persistence.js");
});

beforeEach(() => {
    document.body.innerHTML = `
      <input id="header" data-list-search>
      <p id="status" data-list-status data-loading-text="Liste wird aktualisiert.">40 Personen gefunden.</p>
      <div data-list-frame>
        <form id="client-filters" data-list-toolbar>
          <details data-filter-panel><summary id="toggle" data-filter-panel-toggle>Filter</summary></details>
          <select name="sort" data-list-sort-select><option value="">Standard</option><option value="a">A</option></select>
        </form>
        <div data-list-error hidden><button type="button" data-list-retry>Erneut versuchen</button></div>
        <div id="client-table" data-list-table>
          <a id="chip-q" data-chip-remove data-filter-key="q" href="#">x</a>
          <a id="chip-stage" data-chip-remove data-filter-key="stage" href="#">x</a>
        </div>
      </div>
      <div id="other"></div>`;
    vi.stubGlobal("htmx", { ajax: vi.fn() });
});
afterEach(() => vi.unstubAllGlobals());

const table = () => document.getElementById("client-table");
const error = () => document.querySelector("[data-list-error]");
const fire = (name, target, detail = {}) => {
    const event = new CustomEvent(name, { bubbles: true, detail: { target, ...detail } });
    target.dispatchEvent(event);
    return event;
};

it("sends the toolbar form when the sort selection changes", () => {
    const form = document.getElementById("client-filters");
    form.requestSubmit = vi.fn();
    form.elements.sort.dispatchEvent(new Event("change", { bubbles: true }));
    expect(form.requestSubmit).toHaveBeenCalledOnce();
});

it("marks the list busy for the duration of its own requests only", () => {
    fire("htmx:beforeRequest", document.getElementById("other"));
    expect(table().hasAttribute("aria-busy")).toBe(false);
    fire("htmx:beforeRequest", table());
    expect(table().getAttribute("aria-busy")).toBe("true");
    expect(document.getElementById("status").textContent).toBe("Liste wird aktualisiert.");
    fire("htmx:afterRequest", table());
    expect(table().hasAttribute("aria-busy")).toBe(false);
});

it("shows the error with a retry of the same request and hides it with the next one", () => {
    const toast = vi.fn();
    document.body.addEventListener("htmx:sendError", toast);
    fire("htmx:sendError", table(), { pathInfo: { finalRequestPath: "/clients/?stage=qualified" } });
    expect(error().hidden).toBe(false);
    expect(toast).not.toHaveBeenCalled();
    document.querySelector("[data-list-retry]").click();
    expect(htmx.ajax).toHaveBeenCalledExactlyOnceWith("GET", "/clients/?stage=qualified", {
        target: table(),
        swap: "innerHTML",
    });
    fire("htmx:beforeRequest", table());
    expect(error().hidden).toBe(true);
});

it("covers server errors but leaves 4xx answers to the general handler", () => {
    const general = vi.fn();
    document.body.addEventListener("htmx:responseError", general);
    fire("htmx:responseError", table(), { xhr: { status: 403 }, pathInfo: { finalRequestPath: "/clients/" } });
    expect(error().hidden).toBe(true);
    expect(general).toHaveBeenCalledOnce();
    fire("htmx:responseError", table(), { xhr: { status: 502 }, pathInfo: { finalRequestPath: "/clients/" } });
    expect(error().hidden).toBe(false);
    expect(general).toHaveBeenCalledOnce();
});

it("moves focus to the header field after the search chip and to the filter button after other chips", () => {
    document.getElementById("chip-q").click();
    fire("htmx:afterSettle", table());
    expect(document.activeElement.id).toBe("header");
    document.getElementById("chip-stage").click();
    fire("htmx:afterSettle", table());
    expect(document.activeElement.id).toBe("toggle");
    document.getElementById("header").focus();
    fire("htmx:afterSettle", table());
    expect(document.activeElement.id).toBe("header");
});

// Refs #3368: sorting drops the selection of the contact list at once. A reload that
// fails keeps the rows, and none of them may still be selected for the next bulk action.
describe("sorting with a selection", () => {
    const HINT = '<span id="bulk-events-sort-hint" data-list-sort-hint>Sortieren hebt die Auswahl auf.</span>';
    let factory;
    let selection;

    beforeAll(async () => {
        vi.stubGlobal("Alpine", { data: (name, create) => { if (name === "listBulkSelect") factory = create; } });
        await import("../../src/static/js/alpine/dashboards.js");
        document.dispatchEvent(new Event("alpine:init"));
    });

    function mount(hint) {
        table().innerHTML = `<div data-list-bulk-region>
            <form id="bulk-form">${hint}</form>
            <a id="heading" data-list-sort-link href="#sorted">Zeit</a>
            <input type="checkbox" name="selected" value="a" form="bulk-form" data-list-bulk-item checked>
            <input type="checkbox" name="selected" value="b" form="bulk-form" data-list-bulk-item checked>
            <input type="checkbox" name="selected" value="c" form="bulk-form" data-list-bulk-item>
          </div>`;
        selection = factory();
        selection.$el = table().querySelector("[data-list-bulk-region]");
        table().querySelectorAll("[data-list-bulk-item]").forEach((box) => {
            box.getClientRects = () => [{}];
            box.addEventListener("change", () => selection.syncSelection());
        });
        document.getElementById("client-filters").requestSubmit = vi.fn();
        selection.init();
    }
    const sent = () => new FormData(document.getElementById("bulk-form")).getAll("selected");
    const select = () => document.querySelector("[data-list-sort-select]");
    const heading = () => document.getElementById("heading");

    it("clears it with the sort field before the request and leaves focus there", () => {
        mount(HINT);
        expect(sent()).toEqual(["a", "b"]);
        select().focus();
        const form = document.getElementById("client-filters");
        form.requestSubmit = vi.fn(() => expect(sent()).toEqual([]));
        select().dispatchEvent(new Event("change", { bubbles: true }));
        expect(form.requestSubmit).toHaveBeenCalledOnce();
        expect(sent()).toEqual([]);
        expect(selection.selected).toEqual([]);
        expect(document.activeElement).toBe(select());
    });

    it("sends only rows chosen after sorting", () => {
        mount(HINT);
        select().dispatchEvent(new Event("change", { bubbles: true }));
        document.querySelector('[value="c"]').checked = true;
        selection.syncSelection();
        expect(sent()).toEqual(["c"]);
        expect(selection.selected).toEqual(["c"]);
    });

    it("clears it with a column heading, but not when that opens another tab", () => {
        mount(HINT);
        for (const init of [{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { button: 1 }]) {
            heading().dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, ...init }));
        }
        expect(sent()).toEqual(["a", "b"]);
        heading().click();
        expect(sent()).toEqual([]);
        expect(selection.selected).toEqual([]);
    });

    it("describes the sort controls with the hint only while rows are selected", () => {
        mount(HINT);
        for (const control of [select(), heading()]) {
            expect(control.getAttribute("aria-describedby")).toBe("bulk-events-sort-hint");
        }
        selection.clear();
        for (const control of [select(), heading()]) {
            expect(control.hasAttribute("aria-describedby")).toBe(false);
        }
    });

    it("leaves lists without the hint as they are", () => {
        mount("");
        expect(select().hasAttribute("aria-describedby")).toBe(false);
        select().dispatchEvent(new Event("change", { bubbles: true }));
        heading().click();
        expect(sent()).toEqual(["a", "b"]);
    });
});
