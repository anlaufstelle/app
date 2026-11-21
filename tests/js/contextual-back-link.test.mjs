import { beforeAll, beforeEach, expect, it, vi } from "vitest";

beforeAll(async () => {
    await import("../../src/static/js/contextual-back-link.js");
});

beforeEach(() => {
    document.body.innerHTML = '<a href="/events/?mine=1" data-contextual-back><span>Zurück</span></a>';
    Object.defineProperty(window, "navigation", { configurable: true, writable: true, value: undefined });
});

function clickLink(init = {}) {
    let intercepted;
    document.addEventListener("click", (event) => {
        intercepted = event.defaultPrevented;
        event.preventDefault();
    }, { once: true });
    document.querySelector("a span").dispatchEvent(new MouseEvent("click", {
        bubbles: true, cancelable: true, button: 0, ...init,
    }));
    return intercepted;
}

it("restores the matching history entry and keeps modified clicks as links", () => {
    const href = document.querySelector("a").href;
    window.navigation = {
        canGoBack: true,
        currentEntry: { index: 1 },
        entries: () => [{ url: href + "#result" }, { url: window.location.href }],
    };
    const back = vi.spyOn(window.history, "back").mockImplementation(() => {});
    expect(clickLink()).toBe(true);
    expect(clickLink({ ctrlKey: true })).toBe(false);
    expect(back).toHaveBeenCalledTimes(1);
    back.mockRestore();
});

it("keeps the declared destination without matching history", () => {
    expect(clickLink()).toBe(false);
    window.navigation = {
        canGoBack: true,
        currentEntry: { index: 1 },
        entries: () => [{ url: window.location.origin + "/events/?mine=0" }, { url: window.location.href }],
    };
    expect(clickLink()).toBe(false);
});
