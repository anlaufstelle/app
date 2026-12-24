import { readFileSync } from "node:fs";
import { beforeEach, expect, it, vi } from "vitest";

let form, picker, fields, dialog, xhr;

// The loading and error lines come from the real partial, so the test sees its live region.
const statusPartial = readFileSync("src/templates/core/partials/_type_switch_status.html", "utf8")
    .replace(/{% load i18n %}/, "")
    .replace(/{% trans (["'])(.*?)\1 %}/g, "$2");

const nextFields = (body) => `<div data-loaded-document-type="b">${body}</div>`;
const field = (slug, control, label = slug) =>
    `<div data-field-slug="${slug}" data-field-label="${label}">${control}</div>`;

function mount(content, { submitted = false, formAttributes = "", loaded = "a", buttons = '<button type="submit">Save</button>' } = {}) {
    document.body.innerHTML = `
        <form ${formAttributes}>
            <select name="document_type" hx-target="#dynamic-fields">
                <option value="">Choose</option>
                <option value="a" ${loaded === "a" ? "selected" : ""}>A</option>
                <option value="b">B</option>
            </select>
            <section id="dynamic-fields"><div data-loaded-document-type="${loaded}" ${submitted ? "data-submitted-values" : ""}>${content}</div></section>
            ${statusPartial}
            ${buttons}
        </form>
        <dialog id="document-type-switch"><ul id="document-type-switch-fields"></ul></dialog>`;
    form = document.querySelector("form");
    picker = form.elements.document_type;
    fields = document.querySelector("#dynamic-fields");
    dialog = document.querySelector("dialog");
    dialog.showModal = vi.fn();
    new Function(readFileSync("src/static/js/document-type-switch.js", "utf8"))();
}

function start(status = 200) {
    picker.value = "b";
    xhr = { status };
    picker.dispatchEvent(new CustomEvent("htmx:beforeRequest", { detail: { xhr } }));
}

function receive(serverResponse, successful = xhr.status === 200) {
    const detail = { xhr, serverResponse, shouldSwap: successful };
    fields.dispatchEvent(new CustomEvent("htmx:beforeSwap", { detail }));
    if (detail.shouldSwap) window.htmx.swap(fields, serverResponse);
    picker.dispatchEvent(new CustomEvent("htmx:afterRequest", { detail: { xhr, successful } }));
}

function submitAllowed() {
    return form.dispatchEvent(new Event("submit", { cancelable: true }));
}

beforeEach(() => {
    window.htmx = {
        trigger: vi.fn(),
        swap: vi.fn((target, html) => {
            target.innerHTML = html;
            target.dispatchEvent(new CustomEvent("htmx:afterSwap"));
        }),
    };
});

it("keeps common edits, reports lost values, and waits for explicit confirmation", () => {
    mount(field("common", '<input name="common" value="Default">') +
          field("lost", '<textarea name="lost"></textarea>', "Removed field"));
    form.elements.common.value = "Edited";
    form.elements.lost.value = "Keep until confirmed";
    start();
    expect(submitAllowed()).toBe(false);
    receive(nextFields(field("common", '<input name="common" value="Default">')));
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.textContent).toBe("Removed field");
    expect(form.elements.lost.value).toBe("Keep until confirmed");
    expect(submitAllowed()).toBe(false);

    dialog.returnValue = "change";
    dialog.dispatchEvent(new Event("close"));
    expect(form.elements.common.value).toBe("Edited");
    expect(form.elements.lost).toBeUndefined();
    expect(document.activeElement).toBe(picker);
    expect(submitAllowed()).toBe(true);
});

it("keeps the previous type and fields on a dismissed dialog", () => {
    mount(field("lost", '<input name="lost" value="Rejected save">', "Previously entered"), { submitted: true });
    start();
    receive(nextFields(""));
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.textContent).toBe("Previously entered");
    dialog.returnValue = "";
    dialog.dispatchEvent(new Event("close"));
    expect(picker.value).toBe("a");
    expect(form.elements.lost.value).toBe("Rejected save");
    expect(document.activeElement).toBe(picker);
});

it("skips unchanged defaults and keeps the edited date and time transports", () => {
    mount(field("default_date", '<input name="default_date" type="hidden" data-app-date-transport="true" data-app-date-kind="date" data-app-date-step-base="2026-11-29" value="2026-11-29">') +
          field("common_time", '<input name="common_time" type="hidden" data-app-date-transport="true" data-app-date-kind="time" data-app-date-step-base="09:00" value="09:00">'));
    form.elements.common_time.value = "15:47";
    start();
    receive(nextFields(field("common_time", '<input type="time" name="common_time">')));
    expect(dialog.showModal).not.toHaveBeenCalled();
    expect(form.elements.common_time.value).toBe("15:47");
});

it("keeps every checked option across a swap", () => {
    const choices = field("options", '<input type="checkbox" name="options" value="one"><input type="checkbox" name="options" value="two">');
    mount(choices);
    for (const option of form.querySelectorAll('input[name="options"]')) option.checked = true;
    start();
    receive(nextFields(choices));
    expect([...form.querySelectorAll('input[name="options"]:checked')].map(option => option.value)).toEqual(["one", "two"]);
});

it("keeps data and blocks submit after an error, then offers retry", () => {
    mount(field("common", '<input name="common" value="Original">'));
    form.elements.common.value = "Edited";
    start(500);
    receive("");
    expect(form.elements.common.value).toBe("Edited");
    expect(form.querySelector("[data-type-switch-error]").hidden).toBe(false);
    expect(submitAllowed()).toBe(false);
    form.querySelector("[data-type-switch-retry]").click();
    expect(window.htmx.trigger).toHaveBeenCalledWith(picker, "change");
    start();
    receive(nextFields(field("common", '<input name="common">')));
    expect(form.elements.common.value).toBe("Edited");
    expect(form.querySelector("[data-type-switch-error]").hidden).toBe(true);
    expect(submitAllowed()).toBe(true);
});


it("moves the chosen files to the shared file input", () => {
    const fileField = field("files", '<input name="files" type="file" multiple>');
    mount(fileField);
    const selected = [new File(["example"], "example.pdf", { type: "application/pdf" })];
    Object.defineProperty(form.elements.files, "files", { value: selected });
    window.htmx.swap.mockImplementation((target, html) => {
        target.innerHTML = html;
        Object.defineProperty(form.elements.files, "files", { writable: true, value: [] });
        target.dispatchEvent(new CustomEvent("htmx:afterSwap"));
    });
    start();
    receive(nextFields(fileField));
    expect(dialog.showModal).not.toHaveBeenCalled();
    expect(form.elements.files.files).toBe(selected);
});

it("makes an empty success response retryable without replacing the old fields", () => {
    mount(field("common", '<input name="common" value="Original">'));
    start(204);
    receive("", true);
    expect(form.elements.common.value).toBe("Original");
    expect(form.querySelector("[data-type-switch-error]").hidden).toBe(false);
    expect(submitAllowed()).toBe(false);
});

it("counts values carried over by the series entry as input", () => {
    const carried = field("carried", '<input name="carried" value="From the last contact">', "Carried field");
    mount(carried, { formAttributes: "data-autosave-server-prefilled" });
    start();
    receive(nextFields(""));
    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.textContent).toBe("Carried field");
    dialog.returnValue = "";
    dialog.dispatchEvent(new Event("close"));
    expect(picker.value).toBe("a");
    expect(form.elements.carried.value).toBe("From the last contact");
});

it("does not count the same untouched value as input without a server prefill", () => {
    mount(field("carried", '<input name="carried" value="Template default">', "Carried field"));
    start();
    receive(nextFields(""));
    expect(dialog.showModal).not.toHaveBeenCalled();
    expect(form.elements.carried).toBeUndefined();
});

// Refs #3043: the create pages lock their save button while the type fields load, like the contact form.
it("locks the marked save button while the type fields load and frees it afterwards", () => {
    mount(field("common", '<input name="common">'), {
        buttons: '<button type="submit" data-type-switch-save>Save</button><button type="submit" id="unmarked">Other</button>',
    });
    const save = form.querySelector("[data-type-switch-save]");
    const unmarked = form.querySelector("#unmarked");
    expect(save.disabled).toBe(false);
    expect(save.hasAttribute("aria-describedby")).toBe(false);

    start();
    expect(save.disabled).toBe(true);
    expect(save.getAttribute("aria-describedby")).toBe("type-switch-loading");
    // A button the switch does not own (the contact form binds its own state) stays untouched.
    expect(unmarked.disabled).toBe(false);
    // The silent refusal stays as the second safeguard.
    expect(submitAllowed()).toBe(false);

    receive(nextFields(field("common", '<input name="common">')));
    expect(save.disabled).toBe(false);
    expect(save.hasAttribute("aria-describedby")).toBe(false);
    expect(submitAllowed()).toBe(true);
});

it("announces the loading in a status region that exists before the request", () => {
    mount(field("common", '<input name="common">'));
    const loading = form.querySelector("[data-type-switch-loading]");
    expect(loading.getAttribute("role")).toBe("status");
    expect(loading.hidden).toBe(false);
    expect(loading.textContent).toBe("");

    start();
    expect(loading.hidden).toBe(false);
    expect(loading.textContent).toBe("Zusatzfelder werden geladen …");

    receive(nextFields(field("common", '<input name="common">')));
    expect(loading.hidden).toBe(false);
    expect(loading.textContent).toBe("");
});

it("frees the save button after a failed load and keeps refusing the stale type", () => {
    mount(field("common", '<input name="common">'), { buttons: '<button type="submit" data-type-switch-save>Save</button>' });
    const save = form.querySelector("[data-type-switch-save]");
    start(500);
    expect(save.disabled).toBe(true);
    receive("");
    expect(save.disabled).toBe(false);
    expect(save.hasAttribute("aria-describedby")).toBe(false);
    expect(form.querySelector("[data-type-switch-error]").hidden).toBe(false);
    expect(submitAllowed()).toBe(false);
});

const articleButtons = `
    <p hidden id="knowledge-type-required" data-article-type-hint>Choose a type first</p>
    <button type="submit" name="action" value="draft" data-article-save>Draft</button>
    <button type="submit" name="action" value="publish" data-article-save>Publish</button>`;

function articleState() {
    const buttons = [...form.querySelectorAll("[data-article-save]")];
    return {
        disabled: buttons.map((button) => button.disabled),
        describedBy: buttons.map((button) => button.getAttribute("aria-describedby")),
        hintHidden: form.querySelector("[data-article-type-hint]").hidden,
    };
}

it("tells why an article without a type cannot be saved", () => {
    mount("", { loaded: "", buttons: articleButtons });
    expect(picker.value).toBe("");
    expect(articleState()).toEqual({
        disabled: [true, true],
        describedBy: ["knowledge-type-required", "knowledge-type-required"],
        hintHidden: false,
    });

    start();
    expect(articleState()).toEqual({
        disabled: [true, true],
        describedBy: ["type-switch-loading", "type-switch-loading"],
        hintHidden: true,
    });

    receive(nextFields(""));
    expect(articleState()).toEqual({ disabled: [false, false], describedBy: [null, null], hintHidden: true });
});

it("shows no type hint when a type is preselected", () => {
    mount("", { loaded: "a", buttons: articleButtons });
    expect(articleState()).toEqual({ disabled: [false, false], describedBy: [null, null], hintHidden: true });
});

it("frees the article buttons after a failed load and keeps refusing the stale type", () => {
    mount("", { loaded: "a", buttons: articleButtons });
    start(500);
    expect(articleState().disabled).toEqual([true, true]);
    receive("");
    expect(articleState()).toEqual({ disabled: [false, false], describedBy: [null, null], hintHidden: true });
    expect(form.querySelector("[data-type-switch-error]").hidden).toBe(false);
    expect(submitAllowed()).toBe(false);
});

it("lists a removed field with an open question as lost, but not one the person agreed to lose", () => {
    // Refs #3386: the question stands inside the fields of the old type and goes away with them.
    const removed = (slug, agreed) =>
        `<div data-removed-field="${slug}" data-removed-label="Label ${slug}">
            <input type="hidden" name="${slug}" value="entered" data-removed-value>
            <input type="checkbox" name="_discarded_fields" value="${slug}"${agreed ? " checked" : ""}>
        </div>`;
    mount(field("common", '<input name="common" value="Default">') + removed("open", false) + removed("agreed", true), {
        submitted: true,
    });
    start();
    receive(nextFields(field("common", '<input name="common" value="Default">')));

    expect(dialog.showModal).toHaveBeenCalledOnce();
    expect(dialog.textContent).toContain("Label open");
    expect(dialog.textContent).not.toContain("Label agreed");
    expect(form.elements.open.value).toBe("entered");
});

it("changes the type without a question once every loss is agreed to", () => {
    mount(`<div data-removed-field="gone" data-removed-label="Gone">
        <input type="checkbox" name="_discarded_fields" value="gone" checked></div>`, { submitted: true });
    start();
    receive(nextFields(field("common", '<input name="common" value="">')));

    expect(dialog.showModal).not.toHaveBeenCalled();
    expect(form.elements.common).toBeDefined();
});
