(function () {
    "use strict";

    const url = document.querySelector("[data-nav-badges-url]")?.dataset.navBadgesUrl;
    if (!url || !document.querySelector("[data-nav-badge-slot]")) return;

    const refreshInterval = 30_000;
    // Server errors and network failures double the delay up to this cap.
    const maxBackoff = 300_000;
    // Returning to the tab or the network refreshes at most this often.
    const minGap = 10_000;
    let delay = refreshInterval;
    let timer = null;
    let inFlight = false;
    let stopped = false;
    // The page itself was rendered with current counts.
    let lastRequestAt = Date.now();
    const canRefresh = () => document.visibilityState === "visible" && navigator.onLine;

    function backOff() {
        delay = Math.min(delay * 2, maxBackoff);
    }

    function stop() {
        stopped = true;
        window.clearTimeout(timer);
        document.removeEventListener("visibilitychange", refreshOnReturn);
        window.removeEventListener("online", refreshOnReturn);
    }

    function schedule() {
        window.clearTimeout(timer);
        if (!stopped) timer = window.setTimeout(refreshOnTimer, delay);
    }

    async function refreshBadges() {
        inFlight = true;
        lastRequestAt = Date.now();
        try {
            // Keep the default Accept header so the service worker uses the network
            // directly instead of its HTML-navigation fallback. A manual redirect
            // reveals a redirect to the login page without fetching that page.
            const response = await fetch(url, {
                cache: "no-store",
                credentials: "same-origin",
                redirect: "manual",
            });
            if (response.type === "opaqueredirect" || response.status === 401 || response.status === 403) {
                // Signed out, second factor pending or access lost: polling cannot recover.
                stop();
                return;
            }
            if (response.status >= 500) {
                backOff();
                return;
            }
            if (!response.ok) return;
            delay = refreshInterval;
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
                // Copy, so a slot name used twice in the page fills both slots.
                slot.replaceChildren(...(updated?.cloneNode(true).childNodes ?? []));
            }
        } catch {
            // Initial page counts stay visible during a temporary network failure.
            backOff();
        } finally {
            inFlight = false;
        }
    }

    async function refreshOnTimer() {
        if (!inFlight && canRefresh()) await refreshBadges();
        schedule();
    }

    async function refreshOnReturn() {
        if (stopped || inFlight || !canRefresh() || Date.now() - lastRequestAt < minGap) return;
        window.clearTimeout(timer);
        await refreshBadges();
        schedule();
    }

    schedule();
    document.addEventListener("visibilitychange", refreshOnReturn);
    window.addEventListener("online", refreshOnReturn);
})();
