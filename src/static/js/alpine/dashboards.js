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
            this.describeSorting();
        },
        // Lists that drop the selection when sorted say so at the sort controls, too (#3368).
        describeSorting() {
            const hint = this.region().querySelector("[data-list-sort-hint]");
            const frame = this.region().closest("[data-list-frame]");
            if (!hint || !frame) return;
            frame.querySelectorAll("[data-list-sort-select], [data-list-sort-link]").forEach((control) => {
                if (this.selected.length) control.setAttribute("aria-describedby", hint.id);
                else control.removeAttribute("aria-describedby");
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

    // Refs #3204: panels of the goal cards. A button with data-disclosure opens or
    // closes the element named by its aria-controls (hidden attribute) and every
    // button naming that element follows in aria-expanded. data-replaces hides the
    // named element while the panel is open, data-group keeps one panel of a goal
    // open, data-focus-first moves the focus into the first field on opening.
    const disclosureButtons = (id) => Array.from(document.querySelectorAll(`[data-disclosure][aria-controls="${id}"]`));

    function setPanel(id, open) {
        const panel = document.getElementById(id);
        if (!panel) return null;
        if (open && panel.dataset.group) {
            document.querySelectorAll(`[data-group="${panel.dataset.group}"]`).forEach((other) => {
                if (other !== panel && !other.hidden) setPanel(other.id, false);
            });
        }
        panel.hidden = !open;
        const replaced = panel.dataset.replaces ? document.getElementById(panel.dataset.replaces) : null;
        if (replaced) replaced.hidden = open;
        disclosureButtons(id).forEach((button) => button.setAttribute("aria-expanded", open ? "true" : "false"));
        return panel;
    }

    function focusFirstField(panel) {
        if (!panel || panel.dataset.focusFirst === undefined) return;
        const field = panel.querySelector('input:not([type="hidden"]), select, textarea, button');
        if (field) field.focus();
    }

    function toggleDisclosure(button) {
        const id = button.getAttribute("aria-controls");
        const panel = document.getElementById(id);
        if (!panel) return;
        const open = panel.hidden;
        setPanel(id, open);
        if (open) focusFirstField(panel);
    }

    // "Abbrechen": close, drop the entries and give the focus back to the opening button.
    function cancelDisclosure(id) {
        const panel = setPanel(id, false);
        if (!panel) return;
        const form = panel.tagName === "FORM" ? panel : panel.querySelector("form");
        if (form) {
            form.reset();
            const state = form.elements.namedItem("expected_form_state");
            // Assigning a hidden input's value also changes its default value.
            if (state?.dataset.serverFormState !== undefined) {
                state.value = state.dataset.serverFormState;
                delete state.dataset.serverFormState;
            }
            form.querySelectorAll('input[name="title"]').forEach((field) => field.setCustomValidity(""));
        }
        const trigger = disclosureButtons(id)[0];
        if (trigger) trigger.focus();
    }

    function validateTitle(field, emptyTitleMessage) {
        if (field instanceof HTMLInputElement && field.name === "title" && field.required) {
            field.setCustomValidity(field.value && !field.value.trim() ? emptyTitleMessage : "");
        }
    }

    function handleDisclosure(root, event) {
        const cancel = event.target.closest("[data-disclosure-cancel]");
        if (cancel && root.contains(cancel)) {
            cancelDisclosure(cancel.dataset.disclosureCancel);
            return;
        }
        const button = event.target.closest("[data-disclosure]");
        if (button && root.contains(button)) toggleDisclosure(button);
    }

    Alpine.data("episodeSection", () => ({
        onClick(event) {
            handleDisclosure(this.$el, event);
        },
        preserveCardsInFragment(event) {
            const { target, fragment } = event.detail;
            if (target !== this.$el || !fragment) return;
            for (const panel of this.$el.querySelectorAll('[data-episode-body], form[id$="-assign"]')) {
                const next = fragment.getElementById(panel.id);
                if (!next) continue;
                if (!panel.hidden) {
                    next.hidden = false;
                    fragment.querySelector(`[aria-controls="${panel.id}"]`)?.setAttribute("aria-expanded", "true");
                }
                // Keep the new list of eligible contacts, carrying over only a still valid choice.
                if (panel.tagName === "FORM") {
                    const selected = panel.elements.namedItem("event_id").value;
                    if (!selected) continue;
                    const field = next.elements.namedItem("event_id");
                    if (Array.from(field.options).some(option => option.value === selected)) field.value = selected;
                }
            }
        },
        preserveOpenCards(event) {
            const detail = event.detail;
            if (detail.target !== this.$el || !detail.shouldSwap || detail.isError) return;
            const openCards = Array.from(this.$el.querySelectorAll("[data-episode-body]:not([hidden])"), (body) => body.id);
            const focusId = detail.requestConfig?.elt?.closest("form")?.dataset.focusAfter;
            const restore = (settled) => {
                if (settled.detail.xhr !== detail.xhr) return;
                document.removeEventListener("htmx:afterSettle", restore);
                const fresh = document.getElementById("episodes-section");
                if (!fresh) return;
                for (const id of openCards) setPanel(id, true);
                (document.getElementById(focusId) || fresh).focus();
            };
            document.addEventListener("htmx:afterSettle", restore);
        },
    }));

    // Each case contact owns its editor. Native, named disclosures also work without scripts.
    Alpine.data("caseContact", () => ({
        // Declare the row locally so Alpine does not share it through the enclosing section.
        row: null,
        editing: false,
        init() {
            this.row = this.$root;
            this.editing = Boolean(this.row.querySelector("[data-contact-editor] form"));
        },
        closeMenu() {
            this.row.querySelector("details").open = false;
        },
        closeWithFocus() {
            const menu = this.row.querySelector("details");
            if (!menu.open) return;
            menu.open = false;
            menu.querySelector("summary").focus();
        },
        editorLoaded() {
            this.closeMenu();
            this.editing = true;
            this.$nextTick(() => this.row.querySelector("[data-contact-editor] select")?.focus());
        },
        onEditorClick(event) {
            if (!event.target.closest("[data-cancel-contact]")) return;
            event.preventDefault();
            this.cancelEditor();
        },
        cancelEditor() {
            this.row.querySelector("[data-contact-editor]").replaceChildren();
            this.editing = false;
            this.$nextTick(() => {
                const trigger = this.row.querySelector("[data-assign-contact]") || this.row.querySelector("summary");
                // x-show may reveal the assignment link only on the next frame.
                if (trigger.style.display === "none") requestAnimationFrame(() => trigger.focus());
                else trigger.focus();
            });
        },
    }));

    // Keep the original options out of the reactive state. The browser submits only the current goal's steps.
    Alpine.data("contactAssignment", () => {
        let options;
        function filter(form, selected) {
            const goal = form.querySelector("[name=goal_id]");
            const steps = form.querySelector("[name=milestone_id]");
            const matches = options.filter(option => option.dataset.goal === goal.value);
            steps.replaceChildren(steps.options[0], ...matches);
            steps.value = matches.some(option => option.value === selected) ? selected : "";
            steps.disabled = !matches.length;
            steps.closest("label").hidden = !matches.length;
        }
        return {
            init() {
                const steps = this.$root.querySelector("[name=milestone_id]");
                if (!steps) return;
                options = Array.from(steps.querySelectorAll("option[data-goal]"));
                filter(this.$root, steps.value);
            },
            refreshGoals(cards) {
                const goal = this.$root.elements.namedItem("goal_id");
                if (!goal) return;
                const selected = goal.value;
                const step = this.$root.elements.namedItem("milestone_id").value;
                goal.replaceChildren(goal.options[0]);
                options = [];
                for (const card of cards) {
                    const title = card.querySelector("[data-goal-title]");
                    const id = title.dataset.goalTitle;
                    goal.add(new Option(title.textContent, id, false, id === selected));
                    for (const item of card.querySelectorAll("[data-milestone-title]")) {
                        const option = new Option(item.textContent, item.dataset.milestoneTitle);
                        option.dataset.goal = id;
                        options.push(option);
                    }
                }
                filter(this.$root, step);
            },
            changeGoal() {
                filter(this.$root, "");
            },
        };
    });

    // Keep contact labels and open selectors current without replacing an unfinished assignment.
    function refreshContactGoals(section) {
        const titles = new Map();
        for (const node of section.querySelectorAll("[data-goal-title], [data-milestone-title]")) {
            titles.set(node.dataset.goalTitle || node.dataset.milestoneTitle, node.textContent);
        }
        for (const label of document.querySelectorAll("[data-contact-goal]")) {
            const goal = titles.get(label.dataset.contactGoal);
            const step = titles.get(label.dataset.contactStep);
            if (goal) label.textContent = step ? goal + " › " + step : goal;
        }
        const cards = section.querySelectorAll("[data-goal-card]");
        for (const form of document.querySelectorAll("[data-contact-editor] form")) {
            Alpine.$data(form).refreshGoals(cards);
        }
    }

    /** Goal cards: panels, title check, open panels and drafts across successful HTMX swaps. */
    Alpine.data("goalsSection", () => ({
        onClick(event) {
            handleDisclosure(this.$el, event);
        },
        // A title of blanks fails in the browser, at the field, like an empty one.
        checkTitle(event) {
            validateTitle(event.target, this.$el.dataset.emptyTitleMessage);
        },
        preserveDrafts(event) {
            const detail = event.detail;
            if (detail.target !== this.$el || this.$el.id !== "goals-section") return;
            if (detail.isError || detail.xhr?.status >= 400) {
                detail.shouldSwap = false;
                return;
            }
            if (!detail.shouldSwap) return;
            const root = this.$el;
            const submitted = detail.requestConfig?.elt?.closest("form");
            const focusId = submitted?.dataset.focusAfter;
            // Every panel keeps its state; the form panel that was sent closes.
            const panels = new Map();
            for (const button of document.querySelectorAll("[data-disclosure][aria-controls]")) {
                const id = button.getAttribute("aria-controls");
                const panel = document.getElementById(id);
                if (!panel || panels.has(id) || !root.contains(panel)) continue;
                const sent = submitted && panel.dataset.focusFirst !== undefined && panel.contains(submitted);
                panels.set(id, !panel.hidden && !sent);
            }
            const drafts = Array.from(root.querySelectorAll("form[id][data-focus-first]"))
                .filter((form) => form !== submitted)
                .map((form) => ({
                    id: form.id,
                    formState: form.elements.namedItem("expected_form_state")?.value,
                    values: Array.from(form.querySelectorAll('input[type="text"], input[type="number"], input:not([type]), textarea, select'))
                        .filter((field) => {
                            const initial = field instanceof HTMLSelectElement
                                ? (field.querySelector("option[selected]") ?? field.options[0])?.value
                                : field.defaultValue;
                            return field.value !== initial;
                        })
                        .map((field) => ({ name: field.name, value: field.value })),
                }));
            // Keep drafts in this callback only until this response has settled.
            const restore = (settled) => {
                if (settled?.detail.xhr !== detail.xhr) return;
                document.removeEventListener("htmx:afterSettle", restore);
                const fresh = document.getElementById("goals-section");
                if (!fresh) return;
                // An open editor or confirmation can share an action bar with a closed panel.
                for (const [id, open] of panels) {
                    if (!open) setPanel(id, false);
                }
                for (const [id, open] of panels) {
                    if (open) setPanel(id, true);
                }
                for (const draft of drafts) {
                    const form = document.getElementById(draft.id);
                    if (!form || !fresh.contains(form) || !draft.values.length) continue;
                    for (const value of draft.values) {
                        const field = form.elements.namedItem(value.name);
                        if (!field) continue;
                        if (
                            field instanceof HTMLSelectElement &&
                            !Array.from(field.options).some((option) => option.value === value.value)
                        ) continue;
                        field.value = value.value;
                        validateTitle(field, fresh.dataset.emptyTitleMessage);
                    }
                    // A started edit keeps the state it was opened on, so a change by others is noticed.
                    const state = form.elements.namedItem("expected_form_state");
                    if (state && draft.formState) {
                        state.dataset.serverFormState = state.value;
                        state.value = draft.formState;
                    }
                }
                if (detail.fragment) return;
                refreshContactGoals(fresh);
                const target = (focusId && document.getElementById(focusId)) || fresh;
                target.focus();
            };
            // OOB swaps run synchronously and carry a fragment instead of an XHR.
            if (detail.fragment) queueMicrotask(restore);
            else document.addEventListener("htmx:afterSettle", restore);
        },
    }));

    /** "Neues Wirkungsziel" in the region head: opens a closed region first, then the form. */
    Alpine.data("goalCreateTrigger", () => ({
        start() {
            const id = this.$el.getAttribute("aria-controls");
            const regionElement = this.$el.closest('[x-data="collapsibleGroup"]');
            const region = regionElement ? Alpine.$data(regionElement) : null;
            if (region && !region.open) {
                region.open = true;
                this.$nextTick(() => focusFirstField(setPanel(id, true)));
                return;
            }
            toggleDisclosure(this.$el);
        },
    }));
});
