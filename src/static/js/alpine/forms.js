/**
 * Alpine-Komponenten fuer Formulare (Autocompletes, Quick-Date-Buttons).
 *
 * Alle Komponenten sind CSP-kompatibel (registriert via Alpine.data,
 * keine Inline-Objekte). Refs #669, #911.
 */

document.addEventListener("alpine:init", () => {
    Alpine.data("facilityModules", () => ({
        init() {
            this.sync();
        },
        sync() {
            for (const input of this.$el.querySelectorAll("[data-module-parents]")) {
                const parents = input.dataset.moduleParents.split(" ").filter(Boolean);
                input.disabled = parents.some(name => !input.form.elements.namedItem(name).checked);
            }
        },
    }));
});

/*
 * Factory of the two person autocompletes (Refs #1016, #2570).
 * ``_createAutocomplete(extension)`` returns a fresh object per Alpine
 * instance: base state, reactive getters and the shared search/selection
 * methods have exactly one implementation here. ``clientAutocomplete`` uses
 * the base as is; ``eventClientAutocomplete`` passes an extension with its
 * case loading and minimum-level logic. The extension may override the named
 * hooks ``buildAutocompleteUrl``, ``readResponse``, ``afterSelect``,
 * ``afterSelectionCleared`` and ``init``.
 * The extension is merged via property DESCRIPTORS, never ``Object.assign``:
 * ``Object.assign`` would evaluate getters while copying and store them as
 * static values (reactivity broken).
 */
let _autocompleteInstance = 0;
function _nextAutocompleteListboxId() {
    const instance = ++_autocompleteInstance;
    return instance === 1 ? "client-autocomplete-list" : `client-autocomplete-list-${instance}`;
}

/** Listbox id plus the matching id of the text input (label target), one pair per instance. */
function _nextAutocompleteIds() {
    const listboxId = _nextAutocompleteListboxId();
    return { listboxId, inputId: listboxId.replace("-list", "-input") };
}

