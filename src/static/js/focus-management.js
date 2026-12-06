/*
 * Globales Fokus-Management nach HTMX-Partial-Swaps (Refs #1339).
 *
 * Ohne diesen Handler faellt der Tastatur-/Screenreader-Fokus nach JEDEM
 * hx-Swap (Statusbuttons in components/_workitem_row.html, Filter,
 * Formular-Re-Renders) auf <body> zurueck: der getauschte Inhalt bleibt fuer
 * Screenreader stumm, Tab-Nutzer verlieren ihre Position. Dieser Handler setzt
 * nach dem Swap den Fokus auf ein sinnvolles Ziel INNERHALB des getauschten
 * Fragments — damit assistive Technik den neuen Inhalt ansagt und die
 * Tab-Reihenfolge nahtlos dort weiterlaeuft.
 *
 * Reine DOM-Manipulation, CSP-konform (kein Inline-Script, kein eval) — Muster
 * wie der globale Body-Listener in htmx-errors.js (Refs #1016, C2).
 *
 * Historie: entstanden als non-gated Fokus-Quick-Fix (Milestone release-0.22)
 * ohne systematisches WCAG-Audit. Die WCAG-2.1-AA-Umsetzung #1059 hat die
 * Zielwahl seither um Stufe 2 (erstes invalides Feld) ergaenzt.
 *
 * Zielwahl (drei Stufen, Refs #1059 — die im Ticket beschriebene
 * "3-Stufen-Strategie"):
 *   1. Opt-in-Element [autofocus]/[data-hx-focus] im getauschten Fragment,
 *   2. sonst das ERSTE als aria-invalid="true" markierte Feld — nach einem
 *      Server-Re-Render mit Validierungsfehlern landet der Fokus damit auf
 *      dem Feld, das den Fehler traegt (WCAG 3.3.1: der zugehoerige
 *      <ul id="…-error" role="alert"> haengt per aria-describedby daran und
 *      wird mitgelesen),
 *   3. sonst der Swap-Container selbst (nur HIER wird tabindex=-1 ergaenzt,
 *      damit ein generischer <div> .focus() annimmt) — assistive Technik
 *      sagt seinen Inhalt an, Tab laeuft nahtlos weiter.
 * Opt-out und Live-Such-Schutz stehen VOR dieser Wahl und bleiben
 * unveraendert.
 *
 * Trefferansage (Refs #1059, A11Y-035/036, ueberarbeitet Refs #2155): Listen,
 * die per HTMX gefiltert werden, tauschen ihre Tabelle aus — die neue
 * Trefferzahl muss assistive Technik erreichen. Das lief frueher HIER im
 * Skript: ein ``_announceResultCount``-Handler zaehlte die im DOM sichtbaren
 * Zeilen des Swap-Containers und schrieb den Satz in die dauerhafte
 * ``role="status"``-Zeile. Genau das war der Fehler, den #2155 behebt — eine
 * Zeilenzahl ist nicht der echte Gesamtwert des Paginators (Seite 1 von 3
 * zeigt z. B. 25 Zeilen, aber ``paginator.count`` kann weit groesser sein).
 * Die Ansage kommt jetzt serverseitig aus den Listen-Templates selbst
 * (``core/clients/partials/table.html``/``core/cases/partials/table.html``,
 * ``hx-swap-oob``-Fragment mit dem echten Gesamtwert) — dieses Skript zaehlt
 * keine Zeilen mehr.
 *
 * Abgrenzung Live-Suche: Bei keyup-getriggerten Live-Such-/Filterfeldern (z.B.
 * core/search/index.html, core/clients/list.html) darf der Fokus NICHT ins
 * Ergebnis springen — sonst tippt der Nutzer ins Leere. Solche Swaps werden
 * uebersprungen, weil ihr Ausloeser ein noch fokussiertes Texteingabefeld ist
 * (bleibt ausserhalb des Swap-Ziels erhalten). Zusaetzlich existiert das
 * explizite Opt-out-Attribut data-hx-no-focus fuer Sonderfaelle.
 *
 * Background reload (Refs #2709): ``data-hx-no-focus-self-refresh`` on the swap
 * target (condition board) skips setting the focus only when the target reloaded
 * itself (``requestConfig.elt`` is the replaced target) and the focus sits on an
 * element other than ``<body>``. The field board triggers such a reload via
 * ``refresh-conditions``; without this exception the focus (and, with the section
 * out of view, the viewport) jumped there. Actions inside the board (delete,
 * create) start from another element and keep their focus handling.
 * The value ``always`` (tally feed, offline replay and stroke reloads) lifts the
 * ``<body>`` condition: the reload then leaves the focus and the scroll position
 * alone even if nothing holds the focus. If the focus sat on a control inside the
 * target and the reload removed it, the focus moves to the same control in the new
 * content (matched by id, aria-controls or href), else to the target, without
 * scrolling. The scroll position from before such a reload is put back, because
 * scroll anchoring can otherwise carry the page away with the replaced control.
 */
