import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const factories = {};
const MESSAGES = {
    copySuccess: "Codes kopiert.",
    copyError: "Kopieren nicht möglich. Bitte herunterladen oder drucken.",
};

beforeAll(async () => {
    window.Alpine = {
        data: vi.fn((name, factory) => {
            factories[name] = factory;
        }),
    };
    await import("../../src/static/js/alpine/auth.js");
    document.dispatchEvent(new Event("alpine:init"));
});

function mountComponent() {
    document.body.innerHTML = `
        <div id="root"><ul id="backup-codes-list">
            <li> aaaa-bbbb </li><li>cccc-dddd</li>
        </ul></div>`;
    const component = factories.backupCodesAcknowledge();
    const root = document.getElementById("root");
    root.dataset.copySuccess = MESSAGES.copySuccess;
    root.dataset.copyError = MESSAGES.copyError;
    component.$root = root;
    component.$el = document.createElement("button");
    // Alpine renders asynchronously; model $nextTick as one macrotask turn and
    // record what the live regions held when the render was awaited.
    component.renderedWhileAwaiting = [];
    component.$nextTick = vi.fn(async () => {
        component.renderedWhileAwaiting.push([component.copyStatus, component.copyError]);
        await new Promise((resolve) => setTimeout(resolve, 0));
    });
    return component;
}

function setClipboard(value) {
    Object.defineProperty(navigator, "clipboard", { value, configurable: true });
}

const unhandled = [];
const onUnhandled = (event) => unhandled.push(event);

beforeEach(() => {
    unhandled.length = 0;
    process.on("unhandledRejection", onUnhandled);
});

afterEach(() => {
    process.off("unhandledRejection", onUnhandled);
    setClipboard(undefined);
});

describe("mfaModeSwitch focus", () => {
    let fields, toggle, other, frames, ticks, component;

    // jsdom has no layout: model a field inside a hidden wrapper the way a
    // browser treats it (no client rects, focus() is a no-op).
    function modelVisibility(field) {
        const focus = field.focus.bind(field);
        field.getClientRects = () => (field.parentElement.hidden ? [] : [{}]);
        field.focus = () => {
            if (!field.parentElement.hidden && !field.disabled) focus();
        };
    }

    function reveal(name) {
        fields[name].parentElement.hidden = false;
    }

    // Alpine applies x-bind:disabled before $nextTick; x-show may still be pending.
    function runTick() {
        const backup = component.mode === "backup";
        fields.backup.disabled = !backup;
        fields.totp.disabled = backup;
        fields[backup ? "totp" : "backup"].parentElement.hidden = true;
        ticks.splice(0).forEach((callback) => callback());
    }

    function runFrame() {
        frames.splice(0).forEach((callback) => callback());
    }

    function mount(mode) {
        document.body.innerHTML = `
            <div><input id="totp"></div><div><input id="backup"></div>
            <button id="toggle"></button><button id="other"></button>`;
        fields = {
            totp: document.getElementById("totp"),
            backup: document.getElementById("backup"),
        };
        Object.values(fields).forEach(modelVisibility);
        const inactive = mode === "backup" ? "totp" : "backup";
        fields[inactive].disabled = true;
        fields[inactive].parentElement.hidden = true;
        toggle = document.getElementById("toggle");
        other = document.getElementById("other");
        component = factories.mfaModeSwitch();
        component.mode = mode;
        component.$el = document.createElement("main");
        component.$el.dataset.initialMode = mode;
        component.$refs = { totpCode: fields.totp, backupCode: fields.backup };
        component.$nextTick = (callback) => ticks.push(callback);
    }

    beforeEach(() => {
        frames = [];
        ticks = [];
        vi.stubGlobal("requestAnimationFrame", (callback) => frames.push(callback));
    });

    afterEach(() => {
        vi.unstubAllGlobals();
        document.body.replaceChildren();
    });

    describe.each([
        ["totp", "backup"],
        ["backup", "totp"],
    ])("%s to %s", (from, to) => {
        beforeEach(() => {
            mount(from);
            toggle.focus();
            component.switchMode();
        });

        it("focuses a field that is already visible", () => {
            reveal(to);
            runTick();
            expect(document.activeElement).toBe(fields[to]);
        });

        it("focuses a field that x-show reveals in the next frame", () => {
            runTick();
            expect(document.activeElement).toBe(toggle);
            reveal(to);
            runFrame();
            expect(document.activeElement).toBe(fields[to]);
        });

        it("respects a focus set before the tick", () => {
            other.focus();
            reveal(to);
            runTick();
            runFrame();
            expect(document.activeElement).toBe(other);
        });

        it("keeps focus when the user returns to the toggle before the field appears", () => {
            other.focus();
            runTick();
            expect(document.activeElement).toBe(other);
            toggle.focus();
            reveal(to);
            runFrame();
            expect(document.activeElement).toBe(toggle);
        });

        it("respects a focus set while waiting for the frame", () => {
            runTick();
            other.focus();
            reveal(to);
            runFrame();
            expect(document.activeElement).toBe(other);
        });
    });

    it.each([false, true])("focuses the new field after the old one lost focus (late reveal: %s)", (late) => {
        mount("totp");
        fields.totp.focus();
        component.switchMode();
        // Disabling or hiding the focused field drops the focus to body.
        fields.totp.blur();
        expect(document.activeElement).toBe(document.body);
        if (!late) reveal("backup");
        runTick();
        reveal("backup");
        runFrame();
        expect(document.activeElement).toBe(fields.backup);
    });

    it.each(["totp", "backup"])("focuses the initial %s field when nothing holds the focus", (mode) => {
        mount(mode);
        component.init();
        runTick();
        expect(document.activeElement).toBe(fields[mode]);
    });

    it("leaves an existing focus alone on init", () => {
        mount("totp");
        other.focus();
        component.init();
        runTick();
        runFrame();
        expect(document.activeElement).toBe(other);
    });
});

