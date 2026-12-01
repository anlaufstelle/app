import { beforeAll, afterEach, describe, expect, it, vi } from "vitest";

const factories = {};
beforeAll(async () => {
    window.Alpine = { data: (name, factory) => { factories[name] = factory; } };
    await import("../../src/static/js/alpine/forms.js");
    document.dispatchEvent(new Event("alpine:init"));
});
afterEach(() => vi.unstubAllGlobals());
function component(name = "eventClientAutocomplete") {
    const c = factories[name]();
    c._casesForClientUrl = "/cases/";
    c._autocompleteUrl = "/search/";
    c.selectedId = "a";
    return c;
}
const ok = (data) => ({ ok: true, json: async () => data });
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

it("clears old cases immediately and ignores a late previous-person response", async () => {
    const pending = [];
    vi.stubGlobal("fetch", vi.fn(() => new Promise((resolve) => pending.push(resolve))));
    const c = component();
    c.clientCases = [{ id: "old" }];
    c.selectedCaseId = "old";
    c.loadCasesForClient("a");
    expect(c.clientCases).toEqual([]);
    expect(c.selectedCaseId).toBe("");
    c.selectedId = "b";
    c.loadCasesForClient("b");
    pending[1](ok([{ id: "b-case" }]));
    await flush();
    c.selectedCaseId = "b-case";
    pending[0](ok([{ id: "a-case" }]));
    await flush();
    expect(c.clientCases).toEqual([{ id: "b-case" }]);
    expect(c.selectedCaseId).toBe("b-case");
});

it.each(["clear", "type", "old-error"])("invalidates pending cases on %s", async (action) => {
    const pending = [];
    vi.stubGlobal("fetch", vi.fn(() => new Promise((resolve, reject) => pending.push({ resolve, reject }))));
    const c = component();
    c._initialCaseId = "a-case";
    c.loadCasesForClient("a");
    if (action === "type") {
        c.updateAnonymousAllowed({ options: [{ dataset: { minStage: "identified" } }], selectedIndex: 0 });
    } else {
        c.selectedId = action === "clear" ? "" : "b";
        c.loadCasesForClient(c.selectedId);
    }
    if (action === "old-error") {
        pending[1].resolve(ok([{ id: "b-case" }]));
        await flush();
        pending[0].reject(new Error("Offline"));
        await flush();
        expect(c.casesState).toBe("success");
        expect(c.clientCases).toEqual([{ id: "b-case" }]);
    } else {
        pending[0].resolve(ok([{ id: "a-case" }]));
        await flush();
        expect(c.clientCases).toEqual([]);
        expect(c.selectedCaseId).toBe("");
    }
});

it.each(["http", "network", "malformed"])("distinguishes case loading, %s errors, retry and successful empty", async (failure) => {
    const fetchMock = vi.fn();
    if (failure === "http") fetchMock.mockResolvedValueOnce({ ok: false, status: 500 });
    if (failure === "network") fetchMock.mockRejectedValueOnce(new Error("Offline"));
    if (failure === "malformed") fetchMock.mockResolvedValueOnce(ok({ error: true }));
    fetchMock.mockResolvedValueOnce(ok([]));
    vi.stubGlobal("fetch", fetchMock);
    const c = component();
    c.loadCasesForClient("a");
    expect(c.casesState).toBe("loading");
    expect(c.showNoCasesHint).toBeFalsy();
    await flush();
    expect(c.casesState).toBe("error");
    expect(c.showNoCasesHint).toBeFalsy();
    c.retryCases();
    await flush();
    expect(c.casesState).toBe("success");
    expect(c.showNoCasesHint).toBeTruthy();
});

it("retains the server initial case through retry but discards it on person change", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValueOnce(new Error("Offline")).mockResolvedValue(ok([{ id: "initial" }])));
    const c = component();
    c._initialCaseId = "initial";
    c.loadCasesForClient("a");
    await flush();
    c.retryCases();
    await flush();
    expect(c.selectedCaseId).toBe("initial");
    c._initialCaseId = "initial";
    c.selectedId = "b";
    c.loadCasesForClient("b");
    await flush();
    expect(c.selectedCaseId).toBe("");
});


describe.each(["clientAutocomplete", "eventClientAutocomplete"])("%s search", (name) => {
    it.each([429, 500, "network", "html"])("invalidates old results on %s and recovers", async (failure) => {
        const fetchMock = vi.fn();
        if (failure === "network") fetchMock.mockRejectedValueOnce(new Error("Offline"));
        else if (failure === "html") fetchMock.mockResolvedValueOnce({ ok: true, json: async () => { throw new SyntaxError("HTML"); } });
        else fetchMock.mockResolvedValueOnce({ ok: false, status: failure, json: async () => [{ id: "stale" }] });
        fetchMock.mockResolvedValueOnce(ok([]));
        vi.stubGlobal("fetch", fetchMock);
        const c = component(name);
        c.query = "query";
        c.results = [{ id: "old" }];
        c.enrichedResults = [{ id: "old" }];
        c.highlightIndex = 0;
        c.fetchResults();
        expect(c.results).toEqual([]);
        expect(c.enrichedResults).toEqual([]);
        expect(c.searchState).toBe("loading");
        await flush();
        expect(c.searchState).toBe("error");
        expect(c.noMatches).toBeFalsy();
        c.confirmHighlight();
        expect(c.selectedId).toBe("a");
        c.fetchResults();
        await flush();
        expect(c.searchState).toBe("success");
        expect(c.noMatches).toBeTruthy();
    });
});

