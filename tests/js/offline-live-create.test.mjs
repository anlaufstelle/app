import { beforeAll, expect, it, vi } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-live-create.js");
});

it("keeps a warm task form and focus when local storage fails, then queues it once", async () => {
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    document.body.innerHTML = `<form data-live-offline-create="workitem" data-local-saved="Saved"
            data-local-error="Retry" data-local-confirmed="Confirmed">
        <input name="title" value="Draft tasks">
        <button type="submit">Save</button>
        <p hidden role="status" data-live-offline-status></p>
    </form>`;
    const form = document.querySelector("form");
    const button = form.querySelector("button");
    const message = form.querySelector("p");
    const markWorkItemNew = vi.fn().mockRejectedValueOnce(new Error("QuotaExceededError")).mockResolvedValue({pk: "queued-task"});
    window.offlineEdit = { markWorkItemNew };
    button.focus();

    function submit() {
        const event = new Event("submit", {bubbles: true, cancelable: true});
        form.dispatchEvent(event);
        expect(event.defaultPrevented).toBe(true);
    }
    submit();
    await vi.waitFor(() => expect(message.textContent).toBe("Retry"));
    expect(document.activeElement).toBe(button);
    expect(form.querySelector("input").value).toBe("Draft tasks");
    submit();
    await vi.waitFor(() => expect(message.textContent).toBe("Saved"));
    expect(markWorkItemNew).toHaveBeenLastCalledWith("", {title: "Draft tasks"});
    submit();
    expect(markWorkItemNew).toHaveBeenCalledTimes(2);
    window.dispatchEvent(new CustomEvent("offline-write-result", {detail: {
        pk: "other-task", status: "synced",
    }}));
    expect(message.textContent).toBe("Saved");
    window.dispatchEvent(new CustomEvent("offline-write-result", {detail: {
        pk: "queued-task", status: "synced",
    }}));
    expect(message.textContent).toBe("Confirmed");
});
