// Stopwatch on number fields (Refs #2783): measurement logic and the control row.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const KEY = "anlaufstelle.stopwatch";
const T0 = new Date(2026, 10, 21, 14, 2, 0).getTime();
const MIN = 60000;
let sw;

beforeAll(async () => {
    await import("../../src/static/js/stopwatch.js");
    sw = window.stopwatch;
});

beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(T0);
    window.localStorage.clear();
    document.body.innerHTML = "";
    delete document.body.dataset.userId;
});

afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
});

const allMeasurements = () => JSON.parse(window.localStorage.getItem(KEY) || "{}")[":measurements"] || {};
const stored = (slug = "dauer") => allMeasurements()[slug];
const button = (name) => document.querySelector(`[data-testid="stopwatch-${name}"]`);
const shown = () => [...document.querySelectorAll("[data-stopwatch] button:not([hidden])")].map((b) => b.textContent);
const time = () => document.querySelector("[data-stopwatch-time]").textContent;
const status = () => document.querySelector("[data-stopwatch-status]").textContent;

function field({ value = "15", attrs = "", slug = "dauer", type = "number", language = "de" } = {}) {
    const stopped = language === "de" ? "Stoppuhr gestoppt, {minutes} Minuten eingetragen." : "Stopwatch stopped, {minutes} minutes entered.";
    const stoppedSingular = language === "de" ? "Stoppuhr gestoppt, {minutes} Minute eingetragen." : "Stopwatch stopped, {minutes} minute entered.";
    document.body.innerHTML = `<form><label for="f">Dauer</label>
        <input id="f" type="${type}" name="${slug}" value="${value}" ${attrs} x-stopwatch
            ${slug ? `data-stopwatch-slug="${slug}"` : ""}
            data-stopwatch-label="Stoppuhr" data-stopwatch-start="Start" data-stopwatch-pause="Pause"
            data-stopwatch-resume="Fortsetzen" data-stopwatch-stop="Stopp" data-stopwatch-reset="Zurücksetzen"
            data-stopwatch-running="läuft seit {time}" data-stopwatch-paused="pausiert"
            data-stopwatch-msg-started="Stoppuhr läuft." data-stopwatch-msg-paused="Stoppuhr pausiert."
            data-stopwatch-msg-stopped="${stopped}" data-stopwatch-msg-stopped-singular="${stoppedSingular}"
            data-stopwatch-msg-reset="Stoppuhr zurückgesetzt."></form>`;
    const input = document.getElementById("f");
    const widget = sw.enhance(input);
    return { input, widget, form: input.form };
}

function submit(form) {
    const event = new Event("submit", { bubbles: true, cancelable: true });
    form.dispatchEvent(event);
    return event;
}

function openPageAs(account) {
    if (account) document.body.dataset.userId = account;
    else delete document.body.dataset.userId;
    vi.stubGlobal("Alpine", { addInitSelector() {}, directive() {} });
    document.dispatchEvent(new Event("alpine:init"));
    vi.unstubAllGlobals();
}

describe("measurement", () => {
    it("takes the elapsed time from the clock, not from ticks", () => {
        const state = sw.begin(Date.now());

        vi.setSystemTime(T0 + 23 * MIN); // no timer ran in between (lock screen, reload)

        expect(sw.elapsed(state, Date.now())).toBe(23 * MIN);
    });

    it("leaves paused time out and continues after resuming", () => {
        let state = sw.begin(T0);
        state = sw.pause(state, T0 + 10 * MIN);
        expect(sw.elapsed(state, T0 + 40 * MIN)).toBe(10 * MIN);

        state = sw.resume(state, T0 + 40 * MIN);

        expect(sw.elapsed(state, T0 + 45 * MIN)).toBe(15 * MIN);
    });

    it.each([
        [5000, 1],
        [89000, 1],
        [90000, 2],
        [23 * MIN + 29000, 23],
        [23 * MIN + 30000, 24],
    ])("rounds %i ms to %i whole minutes, never below one", (ms, expected) => {
        expect(sw.minutes(ms)).toBe(expected);
    });

    it.each([
        [0, "00:00"],
        [65000, "01:05"],
        [3725000, "1:02:05"],
    ])("shows %i ms as %s", (ms, expected) => {
        expect(sw.format(ms)).toBe(expected);
    });

    it("keeps one measurement per field in a single storage entry and removes the entry with the last one", () => {
        sw.store("dauer", sw.begin(T0));
        sw.store("fahrzeit", sw.begin(T0 + MIN));
        expect(Object.keys(allMeasurements())).toEqual(["dauer", "fahrzeit"]);
        expect(sw.load("fahrzeit").start).toBe(T0 + MIN);

        sw.store("dauer", null);
        sw.store("fahrzeit", null);

        expect(window.localStorage.getItem(KEY)).toBeNull();
    });

    it("discards a measurement that was started more than twelve hours ago", () => {
        sw.store("dauer", sw.begin(T0));

        vi.setSystemTime(T0 + 12 * 60 * MIN - 1);
        expect(sw.load("dauer")).not.toBeNull();
        vi.setSystemTime(T0 + 12 * 60 * MIN + 1);

        expect(sw.load("dauer")).toBeNull();
    });

    it.each(["not json", "[1,2]", '"text"', '{":measurements":{"dauer":{"start":"yesterday"}}}', '{":measurements":null}'])(
        "reads damaged storage content %s as no measurement",
        (raw) => {
            window.localStorage.setItem(KEY, raw);

            expect(sw.load("dauer")).toBeNull();
        },
    );
});

