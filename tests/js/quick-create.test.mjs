// Personal quick actions and pins, Refs #2870.
// Exercise the shipped IIFE and its real DOM mutations without mocking the
// sorting/storage implementation. Browser tests cover Alpine's event binding.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { runInNewContext } from "node:vm";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const NOW = Date.UTC(2026, 10, 16, 12);
const DAY = 86400000;
const DEFAULT_ORDER = ["event", "client", "workitem", "case"];
const LABELS = { event: "Ereignis", client: "Person", workitem: "Aufgabe", case: "Fall" };
const SOURCE = resolve(process.cwd(), "src/static/js/quick-create.js");
let factory;
let mounted;

function storageKey(user = "user-a", facility = "facility-a") {
    return `anlaufstelle:quick-create:v1:${user}:${facility}`;
}

function seed(state, user, facility) {
    localStorage.setItem(storageKey(user, facility), JSON.stringify(state));
}

function mount({ user = "user-a", facility = "facility-a", kinds = DEFAULT_ORDER, mobile = false } = {}) {
    document.body.dataset.userId = user;
    const root = document.createElement("section");
    root.dataset.facilityId = facility;
    root.innerHTML = `
        <div data-quick-create-actions>
            ${kinds.map((kind) => `
                <div data-quick-create-row>
                    <a href="/${kind}/new/" data-quick-create-action="${kind}" data-quick-label="${LABELS[kind]}"
                        data-quick-create-name="${LABELS[kind]}: ${kind} anlegen">
                        <svg aria-hidden="true"></svg>
                        <span><strong>${LABELS[kind]}</strong><small>Formular öffnen</small></span>
                    </a>
                    <button type="button" hidden data-quick-create-pin="${kind}"
                        data-pin-label="${LABELS[kind]} anpinnen" data-unpin-label="${LABELS[kind]} lösen"
                        aria-label="${LABELS[kind]} anpinnen" aria-pressed="false"></button>
                </div>`).join("")}
        </div>
        <select data-quick-create-mode>
            <option value="smart">Für mich</option><option value="recent">Zuletzt genutzt</option><option value="fixed">Fest</option>
        </select>
        <p data-quick-create-hint>Favoriten zuerst</p>
        ${mobile ? '<a href="/event/new/" data-quick-create-primary data-quick-create-action="event"><svg></svg><span>Ereignis</span></a>' : ""}
    `;
    document.body.append(root);
    const component = Object.assign(factory(), { $el: root, $refs: {} });
    component.init();
    const fixture = { root, component, key: storageKey(user, facility) };
    mounted.push(fixture);
    return fixture;
}

function order(fixture) {
    return Array.from(fixture.root.querySelectorAll("[data-quick-create-row] a"), (link) => link.dataset.quickCreateAction);
}

function pinButton(fixture, kind) {
    return fixture.root.querySelector(`[data-quick-create-pin="${kind}"]`);
}

function pin(fixture, kind) {
    const button = pinButton(fixture, kind);
    button.focus();
    fixture.component.togglePin({ target: button });
}

function mode(fixture, value) {
    const select = fixture.root.querySelector("[data-quick-create-mode]");
    select.value = value;
    fixture.component.changeMode({ target: select });
}

function use(fixture, kind) {
    const link = fixture.root.querySelector(`[data-quick-create-row] a[data-quick-create-action="${kind}"]`);
    fixture.component.recordAction({ target: link, button: 0, defaultPrevented: false });
}

function persisted(fixture) {
    return JSON.parse(localStorage.getItem(fixture.key));
}

beforeEach(() => {
    vi.spyOn(Date, "now").mockReturnValue(NOW);
    localStorage.clear();
    document.body.innerHTML = "";
    mounted = [];
    factory = null;
    // Capture registration instead of accumulating anonymous alpine:init
    // listeners across tests. The component itself uses the real jsdom DOM.
    const documentFacade = {
        get body() { return document.body; },
        get activeElement() { return document.activeElement; },
        addEventListener(name, listener) {
            if (name === "alpine:init") listener();
        },
    };
    runInNewContext(readFileSync(SOURCE, "utf8"), {
        document: documentFacade,
        window,
        localStorage,
        Date,
        CustomEvent,
        Alpine: { data(name, value) { if (name === "quickCreate") factory = value; } },
    }, { filename: SOURCE });
    expect(factory).toBeTypeOf("function");
});

