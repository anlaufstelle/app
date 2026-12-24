/*
 * Service Worker registration, offline-queue message bridge, and logout
 * cleanup for the encrypted offline mode.
 *
 * On every logout-form submit (desktop + mobile nav), we:
 *   1. Wipe the in-memory CryptoKey
 *   2. Purge all encrypted IndexedDB stores
 * The server still sends Clear-Site-Data: "storage" as defence in depth.
 *
 * Refs #573, #576, #1351, #1386, #1593.
 */
(function () {
    "use strict";

    // Refs #1593: Aktivierung und Reload sind ENTKOPPELT.
    //
    // Aktivierung (SKIP_WAITING) passiert immer und sofort: ``activate`` in
    // sw.js loescht nur alte Caches und ruft ``clients.claim()`` — IndexedDB
    // (Offline-Queue, Krypto-Key) bleibt unberuehrt. Ein wartender Worker
    // beweist ausserdem, dass ``install``/``cache.addAll`` durchlief. Die
    // Aktivierung kann also nichts verlieren, und nur sie macht die
    // precachten Shells frisch (Refs #1575).
    //
    // Gegated wird der RELOAD: er verwirft ungespeicherte Eingaben (nur
    // core/events/create.html hat data-autosave) und trifft via
    // ``clients.claim()`` JEDEN offenen Tab, nicht nur diesen. Fluechtiger
    // UI-Zustand (Scroll-Position, aufgeklappte Panels, HTMX-nachgeladene
    // Fragmente) ist bewusst NICHT Teil des Gates — geschuetzt sind genau
    // Formulareingaben (``_dirty``) und der Queue-Replay (``_queuePending``).
    //
    // Damit bleibt der Schutzzweck von #1386/#659 erhalten; das dortige
    // *Aktivierungs*-Gate entfaellt bewusst — es liess Geraete auf der alten
    // Shell haengen, sobald niemand den Toast anklickte.
    var _registration = null;

    // Refs #2630: small capability state for the offline claim of the UI.
    //   pending     registration not settled yet
    //   installing  first installation still running (legal, not a failure)
    //   active      a worker is installed (or still controls the page after a
    //               failed update check)
    //   failed      registration failed and no worker exists
    //   unsupported the browser has no service worker API
    // Only "failed" and "unsupported" mean that offline navigation cannot work;
    // already stored encrypted bundles are never touched by this state.
    var _workerStatus = "pending";
    function _setWorkerStatus(status) {
        if (_workerStatus === status) return;
        _workerStatus = status;
        window.dispatchEvent(new CustomEvent("offline-worker-status", { detail: { status: status } }));
    }
    // Set once the registration function exists (needs the service worker API).
    var _retryRegistration = function () {
        return Promise.resolve();
    };
    window.offlineWorker = {
        status: function () {
            return _workerStatus;
        },
        // Re-register after a failure; resolves when the attempt settled and
        // never rejects. No-op unless the state is "failed".
        retry: function () {
            return _retryRegistration();
        },
        isUnavailable: function () {
            return _workerStatus === "failed" || _workerStatus === "unsupported";
        },
    };

    var _shellLanguageOverride = null;
    var _shellLanguagePending = false;
    var _shellLanguageSent = null;
    var _shellLanguageRequest = null;
    var _dirty = false;
    var _userRequestedReload = false;

    // Refs #1951: Fenster, in dem eine bereits angestossene Logout-Navigation
    // jede andere clientseitige Navigation verdraengt.
    //
    // Bewusst ein ZEITSTEMPEL und kein Boolean: die Marke wird nie
    // zurueckgesetzt (im Normalfall ersetzt die Navigation die Seite, es gibt
    // also kein "danach"). Ohne Deckel bliebe ein Dokument, dessen Logout
    // NICHT navigiert hat — etwa weil die Nav-Form waehrend des Wipe-Fensters
    // aus dem DOM verschwand und ``form.submit()`` ins Leere lief — fuer den
    // Rest seiner Lebensdauer beschaedigt: der Toast-Knopf "Neu laden" waere
    // tot und zeitstrom-live-watch.js wuerde bei einem spaeteren
    // Session-Ablauf nie mehr von der sensiblen Seite weg navigieren.
    // Ein Zeitstempel heilt das von selbst und ist gegenueber einem
    // ``setTimeout``-Reset robust, den Hintergrund-Tab-Throttling beliebig
    // weit verschleppen kann.
    var _LOGOUT_NAV_GRACE_MS = 10000;

    function _logoutNavInFlight() {
        var startedAt = window.__logoutInFlight;
        return typeof startedAt === "number" && Date.now() - startedAt < _LOGOUT_NAV_GRACE_MS;
    }

    // Refs #2660: once a logout is under way the old document stays alive until
    // the logout response arrives. An htmx request finishing in that window
    // (e.g. a response with ``hx-push-url``) must not be processed: it could
    // carry a redirect or a swap into a page that is being left. Same
    // capture-phase lock as the quick-exit path.
    //
    // The lock is bound to the freshness mark on purpose (self-healing instead
    // of a permanent lock): a logout that never navigated releases the page
    // again after ``_LOGOUT_NAV_GRACE_MS``, so the "reload" toast button and
    // the session-expiry navigation keep working. The price is that a very slow
    // logout (> 10 s, or a throttled background tab) outlives the lock. That is
    // why the lock is NOT what keeps ``htmx-history-cache`` empty: the history
    // cache is switched off for the rest of the document in
    // ``_wipeTabStorage`` and does not depend on this window.
    document.addEventListener(
        "htmx:beforeRequest",
        function (event) {
            if (_logoutNavInFlight()) event.preventDefault();
        },
        true
    );

    document.addEventListener(
        "htmx:beforeOnLoad",
        function (event) {
            if (_logoutNavInFlight()) event.preventDefault();
        },
        true
    );

    // Refs #2730: a takeover reload aborts whatever request is under way. The
    // server still completes a native form POST or an HTMX write, but the
    // browser drops the answer and with it a renewed session cookie (seen when
    // a passkey is removed). Both are tracked here; while one runs, the
    // takeover shows the update prompt instead of reloading.
    //
    // Navigation has no safe fixed deadline: upstream timeouts are configurable
    // and a response may still be arriving. Clear the mark only on completion.
    // Without Navigation API completion events, or when a submitted form
    // downloads a file or targets _blank, the mark can remain until pagehide.
    // This only keeps the update prompt visible; it does not block the page.
    // Leaving the document clears it, including before a bfcache restoration.
    var _navigationPending = false;
    var _runningWrites = new Set();

    function _navigationInFlight() {
        return _navigationPending;
    }

    function _navigationFinished() {
        _navigationPending = false;
    }

    window.addEventListener("pagehide", _navigationFinished);

    // A request whose afterRequest event never arrived (element left the DOM
    // before it finished) is recognised as done by its readyState.
    function _writeInFlight() {
        _runningWrites.forEach(function (xhr) {
            if (xhr.readyState === 4 || xhr.readyState === 0) _runningWrites.delete(xhr);
        });
        return _runningWrites.size > 0;
    }

    function _requestInFlight() {
        return _navigationInFlight() || _writeInFlight();
    }

    // Registered on window so it runs after the document and form handlers:
    // a submit that HTMX or the offline handlers took over is prevented by
    // then and starts no navigation.
    window.addEventListener("submit", function (event) {
        if (event.defaultPrevented) return;
        var form = event.target;
        if (form && String(form.getAttribute && form.getAttribute("method")).toLowerCase() === "dialog") return;
        _navigationPending = true;
    });

    // Links, location changes and form.submit() fire no submit event; the
    // Navigation API reports them where the browser has it.
    if (window.navigation && typeof window.navigation.addEventListener === "function") {
        window.navigation.addEventListener("navigate", function (event) {
            if (!event.destination || event.destination.sameDocument || event.downloadRequest) return;
            _navigationPending = true;
        });
        window.navigation.addEventListener("navigatesuccess", _navigationFinished);
        window.navigation.addEventListener("navigateerror", _navigationFinished);
    }

    document.addEventListener("htmx:beforeSend", function (event) {
        var detail = event.detail || {};
        var verb = detail.requestConfig && detail.requestConfig.verb;
        if (detail.xhr && verb && String(verb).toLowerCase() !== "get") _runningWrites.add(detail.xhr);
    });
    document.addEventListener("htmx:afterRequest", function (event) {
        var detail = event.detail || {};
        if (detail.xhr) _runningWrites.delete(detail.xhr);
    });

    // Ungespeicherte Eingaben erkennen. Capture-Phase, damit auch Felder in
    // HTMX-eingeswappten Fragmenten erfasst werden.
    document.addEventListener("input", _markDirty, true);
    document.addEventListener("change", _markDirty, true);

    function _markDirty() {
        _dirty = true;
    }

    if ("serviceWorker" in navigator) {
        // ``controllerchange`` feuert, sobald ein neuer SW die Seite
        // uebernimmt — der ``reloaded``-Guard verhindert eine Reload-Schleife,
        // falls der Browser das Event mehrfach ausloest.
        //
        // WICHTIG (``wasControlled``-Guard): Auch der ALLERERSTE SW-Install
        // feuert controllerchange — ``clients.claim()`` im activate-Handler
        // macht die bislang unkontrollierte Seite kontrolliert. Das ist KEIN
        // Update und darf nicht neu laden: Ein Reload in diesem Moment
        // bricht laufende Arbeit ab, konkret den fetch()-basierten
        // Login-POST von auth-bootstrap.js (net::ERR_ABORTED, Login
        // scheitert). Nur eine Seite, die schon vorher einen Controller
        // hatte, erlebt einen echten SW-Wechsel.
        // Refs #1951 (``controller``-Verlust-Guard): controllerchange feuert
        // AUCH, wenn die Registrierung verschwindet — dann ist ``controller``
        // danach ``null``. Genau das passiert bei jedem Logout: die Antwort
        // auf ``POST /logout/`` traegt ``Clear-Site-Data: "storage"`` (siehe
        // ``CustomLogoutView.dispatch``), und Chromium raeumt damit auch die
        // SW-Registrierung ab — waehrend die Weiterleitung nach ``/login/``
        // noch fliegt. Ein Reload in diesem Moment BRICHT diese Navigation AB
        // (net::ERR_ABORTED) und laedt stattdessen die alte, jetzt
        // unauthentifizierte URL neu; der Nutzer landet auf
        // ``/login/?next=<alte URL>`` statt auf ``/login/`` — als ``next``
        // sogar mit einer gerade fliegenden HTMX-Partial-URL.
        //
        // Ein verlorener Controller ist ohnehin nie ein Update: es gibt keine
        // frischen Caches, fuer die sich ein Reload lohnen wuerde. Wir setzen
        // ``wasControlled`` zurueck — die Seite ist jetzt unkontrolliert, und
        // eine spaetere Uebernahme ist damit wieder der (reload-freie)
        // Erst-Kontroll-Fall von oben.
        var reloaded = false;
        var wasControlled = !!navigator.serviceWorker.controller;
        navigator.serviceWorker.addEventListener("controllerchange", function () {
            _sendShellLanguage(navigator.serviceWorker.controller);
            if (!navigator.serviceWorker.controller) {
                wasControlled = false;
                return;
            }
            if (!wasControlled) {
                wasControlled = true;
                return;
            }
            _reloadIfSafe();
        });

        // Refs #2630: the registration can be retried (see "online" below).
        var _registerWorker = function () {
        return navigator.serviceWorker.register("/sw.js", { scope: "/" }).then(function (registration) {
            _registration = registration;
            _observeWorker(registration);

            // Refs #1593/#1575: Ein bereits WARTENDER Worker wird sonst nie
            // aktiviert — ``updatefound`` feuert nur in dem Tab, in dem der
            // Worker installiert wurde, und nur dieses eine Mal. Wer in dem
            // Moment nicht hinschaut (oder den Tab schliesst), haengt sonst
            // dauerhaft auf der alten Version fest.
            _activateWaiting(registration);

            // Refs #1948: Precache-Selbstheilung anstossen — einmal pro
            // Seitenladen (siehe _requestPrecacheHeal unten).
            _requestPrecacheHeal(registration);
            _sendShellLanguage(registration.active);

            // Update waehrend der Sitzung: installing → installed → waiting.
            registration.addEventListener("updatefound", function () {
                var newWorker = registration.installing;
                if (!newWorker) return;
                newWorker.addEventListener("statechange", function () {
                    if (newWorker.state === "installed" && navigator.serviceWorker.controller) {
                        _activateWaiting(registration);
                    }
                });
            });
        }, _onRegisterFailed).catch(function (error) {
            // eslint-disable-next-line no-console
            console.warn("[offline] Service worker setup failed", error);
        });
        };
        _registerWorker();

        // A failed registration is retried on demand (take-offline click) and
        // once the connection returns.
        // Refs #2630: while a retry runs, every caller gets that same attempt, so
        // a later take-offline click waits for (and is bounded by) the same
        // unresolved attempt instead of seeing an instantly settled "pending".
        var _retryInFlight = null;
        _retryRegistration = function () {
            if (_retryInFlight) return _retryInFlight;
            if (_workerStatus !== "failed") return Promise.resolve();
            _setWorkerStatus("pending");
            var attempt = _registerWorker();
            var release = function () {
                if (_retryInFlight === attempt) _retryInFlight = null;
            };
            attempt.then(release, release);
            _retryInFlight = attempt;
            return attempt;
        };
        window.addEventListener("online", function () {
            _retryRegistration();
        });

        navigator.serviceWorker.addEventListener("message", async function (event) {
            if (event.data?.type === "SHELL_LANGUAGE_STORED" && event.data.language === _shellLanguageSent && event.data.requestId === _shellLanguageRequest) {
                _shellLanguagePending = false;
            }
            if (event.data.type === "QUEUE_REQUEST") {
                // ACK/NACK an den Service Worker zurueckschicken (#662).
                // Ohne ACK wartet der SW max. QUEUE_ACK_TIMEOUT_MS und liefert
                // dann eine 503-Response, damit der User keinen falschen
                // Erfolgs-Banner sieht.
                var port = event.ports && event.ports[0];
                if (!window.offlineQueue) {
                    if (port) port.postMessage({ type: "QUEUE_NACK", reason: "OfflineQueueNotLoaded" });
                    return;
                }
                try {
                    await window.offlineQueue.enqueueRequest(
                        event.data.url,
                        event.data.method,
                        event.data.body,
                        event.data.headers
                    );
                    if (port) port.postMessage({ type: "QUEUE_ACK" });
                } catch (e) {
                    // eslint-disable-next-line no-console
                    console.warn("[offline-queue]", e.message);
                    if (port) port.postMessage({ type: "QUEUE_NACK", reason: e.name || "EnqueueFailed" });
                }
            }
            // Refs #1351 (M6): REPLAY_QUEUE-Empfang entfernt. Replay-
            // Koordination bei Reconnect laeuft seit M6 ueber
            // sync-orchestrator.js (exklusiver Web Lock
            // "anlaufstelle-offline-mutex" + BroadcastChannel
            // "anlaufstelle-offline"), nicht mehr ueber den Service Worker.
        });
    } else {
        _setWorkerStatus("unsupported");
    }

    function _observeWorker(registration) {
        if (registration.active) {
            _setWorkerStatus("active");
            return;
        }
        var installing = registration.installing || registration.waiting;
        _setWorkerStatus("installing");
        if (!installing || typeof installing.addEventListener !== "function") return;
        installing.addEventListener("statechange", function () {
            if (installing.state === "activated") {
                _setWorkerStatus("active");
            } else if (installing.state === "redundant" && !registration.active && !navigator.serviceWorker.controller) {
                _setWorkerStatus("failed");
            }
        });
    }

    // Registration rejected. A worker that already controls this page (or an
    // existing registration) still serves offline, so a failed update check is
    // not a capability loss; a running first installation is not a failure.
    function _onRegisterFailed(error) {
        // eslint-disable-next-line no-console
        console.warn("[offline] Service worker registration failed", error);
        if (navigator.serviceWorker.controller) {
            _setWorkerStatus("active");
            return undefined;
        }
        var lookup =
            typeof navigator.serviceWorker.getRegistration === "function"
                ? navigator.serviceWorker.getRegistration("/")
                : Promise.resolve(null);
        return Promise.resolve(lookup).then(
            function (existing) {
                if (existing && existing.active) _setWorkerStatus("active");
                else if (existing && (existing.installing || existing.waiting)) _setWorkerStatus("installing");
                else _setWorkerStatus("failed");
            },
            function () {
                _setWorkerStatus("failed");
            }
        );
    }

    function _sendShellLanguage(worker) {
        // Public shells must not override the account; logout is explicit.
        if (_shellLanguageOverride === null && !document.body.dataset.userId) return;
        var language = _shellLanguageOverride || document.documentElement.lang;
        if (language !== "de" && language !== "en") return;
        _shellLanguagePending = true;
        _shellLanguageSent = language;
        _shellLanguageRequest = crypto.randomUUID();
        if (!worker) return;
        try {
            worker.postMessage({ type: "SET_SHELL_LANGUAGE", language: language, requestId: _shellLanguageRequest });
        } catch (error) {
            console.warn("[offline] Shell language message failed", error);
        }
    }

    window.addEventListener("online", function () {
        if (_shellLanguagePending) _sendShellLanguage(navigator.serviceWorker?.controller || _registration?.active);
    });

    /**
     * Refs #1948: Precache-Selbstheilung anstossen — CHECK_PRECACHE an den
     * AKTIVEN Worker (sw.js prueft darauf jeden APP_SHELL-Eintrag per
     * URL-genauem cache.match und laedt NUR Fehlendes nach). Vom Dokument aus
     * angestossen, weil install/activate auf einem Bestandsgeraet nie wieder
     * laufen, waehrend der Browser die Cache Storage unter Speicherdruck
     * trotzdem (teil-)leeren darf — bisher verlor das Geraet dann still seine
     * Offline-Faehigkeit bis zum naechsten CACHE_NAME-Bump.
     *
     * Beim Erst-Install ist ``registration.active`` noch null — bewusst kein
     * Send: install hat den Precache gerade selbst befuellt. Best-effort;
     * der naechste Seitenaufruf stoesst erneut an.
     */
    function _requestPrecacheHeal(registration) {
        var worker = registration && registration.active;
        if (!worker || typeof worker.postMessage !== "function") return;
        try {
            worker.postMessage({ type: "CHECK_PRECACHE" });
        } catch (_e) {
            // still — best-effort (s.o.).
        }
    }

    /**
     * Zeigt einen diskreten Hinweis-Toast "Neue Version verfügbar" unten
     * rechts im Viewport.
     *
     * Refs #1593: Der Toast ist der FALLBACK-Pfad. Der Regelfall ist die
     * stille Auto-Aktivierung samt Reload; hierher kommt nur, wessen Seite
     * nicht ungefragt neu geladen werden darf (ungespeicherte Eingaben oder
     * laufende Offline-Synchronisation). Der neue Worker ist dann bereits
     * aktiv — der Toast bietet nur noch das Nachziehen dieser einen Seite an.
     *
     * Kein Alert(), keine Modal-Overlay-Library — nur DOM-Manipulation,
     * kompatibel mit unserer CSP (kein Inline-Script, keine unsafe-*
     * Directives außer den bestehenden für Alpine).
     */
    // Refs #1412 (M17): Toast-Strings kommen als data-i18n-*-Attribute vom
    // <body> (base.html, {% trans %}) — kein hartkodiertes deutsches JS-Literal
    // mehr. Leerer Fallback (etabliertes Muster, vgl. client-row-offline.js),
    // falls das Attribut mal fehlt.
    function _i18n(key) {
        return (document.body && document.body.dataset[key]) || "";
    }

    /**
     * Fordert einen wartenden Worker zur Uebernahme auf (Refs #1593).
     * Bewusst ohne Bedingung: siehe Kommentarblock oben — die Aktivierung
     * ist immer verlustfrei, sie macht nur die Caches frisch.
     */
    function _activateWaiting(registration) {
        if (registration && registration.waiting && navigator.serviceWorker.controller) {
            registration.waiting.postMessage({ type: "SKIP_WAITING" });
        }
    }

    /**
     * Ist die Offline-Queue noch ungedrained? Dann nicht ungefragt neu laden —
     * ein Reload mitten im Replay bricht ihn ab. Auf Seiten ohne
     * offline-queue.js (login.html) gibt es keine Queue.
     *
     * Fehlerpfad: ``getQueueCount`` faengt IndexedDB-Fehler bereits selbst
     * ab und liefert dann 0 — in dem Fall wird also neu geladen. Vertretbar,
     * weil der Replay idempotent ist (Idempotenz-Keys) und ein Reload ihn nur
     * unterbricht, nicht verwirft. Der ``catch`` unten greift nur bei
     * unerwarteten Rejections ausserhalb dieses Kontrakts.
     */
    function _queuePending() {
        if (!window.offlineQueue || !window.offlineQueue.getQueueCount) {
            return Promise.resolve(false);
        }
        return window.offlineQueue
            .getQueueCount()
            .then(function (count) {
                return count > 0;
            })
            .catch(function () {
                return true;
            });
    }

    function _doReload() {
        if (reloaded) return;
        // Refs #2360: der Aufrufer prueft die Logout-Marke ggf. VOR einem
        // asynchronen Zwischenschritt (_queuePending()) — startet ein
        // Schnell-Verlassen erst waehrend dieses Wartens, bekommt der Reload
        // die Marke sonst nie zu sehen. Deshalb hier, unmittelbar vor dem
        // tatsaechlichen Reload, ein letztes Mal pruefen; das deckt zugleich
        // den direkten Aufruf aus dem ``_userRequestedReload``-Pfad ab, ohne
        // den bestehenden Guard in ``_reloadIfSafe`` zu duplizieren.
        if (_logoutNavInFlight()) return;
        // Ask before the reload counts as done, so the button works again after a "no" (Refs #3355).
        if (window.unsavedInput && !window.unsavedInput.confirmLeaving()) return;
        reloaded = true;
        window.location.reload();
    }

    /**
     * Der neue SW kontrolliert die Seite bereits (Caches sind frisch). Jetzt
     * nur noch entscheiden, ob wir die Seite dafuer wegreissen duerfen.
     *
     * Vorrangordnung (Refs #1951): Eine laufende Logout-Navigation schlaegt
     * ALLES — auch einen ausdruecklichen Klick auf "Neu laden". Sie ist
     * zeitlich gedeckelt (``_LOGOUT_NAV_GRACE_MS``), danach gilt wieder: ein
     * ausdruecklicher Klick auf "Neu laden" schlaegt jeden weiteren Guard.
     */
    function _reloadIfSafe() {
        if (reloaded) return;
        // Refs #1951: Die Weiterleitung nach ``/login/`` darf nicht
        // abgebrochen werden — die Seite ist ohnehin gleich weg.
        if (_logoutNavInFlight()) return;
        if (_userRequestedReload) {
            _doReload();
            return;
        }
        if (_dirty || _requestInFlight() || (window.unsavedInput && window.unsavedInput.exists())) {
            _showUpdatePrompt(_registration);
            return;
        }
        _queuePending().then(function (pending) {
            // Refs #2730: a request may have started while the queue was counted.
            if (pending || _requestInFlight()) {
                _showUpdatePrompt(_registration);
            } else {
                _doReload();
            }
        });
    }

    function _showUpdatePrompt(registration) {
        // Doppel-Trigger verhindern (updatefound kann bei manchen Browsern
        // mehrfach feuern)
        if (document.getElementById("sw-update-toast")) return;

        var toast = document.createElement("div");
        toast.id = "sw-update-toast";
        toast.setAttribute("role", "status");
        toast.setAttribute("aria-live", "polite");
        toast.className =
            "fixed bottom-4 right-4 z-50 max-w-sm bg-indigo-600 text-white " +
            "rounded-lg shadow-lg p-4 flex items-center gap-3";
        // Refs #1386: Tailwinds Content-Scan umfasst src/static/js/ nicht
        // (tailwind.config.js: nur templates/**.html + core/**.py) — Klassen,
        // die NUR hier im JS vorkommen (bottom-4, bg-indigo-600), fehlen im
        // kompilierten styles.css. Ohne Fallback rendert der Toast unterhalb
        // des Viewports (fixed ohne bottom = statische Position am
        // Dokumentende) und ohne Hintergrund. Die positions-/
        // sichtbarkeitskritischen Properties daher zusaetzlich inline
        // (CSSOM-Manipulation, von der CSP nicht betroffen); die Klassen
        // bleiben fuehrend, falls der Scan spaeter JS einschliesst.
        toast.style.position = "fixed";
        toast.style.bottom = "1rem";
        toast.style.right = "1rem";
        toast.style.zIndex = "50";
        toast.style.backgroundColor = "#4f46e5"; // indigo-600

        var text = document.createElement("span");
        text.className = "text-sm flex-grow";
        text.textContent = _i18n("i18nSwUpdate");
        toast.appendChild(text);

        var reloadBtn = document.createElement("button");
        reloadBtn.type = "button";
        reloadBtn.className =
            "text-sm font-semibold bg-white text-indigo-700 px-3 py-1 " +
            "rounded hover:bg-indigo-50";
        reloadBtn.textContent = _i18n("i18nSwReload");
        reloadBtn.addEventListener("click", function () {
            // Ausdrueckliche Bestaetigung — schlaegt Dirty-/Queue-Guard.
            _userRequestedReload = true;
            if (registration && registration.waiting) {
                // Noch nicht uebernommen: erst aktivieren, der Reload folgt
                // im controllerchange-Handler (dann serviert der NEUE Worker).
                registration.waiting.postMessage({ type: "SKIP_WAITING" });
                return;
            }
            // Refs #1593: Der Worker ist bereits aktiv (Auto-Aktivierung), die
            // Seite wurde nur wegen Eingaben/Queue nicht neu geladen —
            // ``registration.waiting`` ist null und controllerchange kommt
            // nicht mehr. Ohne diesen Zweig waere der Button wirkungslos.
            _doReload();
        });
        toast.appendChild(reloadBtn);

        var dismissBtn = document.createElement("button");
        dismissBtn.type = "button";
        dismissBtn.setAttribute("aria-label", _i18n("i18nSwDismiss"));
        dismissBtn.className = "text-white/70 hover:text-white text-lg leading-none";
        dismissBtn.textContent = "×";
        dismissBtn.addEventListener("click", function () {
            toast.remove();
        });
        toast.appendChild(dismissBtn);

        document.body.appendChild(toast);
    }

    // Refs #1476 (R2): harter Deckel, damit der Logout NIE am Wipe haengen
    // bleibt (blockierte IndexedDB, klemmender Purge o.ae.).
    var _LOGOUT_WIPE_TIMEOUT_MS = 3000;

    var _HTMX_PATH_KEY = "htmx-current-path-for-history";
    var _HTMX_PATH_EVENTS = ["htmx:pushedIntoHistory", "htmx:replacedInHistory", "htmx:historyRestore"];

    function _dropHtmxPathKey() {
        try {
            window.sessionStorage.removeItem(_HTMX_PATH_KEY);
        } catch (_e) {
            // best-effort — blocked storage has nothing to remove.
        }
    }

    // Refs #2660: htmx page snapshots (``htmx-history-cache``) and filter keys
    // (``filters:<path>``) live in the tab's sessionStorage and survive the
    // logout navigation unless the browser honours ``Clear-Site-Data``. Same
    // JS fallback as the IndexedDB wipe below. Never throws, so it can never
    // hold back the logout POST.
    //
    // Emptying the storage once is not enough, because the old document stays
    // alive until the logout response replaces it and writes could follow:
    //  * htmx saves a snapshot from its own ``popstate`` handler (Back button),
    //    without any request, so the request/response lock above does not see
    //    it. ``historyCacheSize = 0`` makes htmx's snapshot writer a no-op that
    //    removes the key instead (vendored htmx 2.0.11: the save function
    //    returns right after ``removeItem`` when the size is <= 0).
    //  * filter-persistence.js writes ``filters:<path>`` on every change; it
    //    stops once ``window.__tabStorageWiped`` is set.
    //  * htmx also remembers the current path, query string included, under
    //    ``htmx-current-path-for-history``. That write sits in a private
    //    function of the vendored file (``_t``: called on a push, a replace and
    //    when Back restores a page from the server) and cannot be switched off.
    //    The events htmx fires right after each of these writes
    //    (``htmx:pushedIntoHistory``, ``htmx:replacedInHistory``,
    //    ``htmx:historyRestore``) remove the key again, so it is only there
    //    between the write and the event in the same task. The reader (the
    //    snapshot writer) falls back to the location when the key is missing and
    //    is a no-op anyway at size 0. Every write is followed by its event in
    //    the same synchronous call; when an earlier step of htmx throws, the
    //    write does not happen either.
    // The switches hold for the rest of this document and do NOT expire with
    // the 10 s window of the request lock: they cost nothing if the logout
    // fails (Back then reloads the page from the server instead of restoring
    // a snapshot, and filters are no longer remembered in this tab).
    function _wipeTabStorage() {
        window.__tabStorageWiped = true;
        // Same function object each time: repeated wipes add no second listener.
        _HTMX_PATH_EVENTS.forEach(function (name) {
            document.addEventListener(name, _dropHtmxPathKey);
        });
        try {
            if (window.htmx && window.htmx.config) window.htmx.config.historyCacheSize = 0;
        } catch (_e) {
            // best-effort — the clear below and the logout must still run.
        }
        try {
            window.sessionStorage.clear();
        } catch (_e) {
            // best-effort — blocked storage must not block the logout.
        }
        // Refs #2783: a running stopwatch measurement (key of stopwatch.js) ends with
        // the session. Its own try: a blocked sessionStorage must not skip it.
        try {
            window.localStorage.removeItem("anlaufstelle.stopwatch");
        } catch (_e) {
            // best-effort — blocked storage must not block the logout.
        }
    }

    function _wipeOfflineState() {
        // Retain logout's reset for a retry even while the old page is open.
        _shellLanguageOverride = "de";
        _sendShellLanguage(navigator.serviceWorker?.controller || _registration?.active);
        // Refs #1065: gemeinsamer Wipe-Pfad lebt in crypto.js — Logout
        // (hier) und Idle-Timeout (crypto.js) räumen identisch ab:
        // CryptoKey + Aktivitäts-Stempel + alle Dexie-Tabellen.
        //
        // Refs #1476: Gibt IMMER ein Promise zurueck, das erfuellt, wenn der
        // (asynchrone) Purge durch ist — der Logout-Handler serialisiert den
        // nativen POST dahinter. ``Promise.resolve`` umschliesst sowohl das
        // echte async-Ergebnis als auch den No-Store-Fall.
        try {
            if (window.crypto_session) {
                return Promise.resolve(window.crypto_session.wipeOfflineState());
            }
            if (window.offlineStore) {
                return Promise.resolve(window.offlineStore.purgeAll());
            }
        } catch (_e) {
            // synchroner Wurf (z.B. TypeError) — trotzdem sauber aufloesen,
            // damit der Logout unten in jedem Fall abgeschickt wird.
        }
        return Promise.resolve();
    }

    // Hook every logout-form submit. Both desktop and mobile nav use a
    // POST form to {% url 'logout' %} — we match by action attribute.
    //
    // Refs #1476 (R2): Der Wipe war fire-and-forget — der native Logout-POST
    // rannte gegen den asynchronen IndexedDB-Purge, und auf Browsern ohne
    // Clear-Site-Data-Support ueberlebten Schluessel + PII sichtbar auf der
    // oeffentlichen /offline/-Seite. Wir halten den POST jetzt an
    // (preventDefault), lassen den Wipe fertig laufen (mit hartem
    // Timeout-Fallback, damit der Logout nie haengt) und loesen ihn erst
    // DANACH programmatisch aus. ``form.submit()`` feuert das submit-Event
    // NICHT erneut — genau richtig hier; der Re-Entrancy-Guard schuetzt nur
    // gegen einen zweiten Nutzer-Klick, waehrend der Wipe noch laeuft.
    document.addEventListener("submit", function (event) {
        var form = event.target;
        if (!form || form.tagName !== "FORM") return;
        var action = form.getAttribute("action") || "";
        if (action.indexOf("/logout/") === -1 && !action.endsWith("/logout/")) return;

        // Re-Entrancy guard per form: a second click must not slip past the
        // running wipe and submit natively. Refs #2660: only while the logout is
        // fresh (same period as the request lock). Once the period has expired
        // without a navigation the first attempt failed, and another click
        // starts the logout again instead of being swallowed for the rest of
        // the document.
        if (form._logoutWipeInFlight && _logoutNavInFlight()) {
            event.preventDefault();
            return;
        }
        form._logoutWipeInFlight = true;
        // Refs #1951: Ab HIER laeuft der Logout — nicht erst ab
        // ``form.submit()``. Dazwischen liegt der Wipe (bis zu
        // ``_LOGOUT_WIPE_TIMEOUT_MS``), in dem der native POST bereits
        // unterbunden ist, aber noch nichts navigiert. Ein ``_doReload()`` in
        // genau diesem Fenster wuerde den Logout NICHT nur verzoegern, sondern
        // ganz verwerfen: der POST kaeme nie, der Nutzer bliebe angemeldet —
        // waehrend der Wipe seine Offline-Daten schon geloescht hat. Deshalb
        // deckt die Marke die ganze Spanne ab (Klick bis Navigation).
        //
        // Vertrag ist ein ZEITSTEMPEL in Millisekunden, kein Boolean, und die
        // Leser deuten ihn nur ``_LOGOUT_NAV_GRACE_MS`` lang als "laeuft".
        // Zurueckgenommen wird die Marke nie — im Normalfall ersetzt die
        // Navigation die Seite. Der Deckel ist die Selbstheilung fuer den
        // Fall, dass es NICHT dazu kommt (z.B. ``form.submit()`` laeuft ins
        // Leere, weil die Nav-Form im Wipe-Fenster aus dem DOM verschwand):
        // ohne ihn blieben der Toast-Knopf "Neu laden" und das Weg-Navigieren
        // in zeitstrom-live-watch.js fuer die Restlebensdauer des Dokuments
        // tot. Die Marke liegt auf ``window``, weil sie ausserhalb dieses
        // Moduls gelesen wird (``leaveSensitivePage``).
        window.__logoutInFlight = Date.now();

        event.preventDefault();

        var timeout = new Promise(function (resolve) {
            setTimeout(resolve, _LOGOUT_WIPE_TIMEOUT_MS);
        });

        // Fehlerpfad: Wirft der Wipe, wird trotzdem ausgeloggt (``catch`` ->
        // resolved). Haengt er, gewinnt der Timeout via ``Promise.race``.
        Promise.race([
            _wipeOfflineState().catch(function () {
                // ignore — Rest-Chiffrat ist ohne Schluessel unlesbar (F-01)
            }),
            timeout,
        ]).then(function () {
            // Refs #1951: Marke auffrischen — der Deckel soll ab der
            // NAVIGATION laufen, nicht ab dem Klick. Sonst frisst ein langer
            // Wipe (bis 3 s) ein Drittel des Fensters auf.
            window.__logoutInFlight = Date.now();
            _wipeTabStorage();
            form.submit();
        });
    });

    // Bootstrap: on every page load, drop expired records (TTL handling).
    // Salt + key derivation happens in login.html / password_change.html —
    // those templates trigger crypto_session.deriveSessionKey before
    // redirecting away from the login page.
    //
    // Refs #1966: Das Gate hing frueher zusaetzlich an
    // ``document.body.dataset.userId``. Die precachten Offline-Shells tragen
    // dieses Attribut nicht mehr (es fror die Nutzer-pk im
    // Service-Worker-Cache ein) — ein PWA-Kaltstart direkt in eine Shell
    // haette den Purge damit still uebersprungen und abgelaufene, aber
    // verschluesselte Bestaende ueber ihre Aufbewahrungsfrist hinaus liegen
    // lassen. Das eigentliche Auth-Signal ist ohnehin der Session-Key unten
    // (``hasKey``, Refs #1352); die Markup-Ableitung war nur ein Vorfilter.
    if (window.offlineStore) {
        (async function () {
            try {
                var cs = window.crypto_session;
                await cs?.awaitReady?.();
                // Refs #1352: ohne Schluessel keine Loeschentscheidung — nach
                // Idle-Lock (#1324) oder vor dem ersten Re-Login waere jeder
                // Decrypt-Fehler nur transient (NoSessionKeyError); der
                // Boot-Purge wuerde also nichts sinnvoll aufraeumen. Skip
                // statt Purge ohne Key.
                var hasKey = cs && cs.hasSessionKey ? cs.hasSessionKey() : false;
                if (hasKey) {
                    await window.offlineStore.purgeExpired();
                }
            } catch (_e) {
                // ignore — better to leave stale records than crash
            }
        })();
    }
})();
