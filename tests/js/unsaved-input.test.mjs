// Question before a started handover note or tally number is lost (Refs #3355).
//
// The real scripts work together here: the question, the shift selection, the number form, quick exit, the logout,
// the live watch and the reload after an update. Every case loads them anew, because a page that has to go never
// asks again.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const QUESTION = "Ihre Eingabe ist noch nicht gespeichert und geht verloren. Trotzdem fortfahren?";
const NOTE = `<div id="handover-note"><div data-testid="handover-note-current">
    <form method="post" action="/handover/note/"><textarea name="note">Gespeichert</textarea></form></div></div>`;
const COMPARISON = `<div id="handover-note"><div data-unsaved-note>
    <form method="post" action="/handover/note/"><textarea name="note">Eigene Fassung</textarea></form></div></div>`;
const REJECTED = `<div id="handover-note"><div data-unsaved-note><textarea readonly>Abgelehnt</textarea></div></div>`;

function numbers(marker = "", preset = "") {
    return `<section id="tally-panel"><div data-testid="tally-row-t1"><a href="/x" hx-get="/x" data-testid="tally-increment-t1">+ …</a></div>
        <div id="tally-number-form-slot"><dialog open data-tally-number-sheet data-document-type="t1">
            <form method="post" action="/partials/tally/increment/" data-offline-tally-form ${marker}>
                <input type="hidden" name="idempotency_key" value="key-1">
                <input type="number" name="ausgabe" value="${preset}">
                <select name="ort"><option value="">— Bitte auswählen —</option><option value="a">A</option></select>
                <a href="/timeline/" data-tally-number-close>Abbrechen</a><button type="submit">Kontakt zählen</button>
            </form></dialog></div></section>`;
}

const originalLocation = Object.getOwnPropertyDescriptor(window, "location");
let listeners = [];
let confirm;

// An earlier instance of a script must not answer for the next case.
function record(target) {
    const original = target.addEventListener;
    target.addEventListener = function (type, callback, options) {
        listeners.push([target, type, callback, options]);
        return original.call(this, type, callback, options);
    };
    return () => {
        target.addEventListener = original;
    };
}

async function openPage(content, scripts = []) {
    document.body.innerHTML = `
        <a id="link" href="/clients/"><span>Personen</span></a>
        <main id="zeitstrom-live-watch" data-watch-url="/watch/" data-page-scope="scope">
            <form id="zeitstrom-filter-state"><input name="time_filter" value="early"></form>
            <select id="zeitstrom-shift-select" class="time-filter-tab" data-zeitstrom-time-filter="early">
                <option value="early" data-href="/handover/?time_filter=early" selected>Früh</option>
                <option value="late" data-href="/handover/?time_filter=late">Spät</option>
            </select>
            ${content}
        </main>`;
    const restore = [window, document, document.body].map(record);
    try {
        await import("../../src/static/js/unsaved-input.js");
        for (const load of scripts) await load();
    } finally {
        restore.forEach((undo) => undo());
    }
}

/** What the browser does before it leaves the page; true means that it asks. */
function browserAsks() {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
}

function type(selector, value) {
    const field = document.querySelector(selector);
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
    return field;
}

function click(selector, options = {}) {
    const event = new MouseEvent("click", { bubbles: true, cancelable: true, ...options });
    document.querySelector(selector).dispatchEvent(event);
    return event;
}

function submit(form) {
    const event = new Event("submit", { bubbles: true, cancelable: true });
    form.dispatchEvent(event);
    return event;
}

const sheet = () => document.querySelector("[data-tally-number-sheet]");

beforeEach(() => {
    vi.resetModules();
    confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    window.matchMedia = vi.fn(() => ({ matches: true, addEventListener() {}, removeEventListener() {} }));
    HTMLDialogElement.prototype.show = function () {
        this.setAttribute("open", "");
    };
    HTMLDialogElement.prototype.close = function () {
        this.removeAttribute("open");
    };
});

afterEach(() => {
    listeners.forEach(([target, name, callback, options]) => target.removeEventListener(name, callback, options));
    listeners = [];
    delete window.__logoutInFlight;
    delete window.__quickExitLeaving;
    delete window.__zeitstromNavigate;
    delete window.__ZEITSTROM_WATCH_TEST__;
    delete window.tallyNumberSheet;
    delete window.crypto_session;
    delete window.navigator.serviceWorker;
    Object.defineProperty(window, "location", originalLocation);
    Object.keys(document.body.dataset).forEach((name) => delete document.body.dataset[name]);
    document.body.innerHTML = "";
    vi.useRealTimers();
    vi.restoreAllMocks();
});

