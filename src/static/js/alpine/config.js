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

    /**
     * Blendet die nur für Ereignis-Typen wirksamen Felder des Dokumentationstyp-
     * Formulars aus, sobald ein anderer Entitätstyp gewählt ist (Refs #1757,
     * Option C aus #1731).
     *
     * Die Komponente kennt WEDER Feldnamen NOCH Entitätstypen — beides kommt
     * als data-Attribut vom Wurzelelement und stammt dort aus
     * ``DocumentTypeForm.EVENT_ONLY_FIELDS``:
     *
     *   data-entity-scope-value    Entitätstyp, bei dem die Felder sichtbar sind
     *   data-entity-scoped-fields  Feldnamen (leerzeichengetrennt)
     *
     * Reines UI-Ausblenden: die Eingabefelder bleiben im DOM und aktiviert,
     * ihre Werte werden also unverändert mitgepostet. Kein Feld fällt durchs
     * Ausblenden auf den Modell-Default zurück — ``name``, Teil des Natural
     * Keys ``(facility, name)``, steht ohnehin nie in ``EVENT_ONLY_FIELDS``
     * und ist damit nie betroffen. Ohne JavaScript bleibt alles sichtbar.
     *
     * Der ``change``-Listener wird hier in ``init()`` gesetzt statt per
     * ``@change`` im Template: das Select kommt aus ``components/_form_field.html``
     * (kein Ort für ein Alpine-Attribut), und so bleibt das Markup komplett frei
     * von Alpine-Ausdrücken — CSP-Guard-fest, auch bei künftigen Verschärfungen.
     */
    Alpine.data("documentTypeEntityFields", () => ({
        select: null,
        scopeValue: "",
        wrappers: [],
        extraWrappers: [],
        systemTypeSelect: null,
        reportKeySelect: null,
        reportKeyDefaults: {},
        reportKeyTouched: false,
        reportKeyBindings: {},
        reportKeyBindingsOutput: null,
        reportKeyWarnings: {},
        reportKeyWarningsOutput: null,
        reportKeyWarningsContainer: null,
        reportKeyExcludedValue: "",
        reportKeyEmptyLabel: "",
        reportKeyExcludedLabel: "",
        reportKeyUnboundLabel: "",
        minContactStageSelect: null,
        minContactStageDefaults: {},
        init() {
            const root = this.$el;
            this.select = root.querySelector("select[name='entity_type']");
            this.scopeValue = root.dataset.entityScopeValue || "";
            const names = (root.dataset.entityScopedFields || "").split(/\s+/).filter(Boolean);
            this.wrappers = names
                .map((name) => root.querySelector("#id_" + name))
                .filter((el) => el !== null)
                .map((el) => el.closest("div"))
                .filter((el) => el !== null && el !== root);
            this.extraWrappers = Array.from(root.querySelectorAll("[data-entity-scoped-extra]"));
            this.initReportKeyDefaults(root);
            this.initMinContactStageDefaults(root);
            if (!this.select) {
                // Bearbeiten-Formular ohne Select (theoretisch) oder fremdes
                // Markup: nichts ausblenden — sichtbar ist der sichere Zustand.
                return;
            }
            this.select.addEventListener("change", () => this.applyScope());
            this.applyScope();
        },
        /**
         * Vorbelegung des Berichtsschlüssels beim Anlegen (E3, Refs #1849).
         *
         * Auch hier kennt die Komponente WEDER Systemtypen NOCH Schlüssel: die
         * Paare kommen als ``data-report-key-defaults`` vom Wurzelelement und
         * stammen dort aus ``DocumentTypeForm.REPORT_KEY_DEFAULTS``.
         *
         *   data-report-key-defaults  "systemtyp:schlüssel systemtyp:schlüssel"
         *
         * Drei Grenzen, die den Vorschlag von einem Zwang unterscheiden
         * (Entscheide E-D/E-I):
         *
         * 1. Sobald die Nutzerin den Schlüssel selbst angefasst hat, greift die
         *    Vorbelegung nicht mehr — ihre Wahl gewinnt.
         * 2. Ein bereits gesetzter Wert wird nie überschrieben (beim Bearbeiten
         *    ist das Feld ohnehin gesperrt).
         * 3. Serverseitig wird NICHTS nachgefüllt: ohne JavaScript bleibt das
         *    Feld leer, und „leer" ist die sichere Richtung (keine
         *    Berichtszuordnung statt einer ungefragt gesetzten).
         */
        initReportKeyDefaults(root) {
            this.systemTypeSelect = root.querySelector("select[name='system_type']");
            this.reportKeySelect = root.querySelector("select[name='report_key']");
            this.reportKeyBindingsOutput = root.querySelector("[data-report-key-bindings-output]");
            this.reportKeyWarningsOutput = root.querySelector("[data-report-key-warnings-output]");
            this.reportKeyWarningsContainer = root.querySelector("[data-report-key-warnings-container]");
            this.reportKeyExcludedValue = root.dataset.reportKeyExcludedValue || "";
            this.reportKeyEmptyLabel = root.dataset.reportKeyEmptyLabel || "";
            this.reportKeyExcludedLabel = root.dataset.reportKeyExcludedLabel || "";
            this.reportKeyUnboundLabel = root.dataset.reportKeyUnboundLabel || "";
            try {
                const parsed = JSON.parse(root.dataset.reportKeyBindings || "{}");
                this.reportKeyBindings = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
            } catch (_error) {
                // Defektes oder altes Markup darf weder das Formular noch die
                // übrige Entity-Scope-Komponente lahmlegen.
                this.reportKeyBindings = {};
            }
            try {
                const parsed = JSON.parse(root.dataset.reportKeyWarnings || "{}");
                this.reportKeyWarnings = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
            } catch (_error) {
                this.reportKeyWarnings = {};
            }
            if (!this.reportKeySelect) {
                return;
            }
            this.reportKeySelect.addEventListener("change", () => {
                this.reportKeyTouched = true;
                this.renderReportKeyBindings();
            });
            this.renderReportKeyBindings();
            if (!this.systemTypeSelect || this.reportKeySelect.disabled) {
                return;
            }
            (root.dataset.reportKeyDefaults || "")
                .split(/\s+/)
                .filter(Boolean)
                .forEach((pair) => {
                    const [systemType, reportKey] = pair.split(":");
                    if (systemType && reportKey) {
                        this.reportKeyDefaults[systemType] = reportKey;
                    }
                });
            this.systemTypeSelect.addEventListener("change", () => this.applyReportKeyDefault());
        },
        /**
         * Pre-fill and required marker of the minimum contact stage.
         *
         * The pairs ``system_type:stage`` come from
         * ``DocumentTypeForm.MIN_CONTACT_STAGE_REQUIRED_DEFAULTS`` via
         * ``data-min-contact-stage-defaults``; the component knows neither
         * system types nor stages. A listed system type makes the stage
         * mandatory: choosing it proposes the stage (only into an empty
         * select) and shows the required marker. Without JavaScript the
         * server-side error carries the rule.
         */
        initMinContactStageDefaults(root) {
            this.minContactStageSelect = root.querySelector("select[name='min_contact_stage']");
            const systemTypeSelect = root.querySelector("select[name='system_type']");
            if (!this.minContactStageSelect || !systemTypeSelect) {
                return;
            }
            (root.dataset.minContactStageDefaults || "")
                .split(/\s+/)
                .filter(Boolean)
                .forEach((pair) => {
                    const [systemType, stage] = pair.split(":");
                    if (systemType && stage) {
                        this.minContactStageDefaults[systemType] = stage;
                    }
                });
            this.renderMinContactStageRequired(root, systemTypeSelect);
            systemTypeSelect.addEventListener("change", () => {
                const proposal = this.minContactStageDefaults[systemTypeSelect.value];
                if (proposal && !this.minContactStageSelect.value) {
                    this.minContactStageSelect.value = proposal;
                }
                this.renderMinContactStageRequired(root, systemTypeSelect);
            });
        },
        renderMinContactStageRequired(root, systemTypeSelect) {
            const required = Object.prototype.hasOwnProperty.call(this.minContactStageDefaults, systemTypeSelect.value);
            const label = root.querySelector("label[for='" + this.minContactStageSelect.id + "']");
            if (label) {
                let marker = label.querySelector("[data-required-marker]");
                if (!marker && required) {
                    marker = document.createElement("span");
                    marker.setAttribute("data-required-marker", "");
                    marker.textContent = " *";
                    label.appendChild(marker);
                }
                if (marker) {
                    marker.hidden = !required;
                }
            }
            if (required) {
                this.minContactStageSelect.setAttribute("aria-required", "true");
            } else {
                this.minContactStageSelect.removeAttribute("aria-required");
            }
        },
        applyReportKeyDefault() {
            if (this.reportKeyTouched || this.reportKeySelect.value) {
                return;
            }
            const vorschlag = this.reportKeyDefaults[this.systemTypeSelect.value];
            if (vorschlag) {
                this.reportKeySelect.value = vorschlag;
                this.renderReportKeyBindings();
            }
        },
        renderReportKeyBindings() {
            if (!this.reportKeyBindingsOutput || !this.reportKeySelect) {
                return;
            }
            const key = this.reportKeySelect.value;
            const warnings = key && key !== this.reportKeyExcludedValue ? this.reportKeyWarnings[key] : [];
            const warningText = Array.isArray(warnings) ? warnings.join(" · ") : "";
            if (this.reportKeyWarningsOutput) {
                this.reportKeyWarningsOutput.textContent = warningText;
            }
            if (this.reportKeyWarningsContainer) {
                this.reportKeyWarningsContainer.hidden = !warningText;
            }
            if (!key) {
                this.reportKeyBindingsOutput.textContent = this.reportKeyEmptyLabel;
                return;
            }
            if (key === this.reportKeyExcludedValue) {
                this.reportKeyBindingsOutput.textContent = this.reportKeyExcludedLabel;
                return;
            }
            const names = this.reportKeyBindings[key];
            this.reportKeyBindingsOutput.textContent =
                Array.isArray(names) && names.length > 0 ? names.join(" · ") : this.reportKeyUnboundLabel;
        },
        applyScope() {
            const inScope = this.select.value === this.scopeValue;
            this.wrappers.forEach((wrapper) => {
                // Ein Feld mit Fehlermeldung bleibt IMMER sichtbar: eine
                // unsichtbare Validierungsmeldung blockierte das Formular sonst
                // ohne erkennbaren Grund (z. B. „Aufbewahrungsfrist >= 1" nach
                // einem Wechsel auf Person/Fall).
                const hasError = wrapper.querySelector("[role='alert']") !== null;
                const hide = !inScope && !hasError;
                if (hide) {
                    // Refs #1776: das ist der VOR jedem Server-Roundtrip
                    // greifende Fall — ein HTML5-Constraint (z. B. "min" an
                    // retention_days) auf einem ausgeblendeten Feld blockiert
                    // das Absenden ohne sichtbare Meldung, weil der Browser
                    // kein unsichtbares Feld fokussieren kann, um die
                    // Fehler-Bubble zu zeigen. Nur INVALIDE Werte werden
                    // geleert (Konstraint "lösen" durch Wert-Leerung) —
                    // konsistent mit dem serverseitigen Bereinigen
                    // (``DocumentTypeForm.clean``, Punkt 5 aus #1776): fuer
                    // entity_type != event wird retention_days beim
                    // Speichern ohnehin verworfen. Gueltige Werte anderer
                    // ausgeblendeter Felder (z. B. system_type) bleiben
                    // unangetastet, falls die Nutzerin zurueckwechselt.
                    wrapper.querySelectorAll("input, select, textarea").forEach((field) => {
                        if (!field.checkValidity()) {
                            field.value = "";
                        }
                    });
                }
                wrapper.hidden = hide;
            });
            this.extraWrappers.forEach((wrapper) => {
                wrapper.hidden = !inScope;
            });
        },
    }));

    Alpine.data("fieldTemplateDependencies", () => ({
        init() {
            const form = this.$el;
            const read = (id, fallback) => JSON.parse(form.querySelector("#field-template-" + id).textContent) || fallback;
            this.typeRules = read("type-rules", {});
            this.searchScopes = read("search-scopes", []);
            this.reportTypes = read("report-types", {});
            this.protectedFields = new Set(read("protected-fields", []));
            this.initialType = form.elements.field_type.value;
            this.currentType = this.initialType;
            this.initialSensitivity = form.elements.sensitivity.value;
            this.checkboxes = {};
            for (const name of ["is_encrypted", "is_searchable", "is_filterable", "show_as_badge"]) {
                this.checkboxes[name] = {
                    intent: form.elements[name].checked,
                    disabled: form.elements[name].disabled || this.protectedFields.has(name),
                };
            }
            this.initialEncryption = this.checkboxes.is_encrypted.intent;
            this.defaultDrafts = {};
            form.addEventListener("change", (event) => {
                const name = event.target.name;
                if (Object.hasOwn(this.checkboxes, name)) {
                    this.checkboxes[name].intent = event.target.checked;
                }
                if (name === "field_type") {
                    this.defaultDrafts[this.currentType] = form.elements.default_value.value;
                    this.currentType = event.target.value;
                    form.elements.default_value.value = this.defaultDrafts[this.currentType] ??
                        (["text", "textarea"].includes(this.currentType) &&
                         ["text", "textarea"].includes(this.initialType) ? this.defaultDrafts[this.initialType] || "" : "");
                    this.renderDefault();
                }
                this.update();
            });
            form.elements.options_json.addEventListener("input", () => {
                if (this.typeRules[this.currentType]?.has_options) this.renderDefault();
            });
            this.update();
            this.renderDefault();
        },
        field(name) {
            return this.$el.querySelector("[data-template-field='" + name + "']");
        },
        reason(name, message) {
            const note = this.$el.querySelector("[data-template-reason='" + name + "']");
            const field = this.$el.querySelector("#id_" + name);
            if (!note || !field) return;
            if (note.textContent !== message) note.textContent = message;
            note.hidden = !message;
            const described = new Set((field.getAttribute("aria-describedby") || "").split(/\s+/).filter(Boolean));
            if (message) described.add(note.id);
            else described.delete(note.id);
            if (described.size) field.setAttribute("aria-describedby", [...described].join(" "));
            else field.removeAttribute("aria-describedby");
        },
        show(name, applicable) {
            const wrapper = this.field(name);
            const visible = applicable || wrapper.hasAttribute("data-template-invalid");
            wrapper.hidden = !visible;
            this.$el.elements[name].disabled = !visible;
        },
        checkbox(name, forced, reason, keepIntent = false) {
            const state = this.checkboxes[name];
            const field = this.$el.querySelector("#id_" + name);
            const disabled = forced !== null || state.disabled;
            field.checked = forced ?? state.intent;
            field.disabled = disabled;
            this.reason(name, state.disabled ? this.$el.dataset.protectedField : reason);
            if (disabled) {
                if (!state.mirror) {
                    state.mirror = document.createElement("input");
                    state.mirror.type = "hidden";
                    field.after(state.mirror);
                }
                state.mirror.name = name;
                state.mirror.disabled = false;
                state.mirror.value = String(keepIntent || state.disabled ? state.intent : field.checked);
            } else if (state.mirror) {
                state.mirror.disabled = true;
                state.mirror.removeAttribute("name");
            }
            return field.checked;
        },
        update() {
            const form = this.$el;
            const {dataset, elements} = form;
            const rules = this.typeRules[this.currentType];
            if (!rules) return;
            const sensitivity = elements.sensitivity.value;
            const high = sensitivity === "high";
            const sensitive = high || sensitivity === "elevated";
            this.show("options_json", rules.has_options);
            this.show("min_value", rules.has_range);
            this.show("max_value", rules.has_range);
            this.show("stopwatch_enabled", rules.has_range);
            this.show("default_value", rules.allows_default);
            const encrypted = this.checkbox("is_encrypted", high || rules.forces_encryption ? true : null,
                rules.forces_encryption ? dataset.encryptionFile : high ? dataset.encryptionHigh : "");
            const searchable = this.checkbox("is_searchable", encrypted || sensitive ? false : null,
                encrypted ? dataset.searchEncrypted : sensitive ? dataset.searchSensitive : dataset.searchEligible);
            const active = elements.is_active.checked;
            const filterable = this.checkbox("is_filterable", encrypted || !rules.filterable || !active ? false : null,
                encrypted ? dataset.filterEncrypted : !rules.filterable ? dataset.filterType : !active ? dataset.filterInactive : "",
                !active && !encrypted && rules.filterable);
            const visible = elements.show_in_read_views.checked;
            this.checkbox("show_as_badge", visible ? null : false, visible ? "" : dataset.badgeHidden, true);
            const discovery = form.querySelector("[data-template-discovery]");
            const canBeSearched = searchable && (!this.searchScopes.length || this.searchScopes.some((scope) => scope.can_index));
            discovery.hidden = visible || (!canBeSearched && !filterable);
            discovery.textContent = discovery.hidden ? "" : dataset.hiddenDiscovery;
            form.querySelector("[data-template-type-warning]").hidden =
                dataset.isEdit !== "true" || this.initialType === this.currentType;
            const booleanHint = form.querySelector("[data-template-reason='is_required']");
            booleanHint.hidden = this.currentType !== "boolean" || !elements.is_required.checked;
            if (booleanHint.hidden) elements.is_required.removeAttribute("aria-describedby");
            else elements.is_required.setAttribute("aria-describedby", booleanHint.id);
            const warning = form.querySelector("[data-template-protection-warning]");
            if (warning) warning.hidden = this.initialEncryption === encrypted && this.initialSensitivity === sensitivity;
            const defaultNumber = form.querySelector("#field-template-default-control[type='number']");
            if (defaultNumber) {
                defaultNumber.min = elements.min_value.value;
                defaultNumber.max = elements.max_value.value;
            }
            this.renderSearchStatus(searchable);
            this.updateReportKeys();
        },
        renderSearchStatus(searchable) {
            const form = this.$el;
            const list = form.querySelector("[data-template-index-status]");
            if (!list) return;
            list.replaceChildren(...this.searchScopes.map((scope) => {
                const row = document.createElement("li");
                const status = searchable && scope.can_index ? form.dataset.indexOn : form.dataset.indexOff;
                row.textContent = `${scope.name} (${scope.level}) · ${status}`;
                return row;
            }));
            list.hidden = !this.searchScopes.length;
        },
        updateReportKeys() {
            const select = this.$el.elements.report_key;
            if (select.disabled) return;
            const selectedTypes = this.reportTypes[select.value];
            this.reason("report_key", selectedTypes && !selectedTypes.includes(this.currentType)
                ? this.$el.dataset.reportIncompatible : "");
            for (const option of select.options) {
                const types = this.reportTypes[option.value];
                option.disabled = Boolean(types && !types.includes(this.currentType) && !option.selected);
            }
        },
        renderDefault() {
            const form = this.$el;
            const original = form.elements.default_value;
            const label = this.field("default_value").querySelector("label");
            const oldControl = form.querySelector("#field-template-default-control");
            oldControl?.remove();
            original.hidden = false;
            label.htmlFor = original.id;
            this.reason("default_value", "");
            if (!this.typeRules[this.currentType]?.allows_default || this.currentType === "textarea") return;

            const kind = this.currentType;
            const value = original.value;
            let control;
            if (["boolean", "select", "multi_select"].includes(kind)) {
                control = this.defaultSelect(kind, value);
            } else {
                control = document.createElement("input");
                control.type = ["number", "date", "time"].includes(kind) ? kind : "text";
                if (kind === "number") control.step = "1";
                if (kind === "time") control.step = "1";
                control.value = value;
                if ((value && !control.value) || (kind === "text" && /[\r\n]/.test(value))) return;
                if (kind === "number") {
                    control.min = form.elements.min_value.value;
                    control.max = form.elements.max_value.value;
                }
            }
            control.id = "field-template-default-control";
            control.className = original.className;
            for (const name of ["aria-describedby", "aria-invalid"]) {
                if (original.hasAttribute(name)) control.setAttribute(name, original.getAttribute(name));
            }
            control.addEventListener("input", () => {
                original.value = control.multiple
                    ? Array.from(control.selectedOptions, (option) => option.value).join(", ")
                    : control.value;
            });
            original.hidden = true;
            original.after(control);
            label.htmlFor = control.id;
        },
        defaultSelect(kind, raw) {
            const {dataset, elements} = this.$el;
            const select = document.createElement("select");
            select.multiple = kind === "multi_select";
            if (select.multiple) select.size = 4;
            if (!select.multiple) select.add(new Option(dataset.defaultEmpty, ""));
            let values = raw;
            if (kind === "boolean") {
                values = raw.toLowerCase();
                if (values === "1") values = "true";
                if (values === "0") values = "false";
            }
            const selected = new Set(values.split(",").map((value) => value.trim()).filter(Boolean));
            const choices = new Map();
            if (kind === "boolean") {
                choices.set("true", dataset.defaultYes);
                choices.set("false", dataset.defaultNo);
            } else {
                try {
                    for (const option of JSON.parse(elements.options_json.value || "[]")) {
                        if (option?.slug && option.label && option.is_active !== false) choices.set(option.slug, option.label);
                    }
                } catch (_error) {
                    // Invalid expert JSON is reported by the options editor and server.
                }
            }
            for (const [value, label] of choices) {
                select.add(new Option(label, value, false, selected.has(value)));
            }
            for (const value of selected) {
                if (!choices.has(value)) select.add(new Option(dataset.defaultInvalid, value, false, true));
            }
            select.disabled = !choices.size && !selected.size;
            this.reason("default_value", select.disabled ? dataset.defaultNoOptions : select.multiple ? dataset.defaultMultiple : "");
            return select;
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
            this.textarea.dispatchEvent(new Event("input", { bubbles: true }));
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
