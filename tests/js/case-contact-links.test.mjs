import { beforeAll, beforeEach, describe, expect, it } from "vitest";

// Refs #3206: the contact row itself is replaced when the case contacts are refreshed.
const components = {};
beforeAll(async () => {
    window.Alpine = { data: (name, factory) => { components[name] = factory; } };
    await import("../../src/static/js/alpine/dashboards.js");
    document.dispatchEvent(new Event("alpine:init"));
});

const FORM = `
<form>
    <select name="episode_id"><option>Episode</option></select>
    <select name="goal_id">
        <option value="">None</option><option value="A" selected>A</option>
        <option value="B">B</option><option value="C">C</option>
    </select>
    <label><select name="milestone_id">
        <option value="">None</option>
        <option data-goal="A" value="a">One</option>
        <option data-goal="A" value="aa" selected>Two</option>
        <option data-goal="B" value="b">Three</option>
    </select></label>
    <a href="/case/">Cancel</a>
</form>`;

describe("the case contact assignment", () => {
    let root;
    let component;
    let menu;
    let slot;
    beforeEach(() => {
        document.body.innerHTML = `<div>
            <a data-assign-contact href="/assign/">Assign</a>
            <details><summary>Actions</summary><a href="/assign/">Edit</a></details>
            <div data-contact-editor></div>
        </div>`;
        root = document.body.firstElementChild;
        menu = root.querySelector("details");
        slot = root.querySelector("[data-contact-editor]");
        component = { ...components.caseContact(), $root: root, $nextTick: callback => callback() };
        component.init();
    });

    it("closes on Escape and returns focus only when that menu was open", () => {
        const assign = root.querySelector("[data-assign-contact]");
        assign.focus();
        component.closeWithFocus();
        expect(document.activeElement).toBe(assign);
        menu.open = true;
        component.closeWithFocus();
        expect(menu.open).toBe(false);
        expect(document.activeElement).toBe(menu.querySelector("summary"));
    });

    it("leaves focus with an outside target when dismissing the menu", () => {
        const link = root.querySelector("a");
        menu.open = true;
        link.focus();
        component.closeMenu();
        expect(menu.open).toBe(false);
        expect(document.activeElement).toBe(link);
    });

    it.each([true, false])("restores the trigger after cancelling with a direct link: %s", direct => {
        if (!direct) root.querySelector("[data-assign-contact]").remove();
        menu.open = !direct;
        slot.innerHTML = FORM;
        component.editorLoaded();
        expect(menu.open).toBe(false);
        expect(component.editing).toBe(true);
        expect(document.activeElement).toBe(slot.querySelector("select"));
        component.cancelEditor();
        expect(component.editing).toBe(false);
        expect(slot.childElementCount).toBe(0);
        expect(document.activeElement).toBe(root.querySelector(direct ? "[data-assign-contact]" : "summary"));
    });
});

describe("the milestone options", () => {
    let form;
    let component;
    let goal;
    let steps;
    beforeEach(() => {
        document.body.innerHTML = FORM;
        form = document.querySelector("form");
        component = { ...components.contactAssignment(), $root: form };
        goal = form.querySelector("[name=goal_id]");
        steps = form.querySelector("[name=milestone_id]");
    });

    it("shows only the current milestones and keeps the existing selection on load", () => {
        component.init();
        expect(Array.from(steps.options, option => option.value)).toEqual(["", "a", "aa"]);
        expect(steps.value).toBe("aa");
        expect(steps.closest("label").hidden).toBe(false);
        expect(steps.disabled).toBe(false);
    });

    it("keeps valid draft choices and drops a deleted milestone after a goal swap", () => {
        component.init();
        goal.value = "B";
        component.changeGoal();
        steps.value = "b";
        const cards = document.createElement("div");
        cards.innerHTML = '<div data-goal-card><span data-goal-title="B">Changed</span><span data-milestone-title="b">Step</span></div>';
        component.refreshGoals(cards.querySelectorAll("[data-goal-card]"));
        expect(goal.value).toBe("B");
        expect(goal.selectedOptions[0].textContent).toBe("Changed");
        expect(steps.value).toBe("b");
        expect(steps.selectedOptions[0].textContent).toBe("Step");
        cards.querySelector("[data-milestone-title]").remove();
        component.refreshGoals(cards.querySelectorAll("[data-goal-card]"));
        expect(steps.disabled).toBe(true);
        expect(steps.value).toBe("");
    });

    it("resets the selection when switching goals in either direction", () => {
        component.init();
        goal.value = "B";
        component.changeGoal();
        expect(steps.value).toBe("");
        expect(Array.from(steps.options, option => option.value)).toEqual(["", "b"]);
        steps.value = "b";
        goal.value = "A";
        component.changeGoal();
        expect(steps.value).toBe("");
        expect(Array.from(steps.options, option => option.value)).toEqual(["", "a", "aa"]);
    });

    it.each(["", "C"])("omits a milestone for a goal without choices: %s", value => {
        component.init();
        goal.value = value;
        component.changeGoal();
        expect(steps.closest("label").hidden).toBe(true);
        expect(steps.disabled).toBe(true);
        expect(new FormData(form).has("milestone_id")).toBe(false);
        goal.value = "B";
        component.changeGoal();
        expect(steps.disabled).toBe(false);
        expect(steps.closest("label").hidden).toBe(false);
        expect(steps.value).toBe("");
    });

    it("does not need either selector when only episodes are available", () => {
        goal.remove();
        steps.remove();
        expect(() => component.init()).not.toThrow();
    });
});