const STARTED = [
    ["a typed note", NOTE, () => type("textarea", "Neuer Text")],
    ["a typed number", numbers(), () => type('[name="ausgabe"]', "17")],
    ["a chosen value", numbers(), () => type('[name="ort"]', "a")],
    ["numbers that the server sent back", numbers("data-unsaved-input", "17"), () => {}],
    ["two versions of a note to compare", COMPARISON, () => {}],
    ["a refused note", REJECTED, () => {}],
];

describe("a started input", () => {
    it.each(STARTED)("asks before the page with %s is left", async (_name, content, start) => {
        await openPage(content);
        start();

        expect(browserAsks()).toBe(true);
        expect(click("#link span").defaultPrevented).toBe(true);
        expect(confirm.mock.calls).toEqual([[QUESTION]]);

        confirm.mockReturnValue(true);
        expect(click("#link span").defaultPrevented).toBe(false);
        expect(browserAsks()).toBe(false);
    });

    it("asks again when somebody goes on typing after the answer", async () => {
        await openPage(NOTE);
        type("textarea", "Neuer Text");
        confirm.mockReturnValue(true);
        click("#link");

        type("textarea", "Neuer Text, weiter");

        expect(browserAsks()).toBe(true);
    });

    it.each([
        ["in a new tab", { ctrlKey: true }, "/clients/"],
        ["within the page", {}, "#zeitstrom-live-watch"],
        ["to another program", {}, "tel:+4930123"],
    ])("does not ask for a link that opens %s", async (_name, options, href) => {
        await openPage(NOTE);
        type("textarea", "Neuer Text");
        document.getElementById("link").setAttribute("href", href);
        // jsdom does not follow links; the listener only has to leave the event alone.
        expect(click("#link", options).defaultPrevented).toBe(false);
        expect(confirm).not.toHaveBeenCalled();
    });
});

describe("nothing to lose", () => {
    it.each([
        ["an untouched note", NOTE, () => {}],
        ["a note changed back", NOTE, () => {
            type("textarea", "Neuer Text");
            type("textarea", "Gespeichert");
        }],
        ["untouched numbers with a preset", numbers("", "1"), () => {}],
        ["a saved note", NOTE, () => {
            type("textarea", "Neuer Text");
            document.getElementById("handover-note").outerHTML = NOTE.replace("Gespeichert", "Neuer Text");
        }],
        ["counted numbers", numbers(), () => {
            type('[name="ausgabe"]', "17");
            document.getElementById("tally-number-form-slot").replaceChildren();
        }],
    ])("does not ask for %s", async (_name, content, act) => {
        await openPage(content);
        act();

        expect(browserAsks()).toBe(false);
        expect(click("#link").defaultPrevented).toBe(false);
        expect(confirm).not.toHaveBeenCalled();
    });

    it("lets a form go that is sent without a script, but not a second note next to it", async () => {
        await openPage(NOTE.replace("</form>", "</form><form><textarea name='note'></textarea></form>"));
        const [first, second] = document.querySelectorAll("#handover-note form");
        first.elements.note.value = "Text der laufenden Schicht";

        submit(first);

        expect(browserAsks()).toBe(false);
        second.elements.note.value = "Text der anderen Schicht";
        expect(browserAsks()).toBe(true);
    });

    it("takes the cancel link of the full page as the answer", async () => {
        await openPage(numbers());
        type('[name="ausgabe"]', "17");

        expect(click("[data-tally-number-close]").defaultPrevented).toBe(false);

        expect(confirm).not.toHaveBeenCalled();
        expect(browserAsks()).toBe(false);
    });
});

