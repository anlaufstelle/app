/*
 * Alpine-Komponente fuer die In-Place-Offline-Personenliste
 * (Refs #1532, #1499). Auf Alpine.data() registriert fuer den
 * @alpinejs/csp Build (Refs #672).
 *
 * Rendert an der kanonischen URL /clients/ (offline vom SW aus dem Cache
 * serviert) die offline mitgenommenen Personen aus der
 * verschluesselten IndexedDB (offlineStore.listOfflineClientsDetailed)
 * als role=table-Liste — 1:1-Spiegel von templates/core/clients/partials/
 * table.html (Grid, Sichtbarkeit, data-testid). Keine eigene Formatierung
 * der Anzeigetexte: Stufe/Alter kommen fertig lokalisiert vom Server
 * (contactStageDisplay/ageClusterDisplay).
 *
 * Refs #1534: client-seitige Suche + Stufe-/Alter-Filter (UND-kombiniert)
 * ueber die gecachten Zeilen — reaktiv via Alpine ``x-model`` (searchQuery/
 * stageFilter/ageFilter) + ``filteredClients``-Getter. Vorbild
 * offline-home.js applyFilter, Parallele zur Online-Filterleiste
 * (clients/list.html ``q``/``stage``/``age``). Keine Offline-Pagination.
 */
