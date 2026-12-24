import { readFileSync } from "node:fs";
import Alpine from "@alpinejs/csp";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// Person and case search of a list filter inside the real filter panel (Refs #3343):
// the shipped template, real Alpine and the panel script. The field text, the hidden
// filter value and the list must agree while typing, after emptying and after leaving.
const TEMPLATE = readFileSync("src/templates/components/_filter_autocomplete.html", "utf8");
const FIELDS = [
    { name: "client", fieldId: "event-client", label: "Person B" },
    { name: "case", fieldId: "event-case", label: "Case B" },
];

/** Replace the few template tags of the component by the values of one field. */
function render({ name, fieldId, label }, selected = true) {
    const values = {
        name,
        field_id: fieldId,
        search_url: `/search/${name}/`,
        selected_id: selected ? "b" : "",
        selected_label: selected ? label : "",
    };
    return TEMPLATE
        .replace(/{% comment %}[\s\S]*?{% endcomment %}/g, "")
        .replace(/{% if not selected_id %}([\s\S]*?){% endif %}/g, selected ? "" : "$1")
        .replace(/{% translate ['"]([^'"]*)['"] %}/g, "$1")
        .replace(/{%[^%]*%}/g, "")
        .replace(/{{ (\w+)[^}]*}}/g, (_match, key) => values[key] ?? key);
}

const form = (field, selected) => `
<form id="event-filters">
  <details data-filter-panel open>
    <summary id="toggle">Filter</summary>
    <div data-filter-panel-body>
      ${render(field, selected)}
      <select id="other" name="doc_type"><option value="">All</option><option value="t">T</option></select>
    </div>
  </details>
</form>`;

// Alpine shows and hides elements through its queue, a timer and an animation frame.
const tick = () => new Promise((resolve) => setTimeout(resolve, 40));
const hits = [
    { id: "a", label: "Hit A" },
    { id: "c", label: "Hit C" },
];
let requests;
/** Answer of the search endpoint; the header says that more records match than it lists. */
const answer = (records, more = false) => ({
    ok: true,
    headers: new Headers(more ? { "X-More-Results": "1" } : {}),
    json: async () => records,
});

beforeAll(async () => {
    window.Alpine = Alpine;
    await import("../../src/static/js/alpine/forms.js");
    await import("../../src/static/js/filter-persistence.js");
    Alpine.start();
});
beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(hits)));
});
afterEach(async () => {
    document.body.innerHTML = "";
    await tick();
    vi.unstubAllGlobals();
});

async function mount(field, selected = true) {
    document.body.innerHTML = form(field, selected);
    await tick();
    requests = [];
    // Stands for the panel's hx-trigger="change" with hx-include of the form.
    document.querySelector("[data-filter-panel-body]").addEventListener("change", () => {
        requests.push(document.getElementById(field.fieldId).value);
    });
    const input = document.getElementById(`${field.fieldId}-search`);
    input.focus();
    await tick();
    return {
        input,
        hidden: document.getElementById(field.fieldId),
        clear: document.querySelector("[data-filter-autocomplete-clear]"),
        list: document.getElementById(`${field.fieldId}-list`),
        panel: document.querySelector("details"),
        other: document.getElementById("other"),
    };
}
async function type(input, text) {
    input.value = text;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    await tick();
}
async function searchFor(input, text) {
    await type(input, text);
    await new Promise((resolve) => setTimeout(resolve, 170));
}
async function press(target, key) {
    const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
    target.dispatchEvent(event);
    await tick();
    return event;
}
const shown = (element) => element.style.display !== "none";

