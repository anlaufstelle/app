/* Hydrate the shared navigation from the unlocked, encrypted facility snapshot. */
(() => {
    "use strict";

    let refreshSequence = 0;

    function activeSection(path) {
        if (path === "/" || path === "/timeline/" || path === "/offline/timeline/" || path === "/events/new/") return "zeitstrom";
        if (path.startsWith("/clients/") || path === "/offline/clients/" || path === "/offline/client-shell/") return "clients";
        if (path.startsWith("/workitems/") || path === "/offline/workitems/" || path === "/offline/workitem-shell/") return "workitems";
        return "";
    }

    function clientBackUrl() {
        for (const source of [
            history.state?.offlineClientBack,
            document.referrer,
            window.navigation?.entries()[window.navigation.currentEntry?.index - 1]?.url,
        ]) {
            if (!source) continue;
            try {
                const url = new URL(source, location.origin);
                if (url.origin === location.origin && url.pathname === "/clients/") return url.pathname + url.search;
            } catch (_e) { /* Fall through to the ordinary offline return link. */ }
        }
        return "/clients/";
    }

    function restoreBacklink() {
        const link = document.querySelector("[data-offline-client-back]");
        if (!link) return;
        const url = clientBackUrl();
        link.setAttribute("href", url);
        if (url !== "/clients/") history.replaceState({ ...history.state, offlineClientBack: url }, "");
    }

    function exposeLink(link, show, url) {
        // An entry without an address stays hidden rather than linking to "undefined".
        const visible = show && Boolean(url);
        link.hidden = !visible;
        if (visible) link.setAttribute("href", url);
        else link.removeAttribute("href");
    }

    async function refresh() {
        if (!document.body.hasAttribute("data-offline-shell")) return;
        const sequence = ++refreshSequence;
        let facility;
        let allowPeople = true;
        try {
            const session = window.crypto_session;
            await session?.awaitReady?.();
            if (session?.hasSessionKey?.()) {
                facility = await window.offlineStore?.getOfflineFacility?.();
                allowPeople = await window.offlineStore?.allowsCachedClients?.() ?? true;
            }
        } catch (_e) { /* A locked or unavailable store leaves only the safe reading destinations. */ }
        if (sequence !== refreshSequence) return;
        if (!window.crypto_session?.hasSessionKey?.()) facility = null;

        const links = new Set(["zeitstrom", "clients", ...(facility?.navigation?.links || [])]);
        if (!allowPeople) links.delete("clients");
        const tasksEnabled = Boolean(facility && (!facility.features || facility.features.includes("workitems")) &&
            (!facility.navigation || links.has("workitems")));
        if (tasksEnabled) links.add("workitems");
        else links.delete("workitems");
        const current = activeSection(location.pathname);
        for (const link of document.querySelectorAll("[data-offline-nav-key]")) {
            const key = link.dataset.offlineNavKey;
            const show = links.has(key);
            const active = show && key === current;
            exposeLink(link, show, link.dataset.offlineNavUrl);
            if (active) link.setAttribute("aria-current", "page");
            else link.removeAttribute("aria-current");
            link.classList.toggle("text-accent", active);
            if (link.closest('[data-testid="offline-nav-desktop"]')) {
                link.classList.toggle("bg-accent-light", active);
                link.classList.toggle("text-ink", !active);
                link.classList.toggle("font-semibold", active);
            } else {
                link.classList.toggle("text-ink-muted", !active);
            }
        }
        // The facility line of the sidebar head keeps its height without a usable snapshot.
        for (const line of document.querySelectorAll("[data-offline-facility-name]")) {
            line.textContent = facility?.facilityName || "\u00a0";
        }
        for (const divider of document.querySelectorAll("[data-offline-nav-divider]")) {
            divider.hidden = !links.has(divider.dataset.offlineNavDivider);
        }

        const allowed = facility?.navigation?.create;
        const event = (!allowed || allowed.includes("event")) &&
            facility?.documentTypes?.some(type => type.is_active !== false);
        const workitem = tasksEnabled && (!allowed || allowed.includes("workitem")) &&
            facility.assignableUsers?.length > 0;
        const primary = event ? "event" : workitem ? "workitem" : "";
        for (const wrapper of document.querySelectorAll("[data-offline-create-wrapper]")) wrapper.hidden = !primary;
        for (const row of document.querySelectorAll("[data-offline-create-key]")) {
            const show = row.dataset.offlineCreateKey === "event" ? Boolean(event) : Boolean(workitem);
            const link = row.querySelector("a");
            exposeLink(link, show, link.dataset.offlineCreateUrl);
            row.hidden = !show;
        }
        for (const link of document.querySelectorAll("[data-offline-primary-create]")) {
            exposeLink(link, link.dataset.offlinePrimaryCreate === primary, link.dataset.offlineCreateUrl);
        }
    }

    document.addEventListener("DOMContentLoaded", () => {
        if (!document.body.hasAttribute("data-offline-shell")) return;
        restoreBacklink();
        void refresh();
        const keyNotice = document.querySelector("[data-offline-key-expired]");
        if (keyNotice) {
            new MutationObserver(() => {
                void refresh();
                window.dispatchEvent(new Event("offline-key-status-changed"));
            }).observe(keyNotice, { attributes: true, attributeFilter: ["hidden"] });
        }
    });
    window.addEventListener("pageshow", refresh);
    window.addEventListener("offline-sync-finished", refresh);
})();
