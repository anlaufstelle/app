/*
 * Login, password-change and demo-start bootstrap for encrypted offline mode.
 *
 * - On the login page: intercept the submit, fetch /login/, then
 *   POST /auth/offline-key-salt/ and call crypto_session.deriveSessionKey()
 *   with the user's password before navigating away. Falls back to a native
 *   form submit if WebCrypto is unavailable.
 * - After demo start: retry server-rendered password data until the browser
 *   confirms a usable key, preserving its lifetime and using the page CSRF token.
 * - On the password-change page: same flow with the new password, after
 *   purging any stale ciphertext.
 *
 * Lives in its own file (not inline) because the project's CSP forbids
 * inline scripts. Refs #573, #576.
 */
(function () {
    "use strict";

    var authenticatedSession = Boolean(document.body.dataset.userId);
    var demoData = document.querySelector("[data-demo-offline-password]");

    function showDemoBootstrapError() {
        var error = document.querySelector("[data-demo-offline-error]");
        if (error) error.hidden = false;
        var pending = document.querySelector("[data-demo-offline-pending]");
        if (pending) pending.hidden = true;
    }

    if (!window.crypto_session || !window.crypto_session.isSupported()) {
        if (authenticatedSession && document.querySelector("[data-demo-offline-error]")) showDemoBootstrapError();
        return;
    }

    function csrfFromMeta() {
        // Refs #602: CSRF_COOKIE_HTTPONLY schließt JS aus dem Cookie aus, der
        // Token kommt aus dem <meta name="csrf-token">-Tag im Login-Template.
        if (typeof window.getCsrfToken === "function") {
            return window.getCsrfToken() || null;
        }
        var meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") || null : null;
    }

    async function fetchFreshCsrfToken(location) {
        // Refs #602/#613: CSRF_COOKIE_HTTPONLY blocks JS from reading the rotated
        // post-login cookie, und das Meta-Tag auf der Login-Page haelt nur
        // den Pre-Login-Token. Das Redirect-Ziel hat den frischen Token,
        // ist aber rollenabhaengig (super_admin sieht z.B. ``/`` nicht).
        // Refs #867: faellt auf ``/login/`` zurueck — diese Seite ist fuer
        // jede authentifizierte Rolle erreichbar (200 OK) und enthaelt das
        // ``<meta name="csrf-token">`` mit dem aktuellen (post-login) Token.
        async function tryFetch(url) {
            try {
                var resp = await fetch(url, { method: "GET", credentials: "same-origin" });
                if (!resp.ok) return null;
                var html = await resp.text();
                var match = html.match(
                    /<meta[^>]+name=["']csrf-token["'][^>]+content=["']([^"']+)["']/i
                );
                return match ? match[1] : null;
            } catch (e) {
                return null;
            }
        }
        var token = await tryFetch(location);
        if (token) return token;
        // Fallback: /login/ ist immer erreichbar (auch fuer super_admin
        // ohne Facility-Kontext) und liefert nach Login den rotierten Token.
        return await tryFetch("/login/");
    }

    /*
     * Refs #3330: the sign-in page runs no sync of its own (no sync-orchestrator.js).
     * Tabs that stayed open read the accounts of the facility copy fetched here,
     * through the message a finished sync sends on the same channel.
     */
    function announceFacility(result) {
        if (typeof BroadcastChannel === "undefined") return;
        try {
            var channel = new BroadcastChannel("anlaufstelle-offline");
            channel.postMessage({ type: "sync-finished", facilityRevalidation: result });
            channel.close();
        } catch (_e) {
            // Best effort: the next sync of an open tab reads it as well.
        }
    }

    async function fetchSaltAndDeriveKey(password, location, demoBootstrap, derivation) {
        var attempt = derivation || window.crypto_session.beginKeyDerivation();
        var token = demoBootstrap
            ? csrfFromMeta() || ""
            : (await fetchFreshCsrfToken(location)) || csrfFromMeta() || "";
        var headers = { "X-CSRFToken": token };
        if (demoBootstrap) headers["X-Demo-Offline-Bootstrap"] = "1";
        var saltUrl = "/auth/offline-key-salt/";
        if (!demoBootstrap && document.getElementById("login-form")) {
            // The login redirect is unreadable (opaqueredirect); pass the requested
            // target on so the server can resolve it (Refs #2561).
            // The value stays percent-encoded exactly as the login URL carries it.
            var search = (window.location && window.location.search) || "";
            var requestedNext = /[?&]next=([^&#]*)/.exec(search);
            if (requestedNext) saltUrl += "?next=" + requestedNext[1];
        }
        var saltResp = await fetch(saltUrl, {
            method: "POST",
            credentials: "same-origin",
            headers: headers,
        });
        if (!saltResp.ok) return null;
        var json = await saltResp.json();
        if (demoBootstrap && (!Number.isFinite(json.offline_key_max_age) || json.offline_key_max_age <= 0)) {
            throw new Error("Invalid offline key lifetime");
        }
        // Refs #2528: login HTML predates authentication and has no facility.
        // The authenticated salt response supplies the policy before derivation.
        document.body.dataset.offlineKeyMaxAge = String(json.offline_key_max_age);
        // Refs #3361: the marks tell entries of another account on this device
        // from own entries whose key has ended.
        var marks = { account: json.account, keyState: json.key_state };
        await window.crypto_session.deriveSessionKey(password, json.salt, attempt, marks);
        // Refs #1520/#1499: das personenlose Facility-Meta-Bundle EAGER beim
        // Login-Bootstrap vorwaermen — direkt nach der Schluesselableitung
        // (verschluesseltes At-Rest-Schreiben braucht den Session-Key). So hat
        // die Offline-Create-Shell den Katalog + Feld-Metadaten schon KALT-
        // offline, bevor je eine Person "mitgenommen" wurde.
        // FIRE-AND-FORGET und NICHT-blockierend: ein Fehler (offline beim
        // Login, Ratelimit) darf den Login-Redirect NIE aufhalten;
        // `revalidateCachedFacility` holt ohne gespeicherten ETag voll (200)
        // und der naechste online-Sync revalidiert ohnehin erneut.
        if (window.offlineStore && window.offlineStore.revalidateCachedFacility) {
            window.offlineStore.revalidateCachedFacility().then(announceFacility).catch(function () {});
        }
        // Refs #867: Server-seitig bestimmter Post-Login-Redirect (z.B.
        // ``/system/`` fuer super_admin). Wird zurueckgegeben, weil der
        // POST /login/-Response mit ``redirect: "manual"`` als
        // opaqueredirect kommt und der Location-Header nicht auslesbar ist.
        return json.home_url || null;
    }

    /*
     * Refs #1415: Zaehlt ungesyncte Offline-Arbeit fuer den Pre-Submit-Guard
     * unten. Kombiniert die zwei vorhandenen Zaehler statt eine eigene
     * Dexie-Abfrage zu duplizieren: ``countUnsyncedEvents`` (Events mit
     * localStatus modified/new/conflict/dead) + das Total aus
     * ``countQueueByStatus`` (generische Replay-Queue) — exakt die Summe,
     * die ``offlineStore.hasUnsyncedData()`` intern als bool prueft
     * (offline-store.js:808-811), hier aber als Zahl fuer die Warnmeldung.
     */
    function unsyncedEntryCount() {
        if (!window.offlineStore) return Promise.resolve(0);
        var events =
            typeof window.offlineStore.countUnsyncedEvents === "function"
                ? window.offlineStore.countUnsyncedEvents()
                : Promise.resolve(0);
        var queue =
            typeof window.offlineStore.countQueueByStatus === "function"
                ? window.offlineStore.countQueueByStatus()
                : Promise.resolve({ total: 0 });
        return Promise.all([events, queue]).then(function (results) {
            return (results[0] || 0) + ((results[1] && results[1].total) || 0);
        });
    }

    /*
     * Refs #1415: Pre-Submit-Guard fuer den Passwortwechsel. Ein
     * Passwortwechsel rotiert das Offline-Salt und macht bestehende
     * Offline-Chiffrate kryptografisch unlesbar (docs/user-guide.md §8) —
     * das ist bereits mit dem POST besiegelt, ein `confirm` DANACH koennte
     * nichts mehr retten. Der Guard warnt daher ausschliesslich pre-submit.
     *
     * FAIL-OPEN (Pflicht): schlaegt der Zaehl-Check fehl, fehlt
     * window.offlineStore oder ist der Offline-Modus nicht initialisiert,
     * geht der Passwortwechsel ungehindert durch — Passwortwechsel ist
     * sicherheitskritisch und darf nie blockiert werden. `confirm`
     * erscheint nur, wenn der Zaehler nachweislich > 0 ist.
     *
     * Async/sync-Bruch (`confirm()` ist synchron, der Zaehl-Check async):
     * `preventDefault` + `stopImmediatePropagation` auf dem ersten Submit,
     * dann nach dem (asynchronen) Check ein programmatischer
     * `form.requestSubmit()`. Ein `bypass`-Flag laesst den zweiten,
     * programmatischen Submit zum Fetch-Handler von `attach()` durch.
     * Browser ohne `requestSubmit()` senden das Formular nativ.
     */
    function attachUnsyncedGuard(form) {
        var bypass = false;
        form.addEventListener("submit", function (event) {
            if (bypass) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            unsyncedEntryCount()
                .catch(function () {
                    // Fail open if counting pending work failed.
                    return 0;
                })
                .then(function (count) {
                    if (count > 0) {
                        var template = form.getAttribute("data-unsynced-confirm-text") || "";
                        var msg = template.replace("{count}", String(count));
                        if (msg && !window.confirm(msg)) return; // Abbruch: erst synchronisieren
                    }
                    if (!form.requestSubmit) {
                        form.submit();
                        return;
                    }
                    bypass = true;
                    try {
                        form.requestSubmit();
                    } finally {
                        bypass = false;
                    }
                });
        });
    }

    function attach(formId, passwordField, before) {
        var form = document.getElementById(formId);
        if (!form) return;
        var errors = document.querySelector("[data-auth-errors]");
        // A further submit while this one runs could send a spent CSRF token.
        var busy = false;
        if (!before) {
            // Re-read the revocation marker while the user interacts, so the
            // snapshot taken at submit includes wipes since the page loaded.
            ["focusin", "pointerdown", "keydown"].forEach(function (type) {
                form.addEventListener(type, function () {
                    window.crypto_session.refreshRevocation();
                });
            });
        }
        form.addEventListener("submit", function (event) {
            event.preventDefault();
            if (busy) return;
            busy = true;
            // The derivation begins only once the page knows the current
            // revocation marker. Bounded: when storage hangs, the sign-in still
            // goes out and ends without an offline key (never a second POST).
            var refresh = before ? null : window.crypto_session.prepareKeyDerivation();
            if (!refresh) return submitByFetch();
            var timeout = new Promise(function (resolve) {
                setTimeout(resolve, 3000);
            });
            return Promise.race([refresh, timeout]).then(submitByFetch);
        });

        function showRetryMessage(message) {
            form.querySelectorAll('input[autocomplete$="-password"]').forEach(function (input) {
                input.value = "";
            });
            var alert = document.createElement("p");
            alert.className = "mb-4 p-3 bg-red-100 text-red-800 rounded-md text-sm";
            alert.setAttribute("role", "alert");
            alert.tabIndex = -1;
            alert.textContent = message;
            errors.replaceChildren(alert);
            alert.focus();
            busy = false;
        }

        function showFormErrors(html) {
            var page = new DOMParser().parseFromString(html, "text/html");
            var nextForm = page.getElementById(formId);
            var nextErrors = page.querySelector("[data-auth-errors]");
            var token = nextForm && nextForm.querySelector('input[name="csrfmiddlewaretoken"]');
            if (!token || !token.value || !nextErrors ||
                nextForm.querySelector("script") || nextErrors.querySelector("script")) {
                showRetryMessage(errors.dataset.retryMessage);
                return;
            }
            var meta = document.querySelector('meta[name="csrf-token"]');
            if (meta) meta.content = token.value;
            // The same-origin templates supply only the form and its errors.
            // Keep the original form node and its submit listeners.
            errors.replaceChildren(...nextErrors.childNodes);
            form.replaceChildren(...nextForm.childNodes);
            var invalid = form.querySelector('[aria-invalid="true"]');
            var alert = errors.querySelector('[role="alert"]');
            if (invalid) invalid.focus();
            else if (alert) {
                alert.tabIndex = -1;
                alert.focus();
            }
            busy = false;
        }

        function submitByFetch() {
            var formData = new FormData(form);
            var password = formData.get(passwordField);
            // Password change clears its old key before starting the new
            // derivation; login captures before its first request (#2528).
            var derivation = before ? null : window.crypto_session.beginKeyDerivation();
            // Set once the server accepted the form. From then on
            // the CSRF token in this form is rotated (login) or the form is
            // spent (password change): a native re-submit can only fail.
            var accepted = false;
            return fetch(form.action || window.location.pathname, {
                method: "POST",
                body: formData,
                headers: before ? { "X-Scripted-Submit": "1" } : {},
                redirect: "manual",
                credentials: "same-origin",
                mode: "same-origin",
            })
                .then(function (resp) {
                    var redirected =
                        resp.status === 302 ||
                        resp.status === 303 ||
                        resp.type === "opaqueredirect" ||
                        resp.status === 0;
                    // Refs #3356: where a redirect leads is unreadable. A password
                    // change is also redirected when the session has ended or the
                    // second factor is missing, so only its own answer (204) means
                    // that the old key is spent.
                    var done = before ? resp.status === 204 : redirected;
                    if (!done) {
                        // Nothing was changed: keep the offline data, and let the
                        // server decide again when the page is opened.
                        if (redirected) return window.location.pathname;
                        if (resp.status === 200) return resp.text().then(showFormErrors);
                        showRetryMessage(resp.status === 429 ? errors.dataset.rateLimitMessage : errors.dataset.retryMessage);
                        return;
                    }
                    accepted = true;
                    // Refs #867: Location-Header ist bei
                    // ``redirect: "manual"`` nicht auslesbar (opaqueredirect).
                    // Server-seitige Bestimmung kommt zurueck via salt-Endpoint
                    // unten; "/" ist der Fallback fuer alle Nicht-super_admin-User
                    // (entspricht LOGIN_REDIRECT_URL).
                    var fallbackLocation = "/";
                    var beforePromise = before ? before() : Promise.resolve();
                    return beforePromise
                        .then(function () {
                            return fetchSaltAndDeriveKey(password, fallbackLocation, false, derivation);
                        })
                        .then(function (homeUrl) {
                            return homeUrl || fallbackLocation;
                        });
                })
                .then(function (location) {
                    if (location) window.location.href = location;
                })
                .catch(function (error) {
                    if (accepted) {
                        // Signed in but no offline key: never re-post the spent
                        // form, leave the stale page. The app reports the
                        // missing key where it is needed.
                        if (window.console) console.warn("[offline] key derivation after sign-in failed", error);
                        window.location.href = "/";
                        return;
                    }
                    // A failed response does not establish whether the POST ran.
                    showRetryMessage(errors.dataset.retryMessage);
                });
        }
    }

    if (demoData) {
        // Consume rendered data locally as well, preventing a second derivation.
        var demoPassword = demoData.getAttribute("data-demo-offline-password");
        demoData.removeAttribute("data-demo-offline-password");
        // Begins while the page loads and binds to the epoch of its own first
        // read (see crypto.js); the salt request below follows ready().
        var demoDerivation = window.crypto_session.beginKeyDerivation({ bindFirstRead: true });
        window.crypto_session.ready()
            .then(async function () {
                if (!window.crypto_session.hasSessionKey()) {
                    var homeUrl = await fetchSaltAndDeriveKey(demoPassword, null, true, demoDerivation);
                    if (!homeUrl || !window.crypto_session.hasSessionKey()) {
                        throw new Error("Demo offline key preparation failed");
                    }
                }
                var response = await fetch("/demo/offline-key-ready/", {
                    method: "POST",
                    credentials: "same-origin",
                    headers: { "X-CSRFToken": csrfFromMeta() || "" },
                });
                if (!response.ok) throw new Error("Demo offline key confirmation failed");
                var success = document.querySelector("[data-demo-offline-success]");
                if (success) success.hidden = false;
            })
            .catch(showDemoBootstrapError)
            .finally(function () {
                demoPassword = null;
                var pending = document.querySelector("[data-demo-offline-pending]");
                if (pending) pending.hidden = true;
            });
    } else if (authenticatedSession && document.querySelector("[data-demo-offline-error]")) {
        // After confirmed preparation, report a subsequently missing key.
        // Pending sessions receive password data and retry in the branch above.
        window.crypto_session.ready()
            .then(function () {
                if (!window.crypto_session.hasSessionKey()) showDemoBootstrapError();
            })
            .catch(showDemoBootstrapError);
    }

    if (document.getElementById("login-form")) {
        attach("login-form", "password");
    }
    var passwordChangeForm = document.getElementById("password-change-form");
    if (passwordChangeForm) {
        // Muss VOR attach() registriert werden: addEventListener-Reihenfolge
        // entscheidet, wer beim ersten Submit zuerst laeuft — der Guard
        // braucht stopImmediatePropagation, um den Fetch-Handler von
        // attach() beim (asynchronen) Zaehl-Check anzuhalten.
        attachUnsyncedGuard(passwordChangeForm);
        attach("password-change-form", "new_password1", function () {
            // Purge any stale ciphertext that was encrypted with the old key
            var p1 = window.crypto_session
                ? window.crypto_session.clearSessionKey()
                : Promise.resolve();
            var p2 = window.offlineStore
                ? window.offlineStore.purgeAll().catch(function () {})
                : Promise.resolve();
            return Promise.all([p1, p2]);
        });
    }
})();
