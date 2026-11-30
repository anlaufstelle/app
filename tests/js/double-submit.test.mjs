import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/double-submit.js");
});
beforeEach(() => vi.useFakeTimers());
afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    document.body.innerHTML = "";
});
function form(attributes = "") {
    document.body.innerHTML = `<form ${attributes}><button type="submit" name="format" value="csv">CSV</button><button type="submit" name="format" value="pdf">PDF</button><button type="submit" disabled>Unavailable</button></form>`;
    return document.querySelector("form");
}
function submit(target) {
    const event = new Event("submit", { bubbles: true, cancelable: true });
    target.dispatchEvent(event);
    return event;
}
it("releases download buttons after a short duplicate-click guard", () => {
    const target = form("data-download-form");
    expect(submit(target).defaultPrevented).toBe(false);
    expect(target.querySelector("button").disabled).toBe(false);
    expect(submit(target).defaultPrevented).toBe(true);
    vi.advanceTimersByTime(0);
    expect(target.querySelector("button").disabled).toBe(true);
    vi.advanceTimersByTime(4999);
    expect(target.querySelector("button").disabled).toBe(true);
    expect(submit(target).defaultPrevented).toBe(true);
    vi.advanceTimersByTime(1);
    expect(target.querySelector("button").disabled).toBe(false);
    expect(target.querySelectorAll("button")[1].disabled).toBe(false);
    expect(target.querySelectorAll("button")[2].disabled).toBe(true);
    expect(submit(target).defaultPrevented).toBe(false);
});
it("keeps regular forms locked until pageshow", () => {
    const target = form();
    submit(target);
    vi.advanceTimersByTime(5000);
    expect(submit(target).defaultPrevented).toBe(true);
    window.dispatchEvent(new Event("pageshow"));
    expect(submit(target).defaultPrevented).toBe(false);
});
it("releases submissions cancelled by a target listener", () => {
    const target = form("data-download-form");
    target.addEventListener("submit", (event) => event.preventDefault(), { once: true });
    submit(target);
    vi.advanceTimersByTime(0);
    expect(target.querySelector("button").disabled).toBe(false);
    expect(submit(target).defaultPrevented).toBe(false);
});
it("leaves HTMX forms to their own lifecycle", () => {
    const target = form('hx-get="/export/" data-download-form');
    submit(target);
    vi.advanceTimersByTime(1000);
    expect(target.dataset.submitting).toBeUndefined();
    expect(submit(target).defaultPrevented).toBe(false);
});
it("allows a native dialog form to close more than once", () => {
    const target = form('method="dialog"');
    expect(submit(target).defaultPrevented).toBe(false);
    vi.advanceTimersByTime(0);
    expect(target.querySelector("button").disabled).toBe(false);
    expect(submit(target).defaultPrevented).toBe(false);
});
it("does not lock a regular form submitted by a dialog button", () => {
    document.body.innerHTML =
        '<form method="post"><button type="submit" id="cancel" formmethod="dialog">Cancel</button><button type="submit" id="save">Save</button></form>';
    const target = document.querySelector("form");
    const cancel = document.getElementById("cancel");
    const save = document.getElementById("save");
    const withSubmitter = (submitter) => {
        const event = new Event("submit", { bubbles: true, cancelable: true });
        Object.defineProperty(event, "submitter", { value: submitter });
        target.dispatchEvent(event);
        return event;
    };
    expect(withSubmitter(cancel).defaultPrevented).toBe(false);
    vi.advanceTimersByTime(0);
    expect(target.dataset.submitting).toBeUndefined();
    expect(cancel.disabled).toBe(false);
    expect(withSubmitter(cancel).defaultPrevented).toBe(false);
    // A regular button of the same form is still guarded against double submits.
    expect(withSubmitter(save).defaultPrevented).toBe(false);
    expect(target.dataset.submitting).toBe("1");
    expect(withSubmitter(save).defaultPrevented).toBe(true);
});
