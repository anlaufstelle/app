/*
 * Ask before a started handover note or tally number is lost (Refs #3355).
 *
 * Both exist only in the open page: nothing is drafted on the device, because a
 * note is confidential free text. Before another shift is chosen, the page is
 * loaded again or left, the person is asked. A field counts as started when it
 * differs from the value the server rendered; text that the server sent back
 * without storing it is marked with ``data-unsaved-note`` or
 * ``data-unsaved-input``.
 *
 * Quick exit, logout and an expired session are never held up. They leave their
 * marks before they navigate (quick-exit.js, sw-register.js), and an expired
 * session answers htmx with ``HX-Redirect``. A logout that never navigates holds
 * its mark for a limited time only, because the page stays in use.
 *
 * Links and the shift selection use ``window.confirm`` like the other scripts,
 * so the question comes in the language of the page and also on phones without
 * ``beforeunload``. Reloading, closing and the back button leave only that
 * event; the browser words its question itself.
 */
(function () {
    "use strict";

    var UNSAVED = "#handover-note [data-unsaved-note], #handover-note form, [data-tally-number-sheet] form";
    var LOGOUT_NAV_GRACE_MS = 10000; // the same period as in sw-register.js
    var QUESTION =
        (document.currentScript && document.currentScript.dataset.question) ||
        "Ihre Eingabe ist noch nicht gespeichert und geht verloren. Trotzdem fortfahren?";

    // Sent, waiting in the queue or given up; typing makes a form count again.
    var settled = new WeakSet();
    var released = false;
    var logoutSentAt = null;

    function isChanged(field) {
        if (!field.name || field.type === "hidden") return false;
        if (field.tagName === "SELECT") {
            var preset = Array.from(field.options).findIndex(function (option) {
                return option.defaultSelected;
            });
            return field.selectedIndex !== Math.max(0, preset);
        }
        return "defaultValue" in field && field.value !== field.defaultValue;
    }

    function unsavedParts() {
        return Array.from(document.querySelectorAll(UNSAVED)).filter(function (part) {
            if (settled.has(part)) return false;
            if (part.matches("[data-unsaved-note], [data-unsaved-input]")) return true;
            return Array.from(part.elements || []).some(isChanged);
        });
    }

    function pageHasToGo() {
        if (released || window.__quickExitLeaving === true) return true;
        return [window.__logoutInFlight, logoutSentAt].some(function (startedAt) {
            return typeof startedAt === "number" && Date.now() - startedAt < LOGOUT_NAV_GRACE_MS;
        });
    }

    function exists() {
        return unsavedParts().length > 0;
    }

    function settle(part) {
        settled.add(part);
        var marked = part.closest("[data-unsaved-note]");
        if (marked) settled.add(marked);
    }

    /** Ask if something would be lost; whoever agrees is not asked a second time. */
    function confirmLeaving() {
        var parts = unsavedParts();
        if (pageHasToGo() || parts.length === 0) return true;
        if (!window.confirm(QUESTION)) return false;
        parts.forEach(settle);
        return true;
    }

    /** The server has withdrawn the page: from now on nobody is asked. */
    function release() {
        released = true;
    }

    document.addEventListener(
        "input",
        function (event) {
            var target = event.target;
            if (!target || !target.closest) return;
            settled.delete(target.form);
            settled.delete(target.closest("[data-unsaved-note]"));
        },
        true,
    );

    window.addEventListener("beforeunload", function (event) {
        if (pageHasToGo() || !exists()) return;
        event.preventDefault();
        event.returnValue = true; // older browsers ask only for this
    });

    // A submit that htmx or a script took over arrives here as prevented; the rest leaves the page.
    document.addEventListener("submit", function (event) {
        var form = event.target;
        if (!form || !form.matches) return;
        if ((form.getAttribute("action") || "").includes("/logout/")) logoutSentAt = Date.now();
        else if (!event.defaultPrevented && form.matches(UNSAVED)) settle(form);
    });

    function opensInThisTab(event, link) {
        if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return false;
        if ((link.target && link.target !== "_self") || link.hasAttribute("download")) return false;
        var url = new URL(link.href, window.location.href);
        if (!/^https?:$/.test(url.protocol)) return false;
        return !(url.href.includes("#") && url.href.split("#")[0] === window.location.href.split("#")[0]);
    }

    document.addEventListener("click", function (event) {
        var link = event.target.closest && event.target.closest("a[href]");
        if (!link || event.defaultPrevented || !opensInThisTab(event, link)) return;
        // "Cancel" of the number form as a page of its own: giving up is the answer already.
        if (link.matches("[data-tally-number-close]")) settle(link.closest("form"));
        else if (!confirmLeaving()) event.preventDefault();
    });

    document.addEventListener("htmx:beforeOnLoad", function (event) {
        var xhr = event.detail && event.detail.xhr;
        if (xhr && xhr.getResponseHeader("HX-Redirect")) release();
    });

    // A page from the back/forward cache is covered and loaded again (quick-exit.js).
    window.addEventListener("pageshow", function (event) {
        if (event.persisted) release();
    });

    window.unsavedInput = { exists: exists, confirmLeaving: confirmLeaving, settle: settle, release: release };
})();