describe("control row", () => {
    it("ignores an unowned measurement written by a pre-upgrade tab after sign-in", () => {
        openPageAs("account-b");
        const legacyWrite = JSON.parse(window.localStorage.getItem(KEY));
        legacyWrite.dauer = sw.begin(T0);
        window.localStorage.setItem(KEY, JSON.stringify(legacyWrite));

        expect(sw.load("dauer")).toBeNull();
    });

    it("keeps a measurement through offline use and reauthentication of the same account", () => {
        openPageAs("account-a");
        field();
        button("start").click();

        openPageAs();
        field();
        vi.setSystemTime(T0 + 4 * MIN);
        button("pause").click();

        openPageAs("account-a");
        const { form, input } = field();
        submit(form);
        expect(input.value).toBe("4");
    });

    it("ignores an earlier account's measurement even after the new account goes offline", () => {
        openPageAs("account-a");
        field();
        button("start").click();
        vi.setSystemTime(T0 + 4 * MIN);

        openPageAs("account-b");
        openPageAs();
        const { form, input } = field();
        expect(shown()).toEqual(["Start"]);
        submit(form);
        expect(input.value).toBe("15");
    });

    it("offers only Start at first and keeps the configured value in the field", () => {
        const { input } = field();

        expect(shown()).toEqual(["Start"]);
        expect(time()).toBe("00:00");
        expect(input.value).toBe("15");
        expect(stored()).toBeUndefined();
    });

    it("uses real buttons that never submit the form and names the group", () => {
        field();
        const row = document.querySelector("[data-stopwatch]");

        expect([...row.querySelectorAll("button")].every((b) => b.type === "button")).toBe(true);
        expect(row.getAttribute("role")).toBe("group");
        expect(row.getAttribute("aria-label")).toBe("Stoppuhr");
    });

    it("runs from the clock after Start and says since when", () => {
        field();

        button("start").click();
        vi.advanceTimersByTime(65000);

        expect(time()).toBe("01:05");
        expect(document.querySelector("[data-stopwatch-since]").textContent).toMatch(/^läuft seit \S*2:02/);
        expect(shown()).toEqual(["Pause", "Stopp", "Zurücksetzen"]);
        expect(stored()).toEqual({ start: T0, paused: 0, pausedAt: null });
    });

    it("announces state changes only, not the running seconds", () => {
        field();
        const timeElement = document.querySelector("[data-stopwatch-time]");

        button("start").click();
        expect(status()).toBe("Stoppuhr läuft.");
        vi.advanceTimersByTime(5000);

        expect(status()).toBe("Stoppuhr läuft.");
        expect(timeElement.getAttribute("aria-hidden")).toBe("true");
        expect(document.querySelector("[data-stopwatch-status]").getAttribute("role")).toBe("status");
    });

    it("pauses and continues without counting the break", () => {
        field();
        button("start").click();
        vi.advanceTimersByTime(10 * MIN);

        button("pause").click();
        vi.advanceTimersByTime(30 * MIN);
        expect(time()).toBe("10:00");
        expect(shown()).toEqual(["Fortsetzen", "Stopp", "Zurücksetzen"]);
        expect(document.querySelector("[data-stopwatch-since]").textContent).toBe("pausiert");
        expect(status()).toBe("Stoppuhr pausiert.");

        button("resume").click();
        vi.advanceTimersByTime(5 * MIN);

        expect(time()).toBe("15:00");
        expect(shown()).toEqual(["Pause", "Stopp", "Zurücksetzen"]);
    });

    it("enters the whole minutes on Stop, tells listeners, ends the measurement and leaves the field editable", () => {
        const { input } = field();
        const heard = vi.fn();
        input.addEventListener("input", heard);
        button("start").click();
        vi.advanceTimersByTime(23 * MIN);

        button("stop").click();

        expect(input.value).toBe("23");
        expect(heard).toHaveBeenCalledTimes(1);
        expect(heard.mock.calls[0][0].bubbles).toBe(true);
        expect(stored()).toBeUndefined();
        expect(status()).toBe("Stoppuhr gestoppt, 23 Minuten eingetragen.");
        expect(shown()).toEqual(["Start"]);
        expect(input.readOnly).toBe(false);
        expect(input.disabled).toBe(false);
    });

    it.each([
        ["de", 5000, "1", "Stoppuhr gestoppt, 1 Minute eingetragen."],
        ["de", 3 * MIN, "3", "Stoppuhr gestoppt, 3 Minuten eingetragen."],
        ["en", 5000, "1", "Stopwatch stopped, 1 minute entered."],
        ["en", 3 * MIN, "3", "Stopwatch stopped, 3 minutes entered."],
    ])("shows and announces the localized stop result in %s for %i ms", (language, elapsed, minutes, message) => {
        const { input } = field({ language });
        button("start").click();
        vi.advanceTimersByTime(elapsed);
        button("stop").click();

        expect(input.value).toBe(minutes);
        expect(status()).toBe(message);
        const visible = document.querySelector("[data-stopwatch-since]");
        expect(visible.textContent).toBe(message);
        expect(visible.getAttribute("aria-hidden")).toBe("true");
        button("start").click();
        expect(visible.textContent).not.toBe(message);
        expect(visible.getAttribute("aria-hidden")).toBe("false");
    });

    it("discards the measurement on Reset and leaves the value alone", () => {
        const { input } = field();
        button("start").click();
        vi.advanceTimersByTime(23 * MIN);

        button("reset").click();

        expect(input.value).toBe("15");
        expect(stored()).toBeUndefined();
        expect(time()).toBe("00:00");
        expect(status()).toBe("Stoppuhr zurückgesetzt.");
    });

    it("keeps the keyboard focus on a visible control after each step", () => {
        const { input } = field();

        button("start").focus();
        button("start").click();
        expect(document.activeElement).toBe(button("pause"));
        button("pause").click();
        expect(document.activeElement).toBe(button("resume"));
        button("resume").click();
        expect(document.activeElement).toBe(button("pause"));
        button("stop").focus();
        button("stop").click();

        expect(document.activeElement).toBe(input);
    });

    it("continues a measurement found in storage, as after a reload or in another form", () => {
        sw.store("dauer", sw.begin(T0 - 23 * MIN));

        field();

        expect(time()).toBe("23:00");
        expect(shown()).toEqual(["Pause", "Stopp", "Zurücksetzen"]);
    });

    it("follows a change made in another tab at the next tick", () => {
        field();

        sw.store("dauer", sw.begin(T0 - 5 * MIN));
        vi.advanceTimersByTime(1000);

        expect(time()).toBe("05:01");
    });

    it("ignores scripted value changes but remembers that a person typed a number", () => {
        const { input } = field();
        button("start").click();

        input.dispatchEvent(new Event("input", { bubbles: true })); // autosave restore, quick template
        expect(stored().manual).toBeUndefined();
        sw.markManual("dauer", "30");

        expect(stored().manual).toBe("30");
    });

    it.each([
        ["a text field", { type: "text" }],
        ["a number field without the option", { slug: "" }],
    ])("adds nothing to %s", (_name, options) => {
        const { widget } = field(options);

        expect(widget).toBeNull();
        expect(document.querySelector("[data-stopwatch]")).toBeNull();
    });

    it("adds nothing when the browser refuses storage, instead of a Start button that cannot work", () => {
        vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
            throw new Error("blocked");
        });

        const { widget } = field();

        expect(widget).toBeNull();
        expect(document.querySelector("[data-stopwatch]")).toBeNull();
    });

    it("replaces a row left behind by an earlier render and stops ticking when destroyed", () => {
        const { input, widget } = field();
        const again = sw.enhance(input);
        expect(document.querySelectorAll("[data-stopwatch]").length).toBe(1);

        widget.destroy();
        again.destroy();

        expect(document.querySelector("[data-stopwatch]")).toBeNull();
        expect(vi.getTimerCount()).toBe(0);
    });
});