describe.each(FIELDS)("$name field text, value and list agree", (field) => {
    it("lifts the filter with exactly one request when the field is emptied", async () => {
        const { input, hidden, clear } = await mount(field);
        fetch.mockClear();
        await type(input, "");
        expect(requests).toEqual([""]);
        expect(hidden.value).toBe("");
        expect(input.value).toBe("");
        expect(shown(clear)).toBe(false);
        expect(document.activeElement).toBe(input);
        await new Promise((resolve) => setTimeout(resolve, 170));
        input.dispatchEvent(new Event("change", { bubbles: true }));
        input.blur();
        await tick();
        expect(requests).toEqual([""]);
        expect(fetch).not.toHaveBeenCalled();
    });
    it("treats blanks like an empty field", async () => {
        const { input, hidden } = await mount(field);
        await type(input, "  ");
        expect(requests).toEqual([""]);
        expect(hidden.value).toBe("");
        expect(input.value).toBe("");
    });
    it("sends no request when a field without a choice is emptied", async () => {
        const { input } = await mount(field, false);
        await type(input, "x");
        await type(input, "");
        expect(requests).toEqual([]);
    });
    it("keeps the applied choice and says so while another record is searched", async () => {
        const { input, hidden, clear } = await mount(field);
        const hint = document.querySelector("[data-filter-autocomplete-applied]");
        expect(shown(hint)).toBe(false);
        await type(input, "Hi");
        expect(input.value).toBe("Hi");
        expect(hidden.value).toBe("b");
        expect(shown(clear)).toBe(true);
        expect(shown(hint)).toBe(true);
        expect(requests).toEqual([]);
    });
    it("shows the applied choice again on leaving, and the next filter change sends it", async () => {
        const { input, hidden, other, list } = await mount(field);
        await type(input, "Hi");
        other.focus();
        await tick();
        expect(input.value).toBe(field.label);
        expect(hidden.value).toBe("b");
        // The pending search of the abandoned text must not open the list any more.
        await new Promise((resolve) => setTimeout(resolve, 170));
        expect(shown(list)).toBe(false);
        expect(requests).toEqual([]);
        other.value = "t";
        other.dispatchEvent(new Event("change", { bubbles: true }));
        expect(requests).toEqual(["b"]);
    });
    it("drops abandoned text when nothing was chosen before", async () => {
        const { input, hidden, other } = await mount(field, false);
        await type(input, "Hi");
        other.focus();
        await tick();
        expect(input.value).toBe("");
        expect(hidden.value).toBe("");
        expect(requests).toEqual([]);
    });
    it("keeps the search text while the focus stays inside the component", async () => {
        const { input, clear } = await mount(field);
        await type(input, "Hi");
        clear.focus();
        await tick();
        expect(input.value).toBe("Hi");
    });
    it("does not lose the focus to a press on the hit list or its scrollbar", async () => {
        const { input, list } = await mount(field, false);
        await searchFor(input, "Hi");
        const down = new MouseEvent("mousedown", { bubbles: true, cancelable: true });
        list.dispatchEvent(down);
        expect(down.defaultPrevented).toBe(true);
    });
    it("replaces the choice with one request", async () => {
        const { input, hidden } = await mount(field);
        await searchFor(input, "Hi");
        await press(input, "ArrowDown");
        await press(input, "Enter");
        expect(requests).toEqual(["a"]);
        expect(hidden.value).toBe("a");
        expect(input.value).toBe("Hit A");
        input.blur();
        await tick();
        expect(input.value).toBe("Hit A");
    });
    it("continues typed text after the form was replaced around the focused field", async () => {
        const { input } = await mount(field);
        await type(input, "");
        await type(input, "Hi");
        // What htmx and the panel script do in one task: carry the text over, swap, restore the focus.
        const holder = document.createElement("div");
        holder.innerHTML = form(field, false);
        const incoming = holder.querySelector(`#${field.fieldId}-search`);
        incoming.value = input.value;
        document.getElementById("event-filters").replaceWith(holder.firstElementChild);
        incoming.focus();
        await tick();
        await tick();
        expect(incoming.value).toBe("Hi");
        expect(shown(document.getElementById(`${field.fieldId}-list`))).toBe(true);
    });
});