describe("regenerateBackupCodes after an error", () => {
    let root, password, token, panel, component, ticks, frames;

    // jsdom has no layout: a field in the hidden panel has no client rects and
    // cannot take the focus, as in a browser.
    function modelVisibility(field) {
        const focus = field.focus.bind(field);
        field.getClientRects = () => (panel.hidden ? [] : [{}]);
        field.focus = () => {
            if (!panel.hidden) focus();
        };
    }

    function mount({ open = false, invalid = null } = {}) {
        document.body.innerHTML = `
            <input id="outside" aria-invalid="true">
            <div id="regeneration">
                <button id="toggle"></button>
                <div id="panel" hidden><input id="password"><input id="token"></div>
            </div>`;
        [root, panel, password, token] = ["regeneration", "panel", "password", "token"].map((id) =>
            document.getElementById(id),
        );
        [password, token].forEach(modelVisibility);
        if (open) root.setAttribute("data-open-regeneration", "");
        if (invalid) document.getElementById(invalid).setAttribute("aria-invalid", "true");
        component = factories.regenerateBackupCodes();
        component.$el = root;
        component.$nextTick = (callback) => ticks.push(callback);
        component.init();
    }

    const run = (callbacks) => callbacks.splice(0).forEach((callback) => callback());

    beforeEach(() => {
        ticks = [];
        frames = [];
        vi.stubGlobal("requestAnimationFrame", (callback) => frames.push(callback));
    });

    afterEach(() => {
        vi.unstubAllGlobals();
        document.body.replaceChildren();
    });

    it.each(["password", "token"])("opens and focuses the rejected %s field", (invalid) => {
        mount({ open: true, invalid });
        expect(component.regenOpen).toBe(true);
        panel.hidden = false;
        run(ticks);
        expect(document.activeElement).toBe(document.getElementById(invalid));
    });

    it("waits for a panel that appears in the next frame", () => {
        mount({ open: true, invalid: "token" });
        run(ticks);
        expect(document.activeElement).toBe(document.body);
        panel.hidden = false;
        run(frames);
        expect(document.activeElement).toBe(token);
    });

    it("leaves the focus alone when it opens without an error", () => {
        mount({ open: true });
        panel.hidden = false;
        run(ticks);
        run(frames);
        expect(component.regenOpen).toBe(true);
        expect(document.activeElement).toBe(document.body);
    });

    it("stays closed without an error", () => {
        mount();
        run(ticks);
        expect(component.regenOpen).toBe(false);
        expect(document.activeElement).toBe(document.body);
    });
});

