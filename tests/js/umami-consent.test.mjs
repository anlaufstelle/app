import { readFileSync } from "node:fs";
import { afterEach, expect, it, vi } from "vitest";

const source = readFileSync("src/static/js/umami-consent.js", "utf8");
function loadPage(prepare = () => {}) {
    document.body.innerHTML = '<div id="umami-consent" class="hidden" data-umami-website-id="demo" data-umami-src="https://analytics.example/main.js" data-umami-recorder-src="https://analytics.example/recorder.js"><button data-umami-consent-decline></button><button data-umami-consent-accept></button></div>';
    prepare(document.getElementById("umami-consent"));
    window.eval(source);
    return document.getElementById("umami-consent");
}
afterEach(() => {
    vi.unstubAllGlobals();
    document.documentElement.style.removeProperty("--umami-consent-height");
    window.localStorage.clear();
    document.cookie = "umami_demo_denied=; Path=/; Max-Age=0";
    document.body.innerHTML = "";
    document.head.querySelectorAll("script").forEach((script) => script.remove());
});
it.each(["decline", "accept"])("reserves the visible consent height for undo until %s", (decision) => {
    let resize;
    let height = 180;
    vi.stubGlobal("ResizeObserver", class {
        constructor(callback) { resize = callback; }
        observe() {}
    });
    const banner = loadPage((element) => {
        element.getBoundingClientRect = () => ({ height });
    });
    const reservedHeight = () => document.documentElement.style.getPropertyValue("--umami-consent-height");
    expect(reservedHeight()).toBe("180px");
    height = 260;
    resize();
    expect(reservedHeight()).toBe("260px");
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
    banner.querySelector(`[data-umami-consent-${decision}]`).click();
    expect(reservedHeight()).toBe("0px");
    resize();
    expect(reservedHeight()).toBe("0px");
});
it("persists rejection across pages and never loads either tracker", () => {
    window.localStorage.clear();
    const banner = loadPage();
    expect(banner.classList.contains("hidden")).toBe(false);
    banner.querySelector("[data-umami-consent-decline]").click();
    expect(window.localStorage.getItem("umami-consent")).toBe("denied");
    window.localStorage.clear();
    expect(loadPage().classList.contains("hidden")).toBe(true);
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
});
it("loads analysis and recording only after consent", () => {
    window.localStorage.clear();
    const banner = loadPage();
    expect(document.head.querySelectorAll("script")).toHaveLength(0);
    banner.querySelector("[data-umami-consent-accept]").click();
    expect(window.localStorage.getItem("umami-consent")).toBe("granted");
    expect(document.head.querySelectorAll("script")).toHaveLength(2);
});
