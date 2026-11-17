import { beforeAll, beforeEach, expect, it, vi } from "vitest";

beforeAll(async () => {
  await import("../../src/static/js/field-filters.js");
});

beforeEach(() => {
  document.body.innerHTML = `<form id="event-filters">
    <input name="q" id="event-q" value="sent">
    <select name="created_by"><option value="">All</option><option value="7">Emma</option></select>
    <input name="f.secret" value="sent-secret">
    <details id="event-more-filters" data-filter-panel-state><summary>More</summary></details>
    <button type="button" data-filter-clear="event-q">Clear</button>
  </form><div id="event-table"></div>`;
});

function receive(markup) {
  const fragment = document.createDocumentFragment();
  const holder = document.createElement("div");
  holder.innerHTML = markup;
  fragment.append(...holder.childNodes);
  const form = document.getElementById("event-filters");
  form.dispatchEvent(new CustomEvent("htmx:oobBeforeSwap", {
    bubbles: true, detail: { target: form, fragment },
  }));
  return fragment;
}

it("keeps edits made while the type response is in flight without restoring removed fields", () => {
  const form = document.getElementById("event-filters");
  form.dispatchEvent(new CustomEvent("htmx:beforeRequest", {
    bubbles: true, detail: { elt: form, target: document.getElementById("event-table") },
  }));
  form.elements.created_by.value = "7";
  form.elements.q.value = "typed later";
  form.elements["f.secret"].value = "not allowed any more";
  const fragment = receive(`<form id="event-filters">
    <input name="q" value="sent">
    <select name="created_by"><option value="">All</option><option value="7">Emma</option></select>
  </form>`);
  expect(fragment.querySelector('[name="created_by"]').value).toBe("7");
  expect(fragment.querySelector('[name="q"]').value).toBe("typed later");
  expect(fragment.querySelector('[name="f.secret"]')).toBeNull();
});

it("retains the open disclosure state but accepts server normalization of unchanged controls", () => {
  const form = document.getElementById("event-filters");
  form.dispatchEvent(new CustomEvent("htmx:beforeRequest", {
    bubbles: true, detail: { elt: form, target: document.getElementById("event-table") },
  }));
  form.querySelector("details").open = true;
  const fragment = receive(`<form id="event-filters"><input name="q" value="normalized">
    <details id="event-more-filters" data-filter-panel-state></details></form>`);
  expect(fragment.querySelector("details").open).toBe(true);
  expect(fragment.querySelector('[name="q"]').value).toBe("normalized");
});

it("clears and submits once with keyboard focus returned to the search field", () => {
  const form = document.getElementById("event-filters");
  form.requestSubmit = vi.fn();
  form.querySelector("button").click();
  expect(form.elements.q.value).toBe("");
  expect(document.activeElement).toBe(form.elements.q);
  expect(form.requestSubmit).toHaveBeenCalledOnce();
});