describe("choosing another shift", () => {
    const scripts = [
        () => import("../../src/static/js/tally-undo.js"),
        () => import("../../src/static/js/time-filter-tabs.js"),
    ];
    let requested;

    function choose(value) {
        const select = document.getElementById("zeitstrom-shift-select");
        requested = vi.fn(); // stands for the htmx listener on the select
        select.addEventListener("change", requested);
        select.focus();
        select.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
        select.value = value;
        select.dispatchEvent(new Event("change", { bubbles: true }));
        return select;
    }

    async function openNumbers() {
        await openPage(numbers(), scripts);
        window.tallyNumberSheet.open(sheet());
        type('[name="ausgabe"]', "17");
    }

    it("keeps the shift and the numbers when the answer is no", async () => {
        await openNumbers();

        const select = choose("late");

        expect(confirm).toHaveBeenCalledOnce();
        expect(requested).not.toHaveBeenCalled();
        expect([select.value, select.dataset.zeitstromTimeFilter]).toEqual(["early", "early"]);
        expect(document.querySelector('[name="ausgabe"]').value).toBe("17");
    });

    it("closes the number form when the answer is yes and leaves the focus where it was", async () => {
        await openNumbers();
        confirm.mockReturnValue(true);

        const select = choose("late");

        expect(confirm).toHaveBeenCalledOnce();
        expect(requested).toHaveBeenCalledOnce();
        expect([select.value, select.dataset.zeitstromTimeFilter]).toEqual(["late", "late"]);
        expect(sheet()).toBeNull();
        expect(document.activeElement).toBe(select);
    });

    it("asks once on the handover page and opens the chosen shift only after a yes", async () => {
        await openPage(NOTE, scripts);
        document.getElementById("zeitstrom-shift-select").dataset.navigate = "1";
        const asked = [];
        window.__zeitstromNavigate = vi.fn(() => asked.push(browserAsks()));
        type("textarea", "Neuer Text");

        choose("late");
        expect(window.__zeitstromNavigate).not.toHaveBeenCalled();

        confirm.mockReturnValue(true);
        choose("late");
        expect(window.__zeitstromNavigate.mock.calls).toEqual([["/handover/?time_filter=late"]]);
        expect(confirm).toHaveBeenCalledTimes(2);
        expect(asked).toEqual([false]);
    });

    it("does not ask when nothing was typed", async () => {
        await openPage(numbers(), scripts);
        window.tallyNumberSheet.open(sheet());

        choose("late");

        expect(confirm).not.toHaveBeenCalled();
        expect(requested).toHaveBeenCalledOnce();
    });

    it.each([
        ["keeps started numbers until the question is answered", "17", false],
        ["closes an untouched form as before", "", true],
    ])("pressing a link or the reload button %s", async (_name, value, closed) => {
        await openPage(`${numbers()}<div role="status"><button data-timeline-reload>Neu laden</button></div>`, scripts);
        for (const selector of ["#link", "[data-timeline-reload]"]) {
            document.getElementById("tally-panel").outerHTML = numbers();
            window.tallyNumberSheet.open(sheet());
            type('[name="ausgabe"]', value);

            document.querySelector(selector).dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));

            expect(sheet() === null).toBe(closed);
        }
    });
});

