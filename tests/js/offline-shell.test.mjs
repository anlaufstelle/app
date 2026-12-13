import { readFileSync } from "node:fs";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// The navigation links of the offline shell come from this partial. The test
// renders its real source, so a branch that drops an attribute shows up here.
const linkPartial = readFileSync("src/templates/partials/_nav_link_href.html", "utf8");

function renderLinkAttributes(item) {
    const tokens = linkPartial.trim().split(/({%.*?%}|{{.*?}})/).filter(Boolean);
    const truth = (condition) => condition.split(" or ").some(part => {
        const match = part.trim().match(/^item\.key (==|!=) '([^']*)'$/);
        if (!match) throw new Error(`Unsupported condition in the navigation partial: ${part}`);
        return (item.key === match[2]) === (match[1] === "==");
    });
    // Each frame tracks whether the current branch renders and whether an
    // earlier branch of the same if-block already matched.
    const frames = [];
    const rendering = () => frames.every(frame => frame.active);
    let output = "";
    for (const token of tokens) {
        const tag = token.match(/^{%\s*(\w+)\s*(.*?)\s*%}$/);
        const variable = token.match(/^{{\s*item\.(\w+)\s*}}$/);
        if (tag) {
            const [, name, rest] = tag;
            if (name === "load") continue;
            if (name === "if") {
                const active = truth(rest);
                frames.push({ active, matched: active });
            } else if (name === "elif" || name === "else") {
                const frame = frames.at(-1);
                frame.active = !frame.matched && (name === "else" || truth(rest));
                frame.matched ||= frame.active;
            } else if (name === "endif") {
                frames.pop();
            } else if (name === "trans") {
                if (rendering()) output += rest.replace(/^'(.*)'$/, "$1");
            } else {
                throw new Error(`Unsupported tag in the navigation partial: ${token}`);
            }
        } else if (variable) {
            if (rendering()) output += item[variable[1]];
        } else if (token.includes("{")) {
            throw new Error(`Unsupported template syntax in the navigation partial: ${token}`);
        } else if (rendering()) {
            output += token;
        }
    }
    return output;
}

const navItems = [
    { key: "zeitstrom", href: "/timeline/", label: "Timeline" },
    { key: "handover", href: "/handover/", label: "Handover" },
    { key: "clients", href: "/clients/", label: "People" },
    { key: "workitems", href: "/workitems/", label: "Tasks" },
    { key: "cases", href: "/cases/", label: "Cases" },
    { key: "statistics", href: "/statistics/", label: "Statistics" },
];

const markup = `
    <div data-offline-facility-name>&nbsp;</div>
    <nav data-testid="offline-nav-desktop">
        ${navItems.map(item => `<a ${renderLinkAttributes(item)}>${item.label}</a>`).join("\n        ")}
    </nav>
    <div data-offline-create-wrapper hidden>
        <a data-offline-primary-create="event" data-offline-create-url="/events/new/" hidden>Contact</a>
        <a data-offline-primary-create="workitem" data-offline-create-url="/workitems/new/" hidden>Task</a>
    </div>
    <a data-offline-client-back href="/clients/">Back</a>`;

beforeAll(async () => {
    await import("../../src/static/js/offline-shell.js");
});

beforeEach(() => {
    document.body.setAttribute("data-offline-shell", "");
    document.body.innerHTML = markup;
    window.crypto_session = { hasSessionKey: () => true };
    window.history.replaceState(null, "", "/clients/0f8fad5b-d9cb-469f-a165-70867728950e/");
});

function selector(attribute, value) {
    return document.querySelector(`[data-offline-${attribute}="${value}"]`);
}

