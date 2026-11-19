import { beforeAll, beforeEach, expect, it } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/filter-persistence.js");
});

beforeEach(() => {
    sessionStorage.clear();
    document.body.innerHTML = "";
});

it.each(["saved", "adjust_saved"])("never stores metadata of a selected %s filter", (key) => {
    document.body.innerHTML = `<form data-filter-persist>
      <input name="${key}" value="private-filter" data-filter-persist-exclude>
      <input name="mine" value="1">
    </form>`;
    document.dispatchEvent(new Event("DOMContentLoaded"));
    document.querySelector('[name="mine"]').dispatchEvent(new Event("change", {bubbles: true}));
    expect(sessionStorage.length).toBe(0);
});

it("retains ordinary metadata persistence", () => {
    document.body.innerHTML = '<form data-filter-persist><input name="mine" value="1"></form>';
    document.dispatchEvent(new Event("DOMContentLoaded"));
    document.querySelector('[name="mine"]').dispatchEvent(new Event("change", {bubbles: true}));
    expect(JSON.parse(sessionStorage.getItem("filters:" + location.pathname))).toEqual({mine: "1"});
});