describe.each(FIELDS)("$name Escape", (field) => {
    it("closes only the open hit list first and the panel on the second press", async () => {
        const { input, list, panel } = await mount(field, false);
        await searchFor(input, "Hi");
        expect(shown(list)).toBe(true);
        await press(input, "Escape");
        expect(shown(list)).toBe(false);
        expect(input.getAttribute("aria-expanded")).toBe("false");
        expect(panel.open).toBe(true);
        expect(document.activeElement).toBe(input);
        expect(input.value).toBe("Hi");
        await press(input, "Escape");
        expect(panel.open).toBe(false);
        expect(document.activeElement.id).toBe("toggle");
    });
    it("closes only the message that nothing was found", async () => {
        fetch.mockImplementation(async () => answer([]));
        const { input, panel } = await mount(field, false);
        await searchFor(input, "Hi");
        expect(input.getAttribute("aria-expanded")).toBe("true");
        await press(input, "Escape");
        expect(input.getAttribute("aria-expanded")).toBe("false");
        expect(panel.open).toBe(true);
    });
    it("stops a running search, whose late answer opens nothing", async () => {
        let finish;
        fetch.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
        const { input, list, panel } = await mount(field, false);
        await searchFor(input, "Hi");
        await press(input, "Escape");
        finish(answer(hits));
        await tick();
        expect(shown(list)).toBe(false);
        expect(panel.open).toBe(true);
    });
    it("closes the panel at once while the list is closed", async () => {
        const { input, panel } = await mount(field);
        // Focusing opened the list; the first Escape is covered above.
        input.blur();
        await tick();
        await press(input, "Escape");
        expect(panel.open).toBe(false);
    });
});

describe.each(FIELDS)("$name note about further hits", (field) => {
    const note = () => document.querySelector("[data-filter-autocomplete-more]");
    it("appears with a cut hit list, outside the list, and leaves with the next complete answer", async () => {
        const { input, list } = await mount(field, false);
        await searchFor(input, "Hi");
        expect(shown(note())).toBe(false);

        fetch.mockImplementation(async () => answer(hits, true));
        await searchFor(input, "H");
        expect(shown(note())).toBe(true);
        expect(note().textContent).toBe("Weitere Treffer vorhanden, bitte die Suche verfeinern.");
        expect(list.contains(note())).toBe(false);
        expect(list.querySelectorAll('[role="option"]')).toHaveLength(hits.length);

        fetch.mockImplementation(async () => answer(hits));
        await searchFor(input, "Hit");
        expect(shown(list)).toBe(true);
        expect(shown(note())).toBe(false);
    });
    it("is written into a status region that exists before the search", async () => {
        const { input } = await mount(field, false);
        const region = note().closest('[role="status"]');
        expect(region).not.toBeNull();
        expect(shown(region)).toBe(true);
        fetch.mockImplementation(async () => answer(hits, true));
        await searchFor(input, "Hi");
        expect(note().closest('[role="status"]')).toBe(region);
        expect(shown(note())).toBe(true);
    });
    it("disappears with the hit list on Escape and after a choice", async () => {
        fetch.mockImplementation(async () => answer(hits, true));
        const { input } = await mount(field, false);
        await searchFor(input, "Hi");
        await press(input, "Escape");
        expect(shown(note())).toBe(false);
        await searchFor(input, "Hit");
        expect(shown(note())).toBe(true);
        await press(input, "ArrowDown");
        await press(input, "Enter");
        expect(requests).toEqual(["a"]);
        expect(shown(note())).toBe(false);
    });
    it("ignores the header of an answer that a newer search has replaced", async () => {
        const pending = [];
        const { input } = await mount(field, false);
        fetch.mockImplementation(() => new Promise((resolve) => pending.push(resolve)));
        await searchFor(input, "Hi");
        await searchFor(input, "Hit");
        expect(pending).toHaveLength(2);
        pending[1](answer(hits));
        await tick();
        pending[0](answer(hits, true));
        await tick();
        expect(shown(note())).toBe(false);
    });
});