describe.each(["clientAutocomplete", "eventClientAutocomplete"])("%s invalidated search", (name) => {
    it.each(["select", "reset"])("returns to idle on %s and ignores late completion", async (action) => {
        let finish;
        vi.stubGlobal("fetch", vi.fn(() => new Promise((resolve) => { finish = resolve; })));
        const c = component(name);
        c._casesForClientUrl = "";
        c.query = "person";
        const request = c.fetchResults();
        if (action === "select") c.selectItem({ id: "b", pseudonym: "Person B" });
        else c.setSelectedId({ target: { value: "" } });
        expect(c.searchState).toBe("idle");
        finish(ok([{ id: "a", pseudonym: "Person A" }]));
        await request;
        expect(c.searchState).toBe("idle");
        expect(c.results).toEqual([]);
        expect(c.enrichedResults).toEqual([]);
        expect(c.selectedId).toBe(action === "select" ? "b" : "");
    });
});

it("returns the event search to idle on type change and ignores late failure", async () => {
    let reject;
    vi.stubGlobal("fetch", vi.fn(() => new Promise((resolve, fail) => { reject = fail; })));
    const c = component();
    const request = c.fetchResults();
    c.updateAnonymousAllowed({ options: [{ dataset: { minStage: "identified" } }], selectedIndex: 0 });
    expect(c.searchState).toBe("idle");
    reject(new Error("Offline"));
    await request;
    expect(c.searchState).toBe("idle");
    expect(c.selectedId).toBe("");
});

describe("contact stage evaluation after the type fields swap", () => {
    function mounted() {
        document.body.innerHTML = `
            <form data-initial-client-id="person-1" data-initial-pseudonym="Person 1">
                <select>
                    <option value="open">Open</option>
                    <option value="strict" data-min-stage="identified" data-min-stage-label="Identified" selected>Strict</option>
                </select>
                <section id="dynamic-fields"><div><span id="nested-target"></span></div></section>
            </form>`;
        vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
        const el = document.querySelector("form");
        const select = el.querySelector("select");
        const c = factories.eventClientAutocomplete();
        Object.assign(c, { $el: el, $refs: { docTypeSelect: select }, $watch: () => {} });
        c.init();
        return { c, el, select };
    }
    const afterSwap = (target) => target.dispatchEvent(new CustomEvent("htmx:afterSwap", { bubbles: true }));

    it("keeps the person when a swap below the type fields bubbles up", () => {
        const { c, el } = mounted();
        expect(c.minStage).toBe("identified");
        afterSwap(el.querySelector("#nested-target"));
        expect(c.selectedId).toBe("person-1");
        expect(c.selectionCleared).toBeFalsy();
    });

    it("re-evaluates the stage when the type fields themselves were swapped", () => {
        const { c, el } = mounted();
        afterSwap(el.querySelector("#dynamic-fields"));
        expect(c.selectedId).toBe("");
        expect(c.selectionCleared).toBe(true);
    });
});

describe("person search typed while the type fields load", () => {
    function mounted() {
        document.body.innerHTML = `
            <form data-autocomplete-url="/search/">
                <select>
                    <option value="open">Open</option>
                    <option value="strict" data-min-stage="identified" data-min-stage-label="Identified">Strict</option>
                </select>
                <section id="dynamic-fields"></section>
            </form>`;
        const pending = [];
        const fetchMock = vi.fn(() => new Promise((resolve) => pending.push(resolve)));
        vi.stubGlobal("fetch", fetchMock);
        const el = document.querySelector("form");
        const select = el.querySelector("select");
        const c = factories.eventClientAutocomplete();
        Object.assign(c, { $el: el, $refs: { docTypeSelect: select }, $watch: () => {} });
        c.init();
        const swapTypeFields = (value) => {
            select.value = value;
            el.querySelector("#dynamic-fields").dispatchEvent(new CustomEvent("htmx:afterSwap", { bubbles: true }));
        };
        return { c, fetchMock, pending, swapTypeFields };
    }

    it("repeats a running search with the new type's contact level instead of dropping it", async () => {
        const { c, fetchMock, pending, swapTypeFields } = mounted();
        c.setQuery({ target: { value: "Stern" } });
        c.onInput();
        swapTypeFields("strict");
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(fetchMock.mock.calls[1][0]).toBe("/search/?q=Stern&min_stage=identified");
        pending[0](ok([{ id: "old", pseudonym: "Stern-1" }]));
        pending[1](ok([{ id: "new", pseudonym: "Stern-42" }]));
        await flush();
        expect(c.results).toEqual([{ id: "new", pseudonym: "Stern-42" }]);
        expect(c.hasVisibleResults).toBe(true);
    });

    it("repeats shown results for a type without a contact level", async () => {
        const { c, fetchMock, pending, swapTypeFields } = mounted();
        c.setQuery({ target: { value: "Blitz" } });
        c.onInput();
        pending[0](ok([{ id: "b", pseudonym: "Blitz-08" }]));
        await flush();
        swapTypeFields("open");
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(fetchMock.mock.calls[1][0]).toBe("/search/?q=Blitz");
        pending[1](ok([{ id: "b", pseudonym: "Blitz-08" }]));
        await flush();
        expect(c.hasVisibleResults).toBe(true);
    });

    it("does not search again when the list was closed or nothing was typed", () => {
        const { c, fetchMock, swapTypeFields } = mounted();
        swapTypeFields("strict");
        expect(fetchMock).not.toHaveBeenCalled();
        c.setQuery({ target: { value: "Stern" } });
        c.onInput();
        c.hideResults();
        swapTypeFields("open");
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(c.show).toBe(false);
    });
});
