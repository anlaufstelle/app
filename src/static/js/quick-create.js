/* Personal quick actions: action kinds, timestamps and pins stay in this browser.
 * Links and role gates come from Django. Sorting never changes the current page
 * after a click, so a target cannot move while the user is choosing it.
 */
(() => {
    "use strict";
    const DAY = 86400000;
    const MODES = new Set(["smart", "recent", "fixed"]);
    const KINDS = new Set(["event", "client", "workitem", "case"]);
    const memory = new Map();
    const memoryOnly = new Set();

    function readState(key, now) {
        let stored;
        try {
            stored = memoryOnly.has(key) ? memory.get(key) : JSON.parse(localStorage.getItem(key));
        } catch (_) {
            stored = memory.get(key);
        }
        return {
                mode: MODES.has(stored?.mode) ? stored.mode : "smart",
                pinned: Array.isArray(stored?.pinned)
                    ? [...new Set(stored.pinned.filter((kind) => KINDS.has(kind)))].slice(0, 4) : [],
                uses: Array.isArray(stored?.uses) ? stored.uses.filter((use) =>
                    use && KINDS.has(use.kind) && Number.isFinite(use.at)
                    && use.at > now - 90 * DAY && use.at <= now).slice(-80) : [],
        };
    }

    document.addEventListener("alpine:init", () => {
        Alpine.data("quickCreate", () => ({
            createOpen: false,
            mode: "smart",
            key: "",
            actions: [],
            rows: [],
            root: null,
            onModeChange: null,
            init() {
                this.root = this.$el;
                if (this.root.hasAttribute("data-offline-create-wrapper")) return;
                const actor = document.body.dataset.userId;
                this.key = `anlaufstelle:quick-create:v1:${actor}:${this.$el.dataset.facilityId}`;
                this.rows = Array.from(this.root.querySelectorAll("[data-quick-create-row]"));
                this.actions = this.rows.map((row) => row.querySelector("a[data-quick-create-action]"));
                this.applyOrder();
                this.onModeChange = (event) => {
                    if (event.detail.key === this.key) this.applyOrder();
                };
                window.addEventListener("quick-create-preferences-change", this.onModeChange);
            },
            destroy() {
                window.removeEventListener("quick-create-preferences-change", this.onModeChange);
            },
            applyOrder() {
                const now = Date.now();
                const state = readState(this.key, now);
                this.mode = state.mode;
                const rank = (kind) => state.uses.reduce((score, use) => {
                    if (use.kind !== kind) return score;
                    if (this.mode === "recent") return Math.max(score, use.at);
                    return score + Math.pow(0.5, (now - use.at) / (14 * DAY));
                }, 0);
                const ordered = this.actions.map((link, index) => {
                    const position = state.pinned.indexOf(link.dataset.quickCreateAction);
                    return { link, index, row: this.rows[index],
                        pin: position < 0 ? Infinity : position,
                        score: this.mode === "fixed" ? 0 : rank(link.dataset.quickCreateAction),
                    };
                }).sort((a, b) => a.pin - b.pin || b.score - a.score || a.index - b.index);
                const list = this.root.querySelector("[data-quick-create-actions]");
                const focused = document.activeElement;
                ordered.forEach(({ row, pin }) => {
                    const button = row.querySelector("[data-quick-create-pin]");
                    const pinned = Number.isFinite(pin);
                    button.hidden = false;
                    button.setAttribute("aria-pressed", pinned ? "true" : "false");
                    // A pressed toggle keeps its accessible name; its tooltip describes the next action.
                    button.title = pinned ? button.dataset.unpinLabel : button.dataset.pinLabel;
                    row.classList.toggle("is-pinned", pinned);
                    list.appendChild(row);
                });
                // Moving a focused row must not drop keyboard focus.
                if (focused && this.root.contains(focused) && document.activeElement !== focused) focused.focus({ preventScroll: true });
                this.root.querySelector("[data-quick-create-mode]").value = this.mode;
                // Keep native translated text; no HTML or URLs come from storage.
                const hint = this.root.querySelector("[data-quick-create-hint]");
                hint.hidden = this.mode !== "smart";
                const primary = this.root.querySelector("[data-quick-create-primary]");
                if (primary && ordered.length) {
                    const top = ordered[0].link;
                    primary.href = top.href;
                    primary.dataset.quickCreateAction = top.dataset.quickCreateAction;
                    primary.setAttribute("aria-label", `${top.querySelector("strong").textContent}: ${top.querySelector("small").textContent}`);
                    primary.querySelector("svg").replaceWith(top.querySelector("svg").cloneNode(true));
                    primary.querySelector("span").textContent = top.dataset.quickLabel;
                }
            },
            save(state) {
                // Keep controls usable for this page if persistent storage is blocked.
                memory.set(this.key, state);
                try {
                    localStorage.setItem(this.key, JSON.stringify(state));
                    memoryOnly.delete(this.key);
                } catch (_) {
                    // Reads can still succeed after quota/read-only write failures.
                    memoryOnly.add(this.key);
                }
            },
            recordAction(event) {
                if (!this.key) return;
                if (event.defaultPrevented || (event.button !== undefined && event.button > 1)) return;
                const action = event.target.closest("a[data-quick-create-action]");
                if (!action || !this.root.contains(action)) return;
                const kind = action.dataset.quickCreateAction;
                if (!this.actions.some((link) => link.dataset.quickCreateAction === kind)) return;
                const now = Date.now();
                const state = readState(this.key, now);
                state.uses.push({ kind, at: now });
                state.uses = state.uses.slice(-80);
                this.save(state);
            },
            changeMode(event) {
                if (!MODES.has(event.target.value)) return;
                const state = readState(this.key, Date.now());
                state.mode = event.target.value;
                this.save(state);
                this.preferencesChanged();
            },
            togglePin(event) {
                const button = event.target.closest("button[data-quick-create-pin]");
                if (!button || !this.root.contains(button)) return;
                const kind = button.dataset.quickCreatePin;
                if (!this.actions.some((link) => link.dataset.quickCreateAction === kind)) return;
                const state = readState(this.key, Date.now());
                state.pinned = state.pinned.includes(kind)
                    ? state.pinned.filter((item) => item !== kind) : [...state.pinned, kind];
                this.save(state);
                this.preferencesChanged();
            },
            preferencesChanged() {
                window.dispatchEvent(new CustomEvent("quick-create-preferences-change", { detail: { key: this.key } }));
            },
            toggle() { this.createOpen = !this.createOpen; },
            close() {
                this.createOpen = false;
                if (this.root.open) this.root.open = false;
            },
            closeOnFocusOut(event) {
                if (event.relatedTarget && !this.root.contains(event.relatedTarget)) this.close();
            },
            closeWithFocus() {
                if (!this.createOpen && !this.root.open) return;
                this.close();
                this.$refs.trigger?.focus();
            },
            get ariaExpanded() { return this.createOpen ? "true" : "false"; },
        }));
    });
})();