(function () {
    "use strict";

    // Explizites Opt-out: am Swap-Ziel ODER am aktuell fokussierten Element
    // (bzw. einem ihrer Vorfahren) gesetzt, unterbindet das Fokus-Setzen fuer
    // diesen Swap komplett.
    var OPT_OUT_ATTR = "data-hx-no-focus";
    // Opt-out for the background reload only (Refs #2709): a swap target that
    // reloads itself (the request starts from the target, not from an element
    // inside it) no longer pulls the focus. Actions INSIDE the target (other
    // triggering elements) keep their focus handling.
    var SELF_REFRESH_OPT_OUT_ATTR = "data-hx-no-focus-self-refresh";
    // Attribute value that extends the exception to a focus resting on <body>: the
    // feed is a live region that announces itself, so its reload never needs to
    // pull the focus or the viewport, whatever holds the focus.
    var SELF_REFRESH_ALWAYS = "always";
    // Explizites Opt-in: markiert im getauschten Fragment das gewuenschte
    // Fokus-Ziel (hat Vorrang vor der generischen Heuristik).
    var OPT_IN_SELECTOR = "[autofocus], [data-hx-focus]";
    // Stufe 2 (Refs #1059): das erste Feld, das der Server als fehlerhaft
    // zurueckgerendert hat. ``{% aria_field %}``/``components/_form_field.html``
    // setzen genau dieses Attribut am Widget, nicht am Wrapper.
    var INVALID_SELECTOR = '[aria-invalid="true"]';

    // Texteingabe-Feldtypen, deren Fokus bei Live-Suche/Filter NICHT gestohlen
    // werden darf. <select> zaehlt bewusst NICHT dazu: nach einer Auswahl ist es
    // legitim, den Fokus in das gefilterte Ergebnis zu verschieben.
    var TEXT_INPUT_TYPES = ["text", "search", "email", "tel", "url", "number", "password"];

    function _isTextEntry(el) {
        if (!el || el.nodeType !== 1) {
            return false;
        }
        if (el.isContentEditable === true) {
            return true;
        }
        var tag = el.tagName;
        if (tag === "TEXTAREA") {
            return true;
        }
        if (tag === "INPUT") {
            var type = (el.getAttribute("type") || "text").toLowerCase();
            return TEXT_INPUT_TYPES.indexOf(type) !== -1;
        }
        return false;
    }

    // Sucht einen Treffer im Container ODER am Container selbst. Bei einem
    // outerHTML-Swap ist der Container haeufig das getauschte Feld-Fragment,
    // dann traegt er das Attribut selbst und ein reines querySelector (das
    // nur Nachfahren sieht) uebersaehe ihn.
    function _findWithin(container, selector) {
        if (container.matches && container.matches(selector)) {
            return container;
        }
        return container.querySelector(selector);
    }

    // Waehlt ein AUSGEZEICHNETES Fokus-Ziel innerhalb des getauschten Containers:
    // (a) erstes explizit markiertes Element ([autofocus]/[data-hx-focus]),
    // (b) sonst das erste Feld mit aria-invalid="true" (Server-Re-Render mit
    //     Validierungsfehlern — der Fokus soll auf den Fehler zeigen).
    // Findet sich keines, gibt die Funktion null zurueck und der Aufrufer faellt
    // auf den Container selbst zurueck (Stufe 3).
    function _resolveTarget(container) {
        var explicit = _findWithin(container, OPT_IN_SELECTOR);
        if (explicit) {
            return explicit;
        }
        return _findWithin(container, INVALID_SELECTOR);
    }

    function _makeFocusable(el) {
        // NUR fuer den Container-Fallback (Stufe 3): ein generischer <div>
        // nimmt ohne tabindex kein .focus() an; -1 haelt ihn zugleich aus der
        // normalen Tab-Reihenfolge heraus.
        //
        // Refs #1059 (Cross-Review B2', HOCH): Auf die Stufen 1 und 2 darf das
        // NICHT angewandt werden. Deren Ziele sind ausgezeichnete Bedienelemente
        // — nativ fokussierbar und Teil der Tab-Reihenfolge. Ein hier gesetztes
        // tabindex="-1" haette das gerade als fehlerhaft angesagte Feld aus der
        // Vorwaerts-/Rueckwaerts-Navigation entfernt: einmal verlassen, waere es
        // per Tastatur nicht wieder erreichbar gewesen.
        if (!el.hasAttribute("tabindex")) {
            el.setAttribute("tabindex", "-1");
        }
    }

    // Nach einem outerHTML-Swap ist event.detail.target das ERSETZTE (und aus
    // dem DOM geloeste) Element. Der Fokus muss auf das neu eingefuegte Pendant
    // wandern — bei htmx traegt es dieselbe id. Ist das urspruengliche Ziel noch
    // verbunden (innerHTML-Swap), bleibt es unveraendert.
    function _resolveConnectedContainer(target) {
        if (target.isConnected) {
            return target;
        }
        if (target.id) {
            var replacement = document.getElementById(target.id);
            if (replacement) {
                return replacement;
            }
        }
        return null;
    }

    // Keys that identify "the same control" before and after a reload, in order of
    // preference. Feed cards have no id: their toggle button is addressed by the
    // detail region it controls, links by their target.
    var FOCUS_KEY_ATTRS = ["id", "aria-controls", "href"];

    // State right before the swap, for the self-refreshing "always" targets: the
    // scroll position and, when the focus sat inside the target, where it sat.
    // Set by htmx:beforeSwap, consumed (and cleared) by htmx:afterSwap.
    var pendingSwap = null;

    // All keys the control carries, in order of preference.
    function _focusKeys(el) {
        var keys = [];
        for (var i = 0; i < FOCUS_KEY_ATTRS.length; i++) {
            var value = el.getAttribute(FOCUS_KEY_ATTRS[i]);
            if (value) {
                keys.push({ attr: FOCUS_KEY_ATTRS[i], value: value });
            }
        }
        return keys;
    }

    // Snapshot of the scroll position and of where the focus sits, taken right
    // before a background swap of ``target``.
    function _snapshot(target) {
        if (!target || target.nodeType !== 1) {
            return null;
        }
        var active = document.activeElement;
        var focusInside =
            !!active && active !== document.body && active !== target && target.contains(active);
        return {
            target: target,
            focusInside: focusInside,
            keys: focusInside ? _focusKeys(active) : [],
            x: window.scrollX,
            y: window.scrollY,
        };
    }

    function _handleBeforeSwap(event) {
        pendingSwap = _snapshot(event && event.detail ? event.detail.target : null);
    }

    // A request that fails after beforeSwap never reaches afterSwap.
    function _handleSwapAborted() {
        pendingSwap = null;
    }

    // A background reload must never move the reader. Chromium's scroll anchoring
    // can jump the page when the focused control inside the target is replaced,
    // so the position from before the swap is put back.
    function _restoreScroll(pending) {
        if ((window.scrollX !== pending.x || window.scrollY !== pending.y) && window.scrollTo) {
            window.scrollTo(pending.x, pending.y);
        }
    }

    function _isRendered(el) {
        return el.getClientRects().length > 0;
    }

    // The control in the new content that stands for the one that held the focus:
    // the first match for an id or an aria-controls value; a link target only when
    // exactly one rendered control carries it (the same target often appears on
    // several cards).
    function _findTwin(container, keys) {
        for (var k = 0; k < keys.length; k++) {
            var key = keys[k];
            var matches = [];
            var candidates = container.querySelectorAll("[" + key.attr + "]");
            for (var i = 0; i < candidates.length; i++) {
                if (candidates[i].getAttribute(key.attr) === key.value) {
                    matches.push(candidates[i]);
                }
            }
            if (key.attr === "href") {
                matches = matches.filter(_isRendered);
                if (matches.length !== 1) {
                    continue;
                }
            }
            if (matches.length) {
                return matches[0];
            }
        }
        return null;
    }

    function _focusQuietly(el) {
        try {
            el.focus({ preventScroll: true });
        } catch (_e) {
            // Focus can fail in edge cases; keep the starting state.
        }
        return document.activeElement === el;
    }

    // A background reload removed the control that held the focus: hand the focus
    // to its twin in the new content. A twin that cannot take the focus (for
    // example inside a collapsed detail) and a missing twin both fall back to the
    // container. Never scrolls.
    function _restoreFocusInside(container, pending) {
        var twin = _findTwin(container, pending.keys);
        if (twin && _focusQuietly(twin)) {
            return;
        }
        _parkOn(container);
    }

    // Park the focus on the container of a background swap. A tabindex set only for
    // that is taken away again as soon as the focus leaves the container (for
    // example when ban-details-toggle.js hands it back to the control), so the
    // container does not stay focusable for later clicks.
    function _parkOn(container) {
        var added = !container.hasAttribute("tabindex");
        _makeFocusable(container);
        var focused = _focusQuietly(container);
        if (!added) {
            return;
        }
        var release = function () {
            container.removeEventListener("focusout", release);
            if (container.getAttribute("tabindex") === "-1") {
                container.removeAttribute("tabindex");
            }
        };
        if (focused) {
            container.addEventListener("focusout", release);
        } else {
            release();
        }
    }

    // Closing step of a background swap of an "always" target.
    function _finishBackgroundSwap(container, pending, active) {
        if (pending.focusInside && (!active || active === document.body)) {
            _restoreFocusInside(container, pending);
        }
        _restoreScroll(pending);
    }

    function _handleAfterSwap(event) {
        var detail = event && event.detail ? event.detail : {};
        var replaced = detail.target || {};
        var pending = pendingSwap && pendingSwap.target === replaced ? pendingSwap : null;
        pendingSwap = null;
        var target = _resolveConnectedContainer(replaced);

        if (!target || target.nodeType !== 1) {
            return;
        }

        var active = document.activeElement;

        // Explizites Opt-out am Swap-Ziel oder am aktuell fokussierten Element.
        if (target.closest && target.closest("[" + OPT_OUT_ATTR + "]")) {
            return;
        }
        if (active && active.closest && active.closest("[" + OPT_OUT_ATTR + "]")) {
            return;
        }

        // Background reload (e.g. the condition board after "refresh-conditions"):
        // the focus belongs to the area the person was using. Only when the
        // reload took the focus away (the active element is <body>) does the
        // normal target choice below apply.
        var requestElt = detail.requestConfig ? detail.requestConfig.elt : null;
        if (requestElt && requestElt === replaced && target.hasAttribute(SELF_REFRESH_OPT_OUT_ATTR)) {
            var always = target.getAttribute(SELF_REFRESH_OPT_OUT_ATTR) === SELF_REFRESH_ALWAYS;
            if (always && pending) {
                // The focus was inside the target and the reload took it away: keep
                // it in the target. Otherwise nothing held it, so nothing takes it.
                _finishBackgroundSwap(target, pending, active);
            }
            if (always || (active && active !== document.body)) {
                return;
            }
        }

        // War der Fokus vor dem Swap bereits INNERHALB des getauschten Ziels
        // (z.B. htmx hat ihn auf ein Element mit stabiler id restauriert), ist
        // alles gut — nicht dazwischenfunken.
        if (active && active !== document.body && target.contains(active)) {
            return;
        }

        // Live-Suche/Filter: Der Fokus liegt in einem Texteingabefeld AUSSERHALB
        // des Swap-Ziels (keyup-getriggerte Live-Suche haelt den Fokus im Feld).
        // Fokus NICHT stehlen — sonst tippt der Nutzer ins Leere. Bewusst am
        // aktiven Element geprueft (nicht an detail.elt): htmx setzt ``elt`` bei
        // afterSwap auf das Swap-Ziel, nicht auf das ausloesende Eingabefeld.
        if (_isTextEntry(active) && !target.contains(active)) {
            return;
        }

        var focusTarget = _resolveTarget(target);
        if (!focusTarget) {
            // Stufe 3: der Container selbst — und NUR er bekommt tabindex=-1.
            focusTarget = target;
            _makeFocusable(focusTarget);
        }
        try {
            focusTarget.focus({ preventScroll: false });
        } catch (_e) {
            // Fokus kann in Randfaellen scheitern (Element nicht sichtbar o.ae.)
            // — dann bleibt der Ausgangszustand, kein harter Fehler.
        }
    }

    // htmx:afterSwap feuert direkt nach dem DOM-Swap und bubbelt zum body
    // (Muster wie htmx-errors.js). Bewusst afterSwap statt afterSettle: der
    // Fokus soll sitzen, BEVOR eine evtl. Alpine-Reinitialisierung des Fragments
    // dazwischengrätscht.
    document.body.addEventListener("htmx:beforeSwap", _handleBeforeSwap);
    document.body.addEventListener("htmx:swapError", _handleSwapAborted);
    document.body.addEventListener("htmx:responseError", _handleSwapAborted);

    // True when the data-hx-no-focus opt-out applies to a swap of ``container``: on the
    // container or one of its ancestors, or on the control that holds the focus.
    function _optedOut(container) {
        var active = document.activeElement;
        if (container && container.closest && container.closest("[" + OPT_OUT_ATTR + "]")) {
            return true;
        }
        return !!(active && active.closest && active.closest("[" + OPT_OUT_ATTR + "]"));
    }

    // Swaps that do not go through a request (the live watch inserts fetched HTML
    // with htmx.swap) take the snapshot and restore themselves around the swap.
    // The guard acts for EVERY region the live watch swaps, not only the feed: the
    // feed, the handover note, the KPI row, the ban block and the focus box all
    // pass through it, whatever their own attributes say. It therefore honours
    // the same data-hx-no-focus opt-out as the afterSwap path: the opt-out switches
    // off the hand-over of the focus only. The scroll position is put back in every
    // case, because the reader must not be moved by a background swap whoever
    // holds the focus.
    window.backgroundSwapGuard = {
        capture: _snapshot,
        restore: function (target, snapshot) {
            var container = _resolveConnectedContainer(target);
            if (!snapshot) {
                return;
            }
            if (!container || container.nodeType !== 1) {
                _restoreScroll(snapshot);
                return;
            }
            if (_optedOut(container)) {
                _restoreScroll(snapshot);
                return;
            }
            _finishBackgroundSwap(container, snapshot, document.activeElement);
        },
    };
    document.body.addEventListener("htmx:afterSwap", _handleAfterSwap);
})();
