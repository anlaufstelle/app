(function () {
    "use strict";

    const url = document.querySelector("[data-nav-badges-url]")?.dataset.navBadgesUrl;
    if (!url || !document.querySelector("[data-nav-badge-slot]")) return;

    const refreshInterval = 30_000;
    let inFlight = false;
    const canRefresh = () => document.visibilityState === "visible" && navigator.onLine;

    async function refreshBadges() {
        if (inFlight || !canRefresh()) return;
        inFlight = true;
        try {
            // Keep the default Accept header so the service worker uses the network
            // directly instead of its HTML-navigation fallback.
            const response = await fetch(url, {
                cache: "no-store",
                credentials: "same-origin",
                redirect: "error",
            });
            if (!response.ok) return;
            const html = await response.text();
            if (!canRefresh()) return;
            const fragment = new DOMParser().parseFromString(html, "text/html");
            const badges = fragment.querySelector("[data-nav-badges-response]");
            if (!badges) return;

            const newSlots = new Map();
            for (const slot of badges.querySelectorAll("[data-nav-badge-slot]")) {
                newSlots.set(slot.dataset.navBadgeSlot, slot);
            }
            for (const slot of document.querySelectorAll("[data-nav-badge-slot]")) {
                const updated = newSlots.get(slot.dataset.navBadgeSlot);
                if (updated && slot.isEqualNode(updated)) continue;
                slot.replaceChildren(...(updated?.childNodes ?? []));
            }
        } catch {
            // Initial page counts stay visible during a temporary network failure.
        } finally {
            inFlight = false;
        }
    }

    window.setInterval(refreshBadges, refreshInterval);
    document.addEventListener("visibilitychange", refreshBadges);
    window.addEventListener("online", refreshBadges);
})();