(function () {
    "use strict";

    const SORT_VALUES = {
        "own:base:pseudonym": row => row.pseudonym || null,
        "own:base:stage": row => row.stageLabel || null,
        "own:base:age": row => row.ageClusterDisplay || null,
        "own:base:last_contact": row => contactOrder(row.lastContact),
    };
    const LOCAL_PARAMS = new Set(["q", "stage", "age", "sort", "no_default"]);
    const SERVER_PARAMS = new Set(["saved", "saved_revision", "adjust_saved", "cols", "doc_type", "show_pending",
        "active_bans", "source", "audience", "potential", "direction", "needs_review"]);

    function queryValue(params, key) {
        return params.getAll(key).at(-1) || "";
    }

    // PostgreSQL's ILIKE folds each code point independently and treats query wildcards as text.
    function foldCase(text) {
        return Array.from(text, char => char === "İ" ? "i" : char.toLowerCase()).join("");
    }

    function contactOrder(value) {
        const milliseconds = Date.parse(value);
        if (!Number.isFinite(milliseconds)) return null;
        const micros = value.match(/\.(\d+)/)?.[1] || "";
        return milliseconds * 1000 + Number(micros.padEnd(6, "0").slice(3, 6));
    }

    // Refs #2983: German rules with numbers by value, like the server's ICU
    // collation de_natural (locale de-u-kn, migration 0254). Same collator in
    // offline-bundles.js (listOfflineClientsDetailed).
    const PERSON_ORDER = new Intl.Collator("de", { numeric: true });

    function compareCodePoints(left, right) {
        const a = Array.from(left);
        const b = Array.from(right);
        for (let i = 0; i < Math.min(a.length, b.length); i++) {
            const difference = a[i].codePointAt(0) - b[i].codePointAt(0);
            if (difference) return difference;
        }
        return a.length - b.length;
    }

    // Text columns compare like PostgreSQL's deterministic collation: the
    // collator first, code points where it sees two texts as equal.
    function compareValues(left, right) {
        if (left === right) return 0;
        if (typeof left === "number") return left - right;
        return PERSON_ORDER.compare(left, right) || compareCodePoints(left, right);
    }

    function compareRows(left, right, sort) {
        const key = sort.replace(/^-/, "");
        const read = SORT_VALUES[Object.hasOwn(SORT_VALUES, key) ? key : "own:base:pseudonym"];
        const a = read(left);
        const b = read(right);
        if (a == null && b != null) return 1;
        if (b == null && a != null) return -1;
        const order = compareValues(a, b);
        // Ties go to the ascending key like the server's UUID order.
        return (sort.startsWith("-") ? -order : order) || compareCodePoints(String(left.pk), String(right.pk));
    }

    function requiresServer(params) {
        const sort = queryValue(params, "sort");
        return Boolean(sort && !Object.hasOwn(SORT_VALUES, sort.replace(/^-/, ""))) ||
            Array.from(params).some(([key, value]) => value &&
                (SERVER_PARAMS.has(key) || key.startsWith("f.") || key.startsWith("e.")));
    }

    // Farbklassen fuer die Kontaktstufe — CSP-konforme Entsprechung von
    // components/_client_badge.html (qualified=purple, identified=green,
    // sonst canvas/anonymous). Der else-Zweig ist wie im Server-Partial
    // effektiv toter Code (anonyme haben keine eigene Zeile), wird fuer die
    // 1:1-Parity aber uebernommen.
    function stageClass(stage) {
        if (stage === "qualified") return "bg-purple-100 text-purple-800";
        if (stage === "identified") return "bg-green-100 text-green-800";
        return "bg-canvas text-ink-soft";
    }

    // Anzeigetext der Stufe — der Server liefert ihn fertig lokalisiert
    // (get_contact_stage_display); Fallback auf den Rohwert, dann leer.
    function stageLabel(c) {
        return (c && (c.contactStageDisplay || c.contactStage)) || "";
    }

    // Letzter Kontakt als Datum/Zeit oder "–" bei fehlendem Kontakt.
    // Spiegel von table.html (`{% if last_contact %}…{% else %}–`). ``null``
    // (kein Kontakt) und ein unparsbarer Wert fallen beide auf den En-Dash.
    // Refs #2985: same text as online, DATETIME_FORMAT in the table column and
    // DATE_FORMAT on the phone card (offline-form-fields.js).
    function lastContactLabel(c) {
        var value = c && c.lastContact;
        return window.offlineFormFields.formatDateTimeText(value) || "–";
    }

    function lastContactDateLabel(c) {
        return window.offlineFormFields.formatDateText(c && c.lastContact);
    }

    function shortId(pk) {
        const full = String(pk);
        return full.length > 8 ? full.slice(0, 8) + "\u2026" : full;
    }

    // Rohzeile aus dem Store auf die Render-Zeile abbilden: reine
    // Passthroughs plus der client-seitig gebaute Detail-Link (offline gibt
    // es kein {% url %}); die kanonische /clients/<pk>/-URL wird vom SW
    // ebenfalls in-place gerendert (offline_detail-Shell).
    function toRow(c, labels) {
        return {
            pk: c.pk,
            activeLegalHold: c.active_legal_hold === true,
            pseudonym: c.pseudonym || "",
            contactStage: c.contactStage || "",
            contactStageDisplay: c.contactStageDisplay || "",
            // ageCluster (Rohwert) fuer den Alter-Filter mitfuehren —
            // die Online-Liste filtert ueber den Cluster-Wert, nicht den
            // lokalisierten Anzeigetext.
            ageCluster: c.ageCluster || "",
            ageClusterDisplay: labels.age.get(c.ageCluster) || c.ageClusterDisplay || c.ageCluster || "",
            lastContact: c.lastContact != null ? c.lastContact : null,
            isActive: c.isActive !== false,
            href: "/clients/" + c.pk + "/",
            // Refs #2946: the ID link shows the first eight characters like
            // components/_list_id.html; its accessible name adds the pseudonym.
            idShort: shortId(c.pk),
            idLabel: String(c.pk).slice(0, 8) + " · " + (c.pseudonym || ""),
            // CSP-Alpine (@alpinejs/csp, #693/#672) fuehrt keine Method-Calls mit
            // Argumenten in Direktiven aus -> Badge-Klasse/-Label und das
            // formatierte Kontaktdatum pro Zeile vorberechnen und als Property
            // rendern (:class="c.stageClass" statt :class="stageClass(...)").
            stageClass: stageClass(c.contactStage || ""),
            stageLabel: labels.stage.get(c.contactStage) || stageLabel(c),
            lastContactLabel: lastContactLabel(c),
            lastContactDateLabel: lastContactDateLabel(c),
        };
    }

    // Refs #1534: UND-kombinierter Match einer Zeile gegen die drei Filter
    // — Pseudonym-Teilstring (case-insensitive, wie online ``q``) plus
    // exakter Stufe- (contactStage) und Alter-Vergleich (ageCluster, Rohwert
    // wie online, nicht der lokalisierte Anzeigetext). Leere Filter matchen
    // alles. Reine Funktion (keine Alpine-/DOM-Abhaengigkeit) — leicht via
    // node --check pruefbar und E2E-getestet.
    function matchesFilters(row, q, stage, age) {
        if (q && !foldCase(row.pseudonym).includes(q)) {
            return false;
        }
        if (stage && row.contactStage !== stage) return false;
        if (age && row.ageCluster !== age) return false;
        return true;
    }

    document.addEventListener("alpine:init", () => {
        Alpine.data("offlineClientList", () => {
            const params = new URLSearchParams(location.search);
            return {
            loading: true,
            locked: false,
            moduleDisabled: false,
            readError: false,
            unsupported: requiresServer(params),
            clients: [],
            searchQuery: queryValue(params, "q"),
            stageFilter: queryValue(params, "stage"),
            ageFilter: queryValue(params, "age"),
            sort: queryValue(params, "sort"),
            _confirmRemoveText: "",
            _searchListeners: null,
            _readSequence: 0,

            init() {
                const form = document.querySelector("[data-offline-list-search]");
                if (!form) return;
                const input = form.querySelector("input");
                const clear = form.querySelector("[data-offline-search-clear]");
                this._searchListeners = new AbortController();
                const options = { signal: this._searchListeners.signal };
                const readInput = event => {
                    if (!event.isComposing) this.searchQuery = input.value;
                    clear.disabled = !input.value;
                };
                input.value = this.searchQuery;
                clear.disabled = !input.value;
                form.addEventListener("submit", event => event.preventDefault(), options);
                input.addEventListener("input", readInput, options);
                input.addEventListener("compositionend", readInput, options);
                clear.addEventListener("click", event => {
                    input.value = "";
                    readInput(event);
                    input.focus();
                }, options);
            },
            destroy() {
                this._searchListeners?.abort();
            },

            async load() {
                const read = ++this._readSequence;
                this.loading = true;
                this.readError = false;
                // i18n-Text (data-*-Attribut vom Template) einmal cachen —
                // kein hartkodiertes deutsches JS-Literal fuer die Warnung.
                if (!this._confirmRemoveText) {
                    this._confirmRemoveText = this.$el.dataset.confirmRemoveText || "";
                }
                // The count span evaluates its own $el: read the labels from the root here.
                this._resultLabels ??= { one: this.$el.dataset.resultOneLabel, count: this.$el.dataset.resultCountLabel };
                try {
                    // Refs #1524: auf die eager Krypto-Hydration warten, BEVOR
                    // aus dem verschluesselten Store gelesen wird (sonst
                    // TRANSIENT-Decrypt im Kalt-Offline-Load). Spiegel von
                    // offline-create.js.
                    await window.crypto_session?.awaitReady?.();
                    const store = window.offlineStore;
                    if (read !== this._readSequence) return;
                    this.locked = !window.crypto_session?.hasSessionKey?.();
                    if (this.locked) {
                        this.clients = [];
                        return;
                    }
                    this.moduleDisabled = (await store.allowsCachedClients?.()) === false;
                    if (read !== this._readSequence) return;
                    if (this.moduleDisabled) {
                        this.clients = [];
                        return;
                    }
                    const [rows, facility] = await Promise.all([
                        store.listOfflineClientsDetailed(),
                        params.size === 0 && store.getOfflineFacility?.(),
                    ]);
                    if (read !== this._readSequence) return;
                    if (!window.crypto_session?.hasSessionKey?.()) {
                        this.locked = true;
                        this.clients = [];
                        return;
                    }
                    if (facility?.navigation?.has_default_client_view && !location.search) this.unsupported = true;
                    const labels = {};
                    for (const field of ["stage", "age"]) {
                        const select = this.$el.querySelector(`select[name="${field}"]`);
                        labels[field] = new Map(Array.from(select?.options || [], option => [option.value, option.text]));
                    }
                    this.clients = (rows || []).map(row => toRow(row, labels));
                } catch (e) {
                    if (read !== this._readSequence) return;
                    this.clients = [];
                    this.readError = true;
                    // eslint-disable-next-line no-console
                    console.error("[offline-client-list] load", e);
                } finally {
                    if (read === this._readSequence) this.loading = false;
                }
            },

            // die gefilterte Sicht (Suche UND Stufe UND Alter) — die
            // Liste iteriert sie statt der Rohliste. Ohne aktive Filter wird
            // die Rohliste unveraendert durchgereicht (kein unnoetiges Kopieren).
            get filteredClients() {
                const q = foldCase(this.searchQuery.trim());
                return this.clients.filter(c => c.isActive && matchesFilters(c, q, this.stageFilter, this.ageFilter))
                    .sort((a, b) => compareRows(a, b, this.sort));
            },

            // Filterleiste erst zeigen, sobald ueberhaupt Personen
            // gecacht sind (Rohliste, nicht die gefilterte) — sonst blieben
            // die Controls bei 0 Treffern unbedienbar/verschwaenden.
            get hasCachedClients() {
                return this.ready && this.clients.some(c => c.isActive);
            },
            // hasClients/isEmpty steuern Tabelle vs. Leerzustand und beziehen
            // sich auf die GEFILTERTE Sicht: greift ein Filter alle Zeilen ab,
            // erscheint "Keine Personen gefunden" (wie die Online-Liste).
            get hasClients() {
                return this.ready && this.filteredClients.length > 0;
            },
            get ready() {
                return !this.loading && !this.locked && !this.readError && !this.unsupported && !this.moduleDisabled;
            },
            get showUnsupported() {
                return !this.loading && !this.locked && !this.readError && this.unsupported && !this.moduleDisabled;
            },
            get emptyStock() {
                return this.ready && !this.hasCachedClients;
            },
            get noMatches() {
                return this.hasCachedClients && this.filteredClients.length === 0;
            },
            get resultCount() {
                return this.filteredClients.length;
            },
            get resultMessage() {
                const { one, count } = this._resultLabels || {};
                return this.resultCount === 1 ? one : count?.replace("{count}", this.resultCount);
            },
            get sortHeaders() {
                return Object.fromEntries(Object.keys(SORT_VALUES).map(key => {
                    const base = key.split(":")[2];
                    const ascending = this.sort === key;
                    const descending = this.sort === "-" + key;
                    const next = ascending ? "-" + key : descending ? "" : key;
                    const params = this.filterQuery("sort", next);
                    return [base, { next, href: this.queryPath(params), ascending, descending,
                        ariaSort: ascending ? "ascending" : descending ? "descending" : "none" }];
                }));
            },
            sortColumn(event) {
                if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                const next = this.sortHeaders[event.currentTarget.dataset.sortColumn].next;
                this.sort = next;
                this.replaceQuery(this.filterQuery("sort", next));
            },
            updateFilter(event) {
                const fields = { stage: "stageFilter", age: "ageFilter", sort: "sort" };
                const { name, value } = event.target;
                if (!Object.hasOwn(fields, name)) return;
                this[fields[name]] = value;
                this.replaceQuery(this.filterQuery(name, value));
            },
            filterQuery(name, value) {
                const next = new URLSearchParams(location.search);
                if (value) next.set(name, value);
                else next.delete(name);
                next.delete("page");
                return next;
            },
            showLocalStock() {
                const next = new URLSearchParams(location.search);
                for (const key of [...next.keys()]) {
                    if (!LOCAL_PARAMS.has(key) || (key === "sort" && !Object.hasOwn(SORT_VALUES, this.sort.replace(/^-/, "")))) {
                        next.delete(key);
                    }
                }
                this.sort = queryValue(next, "sort");
                next.set("no_default", "1");
                this.replaceQuery(next);
                this.unsupported = false;
                document.querySelector("[data-offline-list-search] input")?.focus();
            },
            replaceQuery(params) {
                history.replaceState(history.state, "", this.queryPath(params));
            },
            queryPath(params) {
                const query = params.toString();
                return location.pathname + (query ? "?" + query : "");
            },

            // CSP-konforme Getter (als Methoden aufgerufen) — s. o.
            stageClass(stage) {
                return stageClass(stage);
            },
            stageLabel(c) {
                return stageLabel(c);
            },
            lastContactLabel(c) {
                return lastContactLabel(c);
            },

            // "Entfernen" (aus Offline nehmen). removeClientFromOffline
            // loescht nur den Server-Spiegel; ungesyncte Events ueberleben
            // (S1-Invariante) — der Nutzer wird davor gewarnt. Der Aufruf
            // emittiert offline-clients-count → die Liste laedt via
            // @offline-clients-count.window neu; zusaetzlich hier direkt.
            async remove(pk) {
                if (!pk || !window.offlineClient) return;
                try {
                    if (
                        this._confirmRemoveText &&
                        window.offlineStore &&
                        window.offlineStore.countUnsyncedEventsFor
                    ) {
                        const n = await window.offlineStore.countUnsyncedEventsFor(pk);
                        if (n > 0) {
                            const msg = this._confirmRemoveText.replace("{count}", String(n));
                            if (!window.confirm(msg)) return;
                        }
                    }
                    await window.offlineClient.removeClientFromOffline(pk);
                    await this.load();
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.error("[offline-client-list] remove", e);
                }
            },
            };
        });
    });
})();