afterEach(() => {
    for (const { component } of mounted) component.destroy();
    vi.restoreAllMocks();
    document.body.innerHTML = "";
});

describe("personal quick-action ordering", () => {
    it("keeps the server order without a usage history", () => {
        expect(order(mount())).toEqual(DEFAULT_ORDER);
    });

    it("distinguishes weighted frequency from last use", () => {
        seed({ mode: "smart", uses: [
            ...Array.from({ length: 12 }, () => ({ kind: "event", at: NOW - 10 * DAY })),
            { kind: "client", at: NOW - 1000 },
        ] });
        const fixture = mount();
        expect(order(fixture)[0]).toBe("event");
        mode(fixture, "recent");
        expect(order(fixture)[0]).toBe("client");
        mode(fixture, "fixed");
        expect(order(fixture)).toEqual(DEFAULT_ORDER);
    });

    it.each(["smart", "recent", "fixed"])("keeps multiple pins first in pin order in %s mode", (value) => {
        seed({ mode: value, pinned: ["workitem", "client"], uses: [{ kind: "case", at: NOW }] });
        const fixture = mount();
        expect(order(fixture).slice(0, 2)).toEqual(["workitem", "client"]);
        expect(pinButton(fixture, "workitem").getAttribute("aria-pressed")).toBe("true");
        expect(pinButton(fixture, "event").getAttribute("aria-pressed")).toBe("false");
    });

    it("returns an unpinned action to the selected order and preserves usage", () => {
        const uses = [{ kind: "case", at: NOW - 1000 }];
        seed({ mode: "recent", pinned: ["workitem", "client"], uses });
        const fixture = mount();
        pin(fixture, "workitem");
        expect(order(fixture)).toEqual(["client", "case", "event", "workitem"]);
        expect(persisted(fixture).pinned).toEqual(["client"]);
        expect(persisted(fixture).uses).toEqual(uses);
        expect(document.activeElement).toBe(pinButton(fixture, "workitem"));
    });

    it("upgrades pre-pin preferences without dropping the mode or history", () => {
        const uses = [{ kind: "client", at: NOW - DAY }];
        seed({ mode: "recent", uses });
        const fixture = mount();
        expect(order(fixture)[0]).toBe("client");
        pin(fixture, "case");
        expect(persisted(fixture)).toEqual({ mode: "recent", uses, pinned: ["case"] });
        expect(order(mount()).slice(0, 2)).toEqual(["case", "client"]);
    });

    it("synchronizes explicit preference changes between desktop and mobile", () => {
        const desktop = mount();
        const mobile = mount({ mobile: true });
        pin(desktop, "case");
        expect(order(mobile)[0]).toBe("case");
        expect(pinButton(mobile, "case").getAttribute("aria-pressed")).toBe("true");
        expect(mobile.root.querySelector("[data-quick-create-primary]").dataset.quickCreateAction).toBe("case");
        // Refs #2983: the direct button takes the shared name of its row, as the offline shell renders it.
        expect(mobile.root.querySelector("[data-quick-create-primary]").getAttribute("aria-label")).toBe("Fall: case anlegen");
        mode(mobile, "fixed");
        expect(desktop.root.querySelector("select").value).toBe("fixed");
    });

    it("records a form use without moving current targets or losing pins", () => {
        seed({ mode: "smart", pinned: ["case"], uses: [] });
        const desktop = mount();
        const mobile = mount({ mobile: true });
        const before = order(desktop);
        use(desktop, "workitem");
        expect(order(desktop)).toEqual(before);
        expect(order(mobile)).toEqual(before);
        expect(persisted(desktop).pinned).toEqual(["case"]);
        expect(persisted(desktop).uses).toEqual([{ kind: "workitem", at: NOW }]);
        expect(order(mount())).toEqual(["case", "workitem", "event", "client"]);
    });

    it("does not rerank ordinary uses received from another tab on the current page", () => {
        const fixture = mount();
        const state = { mode: "smart", pinned: [], uses: [{ kind: "case", at: NOW }] };
        localStorage.setItem(fixture.key, JSON.stringify(state));
        window.dispatchEvent(new StorageEvent("storage", { key: fixture.key, newValue: JSON.stringify(state), storageArea: localStorage }));
        expect(order(fixture)).toEqual(DEFAULT_ORDER);
        expect(order(mount())[0]).toBe("case");
    });
});

