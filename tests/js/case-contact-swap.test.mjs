import Alpine from "@alpinejs/csp";
import { afterAll, expect, it, vi } from "vitest";

const form = `<form x-data="contactAssignment">
    <select name="episode_id"><option value=""></option><option value="E">Episode</option></select>
    <select name="goal_id" @change="changeGoal">
        <option value="">None</option><option>A</option><option>B</option>
    </select>
    <label><select name="milestone_id">
        <option value="">None</option><option data-goal="A">a</option><option data-goal="B">b</option>
    </select></label>
    <a href="#" data-cancel-contact>Cancel</a>
</form>`;

function row(id, editor = "") {
    return `<div id="case-contact-${id}" x-data="caseContact">
        <a data-assign-contact href="#" x-show="!editing">Assign</a>
        <details><summary>Actions</summary></details>
        <div @htmx:after-settle.camel="editorLoaded" @click="onEditorClick">
            <div id="contact-editor-${id}" data-contact-editor hx-preserve>${editor}</div>
        </div>
    </div>`;
}

afterAll(() => {
    Alpine.stopObservingMutations();
    Alpine.destroyTree(document.body);
    vi.restoreAllMocks();
});

it("keeps the assignment editable and cancellable when another contact is removed and added", async () => {
    // jsdom requires the optional result type that browsers default to ANY_TYPE.
    const evaluate = XPathExpression.prototype.evaluate;
    vi.spyOn(XPathExpression.prototype, "evaluate").mockImplementation(function (node, type = 0, result = null) {
        return evaluate.call(this, node, type, result);
    });
    const { default: htmx } = await import("htmx.org");
    window.Alpine = Alpine;
    await import("../../src/static/js/alpine/dashboards.js");
    document.body.innerHTML = `<div id="case-event-list">${row(1, form)}${row(2)}</div>`;
    Alpine.start();
    const list = document.getElementById("case-event-list");
    const editor = list.querySelector("form");
    const { episode_id: episode, goal_id: goal, milestone_id: step } = editor.elements;
    episode.value = "E";
    goal.value = "B";
    goal.dispatchEvent(new Event("change"));
    step.value = "b";
    for (const html of [row(1), row(1) + row(2)]) {
        htmx.swap(list, html, { swapStyle: "innerHTML", settleDelay: 0 });
        await Alpine.nextTick();
        expect(list.querySelector("form")).toBe(editor);
        expect([episode.value, goal.value, step.value]).toEqual(["E", "B", "b"]);
    }
    goal.value = "A";
    goal.dispatchEvent(new Event("change"));
    expect([...step.options].map(option => option.value)).toEqual(["", "a"]);
    editor.querySelector("a").click();
    await Alpine.nextTick();
    expect(list.querySelector("form")).toBeNull();
    await vi.waitFor(() => expect(document.activeElement).toBe(list.querySelector("[data-assign-contact]")));
    const slot = list.querySelector("[data-contact-editor]");
    htmx.swap(slot, form, { swapStyle: "innerHTML", settleDelay: 0 });
    await Alpine.nextTick();
    expect(document.activeElement).toBe(slot.querySelector("select"));
    expect(Alpine.$data(list.firstElementChild).editing).toBe(true);
});
