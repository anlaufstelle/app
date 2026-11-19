import { beforeAll, beforeEach, expect, it, vi } from "vitest";

let factory;
let selection;

beforeAll(async () => {
  vi.stubGlobal("Alpine", { data: (name, create) => { if (name === "listBulkSelect") factory = create; } });
  await import("../../src/static/js/alpine/dashboards.js");
  document.dispatchEvent(new Event("alpine:init"));
});

beforeEach(() => {
  document.body.innerHTML = `<div data-list-frame><button id="filter-toggle" data-filter-panel-toggle></button><div data-list-bulk-region>
    <input type="checkbox" data-list-bulk-master>
    <input type="checkbox" data-list-bulk-master id="phone-master">
    <input type="checkbox" data-list-bulk-item value="a">
    <input type="checkbox" data-list-bulk-item value="b">
    <input type="checkbox" data-list-bulk-item value="a" data-visible="false">
    <input type="checkbox" data-list-bulk-item value="hidden" data-visible="false">
    <input type="checkbox" data-list-bulk-item value="forbidden" disabled>
  </div></div>`;
  document.querySelectorAll("[data-list-bulk-item]").forEach((box) => {
    box.getClientRects = () => box.dataset.visible === "false" ? [] : [{}];
  });
  selection = factory();
  selection.$el = document.querySelector("[data-list-bulk-region]");
  selection.init();
});

it("selects this visible page, synchronizes mobile duplicates and excludes hidden/forbidden records", () => {
  const master = document.querySelector("[data-list-bulk-master]");
  master.checked = true;
  selection.toggleAll({ target: master });
  expect(selection.selected).toEqual(["a", "b"]);
  // Refs #2946: the header master and the one above the phone cards stay in step.
  expect(document.getElementById("phone-master").checked).toBe(true);
  expect(selection.selectionCount).toBe(2);
  expect(document.querySelector('[value="a"][data-visible="false"]').checked).toBe(true);
  expect(document.querySelector('[value="hidden"]').checked).toBe(false);
  expect(document.querySelector('[value="forbidden"]').checked).toBe(false);
});

it("keeps the master mixed when only one record is selected and clears every representation", () => {
  document.querySelector('[value="a"]').checked = true;
  selection.syncSelection();
  expect(document.querySelector("[data-list-bulk-master]").indeterminate).toBe(true);
  expect(selection.nothingSelected).toBe(false);
  selection.clear();
  expect(selection.selectionCount).toBe(0);
  expect(selection.nothingSelected).toBe(true);
  expect(Array.from(document.querySelectorAll("input")).some((box) => box.checked)).toBe(false);
  // Refs #2946: the selection bar disappears, focus moves to a control that stays.
  expect(document.activeElement.id).toBe("filter-toggle");
});