function _createAutocomplete(extension = {}) {
    const base = {
        ..._nextAutocompleteIds(),
        query: "",
        results: [],
        enrichedResults: [],
        selectedId: "",
        show: false,
        highlightIndex: -1,
        _justSelected: false,
        _fetchGen: 0,
        _autocompleteUrl: "",
        // Refs #1803: `searched` tells "not typed enough yet" from "searched
        // and found nothing"; without it a zero-hit list stayed invisible.
        searched: false,
        searchState: "idle",
        // Visible hint instead of a silent reset when a type change clears an
        // already chosen person.
        selectionCleared: false,
        // Label of the required minimum contact level, translated server-side
        // from the ``data-min-stage-label`` of the <option>.
        minStageLabel: "",
        _minStageHintTemplate: "",
        init() {
            this._initCommon();
        },
        get unconfirmedQuery() {
            return !this.selectedId && this.query.trim().length > 0;
        },
        get activeDescendant() {
            return this.show && this.highlightIndex >= 0 && this.highlightIndex < this.results.length
                ? `${this.listboxId}-option-${this.highlightIndex}` : null;
        },
        get ariaExpanded() {
            return this.show ? "true" : "false";
        },
        get hasVisibleResults() {
            return this.show && this.results.length > 0;
        },
        get noMatches() {
            return this.show && this.searched && this.searchState !== "error" && this.results.length === 0;
        },
        get showMinStageHint() {
            return this.minStageLabel !== "";
        },
        get minStageHint() {
            return this._minStageHintTemplate.replace("%(stage)s", this.minStageLabel);
        },
        // Named hooks; the event variant overrides them.
        buildAutocompleteUrl() {
            return `${this._autocompleteUrl}?${new URLSearchParams({ q: this.query }).toString()}`;
        },
        readResponse() {},
        afterSelect() {},
        afterSelectionCleared() {},
        selectItem(item) {
            this._notifySelectionChanged();
            this._justSelected = true;
            this.resetSearch();
            this.selectedId = item.id;
            this.query = item.pseudonym;
            this.show = false;
            this.searched = false;
            this.selectionCleared = false;
            this.results = [];
            this.highlightIndex = -1;
            this.afterSelect(item);
        },
        resetSearch() {
            this._fetchGen++;
            this.searchState = "idle";
            this.results = [];
            this.enrichedResults = [];
            this.highlightIndex = -1;
            this.searched = false;
            this.show = false;
        },
        fetchResults() {
            const gen = ++this._fetchGen;
            this.results = [];
            this.enrichedResults = [];
            this.highlightIndex = -1;
            this.searched = false;
            this.searchState = "loading";
            this.show = true;
            const url = this.buildAutocompleteUrl();
            return fetch(url)
                .then((response) => {
                    if (!response.ok) throw new Error("Search request failed");
                    if (gen === this._fetchGen) this.readResponse(response);
                    return response.json();
                })
                .then((data) => {
                    if (gen !== this._fetchGen) return;
                    if (!Array.isArray(data)) throw new Error("Invalid search response");
                    this.searchState = "success";
                    this._applyResults(data);
                })
                .catch(() => {
                    if (gen !== this._fetchGen) return;
                    this.searchState = "error";
                    this.results = [];
                    this.enrichedResults = [];
                    this.searched = false;
                });
        },
        _initCommon() {
            this.query = this.$el.dataset.initialPseudonym || "";
            this.selectedId = this.$el.dataset.initialClientId || "";
            this._autocompleteUrl = this.$el.dataset.autocompleteUrl || "";
            this._minStageHintTemplate = this.$el.dataset.minStageHint || "";
            // CSP-friendly: enriche Items mit isHighlighted statt
            // ``highlightIndex === idx`` im Template (Refs #693).
            this.$watch("highlightIndex", () => this._enrich());
            this.$watch("results", () => this._enrich());
        },
        _enrich() {
            const hi = this.highlightIndex;
            this.enrichedResults = this.results.map((c, i) => {
                const isHi = i === hi;
                return Object.assign({}, c, {
                    optionId: `${this.listboxId}-option-${i}`,
                    isHighlighted: isHi,
                    highlightClass: isHi ? "bg-accent-light" : "",
                });
            });
        },
        _notifySelectionChanged() {
            window.dispatchEvent(new CustomEvent("client-selection-changed"));
        },
        setQuery(event) {
            this._notifySelectionChanged();
            this.query = event.target.value;
            this._justSelected = false;
            this.resetSearch();
            this.selectedId = "";
            // Clear dependent intent (case) before Alpine's asynchronous watcher or debounce.
            this.afterSelectionCleared();
        },
        setSelectedId(event) {
            this._notifySelectionChanged();
            this.resetSearch();
            this.selectedId = event.target.value;
        },
        hideResults() {
            this.show = false;
            this.highlightIndex = -1;
        },
        /**
         * Antwort uebernehmen — inkl. Leerzustand (Refs #1803).
         *
         * Vorher stand hier ``this.show = data.length > 0``; genau das war der
         * stumme Zweig. Die Schwelle ist dieselbe zwei Zeichen wie in der globalen
         * Suche: darunter ist „nichts gefunden" keine Aussage.
         */
        _applyResults(data) {
            this.highlightIndex = -1;
            this.results = data;
            this.searched = this.query.trim().length >= 2;
            this.show = data.length > 0 || this.searched;
        },
        selectByEvent(event) {
            const idx = parseInt(event.currentTarget.dataset.idx, 10);
            if (Number.isFinite(idx) && this.results[idx]) {
                this.selectItem(this.results[idx]);
                this.$refs?.clientInput?.focus();
            }
        },
        highlightByEvent(event) {
            const idx = parseInt(event.currentTarget.dataset.idx, 10);
            if (Number.isFinite(idx)) {
                this.highlightIndex = idx;
            }
        },
        moveHighlightUp() {
            this.moveHighlight(-1);
        },
        moveHighlightDown() {
            this.moveHighlight(1);
        },
        moveHighlight(delta) {
            if (!this.show || this.results.length === 0) return;
            this.highlightIndex =
                (this.highlightIndex + delta + this.results.length) %
                this.results.length;
        },
        confirmHighlight() {
            if (
                this.show &&
                this.highlightIndex >= 0 &&
                this.highlightIndex < this.results.length
            ) {
                this.selectItem(this.results[this.highlightIndex]);
            }
        },
        onInput() {
            // Ignore a pending debounce after selection; real input clears the flag.
            if (this._justSelected) return;
            this.highlightIndex = -1;
            this.selectionCleared = false;
            this.fetchResults();
        },
        onFocus() {
            if (!this.show && !this._justSelected) {
                this.fetchResults();
            }
        },
    };
    // Descriptors keep the getters live (no evaluation while copying).
    return Object.defineProperties(base, Object.getOwnPropertyDescriptors(extension));
}

