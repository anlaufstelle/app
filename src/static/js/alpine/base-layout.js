/**
 * Alpine-Komponenten fuer das Basis-Layout (base.html + Partials):
 * Offline-Banner, globale Suche, Create-/Mobile-Menues.
 *
 * Alle Komponenten sind CSP-kompatibel (registriert via Alpine.data,
 * keine Inline-Objekte). Refs #669, #911.
 */

document.addEventListener("alpine:init", () => {
    /**
     * Globaler Offline/Sync/Conflict-Banner-State.
     * Reagiert auf @online/@offline window events und auf Custom-Events
     * von ``offline-queue.js`` / ``offline-store.js`` / ``offline-edit.js``.
     */
    Alpine.data("offlineStatus", () => ({
        offline: !navigator.onLine,
        serverUnavailable: navigator.onLine && document.body.hasAttribute("data-offline-shell") &&
            !location.pathname.startsWith("/offline/"),
        queueCount: 0,
        // Refs #1351/#1385 (M8/Task 4): blockierte Queue-Rows (conflict/dead)
        // getrennt von "pending" — der blaue Sync-Banner darf nicht mehr fuer
        // Records zaehlen, die der Auto-Replay ohnehin ausschliesst.
        queueBlocked: 0,
        cachedClients: 0,
        unsyncedCount: 0,
        conflictCount: 0,
        announcement: "",
        announcementQueue: [],
        announcementTimer: null,
        // Refs #2626: the queue counter could not be read (storage error).
        // The last known counts stay; only the state is flagged as unclear.
        queueUnreadable: false,
        unsyncedUnreadable: false,
        conflictUnreadable: false,
        clientsUnreadable: false,
        queueInitialized: false,
        conflictsInitialized: false,
        announce(key) {
            const message = this.$el.dataset[key];
            // Separate queue and edit events may report the same completion
            // turn. Conflict handling takes precedence over transfer completion.
            if (key === "conflictMessage") {
                this.announcementQueue = this.announcementQueue.filter((entry) => entry.key !== "syncCompleteMessage");
            } else if (key === "syncCompleteMessage" && this.announcementQueue.some((entry) => entry.key === "conflictMessage")) {
                return;
            }
            if (!message) {
                this.announcement = "";
                return;
            }
            if (this.announcementQueue.some((entry) => entry.message === message)) {
                return;
            }
            this.announcementQueue.push({ key, message });
            if (this.announcementTimer === null) {
                this.nextAnnouncement();
            }
        },
        nextAnnouncement() {
            this.announcement = "";
            // A separate DOM update also exposes a repeated identical message.
            this.announcementTimer = setTimeout(() => {
                const entry = this.announcementQueue.shift();
                this.announcement = entry ? entry.message : "";
                this.announcementTimer = null;
                if (this.announcementQueue.length) {
                    this.announcementTimer = setTimeout(() => {
                        this.announcementTimer = null;
                        this.nextAnnouncement();
                    }, 50);
                }
            }, 50);
        },
        destroy() {
            clearTimeout(this.announcementTimer);
            this.announcementTimer = null;
            this.announcementQueue = [];
        },
        onOnline() {
            const wasOffline = this.offline;
            this.offline = false;
            if (wasOffline) {
                this.announce(this.queueCount > 0 ? "onlineSyncMessage" : "onlineMessage");
            }
        },
        onOffline() {
            const wasOffline = this.offline;
            this.offline = true;
            this.serverUnavailable = false;
            if (!wasOffline) {
                this.announce("offlineMessage");
            }
        },
        onOfflineShellSync(event) {
            const result = event.detail?.facilityRevalidation;
            if (result === "refreshed" || result === "not-modified") this.serverUnavailable = false;
            if (result === "error" && navigator.onLine) this.serverUnavailable = true;
        },
        // Any unreadable change counter makes the "unclear" banner show; a
        // client count alone only hides its own number.
        get queueUnknown() {
            return this.queueUnreadable || this.unsyncedUnreadable || this.conflictUnreadable;
        },
        onQueueUnknownEvent() {
            this._markUnreadable("queueUnreadable");
        },
        onCountUnknownEvent(event) {
            const flag = {
                unsynced: "unsyncedUnreadable",
                conflict: "conflictUnreadable",
                clients: "clientsUnreadable",
            }[event && event.detail && event.detail.source];
            if (flag) this._markUnreadable(flag);
        },
        _markUnreadable(flag) {
            const wasUnknown = this.queueUnknown;
            this[flag] = true;
            if (!wasUnknown && this.queueUnknown) this.announce("queueUnknownMessage");
        },
        retryQueueCount() {
            if (window.offlineQueue && window.offlineQueue.refreshCount) {
                window.offlineQueue.refreshCount();
            }
            if (window.offlineEdit && window.offlineEdit.refreshCounts) {
                window.offlineEdit.refreshCounts();
            }
            if (window.offlineClient && window.offlineClient.refreshCountBadge) {
                window.offlineClient.refreshCountBadge();
            }
        },
        onQueueEvent(event) {
            this.queueUnreadable = false;
            const previousPending = this.queueCount;
            const previousConflicts = this.combinedConflictCount;
            this.queueCount = event.detail.pending;
            this.queueBlocked = event.detail.blocked;
            if (this.queueInitialized) {
                if (this.combinedConflictCount > previousConflicts) {
                    this.announce("conflictMessage");
                } else if (!this.offline && previousPending > 0 && this.queueCount === 0) {
                    this.announce("syncCompleteMessage");
                }
            }
            this.queueInitialized = true;
        },
        onClientsEvent(event) {
            this.clientsUnreadable = false;
            this.cachedClients = event.detail.count;
        },
        onUnsyncedEvent(event) {
            this.unsyncedUnreadable = false;
            this.unsyncedCount = event.detail.count;
        },
        onConflictEvent(event) {
            const previousConflicts = this.combinedConflictCount;
            this.conflictUnreadable = false;
            this.conflictCount = event.detail.count;
            if (this.conflictsInitialized && this.combinedConflictCount > previousConflicts) {
                this.announce("conflictMessage");
            }
            this.conflictsInitialized = true;
        },
        // CSP-Build erlaubt keine Function-Calls in x-show/x-bind — nur
        // Property-Pfade. Daher computed getters statt Methoden.
        get hasCachedClients() {
            return !this.clientsUnreadable && this.cachedClients > 0;
        },
        get isSingleCachedClient() {
            return this.cachedClients === 1;
        },
        get hasMultipleCachedClients() {
            return this.cachedClients > 1;
        },
        get hasUnsynced() {
            return !this.unsyncedUnreadable && this.unsyncedCount > 0;
        },
        get pendingTransferCount() {
            return this.unsyncedCount + this.queueCount;
        },
        get hasPendingTransfer() {
            return !this.queueUnknown && this.pendingTransferCount > 0;
        },
        get showSyncBanner() {
            return !this.offline && !this.serverUnavailable && !this.queueUnreadable && this.queueCount > 0;
        },
        get isSingleQueued() {
            return this.queueCount === 1;
        },
        get hasMultipleQueued() {
            return this.queueCount > 1;
        },
        // Refs #1351/#1385 (M8/Task 4): Konflikt-Banner-Zaehler = conflict+dead
        // (Events, bereits in conflictCount kombiniert) + blockierte
        // Queue-Rows (Task 2) — alles, was eine Nutzerentscheidung wartet.
        get combinedConflictCount() {
            return this.conflictCount + this.queueBlocked;
        },
        get showConflictBanner() {
            // Refs #2626: no decision offer on a number that could not be read.
            return (
                !this.offline &&
                !this.conflictUnreadable &&
                !this.queueUnreadable &&
                this.combinedConflictCount > 0
            );
        },
        get isSingleConflict() {
            return this.combinedConflictCount === 1;
        },
        get hasMultipleConflict() {
            return this.combinedConflictCount > 1;
        },
    }));

    /**
     * Gemeinsamer Zustand beider Nav-Suchfelder (Refs #1803).
     *
     * Sidebar und mobiles Overlay rendern dasselbe Partial
     * (``partials/_search_field.html``) und brauchen deshalb dieselbe
     * Oberflaeche. Die Fabrik gibt jedes Mal ein frisches Objekt zurueck —
     * NICHT spreaden/Object.assign'en, das wuerde die Getter zu Werten
     * einfrieren.
     */
    const searchFieldState = () => ({
        q: "",
        open: false,
        active: -1,
        limited: false,
        status: "",
        onList: false,
        /**
         * Refs #2946: On a list page (``data-list-search`` on the field) the
         * header field is that list's search. Typing writes the term into the
         * hidden ``q`` of the list's filter form and lets htmx reload the
         * list; the dropdown of the global search only opens on request.
         */
        init() {
            this.onList = this.$refs.input.hasAttribute("data-list-search") && !!this.listQuery();
            this.$root.addEventListener("htmx:beforeRequest", () => {
                this.limited = false;
            });
            // The limit is reported inside the dropdown; without stopping the
            // event here, htmx-errors.js would repeat it as a toast.
            this.$root.addEventListener("htmx:responseError", (event) => {
                if (!event.detail.xhr || event.detail.xhr.status !== 429) return;
                event.stopPropagation();
                this.listbox().replaceChildren();
                this.active = -1;
                this.limited = true;
            });
            this.$root.addEventListener("htmx:afterSwap", () => this.indexOptions());
            if (!this.onList) return;
            this.q = this.listQuery().value;
            // Chips, reset and saved views change the term without this field.
            document.body.addEventListener("htmx:afterSettle", () => {
                const hidden = this.listQuery();
                if (hidden && document.activeElement !== this.$refs.input) this.q = hidden.value;
            });
            // Typing replaces the address instead of adding one history entry per pause.
            document.body.addEventListener("htmx:beforeHistoryUpdate", (event) => {
                const elt = event.detail.requestConfig && event.detail.requestConfig.elt;
                if (elt && elt.matches && elt.matches("[data-list-search-query]")) event.detail.history.type = "replace";
            });
        },
        // Looked up on every use: the filter form is replaced with each list response.
        listQuery() { return document.querySelector("[data-list-search-query]"); },
        listbox() { return this.$root.querySelector('[role="listbox"]'); },
        options() { return Array.from(this.$root.querySelectorAll('[role="option"]')); },
        setQ(event) {
            this.q = event.target.value;
            this.active = -1;
            // IME: wait for the finished word (compositionend calls this again).
            if (event.isComposing) return;
            if (!this.onList) {
                // Elsewhere htmx loads the dropdown from its own input trigger. A list
                // page that rendered no toolbar has no such trigger: load on typing.
                if (this.$refs.input.hasAttribute("data-list-search")) this.loadGlobal(400);
                return;
            }
            clearTimeout(this.listTimer);
            this.listTimer = setTimeout(() => this.filterList(), 300);
            if (this.q.trim().length < 2) this.open = false;
            else if (this.open) this.loadGlobal(400);
        },
        filterList() {
            const hidden = this.listQuery();
            if (!window.htmx || !hidden || hidden.value === this.q) return;
            hidden.value = this.q;
            htmx.trigger(hidden, "list-search");
        },
        get listSearchPadding() {
            return this.showGlobalHint ? "pr-24 min-[400px]:pr-44 md:pr-56" : "pr-12";
        },
        get listSearchClearPosition() {
            return this.showGlobalHint ? "right-12 min-[400px]:right-32 md:right-44" : "right-1";
        },
        clearListSearch() {
            clearTimeout(this.listTimer);
            clearTimeout(this.globalTimer);
            this.q = "";
            this.close();
            this.filterList();
            this.$refs.input.focus();
        },
        loadGlobal(delay) {
            clearTimeout(this.globalTimer);
            if (window.htmx) this.globalTimer = setTimeout(() => htmx.trigger(this.$refs.input, "global-search"), delay || 0);
        },
        /** "Überall suchen": opens or closes the dropdown of the global search. */
        toggleGlobal() {
            this.$refs.input.focus();
            this.open = !this.open;
            this.active = -1;
            if (this.open) this.loadGlobal();
        },
        /**
         * Arrow keys move through the options while focus stays in the field
         * (``aria-activedescendant``); Enter opens the marked option. On a
         * list page Arrow-down is also the way to open the dropdown.
         */
        onKey(event) {
            const down = event.key === "ArrowDown";
            const up = event.key === "ArrowUp";
            if (event.key === "Enter" && this.hasResults && this.active >= 0) {
                event.preventDefault();
                this.options()[this.active].click();
                return;
            }
            if (!down && !up) return;
            if (!this.hasResults) {
                if (down && this.onList && this.q.trim().length >= 2) {
                    event.preventDefault();
                    this.open = true;
                    this.loadGlobal();
                }
                return;
            }
            const options = this.options();
            if (!options.length) return;
            event.preventDefault();
            if (this.active < 0) this.active = down ? 0 : options.length - 1;
            else this.active = (this.active + (down ? 1 : -1) + options.length) % options.length;
            options.forEach((option, index) => {
                option.setAttribute("aria-selected", index === this.active ? "true" : "false");
            });
            if (options[this.active].scrollIntoView) options[this.active].scrollIntoView({ block: "nearest" });
        },
        indexOptions() {
            this.active = -1;
            const options = this.options();
            options.forEach((option, index) => {
                option.id = this.$root.dataset.optionPrefix + index;
                option.setAttribute("aria-selected", "false");
            });
            // Footer jumps are not hits. Marked ones (``data-search-action``,
            // Refs #3188) are counted; otherwise the last option is the link
            // to the full search.
            const actions = options.filter((option) => option.hasAttribute("data-search-action")).length;
            const hits = actions ? options.length - actions : Math.max(options.length - 1, 0);
            this.status = hits
                ? (this.$root.dataset.statusCount || "").replace("{count}", hits)
                : this.$root.dataset.statusNone || "";
        },
        /**
         * Enter refreshes a local list with its current filters; a term the
         * pause already sent is not sent again. The full search starts at
         * two characters.
         *
         * Der HTMX-Live-Trigger haengt am ``input``-Event; Enter aendert den
         * Feldwert nicht und feuert deshalb keinen zweiten Request (das war
         * das Doppel-Request-Risiko des Formular-Wrappers). Unterhalb der
         * Schwelle wird der Submit unterdrueckt, weil ``/search/`` dann
         * ohnehin nur den Hinweiszustand zeigen wuerde.
         */
        submitSearch(event) {
            if (event.currentTarget?.hasAttribute("data-local-search")) {
                clearTimeout(this.listTimer);
                clearTimeout(this.globalTimer);
                this.close();
                if (this.listQuery() && window.htmx) {
                    event.preventDefault();
                    this.q = this.$refs.input.value;
                    this.filterList();
                }
                return;
            }
            if (this.q.trim().length < 2) {
                event.preventDefault();
            }
        },
        focus() {
            if (!this.onList) this.open = true;
        },
        close() {
            this.open = false;
            this.active = -1;
        },
        escape() {
            this.close();
            // On a list page the term is the list's filter: Escape only closes.
            if (!this.onList) this.q = "";
        },
        // CSP-Build erlaubt nur Property-Pfade — daher computed getters.
        get hasResults() {
            return this.open && (this.onList ? this.q.trim().length >= 2 : this.q.length > 0);
        },
        get showGlobalHint() {
            return this.onList && this.q.trim().length >= 2;
        },
        get activeId() {
            return this.hasResults && this.active >= 0 ? this.$root.dataset.optionPrefix + this.active : "";
        },
        get ariaExpanded() {
            return this.hasResults ? "true" : "false";
        },
    });

    /** Sidebar-Suche mit Dropdown. */
    Alpine.data("globalSearch", searchFieldState);

    /** Mobile „Mehr"-Dropdown inkl. eingebettetem Search-Overlay. */
    Alpine.data("mobileMore", () => ({
        moreOpen: false,
        searchOpen: false,
        revealFocusedItem(event) {
            if (this.moreOpen && event.target && typeof event.target.scrollIntoView === "function") {
                event.target.scrollIntoView({ block: "nearest" });
            }
        },
        toggleMore() {
            this.moreOpen = !this.moreOpen;
        },
        /**
         * Refs #1861: Das Overlay ist im DOM ein GESCHWISTER des Mehr-Dropdowns,
         * kein Kind. Blieb ``moreOpen`` beim Aufklappen stehen, lag ein Tap ins
         * Suchfeld ausserhalb des Dropdowns, feuerte dessen ``@click.away``
         * (``closeAll``) — und das schloss das Overlay wieder. Wer die Suche
         * benutzen wollte, schloss sie damit. Das Dropdown geht deshalb zu,
         * sobald die Suche aufgeht; sein ``click.away`` kann dann nicht mehr
         * greifen, und das halb verdeckte Dropdown verschwindet aus dem Bild.
         */
        toggleSearch() {
            this.searchOpen = !this.searchOpen;
            if (this.searchOpen) {
                this.moreOpen = false;
            }
        },
        closeAll() {
            this.moreOpen = false;
            this.searchOpen = false;
        },
        closeSearch() {
            this.searchOpen = false;
        },
        // Refs #1059 (A11Y-029): Escape auf dem Mehr-Dropdown. Der Guard auf
        // ``moreOpen`` haelt die Taste folgenlos, solange nur das
        // Such-Overlay offen ist (``toggleSearch`` schliesst das Dropdown) —
        // sonst risse der Fokus aus dem Suchfeld zurueck auf den Mehr-Knopf.
        closeMoreWithFocus() {
            if (!this.moreOpen) {
                return;
            }
            this.moreOpen = false;
            if (this.$refs.moreTrigger) {
                this.$refs.moreTrigger.focus();
            }
        },
        // CSP-Build: String-Getter statt Inline-Ausdruck in :aria-expanded.
        get ariaMoreExpanded() {
            return this.moreOpen ? "true" : "false";
        },
        get ariaSearchExpanded() {
            return this.searchOpen ? "true" : "false";
        },
    }));

    /**
     * Mobile-Search-Overlay-Inputfeld; fokussiert sich beim OEFFNEN.
     *
     * Refs #1861: Der Fokus hing bis dahin an ``init`` — das laeuft einmal beim
     * Seitenaufbau, waehrend das Overlay per ``x-show`` + ``x-cloak`` versteckt
     * ist. ``focus()`` auf ein ``display:none``-Element ist wirkungslos, und
     * ``x-show`` re-mountet die Komponente beim Oeffnen nicht (anders als
     * ``x-if``); der Hook lief also genau einmal, und zwar zum falschen
     * Zeitpunkt. ``$watch`` haengt ihn an den Zustandswechsel: ``searchOpen``
     * kommt aus dem umschliessenden ``mobileMore``-Scope, das ``x-ref="input"``
     * liegt unveraendert am Feld (``partials/_search_field_control.html``).
     */
    Alpine.data("mobileSearchInput", () => {
        const state = searchFieldState();
        const initSearch = state.init;
        state.init = function () {
            initSearch.call(this);
            this.$watch("searchOpen", (open) => {
                if (open) {
                    this.$nextTick(() => this.$refs.input.focus());
                }
            });
        };
        return state;
    });
});
