import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

describe("live navigation badges", () => {
    let visibility;
    let online;
    let start;
    let requestTimes;
    const fetchBadges = vi.fn();
    const listeners = [];
    const badge = '<span aria-hidden="true">99+</span><span class="sr-only">103 offene Aufgaben</span>';
    const respond = (slots) => ({
        ok: true,
        status: 200,
        type: "basic",
        text: async () => `<div data-nav-badges-response>${slots}</div>`,
    });
    const failWith = (status) => ({ ok: false, status, type: "basic", text: async () => "" });
    const opaqueRedirect = { ok: false, status: 0, type: "opaqueredirect", text: async () => "" };
    const elapsed = () => requestTimes.map((time) => time - start);
    let link;
    let slot;

    beforeEach(async () => {
        vi.useFakeTimers();
        visibility = "visible";
        online = true;
        requestTimes = [];
        fetchBadges.mockReset();
        fetchBadges.mockImplementation(async () => {
            requestTimes.push(Date.now());
            return respond("");
        });
        vi.stubGlobal("fetch", fetchBadges);
        vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
        vi.spyOn(navigator, "onLine", "get").mockImplementation(() => online);
        for (const target of [document, window]) {
            const add = target.addEventListener;
            vi.spyOn(target, "addEventListener").mockImplementation(function (type, callback, options) {
                listeners.push([target, type, callback, options]);
                return add.call(this, type, callback, options);
            });
        }
        document.body.innerHTML = `
            <a href="/workitems/">Aufgaben<span class="contents" data-nav-badge-slot="desktop-workitems"></span></a>
            <script data-nav-badges-url="/partials/navigation/badges/"></script>
        `;
        link = document.querySelector("a");
        slot = link.querySelector("[data-nav-badge-slot]");
        start = Date.now();
        vi.resetModules();
        await import("../../src/static/js/nav-badges.js");
    });

    afterEach(() => {
        for (const [target, type, callback, options] of listeners.splice(0)) {
            target.removeEventListener(type, callback, options);
        }
        vi.clearAllTimers();
        vi.useRealTimers();
        vi.restoreAllMocks();
        document.body.innerHTML = "";
    });

    const respondEach = (...responses) => {
        fetchBadges.mockImplementation(async () => {
            requestTimes.push(Date.now());
            const next = responses.length > 1 ? responses.shift() : responses[0];
            if (next instanceof Error) throw next;
            return next;
        });
    };

    it("updates and clears counts while retaining the focused link and stable slot", async () => {
        respondEach(respond(`<span class="contents" data-nav-badge-slot="desktop-workitems">${badge}</span>`));
        link.focus();
        await vi.advanceTimersByTimeAsync(30000);

        expect(fetchBadges).toHaveBeenCalledWith("/partials/navigation/badges/", {
            cache: "no-store",
            credentials: "same-origin",
            redirect: "manual",
        });
        expect(slot.querySelector("[aria-hidden]").textContent).toBe("99+");
        expect(slot.querySelector(".sr-only").textContent).toBe("103 offene Aufgaben");
        expect(document.activeElement).toBe(link);

        const count = slot.querySelector(".sr-only");
        await vi.advanceTimersByTimeAsync(30000);
        expect(slot.querySelector(".sr-only")).toBe(count);
        respondEach(respond(""));
        await vi.advanceTimersByTimeAsync(30000);
        expect(slot.textContent).toBe("");
        expect(document.activeElement).toBe(link);
        expect(elapsed()).toEqual([30000, 60000, 90000]);
    });

    it("fills every slot that shares a name", async () => {
        const second = document.createElement("span");
        second.className = "contents";
        second.dataset.navBadgeSlot = "desktop-workitems";
        document.body.append(second);
        respondEach(respond(`<span class="contents" data-nav-badge-slot="desktop-workitems">${badge}</span>`));

        await vi.advanceTimersByTimeAsync(30000);

        expect(slot.querySelector(".sr-only").textContent).toBe("103 offene Aufgaben");
        expect(second.querySelector(".sr-only").textContent).toBe("103 offene Aufgaben");
        expect(second.querySelector(".sr-only")).not.toBe(slot.querySelector(".sr-only"));
    });

    it("requests only in a visible online tab and refreshes after reconnecting", async () => {
        visibility = "hidden";
        await vi.advanceTimersByTimeAsync(30000);
        expect(fetchBadges).not.toHaveBeenCalled();

        visibility = "visible";
        online = false;
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(30000);
        expect(fetchBadges).not.toHaveBeenCalled();

        online = true;
        window.dispatchEvent(new Event("online"));
        await vi.advanceTimersByTimeAsync(1);
        expect(elapsed()).toEqual([60000]);
    });

    it("waits ten seconds after the page load or the last request before refreshing on return", async () => {
        await vi.advanceTimersByTimeAsync(9999);
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
        expect(fetchBadges).not.toHaveBeenCalled();

        await vi.advanceTimersByTimeAsync(1);
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
        expect(elapsed()).toEqual([10000]);

        // A burst of tab switches and reconnects causes no further request.
        for (let i = 0; i < 5; i += 1) {
            await vi.advanceTimersByTimeAsync(1999);
            document.dispatchEvent(new Event("visibilitychange"));
            window.dispatchEvent(new Event("online"));
        }
        await vi.advanceTimersByTimeAsync(0);
        expect(elapsed()).toEqual([10000]);

        await vi.advanceTimersByTimeAsync(5);
        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
        expect(elapsed()).toEqual([10000, 20000]);

        // The regular refresh restarts after the triggered one.
        await vi.advanceTimersByTimeAsync(29999);
        expect(elapsed()).toEqual([10000, 20000]);
        await vi.advanceTimersByTimeAsync(1);
        expect(elapsed()).toEqual([10000, 20000, 50000]);
    });

    it.each([
        ["redirect to the login page", opaqueRedirect],
        ["401", failWith(401)],
        ["403", failWith(403)],
    ])("stops polling after a %s", async (_label, response) => {
        slot.innerHTML = badge;
        respondEach(response);

        await vi.advanceTimersByTimeAsync(30000);
        expect(elapsed()).toEqual([30000]);

        await vi.advanceTimersByTimeAsync(600000);
        document.dispatchEvent(new Event("visibilitychange"));
        window.dispatchEvent(new Event("online"));
        await vi.advanceTimersByTimeAsync(600000);
        expect(elapsed()).toEqual([30000]);
        expect(slot.querySelector(".sr-only")).not.toBeNull();
    });

    it("keeps polling at the normal interval after a client error other than 401 or 403", async () => {
        respondEach(failWith(404));

        await vi.advanceTimersByTimeAsync(90000);

        expect(elapsed()).toEqual([30000, 60000, 90000]);
    });

    it.each([
        ["500", failWith(500)],
        ["503", failWith(503)],
        ["network failure", new TypeError("network disconnected")],
    ])("doubles the delay up to five minutes after a %s and resets it after success", async (_label, failure) => {
        slot.innerHTML = badge;
        respondEach(failure, failure, failure, failure, failure, respond(""));

        await vi.advanceTimersByTimeAsync(1049999);
        // Delays 30 s, 60 s, 120 s, 240 s, then capped at 300 s.
        expect(elapsed()).toEqual([30000, 90000, 210000, 450000, 750000]);
        expect(slot.querySelector(".sr-only")).not.toBeNull();

        await vi.advanceTimersByTimeAsync(1);
        expect(elapsed()).toEqual([30000, 90000, 210000, 450000, 750000, 1050000]);

        await vi.advanceTimersByTimeAsync(29999);
        expect(elapsed()).toHaveLength(6);
        await vi.advanceTimersByTimeAsync(1);
        expect(elapsed()).toEqual([30000, 90000, 210000, 450000, 750000, 1050000, 1080000]);
    });

    it("keeps existing counts if a different page is returned", async () => {
        slot.innerHTML = badge;
        respondEach({ ok: true, status: 200, type: "basic", text: async () => "<h1>Login</h1>" });

        await vi.advanceTimersByTimeAsync(60000);

        expect(slot.querySelector(".sr-only")).not.toBeNull();
        expect(elapsed()).toEqual([30000, 60000]);
    });
});
