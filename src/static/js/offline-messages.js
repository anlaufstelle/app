/*
 * Gemeinsame Meldungen der Offline-Erfassung.
 *
 * Das Modul erweitert den bereits vorhandenen offlineFormFields-Namespace,
 * statt einen weiteren globalen Namen einzufuehren. Es muss nach
 * offline-form-fields.js und vor seinen Konsumenten geladen werden.
 */
(function () {
    "use strict";

    window.offlineFormFields.dstAmbiguousMessage =
        (document.body.dataset.i18nDstAmbiguous || "Diese Uhrzeit gibt es am Rückfalltag zweimal — bitte Sommer- oder Winterzeit wählen.");
    window.offlineFormFields.dstNonexistentMessage =
        (document.body.dataset.i18nDstNonexistent || "Diese Uhrzeit gibt es am Tag der Zeitumstellung nicht — die Uhr springt von 02:00 direkt auf 03:00 Uhr. Bitte eine Uhrzeit ab 03:00 Uhr eintragen.");
})();