describe("saving the form", () => {
    it.each([false, true])("fills a required duration before native validation (paused: %s)", (paused) => {
        const { input, form } = field({ value: "", attrs: "required" });
        form.insertAdjacentHTML("beforeend", '<input name="other" required><button type="submit">Save</button>');
        const save = form.querySelector("[type=submit]");
        const received = vi.fn();
        form.addEventListener("submit", (event) => {
            event.preventDefault();
            received(input.value);
        });
        button("start").click();
        vi.advanceTimersByTime(12 * MIN);
        if (paused) button("pause").click();

        save.click();

        expect(input.value).toBe("12");
        expect(received).not.toHaveBeenCalled();
        expect(stored()).toBeDefined();
        form.elements.other.value = "valid";
        vi.advanceTimersByTime(5 * MIN);

        save.click();

        expect(received).toHaveBeenCalledWith(paused ? "12" : "17");
        expect(stored()).toBeUndefined();
    });

    it("stops a running measurement and enters its minutes", () => {
        const { input, form } = field();
        button("start").click();
        vi.advanceTimersByTime(47 * MIN);

        const event = submit(form);

        expect(input.value).toBe("47");
        expect(stored()).toBeUndefined();
        expect(event.defaultPrevented).toBe(false);
    });

    it("takes a paused measurement as well", () => {
        const { input, form } = field();
        button("start").click();
        vi.advanceTimersByTime(12 * MIN);
        button("pause").click();
        vi.advanceTimersByTime(50 * MIN);

        submit(form);

        expect(input.value).toBe("12");
    });

    it("keeps a number the person typed during the measurement and still ends the measurement", () => {
        const { input, form } = field();
        button("start").click();
        vi.advanceTimersByTime(47 * MIN);
        input.value = "30";
        sw.markManual("dauer", "30");

        submit(form);

        expect(input.value).toBe("30");
        expect(stored()).toBeUndefined();
    });

    it.each([
        ["the form was reopened and shows the default again", "15"],
        ["the offline form was reloaded and is empty", ""],
    ])("enters the measurement when the typed number is gone because %s", (_case, shownNow) => {
        const { input, form } = field({ value: shownNow });
        sw.store("dauer", { ...sw.begin(T0 - 47 * MIN), manual: "30" });

        submit(form);

        expect(input.value).toBe("47");
    });

    it("does not count a cleared field as a typed number", () => {
        const { input, form } = field({ value: "" });
        sw.store("dauer", { ...sw.begin(T0 - 47 * MIN), manual: "" });

        submit(form);

        expect(input.value).toBe("47");
    });

    it("keeps the measurement while the fields are disabled for a reload and the save cannot go through", () => {
        const { input, form } = field();
        sw.store("dauer", sw.begin(T0 - 47 * MIN));
        const fence = document.createElement("fieldset");
        input.before(fence);
        fence.append(input);
        fence.disabled = true; // hx-disabled-elt while the document type is being changed

        submit(form);

        expect(input.value).toBe("15");
        expect(stored().start).toBe(T0 - 47 * MIN);
    });

    it("holds the save back when the measured minutes break the allowed range", () => {
        const { input, form } = field({ attrs: 'max="30"' });
        const later = vi.fn();
        document.addEventListener("submit", later, true);
        button("start").click();
        vi.advanceTimersByTime(47 * MIN);

        const event = submit(form);
        document.removeEventListener("submit", later, true);

        expect(input.value).toBe("47");
        expect(event.defaultPrevented).toBe(true);
        expect(later).not.toHaveBeenCalled();
        expect(stored()).toBeUndefined();
    });

    it("leaves forms without a measurement alone", () => {
        const { input, form } = field();

        const event = submit(form);

        expect(input.value).toBe("15");
        expect(event.defaultPrevented).toBe(false);
    });
});
