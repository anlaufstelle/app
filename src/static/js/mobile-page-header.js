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

        content.dataset.compactPageContent = title ? "list" : "back";
        if (back) back.parentElement.dataset.mobileBackMoved = "";
        for (const node of [back, title].filter(Boolean)) {
            const anchor = document.createComment("mobile page orientation");
            node.before(anchor);
            moved.push([anchor, node]);
            slot.append(node);
        }
    }

    document.addEventListener("htmx:beforeHistorySave", () => {
        restore();
        queueMicrotask(place);
    });
    document.addEventListener("htmx:historyRestore", place);
    viewport.addEventListener("change", place);
    place();
})();
