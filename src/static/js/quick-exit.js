/*
 * Mitschauen-/Shoulder-Surfing-Schutz (Refs #2136, Befund N-2).
 *
 * Zwei getrennte Funktionen in einer Datei, weil sie sich dieselbe
 * Sichtblende und dieselbe Konfiguration teilen:
 *
 * 1. "Schnell verlassen" — Knopf in der Kopfleiste, Ctrl/Cmd+Shift+X oder
 *    Shift+Esc. Reihenfolge ist bewusst (1) verdecken, (2) abmelden,
 *    (3) navigieren: die Person, die mitliest, steht neben dem Geraet, nicht
 *    vor dem Server. Auf die Logout-Antwort wird NICHT gewartet — sie kommt
 *    an, waehrend die neue Seite schon laedt (``sendBeacon``/``keepalive``).
 * 2. Sichtschutz bei Fokusverlust (opt-in je Einrichtung) — legt bei
 *    ``blur``/``visibilitychange`` eine deckende Flaeche ueber den Inhalt.
 *    Freigabe nur per Klick oder Taste, KEIN Timer (WCAG 2.2.1) und keine
 *    Bewegung.
 *
 * WARUM EIGENE DATEI (statt einer Alpine-Komponente in base-layout.js):
 * Die precachten Offline-Shells erben ``offline_base.html`` und muessen
 * byte-gleich bleiben (Refs #1966) — sie duerfen also keine Facility-Werte
 * serverseitig rendern. Diese Datei laeuft dort mit demselben statischen
 * Script-Tag und liest die Konfiguration aus ``localStorage``, wo die
 * ONLINE-Seiten sie hinterlegt haben. Ohne Spiegel greifen die Vorgaben
 * (Standardziel, Sichtschutz aus).
 *
 * FACILITY SWITCH (Refs #3098): the facility turns the whole protection on or
 * off, the profile only hides the button. Pages of a facility carry both as
 * ``data-`` attributes with the facility, an opaque account key and the revision
 * the database stored with the last change of these values, and copy them into
 * the same ``localStorage`` mirror; every write carries an id of its own. A
 * revision orders states only within one facility and account: there the mirror
 * keeps the newer state, while the state of another facility or account always
 * replaces it. Online a page applies the values the server rendered for it. The
 * offline layout renders no values: it takes target and privacy screen from the
 * mirror, shows the button and asks the server for the current state while it is
 * reachable. Every change of the mirror by another page withdraws what an open
 * page had confirmed, whatever the change carries: the button shows and quick
 * exit stays on until an answer of the own session to a request sent after that
 * change confirms the state for exactly this page; offline until the page is
 * reloaded. For its sign-out the offline layout first fetches a token, which the
 * exit waits for briefly.
 *
 * KEIN Audit-Ereignis und kein Zaehler: Zweck der Aktion ist der Schutz der
 * Person, nicht die Rechenschaft ueber ihr Verhalten.
 */