describe("the shared offline frame", () => {
    it("marks the person section active and hides roles and facilities' unavailable entries", async () => {
        window.offlineStore = { getOfflineFacility: async () => ({
            navigation: { links: ["clients", "workitems"], create: ["event"] },
            features: ["handover"], documentTypes: [{ is_active: true }], assignableUsers: [],
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("primary-create", "event").hidden).toBe(false));
        expect(selector("nav-key", "clients").getAttribute("aria-current")).toBe("page");
        expect(selector("nav-key", "cases").hasAttribute("href")).toBe(false);
        expect(selector("nav-key", "workitems").hidden).toBe(true);
        expect(selector("primary-create", "workitem").hidden).toBe(true);
    });

    it("links every server destination the snapshot lists to its own address", async () => {
        window.offlineStore = { getOfflineFacility: async () => ({
            navigation: { links: ["clients", "cases", "statistics"] },
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "cases").hidden).toBe(false));
        expect(selector("nav-key", "cases").getAttribute("href")).toBe("/cases/");
        expect(selector("nav-key", "statistics").getAttribute("href")).toBe("/statistics/");
        expect(document.querySelector('[href="undefined"]')).toBeNull();
    });

    it("offers the handover like every other server destination, only where the snapshot lists it", async () => {
        window.offlineStore = { getOfflineFacility: async () => ({
            navigation: { links: ["clients", "handover"] },
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "handover").hidden).toBe(false));
        expect(selector("nav-key", "handover").getAttribute("href")).toBe("/handover/");
        expect(selector("nav-key", "handover").getAttribute("aria-describedby")).toBe("offline-server-navigation");
        expect(selector("nav-key", "handover").hasAttribute("aria-current")).toBe(false);

        window.offlineStore = { getOfflineFacility: async () => ({ navigation: { links: ["clients", "cases"] } }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "cases").hidden).toBe(false));
        expect(selector("nav-key", "handover").hidden).toBe(true);
        expect(selector("nav-key", "handover").hasAttribute("href")).toBe(false);
    });

    it("names the facility in the sidebar head from the snapshot and keeps the line otherwise", async () => {
        const line = () => document.querySelector("[data-offline-facility-name]");
        window.offlineStore = { getOfflineFacility: async () => ({
            facilityName: "Kontaktladen Nord", navigation: { links: ["clients", "cases"] },
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(line().textContent).toBe("Kontaktladen Nord"));

        window.offlineStore = { getOfflineFacility: async () => ({ navigation: { links: ["clients", "statistics"] } }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "statistics").hidden).toBe(false));
        expect(line().textContent).toBe("\u00a0");

        window.offlineStore = { getOfflineFacility: async () => ({
            facilityName: "Kontaktladen Nord", navigation: { links: ["clients", "cases"] },
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(line().textContent).toBe("Kontaktladen Nord"));
        window.crypto_session = { hasSessionKey: () => false };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(line().textContent).toBe("\u00a0"));
    });

    it("keeps an entry without an address hidden even when the snapshot lists it", async () => {
        document.querySelector("nav").insertAdjacentHTML(
            "beforeend", '<a data-offline-nav-key="knowledge" hidden>Knowledge</a>');
        window.offlineStore = { getOfflineFacility: async () => ({
            navigation: { links: ["clients", "cases", "knowledge"] },
        }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "cases").hidden).toBe(false));
        expect(selector("nav-key", "knowledge").hidden).toBe(true);
        expect(selector("nav-key", "knowledge").hasAttribute("href")).toBe(false);
    });

    it.each(["/timeline/", "/timeline/?date=2026-11-29", "/"])("marks the Zeitstrom entry active at %s", async (path) => {
        window.history.replaceState(null, "", path);
        window.offlineStore = { getOfflineFacility: async () => ({ navigation: { links: [] } }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "zeitstrom").getAttribute("aria-current")).toBe("page"));
        expect(selector("nav-key", "clients").hasAttribute("aria-current")).toBe(false);
    });

    it("does not mark the Zeitstrom entry active at the former page address", async () => {
        window.history.replaceState(null, "", "/zeitstrom/");
        window.offlineStore = { getOfflineFacility: async () => ({ navigation: { links: [] } }) };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "clients").getAttribute("href")).toBe("/clients/"));
        expect(selector("nav-key", "zeitstrom").hasAttribute("aria-current")).toBe(false);
    });

    it("keeps a safe return link to the original committed list query", () => {
        history.replaceState({ offlineClientBack: "/clients/?q=Existing&age=u18" }, "");
        document.dispatchEvent(new Event("DOMContentLoaded"));
        expect(document.querySelector("[data-offline-client-back]").getAttribute("href")).toBe("/clients/?q=Existing&age=u18");
        history.replaceState({ offlineClientBack: "https://elsewhere.test/clients/?q=private" }, "");
        document.dispatchEvent(new Event("DOMContentLoaded"));
        expect(document.querySelector("[data-offline-client-back]").getAttribute("href")).toBe("/clients/");
    });

    it("keeps the people link when the key is locked and exposes no private action", async () => {
        window.crypto_session = { hasSessionKey: () => false };
        window.offlineStore = { getOfflineFacility: vi.fn() };
        window.dispatchEvent(new Event("pageshow"));
        await vi.waitFor(() => expect(selector("nav-key", "clients").getAttribute("href")).toBe("/clients/"));
        expect(window.offlineStore.getOfflineFacility).not.toHaveBeenCalled();
        expect(document.querySelector("[data-offline-create-wrapper]").hidden).toBe(true);
    });
});
