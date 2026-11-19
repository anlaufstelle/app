/** Bring page orientation into the existing mobile header without duplicating it. */
(() => {
    "use strict";
    const viewport = matchMedia("(max-width: 47.999rem)");
    let moved = [];

    function restore() {
        for (const [anchor, node] of moved) {
            anchor.parentElement?.removeAttribute("data-mobile-back-moved");
            anchor.replaceWith(node);
        }
        moved = [];
        const bar = document.querySelector("[data-mobile-header]");
        bar?.removeAttribute("data-mobile-header");
        const trigger = bar?.querySelector("[data-mobile-search-trigger]");
        if (trigger) trigger.hidden = true;
        document.querySelector("[data-compact-page-content]")?.removeAttribute("data-compact-page-content");
    }

    function place() {
        restore();
        if (!viewport.matches) return;
        const slot = document.getElementById("mobile-page-orientation");
        const content = document.querySelector("[data-page-content]");
        const title = content?.querySelector("h1[data-mobile-heading]");
        const back = content?.querySelector("[data-page-back] > [data-testid='back-link']");
        if (!slot || (!title && !back)) return;

        slot.parentElement.dataset.mobileHeader = "";
        const trigger = slot.parentElement.querySelector("[data-mobile-search-trigger]");
        if (trigger) trigger.hidden = false;
        content.dataset.compactPageContent = title ? "list" : "back";
        if (back) back.parentElement.dataset.mobileBackMoved = "";
        for (const node of [back, title].filter(Boolean)) {
            const anchor = document.createComment("mobile page orientation");
            node.before(anchor);
            moved.push([anchor, node]);
            slot.append(node);
        }
    }

    function toggleSearch(trigger, focusField) {
        const open = trigger.getAttribute("aria-expanded") !== "true";
        trigger.setAttribute("aria-expanded", String(open));
        if (open && focusField) {
            document.getElementById(trigger.getAttribute("aria-controls"))?.querySelector("input[name='q']")?.focus();
        }
    }

    document.addEventListener("click", event => {
        const trigger = event.target.closest("[data-mobile-search-trigger]");
        if (trigger) toggleSearch(trigger, true);
    });
    document.addEventListener("keydown", event => {
        if (event.key !== "Escape" || event.defaultPrevented) return;
        const bar = event.target.closest("[data-mobile-header]");
        const trigger = bar?.querySelector("[data-mobile-search-trigger][aria-expanded='true']");
        if (trigger) {
            toggleSearch(trigger, false);
            trigger.focus();
        }
    });
    document.addEventListener("htmx:beforeHistorySave", () => {
        restore();
        queueMicrotask(place);
    });
    document.addEventListener("htmx:historyRestore", place);
    viewport.addEventListener("change", place);
    place();
})();
