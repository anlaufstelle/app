import Alpine from "@alpinejs/csp";
import { beforeAll, afterEach, describe, expect, it, vi } from "vitest";

// Person or case choice of a list filter (Refs #3343): stable ids across the
// out-of-band form swap, selection and clearing write the hidden filter value
// and fire ``change`` on it, and clearing keeps the focus without a new search.
const factories = {};
beforeAll(async () => {
    window.Alpine = Alpine;
    const register = Alpine.data.bind(Alpine);
    vi.spyOn(Alpine, "data").mockImplementation((name, factory) => {
        factories[name] = factory;
        register(name, factory);
    });
    await import("../../src/static/js/alpine/forms.js");
    document.dispatchEvent(new Event("alpine:init"));
});
afterEach(() => {
    vi.unstubAllGlobals();
});

function component(dataset = {}) {
    const c = factories.filterAutocomplete();
    const hidden = document.createElement("input");
    const changes = [];
    hidden.addEventListener("change", (event) => changes.push(event.bubbles));
    c.$el = { dataset: { fieldId: "event-client", autocompleteUrl: "/search/", ...dataset } };
    c.$refs = { filterValue: hidden, clientInput: { focus: vi.fn() } };
    c.$watch = vi.fn();
    c.$nextTick = (callback) => callback();
    c.init();
    return { c, changes };
}

describe("filterAutocomplete", () => {
    it("derives the listbox and input ids from the field id", () => {
        const { c } = component();
        expect(c.listboxId).toBe("event-client-list");
        expect(c.inputId).toBe("event-client-search");
        c.results = [{ id: "a", label: "Person A" }];
        c._enrich();
        expect(c.enrichedResults[0].optionId).toBe("event-client-list-option-0");
    });

    it("starts with the choice resolved on the server", () => {
        const { c } = component({ initialPseudonym: "Person B", initialClientId: "b" });
        expect(c.query).toBe("Person B");
        expect(c.selectedId).toBe("b");
        expect(c.hasSelection).toBe(true);
        expect(component().c.hasSelection).toBe(false);
    });

    it("shows the label of the chosen hit and fires one bubbling change", () => {
        const { c, changes } = component();
        c.query = "Per";
        c._applyResults([
            { id: "a", label: "Person A" },
            { id: "b", label: "Person B" },
        ]);
        c.moveHighlightDown();
        c.moveHighlightDown();
        c.confirmHighlight();
        expect(c.selectedId).toBe("b");
        expect(c.query).toBe("Person B");
        expect(c.show).toBe(false);
        expect(changes).toEqual([true]);
    });

    it("clears the choice, keeps the focus without searching and fires one change", () => {
        const fetchMock = vi.fn();
        vi.stubGlobal("fetch", fetchMock);
        const { c, changes } = component({ initialPseudonym: "Person B", initialClientId: "b" });
        c.clearSelection();
        expect(c.selectedId).toBe("");
        expect(c.query).toBe("");
        expect(c.hasSelection).toBe(false);
        expect(c.$refs.clientInput.focus).toHaveBeenCalledOnce();
        expect(changes).toEqual([true]);
        c.onFocus();
        expect(fetchMock).not.toHaveBeenCalled();
    });

    it("searches the filter endpoint with the typed text", () => {
        const fetchMock = vi.fn(() => new Promise(() => {}));
        vi.stubGlobal("fetch", fetchMock);
        const { c, changes } = component({ autocompleteUrl: "/partials/events/filter/clients/" });
        c.setQuery({ target: { value: "Wolke" } });
        c.onInput();
        expect(fetchMock).toHaveBeenCalledWith("/partials/events/filter/clients/?q=Wolke");
        expect(changes).toEqual([]);
    });
});