describe("quick-action preference scope and resilience", () => {
    it("isolates preferences by account and facility", () => {
        const original = mount();
        pin(original, "case");
        const otherUser = mount({ user: "user-b" });
        const otherFacility = mount({ facility: "facility-b" });
        expect(order(otherUser)).toEqual(DEFAULT_ORDER);
        expect(order(otherFacility)).toEqual(DEFAULT_ORDER);
        pin(otherFacility, "client");
        expect(order(original)[0]).toBe("case");
        expect(order(otherUser)).toEqual(DEFAULT_ORDER);
        expect(order(otherFacility)[0]).toBe("client");
    });

    it("does not expose actions absent from the role-gated server markup", () => {
        seed({ mode: "fixed", pinned: ["client", "case"], uses: [] });
        const fixture = mount({ kinds: ["event"], mobile: true });
        expect(order(fixture)).toEqual(["event"]);
        expect(fixture.root.querySelectorAll("[data-quick-create-pin]")).toHaveLength(1);
        expect(fixture.root.querySelector("[data-quick-create-primary]").dataset.quickCreateAction).toBe("event");
        expect(fixture.root.querySelector("[data-quick-create-primary]").getAttribute("aria-label")).toBe("Ereignis: event anlegen");
    });

    it.each(["{broken", "null", "42", '"unexpected"'])
        ("falls back safely for malformed preference data %s", (value) => {
            localStorage.setItem(storageKey(), value);
            expect(order(mount())).toEqual(DEFAULT_ORDER);
        });

    it("filters unknown/duplicate pins and invalid or expired uses", () => {
        seed({ mode: "recent", pinned: ["unknown", "case", "case", null, 12, "event"], uses: [
            { kind: "client", at: NOW - 1000 },
            { kind: "workitem", at: NOW + DAY },
            { kind: "workitem", at: NOW - 91 * DAY },
            { kind: "unknown", at: NOW },
            { kind: "workitem", at: "invalid" },
            null,
        ] });
        const fixture = mount();
        expect(order(fixture)).toEqual(["case", "event", "client", "workitem"]);
        pin(fixture, "workitem");
        expect(persisted(fixture).pinned).toEqual(["case", "event", "workitem"]);
        expect(persisted(fixture).uses).toEqual([{ kind: "client", at: NOW - 1000 }]);
    });

    it("bounds the stored action history when recording another use", () => {
        seed({ mode: "smart", pinned: ["case"], uses: Array.from({ length: 100 }, (_, index) => ({ kind: "event", at: NOW - index * 1000 })) });
        const fixture = mount();
        use(fixture, "client");
        expect(persisted(fixture).uses).toHaveLength(80);
        expect(persisted(fixture).uses.at(-1)).toEqual({ kind: "client", at: NOW });
    });

    it("keeps controls usable in memory when storage reads and writes are blocked", () => {
        vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("blocked", "SecurityError"); });
        vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("blocked", "SecurityError"); });
        const fixture = mount();
        pin(fixture, "client");
        mode(fixture, "fixed");
        expect(order(fixture)[0]).toBe("client");
        expect(fixture.root.querySelector("select").value).toBe("fixed");
    });

    it.each([false, true])("keeps pins and sort mode in memory when reads succeed but writes fail (existing state: %s)", (hasState) => {
        if (hasState) seed({ mode: "recent", pinned: ["event"], uses: [{ kind: "case", at: NOW }] });
        const desktop = mount();
        const mobile = mount({ mobile: true });
        vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("full", "QuotaExceededError"); });
        pin(desktop, "client");
        expect(pinButton(desktop, "client").getAttribute("aria-pressed")).toBe("true");
        expect(pinButton(mobile, "client").getAttribute("aria-pressed")).toBe("true");
        mode(mobile, "fixed");
        expect(desktop.root.querySelector("select").value).toBe("fixed");
        expect(mobile.root.querySelector("select").value).toBe("fixed");
        expect(order(desktop).slice(0, hasState ? 2 : 1)).toEqual(hasState ? ["event", "client"] : ["client"]);
    });
});
