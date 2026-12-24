/*
 * Saving one handover note keeps the started text of the other (Refs #3355).
 *
 * The answer to a note form replaces the whole region. A started text exists
 * only in its text field, so it moves over to the fresh field of the same
 * shift. Its old block stays instead when there is no such field any more, or
 * when it compares two versions of a note. The text is neither sent nor stored
 * on the device. A refused note is not kept: its hint says that saving
 * discards it.
 */
(function () {
    "use strict";

    var REGION_ID = "handover-note";
    var FIELD = "textarea[name]";
    var replaced = null; // region, sending form and focus of the swap that is under way
    var typingIn = null; // field that has the focus after the swap

    function blocksOf(region) {
        return Array.from(region.querySelectorAll("[data-note-shift]"));
    }

    /** The old block comes next to fresh ones: its label and hint have to keep their own field. */
    function makeIdsUnique(block) {
        block.querySelectorAll("[id]").forEach(function (element) {
            var id = element.id;
            var free = id;
            while (document.getElementById(free)) free += "-kept";
            element.id = free;
            ["for", "aria-describedby"].forEach(function (name) {
                block.querySelectorAll("[" + name + '="' + id + '"]').forEach(function (user) {
                    user.setAttribute(name, free);
                });
            });
        });
    }

    /** Bring the started text of *block* into the fresh *region*; returns the field that holds it now. */
    function carryOver(block, region) {
        var field = block.querySelector(FIELD);
        var fresh = blocksOf(region).find(function (candidate) {
            return candidate.dataset.noteShift === block.dataset.noteShift;
        });
        var freshField = fresh && fresh.querySelector(FIELD);
        var compares = block.hasAttribute("data-unsaved-note");
        if (freshField && !compares) {
            freshField.value = field.value;
            return freshField;
        }
        // A comparison shows the stored version itself, any other block leaves it to the fresh one.
        if (fresh && compares) fresh.remove();
        makeIdsUnique(block);
        region.append(block);
        return field;
    }

    function focusAgain() {
        if (typingIn && typingIn.isConnected) typingIn.focus({ preventScroll: true });
    }

    document.addEventListener("htmx:beforeSwap", function (event) {
        var detail = event.detail || {};
        var form = detail.requestConfig && detail.requestConfig.elt;
        var region = document.getElementById(REGION_ID);
        replaced = typingIn = null;
        if (!region || detail.target !== region || !region.contains(form)) return;
        replaced = { region: region, form: form, focused: document.activeElement };
    });

    document.addEventListener("htmx:afterSwap", function () {
        var region = document.getElementById(REGION_ID);
        if (!replaced || !region || region === replaced.region) return;
        var old = replaced;
        replaced = null;
        blocksOf(old.region).forEach(function (block) {
            var field = block.querySelector(FIELD);
            if (!field || block.contains(old.form)) return;
            if (!block.hasAttribute("data-unsaved-note") && field.value === field.defaultValue) return;
            var selection = [field.selectionStart, field.selectionEnd];
            var kept = carryOver(block, region);
            if (field !== old.focused) return;
            // Somebody is typing here: the saved note must not take the focus.
            typingIn = kept;
            focusAgain();
            kept.setSelectionRange(selection[0], selection[1]);
        });
    });

    // htmx follows ``autofocus`` of the saved note only now.
    document.addEventListener("htmx:afterSettle", function () {
        focusAgain();
        typingIn = null;
    });
})();
