import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// Refs #3204: goal cards open and close their panels, keep open panels and drafts
// across a successful HTMX swap and return the focus to the control that was used.
const factories = {};
beforeAll(async () => {
    window.Alpine = {
        data: (name, factory) => { factories[name] = factory; },
        $data: (element) => element.component,
    };
    await import("../../src/static/js/alpine/dashboards.js");
    document.dispatchEvent(new Event("alpine:init"));
});

const SECTION = `
    <form id="goal-new-form" hidden data-focus-first data-focus-after="goal-new-trigger" hx-post="/goal/new">
        <input name="title" required><button type="submit">Add</button>
        <button type="button" data-disclosure-cancel="goal-new-form">Cancel</button></form>
    <div class="card">
        <div id="goal-1-head">
            <form hx-post="/status/1" data-focus-after="goal-1-check"><button id="goal-1-check" type="submit">S</button></form>
            <button id="goal-1-toggle" type="button" data-disclosure aria-expanded="true" aria-controls="goal-1-body">T</button>
        </div>
        <form id="goal-1-edit" hidden data-focus-first data-replaces="goal-1-head" data-group="goal-1"
              data-focus-after="goal-1-edit-trigger" hx-post="/edit/1">
            <input name="title" value="Saved" required><textarea name="description">Saved body</textarea>
            <button type="submit">Save</button><button type="button" data-disclosure-cancel="goal-1-edit">Cancel</button></form>
        <div id="goal-1-body">
            <ul><li>
                <form hx-post="/milestone/toggle/1" data-focus-after="milestone-1-check"><button id="milestone-1-check" type="submit">C</button></form>
                <button id="milestone-1-toggle" type="button" data-disclosure aria-expanded="false" aria-controls="milestone-1-body">M</button>
                <div id="milestone-1-body" hidden>
                    <div id="milestone-1-actions">
                        <button id="milestone-1-delete-trigger" type="button" data-disclosure aria-expanded="false" aria-controls="milestone-1-delete">Delete</button>
                        <button id="milestone-1-edit-trigger" type="button" data-disclosure aria-expanded="false" aria-controls="milestone-1-edit">Edit</button>
                    </div>
                    <div id="milestone-1-delete" hidden data-focus-first data-replaces="milestone-1-actions" data-group="goal-1">
                        <button type="submit">Confirm</button>
                    </div>
                    <form id="milestone-1-edit" hidden data-focus-first data-replaces="milestone-1-actions" data-group="goal-1"
                          data-focus-after="milestone-1-edit-trigger" hx-post="/milestone/edit/1">
                        <input type="hidden" name="expected_form_state" value="TOKEN">
                        <input name="title" value="Step" required>
                        <button type="submit">Save</button><button type="button" data-disclosure-cancel="milestone-1-edit">Cancel</button></form>
                </div>
            </li></ul>
            <button id="goal-1-milestone-trigger" type="button" data-disclosure aria-expanded="false" aria-controls="goal-1-milestone-form">+ M</button>
            <button id="goal-1-contact-trigger" type="button" data-disclosure aria-expanded="false" aria-controls="goal-1-contact-form">+ C</button>
            <button id="goal-1-edit-trigger" type="button" data-disclosure aria-expanded="false" aria-controls="goal-1-edit">Edit</button>
            <form id="goal-1-milestone-form" hidden data-focus-first data-focus-after="goal-1-milestone-trigger" hx-post="/milestone/new/1">
                <input name="title" required><button type="submit">Add</button>
                <button type="button" data-disclosure-cancel="goal-1-milestone-form">Cancel</button></form>
            <form id="goal-1-contact-form" hidden data-focus-first method="post" action="/contact-link">
                <select name="event_id"><option value="">Choose a contact</option><option value="11">Contact</option></select>
                <select name="milestone_id"><option value="">No milestone</option><option value="12">Milestone</option></select>
            </form>
        </div>
    </div>`;

function section(token = "TOKEN") {
    const root = document.createElement("div");
    root.id = "goals-section";
    root.tabIndex = -1;
    root.dataset.emptyTitleMessage = "The title must not be empty.";
    root.innerHTML = SECTION.replace("TOKEN", token);
    return root;
}

function page() {
    const region = document.createElement("section");
    region.setAttribute("x-data", "collapsibleGroup");
    region.component = { open: true };
    const trigger = document.createElement("button");
    trigger.id = "goal-new-trigger";
    trigger.type = "button";
    trigger.setAttribute("data-disclosure", "");
    trigger.setAttribute("aria-expanded", "false");
    trigger.setAttribute("aria-controls", "goal-new-form");
    const root = section();
    region.append(trigger, root);
    document.body.append(region);
    const component = factories.goalsSection();
    component.$el = root;
    return { region, trigger, root, component };
}

