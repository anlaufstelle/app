/*
 * Alpine-Komponente fuer die In-Place-Offline-Zeitstrom-Chronik
 * (Refs #1542, #1499 W3-D). Auf Alpine.data() registriert fuer den
 * @alpinejs/csp Build (Refs #672).
 *
 * Rendert an der kanonischen Zeitstrom-URL (offline aus dem Cache)
 * die aggregierten Offline-Events aus der verschluesselten IndexedDB
 * (offlineStore.listOfflineEventsAggregated) als chronologische Liste — eine
 * lokale Chronik: nur die offline mitgenommenen Vorgaenge, nicht der volle
 * Facility-Feed. Spiegel von feed_list.html/_event_card.html (Zeitstempel,
 * "Kontakt"-Badge, Dokumentationstyp, Person). Anonyme Eintraege werden markiert.
 *
 * CSP-Alpine (@alpinejs/csp, #693/#672) fuehrt weder Method-Calls mit Argumenten
 * NOCH Binaer-Vergleiche in Direktiven aus -> Zeitstempel/Personen-Sichtbarkeit
 * pro Zeile vorberechnen und als Property (occurredAtLabel) bzw. Boolean (x-show)
 * rendern; der uebersetzte Anzeigetext bleibt im Django-Template.
 */
(function () {
    "use strict";

    // Zeitpunkt als Datum + Uhrzeit (de-DE) oder "–" bei fehlendem/unparsbarem
    // Wert. occurred_at ist ein ISO-String.
    function occurredAtLabel(value) {
        // Refs #1828: gemeinsamer Formatter (offline-form-fields.js).
        return window.offlineFormFields.formatTs(value) || "–";
    }

    // Rohzeile aus dem Store auf die Render-Zeile abbilden: Passthroughs plus die
    // pro Zeile vorberechneten CSP-tauglichen Booleans/Labels. isAnonymous kommt
    // vom Store (personloser Eintrag, clientPk===""); isOrphaned = Event einer
    // Person, deren Bundle abgelaufen/entfernt ist (kein Pseudonym mehr, ueberlebt
    // aber als ungesynctes lokales Event).
    function toRow(ev) {
        var pseudonym = ev.pseudonym || "";
        var clientPk = ev.clientPk || "";
        var isAnonymous = ev.isAnonymous === true;
        var hasPerson = Boolean(pseudonym);
        return {
            pk: ev.pk,
            activeLegalHold: ev.active_legal_hold === true,
            documentTypeName: ev.document_type_name || "",
            documentType: ev.document_type_pk || "",
            date: window.offlineFormFields.wallTimeInput(ev.occurred_at).slice(0, 10),
            pseudonym: pseudonym,
            // Personen-Link auf die (ebenfalls in-place offline gerenderte)
            // kanonische /clients/<pk>/-URL; leer wenn kein Personenbezug.
            href: clientPk ? "/clients/" + clientPk + "/" : "",
            hasPerson: hasPerson,
            isAnonymous: isAnonymous,
            isOrphaned: !hasPerson && !isAnonymous,
            isUnsynced: (ev.localStatus || "clean") !== "clean",
            occurredAt: ev.occurred_at || "",
            occurredAtLabel: occurredAtLabel(ev.occurred_at),
        };
    }

    document.addEventListener("alpine:init", () => {
        Alpine.data("offlineZeitstrom", () => ({
            loading: true,
            rows: [],
            selectedDate: "",
            selectedType: "",
            _loadSequence: 0,

            async load() {
                const sequence = ++this._loadSequence;
                const params = new URLSearchParams(location.search);
                const date = params.get("date") || "";
                this.selectedDate = /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : "";
                this.selectedType = params.get("doc_type") || "";
                this.loading = true;
                try {
                    // Refs #1524: auf die eager Krypto-Hydration warten, BEVOR aus
                    // dem verschluesselten Store gelesen wird (sonst TRANSIENT-
                    // Decrypt im Kalt-Offline-Load). Spiegel von offline-client-list.js.
                    const session = window.crypto_session;
                    await session?.awaitReady?.();
                    if (session?.hasSessionKey?.() === false) {
                        if (sequence === this._loadSequence) this.rows = [];
                        return;
                    }
                    const store = window.offlineStore;
                    const rows =
                        store && store.listOfflineEventsAggregated
                            ? (await store.listOfflineEventsAggregated()) || []
                            : [];
                    if (sequence === this._loadSequence) {
                        this.rows = session?.hasSessionKey?.() === false ? [] : rows.map(toRow);
                    }
                } catch (e) {
                    if (sequence === this._loadSequence) this.rows = [];
                    // eslint-disable-next-line no-console
                    console.error("[offline-zeitstrom] load", e);
                } finally {
                    if (sequence === this._loadSequence) this.loading = false;
                }
            },

            get events() {
                return this.rows.filter((row) =>
                    (!this.selectedDate || row.date === this.selectedDate) &&
                    (!this.selectedType || row.documentType === this.selectedType)
                );
            },
            get documentTypes() {
                const types = new Map(this.rows
                    .filter((row) => row.documentType && row.documentTypeName)
                    .map((row) => [row.documentType, row.documentTypeName]));
                return [...types].sort((a, b) => a[1].localeCompare(b[1]))
                    .map(([value, label]) => ({value, label}));
            },
            applyFilters() {
                const url = new URL(location.href);
                for (const [key, value] of [["date", this.selectedDate], ["doc_type", this.selectedType]]) {
                    if (value) url.searchParams.set(key, value);
                    else url.searchParams.delete(key);
                }
                // The shell also answers "/" offline, where a filtered address is not a page online.
                if (url.pathname === "/" && (this.selectedDate || this.selectedType)) url.pathname = "/timeline/";
                history.replaceState(history.state, "", url);
            },
            clearFilters() {
                this.selectedDate = "";
                this.selectedType = "";
                this.applyFilters();
            },

            get hasEvents() {
                return !this.loading && this.events.length > 0;
            },
            get isEmpty() {
                return !this.loading && this.events.length === 0;
            },
        }));
    });
})();
