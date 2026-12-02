/**
 * Stopwatch on number fields (Refs #2783).
 *
 * A number field that carries ``x-stopwatch`` and ``data-stopwatch-slug`` gets
 * a row with Start, Pause/Resume, Stop and Reset. Stop enters the measured
 * time in whole minutes; the field stays an ordinary number field.
 *
 * Two parts, kept apart on purpose: the measurement (no DOM, below) and the
 * control row that writes the result into the field.
 *
 * A measurement is the start time and the paused time, nothing else, kept in
 * ``localStorage`` so it survives a reload, a page change, the lock screen and
 * offline phases. The elapsed time always comes from the clock. There is one
 * measurement per field slug for the last signed-in account. The offline shell
 * continues that account's measurement without rendering an account ID.
 */
(function () {
    "use strict";

    // Same key in quick-exit.js and sw-register.js, which remove it on leaving.
    var KEY = "anlaufstelle.stopwatch";
    var ACCOUNT = ":account";
    // Older tabs can still write unowned field slugs at the top level.
    var MEASUREMENTS = ":measurements";
    // A measurement nobody stopped must not turn up in a contact the next day.
    var MAX_AGE_MS = 12 * 60 * 60 * 1000;
    var ACTIONS = ["start", "pause", "resume", "stop", "reset"];

    // --- measurement ------------------------------------------------------

    function readAll() {
        var all;
        try {
            all = JSON.parse(window.localStorage.getItem(KEY));
        } catch (_e) {
            all = null;
        }
        var measurements = all?.[MEASUREMENTS];
        return {
            account: all?.[ACCOUNT],
            measurements: measurements && typeof measurements === "object" && !Array.isArray(measurements)
                ? measurements : {},
        };
    }

    function load(slug) {
        var all = readAll();
        var state = canUseMeasurements(all) && all.measurements[slug];
        if (!state || typeof state.start !== "number" || Date.now() - state.start > MAX_AGE_MS) return null;
        return state;
    }

    /** Store the measurement of one field; ``null`` ends it. */
    function store(slug, state) {
        var all = readAll();
        if (!canUseMeasurements(all)) return;
        if (state) all.measurements[slug] = state;
        else delete all.measurements[slug];
        writeAll(all);
    }

    function canUseMeasurements(all) {
        var account = document.body.dataset.userId;
        return account === undefined || Boolean(account && all.account === account);
    }

    function writeAll(all) {
        var saved = {};
        if (all.account) saved[ACCOUNT] = all.account;
        if (Object.keys(all.measurements).length) saved[MEASUREMENTS] = all.measurements;
        try {
            if (Object.keys(saved).length) window.localStorage.setItem(KEY, JSON.stringify(saved));
            else window.localStorage.removeItem(KEY);
        } catch (_e) {
            // Storage went away mid-session: the next tick shows no measurement.
        }
    }

    function storageWorks() {
        try {
            var probe = KEY + ".probe";
            window.localStorage.setItem(probe, "1");
            window.localStorage.removeItem(probe);
            return true;
        } catch (_e) {
            return false;
        }
    }

    function begin(now) {
        return { start: now, paused: 0, pausedAt: null };
    }

    function pause(state, now) {
        return Object.assign({}, state, { pausedAt: now });
    }

    function resume(state, now) {
        return Object.assign({}, state, { paused: state.paused + now - state.pausedAt, pausedAt: null });
    }

    function elapsed(state, now) {
        return Math.max(0, (state.pausedAt === null ? now : state.pausedAt) - state.start - state.paused);
    }

    /** Whole minutes, rounded half up; a started measurement counts as one. */
    function minutes(ms) {
        return Math.max(1, Math.round(ms / 60000));
    }

    function format(ms) {
        var total = Math.floor(ms / 1000);
        var two = function (n) {
            return String(n).padStart(2, "0");
        };
        var h = Math.floor(total / 3600);
        var m = Math.floor((total % 3600) / 60);
        return (h ? h + ":" + two(m) : two(m)) + ":" + two(total % 60);
    }

    /**
     * A person typed a number while measuring: saving keeps it. The number is
     * remembered, not just the fact, because the measurement outlives the form:
     * after a reload or in the next form the typed number is gone.
     */
    function markManual(slug, value) {
        var state = load(slug);
        if (state) store(slug, Object.assign({}, state, { manual: value }));
    }

    // --- control row ------------------------------------------------------

    function write(input, value) {
        input.value = String(value);
        // x-model (offline form) and the draft autosave listen for this.
        input.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function slugOf(input) {
        return input.type === "number" ? input.dataset.stopwatchSlug || "" : "";
    }

    function enhance(input) {
        var slug = slugOf(input);
        if (!slug || !storageWorks()) return null;
        // A restored page snapshot keeps the markup, not the listeners.
        if (input.nextElementSibling && input.nextElementSibling.matches("[data-stopwatch]")) {
            input.nextElementSibling.remove();
        }
        var text = function (name) {
            return input.dataset["stopwatch" + name.charAt(0).toUpperCase() + name.slice(1)] || "";
        };

        var row = document.createElement("div");
        row.className = "mt-2 flex flex-wrap items-center gap-2";
        row.dataset.stopwatch = "";
        row.setAttribute("role", "group");
        row.setAttribute("aria-label", text("label"));

        var timeEl = document.createElement("span");
        timeEl.className = "font-mono text-sm tabular-nums text-ink";
        timeEl.dataset.stopwatchTime = "";
        // Sighted users see the seconds; a screen reader hears state changes only.
        timeEl.setAttribute("aria-hidden", "true");

        var sinceEl = document.createElement("span");
        sinceEl.className = "text-xs text-ink-muted";
        sinceEl.dataset.stopwatchSince = "";

        var statusEl = document.createElement("span");
        statusEl.className = "sr-only";
        statusEl.dataset.stopwatchStatus = "";
        statusEl.setAttribute("role", "status");

        var stoppedMessage = "";
        var buttons = {};
        row.append(timeEl, sinceEl);
        ACTIONS.forEach(function (action) {
            var b = document.createElement("button");
            // Without an explicit type the button would submit the form.
            b.type = "button";
            b.className = "btn-secondary min-h-[44px] px-3";
            b.dataset.testid = "stopwatch-" + action;
            b.textContent = text(action);
            b.addEventListener("click", function () {
                act(action);
            });
            buttons[action] = b;
            row.append(b);
        });
        row.append(statusEl);
        input.after(row);

        function set(el, value) {
            if (el.textContent !== value) el.textContent = value;
        }

        function render() {
            var state = load(slug);
            var running = Boolean(state) && state.pausedAt === null;
            set(timeEl, format(state ? elapsed(state, Date.now()) : 0));
            if (state) stoppedMessage = "";
            var since = stoppedMessage;
            if (running) {
                var clock = new Date(state.start).toLocaleTimeString(document.documentElement.lang || undefined, {
                    hour: "2-digit",
                    minute: "2-digit",
                });
                since = text("running").replace("{time}", clock);
            } else if (state) {
                since = text("paused");
            }
            set(sinceEl, since);
            // The separate status region already announces the stopped text.
            var hidden = String(Boolean(stoppedMessage));
            if (sinceEl.getAttribute("aria-hidden") !== hidden) sinceEl.setAttribute("aria-hidden", hidden);
            buttons.start.hidden = Boolean(state);
            buttons.pause.hidden = !running;
            buttons.resume.hidden = !state || running;
            buttons.stop.hidden = buttons.reset.hidden = !state;
        }

        function act(action) {
            var now = Date.now();
            var state = load(slug);
            var message = "";
            var focus = null;
            if (action === "start" && !state) {
                store(slug, begin(now));
                message = text("msgStarted");
                focus = buttons.pause;
            } else if (action === "pause" && state && state.pausedAt === null) {
                store(slug, pause(state, now));
                message = text("msgPaused");
                focus = buttons.resume;
            } else if (action === "resume" && state && state.pausedAt !== null) {
                store(slug, resume(state, now));
                message = text("msgStarted");
                focus = buttons.pause;
            } else if (action === "stop" && state) {
                var result = minutes(elapsed(state, now));
                store(slug, null);
                write(input, result);
                var singular = result === 1 && text("msgStoppedSingular");
                message = (singular || text("msgStopped")).replace("{minutes}", result);
                stoppedMessage = message;
                // The value is a proposal: put the person where they can correct it.
                focus = input;
            } else if (action === "reset") {
                store(slug, null);
                stoppedMessage = "";
                message = text("msgReset");
                focus = buttons.start;
            }
            render();
            statusEl.textContent = message;
            // The button just used is hidden now; keyboard focus must not get lost.
            if (focus) focus.focus();
        }

        function onInput(event) {
            if (event.isTrusted) markManual(slug, input.value);
        }
        input.addEventListener("input", onInput);
        // Redraws from storage, so a second tab or form shows the same measurement.
        var timer = window.setInterval(render, 1000);
        render();

        return {
            destroy: function () {
                window.clearInterval(timer);
                input.removeEventListener("input", onInput);
                row.remove();
            },
        };
    }

    function eachMeasuredField(form, callback) {
        form.querySelectorAll("input[data-stopwatch-slug]").forEach(function (input) {
            var slug = slugOf(input);
            var state = slug && load(slug);
            // A disabled field is being replaced by htmx; keep its measurement.
            if (state && !input.matches(":disabled")) callback(input, slug, state);
        });
    }

    function enterMeasurement(input, state) {
        if (state.manual && state.manual === input.value) return false;
        var result = String(minutes(elapsed(state, Date.now())));
        if (input.value !== result) write(input, result);
        return true;
    }

    function prepareSubmit(form) {
        eachMeasuredField(form, function (input, _slug, state) {
            enterMeasurement(input, state);
        });
    }

    // A submit button's default action validates before the submit event fires.
    document.addEventListener("click", function (event) {
        var button = event.target.closest?.("button, input");
        if (button && button.form && (button.type === "submit" || button.type === "image") && !button.matches(":disabled")) {
            prepareSubmit(button.form);
        }
    }, true);

    // Finish only after native validation and the date control have accepted the submission.
    document.addEventListener(
        "submit",
        function (event) {
            if (!event.target || !event.target.querySelectorAll) return;
            var invalid = null;
            eachMeasuredField(event.target, function (input, slug, state) {
                store(slug, null);
                if (enterMeasurement(input, state) && !invalid && !input.checkValidity()) invalid = input;
            });
            if (invalid) {
                event.preventDefault();
                event.stopImmediatePropagation();
                invalid.reportValidity();
            }
        },
        true,
    );

    document.addEventListener("alpine:init", function () {
        var account = document.body.dataset.userId;
        if (account && readAll().account !== account) writeAll({ account: account, measurements: {} });
        window.Alpine.addInitSelector(function () {
            return "[x-stopwatch]";
        });
        // Bound attributes (:type, :data-stopwatch-slug) are set before a custom directive runs.
        window.Alpine.directive("stopwatch", function (el, _binding, utilities) {
            var widget = enhance(el);
            if (widget) utilities.cleanup(widget.destroy);
        });
    });

    window.stopwatch = {
        begin: begin,
        pause: pause,
        resume: resume,
        elapsed: elapsed,
        minutes: minutes,
        format: format,
        load: load,
        store: store,
        markManual: markManual,
        prepareSubmit: prepareSubmit,
        enhance: enhance,
    };
})();
