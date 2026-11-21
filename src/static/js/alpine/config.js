/**
 * Alpine-Komponenten für die Config-UI (M0, Refs #1056).
 *
 * CSP-kompatibel (registriert via Alpine.data, keine Inline-Objekte, nur
 * benannte Property-/Methoden-Pfade) — kompatibel mit dem @alpinejs/csp-Build.
 * Muss VOR alpine-csp.min.js geladen werden (siehe base.html).
 */

document.addEventListener("alpine:init", () => {
    /**
     * Ein-/Ausklappen der Live-Formularvorschau im DocumentType-Detail (P11).
     *
     * Nur Show/Hide-Zustand — das eigentliche Formular lädt HTMX aus dem echten
     * Event-Formular-Partial (kein JS-Duplikat der Feld-Renderer). Der
     * Ausgangszustand kommt CSP-konform aus ``data-start-open`` des
     * Wurzelelements (kein Inline-Argument).
     */
    Alpine.data("configPreview", () => ({
        open: true,
        init() {
            // data-start-open="false" startet eingeklappt; alles andere (inkl.
            // fehlendem Attribut) bleibt offen.
            this.open = this.$el.dataset.startOpen !== "false";
        },
        toggle() {
            this.open = !this.open;
        },
        get ariaExpanded() {
            return this.open ? "true" : "false";
        },
        get rotateClass() {
            return this.open ? "rotate-180" : "";
        },
    }));

    Alpine.data("documentTypeEntityFields", () => ({
        init() {
            const root = this.$el;
            const find = (name) => root.querySelector("[name='" + name + "']");
            const read = (key) => JSON.parse(root.dataset[key] || "{}") || {};
            this.select = find("entity_type");
            this.systemTypeSelect = find("system_type");
            this.reportKeySelect = find("report_key");
            this.minContactStageSelect = find("min_contact_stage");
            this.tally = find("tally_enabled");
            this.sensitivity = find("sensitivity");
            this.active = find("is_active");
            this.eventSection = root.querySelector("[data-event-settings]");
            this.eventFields = (root.dataset.entityScopedFields || "").split(/\s+/).filter(Boolean)
                .map(find).filter(Boolean).map((field) => ({
                    field, wrapper: field.closest("div"), locked: field.disabled,
                }));
            this.minContactStageDefaults = this.readPairs(root.dataset.minContactStageDefaults);
            this.reportKeyDefaults = this.readPairs(root.dataset.reportKeyDefaults);
            this.reportKeyBindings = read("reportKeyBindings");
            this.reportKeyWarnings = read("reportKeyWarnings");
            this.tallyFeedback = read("tallyFeedback");
            this.reportKeyTouched = root.dataset.bound === "true" || Boolean(this.reportKeySelect?.value);
            this.reportKeySelect?.addEventListener("change", () => {
                this.reportKeyTouched = true;
                this.renderReportKeyBindings();
            });
            this.systemTypeSelect?.addEventListener("change", () => this.applySystemType());
            this.minContactStageSelect?.addEventListener("change", () => { this.stageProposed = false; });
            for (const field of [this.select, this.minContactStageSelect, this.tally, this.sensitivity, this.active]) {
                field?.addEventListener("change", () => this.renderDependencies());
            }
            this.renderDependencies();
            this.renderReportKeyBindings();
            const error = root.querySelector('[aria-invalid="true"]:enabled:not([hidden] *)');
            if (error) {
                error.focus();
            } else if (root.querySelector("[role='alert']")) {
                const summary = root.querySelector("[role='alert']");
                summary.tabIndex = -1;
                summary.focus();
            }
        },
        readPairs(value) {
            return Object.fromEntries((value || "").split(/\s+/).filter(Boolean).map((pair) => pair.split(":")));
        },
        applySystemType() {
            const system = this.systemTypeSelect.value;
            const stage = this.minContactStageDefaults[system];
            if (this.minContactStageSelect && (this.stageProposed || (stage && !this.minContactStageSelect.value))) {
                this.minContactStageSelect.value = stage || "";
                this.stageProposed = Boolean(stage);
            }
            if (this.reportKeySelect && !this.reportKeyTouched && !this.reportKeySelect.disabled) {
                this.reportKeySelect.value = this.reportKeyDefaults[system] || "";
            }
            this.renderReportKeyBindings();
            this.renderDependencies();
        },
        renderReportKeyBindings() {
            const root = this.$el;
            const output = root.querySelector("[data-report-key-bindings-output]");
            if (!output || !this.reportKeySelect) {
                return;
            }
            const key = this.reportKeySelect.value;
            const names = Object.hasOwn(this.reportKeyBindings, key) ? this.reportKeyBindings[key] : [];
            const excluded = key === root.dataset.reportKeyExcludedValue;
            const warnings = !excluded && Object.hasOwn(this.reportKeyWarnings, key) ? this.reportKeyWarnings[key] : [];
            output.textContent = !key ? root.dataset.reportKeyEmptyLabel
                : excluded ? root.dataset.reportKeyExcludedLabel
                : names.join(" · ") || root.dataset.reportKeyUnboundLabel;

            const warningContainer = root.querySelector("[data-report-key-warnings-container]");
            if (warningContainer) {
                warningContainer.hidden = !warnings.length;
                root.querySelector("[data-report-key-warnings-output]").textContent = warnings.join(" · ");
            }
        },
        renderDependencies() {
            const root = this.$el;
            const entity = this.select?.value || root.dataset.entityScopeValue;
            const event = entity === root.dataset.entityScopeValue;
            const ban = Object.hasOwn(this.minContactStageDefaults, this.systemTypeSelect?.value);
            const highRules = root.querySelector("[data-high-rules]");
            if (highRules) {
                highRules.hidden = this.sensitivity.value !== root.dataset.highSensitivity;
            }
            for (const { field, wrapper, locked } of this.eventFields) {
                if (!this.eventSection && root.dataset.edit === "true") {
                    continue;
                }
                const hide = !event && !wrapper.querySelector("[role='alert']");
                wrapper.hidden = hide;
                field.disabled = locked || hide || (field === this.tally && ban);
            }
            if (this.eventSection) {
                this.eventSection.hidden = !event && !this.eventSection.querySelector("[role='alert']");
            }
            root.querySelectorAll("[data-entity-scoped-extra]").forEach((wrapper) => {
                wrapper.hidden = !event;
            });
            this.renderStageRequired(event && ban);
            this.renderTally(ban);
        },
        renderStageRequired(required) {
            const field = this.minContactStageSelect;
            if (!field) {
                return;
            }
            const label = this.$el.querySelector("label[for='" + field.id + "']");
            let marker = label?.querySelector("[data-required-marker]");
            if (label && !marker && required) {
                marker = document.createElement("span");
                marker.setAttribute("data-required-marker", "");
                marker.textContent = " *";
                label.appendChild(marker);
            }
            if (marker) {
                marker.hidden = !required;
            }
            if (required) {
                field.setAttribute("aria-required", "true");
            } else {
                field.removeAttribute("aria-required");
            }
            const help = this.$el.querySelector("[data-stage-required]");
            if (help) {
                help.hidden = !required;
            }
        },
        renderTally(ban) {
            const root = this.$el;
            const output = root.querySelector("[data-tally-status]");
            if (!output || !this.tally) {
                return;
            }
            if (root.dataset.edit !== "true") {
                if (ban && this.tallyDraft === undefined) {
                    this.tallyDraft = this.tally.checked;
                    this.tally.checked = false;
                } else if (!ban && this.tallyDraft !== undefined) {
                    this.tally.checked = this.tallyDraft;
                    this.tallyDraft = undefined;
                }
            }
            const reasons = [...(this.tallyFeedback.reasons || [])];
            const roles = this.tallyFeedback.roles?.[this.sensitivity.value] || [];
            if (ban) {
                reasons.unshift(root.dataset.tallyBan);
            } else if (!this.tally.checked) {
                reasons.unshift(root.dataset.tallyOff);
            }
            if (!this.active.checked) {
                reasons.push(root.dataset.tallyInactive);
            }
            if (!ban && this.minContactStageSelect?.value) {
                reasons.push(root.dataset.tallyRequiresPerson);
            }
            if (!roles.length && !this.tallyFeedback.reasons?.length) {
                reasons.push(root.dataset.tallyNoRoles);
            }
            const rolesRow = root.querySelector("[data-tally-roles]");
            rolesRow.hidden = Boolean(reasons.length);
            root.querySelector("[data-tally-roles-output]").textContent = roles.join(", ");
            output.textContent = reasons.join(" ") || root.dataset.tallyEligible;
        },
    }));

    /**
     * Komfort-Editor fuer FieldTemplate.options_json (Refs #1875).
     *
     * Das Textarea bleibt das echte, servervalidierte Formularfeld. Diese
     * Komponente liest es ein, rendert fuer Auswahltypen zugaengliche Zeilen
     * und serialisiert jede Aenderung wieder dorthin. Bei fehlendem JS,
     * unlesbarem Bestands-JSON oder einem anderen Feldtyp bleibt das Textarea
     * sichtbar — der Experten-/Fallback-Pfad ist damit kein zweiter Vertrag.
     */
    Alpine.data("fieldTemplateOptionsEditor", () => ({
        textarea: null,
        editor: null,
        list: null,
        jsonWrapper: null,
        expertButton: null,
        warning: null,
        jsonError: null,
        rowTemplate: null,
        fieldTypeSelect: null,
        options: [],
        usedSlugs: new Set(),
        rowErrors: new Map(),
        canEnhance: false,
        expertOpen: false,
        init() {
            const root = this.$el;
            this.textarea = root.querySelector("textarea[name='options_json']");
            this.editor = root.querySelector("[data-options-editor]");
            this.list = root.querySelector("[data-options-list]");
            this.jsonWrapper = root.querySelector("[data-options-json-wrapper]");
            this.expertButton = root.querySelector("[data-options-expert-toggle]");
            this.warning = root.querySelector("[data-options-usage-warning]");
            this.jsonError = root.querySelector("[data-options-json-error]");
            this.rowTemplate = root.querySelector("template[data-options-row-template]");
            this.fieldTypeSelect = root.closest("form")?.querySelector("select[name='field_type']") || null;
            this.usedSlugs = new Set((root.dataset.usedOptionSlugs || "").split(/\s+/).filter(Boolean));
            if (
                !this.textarea ||
                !this.editor ||
                !this.list ||
                !this.jsonWrapper ||
                !this.expertButton ||
                !this.rowTemplate
            ) {
                return;
            }

            const parsed = this.parseTextarea();
            if (parsed !== null) {
                const serverRows = Array.from(this.list.querySelectorAll("[data-option-row]"));
                this.options = serverRows.length ? serverRows.map((row) => this.readRow(row)) : parsed;
                this.rowErrors = new Map(
                    serverRows
                        .filter((row) => row.querySelector("[data-option-error]")?.textContent.trim())
                        .map((row) => [this.readRow(row).slug, row.querySelector("[data-option-error]").textContent.trim()]),
                );
                this.canEnhance = true;
                this.renderRows();
            }
            root.querySelector("[data-options-add]")?.addEventListener("click", () => this.addOption());
            this.expertButton.addEventListener("click", () => this.toggleExpert());
            this.fieldTypeSelect?.addEventListener("change", () => this.updateVisibility());
            this.updateVisibility();
        },
        isOptionField() {
            return ["select", "multi_select"].includes(this.fieldTypeSelect?.value || "");
        },
        parseTextarea() {
            try {
                const value = JSON.parse(this.textarea.value || "[]");
                if (!Array.isArray(value) || value.some((option) => option === null || typeof option !== "object")) {
                    return null;
                }
                return value.map((option) => ({
                    slug: typeof option.slug === "string" ? option.slug : "",
                    label: typeof option.label === "string" ? option.label : "",
                    is_active: option.is_active !== false,
                }));
            } catch (_error) {
                return null;
            }
        },
        updateVisibility() {
            const active = this.canEnhance && this.isOptionField();
            this.editor.hidden = !active;
            this.expertButton.hidden = !active;
            this.jsonWrapper.hidden = active && !this.expertOpen;
            if (!active) {
                this.jsonWrapper.hidden = false;
            }
            this.expertButton.setAttribute("aria-expanded", this.expertOpen ? "true" : "false");
            this.expertButton.textContent = this.expertOpen
                ? this.$el.dataset.expertHideLabel || "Zeileneditor übernehmen"
                : this.$el.dataset.expertShowLabel || "JSON bearbeiten";
        },
        renderRows() {
            this.list.replaceChildren();
            this.options.forEach((option, index) => {
                const row = this.rowTemplate.content.firstElementChild.cloneNode(true);
                row.setAttribute("aria-label", `Option ${index + 1}`);
                const label = row.querySelector("[data-option-label]");
                const slug = row.querySelector("[data-option-slug]");
                const active = row.querySelector("[data-option-active]");
                label.value = option.label;
                slug.value = option.slug;
                active.checked = option.is_active;
                const used = this.usedSlugs.has(option.slug);
                row.dataset.optionUsed = String(used);
                slug.readOnly = used;
                const remove = row.querySelector("[data-option-remove]");
                if (used) remove.textContent = this.$el.dataset.deactivateLabel;
                const error = row.querySelector("[data-option-error]");
                const message = this.rowErrors.get(option.slug) || "";
                if (error) {
                    error.textContent = message;
                    error.hidden = !message;
                    error.id = `${this.textarea.id || "options_json"}-option-error-${index + 1}`;
                    if (message) {
                        slug.setAttribute("aria-invalid", "true");
                        slug.setAttribute("aria-describedby", error.id);
                    }
                }
                [label, slug].forEach((input) => input.addEventListener("input", () => this.syncFromRows()));
                active.addEventListener("change", () => this.syncFromRows());
                remove.addEventListener("click", () => {
                    if (used) active.checked = false;
                    else row.remove();
                    this.syncFromRows();
                });
                this.list.append(row);
            });
            this.updateUsageWarning();
        },
        readRow(row) {
            return {
                slug: row.querySelector("[data-option-slug]").value.trim(),
                label: row.querySelector("[data-option-label]").value.trim(),
                is_active: row.querySelector("[data-option-active]").checked,
            };
        },
        syncFromRows() {
            this.options = Array.from(this.list.querySelectorAll("[data-option-row]")).map((row) => this.readRow(row));
            this.textarea.value = JSON.stringify(this.options, null, 2);
            this.updateUsageWarning();
        },
        addOption() {
            this.options.push({ slug: "", label: "", is_active: true });
            this.renderRows();
            this.syncFromRows();
            this.list.querySelector("[data-option-row]:last-child [data-option-label]")?.focus();
        },
        updateUsageWarning() {
            if (!this.warning) return;
            const current = new Set(
                Array.from(this.list.querySelectorAll("[data-option-slug]"))
                    .map((input) => input.value.trim())
                    .filter(Boolean),
            );
            const removed = Array.from(this.usedSlugs).filter((slug) => !current.has(slug)).sort();
            this.warning.hidden = removed.length === 0;
            this.warning.textContent = removed.length
                ? `${this.$el.dataset.usedWarningPrefix || "Verwendete Slugs:"} ${removed.join(", ")}`
                : "";
        },
        toggleExpert() {
            if (!this.expertOpen) {
                this.expertOpen = true;
                this.hideJsonError();
                this.updateVisibility();
                this.textarea.focus();
                return;
            }
            const parsed = this.parseTextarea();
            if (parsed === null) {
                this.showJsonError();
                return;
            }
            this.options = parsed;
            this.expertOpen = false;
            this.hideJsonError();
            this.renderRows();
            this.updateVisibility();
        },
        showJsonError() {
            if (!this.jsonError) return;
            this.jsonError.textContent =
                this.$el.dataset.invalidJsonMessage || "Das JSON ist ungültig und kann nicht übernommen werden.";
            this.jsonError.hidden = false;
        },
        hideJsonError() {
            if (!this.jsonError) return;
            this.jsonError.hidden = true;
            this.jsonError.textContent = "";
        },
    }));
});
