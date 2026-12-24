import { beforeAll, expect, it, vi } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/date-input-i18n.js");
    await import("../../src/static/js/offline-form-fields.js");
    await import("../../src/static/js/offline-live-create.js");
});

it("keeps a warm task form and focus when local storage fails, then queues it once", async () => {
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    document.body.innerHTML = `<form data-live-offline-create="workitem" data-local-saved="Saved"
            data-local-error="Retry" data-local-confirmed="Confirmed">
        <input name="title" value="Draft tasks">
        <button type="submit">Save</button>
        <p role="status" data-live-offline-status></p>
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
    expect(form.querySelector("input").closest("[inert]")).toBeNull();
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

it("does not take the list of offered fields into a new entry", async () => {
    // It is transport data of an edit (Refs #3374); in a draft it would be shown and exported.
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    document.body.innerHTML = `<form data-live-offline-create="workitem" data-local-saved="Saved">
        <input name="title" value="Draft">
        <input type="hidden" name="_offered_fields" value="">
        <input type="hidden" name="_offered_fields" value="note">
        <input name="note" value="Text">
        <p role="status" data-live-offline-status></p>
    </form>`;
    const markWorkItemNew = vi.fn().mockResolvedValue({pk: "queued-task"});
    window.offlineEdit = { markWorkItemNew };

    submitForm(document.querySelector("form"));

    await vi.waitFor(() => expect(markWorkItemNew).toHaveBeenCalledTimes(1));
    expect(markWorkItemNew).toHaveBeenCalledWith("", {title: "Draft", note: "Text"});
});

it("records the field types of a task with a document type", async () => {
    // A field can change its type before the transfer (Refs #3350).
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    document.body.innerHTML = `<form data-live-offline-create="workitem" data-local-saved="Saved">
        <input name="title" value="Draft">
        <select name="document_type"><option value="type-1" selected>Request</option></select>
        <input name="short" value="Text"><textarea name="long">Text</textarea>
        <input type="number" name="count" value="05"><input type="date" name="day" value="2026-12-24">
        <input type="time" name="hour" value="14:30"><input type="url" name="address" value="https://example.org/a">
        <input type="checkbox" name="consent" checked><input type="checkbox" name="declined">
        <input type="checkbox" name="topics" value="a" checked><input type="checkbox" name="topics" value="b" checked>
        <select name="one"><option value="a" selected>A</option></select>
        <p role="status" data-live-offline-status></p>
    </form>`;
    const markWorkItemNew = vi.fn().mockResolvedValue({pk: "queued-task"});
    window.offlineEdit = { markWorkItemNew };

    submitForm(document.querySelector("form"));

    await vi.waitFor(() => expect(markWorkItemNew).toHaveBeenCalledTimes(1));
    const [, values] = markWorkItemNew.mock.calls[0];
    expect(values).toMatchObject({consent: "on", topics: ["a", "b"], count: "05"});
    expect(values._field_types).toEqual([
        "title:text", "document_type:select", "short:text", "long:textarea", "count:number", "day:date", "hour:time",
        "address:link", "consent:boolean", "topics:multi_select", "one:select",
    ]);
});

it("records the field types of a contact beside its values", async () => {
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    document.body.innerHTML = `<form data-live-offline-create="event" data-local-saved="Saved">
        <select name="document_type"><option value="type-1" selected>Contact</option></select>
        <input type="datetime-local" name="occurred_at" value="2026-12-24T10:00">
        <textarea name="long">Text</textarea><input type="checkbox" name="consent" checked>
        <input type="hidden" name="gone" value="kept" data-removed-value>
        <p role="status" data-live-offline-status></p>
    </form>`;
    const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
    window.offlineEdit = { markEventNew };

    submitForm(document.querySelector("form"));

    await vi.waitFor(() => expect(markEventNew).toHaveBeenCalledTimes(1));
    const [, , values, options] = markEventNew.mock.calls[0];
    expect(values).toEqual({long: "Text", consent: "on", gone: "kept"});
    expect(options.fieldTypes).toEqual({long: "textarea", consent: "boolean"});
});

function eventForm({timeZone = null, occurredAt}) {
    const zone = timeZone ? ` data-app-timezone="${timeZone}"` : "";
    document.body.innerHTML = `<form data-live-offline-create="event"${zone} data-local-saved="Saved"
            data-local-error="Retry" data-local-time-ambiguous="Pick the hour"
            data-local-time-missing="Hour missing">
        <input name="client" value="">
        <select name="document_type"><option value="dt-1" selected>Contact</option></select>
        <input name="occurred_at" value="${occurredAt}">
        <input name="notes" value="Short visit">
        <p id="live-offline-create-status" role="status" data-live-offline-status></p>
        <template data-live-offline-fold>
            <select name="occurred_at_fold">
                <option value="">Choose</option><option value="0">Summer</option><option value="1">Winter</option>
            </select>
        </template>
        <button type="submit">Save</button>
    </form>`;
    return document.querySelector("form");
}

function submitForm(form) {
    const event = new Event("submit", {bubbles: true, cancelable: true});
    form.dispatchEvent(event);
    return event;
}

it("asks which repeated hour an open contact form means before saving it offline", async () => {
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    const form = eventForm({timeZone: "Europe/Berlin", occurredAt: "2026-10-25T02:30"});
    const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
    window.offlineEdit = { markEventNew };

    expect(submitForm(form).defaultPrevented).toBe(true);
    const fold = form.elements.namedItem("occurred_at_fold");
    expect(fold).not.toBeNull();
    expect(form.querySelector("[data-live-offline-status]").textContent).toBe("Pick the hour");
    expect(markEventNew).not.toHaveBeenCalled();

    fold.value = "1";
    expect(submitForm(form).defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(markEventNew).toHaveBeenCalledTimes(1));
    expect(markEventNew.mock.calls[0][3]).toMatchObject({occurredAt: "2026-10-25T02:30", occurredAtFold: "1"});
});

it("keeps the status region in the tree once a corrected hour clears its message", () => {
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    const form = eventForm({timeZone: "Europe/Berlin", occurredAt: "2026-10-25T02:30"});
    window.offlineEdit = { markEventNew: vi.fn().mockResolvedValue({pk: "queued-contact"}) };
    const status = form.querySelector("[data-live-offline-status]");

    expect(submitForm(form).defaultPrevented).toBe(true);
    expect(status.textContent).toBe("Pick the hour");
    const fold = form.elements.namedItem("occurred_at_fold");
    fold.value = "0";
    fold.dispatchEvent(new Event("change", {bubbles: true}));

    // A region that reappears together with its next message is often not announced.
    expect(status.hidden).toBe(false);
    expect(status.textContent).toBe("");
    expect(fold.hasAttribute("aria-invalid")).toBe(false);
});

it("refuses a skipped hour in an open contact form saved offline", () => {
    Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
    const form = eventForm({timeZone: "Europe/Berlin", occurredAt: "2026-03-29T02:30"});
    const time = form.elements.namedItem("occurred_at");
    time.id = "id_occurred_at";
    time.type = "datetime-local";
    window.appDateFields.enhance(time);
    const visible = form.querySelector("[data-app-date-visible]");
    const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
    window.offlineEdit = { markEventNew };

    expect(submitForm(form).defaultPrevented).toBe(true);
    expect(form.querySelector("[data-live-offline-status]").textContent).toBe("Hour missing");
    expect(document.activeElement).toBe(visible);
    expect(visible.getAttribute("aria-invalid")).toBe("true");
    expect(visible.getAttribute("aria-describedby")).toContain("live-offline-create-status");
    expect(markEventNew).not.toHaveBeenCalled();
});

it("does not silently check an open contact form in UTC when the zone is missing", () => {
    const deviceZone = process.env.TZ;
    process.env.TZ = "Europe/Berlin";
    try {
        expect(new Intl.DateTimeFormat().resolvedOptions().timeZone).toBe("Europe/Berlin");
        Object.defineProperty(navigator, "onLine", {configurable: true, value: false});
        const form = eventForm({occurredAt: "2026-10-25T02:30"});
        const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
        window.offlineEdit = { markEventNew };

        expect(submitForm(form).defaultPrevented).toBe(true);
        expect(form.querySelector("[data-live-offline-status]").textContent).toBe("Pick the hour");
        expect(markEventNew).not.toHaveBeenCalled();
    } finally {
        if (deviceZone === undefined) delete process.env.TZ;
        else process.env.TZ = deviceZone;
    }
});

function taskForm() {
    document.body.innerHTML = `<form data-live-offline-create="workitem" data-local-saved="Saved" data-local-error="Retry">
        <input name="title" value="Call bakc">
        <p id="live-offline-create-status" role="status" data-live-offline-status></p>
        <a href="/workitems/new/" data-live-offline-again hidden>Another task</a>
        <button type="submit">Save</button>
    </form>`;
    return document.querySelector("form");
}

function contactFormWithNext() {
    const form = eventForm({timeZone: "Europe/Berlin", occurredAt: "2026-08-10T14:00"});
    form.setAttribute("action", "/events/new/?client=c-1");
    form.querySelector("button").insertAdjacentHTML("beforebegin",
        `<a href="/events/new/" data-live-offline-again hidden>Another entry</a>
         <button type="submit" name="_save_and_new" value="1">Save and next</button>`);
    return form;
}

function setOnline(value) {
    Object.defineProperty(navigator, "onLine", {configurable: true, value});
}

it("does not queue a corrected task form a second time after saving it offline", async () => {
    setOnline(false);
    const form = taskForm();
    const markWorkItemNew = vi.fn().mockResolvedValue({pk: "queued-task"});
    window.offlineEdit = { markWorkItemNew };
    const message = form.querySelector("[data-live-offline-status]");

    expect(submitForm(form).defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(message.textContent).toBe("Saved"));
    form.elements.namedItem("title").value = "Call back";
    const offlineRetry = submitForm(form);
    await new Promise((resolve) => setTimeout(resolve, 0));
    setOnline(true);
    const onlineRetry = submitForm(form);

    expect(markWorkItemNew).toHaveBeenCalledTimes(1);
    expect(markWorkItemNew).toHaveBeenCalledWith("", {title: "Call bakc"});
    expect(offlineRetry.defaultPrevented).toBe(true);
    expect(onlineRetry.defaultPrevented).toBe(true);
    expect(message.textContent).toBe("Saved");
});

it("does not queue or post a corrected contact form after saving it offline", async () => {
    setOnline(false);
    const form = contactFormWithNext();
    const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
    window.offlineEdit = { markEventNew };
    const message = form.querySelector("[data-live-offline-status]");

    expect(submitForm(form).defaultPrevented).toBe(true);
    await vi.waitFor(() => expect(message.textContent).toBe("Saved"));
    form.elements.namedItem("notes").value = "Longer visit";
    setOnline(true);
    const onlineRetry = submitForm(form);
    setOnline(false);
    const offlineRetry = submitForm(form);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(markEventNew).toHaveBeenCalledTimes(1);
    expect(markEventNew.mock.calls[0][2]).toMatchObject({notes: "Short visit"});
    expect(onlineRetry.defaultPrevented).toBe(true);
    expect(offlineRetry.defaultPrevented).toBe(true);
});

it.each([
    ["task", taskForm, 1, "/workitems/new/"],
    ["contact", contactFormWithNext, 2, "/events/new/"],
])("locks the %s form after saving offline and offers a fresh one", async (_label, build, buttonCount, freshPath) => {
    setOnline(false);
    const form = build();
    window.offlineEdit = {
        markWorkItemNew: vi.fn().mockResolvedValue({pk: "queued-task"}),
        markEventNew: vi.fn().mockResolvedValue({pk: "queued-contact"}),
    };
    const buttons = [...form.querySelectorAll("button[type=submit]")];
    const again = form.querySelector("[data-live-offline-again]");
    const message = form.querySelector("[data-live-offline-status]");
    expect(buttons).toHaveLength(buttonCount);
    expect(again.hidden).toBe(true);

    submitForm(form);
    await vi.waitFor(() => expect(message.textContent).toBe("Saved"));

    expect(message.hidden).toBe(false);
    expect(buttons.every((button) => button.disabled)).toBe(true);
    expect(again.hidden).toBe(false);
    expect(again.getAttribute("href")).toBe(freshPath);
});

it("still opens the next contact form after saving offline with save and next", async () => {
    setOnline(false);
    const form = contactFormWithNext();
    const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
    window.offlineEdit = { markEventNew };
    const assign = vi.fn();
    vi.stubGlobal("location", { href: "http://localhost:3000/events/new/?client=c-1", origin: "http://localhost:3000", assign });
    try {
        const event = new SubmitEvent("submit", {bubbles: true, cancelable: true,
            submitter: form.querySelector("[name=_save_and_new]")});
        form.dispatchEvent(event);
        expect(event.defaultPrevented).toBe(true);
        await vi.waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
        expect(String(assign.mock.calls[0][0])).toBe("http://localhost:3000/events/new/?document_type=dt-1");
        expect(markEventNew).toHaveBeenCalledTimes(1);
    } finally {
        vi.unstubAllGlobals();
    }
});

it.each([
    ["task", taskForm, "title", (form) => form.dispatchEvent(new Event("submit", {bubbles: true, cancelable: true}))],
    ["contact", contactFormWithNext, "notes", (form) => form.requestSubmit()],
])("keeps the saved %s form closed and points to a fresh one when saving again", async (_label, build, fieldName, resubmit) => {
    setOnline(false);
    const form = build();
    const markWorkItemNew = vi.fn().mockResolvedValue({pk: "queued-task"});
    const markEventNew = vi.fn().mockResolvedValue({pk: "queued-contact"});
    window.offlineEdit = { markWorkItemNew, markEventNew };
    const buttons = [...form.querySelectorAll("button[type=submit]")];
    const again = form.querySelector("[data-live-offline-again]");
    const message = form.querySelector("[data-live-offline-status]");
    const field = form.elements.namedItem(fieldName);

    submitForm(form);
    await vi.waitFor(() => expect(message.textContent).toBe("Saved"));
    expect(field.closest("[inert]")).not.toBeNull();
    expect(message.closest("[inert]")).toBeNull();
    expect(again.closest("[inert]")).toBeNull();
    expect(document.activeElement).toBe(again);
    expect(again.getAttribute("aria-describedby")).toBe(message.id);

    // A type switch or a person change frees the buttons again.
    for (const button of buttons) button.disabled = false;
    document.body.focus();
    resubmit(form);
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(markWorkItemNew.mock.calls.length + markEventNew.mock.calls.length).toBe(1);
    expect(buttons.every((button) => button.disabled)).toBe(true);
    expect(document.activeElement).toBe(again);
    expect(message.hidden).toBe(false);
    expect(field.closest("[inert]")).not.toBeNull();
});

it("accepts no second submit while the local save runs, even when the connection returns", async () => {
    setOnline(false);
    const form = taskForm();
    let finish;
    const markWorkItemNew = vi.fn(() => new Promise((resolve) => { finish = resolve; }));
    window.offlineEdit = { markWorkItemNew };
    const message = form.querySelector("[data-live-offline-status]");

    expect(submitForm(form).defaultPrevented).toBe(true);
    expect(form.elements.namedItem("title").closest("[inert]")).not.toBeNull();
    setOnline(true);
    const secondClick = submitForm(form);

    expect(secondClick.defaultPrevented).toBe(true);
    expect(markWorkItemNew).toHaveBeenCalledTimes(1);
    finish({pk: "queued-task"});
    await vi.waitFor(() => expect(message.textContent).toBe("Saved"));
    expect(form.querySelector("button[type=submit]").disabled).toBe(true);
    expect(form.querySelector("[data-live-offline-again]").hidden).toBe(false);
});
