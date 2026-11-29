/*
 * Doppel-Submit-Schutz für Standard-Formulare (Refs #1016, Workstream C — C3).
 *
 * Verhindert doppelte POSTs durch Doppelklick / doppeltes Enter. Greift NUR bei
 * normalen (nicht-HTMX) Formularen — HTMX verwaltet seinen Request-Lifecycle
 * selbst. CSP-konform (externes Script, kein Inline-Handler), Capture-Phase wie
 * confirm-action.js, das vorher läuft und ggf. abbricht (defaultPrevented).
 *
 * WICHTIG — Reihenfolge: Der aktivierte Submit-Button wird NICHT synchron im
 * submit-Handler disabled. Ein disabled-Control wird nicht serialisiert; sein
 * name/value (z.B. action=approve/reject in deletion_review.html oder
 * language=de/en im Sprachumschalter) würde sonst aus den POST-Daten fallen.
 * Erst nach einem Tick (setTimeout 0), wenn die Formulardaten bereits gebildet
 * sind, blenden wir die Buttons aus. Der eigentliche Schutz ist die Flag-Prüfung
 * (data-submitting) — sie blockt den 2. Submit unabhängig vom Button-State.
 *
 * WICHTIG — Target-Phase-Abbruch (Refs #1755): Ein Listener am ``<form>``
 * selbst (Target-Phase, z.B. Alpine ``@submit="confirmDiscard"`` aus #1733)
 * läuft NACH diesem Capture-Handler und kann den Submit noch abbrechen
 * (Nutzerin wählt „Abbrechen" in der Zusatzfeld-Rückfrage → ``preventDefault``).
 * Dann bleibt das Formular auf DERSELBEN Seite — es gibt kein ``pageshow``, das
 * die Sperre löst. Der setTimeout-Callback prüft deshalb ``defaultPrevented``
 * und gibt die Sperre wieder frei, statt die Buttons zu disablen; sonst bliebe
 * das Formular dauerhaft blockiert und ungespeicherte Eingaben gingen beim
 * Reload verloren.
 */
(function () {
    "use strict";

    var HX_ATTRS = ["hx-post", "hx-get", "hx-put", "hx-patch", "hx-delete"];

    function _isHtmxForm(form) {
        for (var i = 0; i < HX_ATTRS.length; i++) {
            if (form.hasAttribute(HX_ATTRS[i])) return true;
        }
        return false;
    }

    document.addEventListener(
        "submit",
        function (event) {
            if (event.defaultPrevented) return; // z.B. confirm-action hat abgebrochen
            var form = event.target;
            if (!(form instanceof HTMLFormElement)) return;
            // A dialog-closing submitter (formmethod="dialog") never navigates either.
            // The attribute is read directly because jsdom lacks ``formMethod``.
            var submitter = event.submitter;
            var submitterMethod = submitter ? (submitter.getAttribute("formmethod") || "").toLowerCase() : "";
            if (form.method === "dialog" || submitterMethod === "dialog" || _isHtmxForm(form)) return;

            if (form.dataset.submitting === "1") {
                event.preventDefault(); // läuft bereits → 2. Submit blocken
                return;
            }
            form.dataset.submitting = "1";

            // Erst nach der Serialisierung disablen, sonst geht der Button-name
            // verloren. Rein visuelles Feedback; der Schutz greift schon oben.
            window.setTimeout(function () {
                // Ein Target-Phase-Listener (z.B. @submit="confirmDiscard", #1733)
                // hat den Submit nach uns abgebrochen — das ``event``-Objekt
                // bleibt im setTimeout gültig, ``defaultPrevented`` ist dann true.
                // Sperre lösen statt disablen, sonst bliebe das Formular auf
                // derselben Seite dauerhaft gesperrt (Refs #1755). Bei
                // erfolgreichem Submit ist ``defaultPrevented`` false → Verhalten
                // wie bisher.
                if (event.defaultPrevented) {
                    form.dataset.submitting = "0";
                    return;
                }
                var buttons = form.querySelectorAll(
                    'button[type="submit"], input[type="submit"], button:not([type])'
                );
                buttons.forEach(function (btn) {
                    if (!btn.disabled) {
                        btn.disabled = true;
                        btn.dataset.reenableOnShow = "1";
                    }
                });
                // Downloads leave the page open; release only opted-in forms.
                // Allow typical exports to finish before another request (Refs #2505).
                if (form.hasAttribute("data-download-form")) {
                    window.setTimeout(function () {
                        buttons.forEach(function (btn) {
                            if (btn.dataset.reenableOnShow === "1") {
                                btn.disabled = false;
                                delete btn.dataset.reenableOnShow;
                            }
                        });
                        form.dataset.submitting = "0";
                    }, 5000);
                }
            }, 0);
        },
        true
    );

    // Back-/Forward-Cache: Beim Zurücknavigieren stellt der Browser die Seite
    // aus dem bfcache wieder her — ohne Reset bliebe das Formular gesperrt.
    window.addEventListener("pageshow", function () {
        document.querySelectorAll('[data-reenable-on-show="1"]').forEach(function (btn) {
            btn.disabled = false;
            delete btn.dataset.reenableOnShow;
        });
        document.querySelectorAll('form[data-submitting="1"]').forEach(function (form) {
            form.dataset.submitting = "0";
        });
    });
})();