document.addEventListener("alpine:init", () => {
    // The slot survives innerHTML swaps, including validation failures.
    Alpine.data("inlineClientDialog", () => ({
        _slot: null,
        _trigger: null,
        _open: false,
        _ownedInert: [],
        _generation: 0,
        _requestSequence: 0,
        _activeToken: null,
        _requests: null,
        _requestCleanups: [],
        _backgroundObserver: null,
        _focusListener: null,
        init() {
            this._slot = this.$el;
            this._requests = new WeakMap();
            this._focusListener = (event) => {
                const dialog = this._slot.querySelector('[role="dialog"]');
                if (this._open && dialog && !dialog.contains(event.target)) {
                    (this._focusables(dialog)[0] || dialog).focus();
                }
            };
            document.addEventListener("focusin", this._focusListener);
        },
        invalidateRequests() {
            this._generation++;
            this._activeToken = null;
        },
        _isCurrentRequest(xhr) {
            return this._activeToken !== null && this._requests.get(xhr) === this._activeToken;
        },
        beforeRequest(event) {
            const { target, xhr, requestConfig } = event.detail;
            if (target !== this._slot || !xhr) return;
            const source = requestConfig.elt;
            const cancel = source.hasAttribute("data-inline-client-cancel");
            if (cancel || !this._slot.contains(source)) {
                this.invalidateRequests();
                this._trigger = cancel ? this._trigger : source;
            }
            const token = {
                generation: this._generation,
                sequence: ++this._requestSequence,
                acceptsCreate: requestConfig.verb === "post" && !cancel,
            };
            this._activeToken = token;
            this._requests.set(xhr, token);
            // Listen on the source itself: detached forms still receive XHR events.
            const beforeResponse = (responseEvent) => {
                if (responseEvent.detail.xhr !== xhr || this._isCurrentRequest(xhr)) return;
                // Archive responses must reach the global purge even after cancellation.
                if (xhr.status === 403 && xhr.getResponseHeader("X-Facility-Archived") === "1") {
                    window.htmx.trigger(document.body, "htmx:responseError", responseEvent.detail);
                }
                responseEvent.preventDefault();
            };
            const onError = (errorEvent) => {
                if (errorEvent.detail.xhr !== xhr) return;
                // Keep the global facility-archive purge and reload authoritative.
                if (xhr.status === 403 && xhr.getResponseHeader("X-Facility-Archived") === "1") return;
                if (!this._isCurrentRequest(xhr)) {
                    errorEvent.stopPropagation();
                    return;
                }
                const message = this._slot.querySelector('[data-inline-client-error]');
                if (this._open && message) {
                    errorEvent.stopPropagation();
                    message.hidden = false;
                    message.focus();
                }
            };
            const errorEvents = ["htmx:responseError", "htmx:sendError", "htmx:timeout"];
            const completed = (completedEvent) => {
                // HTMX emits sendError/timeout after afterRequest in the same stack.
                if (completedEvent.detail.xhr === xhr) queueMicrotask(cleanup);
            };
            const cleanup = () => {
                source.removeEventListener("htmx:beforeOnLoad", beforeResponse);
                for (const name of errorEvents) source.removeEventListener(name, onError);
                source.removeEventListener("htmx:afterRequest", completed);
                this._requestCleanups = this._requestCleanups.filter((entry) => entry !== cleanup);
            };
            source.addEventListener("htmx:beforeOnLoad", beforeResponse);
            for (const name of errorEvents) source.addEventListener(name, onError);
            source.addEventListener("htmx:afterRequest", completed);
            this._requestCleanups.push(cleanup);
        },
        beforeSwap(event) {
            if (event.detail.target !== this._slot) return;
            if (event.detail.xhr && !this._isCurrentRequest(event.detail.xhr)) {
                event.detail.shouldSwap = false;
                event.preventDefault();
                return;
            }
            if (event.detail.xhr?.status >= 400) {
                event.detail.shouldSwap = false;
                return;
            }
            if (this._open) return;
            this._trigger = event.detail.requestConfig?.elt || document.activeElement;
        },
        afterSwap(event) {
            if (event.detail.target !== this._slot) return;
            if (event.detail.xhr && !this._isCurrentRequest(event.detail.xhr)) return;
            const dialog = this._slot.querySelector('[role="dialog"]');
            if (dialog) {
                // Escape can click Cancel as soon as the dialog is visible, before HTMX settles.
                const cancel = dialog.querySelector('[data-inline-client-cancel]');
                if (cancel) window.htmx.process(cancel);
                this._open = true;
                this._makeBackgroundInert();
                if (!this._backgroundObserver) {
                    this._backgroundObserver = new MutationObserver(() => {
                        if (this._open) this._makeBackgroundInert();
                    });
                    this._backgroundObserver.observe(document.body, { childList: true, subtree: true });
                }
                this.$nextTick(() => {
                    if (!dialog.isConnected || !this._open) return;
                    const target = dialog.querySelector('[aria-invalid="true"]') ||
                        dialog.querySelector('[autofocus]') || this._focusables(dialog)[0] || dialog;
                    target.focus();
                });
            } else if (this._open) {
                this._open = false;
                this._releaseBackground();
                let created = null;
                try {
                    const header = event.detail.xhr?.getResponseHeader("HX-Trigger-After-Swap");
                    if (this._requests.get(event.detail.xhr)?.acceptsCreate && this._isCurrentRequest(event.detail.xhr)) {
                        created = JSON.parse(header || "{}")["client-inline-created"] || null;
                    }
                } catch (_) { /* An absent selection event is a cancellation. */ }
                this.invalidateRequests();
                if (created) {
                    // Only a current response can publish a selection; ignore raw HX events.
                    window.dispatchEvent(new CustomEvent("client-inline-selected", { detail: created }));
                }
                this._restoreFocus(Boolean(created));
            }
        },
        _makeBackgroundInert() {
            let branch = this._slot.querySelector('[role="dialog"]') || this._slot;
            while (branch?.parentElement && branch !== document.body) {
                for (const sibling of branch.parentElement.children) {
                    if (sibling !== branch && !sibling.hasAttribute("inert")) {
                        sibling.setAttribute("inert", "");
                        this._ownedInert.push(sibling);
                    }
                }
                branch = branch.parentElement;
            }
        },
        _releaseBackground() {
            this._backgroundObserver?.disconnect();
            this._backgroundObserver = null;
            for (const element of this._ownedInert) element.removeAttribute("inert");
            this._ownedInert = [];
        },
        _isAvailable(element) {
            if (!element || !element.isConnected || element.matches(":disabled")) return false;
            for (let node = element; node; node = node.parentElement) {
                const style = window.getComputedStyle(node);
                if (node.hasAttribute("hidden") || node.hasAttribute("inert") ||
                    style.display === "none" || style.visibility === "hidden") return false;
            }
            return true;
        },
        _focusables(dialog) {
            return Array.from(dialog.querySelectorAll('a[href], button, input, select, textarea, [tabindex]'))
                .filter((element) => element.tabIndex >= 0 && this._isAvailable(element));
        },
        _restoreFocus(toInput) {
            const input = document.querySelector('#event-create-form [role="combobox"]');
            const target = !toInput && this._isAvailable(this._trigger) ? this._trigger : input;
            if (this._isAvailable(target)) target.focus();
        },
        onKeydown(event) {
            if (!this._open || event.defaultPrevented) return;
            if (event.key === "Escape" && !event.shiftKey && !event.ctrlKey && !event.altKey && !event.metaKey) {
                event.preventDefault();
                event.stopPropagation();
                this._slot.querySelector('[data-inline-client-cancel]')?.click();
            } else if (event.key === "Tab") {
                const dialog = this._slot.querySelector('[role="dialog"]');
                const items = this._focusables(dialog);
                const first = items[0];
                const last = items[items.length - 1];
                if (!first || !items.includes(document.activeElement) ||
                    (event.shiftKey ? document.activeElement === first : document.activeElement === last)) {
                    event.preventDefault();
                    (event.shiftKey ? last || dialog : first || dialog).focus();
                }
            }
        },
        destroy() {
            this.invalidateRequests();
            this._open = false;
            for (const cleanup of [...this._requestCleanups]) cleanup();
            document.removeEventListener("focusin", this._focusListener);
            this._releaseBackground();
        },
    }));
    /**
     * Rueckfrage vor dem Verwerfen von Zusatzfeld-Werten (Refs #1733).
     *
     * Am ``<form>`` der Personen-/Fall-Bearbeitung. Ein Typwechsel ODER das
     * Entfernen des Typs baut ``data_json`` komplett neu auf (E11,
     * ``merge_dynamic_data``) — die Werte des alten Typs sind danach weg und
     * nicht wiederherstellbar (das Audit haelt nur Feldnamen fest). Muster
     * ``confirmBulkStatus``: bedingt, CSP-konform, Text uebersetzbar aus dem
     * Template (``data-confirm-discard``); fehlt das Attribut, wird lieber
     * abgeschickt als blockiert.
     *
     * Ausloeser ist das **erfolgte Nachladen** des Zusatzfeld-Blocks
     * (htmx-Swap auf ``#dynamic-fields``) UND ein tatsaechlich vom
     * gespeicherten Ausgangstyp abweichender Select-Wert beim Submit (Refs
     * #1776 — vorher haengte die Rueckfrage NUR am Nachladen: ein
     * Weg-und-wieder-zurueck-Wechsel setzte ``_fieldsReloaded``, obwohl der
     * Rueckweg auf den gespeicherten Typ das Feldset seit #1758 wieder mit
     * den Original-Werten befuellt und dabei nichts verworfen wird — die
     * Rueckfrage feuerte trotzdem faelschlich). Der Ausgangswert kommt aus
     * ``data-original-document-type`` am Formular (vom Template aus dem
     * Server-Objekt gesetzt, nicht aus dem DOM zum Init-Zeitpunkt gelesen —
     * das waere bei einem sehr fruehen User-Wechsel vor Alpine-Init fragil).
     *
     * M24/AP4 (Refs #1738, ADR-039 §7): Seit Personen und Faelle Datei-
     * Anhaenge tragen koennen, verwirft derselbe Typwechsel zusaetzlich deren
     * Versionsketten (``discard_type_switch_file_chains``, soft-delete). Der
     * Text aus ``data-confirm-discard`` nennt darum beide Groessen — Feldwerte
     * UND Dateien. Die Mechanik hier bleibt unveraendert: welche Zahlen im Text
     * stehen, entscheidet allein die View (``_values_at_risk``); die Komponente
     * liest weiterhin nur das Attribut.
     */
    Alpine.data("confirmDynamicDataLoss", () => ({
        _fieldsReloaded: false,
        _originalDocType: null,
        init() {
            this._originalDocType = this.$el.dataset.originalDocumentType ?? "";
            // htmx ersetzt den *Inhalt* von #dynamic-fields (hx-swap
            // innerHTML), das Element selbst ueberlebt jeden Wechsel — der
            // Listener bleibt also ueber beliebig viele Swaps gueltig.
            const target = document.getElementById("dynamic-fields");
            if (!target) return;
            target.addEventListener("htmx:afterSwap", () => {
                this._fieldsReloaded = true;
            });
        },
        confirmDiscard(event) {
            const form = event && event.target;
            if (!form || typeof form.getAttribute !== "function") return;
            const consent = form.querySelector("input[name='confirm_data_loss']");
            if (consent) consent.value = "";
            // Explicit consent is checked by the server even if HTMX did not swap.
            if (!this._fieldsReloaded && !consent) return;
            // Refs #1776: zurueck auf den gespeicherten Ausgangstyp (Select-
            // Wert unveraendert) verwirft nichts — kein Grund fuer die
            // Rueckfrage. Fehlt das Select (theoretisch, z. B. gesperrter
            // Typ), bleibt das Verhalten wie zuvor (fail-safe: fragen).
            const select = form.querySelector("select[name='document_type']");
            if (select && select.value === this._originalDocType) return;
            const msg = form.getAttribute("data-confirm-discard");
            if (msg && !window.confirm(msg)) {
                event.preventDefault();
                return;
            }
            if (msg && consent) consent.value = "1";
        },
    }));

    /**
     * Faengt Enter-Submits in einzelnen Text-Eingaben ab (Refs #1776).
     *
     * Die Statistik-Exportformulare (Dashboard- UND Panel-Export) tragen
     * mehrere gleichrangige Submit-Buttons mit unterschiedlichem
     * ``formaction`` (CSV/PDF/JSON/XML/Sachbericht) im selben ``<form>``.
     * Ohne diesen Schutz loest die Enter-Taste in „Empfänger"/„Zweck" die
     * implizite Formularuebermittlung aus — der Browser waehlt dafuer den
     * ERSTEN Submit-Button im Formular, praktisch immer den CSV-Export,
     * inkl. eines unwiderruflichen, prune-exemptem Audit-Eintrags. Submit
     * bleibt damit ausschliesslich ueber einen expliziten Klick moeglich;
     * andere Tasten/Felder sind unberuehrt.
     */
    Alpine.data("suppressEnterSubmit", () => ({
        suppress(event) {
            event.preventDefault();
        },
    }));

    /**
     * Klientel-Autocomplete-Basis. Verwendet in cases/form.html und
     * workitems/form.html (zweite Stelle ohne Cases-Anbindung).
     * Initial-Werte (Pseudonym, Client-ID) und die Autocomplete-URL
     * kommen aus ``data-*``-Attributes auf dem x-data-Container.
     * Wichtig: ``$el`` zeigt im Event-Handler-Kontext (z.B. ``@input``)
     * auf das Input-Element, nicht auf den x-data-Container — daher
     * speichern wir die URL direkt im State.
     */
    Alpine.data("clientAutocomplete", () => _createAutocomplete());

    /**
     * Klientel- + Fall-Autocomplete fuer NewContact (events/create.html).
     * Erweitert ``clientAutocomplete`` um Cases-Loader und Stage-/
     * Anonymous-Auswertung. URLs werden in init() aus ``data-*`` gelesen
     * und im State gespeichert (``$el`` ist im Event-Handler-Kontext
     * nicht mehr der x-data-Container).
     */
    Alpine.data("eventClientAutocomplete", () =>
        _createAutocomplete(
            {
                anonymousAllowed: true,
                minStage: "",
                clientCases: [],
                casesState: "idle",
                _casesGen: 0,
                _casesClientId: "",
                selectedCaseId: "",
                _casesForClientUrl: "",
                // Refs #1813 (T4, §6.5): ?case=-Vorbelegung vom Server
                // (data-initial-case-id); wird in loadCasesForClient() beim
                // ERSTEN Laden angewendet und danach geloescht, damit ein
                // spaeterer manueller Personenwechsel den Fall nicht "festhaelt".
                _initialCaseId: "",
                // True while the type-specific fields are being reloaded.
                fieldsPending: false,
                init() {
                    this._initCommon();
                    this._casesForClientUrl = this.$el.dataset.casesForClientUrl || "";
                    this._initialCaseId = this.$el.dataset.initialCaseId || "";
                    // Stage initial NUR berechnen (kein Clear, Refs #2345):
                    // ``data-initial-client-id``/``-pseudonym`` kommen vom
                    // Server bereits geprueft — etwa die nach einer
                    // Mindest-Kontaktstufen-Ablehnung wiederhergestellte
                    // Zuordnung (``views/events.py``, derselbe Dokumentations-
                    // typ steht dabei bereits fest). Die volle
                    // ``updateAnonymousAllowed`` mit ihrem Clear-Nebeneffekt
                    // bleibt dem echten Typwechsel unten (``htmx:afterSwap``)
                    // vorbehalten — nur DORT hat der Browser keine Ahnung, ob
                    // die zuvor gewaehlte Person die neu verlangte Stufe
                    // erreicht.
                    this.$watch("selectedId", (id) => {
                        if (id !== this._casesClientId) this.loadCasesForClient(id);
                    });
                    this._updateStageInfo(this.$refs.docTypeSelect);
                    if (this.selectedId) {
                        this.loadCasesForClient(this.selectedId);
                    }
                    // Refs #1797: Die Stufen-/Anonym-Auswertung haengt am
                    // htmx-Lebenszyklus des Selects statt an einem eigenen
                    // ``@change`` im Template. Der Alpine-Handler hat selbst
                    // nie einen Request ausgeloest — die doppelten Swaps kamen
                    // aus ZWEI change-Events (synthetischer Autosave-Restore-
                    // Dispatch + Nutzerauswahl, geschlossen per ``hx-sync``).
                    // Am htmx-Lebenszyklus laeuft die Auswertung aber exakt
                    // einmal je REALEM Request (auch bei synthetischen Events
                    // und abgebrochenen Vorgaengern) und kann nicht mehr vom
                    // Swap-Kanal wegdriften.
                    // The evaluation waits for the swap of the type fields: the
                    // person can still keep the previous type in the type switch
                    // dialog (``document-type-switch.js``), and then nothing changes.
                    const docTypeSelect = this.$refs.docTypeSelect;
                    if (docTypeSelect) {
                        docTypeSelect.addEventListener("htmx:beforeRequest", () => {
                            this.fieldsPending = true;
                        });
                        const dynamicFields = this.$el.querySelector("#dynamic-fields");
                        dynamicFields?.addEventListener("htmx:afterSwap", (event) => {
                            // htmx:afterSwap bubbles: a swap inside the type fields must not
                            // clear the chosen person.
                            if (event.target !== dynamicFields) return;
                            this.updateAnonymousAllowed(docTypeSelect);
                        });
                        // Fires after the swap, also for failed requests; a replaced
                        // (aborted) request is followed by the next beforeRequest.
                        docTypeSelect.addEventListener("htmx:afterRequest", () => {
                            this.fieldsPending = false;
                        });
                    }
                },
                get notAnonymousAllowed() {
                    return !this.anonymousAllowed;
                },
                get showAnonymousHint() {
                    return this.anonymousAllowed && !this.selectedId;
                },
                get showCaseDropdown() {
                    return this.selectedId && this.clientCases.length > 0;
                },
                get showNoCasesHint() {
                    // Refs #1735: Ohne konfigurierte Cases-URL (Rolle darf
                    // ``cases_for_client`` nicht abrufen) wird gar nicht erst
                    // geladen — dann darf hier auch nicht "Kein offener Fall"
                    // stehen, das waere eine unbelegte Behauptung.
                    return this.selectedId && this._casesForClientUrl && this.casesState === "success" && this.clientCases.length === 0;
                },
                // Extension of the base search URL: the minimum contact level.
                buildAutocompleteUrl() {
                    const params = new URLSearchParams({ q: this.query });
                    if (this.minStage) params.set("min_stage", this.minStage);
                    return `${this._autocompleteUrl}?${params.toString()}`;
                },
                // Refs #2345: reine Berechnung OHNE Clear-Nebeneffekt — von
                // ``init()`` UND von ``updateAnonymousAllowed()`` genutzt, damit
                // beide dieselbe Ableitung aus dem aktuell gewaehlten <option>
                // teilen.
                _updateStageInfo(selectEl) {
                    if (!selectEl) return;
                    const opt = selectEl.options[selectEl.selectedIndex];
                    this.anonymousAllowed = !opt || !opt.dataset.minStage;
                    this.minStage = (opt && opt.dataset.minStage) || "";
                    // Refs #1803 (R1): Das Label der geforderten Stufe kommt
                    // serverseitig uebersetzt aus dem <option> — die Regel wird
                    // damit benennbar, ohne etwas ueber die gefilterte Menge zu
                    // verraten.
                    this.minStageLabel = (opt && opt.dataset.minStageLabel) || "";
                },
                updateAnonymousAllowed(selectEl) {
                    if (!selectEl) return;
                    // The stage is evaluated after the type fields swap, so a search
                    // typed meanwhile ran with the previous type's contact level:
                    // repeat it for the new type instead of dropping it.
                    const repeatSearch = this.show && this.unconfirmedQuery;
                    this.resetSearch();
                    this._updateStageInfo(selectEl);
                    if (this.minStage && this.selectedId) {
                        this._notifySelectionChanged();
                        this.selectedId = "";
                        this.query = "";
                        this.results = [];
                        this.loadCasesForClient("");
                        this.show = false;
                        this.searched = false;
                        // Refs #1803: der Reset war wortlos — fuer die Nutzerin
                        // verschwand eine Person, die sie eben noch gesehen hatte.
                        this.selectionCleared = true;
                    } else if (!this.minStage) {
                        this.selectionCleared = false;
                    }
                    if (repeatSearch) this.fetchResults();
                },
                afterSelect(item) {
                    this.loadCasesForClient(item.id);
                },
                afterSelectionCleared() {
                    this.loadCasesForClient("");
                },
                updateContextLink(event) {
                    const link = event.currentTarget;
                    const url = new URL(link.href);
                    url.searchParams.delete("client");
                    url.searchParams.delete("case");
                    if (this.selectedId) url.searchParams.set("client", this.selectedId);
                    const caseId = this.selectedCaseId || (this.caseContextPending ? this._initialCaseId : "");
                    if (caseId) url.searchParams.set("case", caseId);
                    link.href = url.toString();
                },
                get caseContextPending() {
                    return Boolean(this._initialCaseId && this.selectedId && this.selectedId === this._casesClientId);
                },
                // The type-field reload disables #dynamic-fields-fence, and a
                // disabled control is not part of the POST: a save during the
                // reload would store the contact without its type fields.
                get submitBlocked() {
                    return this.caseContextPending || this.fieldsPending;
                },
                guardSubmit(event) {
                    if (this.submitBlocked) event.preventDefault();
                },
                retryCases() {
                    return this.loadCasesForClient(this.selectedId);
                },
                loadCasesForClient(clientId) {
                    const gen = ++this._casesGen;
                    if (this._casesClientId && clientId !== this._casesClientId) this._initialCaseId = "";
                    this._casesClientId = clientId;
                    this.clientCases = [];
                    this.selectedCaseId = "";
                    this.casesState = "idle";
                    if (!clientId || !this._casesForClientUrl) {
                        this._initialCaseId = "";
                        return;
                    }
                    this.casesState = "loading";
                    const current = () => gen === this._casesGen && clientId === this.selectedId;
                    const url = `${this._casesForClientUrl}?client=${encodeURIComponent(clientId)}`;
                    return fetch(url, { credentials: "same-origin" })
                        .then((response) => {
                            if (!response.ok) throw new Error("Case request failed");
                            return response.json();
                        })
                        .then((data) => {
                            if (!current()) return;
                            if (!Array.isArray(data)) throw new Error("Invalid case response");
                            this.clientCases = data;
                            this.casesState = "success";
                            if (this._initialCaseId && data.some((c) => c.id === this._initialCaseId)) {
                                this.selectedCaseId = this._initialCaseId;
                            }
                            this._initialCaseId = "";
                        })
                        .catch(() => {
                            if (!current()) return;
                            this.casesState = "error";
                        });
                },
                setSelectedCaseId(event) { this.selectedCaseId = event.target.value; },
            },
        ),
    );

    /**
     * Person or case choice of a list filter (Refs #3343, components/_filter_autocomplete.html).
     * The base search against the filter's own endpoint, which answers ``{id, label}``.
     * Ids come from ``data-field-id`` and stay the same across the out-of-band swap of the
     * filter form, so htmx can restore the focus. Selecting or clearing fires ``change`` on
     * the hidden filter value; the filter panel's ``hx-trigger`` turns it into the list request.
     *
     * Unlike the form autocompletes, typed text is only a search: the hidden value keeps the
     * applied choice, as the list does, until a hit is chosen or the field is emptied.
     * Leaving the field without a choice shows the applied choice again.
     */
    Alpine.data("filterAutocomplete", () =>
        _createAutocomplete({
            _appliedLabel: "",
            _searchPending: false,
            _moreHits: false,
            init() {
                const fieldId = this.$el.dataset.fieldId;
                this.listboxId = `${fieldId}-list`;
                this.inputId = `${fieldId}-search`;
                this._initCommon();
                this._appliedLabel = this.query;
                this._continueTyping();
            },
            get hasSelection() {
                return this.selectedId !== "";
            },
            get searchesBesideChoice() {
                return this.hasSelection && this.query !== this._appliedLabel;
            },
            /** The server cut the open hit list; it names no number. */
            get showsMoreHint() {
                return this.hasVisibleResults && this._moreHits;
            },
            readResponse(response) {
                this._moreHits = response.headers.get("X-More-Results") === "1";
            },
            /** A response replaced the form while the user was typing: go on with the carried-over text. */
            _continueTyping() {
                const input = document.activeElement;
                if (input?.id !== this.inputId || !input.value.trim() || input.value === this.query) return;
                this.query = input.value;
                this.fetchResults();
            },
            setQuery(event) {
                const text = event.target.value;
                if (this.hasSelection && !text.trim()) {
                    this.clearSelection();
                    return;
                }
                this.resetSearch();
                this.query = text;
                this._justSelected = false;
                this._searchPending = true;
            },
            onInput() {
                // The debounced search is void after a choice, clearing, Escape or leaving the field.
                if (!this._searchPending) return;
                this._searchPending = false;
                this.fetchResults();
            },
            afterSelect(item) {
                this.query = item.label;
                this._applyFilter();
            },
            clearSelection() {
                this.resetSearch();
                this.query = "";
                this.selectedId = "";
                // Keep keyboard focus in the field without opening the hit list.
                this._justSelected = true;
                this.$refs.clientInput.focus();
                this._applyFilter();
            },
            /** Escape closes an open hit list only; the filter panel reacts to the next press. */
            closeHits(event) {
                if (!this.show || this.searchState === "error") return;
                event.preventDefault();
                event.stopPropagation();
                this._searchPending = false;
                this.resetSearch();
            },
            leaveField(event) {
                if (event.currentTarget.contains(event.relatedTarget)) return;
                this.resetSearch();
                this._searchPending = false;
                this.query = this._appliedLabel;
            },
            _applyFilter() {
                this._searchPending = false;
                this._appliedLabel = this.query;
                const value = this.$refs.filterValue;
                value.value = this.selectedId;
                value.dispatchEvent(new Event("change", { bubbles: true }));
            },
        }),
    );

    /**
     * Quick-Date-Buttons (Heute / Morgen / Nächste Woche / In 2 Wochen).
     *
     * Refs #709: Im ``@alpinejs/csp``-Build sind Method-Calls mit String-
     * Argumenten verboten (``setDate('today')`` lieferte stillschweigend
     * keine Reaktion → Date-Input blieb leer). Stattdessen vier benannte
     * Methoden ohne Argumente. Der Kalendertag in der Anwendungszeitzone
     * wird bei jedem Klick neu bestimmt, auch nach Mitternacht.
     *
     * Setzt das Ziel-Inputfeld via ``data-target-input``-Attribut.
     * ``$el`` ist im Click-Handler nicht mehr der x-data-Container,
     * deshalb merken wir uns die Target-ID in init().
     */
    Alpine.data("dateQuickButtons", () => ({
        _targetId: "",
        init() {
            this._targetId = this.$el.dataset.targetInput || "";
            this._timeZone = this.$el.dataset.appTimezone || undefined;
        },
        _commit(date, days = 0) {
            const parts = new Intl.DateTimeFormat("en", { timeZone: this._timeZone }).formatToParts(date);
            const { year, month, day } = Object.fromEntries(parts.map(({ type, value }) => [type, Number(value)]));
            // Add calendar days without changing the result at daylight-saving transitions.
            const val = new Date(Date.UTC(year, month - 1, day + days)).toISOString().slice(0, 10);
            const input = document.getElementById(this._targetId);
            if (!input) return;
            if (window.appDateFields) window.appDateFields.setISO(input, val);
            else input.value = val;
            input.dispatchEvent(new Event("input", { bubbles: true }));
            input.dispatchEvent(new Event("change", { bubbles: true }));
        },
        setToday() {
            this._commit(new Date());
        },
        setTomorrow() {
            this._commit(new Date(), 1);
        },
        setNextWeek() {
            // Refs #746: "Nächste Woche" = heute + 7 Tage (intuitiver als
            // "Freitag der nächsten Woche" mit variabler Distanz 8–14 Tage).
            this._commit(new Date(), 7);
        },
        setIn2Weeks() {
            this._commit(new Date(), 14);
        },
    }));
});
