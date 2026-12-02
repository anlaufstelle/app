/**
 * Alpine-Komponenten fuer Dashboards und Bulk-Toolbars (Workitems,
 * Retention-Proposals, Goals-Section).
 *
 * Alle Komponenten sind CSP-kompatibel (registriert via Alpine.data,
 * keine Inline-Objekte). Refs #669, #911.
 */

document.addEventListener("alpine:init", () => {
    Alpine.data("listBulkSelect", () => ({
        selected: [],
        init() { this.syncSelection(); },
        region() { return this.$el.closest("[data-list-bulk-region]"); },
        boxes() {
            return Array.from(this.region().querySelectorAll("[data-list-bulk-item]")).filter(
                (box) => !box.disabled && box.getClientRects().length > 0
            );
        },
        // Phones show the master checkbox above the cards, wider screens in the header row.
        masters() { return Array.from(this.region().querySelectorAll("[data-list-bulk-master]")); },
        syncSelection() {
            this.selected = Array.from(new Set(this.boxes().filter((box) => box.checked).map((box) => box.value)));
            this.region().querySelectorAll("[data-list-bulk-item]").forEach((box) => {
                box.checked = !box.disabled && this.selected.includes(box.value);
            });
            const all = this.boxes().length > 0 && this.boxes().every((box) => box.checked);
            this.masters().forEach((master) => {
                master.checked = all;
                master.indeterminate = this.selected.length > 0 && !all;
            });
        },
        toggleAll(event) {
            this.boxes().forEach((box) => { box.checked = event.target.checked; });
            this.syncSelection();
        },
        clear() {
            this.region().querySelectorAll("[data-list-bulk-item]").forEach((box) => { box.checked = false; });
            this.syncSelection();
            // The bar disappears with the selection: hand focus to a control that stays (#2946).
            const frame = this.region().closest("[data-list-frame]") || this.region();
            const next = frame.querySelector("[data-filter-panel-toggle], [data-list-bulk-item]:not(:disabled)");
            if (next) next.focus();
        },
        get selectionCount() { return this.selected.length; },
        get nothingSelected() { return this.selected.length === 0; },
    }));
    Alpine.data("workitemInboxFilters", () => ({
        open: false,
        summary: "",
        init() { this.updateSummary(); },
        toggle() { this.open = !this.open; },
        get ariaExpanded() { return String(this.open); },
        get panelClass() { return this.open ? "" : "max-md:hidden"; },
        updateSummary() {
            const status = this.$el.querySelector("#filter-status");
            const labels = Array.from(this.$el.querySelectorAll("select"))
                .filter(select => select.value !== (select.dataset.filterDefault ?? ""))
                .filter(select => select.name !== "done_period" || status?.value === "done")
                .map(select => `${select.labels[0].textContent.trim()}: ${select.selectedOptions[0].text}`);
            this.summary = labels.join(" · ");
        },
    }));
    /**
     * Aufgaben-Inbox Bulk-Auswahl (workitems/inbox.html). Reagiert
     * auf das Custom-Event ``workitem-bulk-clear`` aus dem Backend
     * (z.B. nach erfolgreichem Bulk-Submit), um die Auswahl zu leeren.
     */
    Alpine.data("workitemBulkSelect", () => ({
        selected: [],
        init() {
            // Refs #1148 (Folge-Feedback): Nach einer wegen fehlender
            // Berechtigung abgelehnten Bulk-Aktion rendert der Server die
            // betroffenen (blockierenden) Checkboxen bereits ``checked`` und
            // hebt die Karten hervor. Die Auswahl beim Laden einmal aus dem DOM
            // ableiten, damit die Bulk-Toolbar wieder aufgeht und der Zaehler
            // stimmt — sonst ginge die zuvor getroffene Auswahl verloren und die
            // Warnmeldung verloere den Bezug zur konkreten Aufgabe.
            this.syncFromDom();
        },
        allItemBoxes() {
            return Array.from(document.querySelectorAll("#inbox-content input[type=checkbox][name=workitem_ids]"));
        },
        itemBoxes() {
            return this.allItemBoxes().filter((box) => !box.disabled && !box.closest("details:not([open])"));
        },
        // Auswahl IMMER aus dem DOM ableiten — die Item-Checkboxen sind die
        // einzige Wahrheitsquelle. So bleiben Zaehler/Toolbar/Hidden-Inputs
        // konsistent, egal ob per Einzelklick, "Alle auswaehlen" oder
        // Wieder-Abwaehlen geaendert wird (Refs #1132).
        syncFromDom() {
            const boxes = this.itemBoxes();
            const next = [];
            boxes.forEach((b) => {
                if (b.checked) next.push(b.value);
            });
            this.selected = next;
            const master = document.getElementById("workitem-select-all");
            if (master) {
                master.checked = boxes.length > 0 && next.length === boxes.length;
                master.indeterminate = next.length > 0 && !master.checked;
            }
        },
        toggleAll(checked) {
            this.itemBoxes().forEach((b) => {
                b.checked = checked;
            });
            this.syncFromDom();
        },
        clear() {
            this.allItemBoxes().forEach((box) => { box.checked = false; });
            this.syncFromDom();
        },
        clearAndFocus() {
            this.clear();
            document.getElementById("workitem-select-all")?.focus();
        },
        get hasSelection() {
            return this.selected.length > 0;
        },
        get selectionCount() {
            return this.selected.length;
        },
        onToggleItem() {
            // CSP-Build (@alpinejs/csp): Bare-Method-Handler ohne Argument.
            // Das frueher genutzte ``toggle('<pk>')`` konnte der CSP-
            // Evaluator NICHT interpretieren (nur Property-Pfade, keine
            // Methodenaufrufe mit Literal-Argumenten) — der Einzelklick
            // blieb wirkungslos, die Toolbar oeffnete nie und der Zaehler
            // stimmte nach "Alle auswaehlen" + Abwaehlen nicht (Refs #1132).
            // Loesung: Auswahl nach jedem Checkbox-Change frisch aus dem DOM
            // lesen.
            this.syncFromDom();
        },
        onToggleAll() {
            // CSP-Build (@alpinejs/csp): Bare-Method-Handler bekommen das
            // native Event NICHT zuverlaessig — daher den Master-Checkbox-
            // State direkt aus dem DOM lesen statt aus event.target (Refs
            // #1023). Vermeidet zugleich die im CSP-Build verbotene
            // $event-Expression in der Bindung.
            const master = document.getElementById("workitem-select-all");
            this.toggleAll(!!master && master.checked);
        },
        syncFilters(event) {
            // Vor dem Bulk-Submit die *aktuellen* Werte der Inbox-Filter-
            // Selects in die versteckten ``filter_*``-Felder des
            // abgeschickten Forms schreiben (Refs #1132). Greift den live
            // gewaehlten Filter ab — auch wenn er nach dem Laden per Dropdown
            // geaendert wurde — damit der Server in dieselbe gefilterte Sicht
            // zurueckleitet.
            const form = event && event.target;
            if (!form || typeof form.querySelectorAll !== "function") return;
            form.querySelectorAll("[data-bulk-filter]").forEach((hidden) => {
                const sourceId = hidden.getAttribute("data-filter-source");
                const source = sourceId && document.getElementById(sourceId);
                if (source) hidden.value = source.value;
            });
        },
        confirmBulkStatus(event) {
            this.syncFilters(event);
            const form = event.target;
            if (form.elements.status.value !== "done") return;

            event.preventDefault();
            const dialog = this.$refs.bulkDoneDialog;
            dialog.returnValue = "";
            dialog.showModal();
        },
        submitConfirmedStatus(event) {
            if (event.target.returnValue === "confirm" && this.hasSelection) {
                document.getElementById("workitem-bulk-status-form").submit();
            }
        },
    }));

    /**
     * Retention-Dashboard Bulk-Toolbar (retention/partials/dashboard_content.html).
     * Reagiert auf ``retention-bulk-change``-Events der Proposal-Cards.
     */
    Alpine.data("retentionBulkSelect", () => ({
        count: 0,
        deferDays: 30,
        updateCount() {
            this.count = document.querySelectorAll(
                "[data-bulk-proposal]:checked"
            ).length;
        },
        selectVisible(checked) {
            document
                .querySelectorAll("[data-bulk-proposal]")
                .forEach((el) => {
                    el.checked = checked;
                });
            this.updateCount();
        },
        deselectAll() {
            this.selectVisible(false);
        },
        onSelectAll(event) {
            this.selectVisible(event.target.checked);
        },
        get hasCount() {
            return this.count > 0;
        },
    }));

    /** Proposal-Card mit Hold-Form-Toggle (retention/partials/proposal_card.html).
     *
     * ``notifyBulkChange`` ersetzt das Inline-``$dispatch('retention-bulk-change')``
     * an der Bulk-Auswahl-Checkbox — Function-Calls mit String-Argumenten sind
     * im ``@alpinejs/csp``-Build nicht erlaubt, daher muss der Dispatch über
     * eine Component-Method laufen.
     */
    Alpine.data("proposalCard", () => ({
        showHoldForm: false,
        toggleHoldForm() {
            this.showHoldForm = !this.showHoldForm;
        },
        notifyBulkChange() {
            this.$dispatch("retention-bulk-change");
        },
    }));

    /** Goal editors and short-lived drafts across successful HTMX swaps. */
    Alpine.data("goalsSection", () => ({
        editing: false,
        preserveDrafts(event) {
            const detail = event.detail;
            if (detail.target !== this.$el || this.$el.id !== "goals-section") return;
            if (detail.isError || detail.xhr.status >= 400) {
                detail.shouldSwap = false;
                return;
            }
            if (!detail.shouldSwap) return;
            const submitted = detail.requestConfig?.elt?.closest("form");
            const action = submitted?.getAttribute("hx-post");
            const drafts = Array.from(this.$el.querySelectorAll("form[hx-post]"))
                .filter((form) => form !== submitted)
                .map((form) => ({
                    action: form.getAttribute("hx-post"),
                    detailsOpen: form.closest("details")?.open,
                    formState: form.elements.namedItem("expected_form_state")?.value,
                    values: Array.from(form.querySelectorAll('input[type="text"], input[type="number"], input:not([type]), textarea'))
                        .filter((field) => field.value !== field.defaultValue)
                        .map((field) => ({ name: field.name, value: field.value })),
                    editing: form.querySelector("textarea") && form.closest('[x-data="goalsSection"].card')
                        ? Alpine.$data(form.closest('[x-data="goalsSection"].card')).editing : false,
                }));
            // Keep drafts in this callback only until this response has settled.
            // Alpine has initialized the replacement cards by afterSettle.
            const restore = (settled) => {
                if (settled.detail.xhr !== detail.xhr) return;
                document.removeEventListener("htmx:afterSettle", restore);
                const root = document.getElementById("goals-section");
                if (!root) return;
                const forms = Array.from(root.querySelectorAll("form[hx-post]"));
                for (const draft of drafts) {
                    const form = forms.find((item) => item.getAttribute("hx-post") === draft.action);
                    if (!form) continue;
                    for (const value of draft.values) {
                        const field = form.elements.namedItem(value.name);
                        if (field) field.value = value.value;
                    }
                    const details = form.closest("details");
                    if (details && draft.detailsOpen) {
                        details.open = true;
                        const state = form.elements.namedItem("expected_form_state");
                        if (state && draft.formState && draft.values.length) state.value = draft.formState;
                    }
                    const card = form.closest('[x-data="goalsSection"].card');
                    if (card && draft.editing) Alpine.$data(card).editing = true;
                }
                const form = forms.find((item) => item.getAttribute("hx-post") === action);
                const card = form?.closest('[x-data="goalsSection"].card');
                const editTrigger = form?.querySelector("textarea") && card && !Alpine.$data(card).editing
                    ? card.querySelector("[data-goal-edit-trigger]") : null;
                const summary = form?.closest("details")?.querySelector("summary");
                (editTrigger || summary || form?.querySelector('button[type="submit"], button:not([type])') || root).focus();
            };
            document.addEventListener("htmx:afterSettle", restore);
        },
        toggleEdit() {
            this.editing = !this.editing;
        },
        cancelEdit() {
            this.editing = false;
        },
        get isViewing() {
            return !this.editing;
        },
    }));
});