describe("never held up", () => {
    function startBoth() {
        type("textarea", "Neuer Text");
        type('[name="ausgabe"]', "17");
        expect(browserAsks()).toBe(true);
    }

    it("lets quick exit leave at once", async () => {
        const asked = [];
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: { href: "http://localhost/handover/", replace: () => asked.push(browserAsks()) },
        });
        Object.assign(document.body.dataset, {
            quickExitUrl: "https://example.org/weather",
            privacyScreen: "0",
            quickExitLogoutUrl: "/logout/",
        });
        window.crypto_session = {
            clearSessionKey: async () => ({ persisted: true }),
            hasPersistedSessionKey: async () => false,
        };
        window.fetch = vi.fn(async () => ({ ok: true }));
        const button = `<div data-quick-exit-slot hidden><button type="button" id="quick-exit-button">Schnell verlassen</button></div>
            <div id="privacy-screen" hidden><div id="privacy-screen-panel"></div></div>`;
        await openPage(NOTE + numbers() + button, [() => import("../../src/static/js/quick-exit.js")]);
        startBoth();

        click("#quick-exit-button");

        await vi.waitFor(() => expect(asked).toEqual([false]));
        expect(confirm).not.toHaveBeenCalled();
    });

    it("lets the logout go", async () => {
        const logout = '<form id="logout" method="post" action="/logout/"></form>';
        await openPage(NOTE + numbers() + logout, [() => import("../../src/static/js/sw-register.js")]);
        window.crypto_session = { wipeOfflineState: async () => {} };
        startBoth();
        const asked = [];
        const form = document.getElementById("logout");
        form.submit = () => asked.push(browserAsks());

        submit(form);

        await vi.waitFor(() => expect(asked).toEqual([false]));
        expect(confirm).not.toHaveBeenCalled();
    });

    it.each([
        ["the script that sends it is missing", () => {}],
        ["it was sent and nothing came back", () => { window.__logoutInFlight = Date.now(); }],
    ])("asks again ten seconds after a logout that did not leave the page because %s", async (_name, mark) => {
        await openPage(NOTE + numbers() + '<form id="logout" method="post" action="/logout/"></form>');
        startBoth();
        const start = Date.now();
        const now = vi.spyOn(Date, "now").mockReturnValue(start);
        submit(document.getElementById("logout"));
        mark();

        now.mockReturnValue(start + 9_999);
        expect(browserAsks()).toBe(false);
        expect(click("#link").defaultPrevented).toBe(false);
        expect(confirm).not.toHaveBeenCalled();

        now.mockReturnValue(start + 10_000);
        expect(browserAsks()).toBe(true);
        expect(click("#link").defaultPrevented).toBe(true);
        expect(confirm).toHaveBeenCalledOnce();
    });

    it.each([
        ["quick exit", () => { window.__quickExitLeaving = true; }],
        ["quick exit after a failed logout", () => {
            submit(document.getElementById("logout"));
            window.__quickExitLeaving = true;
        }],
        ["the redirect of an expired session", () => {
            const xhr = { getResponseHeader: (name) => (name === "HX-Redirect" ? "/login/" : null) };
            document.body.dispatchEvent(new CustomEvent("htmx:beforeOnLoad", { bubbles: true, detail: { xhr } }));
        }],
        ["the return from the back/forward cache", () => {
            window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));
        }],
    ])("stays free for good after %s", async (_name, leave) => {
        await openPage(NOTE + numbers() + '<form id="logout" method="post" action="/logout/"></form>');
        startBoth();
        leave();

        vi.spyOn(Date, "now").mockReturnValue(Date.now() + 3_600_000);

        expect(browserAsks()).toBe(false);
        expect(click("#link").defaultPrevented).toBe(false);
        expect(confirm).not.toHaveBeenCalled();
    });

    it("follows the redirect of an expired session when something is sent", async () => {
        await openPage(NOTE + numbers());
        startBoth();
        const xhr = { getResponseHeader: (name) => (name === "HX-Redirect" ? "/login/?next=/handover/" : null) };

        document.querySelector("form").dispatchEvent(
            new CustomEvent("htmx:beforeOnLoad", { bubbles: true, detail: { xhr } }),
        );

        expect(browserAsks()).toBe(false);
    });

    it("leaves at once when the automatic refresh meets an expired session", async () => {
        window.__ZEITSTROM_WATCH_TEST__ = true;
        await openPage(NOTE + numbers(), [() => import("../../src/static/js/zeitstrom-live-watch.js")]);
        startBoth();
        const asked = [];
        const answer = { status: 401, ok: false, redirected: false, headers: { get: () => null } };
        const watcher = window.createZeitstromLiveWatch(document.getElementById("zeitstrom-live-watch"), {
            fetch: async () => answer,
            navigate: (url) => asked.push([url, browserAsks()]),
        });

        await watcher.checkNow();

        expect(asked).toEqual([["/login/", false]]);
    });

    it("asks as usual after an ordinary answer of the server", async () => {
        await openPage(NOTE + numbers());
        startBoth();
        document.body.dispatchEvent(
            new CustomEvent("htmx:beforeOnLoad", { bubbles: true, detail: { xhr: { getResponseHeader: () => null } } }),
        );

        expect(browserAsks()).toBe(true);
    });

    it("lets a page from the back/forward cache be loaded again", async () => {
        await openPage(NOTE + numbers());
        startBoth();

        window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted: true }));

        expect(browserAsks()).toBe(false);
    });

    it("lets a page go whose facility was archived", async () => {
        const asked = [];
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: { href: "http://localhost/handover/", reload: () => asked.push(browserAsks()) },
        });
        await openPage(NOTE + numbers(), [() => import("../../src/static/js/htmx-errors.js")]);
        startBoth();
        const headers = { "X-Facility-Archived": "1" };
        const xhr = { status: 403, response: "", responseText: "", getResponseHeader: (name) => headers[name] || null };

        document.body.dispatchEvent(new CustomEvent("htmx:responseError", { bubbles: true, detail: { xhr } }));

        await vi.waitFor(() => expect(asked).toEqual([false]));
    });
});

describe("reload after an update of the application", () => {
    async function openUpdatedPage(content) {
        const handlers = [];
        const worker = {
            controller: { scriptURL: "/sw.js" },
            addEventListener: (name, callback) => name === "controllerchange" && handlers.push(callback),
            register: async () => ({ waiting: null, addEventListener() {} }),
        };
        Object.defineProperty(window.navigator, "serviceWorker", { configurable: true, value: worker });
        const reload = vi.fn();
        Object.defineProperty(window, "location", {
            configurable: true,
            writable: true,
            value: { href: "http://localhost/handover/", pathname: "/handover/", reload },
        });
        await openPage(content, [() => import("../../src/static/js/sw-register.js")]);
        await new Promise((resolve) => setTimeout(resolve, 0));
        worker.controller = { scriptURL: "/sw.js?v=2" };
        handlers.forEach((callback) => callback({ type: "controllerchange" }));
        await new Promise((resolve) => setTimeout(resolve, 10));
        return reload;
    }

    it("offers the reload instead of discarding a refused note", async () => {
        const reload = await openUpdatedPage(REJECTED);

        expect(reload).not.toHaveBeenCalled();
        expect(document.getElementById("sw-update-toast")).not.toBeNull();
        expect(confirm).not.toHaveBeenCalled();
    });

    it("can be started again after the answer no", async () => {
        const reload = await openUpdatedPage(REJECTED);

        click("#sw-update-toast button");
        expect(reload).not.toHaveBeenCalled();

        confirm.mockReturnValue(true);
        click("#sw-update-toast button");
        expect(reload).toHaveBeenCalledOnce();
        expect(browserAsks()).toBe(false);
    });
});