(function () {
    "use strict";

    // Muss mit ``core.models.settings.DEFAULT_QUICK_EXIT_URL`` uebereinstimmen
    // (Drift-Guard: src/tests/test_quick_exit.py). Die Offline-Shell hat
    // keinen Server, der die Vorgabe rendern koennte — deshalb steht sie hier.
    var DEFAULT_URL = "https://www.wikipedia.org/";
    var STORAGE_KEY = "anlaufstelle.quickExit";
    // R-L3-9: Deckel fuer das Warten auf die persistente Schluessel-Loeschung.
    // Lang genug fuer einen IndexedDB-Roundtrip, kurz genug, dass ein Haenger
    // die Flucht nicht aufhaelt (die Blende liegt in dieser Zeit bereits).
    var KEY_DROP_TIMEOUT_MS = 500;
    // R-L3-12: dreiwertiges Ergebnis der Loeschung. Der Unterschied ist NICHT
    // kosmetisch — der ``key-cleared``-Empfaenger in crypto.js verankert einen
    // noch vorhandenen Schluessel wieder (``cachedKey = row.cryptoKey``). Ein
    // Broadcast nach Timeout oder Fehler waere also schlimmer als keiner: er
    // koennte einem Fremd-Tab den bereits verworfenen Memory-Key
    // zurueckgeben.
    var KEY_DROP_CLEARED = "cleared";
    var KEY_DROP_TIMEOUT = "timeout";
    var KEY_DROP_ERROR = "error";

    function _body() {
        return document.body;
    }

    // --- Spaete Antworten der alten Seite (Refs #2352) ----------------------
    //
    // Zwischen Logout und dem Festschreiben der Zielseite laeuft die alte Seite
    // noch. Eine Anfrage, die in diesem Fenster antwortet, sieht bereits den
    // ausgeloggten Server — und dessen Antwort ist eine Weiterleitung auf
    // ``/login/``. Folgt die alte Seite ihr (HTMX per ``HX-Redirect``, der
    // Zeitstrom-Watch per ``location.assign``), BRICHT diese Navigation die zur
    // neutralen Seite ab: im Fenster stuende die Anmeldeseite der Anwendung.
    //
    // Deshalb gilt ab dem Ausloesen: laufende HTMX-Anfragen werden abgebrochen,
    // neue nicht mehr gestartet, und eine trotzdem eintreffende Antwort wird
    // vor jeder Verarbeitung verworfen (``htmx:beforeOnLoad`` laeuft VOR der
    // Auswertung von ``HX-Redirect``/``HX-Location``/``HX-Refresh``). Fuer die
    // fetch-basierten Leser setzt ``quickExit`` die bestehende Logout-Marke
    // ``window.__logoutInFlight`` (Vertrag aus sw-register.js), bei der
    // zeitstrom-live-watch.js nicht mehr selbst navigiert.
    //
    // Die Listener haengen sofort beim Laden (Capture am ``document``), nicht
    // erst in ``init``: nur so ist jede Anfrage erfasst, die danach startet.
    var _exiting = false;
    var _inflight = [];

    function _htmxElt(event) {
        return (event.detail && event.detail.elt) || event.target;
    }

    document.addEventListener(
        "htmx:beforeRequest",
        function (event) {
            if (_exiting) {
                event.preventDefault();
                return;
            }
            var elt = _htmxElt(event);
            if (elt && _inflight.indexOf(elt) === -1) _inflight.push(elt);
        },
        true
    );

    document.addEventListener(
        "htmx:afterRequest",
        function (event) {
            var index = _inflight.indexOf(_htmxElt(event));
            if (index !== -1) _inflight.splice(index, 1);
        },
        true
    );

    document.addEventListener(
        "htmx:beforeOnLoad",
        function (event) {
            if (_exiting) event.preventDefault();
        },
        true
    );

    function _abortHtmxRequests() {
        var pending = _inflight.slice();
        _inflight = [];
        pending.forEach(function (elt) {
            try {
                // htmx haengt seinen Abbruch-Handler an ``body`` und liest das
                // Element aus ``detail.elt`` — ``htmx.trigger`` setzt es, der
                // Fallback baut dasselbe Ereignis von Hand.
                if (window.htmx && typeof window.htmx.trigger === "function") {
                    window.htmx.trigger(elt, "htmx:abort");
                } else {
                    elt.dispatchEvent(new CustomEvent("htmx:abort", { bubbles: true, detail: { elt: elt } }));
                }
            } catch (_e) {
                // best-effort — ``htmx:beforeOnLoad`` verwirft die Antwort ohnehin.
            }
        });
    }

    function _markLogoutNavigation() {
        window.__logoutInFlight = Date.now();
    }

    // Refs #2352: Die Logout-Marke oben ist bewusst befristet. Laedt die
    // Zielseite laenger, liefe ein spaeter Poll der alten Seite trotzdem nach
    // /login/. Darum zusaetzlich eine unbefristete Marke plus ein Ereignis:
    // Pollende Module (zeitstrom-live-watch.js) stoppen darauf sofort und
    // dauerhaft — das Dokument wird ohnehin verlassen.
    function _announceLeaving() {
        window.__quickExitLeaving = true;
        try {
            document.dispatchEvent(new CustomEvent("quick-exit:leaving"));
        } catch (err) {
            // best-effort — die Marke oben wird vor jedem Poll ohnehin gelesen.
        }
    }

    /** Nur http/https navigieren — ``javascript:``/``data:`` waeren XSS.
     *
     * Der Wert kommt zwar aus einem validierten Settings-Feld, laeuft aber
     * ueber ``localStorage`` (same-origin beschreibbar) in die Offline-Shell.
     * Die zweite Pruefung kostet nichts und schliesst genau diesen Umweg.
     */
    function _isNavigableUrl(value) {
        if (!value) return false;
        try {
            var parsed = new URL(value, window.location.href);
            return parsed.protocol === "http:" || parsed.protocol === "https:";
        } catch (_e) {
            return false;
        }
    }

    function _readMirror() {
        try {
            var storage = window.localStorage;
            var raw = storage.getItem(STORAGE_KEY);
            var newest = null;
            try {
                newest = raw ? JSON.parse(raw) : null;
            } catch (_ignoredLegacy) {
                // A damaged legacy slot must not hide intact revision slots.
            }
            // Every writer sets the shared slot last, so it names the facility and
            // account the device follows (Refs #3098). Within them the highest
            // revision counts. Each revision has its own slot: two tabs cannot
            // overwrite one another between comparing and writing the shared slot.
            var context = newest ? _context(newest) : null;
            for (var i = 0; i < storage.length; i++) {
                var key = storage.key(i);
                if (!key || key.indexOf(STORAGE_KEY + ":") !== 0) continue;
                var entry;
                try {
                    entry = JSON.parse(storage.getItem(key));
                } catch (_ignored) {
                    continue;
                }
                if (!entry || (context !== null && _context(entry) !== context)) continue;
                if (!newest || _revision(entry.revision) >= _revision(newest.revision)) newest = entry;
            }
            return newest;
        } catch (_e) {
            return null;
        }
    }

    var _writes = 0;

    /** A value no other write stores (Refs #3098): an unchanged state written
     * again still reaches the other open pages as a change. */
    function _writeId() {
        _writes += 1;
        var random = Math.random().toString(36).slice(2);
        try {
            random = window.crypto.getRandomValues(new Uint32Array(2)).join("-");
        } catch (_e) {
            // Without a random source the time and the counter still differ.
        }
        return Date.now().toString(36) + "-" + _writes + "-" + random;
    }

    /** Store a state; ``false`` when the device could not keep it. */
    function _writeMirror(state) {
        try {
            var storage = window.localStorage;
            var value = JSON.stringify(Object.assign({}, state, { write: _writeId() }));
            var revision = _revision(state.revision);
            if (revision) storage.setItem(STORAGE_KEY + ":" + revision, value);
            // Keep the legacy slot readable by pages loaded before the update.
            storage.setItem(STORAGE_KEY, value);
            // Delete only older slots, never the one another writer just added,
            // and every slot of another facility, archive or account.
            var context = _context(state);
            for (var i = storage.length - 1; i >= 0; i--) {
                var key = storage.key(i);
                if (!key || key.indexOf(STORAGE_KEY + ":") !== 0) continue;
                if (_revision(key.slice(STORAGE_KEY.length + 1)) < revision || _isForeign(storage.getItem(key), context)) {
                    storage.removeItem(key);
                }
            }
            return true;
        } catch (_e) {
            // Online values still apply if the device cannot persist them. A state
            // left behind could be another account's: drop it, so that other views
            // show the button instead of keeping it.
            _dropMirror();
            return false;
        }
    }

    function _dropMirror() {
        try {
            var storage = window.localStorage;
            for (var i = storage.length - 1; i >= 0; i--) {
                var key = storage.key(i);
                if (key === STORAGE_KEY || (key && key.indexOf(STORAGE_KEY + ":") === 0)) storage.removeItem(key);
            }
        } catch (_e) {
            // Nothing readable is left behind when the storage refuses access.
        }
    }

    /** Facility (or archive) and account a state belongs to (Refs #3098).
     *
     * Archive states name no facility, only an opaque key of the archive. The
     * account matters because the personal switch decides the button.
     */
    function _context(state) {
        if (!state || typeof state !== "object") return "|";
        return (state.archived ? "archive:" + (state.archive || "") : state.scope || "") + "|" + (state.account || "");
    }

    /** Whether a stored slot holds a state of another ``context``. */
    function _isForeign(raw, context) {
        try {
            var entry = JSON.parse(raw);
            return !!entry && _context(entry) !== context;
        } catch (_e) {
            return false;
        }
    }

    /** Persisted change order of a state; zero for legacy device values. */
    function _revision(value) {
        return Number(value) || 0;
    }

    /** Whether the stored state is newer than ``revision`` (Refs #3098).
     *
     * Revisions count the changes of all facilities, so only a state of the same
     * facility and account can be newer. Any other one is replaced, never kept.
     */
    function _isOutdated(revision, context) {
        var mirror = _readMirror();
        return !!mirror && _context(mirror) === context && _revision(mirror.revision) > _revision(revision);
    }

    /** Pages of a facility render its values; shells and fallback do not. */
    function _hasServerConfig() {
        var body = _body();
        if (!body) return false;
        return typeof body.dataset.quickExitUrl === "string" || typeof body.dataset.quickExitEnabled === "string";
    }

    /** Pages without a facility may still render the personal switch (Refs #3098). */
    function _hasOwnValues() {
        return _hasServerConfig() || typeof _body().dataset.quickExitButton === "string";
    }

    /** A switch from its ``data-`` attribute, else from the mirror; on unless off. */
    function _switch(attribute, mirrored) {
        if (typeof attribute === "string") return attribute === "1";
        return mirrored !== false;
    }

    /** A configuration from a stored or fetched state. */
    function _fromState(state) {
        return {
            url: _isNavigableUrl(state.url) ? state.url : DEFAULT_URL,
            privacyScreen: !!state.privacyScreen,
            enabled: state.enabled !== false,
            button: state.button !== false,
            revision: _revision(state.revision) || undefined,
            archived: state.archived || undefined,
            archive: state.archive || undefined,
        };
    }

    /** Facility (or archive) and account of the values the page itself carries. */
    function _pageContext() {
        var dataset = _body().dataset;
        return _context({
            scope: dataset.quickExitScope,
            account: dataset.quickExitAccount,
            archived: dataset.quickExitArchived === "1",
            archive: dataset.quickExitArchive,
        });
    }

    /** The safe direction (Refs #3098): while it is unclear whose state applies,
     * the button shows and quick exit stays on. Only a confirmed state of the
     * own facility and account may hide it. */
    function _safeConfig() {
        return Object.assign({}, _active || _fromState({}), { enabled: true, button: true });
    }

    /** Turn to the safe direction (Refs #3098). Only a reload or an answer of
     * the session to a request sent after the last change confirms again. */
    function _withdraw() {
        _applyConfig(_safeConfig());
    }

    /** Values of a view without own ones (Refs #3098): the stored target and
     * privacy screen, but the device state alone never hides the button. It may
     * be another account's; only an answer of the session confirms it. */
    function _neutralConfig() {
        // A page without a facility may hide it by the personal switch it rendered.
        var button = _body().dataset.quickExitButton !== "0";
        return Object.assign(_fromState(_readMirror() || {}), { enabled: true, button: button });
    }

    /** Raw shared slot: every write changes it, also before its event arrives. */
    function _stamp() {
        try {
            return window.localStorage.getItem(STORAGE_KEY);
        } catch (_e) {
            return null;
        }
    }

    /** Another page changed the device state (Refs #3098). Neither its content nor
     * the order or bundling of the events counts: whose state applies is unclear
     * again, so the button shows and the session is asked once more. */
    function _onDeviceChange() {
        _changes += 1;
        _withdraw();
        if (!_asking) _fetchState(_body().dataset.quickExitStateUrl);
    }

    /** Konfiguration: Online aus den ``data-``-Attributen, offline aus dem Spiegel. */
    function _config() {
        var body = _body();
        var dataset = body ? body.dataset : {};
        var mirror = _readMirror() || {};
        // Online the values the server rendered for this page count, whatever the
        // device stored (also after a restore). Without own values the stored ones do.
        if (!_hasServerConfig()) {
            var stored = _fromState(mirror);
            // A page may render the personal switch alone.
            stored.button = _switch(dataset.quickExitButton, mirror.button);
            return stored;
        }
        var url = dataset.quickExitUrl;
        return {
            url: _isNavigableUrl(url) ? url : DEFAULT_URL,
            privacyScreen: dataset.privacyScreen === "1",
            enabled: _switch(dataset.quickExitEnabled, mirror.enabled),
            button: _switch(dataset.quickExitButton, mirror.button),
            revision: _revision(dataset.quickExitRevision) || undefined,
            archived: dataset.quickExitArchived === "1" || undefined,
            archive: dataset.quickExitArchive || undefined,
        };
    }

    function _logoutUrl() {
        var body = _body();
        return (body && body.dataset.quickExitLogoutUrl) || "";
    }

    function _overlay() {
        return document.getElementById("privacy-screen");
    }

    function _overlayPanel() {
        return document.getElementById("privacy-screen-panel");
    }

    function _resumeButton() {
        return document.getElementById("privacy-screen-resume");
    }

    /** Alles unter der Blende: jedes direkte body-Kind ausser ihr selbst.
     *
     * Bewusst nicht die Aufzaehlung "main + nav + Leiste": Der Skip-Link ist
     * ebenfalls ein direktes body-Kind und bliebe sonst fokussierbar — die
     * Blende haette ein Loch, durch das die Tabulator-Taste hinausfuehrt. Eine
     * generische Regel deckt ausserdem alles ab, was spaeter dazukommt
     * (Banner, Consent-Leiste, weitere Layout-Bausteine).
     */
    function _shieldedRegions() {
        var overlay = _overlay();
        return Array.prototype.filter.call(document.body.children, function (element) {
            return element !== overlay && element.tagName !== "SCRIPT";
        });
    }

    var _supportsInert = typeof HTMLElement !== "undefined" && "inert" in HTMLElement.prototype;

    /** Inhalt unter der Blende stilllegen.
     *
     * ``visibility: hidden`` ist der eigentliche Riegel: Es nimmt den Inhalt
     * aus der Darstellung, aus der Tab-Reihenfolge UND aus dem
     * Accessibility-Baum. Ein blosses Overlay davor waere nur optisch — bei
     * "Schnell verlassen" muss der Inhalt auch dann weg sein, wenn die
     * Navigation haengt. ``inert`` kommt zusaetzlich obendrauf (und ist der
     * einzige Traeger, wo es unterstuetzt wird); wo es fehlt, uebernimmt
     * ``aria-hidden`` die Rolle im Accessibility-Baum. Fokussierbare Reste in
     * einem ``aria-hidden``-Teilbaum kann es dabei nicht geben — die
     * Sichtbarkeit ist ja gleichzeitig weg (axe: aria-hidden-focus).
     */
    function _shield(active) {
        _shieldedRegions().forEach(function (region) {
            if (_supportsInert) {
                region.inert = active;
            } else if (active) {
                region.setAttribute("aria-hidden", "true");
            } else {
                region.removeAttribute("aria-hidden");
            }
            region.style.visibility = active ? "hidden" : "";
        });
    }

    var _lastFocused = null;

    function _showOverlay(mode) {
        var overlay = _overlay();
        if (!overlay) return;
        var panel = _overlayPanel();
        // Beim Verlassen bleibt die Flaeche leer: die Aufforderung
        // "Zum Fortfahren ..." waere dort falsch — es geht gerade nicht weiter.
        if (panel) panel.hidden = mode === "exit";
        overlay.dataset.mode = mode;
        overlay.hidden = false;
    }

    function _hideOverlay() {
        var overlay = _overlay();
        if (!overlay) return;
        overlay.hidden = true;
        delete overlay.dataset.mode;
    }

    function _isOverlayVisible() {
        var overlay = _overlay();
        return !!overlay && !overlay.hidden;
    }

    // --- Sichtschutz -------------------------------------------------------

    function armPrivacyScreen() {
        if (_isOverlayVisible()) return;
        _lastFocused = document.activeElement;
        _showOverlay("privacy");
        _shield(true);
        var resume = _resumeButton();
        if (resume) resume.focus();
    }

    /** WCAG 2.4.3: Fokus zurueck auf das Element, das ihn vor der Blende hatte. */
    function releasePrivacyScreen() {
        var overlay = _overlay();
        if (!overlay || overlay.dataset.mode !== "privacy") return;
        _hideOverlay();
        _shield(false);
        var previous = _lastFocused;
        _lastFocused = null;
        if (previous && typeof previous.focus === "function" && document.contains(previous)) {
            previous.focus();
        }
    }

    // --- Schnell verlassen -------------------------------------------------

    /** Abmelden ohne auf die Antwort zu warten.
     *
     * ``sendBeacon`` mit ``application/x-www-form-urlencoded``-Blob: der
     * CSRF-Token muss im Body stehen, weil ein Beacon keine eigenen Header
     * setzen kann und der Cookie ``HttpOnly`` ist (Refs #602). Fehlt
     * ``sendBeacon`` (oder lehnt es die Uebergabe ab), uebernimmt ein
     * ``fetch`` mit ``keepalive`` — dieselbe Zusage, die Anfrage ueberlebt
     * die Navigation.
     */
    function _sendLogout(url, token) {
        var body = "csrfmiddlewaretoken=" + encodeURIComponent(token);
        if (navigator.sendBeacon) {
            var blob = new Blob([body], { type: "application/x-www-form-urlencoded" });
            if (navigator.sendBeacon(url, blob)) return true;
        }
        try {
            window.fetch(url, {
                method: "POST",
                keepalive: true,
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-CSRFToken": token,
                },
                body: body,
            });
        } catch (_e) {
            // Auch ein gescheiterter Logout darf die Navigation nicht
            // aufhalten — sichtbar ist am Geraet nur die neue Seite.
            return false;
        }
        return true;
    }

    /** Ends the server session. Returns a promise only while the request still
     * has to be handed to the browser. */
    function _logout() {
        var url = _logoutUrl();
        if (!url) return null; // static fallback page: nothing to sign out of
        var token = (typeof window.getCsrfToken === "function" && window.getCsrfToken()) || "";
        // The offline layout renders no token (its shells are the same for
        // everybody), so it is fetched. Without a server there is no sign-out.
        if (token || !_body().hasAttribute("data-offline-shell") || !window.csrfUtils) {
            _sendLogout(url, token);
            return null;
        }
        var handedOver = window.csrfUtils.refresh().then(function (fresh) {
            if (fresh) _sendLogout(url, fresh);
        });
        var gaveUp = new Promise(function (resolve) {
            window.setTimeout(resolve, KEY_DROP_TIMEOUT_MS);
        });
        return Promise.race([handedOver, gaveUp]).catch(function () {});
    }

    /** Sitzungsschluessel verwerfen — und zwar FERTIG, bevor navigiert wird.
     *
     * ``clearSessionKey`` nullt den RAM-Key synchron, loescht die persistente
     * Zeile aber erst nach einem asynchronen IndexedDB-Open und zwei
     * abgewarteten Deletes (crypto.js). Reisst ``location.replace`` den
     * Ausfuehrungskontext vorher weg, ist die Loeschung nicht garantiert — die
     * naechste same-origin-Shell koennte den Schluessel wieder laden und die
     * Offline-Daten damit erneut entschluesseln. Offline ist das der EINZIGE
     * wirksame Riegel (ein Server-Logout gibt es dort nicht).
     *
     * Gewartet wird mit Deckel (R-L3-9): haengt IndexedDB, gewinnt der Timer
     * und es wird trotzdem navigiert. Das ist vertretbar, weil die Blende zu
     * diesem Zeitpunkt bereits liegt — der Bildschirm ist geschuetzt, auch
     * wenn die Aufraeumarbeit noch laeuft.
     *
     * Liefert (R-L3-12) ``KEY_DROP_CLEARED`` / ``KEY_DROP_TIMEOUT`` /
     * ``KEY_DROP_ERROR`` statt nur "fertig". Nur der erste Fall ist ein
     * NACHWEIS, dass die persistente Zeile weg ist — und nur er darf den
     * Cross-Tab-Broadcast ausloesen.
     *
     * ``KEY_DROP_CLEARED`` verlangt seit R-L3-13 ZWEI Belege: die ausdrueckliche
     * Erfolgsmeldung von ``clearSessionKey()`` UND eine leere Rueckleseprobe
     * (``hasPersistedSessionKey()``). Der Deckel umspannt beide Schritte.
     */
    function _dropSessionKey() {
        var session = window.crypto_session;
        if (!session || typeof session.clearSessionKey !== "function") {
            // Kein Krypto-Modul (Testharness, abgebrochener Ladevorgang): Wir
            // haben nichts geloescht und duerfen es auch nicht behaupten.
            return Promise.resolve(KEY_DROP_ERROR);
        }
        return Promise.race([
            _clearAndVerify(session),
            new Promise(function (resolve) {
                window.setTimeout(function () {
                    resolve(KEY_DROP_TIMEOUT);
                }, KEY_DROP_TIMEOUT_MS);
            }),
        ]);
    }

    /** Loeschen und den Erfolg NACHLESEN — kein Verlass auf die Zusage allein.
     *
     * Zwei Stufen, beide noetig (R-L3-13):
     *   1. ``clearSessionKey()`` meldet seit Refs #2136 ``{persisted: true}``
     *      nur, wenn der IndexedDB-Delete des Schluessels wirklich durchlief.
     *      Alles andere — eine Rejection, eine synchrone Rueckkehr (also gar
     *      kein Promise), ein fehlendes oder falsches Ergebnisobjekt — heisst
     *      "nicht nachgewiesen".
     *   2. Danach wird die Zeile zurueckgelesen. Erst wenn sie nachweislich
     *      FEHLT, gilt die Loeschung als belegt. Diese zweite Stufe faengt
     *      auch den Fall ab, dass eine aeltere/fremde crypto.js-Fassung
     *      ``{persisted:true}`` meldet, ohne es halten zu koennen.
     */
    function _clearAndVerify(session) {
        var pending;
        try {
            pending = session.clearSessionKey();
        } catch (_e) {
            return Promise.resolve(KEY_DROP_ERROR);
        }
        if (!pending || typeof pending.then !== "function") {
            // Synchrone Rueckkehr: es gibt nichts, worauf man warten koennte,
            // und damit auch keinen Nachweis.
            return Promise.resolve(KEY_DROP_ERROR);
        }
        return Promise.resolve(pending).then(function (outcome) {
            if (!outcome || outcome.persisted !== true) return KEY_DROP_ERROR;
            return _confirmKeyRowGone(session);
        }, function () {
            return KEY_DROP_ERROR;
        });
    }

    /** Rueckleseprobe: liegt die Schluesselzeile wirklich nicht mehr da? */
    function _confirmKeyRowGone(session) {
        if (typeof session.hasPersistedSessionKey !== "function") return KEY_DROP_ERROR;
        var probe;
        try {
            probe = session.hasPersistedSessionKey();
        } catch (_e) {
            return KEY_DROP_ERROR;
        }
        if (!probe || typeof probe.then !== "function") return KEY_DROP_ERROR;
        return Promise.resolve(probe).then(function (stillThere) {
            return stillThere ? KEY_DROP_ERROR : KEY_DROP_CLEARED;
        }, function () {
            return KEY_DROP_ERROR;
        });
    }

    /** Fehlgeschlagene Loeschung sichtbar machen, ohne die Flucht aufzuhalten. */
    function _warnKeyDropFailed(status) {
        try {
            if (!window.console || typeof window.console.warn !== "function") return;
            window.console.warn(
                status === KEY_DROP_TIMEOUT
                    ? "Schnell verlassen: Die Loeschung des lokalen Sitzungsschluessels war nach " +
                          KEY_DROP_TIMEOUT_MS +
                          " ms nicht abgeschlossen. Es wird trotzdem verlassen; der Schluessel kann bis zum " +
                          "naechsten Abmelden, Idle-Wipe oder Ablauf der Offline-Berechtigung bestehen bleiben."
                    : "Schnell verlassen: Die Loeschung des lokalen Sitzungsschluessels ist nicht nachgewiesen " +
                          "(Fehler oder Zeile weiterhin vorhanden). Es wird trotzdem verlassen; der Schluessel kann " +
                          "bis zum naechsten Abmelden, Idle-Wipe oder Ablauf der Offline-Berechtigung bestehen bleiben."
            );
        } catch (_e) {
            // ignore — eine Warnung darf die Flucht nicht aufhalten.
        }
    }

    /** Anderen Tabs sagen, dass ihr Memory-Key ohne Grundlage dasteht.
     *
     * Derselbe Kanal, den crypto.js nach dem Idle-Wipe nutzt
     * (``syncOrchestrator.broadcast({type:"key-cleared"})``). Der Empfaenger in
     * crypto.js verwirft NUR seinen Memory-Key und prueft vorher, ob die
     * IndexedDB-Zeile wirklich fehlt — steht sie noch, VERANKERT er seinen
     * Schluessel stattdessen neu (``cachedKey = row.cryptoKey``). Deshalb wird
     * ausschliesslich nach einem nachgewiesenen ``KEY_DROP_CLEARED`` gesendet:
     * ein Broadcast nach Timeout oder Fehler koennte einem Fremd-Tab den
     * bereits verworfenen Schluessel zurueckgeben (R-L3-12).
     *
     * Der gerenderte DOM eines zweiten Tabs bleibt trotzdem stehen: Quick-Exit
     * wirkt pro Fenster (siehe Restrisiken in docs/threat-model.md).
     */
    function _broadcastKeyCleared() {
        try {
            var syncOrchestrator = window.syncOrchestrator;
            if (syncOrchestrator && typeof syncOrchestrator.broadcast === "function") {
                syncOrchestrator.broadcast({ type: "key-cleared" });
            }
        } catch (_e) {
            // best-effort — ohne BroadcastChannel ist das ohnehin ein No-op.
        }
    }

    /** Fehlgeschlagene Referrer-Unterdrueckung sichtbar machen, ohne die Flucht
     *  aufzuhalten.
     *
     * Der Wortlaut ist FEST und datenarm: weder die Zieladresse noch der
     * Ausnahme-Text gehen in die Konsole. Eine Konsolenzeile landet in
     * Screenshots, Fehlerberichten und Bildschirmaufnahmen — die Zieladresse
     * dort auszugeben waere genau die Angabe, die der Sprung vor Dritten
     * verbergen soll, und eine fremde Ausnahme-Meldung koennte beliebigen
     * Inhalt nachziehen.
     *
     * Selbst gekapselt wie ``_warnKeyDropFailed``: eine ersetzte oder
     * fehlerhafte ``console.warn`` darf den Sprung nicht verhindern.
     */
    function _warnReferrerSuppressionFailed() {
        try {
            if (!window.console || typeof window.console.warn !== "function") return;
            window.console.warn(
                "Schnell verlassen: Die Unterdrueckung der Herkunft fuer den Sprung konnte nicht gesetzt " +
                    "werden. Es wird trotzdem verlassen; das Sprungziel kann dabei erfahren, von welcher " +
                    "Adresse aus gesprungen wurde."
            );
        } catch (_e) {
            // ignore — eine Warnung darf die Flucht nicht aufhalten.
        }
    }

    /** Diese EINE Navigation referrerfrei machen (Refs #2179).
     *
     * Das Dokument wird mit ``Referrer-Policy: strict-origin-when-cross-origin``
     * ausgeliefert (``settings/prod.py``). Ein https->https-Sprung auf eine
     * fremde Origin schickt dem Sprungziel damit ``Referer: https://<origin>/``
     * — die Policy schneidet zwar den Pfad ab, aber im Server-Log des Ziels
     * (per Vorgabe ein Dritter) steht, dass unmittelbar zuvor die Instanz einer
     * Beratungsstelle offen war. Fuer ein Feature, dessen Zweck Diskretion ist,
     * ist das ein Informationsleck.
     *
     * ``<meta name="referrer" content="no-referrer">`` wirkt fuer die
     * NACHFOLGENDEN Navigationen desselben Dokuments und laesst den
     * ausgelieferten Header aller anderen Seiten unberuehrt — deshalb wird es
     * erst hier, unmittelbar vor dem Sprung, eingehaengt. Der Weg ueber die
     * DOM-API bleibt CSP-konform (kein Inline-Skript, kein ``style``/``script``).
     *
     * Die Alternative, statt ``location.replace`` einen synthetischen
     * ``<a rel="noreferrer">``-Klick zu feuern, ist die schlechtere: sie kostet
     * den Verlaufs-ERSATZ, die App-Adresse bliebe also im Zurueck-Verlauf
     * stehen — genau das, was der Sprung vermeiden soll.
     */
    function _suppressReferrer() {
        try {
            var head = document.head;
            if (!head) {
                _warnReferrerSuppressionFailed();
                return;
            }
            // Ein vorhandenes Meta ueberschreiben statt ein zweites danebenzulegen:
            // welches von mehreren gilt, ist nichts, worauf sich die Flucht
            // verlassen sollte.
            var vorhandene = head.querySelectorAll('meta[name="referrer"]');
            for (var i = 0; i < vorhandene.length; i += 1) {
                if (vorhandene[i].parentNode) vorhandene[i].parentNode.removeChild(vorhandene[i]);
            }
            var meta = document.createElement("meta");
            meta.setAttribute("name", "referrer");
            meta.setAttribute("content", "no-referrer");
            head.appendChild(meta);
        } catch (_e) {
            // best-effort — eine gescheiterte Politik darf die Flucht nicht
            // aufhalten. Still bleiben darf sie aber auch nicht (siehe unten).
            _warnReferrerSuppressionFailed();
        }
    }

    var HTMX_PATH_KEY = "htmx-current-path-for-history";
    var HTMX_PATH_EVENTS = ["htmx:pushedIntoHistory", "htmx:replacedInHistory", "htmx:historyRestore"];

    function _dropHtmxPathKey() {
        try {
            window.sessionStorage.removeItem(HTMX_PATH_KEY);
        } catch (_e) {
            // best-effort — blocked storage has nothing to remove.
        }
    }

    /** Empty this tab's ``sessionStorage`` and keep the history cache and the
     * filter keys out of it (Refs #2660).
     *
     * htmx keeps up to ten body snapshots of pushed pages under
     * ``htmx-history-cache`` and filter-persistence.js keeps ``filters:<path>``
     * keys there. Both outlive the leave until the tab is closed; only the
     * ``Clear-Site-Data: "storage"`` header of the logout response would remove
     * them, and the beacon does not wait for that response. Same fallback idea
     * as the IndexedDB key drop above.
     *
     * The whole storage is emptied rather than a key list, so keys added later
     * cannot leak. Emptying once is not enough while the document lives on:
     * htmx also saves a snapshot from its own ``popstate`` handler (Back
     * button), with no request that ``_exiting`` could block, so
     * ``historyCacheSize = 0`` turns its snapshot writer into a no-op (vendored
     * htmx 2.0.11 removes the key and returns). filter-persistence.js stops
     * writing once ``window.__tabStorageWiped`` is set. The document is being
     * left, so both stay on for good.
     *
     * htmx also remembers the current path, query string included, under
     * ``htmx-current-path-for-history``. That write sits in a private function
     * of the vendored file (called on a push, a replace and when Back restores
     * a page from the server) and cannot be switched off. The events htmx fires
     * right after each of these writes remove the key again, so it is only
     * there between the write and the event in the same synchronous call. When
     * an earlier step of htmx throws, the write does not happen either.
     *
     * Synchronous and fully guarded: reading ``sessionStorage`` can throw
     * (blocked storage), and that must never delay or block the exit.
     */
    function _wipeTabStorage() {
        window.__tabStorageWiped = true;
        // Same function object each time: repeated wipes add no second listener.
        HTMX_PATH_EVENTS.forEach(function (name) {
            document.addEventListener(name, _dropHtmxPathKey);
        });
        try {
            if (window.htmx && window.htmx.config) window.htmx.config.historyCacheSize = 0;
        } catch (_e) {
            // best-effort — the clear below must still run.
        }
        try {
            window.sessionStorage.clear();
        } catch (_e) {
            // best-effort — leaving must not wait for or depend on this.
        }
        // Refs #2783: a running stopwatch measurement (key of stopwatch.js) ends with
        // the session. Its own try: a blocked sessionStorage must not skip it.
        try {
            window.localStorage.removeItem("anlaufstelle.stopwatch");
        } catch (_e) {
            // best-effort — leaving must not wait for or depend on this.
        }
    }

    /** Gibt ein Promise zurueck, das nach der Navigation aufloest (fuer Tests). */
    function quickExit() {
        // The applied state: a newer one may have arrived from another tab.
        var target = (_active || _config()).url;
        // Refs #2352: zuerst die alte Seite stilllegen — bevor der Logout
        // ueberhaupt losgeht, kann keine ihrer Antworten eine Login-Weiterleitung
        // tragen, die ungeschuetzt ankaeme.
        _exiting = true;
        _markLogoutNavigation();
        _announceLeaving();
        _abortHtmxRequests();
        _showOverlay("exit");
        _shield(true);
        _wipeTabStorage();
        var signingOut = _logout();
        var keyDropped = _dropSessionKey();
        // The sign-out has to be handed over before the page is left.
        var ready = signingOut ? signingOut.then(function () { return keyDropped; }) : keyDropped;
        return ready.then(function (status) {
            if (status === KEY_DROP_CLEARED) {
                _broadcastKeyCleared();
            } else {
                _warnKeyDropFailed(status);
            }
            // Again, in case a late write landed while the key drop was running.
            _wipeTabStorage();
            _suppressReferrer();
            // Marke auffrischen: das Fenster ihrer Leser soll ab der Navigation
            // laufen, nicht ab dem Ausloesen (das Warten oben kostet bis zu
            // ``KEY_DROP_TIMEOUT_MS``).
            _markLogoutNavigation();
            window.location.replace(target);
        });
    }

    // --- Verdrahtung -------------------------------------------------------

    function _isQuickExitShortcut(event) {
        var key = event.key || "";
        if ((event.ctrlKey || event.metaKey) && event.shiftKey && key.toLowerCase() === "x") return true;
        // Shift+Esc als Alternative — reines Esc bliebe ein
        // Character-Key-Shortcut (WCAG 2.1.4) und kollidierte mit dem
        // Schliessen der mobilen Suche (@keydown.escape.window).
        return event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey && (key === "Escape" || key === "Esc");
    }

    function _onKeydown(event) {
        if (_isQuickExitShortcut(event)) {
            // Switched off: the key combination belongs to the browser again.
            if (!_active.enabled) return;
            // Capture-Phase am window: das Kuerzel wirkt auch aus einem
            // fokussierten Eingabefeld heraus und vor jedem Alpine-Handler.
            //
            // ``stopImmediatePropagation`` zusaetzlich zu ``preventDefault``:
            // Das Kuerzel muss EXKLUSIV konsumiert werden. ``preventDefault``
            // unterdrueckt nur die Standardaktion, nicht weitere Listener — die
            // mobile Suche haengt mit ``@keydown.escape.window`` am selben
            // ``window`` und wuerde bei Umschalt+Esc mitfeuern (Dropdown
            // schliessen, Fokus umsetzen), waehrend die Flucht laeuft. Plain
            // ``Esc`` ist davon nicht betroffen: dieser Zweig greift nur bei
            // den beiden Modifier-Kuerzeln.
            event.preventDefault();
            event.stopImmediatePropagation();
            quickExit();
            return;
        }
        if (!_isOverlayVisible()) return;
        if (event.key === "Enter" || event.key === " " || event.key === "Spacebar") {
            // Dieselbe Exklusivitaet fuer die Freigabe: liegt die Blende, ist
            // sie modal — kein anderer Listener darf denselben Tastendruck
            // zusaetzlich verarbeiten.
            event.preventDefault();
            event.stopImmediatePropagation();
            releasePrivacyScreen();
        }
    }

    // The configuration the listeners act on; ``_applyConfig`` replaces it.
    var _active = null;
    // Device changes seen so far, and whether a state request is on its way.
    var _changes = 0;
    var _asking = false;

    function _coversOnBlur(config) {
        return !!config && config.enabled && config.privacyScreen;
    }

    function _applyConfig(config) {
        // Only a change of an applied state counts, not the first one on page load.
        var turnedOn = !!_active && !_coversOnBlur(_active) && _coversOnBlur(config);
        if (_body().dataset.quickExitArchived === "1") config.url = DEFAULT_URL;
        _active = config;
        var button = document.getElementById("quick-exit-button");
        if (button) {
            var slot = button.closest("[data-quick-exit-slot]") || button;
            var visible = config.enabled && config.button;
            // Session-less documents ship the slot hidden. Where there is no slot the
            // button itself is the target, and its classes override ``hidden``.
            slot.hidden = !visible;
            slot.style.display = visible ? "" : "none";
        }
        if (!_coversOnBlur(config)) releasePrivacyScreen();
        // A view that already lost the focus gets no further ``blur`` to react to.
        if (turnedOn && (document.hidden || !document.hasFocus())) armPrivacyScreen();
    }

    /** An answer of the session (Refs #3098). It confirms only if nothing changed
     * on the device since its request left, and on a page with own values only
     * for exactly that page's facility (or archive) and account. */
    function _takeOver(state, changes, stamp) {
        if (!state || _exiting) return;
        if (changes !== _changes || stamp !== _stamp()) {
            // The answer may stem from the previous session: ask again.
            _withdraw();
            _fetchState(_body().dataset.quickExitStateUrl);
            return;
        }
        // The session has no facility (any more): nothing confirms a stored state.
        if (!state.scope && !state.archived) {
            _withdraw();
            return;
        }
        var context = _context(state);
        // An answer for another context, or older than a state stored for its
        // own, never hides the button.
        if ((_hasOwnValues() && context !== _pageContext()) || _isOutdated(state.revision, context)) {
            _withdraw();
            return;
        }
        // Store the answer only if the device does not know its context and
        // revision yet: an unchanged state is not announced to other pages again.
        var mirror = _readMirror();
        var known = !!mirror && _context(mirror) === context && _revision(mirror.revision) === _revision(state.revision);
        if (!known && !_writeMirror(state)) {
            // A state the device cannot keep would leave another one behind.
            _withdraw();
            return;
        }
        _applyConfig(_fromState(state));
    }

    /** Ask the session for its state while online; offline nothing confirms. */
    function _fetchState(url) {
        if (!url || _exiting) return;
        var changes = _changes;
        var stamp = _stamp();
        _asking = true;
        window
            .fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } })
            .then(function (response) {
                if (response.status === 200) return response.json();
                if (response.status !== 403) return null;
                return response.text().then(function (html) {
                    // Parse only inert switch attributes; never insert response HTML.
                    var data = new DOMParser().parseFromString(html, "text/html").body.dataset;
                    if (data.quickExitArchived !== "1" || !data.quickExitRevision) return null;
                    return {
                        archived: true,
                        archive: data.quickExitArchive,
                        account: data.quickExitAccount,
                        enabled: data.quickExitEnabled === "1",
                        button: data.quickExitButton === "1",
                        privacyScreen: data.privacyScreen === "1",
                        revision: _revision(data.quickExitRevision),
                    };
                });
            })
            .then(function (state) {
                _asking = false;
                _takeOver(state, changes, stamp);
            })
            .catch(function () {
                // No server: the button stays until the page is reloaded.
                _asking = false;
            });
    }

    function _onFocusLoss() {
        if (_coversOnBlur(_active)) armPrivacyScreen();
    }

    function init() {
        var own = _hasServerConfig();
        _applyConfig(own ? _config() : _neutralConfig());
        // Only here: a page that is being left must not write its older values back.
        // Every page with own values writes, so that open pages learn of it: no
        // page replaces a newer state of its facility and account with its own,
        // it stores that one again (after a restore, for instance).
        var data = _body().dataset;
        if (own) {
            // Facility and account let other open pages tell whether the state is theirs.
            var url = data.quickExitUrl === undefined ? undefined : _active.url;
            var state = Object.assign({}, _active, { scope: data.quickExitScope, account: data.quickExitAccount, url: url });
            _writeMirror(_isOutdated(data.quickExitRevision, _pageContext()) ? _readMirror() : state);
        }
        window.addEventListener("storage", function (event) {
            // ``key`` is null when the whole storage was cleared.
            if (event.key !== null && event.key !== STORAGE_KEY && event.key.indexOf(STORAGE_KEY + ":") !== 0) return;
            _onDeviceChange();
        });

        var stateUrl = _body().dataset.quickExitStateUrl;
        if (stateUrl && !_hasOwnValues()) _fetchState(stateUrl);

        var button = document.getElementById("quick-exit-button");
        if (button) {
            button.addEventListener("click", function () {
                if (_active.enabled) quickExit();
            });
        }

        var overlay = _overlay();
        if (overlay) overlay.addEventListener("click", releasePrivacyScreen);

        window.addEventListener("keydown", _onKeydown, true);

        // bfcache: ``Cache-Control: no-store`` (Refs #1342) verhindert einen
        // Restore nicht garantiert in jedem Browser. Kommt die Seite trotzdem
        // aus dem Vor-/Zurueck-Cache, stuende dort der Inhalt VOR dem
        // Verlassen — also verdecken und neu laden; nach dem Logout endet der
        // Reload auf /login/. Nur auf angemeldeten Online-Seiten: in der
        // Offline-Shell wuerde ein Reload ins Netz laufen.
        if (_logoutUrl() && !_body().hasAttribute("data-offline-shell")) {
            window.addEventListener("pageshow", function (event) {
                if (!event.persisted) return;
                _showOverlay("exit");
                _shield(true);
                window.location.reload();
            });
        }

        window.addEventListener("blur", _onFocusLoss);
        document.addEventListener("visibilitychange", function () {
            if (document.hidden) _onFocusLoss();
        });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    // Nur fuer die Tests und den Offline-Pfad sichtbar; die UI ruft
    // ausschliesslich ueber Knopf und Tastenkuerzel.
    window.quickExit = {
        DEFAULT_URL: DEFAULT_URL,
        STORAGE_KEY: STORAGE_KEY,
        KEY_DROP_TIMEOUT_MS: KEY_DROP_TIMEOUT_MS,
        config: _config,
        trigger: quickExit,
        arm: armPrivacyScreen,
        release: releasePrivacyScreen,
    };
})();