const click = (component, element) => component.onClick({ target: element });
const $ = (id) => document.getElementById(id);

function swap(component, root, form, replacement = section()) {
    const xhr = { status: 200 };
    component.preserveDrafts({ detail: { target: root, shouldSwap: true, isError: false, xhr, requestConfig: { elt: form } } });
    root.replaceWith(replacement);
    document.dispatchEvent(new CustomEvent("htmx:afterSettle", { detail: { target: replacement, xhr } }));
    return replacement;
}

beforeEach(() => { document.body.replaceChildren(); });

describe("goal panels", () => {
    it("opens a form on click, focuses its first field and closes it on a second click", () => {
        const { component } = page();
        click(component, $("goal-1-milestone-trigger"));
        expect($("goal-1-milestone-form").hidden).toBe(false);
        expect($("goal-1-milestone-trigger").getAttribute("aria-expanded")).toBe("true");
        expect(document.activeElement).toBe($("goal-1-milestone-form").querySelector('input[name="title"]'));
        click(component, $("goal-1-milestone-trigger"));
        expect($("goal-1-milestone-form").hidden).toBe(true);
        expect($("goal-1-milestone-trigger").getAttribute("aria-expanded")).toBe("false");
    });

    it("folds a card body without moving the focus", () => {
        const { component } = page();
        $("goal-1-toggle").focus();
        click(component, $("goal-1-toggle"));
        expect($("goal-1-body").hidden).toBe(true);
        expect($("goal-1-toggle").getAttribute("aria-expanded")).toBe("false");
        expect(document.activeElement).toBe($("goal-1-toggle"));
    });

    it("lets several add forms stay open but only one editor per goal", () => {
        const { component } = page();
        click(component, $("goal-1-milestone-trigger"));
        click(component, $("goal-1-edit-trigger"));
        expect($("goal-1-edit").hidden).toBe(false);
        expect($("goal-1-head").hidden).toBe(true);
        click(component, $("milestone-1-toggle"));
        click(component, $("milestone-1-edit-trigger"));
        expect($("milestone-1-edit").hidden).toBe(false);
        expect($("milestone-1-actions").hidden).toBe(true);
        // The goal editor of the same goal closed and its head came back.
        expect($("goal-1-edit").hidden).toBe(true);
        expect($("goal-1-edit-trigger").getAttribute("aria-expanded")).toBe("false");
        expect($("goal-1-head").hidden).toBe(false);
        expect($("goal-1-milestone-form").hidden).toBe(false);
    });

    it("cancels: closes, drops the entries and returns the focus to the opening button", () => {
        const { component } = page();
        click(component, $("goal-1-edit-trigger"));
        const title = $("goal-1-edit").querySelector('input[name="title"]');
        title.value = "Changed";
        click(component, $("goal-1-edit").querySelector("[data-disclosure-cancel]"));
        expect($("goal-1-edit").hidden).toBe(true);
        expect($("goal-1-head").hidden).toBe(false);
        expect(title.value).toBe("Saved");
        expect(document.activeElement).toBe($("goal-1-edit-trigger"));
    });

    it("rejects a title of blanks at the field", () => {
        const { component, root } = page();
        const title = root.querySelector('#goal-new-form input[name="title"]');
        title.value = "   ";
        component.checkTitle({ target: title });
        expect(title.validationMessage).toBe("The title must not be empty.");
        title.value = " Ziel ";
        component.checkTitle({ target: title });
        expect(title.validationMessage).toBe("");
    });
});

describe("new goal from the region head", () => {
    function trigger(region, button) {
        const component = factories.goalCreateTrigger();
        component.$el = button;
        component.$nextTick = (callback) => callback();
        region.component = region.component || { open: true };
        return component;
    }

    it("opens a closed region, then the form, and focuses the title", () => {
        const { region, trigger: button } = page();
        region.component.open = false;
        trigger(region, button).start();
        expect(region.component.open).toBe(true);
        expect($("goal-new-form").hidden).toBe(false);
        expect(button.getAttribute("aria-expanded")).toBe("true");
        expect(document.activeElement).toBe($("goal-new-form").querySelector('input[name="title"]'));
    });

    it("toggles the form in an open region", () => {
        const { region, trigger: button } = page();
        const component = trigger(region, button);
        component.start();
        expect($("goal-new-form").hidden).toBe(false);
        component.start();
        expect($("goal-new-form").hidden).toBe(true);
        expect(button.getAttribute("aria-expanded")).toBe("false");
    });
});