describe("backupCodesAcknowledge.copyCodes", () => {
    it("reports success only after writeText resolved", async () => {
        let resolveWrite;
        const writeText = vi.fn(
            () => new Promise((resolve) => {
                resolveWrite = resolve;
            }),
        );
        setClipboard({ writeText });
        const component = mountComponent();

        const pending = component.copyCodes();
        expect(writeText).toHaveBeenCalledWith("aaaa-bbbb\ncccc-dddd");
        expect(component.copyStatus).toBe("");
        expect(component.copyError).toBe("");

        resolveWrite();
        await pending;
        expect(component.copyStatus).toBe(MESSAGES.copySuccess);
        expect(component.copyError).toBe("");
    });

    it("shows an error and no success when the permission is denied", async () => {
        setClipboard({
            writeText: vi.fn(() => Promise.reject(new DOMException("denied", "NotAllowedError"))),
        });
        const component = mountComponent();

        await expect(component.copyCodes()).resolves.toBeUndefined();
        expect(component.copyStatus).toBe("");
        expect(component.copyError).toBe(MESSAGES.copyError);
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(unhandled).toEqual([]);
    });

    it("shows an error when the Clipboard API is missing", async () => {
        setClipboard(undefined);
        const component = mountComponent();

        await expect(component.copyCodes()).resolves.toBeUndefined();
        expect(component.copyStatus).toBe("");
        expect(component.copyError).toBe(MESSAGES.copyError);
    });

    it("shows an error when writeText throws synchronously", async () => {
        setClipboard({
            writeText: vi.fn(() => {
                throw new TypeError("not a function");
            }),
        });
        const component = mountComponent();

        await component.copyCodes();
        expect(component.copyStatus).toBe("");
        expect(component.copyError).toBe(MESSAGES.copyError);
    });

    it("clears an earlier error after a later successful copy", async () => {
        const writeText = vi
            .fn()
            .mockRejectedValueOnce(new Error("denied"))
            .mockResolvedValueOnce(undefined);
        setClipboard({ writeText });
        const component = mountComponent();

        await component.copyCodes();
        expect(component.copyError).toBe(MESSAGES.copyError);
        await component.copyCodes();
        expect(component.copyError).toBe("");
        expect(component.copyStatus).toBe(MESSAGES.copySuccess);
    });

    it("keeps the backup confirmation independent of the copy result", async () => {
        setClipboard({ writeText: vi.fn(() => Promise.reject(new Error("denied"))) });
        const component = mountComponent();

        await component.copyCodes();
        expect(component.notConfirmed).toBe(true);
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = true;
        component.$el = checkbox;
        component.syncConfirmed();
        expect(component.notConfirmed).toBe(false);
    });

    it("re-announces an identical result on a second click", async () => {
        setClipboard({ writeText: vi.fn().mockResolvedValue(undefined) });
        const component = mountComponent();

        await component.copyCodes();
        expect(component.copyStatus).toBe(MESSAGES.copySuccess);

        // Second click with the same outcome: the region must be empty when the
        // render is awaited, otherwise the unchanged text is not announced again.
        component.renderedWhileAwaiting.length = 0;
        const second = component.copyCodes();
        expect(component.copyStatus).toBe("");
        await second;
        expect(component.renderedWhileAwaiting).toEqual([["", ""]]);
        expect(component.copyStatus).toBe(MESSAGES.copySuccess);
    });

    it("re-announces an identical error on a second click", async () => {
        setClipboard({ writeText: vi.fn().mockRejectedValue(new Error("denied")) });
        const component = mountComponent();

        await component.copyCodes();
        component.renderedWhileAwaiting.length = 0;
        const second = component.copyCodes();
        expect(component.copyError).toBe("");
        await second;
        expect(component.renderedWhileAwaiting).toEqual([["", ""]]);
        expect(component.copyError).toBe(MESSAGES.copyError);
    });
});
