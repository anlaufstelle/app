/* The offline inbox applies the online inbox's filters to encrypted local tasks. */
(function () {
    "use strict";

    const ACTIVE = ["open", "in_progress"];
    const COMPLETED = ["done", "dismissed"];
    const STATUS_TRANSITIONS = {
        open: ["in_progress", "done", "dismissed"],
        in_progress: ["open", "done"],
    };
    const PRIORITIES = ["urgent", "important", "normal"];
    const DAY_MS = 86_400_000;

    function filterState() {
        const params = new URLSearchParams(location.search);
        return {
            item_type: params.get("item_type") || "",
            priority: params.get("priority") || "",
            assigned_to: params.get("assigned_to") ?? "mine_team",
            due: params.get("due") === "week" ? "next7" : params.get("due") || "",
            status: ["open", "in_progress", "done"].includes(params.get("status")) ? params.get("status") : "",
            done_period: ["7", "30", "all"].includes(params.get("done_period")) ? params.get("done_period") : "7",
        };
    }

    function matchesFilters(task, filters, { userPk, today, lastDay }) {
        const status = task.status || "open";
        if (["task", "hint"].includes(filters.item_type) && (task.item_type || "task") !== filters.item_type) return false;
        if (PRIORITIES.includes(filters.priority) && (task.priority || "normal") !== filters.priority) return false;
        const assignee = task.assigned_to_pk || "";
        switch (filters.assigned_to) {
            case "mine_team":
                if (userPk && assignee && assignee !== userPk) return false;
                break;
            case "me":
                if (!userPk || assignee !== userPk) return false;
                break;
            case "all":
            case "":
                break;
            default:
                // Only an assignee the facility may name, by the store's visibility
                // rule, is found by its id, as online (Refs #3316).
                if (assignee !== filters.assigned_to || task.assigned_to_visible !== true) return false;
        }
        const due = task.due_date?.slice(0, 10) || "";
        switch (filters.due) {
            case "overdue":
                return Boolean(due && due < today && ACTIVE.includes(status));
            case "today":
                return due === today;
            case "next7":
                return due >= today && due <= lastDay;
            case "none":
                return !due;
            default:
                return true;
        }
    }

    function compareTasks(left, right, today) {
        function bucket(task) {
            if (!task.due_date) return 9;
            if (task.due_date < today) return COMPLETED.includes(task.status) ? 5 : 0;
            return task.due_date === today ? 1 : 2;
        }
        // Refs #3179: within a day all-day tasks first ("" sorts first), then by time.
        return bucket(left) - bucket(right) ||
            (left.due_date || "").localeCompare(right.due_date || "") ||
            (left.due_time || "").localeCompare(right.due_time || "") ||
            PRIORITIES.indexOf(left.priority || "normal") - PRIORITIES.indexOf(right.priority || "normal") ||
            (right.created_at || "").localeCompare(left.created_at || "");
    }

    function toRow(task, editHref, dueTimeLabel) {
        const status = task.status || "open";
        const priority = task.priority || "normal";
        const hasPerson = Boolean(task.pseudonym);
        const isAnonymous = task.isAnonymous === true;
        return {
            pk: task.pk,
            title: task.title || "",
            pseudonym: task.pseudonym || "",
            href: hasPerson && task.clientPk ? "/clients/" + task.clientPk + "/" : "",
            activeLegalHold: task.active_legal_hold === true,
            editHref: task.can_edit === true && !task.active_legal_hold ? editHref : "",
            readOnly: task.can_edit !== true || task.active_legal_hold === true,
            showPermissionNotice: task.can_edit !== true && !task.active_legal_hold,
            canChangeStatus: !task.active_legal_hold && (task.can_change_status ?? task.can_edit) === true &&
                Boolean(task.updated_at) && Boolean(STATUS_TRANSITIONS[status]) && !task.statusChange &&
                (!task.localStatus || task.localStatus === "clean"),
            hasPerson: hasPerson,
            isAnonymous: isAnonymous,
            isOrphaned: !hasPerson && !isAnonymous,
            statusOpen: status === "open",
            statusInProgress: status === "in_progress",
            statusDone: status === "done",
            statusDismissed: status === "dismissed",
            priorityUrgent: priority === "urgent",
            priorityImportant: priority === "important",
            itemTypeHint: task.item_type === "hint",
            isUnsynced: Boolean(task.statusChange) || (task.localStatus || "clean") !== "clean",
            dueDateLabel: task.due_date ? window.offlineFormFields.formatDue(
                task.due_date.slice(0, 10), task.due_time, dueTimeLabel
            ) : "–",
        };
    }

    document.addEventListener("alpine:init", () => {
        Alpine.data("offlineWorkItemList", () => ({
            loading: true,
            moduleDisabled: false,
            failed: false,
            statusError: false,
            savingStatus: false,
            userPk: "",
            // Refs #3330: the session the list shows the data of.
            _keyEpoch: undefined,
            sessionChanged: false,
            assignableUsers: [],
            filters: filterState(),
            workitems: [],
            announcement: "",

            init() {
                // Refs #3330: a page shown again reads what other tabs stored meanwhile.
                window.offlineFormFields?.onShown?.(() => this.refresh());
            },

            async load(options) {
                // A quiet reload keeps the list and its focused controls in place.
                const quiet = options?.quiet === true;
                if (!quiet) this.loading = true;
                this.failed = false;
                try {
                    await window.crypto_session?.awaitReady?.();
                    const store = window.offlineStore;
                    const facility = await store.getOfflineFacility();
                    this.moduleDisabled = Array.isArray(facility?.features) && !facility.features.includes("workitems");
                    this.workitems = this.moduleDisabled ? [] : (await store.listOfflineWorkItemsAggregated()) || [];
                    // Refs #3330: the own account outlives an expired facility copy,
                    // but not a new sign-in.
                    const epoch = await window.offlineFormFields.sessionEpoch();
                    if (facility) this.userPk = facility.userPk || "";
                    else if (epoch !== this._keyEpoch) this.userPk = "";
                    this._keyEpoch = epoch;
                    this.assignableUsers = facility?.assignableUsers || [];
                    if (this.filters.assigned_to === "" ||
                        (!this.userPk && ["me", "mine_team"].includes(this.filters.assigned_to))) {
                        this.filters.assigned_to = "all";
                    }
                } catch (_e) {
                    this.failed = true;
                    this.workitems = [];
                } finally {
                    if (!quiet) this.loading = false;
                }
            },
            refresh() {
                return this.load({ quiet: true });
            },

            get noAccount() {
                return !this.userPk;
            },
            get ready() {
                return !this.loading && !this.failed && !this.moduleDisabled;
            },
            get showDonePeriod() {
                return this.filters.status === "done";
            },
            get today() {
                return window.offlineFormFields.nowLocalInput().slice(0, 10);
            },
            get filteredTasks() {
                const today = this.today;
                const lastDay = new Date(Date.parse(today + "T00:00:00Z") + 6 * DAY_MS).toISOString().slice(0, 10);
                return this.workitems
                    .filter(task => matchesFilters(task, this.filters, { userPk: this.userPk, today, lastDay }))
                    .sort((a, b) => compareTasks(a, b, today));
            },
            rowsFor(statuses) {
                const back = new URLSearchParams({ back: "/workitems/" + location.search });
                return this.filteredTasks
                    .filter(task => statuses.includes(task.status || "open"))
                    .filter(task => {
                        if (!COMPLETED.includes(task.status)) return true;
                        const period = this.showDonePeriod ? this.filters.done_period : "7";
                        return period === "all" || new Date(task.completed_at).getTime() >= Date.now() - Number(period) * DAY_MS;
                    })
                    .map(task => toRow(task, "/workitems/" + task.pk + "/edit/?" + back, this.$root?.dataset?.dueTimeLabel));
            },
            get openRows() {
                return this.filters.status === "" || this.filters.status === "open" ? this.rowsFor(["open"]) : [];
            },
            get inProgressRows() {
                return this.filters.status === "" || this.filters.status === "in_progress" ? this.rowsFor(["in_progress"]) : [];
            },
            get groups() {
                const options = this.$root.dataset;
                return [
                    { key: "open", title: options.openLabel, rows: this.openRows },
                    { key: "in-progress", title: options.inProgressLabel, rows: this.inProgressRows },
                    { key: "done", title: this.showDonePeriod ? options.doneLabel : options.recentDoneLabel,
                        rows: this.filters.status === "" || this.filters.status === "done" ? this.rowsFor(COMPLETED) : [] },
                ].filter(group => group.rows.length > 0);
            },
            get isEmpty() {
                return this.ready && !this.groups.length;
            },
            get resultMessage() {
                const count = this.groups.reduce((sum, group) => sum + group.rows.length, 0);
                const labels = this.$root.dataset;
                if (count === 0) return labels.resultNoneLabel;
                return count === 1 ? labels.resultOneLabel : labels.resultCountLabel?.replace("{count}", count);
            },
            async _announce(message) {
                // Empty the region first, so an unchanged message is announced again.
                this.announcement = "";
                await this.$nextTick?.();
                this.announcement = message || "";
            },
            _focusAfterStatusChange(root, pk, position) {
                this.$nextTick?.(() => {
                    const rows = [...root.querySelectorAll('[data-testid="offline-workitem-row"]')];
                    const changed = rows.find(row => row.dataset.pk === pk);
                    // The changed row keeps the focus; a row that left the filtered list hands it to its successor.
                    const index = changed ? rows.indexOf(changed) : Math.min(Math.max(position, 0), rows.length);
                    for (const candidate of [...rows.slice(index), ...rows.slice(0, index).reverse()]) {
                        const target = candidate.querySelector("select, a[href]");
                        if (target) return target.focus();
                    }
                    root.querySelector(".list-toolbar select")?.focus();
                });
            },
            filterChanged(event) {
                this.filters[event.target.name] = event.target.value;
                const params = new URLSearchParams(location.search);
                for (const [key, value] of Object.entries(this.filters)) {
                    if (value && !(key === "done_period" && !this.showDonePeriod)) params.set(key, value);
                    else params.delete(key);
                }
                history.replaceState(history.state, "", "/workitems/?" + params);
                void this._announce(this.resultMessage);
            },

            async changeStatus(event) {
                const control = event.target;
                const status = control.value;
                control.value = "";
                const task = this.workitems.find(row => row.pk === control.dataset.pk);
                if (!task || this.savingStatus || !toRow(task, "").canChangeStatus ||
                    !STATUS_TRANSITIONS[task.status || "open"].includes(status)) return;
                // Refs #3330: after a new sign-in the change would be stored for another session.
                this.sessionChanged = !(await window.offlineFormFields.sameSession(this._keyEpoch));
                if (this.sessionChanged) return;
                const confirmation = status === "done" ? this.$root.dataset.confirmDone :
                    status === "dismissed" ? this.$root.dataset.confirmDismiss : "";
                if (confirmation && !window.confirm(confirmation)) return;
                const body = new URLSearchParams({ status, expected_updated_at: task.updated_at });
                // The encrypted queue uses the person reference when revocation purges pending work.
                if (task.clientPk) body.set("client", task.clientPk);
                // The reload removes the operated control; $root resolves from it, so keep the root now.
                const root = this.$root;
                const position = [...(root.querySelectorAll?.('[data-testid="offline-workitem-row"]') || [])]
                    .findIndex(row => row.dataset.pk === task.pk);
                this.statusError = false;
                this.savingStatus = true;
                try {
                    await window.offlineQueue.enqueueRequest("/partials/workitems/" + task.pk + "/status/", "POST",
                        body.toString(), { "content-type": "application/x-www-form-urlencoded" });
                    await this.load({ quiet: true });
                    void this._announce(root.dataset.statusSavedLabel);
                    this._focusAfterStatusChange(root, task.pk, position);
                } catch (_e) {
                    this.statusError = true;
                } finally {
                    this.savingStatus = false;
                }
            },
        }));
    });
})();