describe("goal drafts across swaps", () => {
    it("keeps open drafts and leaves focus outside an out-of-band goals update", async () => {
        const { component, root, trigger } = page();
        click(component, $("goal-1-edit-trigger"));
        $("goal-1-edit").querySelector("input").value = "Draft";
        trigger.focus();
        const fragment = document.createDocumentFragment();
        fragment.append(section());
        component.preserveDrafts({ detail: { target: root, shouldSwap: true, fragment } });
        root.replaceWith(fragment);
        await Promise.resolve();
        expect($("goal-1-edit").hidden).toBe(false);
        expect($("goal-1-edit").querySelector("input").value).toBe("Draft");
        expect(document.activeElement).toBe(trigger);
    });

    it("updates linked contact titles after edits and milestone deletion", () => {
        const { component, root } = page();
        const label = document.createElement("span");
        label.dataset.contactGoal = "one";
        label.dataset.contactStep = "two";
        label.textContent = "Old goal › Old milestone";
        document.body.append(label);
        const next = section();
        next.insertAdjacentHTML("beforeend", '<div data-goal-card><span data-goal-title="one">Changed</span><span data-milestone-title="two">Next</span></div>');
        swap(component, root, $("goal-1-edit"), next);
        expect(label.textContent).toBe("Changed › Next");
        const updated = section();
        updated.insertAdjacentHTML("beforeend", '<div data-goal-card><span data-goal-title="one">Changed</span></div>');
        swap({ ...component, $el: next }, next, $("milestone-1-delete"), updated);
        expect(label.textContent).toBe("Changed");
    });

    it.each(["/status/1", "/milestone/toggle/1", "/edit/1"])("keeps open panels and other drafts after %s", (action) => {
        const { component, root, trigger } = page();
        click(component, $("goal-1-milestone-trigger"));
        $("goal-1-milestone-form").querySelector("input").value = "New milestone";
        $("goal-new-form").hidden = false;
        $("goal-new-form").querySelector("input").value = "New goal";
        click(component, $("milestone-1-toggle"));
        click(component, $("goal-1-toggle"));
        click(component, $("goal-1-toggle"));
        const form = root.querySelector(`[hx-post="${action}"]`);
        if (action === "/edit/1") click(component, $("goal-1-edit-trigger"));
        const storage = vi.spyOn(Storage.prototype, "setItem");
        const replacement = swap(component, root, form);
        expect(replacement.querySelector('#goal-1-milestone-form input[name="title"]').value).toBe("New milestone");
        expect($("goal-1-milestone-form").hidden).toBe(false);
        expect($("goal-new-form").hidden).toBe(false);
        expect(trigger.getAttribute("aria-expanded")).toBe("true");
        expect($("milestone-1-body").hidden).toBe(false);
        expect($("milestone-1-toggle").getAttribute("aria-expanded")).toBe("true");
        expect($("goal-1-body").hidden).toBe(false);
        // The sent editor closes; the head is back.
        expect($("goal-1-edit").hidden).toBe(true);
        expect($("goal-1-head").hidden).toBe(false);
        expect(document.activeElement).toBe($(form.dataset.focusAfter));
        expect(storage).not.toHaveBeenCalled();
        storage.mockRestore();
    });

    it("keeps a folded card folded", () => {
        const { component, root } = page();
        click(component, $("goal-1-toggle"));
        swap(component, root, root.querySelector('[hx-post="/status/1"]'));
        expect($("goal-1-body").hidden).toBe(true);
        expect($("goal-1-toggle").getAttribute("aria-expanded")).toBe("false");
    });

    it.each([true, false])("keeps valid contact choices across a swap (contact selectable: %s)", (selectable) => {
        const { component, root } = page();
        click(component, $("goal-1-contact-trigger"));
        const contactForm = $("goal-1-contact-form");
        contactForm.elements.event_id.value = "11";
        contactForm.elements.milestone_id.value = "12";
        const replacement = section();
        if (!selectable) replacement.querySelector('option[value="11"]').remove();

        swap(component, root, root.querySelector('[hx-post="/status/1"]'), replacement);

        const freshForm = $("goal-1-contact-form");
        expect(freshForm.hidden).toBe(false);
        expect(freshForm.elements.event_id.value).toBe(selectable ? "11" : "");
        expect(freshForm.elements.milestone_id.value).toBe("12");
    });

    it("closes the sent add form, clears it and focuses its opening button", () => {
        const { component, root, trigger } = page();
        click(component, $("goal-1-milestone-trigger"));
        $("goal-1-milestone-form").querySelector("input").value = "Sent";
        $("goal-new-form").hidden = false;
        trigger.setAttribute("aria-expanded", "true");
        swap(component, root, $("goal-1-milestone-form"));
        expect($("goal-1-milestone-form").hidden).toBe(true);
        expect($("goal-1-milestone-form").querySelector("input").value).toBe("");
        expect($("goal-1-milestone-trigger").getAttribute("aria-expanded")).toBe("false");
        expect($("goal-new-form").hidden).toBe(false);
        expect(document.activeElement).toBe($("goal-1-milestone-trigger"));
    });

    it("keeps the state an open milestone edit was started on", () => {
        const { component, root } = page();
        click(component, $("milestone-1-toggle"));
        click(component, $("milestone-1-edit-trigger"));
        $("milestone-1-edit").querySelector('input[name="title"]').value = "Draft";
        swap(component, root, root.querySelector('[hx-post="/status/1"]'), section("NEWER"));
        const edit = $("milestone-1-edit");
        expect(edit.hidden).toBe(false);
        expect(edit.querySelector('input[name="title"]').value).toBe("Draft");
        expect(edit.querySelector('input[name="expected_form_state"]').value).toBe("TOKEN");
    });

    it("keeps the old state of a draft when another editor closed it", () => {
        const { component, root } = page();
        click(component, $("milestone-1-toggle"));
        click(component, $("milestone-1-edit-trigger"));
        $("milestone-1-edit").elements.title.value = "Draft";
        click(component, $("goal-1-edit-trigger"));

        swap(component, root, root.querySelector('[hx-post="/status/1"]'), section("NEWER"));

        const edit = $("milestone-1-edit");
        expect(edit.hidden).toBe(true);
        expect(edit.elements.title.value).toBe("Draft");
        expect(edit.elements.expected_form_state.value).toBe("TOKEN");
    });

    it("uses the current server state after cancelling a restored draft", () => {
        const { component, root } = page();
        click(component, $("milestone-1-toggle"));
        click(component, $("milestone-1-edit-trigger"));
        $("milestone-1-edit").elements.title.value = "Draft";
        const replacement = section("NEWER");
        replacement.querySelector('#milestone-1-edit input[name="title"]').defaultValue = "Updated step";
        swap(component, root, root.querySelector('[hx-post="/status/1"]'), replacement);

        component.$el = replacement;
        const edit = $("milestone-1-edit");
        expect(edit.elements.expected_form_state.value).toBe("TOKEN");
        click(component, edit.querySelector("[data-disclosure-cancel]"));
        click(component, $("milestone-1-edit-trigger"));

        expect(edit.elements.title.value).toBe("Updated step");
        expect(edit.elements.expected_form_state.value).toBe("NEWER");
    });

    it("revalidates a restored title made of whitespace at the field", () => {
        const { component, root } = page();
        click(component, $("goal-1-milestone-trigger"));
        const title = $("goal-1-milestone-form").elements.title;
        title.value = "   ";
        component.checkTitle({ target: title });
        expect(title.validationMessage).toBe(root.dataset.emptyTitleMessage);

        swap(component, root, root.querySelector('[hx-post="/status/1"]'));

        const freshTitle = $("goal-1-milestone-form").elements.title;
        expect(freshTitle.value).toBe("   ");
        expect(freshTitle.validationMessage).toBe(root.dataset.emptyTitleMessage);
    });

    it("keeps the shared action bar hidden behind an open delete confirmation", () => {
        const { component, root } = page();
        click(component, $("milestone-1-toggle"));
        click(component, $("milestone-1-delete-trigger"));

        swap(component, root, root.querySelector('[hx-post="/status/1"]'));

        expect($("milestone-1-delete").hidden).toBe(false);
        expect($("milestone-1-edit").hidden).toBe(true);
        expect($("milestone-1-actions").hidden).toBe(true);
    });

    it("takes the new state for an edit without a draft", () => {
        const { component, root } = page();
        click(component, $("milestone-1-toggle"));
        click(component, $("milestone-1-edit-trigger"));
        swap(component, root, root.querySelector('[hx-post="/status/1"]'), section("NEWER"));
        expect($("milestone-1-edit").querySelector('input[name="expected_form_state"]').value).toBe("NEWER");
    });

    it.each([409, 400, 500])("does not treat HTTP %s as a success swap", (status) => {
        const { component, root } = page();
        click(component, $("goal-1-edit-trigger"));
        root.querySelector("textarea").value = "Retained";
        const detail = { target: root, shouldSwap: true, isError: true, xhr: { status } };
        component.preserveDrafts({ detail });
        expect(detail.shouldSwap).toBe(false);
        expect(root.querySelector("textarea").value).toBe("Retained");
        expect($("goal-1-edit").hidden).toBe(false);
    });

    it("focuses the section if the control to focus disappeared", () => {
        const { component, root } = page();
        const form = root.querySelector('[hx-post="/milestone/toggle/1"]');
        const replacement = section();
        replacement.querySelector("#milestone-1-check").remove();
        swap(component, root, form, replacement);
        expect(document.activeElement).toBe(replacement);
    });
});
