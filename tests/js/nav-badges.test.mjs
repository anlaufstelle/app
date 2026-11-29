import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

describe("live navigation badges", () => {
    let visibility = "visible";
    let online = true;
    const fetchBadges = vi.fn();
    const badge = '<span aria-hidden="true">99+</span><span class="sr-only">103 offene Aufgaben</span>';
    const respond = (slots) => ({
        ok: true,
        text: async () => `<div data-nav-badges-response>${slots}</div>`,
    });
    let link;
    let slot;

    beforeAll(async () => {
        vi.useFakeTimers();
        vi.stubGlobal("fetch", fetchBadges);
        vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
        vi.spyOn(navigator, "onLine", "get").mockImplementation(() => online);
        document.body.innerHTML = `
            <a href="/workitems/">Aufgaben<span class="contents" data-nav-badge-slot="desktop-workitems"></span></a>
            <script data-nav-badges-url="/partials/navigation/badges/"></script>
        `;
        link = document.querySelector("a");
        slot = link.querySelector("[data-nav-badge-slot]");
        await import("../../src/static/js/nav-badges.js");
    });

    afterEach(() => {
        visibility = "visible";
        online = true;
        fetchBadges.mockReset();
        slot.replaceChildren();
    });

    it("updates and clears counts while retaining the focused link and stable slot", async () => {
        fetchBadges.mockResolvedValue(
            respond(`<span class="contents" data-nav-badge-slot="desktop-workitems">${badge}</span>`),
        );
        link.focus();
        await vi.advanceTimersByTimeAsync(30000);

        expect(fetchBadges).toHaveBeenCalledWith("/partials/navigation/badges/", {
            cache: "no-store",
            credentials: "same-origin",
            redirect: "error",
        });
        expect(slot.querySelector("[aria-hidden]").textContent).toBe("99+");
        expect(slot.querySelector(".sr-only").textContent).toBe("103 offene Aufgaben");
        expect(document.activeElement).toBe(link);

        const count = slot.querySelector(".sr-only");
        await vi.advanceTimersByTimeAsync(30000);
        expect(slot.querySelector(".sr-only")).toBe(count);
        fetchBadges.mockResolvedValue(respond(""));
        await vi.advanceTimersByTimeAsync(30000);
        expect(slot.textContent).toBe("");
        expect(document.activeElement).toBe(link);
    });

    it("requests only in a visible online tab and refreshes after reconnecting", async () => {
        fetchBadges.mockResolvedValue(respond(""));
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
        expect(fetchBadges).toHaveBeenCalledTimes(1);

        document.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(1);
        expect(fetchBadges).toHaveBeenCalledTimes(2);
    });

    it("keeps existing counts if the network fails or a different page is returned", async () => {
        slot.innerHTML = badge;
        fetchBadges.mockRejectedValueOnce(new TypeError("network disconnected"));
        await vi.advanceTimersByTimeAsync(30000);
        expect(slot.querySelector(".sr-only")).not.toBeNull();

        fetchBadges.mockResolvedValue({ ok: true, text: async () => "<h1>Login</h1>" });
        await vi.advanceTimersByTimeAsync(30000);
        expect(slot.querySelector(".sr-only")).not.toBeNull();
    });
});
