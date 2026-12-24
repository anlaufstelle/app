/*
 * offline-store.js — Teil 4/4 des offline-store-Verbunds (Refs #1838):
 * Local-Status-Lifecycle der Events, Dead-Letter, Queue-/Tally-Sicht,
 * Storage-Quota/Persist sowie die online-/appinstalled-Listener.
 * Architektur-Uebersicht + Dexie-Schema-Doku: offline-db.js. Laedt als
 * LETZTE Datei der festen Reihenfolge (offline-db → offline-bundles →
 * offline-revocations → offline-store) und raeumt den internen Kanal ab.
 *
 * Refs #573, #576, #618, #1351, #1110 — Historie siehe offline-db.js.
 */
(function () {
    "use strict";

    // Refs #1838: private Helfer aus offline-db.js — verbrauchbarer
    // Einmal-Kanal (Details + Sicherheitsbegruendung dort). Fail-closed:
    // ohne Kanal (offline-db.js fehlt / Ladereihenfolge verletzt /
    // Injektionsversuch) bleibt das Modul inert. Der Ausfall eines
    // MITTLEREN Moduls ist damit NICHT erkannt (das take()-Budget zaehlt
    // Abholungen, nicht Abholer) — den macht der Vollstaendigkeits-Check
    // am Dateiende fail-loud (Review-Befund #1838).
    const _internals = window.__offlineStoreInternals && window.__offlineStoreInternals.take();
    // Refs #1838: letzter Verbraucher — Slot IMMER abraeumen, auch im
    // Fail-closed-Fall darf nichts liegen bleiben.
    delete window.__offlineStoreInternals;
    if (!_internals) {
        // eslint-disable-next-line no-console
        console.error("[offline-store] interner Kanal fehlt — Ladereihenfolge pruefen (Refs #1838).");
        return;
    }
    const {
        db, _crypto, _aad, _isTransientDecryptError, _isQuotaError, putEncrypted, getDecrypted, listDecrypted, purgeExpired,
        _UNSYNCED_EVENT_STATUS, _owners, _openPayload, _replaceCheck, assertOwnRow,
    } = _internals;


    /* ─── Stage 3 (#575) — Local-Status-Tracking on events ───────────────── */

    /*
     * Persist or update a single offline-edited event. Writes into the
     * existing `events` table (schema v2) and keeps `localStatus` in a
     * clear, `modified`, `new`, `conflict` or `synced` lifecycle. The
     * payload includes `expectedUpdatedAt` so the replay can hand the
     * optimistic-concurrency token back to the server.
     *
     * `record.pk` may be an existing offline-cached event pk or a client-
     * side-generated UUID for offline-created events (localStatus="new").
     */
    async function saveOfflineEdit(record, confirmedDraft) {
        const crypto = _crypto();
        if (!record || !record.pk) throw new Error("MalformedEdit");
        const { pk, clientPk, localStatus, data } = record;
        const envelope = await crypto.encryptPayload(data, _aad("events", pk));
        const mayReplace = await _replaceCheck("events", pk, envelope);
        const write = () => db.events.put({
            pk: pk,
            clientPk: clientPk || "",
            // Refs #1476 (R9): occurredAt NICHT plaintext ablegen — der
            // Zeitstempel liegt im verschluesselten `data`-Envelope
            // (`data.occurredAt`) und wird von dort gerendert.
            localStatus: localStatus || "modified",
            data: envelope,
        });
        // Dexie hands on its own copy of an error that ends a transaction.
        let failure = null;
        const writeUnlessKept = async () => {
            try {
                if (!mayReplace(await db.events.get(pk))) throw new Error("UnreadableEditKept");
                await write();
            } catch (e) {
                failure = e;
                throw e;
            }
        };
        try {
            if (confirmedDraft) {
                // Preserve both records on error and leave another tab's newer draft alone.
                await db.transaction("rw", db.events, db.drafts, async () => {
                    await writeUnlessKept();
                    await window.offlineStore.deleteConfirmedDraft(confirmedDraft.formKey, confirmedDraft.token);
                });
            } else {
                await db.transaction("rw", db.events, writeUnlessKept);
            }
        } catch (transactionError) {
            const e = failure || transactionError;
            // Refs #2060: Bis hierher stand das `put` NACKT da — ohne jedes
            // try/catch, waehrend die Schwesterfunktion `saveClientBundle`
            // (offline-bundles.js:150-158) Quota-Fehler laengst auf einen
            // stabilen Vertrag normalisiert. Dieselbe Ursache — volle Platte —
            // kam damit bei der Offline-Mitnahme als klare Meldung an und beim
            // Speichern einer Offline-Bearbeitung als roher Dexie-Fehler, den
            // die Aufrufer (offline-edit.js) ungeprueft weiterreichten. Der
            // Vertrag ist hier gespiegelt; alles andere geht unveraendert
            // durch.
            if (_isQuotaError(e)) {
                const quotaErr = new Error("OfflineQuotaExceeded");
                quotaErr.name = "QuotaExceededError";
                throw quotaErr;
            }
            throw e;
        }
    }

    /*
     * Refs #3361: stores a changed state of the entry `row` was read from. The
     * content may only go back while this session can still read that entry:
     * somebody else can sign in between opening and encrypting it again.
     */
    async function _rewriteEvent(row, localStatus, data) {
        const envelope = await _crypto().encryptPayload(data, _aad("events", row.pk));
        const mayReplace = await _replaceCheck("events", row.pk, envelope);
        await db.transaction("rw", db.events, async () => {
            const stored = await db.events.get(row.pk);
            if (stored && mayReplace(stored)) await db.events.put({ ...row, localStatus: localStatus, data: envelope });
        });
    }

    async function getOfflineEvent(pk) {
        return getDecrypted("events", pk);
    }

    async function listModifiedEvents() {
        return listDecrypted("events", (r) => r.localStatus === "modified" || r.localStatus === "new");
    }

    async function listConflicts() {
        return listDecrypted("events", (r) => r.localStatus === "conflict");
    }

    async function countUnsyncedEvents() {
        // DEFENSE (#1329/#1324): Diese Liste MUSS mit der Status-Invariante
        // im Header synchron bleiben — fehlt hier ein unsynced-Status, purgt
        // der Idle-Wipe echte Arbeit.
        // Dexie where() on indexed field `localStatus`:
        return db.events
            .where("localStatus")
            .anyOf(["modified", "new", "conflict", "dead"])
            .count();
    }

    /*
     * Refs #3361: entries of another account on this device wait for that
     * account. For the one signed in now they are blocked, whatever their own
     * state is: it can neither send nor decide them. Whose an entry is decides
     * the key, not the mark stored at it (`_owners` in offline-db.js).
     */
    async function _unsentEvents() {
        const rows = await db.events.where("localStatus").anyOf(_UNSYNCED_EVENT_STATUS).toArray();
        const ownerOf = await _owners("events", rows);
        return rows.map((row) => (ownerOf(row) === "other" ? "dead" : row.localStatus));
    }

    async function _queueRows() {
        const rows = await db.queue.toArray();
        const ownerOf = await _owners("queue", rows);
        return rows.map((row) => ({
            ...row,
            blocked: row.localStatus === "conflict" || row.localStatus === "dead" || ownerOf(row) === "other",
        }));
    }

    async function countConflictEvents() {
        return (await _unsentEvents()).filter((status) => status === "conflict").length;
    }

    /*
     * Refs #1351/#1385 (M8/Task 4): Analog `countConflictEvents` fuer
     * `localStatus:"dead"`, damit Banner/Offline-Home dead-Events
     * mitzaehlen koennen (Konflikt-Banner-Zaehler = conflict+dead).
     * Refs #3361: counted from plain columns. Only a row whose mark differs
     * from the one of this sign-in is opened, to tell whether it belongs to
     * another account (`_owners`); nothing of its content is kept.
     */
    async function countDeadEvents() {
        return (await _unsentEvents()).filter((status) => status === "dead").length;
    }

    /*
     * Refs #1324: True, wenn offline noch NICHT synchronisierte Arbeit vorliegt
     * — die generische Write-Queue ODER modifizierte/neue/konfligierende Events.
     * Der Idle-Wipe fragt das ab, um bei ungesyncter Arbeit nur zu LOCKEN
     * (Schluessel verwerfen) statt zu purgen: der verschluesselte Bestand
     * ueberlebt, Re-Login leitet denselben PBKDF2-Schluessel ab und macht ihn
     * wieder lesbar/abspielbar — sonst gingen offline erfasste Eintraege beim
     * 30-Min-Idle still verloren.
     */
    async function hasUnsyncedData() {
        if ((await db.queue.count()) > 0) return true;
        return (await countUnsyncedEvents()) > 0;
    }

    /*
     * Refs #1484 (Review-Fix): Gate fuer den Startup-Drain — zaehlt NUR
     * auto-replaybares Werk. Bewusst NICHT hasUnsyncedData(): das ist das
     * Idle-Wipe-Praedikat und zaehlt conflict/dead MIT (damit sie nicht
     * gepurgt werden) — als Drain-Gate liefe der Sync sonst auf JEDER
     * Navigation (Lock + Revalidierungs-Requests fuer bis zu 20 Personen),
     * solange ein einziger unaufgeloester Konflikt existiert. Kriterien
     * spiegeln die Replay-Selektion: Queue-Rows nicht conflict/dead und
     * retryAfter faellig (offline-queue.js), Events nur new/modified
     * (offline-edit.js). Entries of another account count for neither
     * (Refs #3361).
     */
    async function hasReplayableWork() {
        const now = Date.now();
        if ((await _queueRows()).some((row) => !row.blocked && (!row.retryAfter || row.retryAfter <= now))) return true;
        return (await _unsentEvents()).some((status) => status === "new" || status === "modified");
    }

    async function updateEventLocalStatus(pk, status, confirmedEdit) {
        if (confirmedEdit) {
            // Save only against the same local snapshot that the replay confirmed.
            const previousStatus = confirmedEdit.previousStatus || "modified";
            const row = await db.events.get(pk);
            if (row?.localStatus !== previousStatus) return;
            const crypto = _crypto();
            const aad = _aad("events", pk);
            const { plain: data, account: reader } = await _openPayload(row.data, aad);
            // Refs #3361: another account can sign in between reading and encrypting.
            // The key that wrote the new content must be the one that opened the
            // old; the mark stored at the entry may be older than the server key.
            const sameWriter = (written) => reader === (written.account || "");
            if (JSON.stringify(data) !== JSON.stringify(confirmedEdit.previousData)) {
                // Refs #2983: a newer edit made while the replay was in flight
                // stays unsent. Built on the version just sent, it now builds on
                // the confirmed one; otherwise it would conflict with itself.
                const sentToken = confirmedEdit.previousData?.expectedUpdatedAt;
                if (confirmedEdit.fields || !sentToken || data.expectedUpdatedAt !== sentToken) return;
                const rebased = await crypto.encryptPayload({ ...data, expectedUpdatedAt: confirmedEdit.updatedAt }, aad);
                return db.transaction("rw", db.events, async () => {
                    const latest = await db.events.get(pk);
                    if (latest?.localStatus !== previousStatus || latest.clientPk !== row.clientPk ||
                        latest.data.iv !== row.data.iv || !sameWriter(rebased)) return;
                    return db.events.update(pk, { data: rebased });
                });
            }
            const envelope = await crypto.encryptPayload({
                ...data, ...confirmedEdit.fields, expectedUpdatedAt: confirmedEdit.updatedAt,
            }, aad);
            return db.transaction("rw", db.events, async () => {
                const latest = await db.events.get(pk);
                if (latest?.localStatus !== previousStatus || latest.clientPk !== row.clientPk ||
                    latest.data.iv !== row.data.iv || !sameWriter(envelope)) return;
                return db.events.update(pk, { localStatus: status, data: envelope });
            });
        }
        // Dexie's `update()` only touches the indexed fields; safe because
        // `localStatus` is an index and not inside the encrypted envelope.
        return db.events.update(pk, { localStatus: status });
    }

    /*
     * Remember the server-side state we received on a 409 so the merge UI
     * can render it without another round-trip. The state itself is stored
     * inside the encrypted envelope on the event record to keep the
     * at-rest contract consistent with the rest of the offline store.
     */
    async function saveConflictState(pk, serverState) {
        const crypto = _crypto();
        const existing = await db.events.get(pk);
        if (!existing) {
            throw new Error("NoEventToMarkConflict:" + pk);
        }
        let envelope;
        try {
            envelope = await crypto.decryptPayload(existing.data, _aad("events", existing.pk));
        } catch (e) {
            if (_isTransientDecryptError(e)) {
                // Refs #1352: kein Schluessel geladen — Row unangetastet
                // lassen und den Fehler weiterreichen. Der Replay-Aufrufer
                // (nach Idle-Lock ohne Re-Login) sieht den 409 nach dem
                // naechsten Versuch mit gueltigem Schluessel erneut und legt
                // den Konflikt dann an.
                throw e;
            }
            // Somebody signed in during the transfer, or the row was tampered
            // with. Reading it once more decides what happens to it (Refs #3361).
            await getDecrypted("events", pk);
            return;
        }
        envelope.serverState = serverState;
        await _rewriteEvent(existing, "conflict", envelope);
    }

    async function clearOfflineEdit(pk) {
        // After a successful replay the row must be removed so it is not
        // re-played again, whoever is signed in by then.
        // Refs #3330: an edit had replaced the server's record of the entry in
        // the person copy, and its ETag still vouches for that record. Without
        // it the next request fetches the copy in full instead of hearing 304.
        // Returns the person of the entry ("" without one).
        let clientPk = "";
        try {
            await db.transaction("rw", db.events, db.clients, async () => {
                const row = await db.events.get(pk);
                await db.events.delete(pk);
                clientPk = (row && row.clientPk) || "";
                if (clientPk) await db.clients.update(clientPk, { etag: null });
            });
        } catch (_e) {
            // A device without free storage cannot change the person copy, but
            // it can still delete: the entry goes and the ETag stays.
            await db.events.delete(pk);
        }
        return clientPk;
    }

    // An explicit "discard local" of the person who wrote the entry.
    async function discardOfflineEdit(pk) {
        await assertOwnRow("events", pk);
        return clearOfflineEdit(pk);
    }

    /* ─── dead-Letter fuer Event-Replays (Refs #1351/#1384) ──────────────── */

    /*
     * Ein Event nach einem PERMANENTEN Replay-Fehler (404/410 Edit-Ziel weg,
     * dauerhaft ungueltige Formulardaten, o.ae.) auf `localStatus: "dead"`
     * setzen statt es endlos erneut zu versuchen. `dead` ist laut
     * Kern-Invariante (S1) KEIN Loeschen — die Row bleibt bis zu einer
     * expliziten Nutzeraktion (`retryDeadEvent`/`discardDeadEvent`, M8)
     * erhalten. `deadReason`/`lastError`/`lastAttemptAt` landen im
     * verschluesselten Envelope (nicht indiziert, keine Suche noetig);
     * `wasNew` merkt sich, ob das Event serverseitig NIE existierte (fuer
     * `retryDeadEvent`: Retry ueber /events/new/ statt /edit/).
     */
    async function markEventDead(pk, reason, lastError) {
        const crypto = _crypto();
        const existing = await db.events.get(pk);
        if (!existing) return; // Race mit einer anderen Aktion — nichts zu markieren.
        let envelope;
        try {
            envelope = await crypto.decryptPayload(existing.data, _aad("events", existing.pk));
        } catch (e) {
            if (_isTransientDecryptError(e)) {
                // Refs #1352: kein Schluessel geladen — Row unangetastet
                // lassen, der naechste Versuch mit gueltigem Schluessel
                // klassifiziert erneut statt jetzt blind "dead" ohne
                // lesbaren Envelope zu schreiben.
                return;
            }
            // Somebody signed in during the transfer: reading it once more
            // decides what happens to the entry (Refs #3361).
            await getDecrypted("events", pk);
            return;
        }
        envelope.deadReason = reason;
        envelope.lastError = lastError || "";
        envelope.lastAttemptAt = Date.now();
        if (existing.localStatus === "new") {
            envelope.wasNew = true;
        }
        await _rewriteEvent(existing, "dead", envelope);
    }

    async function listDeadEvents() {
        return listDecrypted("events", (r) => r.localStatus === "dead");
    }

    /*
     * Refs #1351/#1384 (M8/Task 4): user action "Erneut versuchen" for a
     * dead entry. An entry the server never had (envelope flag `wasNew`)
     * goes back to "new", so the next replay uses the create route. An entry
     * that already existed on the server goes back to "modified" (next
     * replay via /<pk>/edit/).
     * Refs #2789: this holds after `not-found` too. A disabled module answers
     * the create route with 404; the edit route of a local key never exists,
     * while the create route works again once the module is back on.
     *
     * Refs #3352: ``withoutUnavailableFields`` drops the values the server has
     * no field for and releases the rest. A creation keeps its idempotency key,
     * so a repeated transfer still creates one entry. An edit gets a new key for
     * its new content and keeps its version token.
     *
     * Refs #3361: ``facilityPk`` is the person's decision to save an entry
     * without a known facility in this one. The idempotency key stays, so a
     * task that an earlier transfer already stored is not created again.
     */
    async function retryDeadEvent(pk, { withoutUnavailableFields = false, facilityPk = "" } = {}) {
        const crypto = _crypto();
        const existing = await db.events.get(pk);
        if (!existing) throw new Error("NoEventToRetry:" + pk);
        let envelope;
        try {
            envelope = await crypto.decryptPayload(existing.data, _aad("events", existing.pk));
        } catch (e) {
            if (_isTransientDecryptError(e)) throw e;
            await getDecrypted("events", pk); // decides what happens to it (Refs #3361)
            return null;
        }
        const backToNew = envelope.wasNew === true;
        const nextStatus = backToNew ? "new" : "modified";
        if (facilityPk) {
            if (existing.localStatus !== "dead" || facilityRefusal(envelope) !== "facility-unknown") {
                throw new Error("FacilityNotAsked");
            }
            envelope.facilityPk = facilityPk;
            delete envelope.lastError;
        }
        if (withoutUnavailableFields) {
            const names = unavailableFieldNames(envelope);
            if (existing.localStatus !== "dead" || !names.length) throw new Error("NoUnavailableFields");
            envelope.formData = { ...envelope.formData };
            for (const name of names) delete envelope.formData[name];
            delete envelope.lastError;
            if (envelope.editIdempotencyKey) envelope.editIdempotencyKey = window.crypto.randomUUID();
        }
        delete envelope.deadReason;
        await _rewriteEvent(existing, nextStatus, envelope);
        return nextStatus;
    }

    /*
     * Refs #3352: the inputs of a refused entry that have no field on the
     * server. ``lastError`` holds field names and error codes only. The codes
     * decide, not ``deadReason``: the first sync after an update can still run
     * with the previous scripts, which store such a refusal as "invalid".
     */
    function unavailableFieldNames(envelope) {
        let codes;
        try {
            codes = JSON.parse(envelope.lastError) || {};
        } catch (_e) {
            return [];
        }
        return Object.keys(envelope.formData || {}).filter(
            (name) => Object.hasOwn(codes, name) && Array.isArray(codes[name]) && codes[name].includes("field_unavailable"),
        );
    }

    /*
     * Refs #3361: the server refused the entry because of its facility. The
     * codes decide, not ``deadReason``: the first sync after an update can still
     * run with the previous scripts, which store such a refusal as "invalid".
     */
    const _FACILITY_REFUSALS = { other_facility: "other-facility", facility_unknown: "facility-unknown" };

    function facilityRefusal(envelope) {
        let codes;
        try {
            codes = JSON.parse(envelope.lastError)?.__all__;
        } catch (_e) {
            return "";
        }
        const code = Array.isArray(codes) && codes.find((item) => Object.hasOwn(_FACILITY_REFUSALS, item));
        return code ? _FACILITY_REFUSALS[code] : "";
    }

    async function discardDeadEvent(pk) {
        // Nutzeraktion (S1-Ausnahme 1) fuer den dead-Letter-Pfad.
        return discardOfflineEdit(pk);
    }

    /* ─── generische Queue: Listing + Nutzeraktionen (Refs #1351/#1384) ──── */

    function _isTallyQueueUrl(url) {
        const patterns = (typeof self !== "undefined" && self.URL_PATTERNS) || null;
        if (!patterns || !patterns.TALLY_INCREMENT) return false;
        try {
            const parsed = new URL(url, window.location.origin);
            return (
                parsed.origin === window.location.origin &&
                patterns.TALLY_INCREMENT.test(parsed.pathname)
            );
        } catch (_e) {
            return false;
        }
    }

    const _CANONICAL_UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

    /*
     * #1912: Schmale, wertfreie UI-Sicht auf Tally-Queue-Eintraege. Quelle ist
     * ausschliesslich die bestehende verschluesselte Queue; Body und
     * Zahlenwerte werden nur zum Gruppieren entschluesselt und nie
     * zurueckgegeben. Permanenter Key-Verlust bleibt ueber den bereits
     * vorhandenen dead-Tombstone als unzuordenbarer Blocker sichtbar.
     */
    function tallyWindow(windowStart, windowEnd) {
        const start = Date.parse(windowStart);
        const end = Date.parse(windowEnd);
        if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return null;
        return {windowStart: new Date(start).toISOString(), windowEnd: new Date(end).toISOString()};
    }

    async function listTallyQueueState(snapshot) {
        const rows = await listDecrypted("queue");
        // Null-Prototyp verhindert, dass selbst ein manipulierter Queue-Body
        // Property-Pfade wie __proto__ oder constructor erreichen kann.
        const byDocumentType = Object.create(null);
        const currentWindow = tallyWindow(snapshot?.window_start, snapshot?.window_end);
        const otherWindows = new Map();
        let pending = 0;
        let blocked = 0;
        let unassignedPending = 0;
        let unassignedBlocked = 0;
        const decryptedIds = new Set();

        for (const row of rows) {
            if (!_isTallyQueueUrl(row.url || "")) continue;
            decryptedIds.add(row.id);
            let documentType = null;
            let window = null;
            let windowFilter = "";
            try {
                const params = new URLSearchParams((row.data && row.data.body) || "");
                const candidate = params.get("document_type");
                documentType = candidate && _CANONICAL_UUID_RE.test(candidate) ? candidate : null;
                window = tallyWindow(params.get("tally_window_start"), params.get("tally_window_end"));
                // The direct form of the full Zeitstrom page sends no time
                // filter; the server then takes the live shift, so only the
                // window bounds place such a stroke (Refs #2988).
                windowFilter = params.get("time_filter") || "";
            } catch (_e) {
                /* kaputter Body bleibt als unzuordenbarer Queue-Zustand sichtbar */
            }
            const isBlocked = row.localStatus === "conflict" || row.localStatus === "dead";
            if (isBlocked) blocked += 1;
            else pending += 1;
            if (currentWindow && window && (
                currentWindow.windowStart !== window.windowStart ||
                currentWindow.windowEnd !== window.windowEnd ||
                (windowFilter && (snapshot.time_filter?.id || "all") !== windowFilter)
            )) {
                const key = JSON.stringify(window);
                const state = otherWindows.get(key) || {...window, pending: 0, blocked: 0};
                if (isBlocked) state.blocked += 1;
                else state.pending += 1;
                otherWindows.set(key, state);
                continue;
            }
            if (!documentType || (currentWindow && !window)) {
                if (isBlocked) unassignedBlocked += 1;
                else unassignedPending += 1;
                continue;
            }
            const state = byDocumentType[documentType] || { pending: 0, blocked: 0 };
            if (isBlocked) state.blocked += 1;
            else state.pending += 1;
            byDocumentType[documentType] = state;
        }

        // ``listDecrypted`` tombstoned permanent unlesbare Queue-Rows, gibt
        // deren Body aber absichtlich nicht zurueck. Die URL ist bereits ein
        // bestehendes unverschluesseltes Queue-Indexfeld und reicht, um sie als
        // Tally-Blocker sichtbar zu halten — ohne Werte oder Typ-ID auszugeben.
        const rawRows = await _queueRows();
        for (const row of rawRows) {
            if (decryptedIds.has(row.id) || !_isTallyQueueUrl(row.url || "")) continue;
            if (row.blocked) {
                blocked += 1;
                unassignedBlocked += 1;
            }
        }
        return {
            byDocumentType: byDocumentType,
            pending: pending,
            blocked: blocked,
            unassignedPending: unassignedPending,
            unassignedBlocked: unassignedBlocked,
            otherWindows: [...otherWindows.values()].sort((a, b) => b.windowStart.localeCompare(a.windowStart)),
        };
    }

    /*
     * Duenne, UI-taugliche Sicht auf die Queue fuer die M8-Dead-Letter-UI
     * (Task 4). `method` kommt aus dem verschluesselten `data`-Feld (muss
     * daher entschluesselt werden) — Body-Inhalte werden bewusst NICHT
     * zurueckgegeben (koennten PII tragen).
     */
    async function listQueueEntries() {
        const rows = await listDecrypted("queue");
        return rows.map((r) => {
            const entry = {
                id: r.id,
                url: r.url,
                createdAt: r.createdAt,
                attempts: r.attempts || 0,
                lastError: r.lastError || "",
                localStatus: r.localStatus || null,
                method: (r.data && r.data.method) || "",
            };
            // Refs #1419/#1390/#1465: fuer JEDE 409-Row mit persistiertem
            // server_state (Status ODER Edit) eine fachliche Konflikt-Sicht
            // ableiten — damit die M8-Liste den Server-Stand rendern und per
            // "Erneut anwenden" (Token-Rewrite) aufloesen kann, nicht nur bei
            // WORKITEM_STATUS. Weiterhin KEIN Roh-Body an die UI; bei Status-
            // Rows zusaetzlich der Ziel-Status aus dem gequeuten Body.
            const patterns = (typeof self !== "undefined" && self.URL_PATTERNS) || null;
            if (entry.localStatus === "dead") {
                // The readable row only says "invalid". A hold and the names of
                // missing fields stay in the encrypted part (Refs #3352).
                entry.deadReason = r.deadReason || "";
                entry.unavailableFields = r.data?.unavailableFields || [];
                if (entry.unavailableFields.length) entry.deadReason = "field-unavailable";
                if (r.data?.facilityRefusal) entry.deadReason = r.data.facilityRefusal;
                if (r.data?.rejectedByHold === true) entry.deadReason = "legal-hold";
                entry.isForm = _isQueuedForm(r.url, patterns);
            }
            const conflict = (r.data && r.data.conflict) || null;
            const serverState = (conflict && conflict.serverState) || null;
            if (serverState && serverState.updated_at) {
                const isStatus = !!(
                    patterns &&
                    patterns.WORKITEM_STATUS &&
                    patterns.matchesPath &&
                    patterns.matchesPath(patterns.WORKITEM_STATUS, r.url || "")
                );
                let intended = null;
                if (isStatus) {
                    try {
                        intended = new URLSearchParams((r.data && r.data.body) || "").get("status");
                    } catch (_e) {
                        /* Body nicht parsebar — generische Darstellung */
                    }
                }
                entry.conflictInfo = {
                    isStatus: isStatus,
                    intendedStatus: intended,
                    serverState: serverState,
                    conflictError: (conflict && conflict.error) || null,
                };
            }
            return entry;
        });
    }

    /*
     * Nutzeraktion "Erneut versuchen" fuer eine conflict/dead Queue-Row:
     * wieder fuer den naechsten Auto-Replay freigeben. `url`/`retryAfter`/
     * `attempts`/`localStatus` sind unverschluesselte Row-Felder — kein
     * Decrypt/Re-Encrypt noetig.
     */
    async function retryQueueEntry(id) {
        await assertOwnRow("queue", id);
        return db.queue.update(id, { localStatus: null, retryAfter: 0, attempts: 0 });
    }

    function _isQueuedForm(url, patterns) {
        return ["EVENT_NEW", "EVENT_EDIT", "WORKITEM_NEW", "WORKITEM_EDIT"].some((name) =>
            patterns?.matchesPath?.(patterns[name], url || "")
        );
    }

    // Inputs of a queued form that carry no documentation (Refs #3352).
    const _FORM_CONTROLS = new Set([
        "csrfmiddlewaretoken", "idempotency_key", "expected_updated_at", "expected_form_state",
        "_autosave_token", "_save_and_new", "_offered_fields",
        "_removed_fields", "_withheld_fields", "_discarded_fields",
    ]);

    /*
     * Refs #3352: the inputs of a refused form for the text export the person
     * asked for. A repeated name becomes a list, like in an offline draft.
     */
    async function getQueuedForm(id) {
        const row = await getDecrypted("queue", id);
        if (!row) throw new Error("QueueRowNotFound");
        const params = new URLSearchParams(row.data?.body || "");
        const formData = Object.create(null);
        for (const name of new Set(params.keys())) {
            const values = params.getAll(name).filter((value) => value !== "");
            if (_FORM_CONTROLS.has(name) || !values.length) continue;
            formData[name] = values.length > 1 ? values : values[0];
        }
        return { url: row.url, formData: formData };
    }

    /*
     * User decision for a refused form (Refs #3352): remove the values the
     * server has no field for and release the rest. The idempotency key stays,
     * so a repeated transfer still creates one entry.
     */
    async function retryQueueEntryWithoutUnavailableFields(id) {
        const row = await getDecrypted("queue", id);
        const names = row?.data?.unavailableFields || [];
        if (row?.localStatus !== "dead" || !names.length) throw new Error("NoUnavailableFields");
        const params = new URLSearchParams(row.data.body || "");
        for (const name of names) params.delete(name);
        // Without its value the field must not count as emptied, should it be
        // available again at the next transfer (Refs #3374), and the question of
        // the page about it is answered (Refs #3386).
        for (const list of ["_offered_fields", "_withheld_fields"]) {
            const others = params.getAll(list).filter((name) => !names.includes(name));
            params.delete(list);
            for (const name of others) params.append(list, name);
        }
        const data = { ...row.data, body: params.toString() };
        delete data.unavailableFields;
        return putEncrypted("queue", { ...row, data, localStatus: null, retryAfter: 0, attempts: 0, lastError: "" });
    }

    /*
     * User decision for a request without a known facility (Refs #3361): save it
     * in this one. The idempotency key stays, as in ``retryDeadEvent``.
     */
    async function saveQueueEntryInFacility(id, facilityPk) {
        const row = await getDecrypted("queue", id);
        if (!facilityPk || row?.localStatus !== "dead" || row.data?.facilityRefusal !== "facility-unknown") {
            throw new Error("FacilityNotAsked");
        }
        const data = { ...row.data, facilityPk: facilityPk };
        delete data.facilityRefusal;
        return putEncrypted("queue", { ...row, data, localStatus: null, retryAfter: 0, attempts: 0, lastError: "" });
    }

    async function discardQueueEntry(id) {
        // Nutzeraktion (S1-Ausnahme 1) → delete erlaubt.
        await assertOwnRow("queue", id);
        return db.queue.delete(id);
    }

    /*
     * Nutzeraktion "Erneut anwenden" fuer einen Status-Konflikt (Refs #1419):
     * uebernimmt das updated_at des beim 409 persistierten Server-Stands als
     * frisches expected_updated_at in den gequeuten Body und gibt die Row
     * wieder fuer den Auto-Replay frei. Der naechste Replay wendet die Aktion
     * damit gegen exakt den Stand an, den die Nutzer:in im Konflikt-Dialog
     * GESEHEN hat — aendert sich der Server zwischenzeitlich erneut, kommt
     * wieder ein 409 (kein blindes LWW). Body-Rewrite erfordert Decrypt +
     * Re-Encrypt (anders als retryQueueEntry, das nur Row-Metadaten anfasst).
     */
    async function reapplyQueueEntryWithServerVersion(id) {
        const row = await getDecrypted("queue", id);
        if (!row) {
            throw new Error("QueueRowNotFound");
        }
        const conflict = (row.data && row.data.conflict) || null;
        const serverState = (conflict && conflict.serverState) || null;
        if (!serverState || !serverState.updated_at) {
            throw new Error("NoServerState");
        }
        const params = new URLSearchParams((row.data && row.data.body) || "");
        params.set("expected_updated_at", serverState.updated_at);
        const data = { ...row.data, body: params.toString() };
        delete data.conflict;
        return putEncrypted("queue", {
            ...row,
            data: data,
            localStatus: null,
            retryAfter: 0,
            attempts: 0,
            lastError: "",
        });
    }

    // Replace pending status intents atomically. A fresh row ID and request key
    // keep a late response for the previous payload from acknowledging this one.
    // Refs #3361: only a request of the account whose key wrote the new one is
    // replaced, as any other replacement (`_replaceCheck`); one that another
    // account signed in meanwhile can read stays. Reading one can write itself,
    // so it happens before the transaction; if another tab changed the pending
    // requests meanwhile, they are read again.
    async function enqueueStatusChange(record) {
        const data = await _crypto().encryptPayload(record.data, _aad("queue"));
        const pending = () => db.queue.where("url").equals(record.url)
            .filter((row) => row.localStatus !== "conflict" && row.localStatus !== "dead").toArray();
        const version = (row) => JSON.stringify([row.id, row.data]);
        for (;;) {
            const replaceable = new Map();
            for (const row of await pending()) {
                replaceable.set(version(row), await _replaceCheck("queue", row.id, data));
            }
            const id = await db.transaction("rw", db.queue, async () => {
                const current = await pending();
                if (!current.every((row) => replaceable.has(version(row)))) return null;
                const replaced = current.filter((row) => replaceable.get(version(row))(row));
                await db.queue.bulkDelete(replaced.map((row) => row.id));
                return db.queue.add({ ...record, data });
            });
            if (id !== null) return id;
        }
    }

    /*
     * `pending`/`blocked`-Aufteilung fuers Queue-Badge:
     * `localStatus`/`retryAfter` sind unverschluesselte Row-Felder (siehe
     * `putEncrypted`), die Aufteilung funktioniert daher auch ohne
     * Session-Key (z.B. vor dem ersten Login-Handshake nach einem Boot).
     * Refs #3361: with a key, a row whose mark differs from the one of this
     * sign-in is opened to tell whether another account wrote it (`_owners`).
     */
    async function countQueueByStatus() {
        const rows = await _queueRows();
        const blocked = rows.filter((row) => row.blocked).length;
        return { total: rows.length, pending: rows.length - blocked, blocked: blocked };
    }

    /*
     * Refs #1356: Frage den Browser EINMALIG um dauerhaften Speicher
     * (navigator.storage.persist()). Ohne diesen Grant darf der Browser die
     * Origin-IndexedDB unter Speicherdruck evicten (Safari-ITP zusaetzlich
     * zeitbasiert bei nicht installierter PWA) — inklusive verschluesselter
     * Bundles UND ungesyncter Edits/Queue-Rows. Das Ergebnis wird in
     * `meta` gecacht, damit der Browser-Prompt nicht bei jedem weiteren
     * Take/Edit erneut auftaucht.
     *
     * Rueckgabe:
     *   true/false — Browser-Antwort (aus dem Cache oder frisch erfragt).
     *   null       — kein `navigator.storage.persist` (Feature-Detection)
     *                ODER der Call ist fehlgeschlagen. Bewusst NICHT
     *                gecacht: ein spaeterer Aufruf (z.B. nach einem
     *                Browser-Update) soll erneut fragen duerfen statt an
     *                einem verworfenen `null` haengen zu bleiben.
     */
    async function ensurePersistentStorage() {
        const cached = await db.meta.get("storagePersist");
        if (cached) return cached.granted;

        if (!navigator.storage || !navigator.storage.persist) {
            return null;
        }

        let granted;
        try {
            granted = await navigator.storage.persist();
        } catch (_e) {
            return null;
        }

        // Bewusst UNverschluesselt: kein PII, nur ein Boolean-Flag zum
        // Re-Prompt-Schutz — dafuer lohnt sich kein Crypto-Overhead.
        await db.meta.put({ key: "storagePersist", granted: granted, ts: Date.now() });
        return granted;
    }

    /*
     * Refs #1412 (M17b): reiner Live-Wrapper um navigator.storage.estimate()
     * fuer die Quota-/Belegungsanzeige im Offline-Arbeitsplatz. KEIN Caching
     * (im Gegensatz zu ensurePersistentStorage) — die Belegung aendert sich
     * laufend, ein gecachter Wert waere sofort veraltet. Fail-soft wie der
     * Persist-Pfad: Feature fehlt oder der Call wirft => null, blockiert
     * nichts (der Aufrufer zeigt dann einfach kein Quota-Badge).
     */
    async function getStorageEstimate() {
        if (!navigator.storage || !navigator.storage.estimate) {
            return null;
        }
        try {
            const estimate = await navigator.storage.estimate();
            const usage = estimate && estimate.usage;
            const quota = estimate && estimate.quota;
            if (typeof usage !== "number" || typeof quota !== "number" || quota <= 0) {
                return null;
            }
            // Refs #1546 (AC3): Aufschluesselung CacheStorage vs. IndexedDB,
            // damit offline-Speicherwachstum intern nachvollziehbar wird (der
            // SW-Runtime-Cache war der stille Treiber, ~245 MB). Beide Felder
            // sind additiv und fail-soft: schlaegt die Ermittlung fehl, bleibt
            // das jeweilige Feld null — die Gesamt-Belegung (usage/quota/
            // percent) und alle bestehenden Aufrufer bleiben unberuehrt.
            const cacheStorageBytes = await _measureCacheStorageBytes();
            let indexedDbBytes = null;
            // Bevorzugt der praezise Wert aus estimate().usageDetails (Chromium
            // liefert ihn), sonst eine Naeherung aus Gesamt-Belegung minus
            // gemessenem CacheStorage (nie negativ; enthaelt neben IndexedDB
            // auch andere Quoten-Posten, daher nur als Fallback markiert).
            const details = estimate.usageDetails;
            if (details && typeof details.indexedDB === "number") {
                indexedDbBytes = details.indexedDB;
            } else if (typeof cacheStorageBytes === "number") {
                indexedDbBytes = Math.max(0, usage - cacheStorageBytes);
            }
            return {
                usage: usage,
                quota: quota,
                percent: Math.round((usage / quota) * 100),
                cacheStorageBytes: cacheStorageBytes,
                indexedDbBytes: indexedDbBytes,
            };
        } catch (_e) {
            return null;
        }
    }

    /*
     * Refs #1546 (AC3): Summiert die belegten Bytes ueber ALLE
     * CacheStorage-Eintraege (SW-Precache + Runtime-Cache). Pro Eintrag zuerst
     * der Content-Length-Header, sonst die Blob-Groesse des geklonten Response.
     * Jeder Einzelschritt ist defensiv gekapselt: ein einzelner unlesbarer
     * Eintrag (opaque Response, verworfener Body) darf die Gesamt-Messung nicht
     * kippen. Rueckgabe:
     *   number — Summe in Bytes (0, wenn keine Caches vorhanden).
     *   null   — CacheStorage fehlt (kein Secure Context / alter Browser) oder
     *            die Iteration scheitert komplett; der Aufrufer behandelt null
     *            als "unbekannt" und faellt auf die Differenz-Naeherung zurueck.
     */
    async function _measureCacheStorageBytes() {
        const cacheStorage = typeof self !== "undefined" ? self.caches : null;
        if (!cacheStorage || typeof cacheStorage.keys !== "function") {
            return null;
        }
        try {
            let total = 0;
            const names = await cacheStorage.keys();
            for (const name of names) {
                let cache;
                try {
                    cache = await cacheStorage.open(name);
                } catch (_e) {
                    continue;
                }
                const requests = await cache.keys();
                for (const request of requests) {
                    try {
                        const response = await cache.match(request);
                        if (!response) {
                            continue;
                        }
                        const len = response.headers.get("content-length");
                        if (len && Number.isFinite(Number(len))) {
                            total += Number(len);
                        } else {
                            const blob = await response.clone().blob();
                            total += blob.size;
                        }
                    } catch (_e) {
                        // einzelner Eintrag unlesbar -> ueberspringen
                    }
                }
            }
            return total;
        } catch (_e) {
            return null;
        }
    }

    /*
     * Refs #1412 (M17b): liefert den Persist-Grant-Status fuer die Anzeige im
     * Offline-Arbeitsplatz. Reiner Cache-Read aus `db.meta` ("storagePersist",
     * derselbe Key wie ensurePersistentStorage) — fragt NIE selbst
     * navigator.storage.persist(), das bleibt takeClientOffline vorbehalten
     * (kein ungewollter Browser-Prompt nur weil der Nutzer die Anzeige
     * ansieht).
     *
     * Rueckgabe:
     *   "granted"/"denied" — aus dem Cache (Feld `granted`).
     *   "unsupported"      — navigator.storage.persist fehlt in diesem Browser.
     *   null                — Feature vorhanden, aber noch nie gefragt (kein
     *                         Take/Edit bisher lief). Bewusst KEIN drittes
     *                         Wort dafuer: der Aufrufer zeigt dann kein Badge,
     *                         statt faelschlich "nicht unterstuetzt" zu
     *                         behaupten.
     */
    async function getPersistStatus() {
        if (!navigator.storage || !navigator.storage.persist) {
            return "unsupported";
        }
        const cached = await db.meta.get("storagePersist");
        if (!cached) {
            return null;
        }
        return cached.granted ? "granted" : "denied";
    }

    // Refs #1838: EINE Fassade — offline-db.js legt sie an, jede Datei des
    // Verbunds haengt ihre Exporte per Object.assign daran (fuer die 12
    // Konsumenten unveraendert window.offlineStore).
    window.offlineStore = Object.assign(window.offlineStore || {}, {
        // Stage 3 (#575) — offline edit + conflict tracking
        saveOfflineEdit: saveOfflineEdit,
        getOfflineEvent: getOfflineEvent,
        listModifiedEvents: listModifiedEvents,
        listConflicts: listConflicts,
        countUnsyncedEvents: countUnsyncedEvents,
        countConflictEvents: countConflictEvents,
        // Refs #1351/#1385 — M8/Task 4: dead-Zaehler + Toggle-Warnung
        countDeadEvents: countDeadEvents,
        hasUnsyncedData: hasUnsyncedData,
        hasReplayableWork: hasReplayableWork,
        updateEventLocalStatus: updateEventLocalStatus,
        saveConflictState: saveConflictState,
        clearOfflineEdit: clearOfflineEdit,
        // Refs #1351/#1384 — dead-Letter fuer Event-Replays (M8/Task 4)
        markEventDead: markEventDead,
        listDeadEvents: listDeadEvents,
        retryDeadEvent: retryDeadEvent,
        unavailableFieldNames: unavailableFieldNames,
        // Refs #3361 — entries refused because of their facility
        facilityRefusal: facilityRefusal,
        saveQueueEntryInFacility: saveQueueEntryInFacility,
        discardDeadEvent: discardDeadEvent,
        discardOfflineEdit: discardOfflineEdit,
        // Refs #1351/#1384 — generische Queue: Listing + Nutzeraktionen (M8/Task 4)
        listQueueEntries: listQueueEntries,
        listTallyQueueState: listTallyQueueState,
        enqueueStatusChange: enqueueStatusChange,
        retryQueueEntry: retryQueueEntry,
        retryQueueEntryWithoutUnavailableFields: retryQueueEntryWithoutUnavailableFields,
        getQueuedForm: getQueuedForm,
        reapplyQueueEntryWithServerVersion: reapplyQueueEntryWithServerVersion,
        discardQueueEntry: discardQueueEntry,
        countQueueByStatus: countQueueByStatus,
        // Refs #1356 — persistenter Speicher (Eviction-Schutz)
        ensurePersistentStorage: ensurePersistentStorage,
        // Refs #1412 (M17b) — Quota-/Persist-Status-Anzeige
        getStorageEstimate: getStorageEstimate,
        getPersistStatus: getPersistStatus,
    });

    /*
     * F-04 + F-10 (#1110): Sobald die Verbindung zurueckkehrt, zuerst die
     * abgelaufenen Bundles per TTL verwerfen (rein lokal, ohne Schluessel-
     * Risiko) und anschliessend die verbliebenen gegen den Server
     * re-validieren. Eigener Listener in dieser Datei — koexistiert mit den
     * `online`-Listenern der Queue/Edit-Module. Fehler werden geschluckt,
     * damit ein Re-Validierungs-Problem den uebrigen Online-Sync nicht stoert.
     */
    if (typeof window !== "undefined" && window.addEventListener) {
        window.addEventListener("online", async () => {
            // M6 (Refs #1351/#1383): Ist der Sync-Orchestrator geladen (base.html),
            // koordiniert dessen requestSync-Sequenz purgeExpired+revalidate hinter
            // dem origin-weiten Web Lock — hier nichts tun (sonst liefe die
            // Re-Validierung doppelt/unkoordiniert). Nur als Fallback auf Seiten
            // OHNE Sync-Orchestrator (offline-Shell/Login) direkt re-validieren wie bisher.
            if (window.syncOrchestrator && window.syncOrchestrator.requestSync) return;
            try {
                // Refs #1352: ready() VOR hasSessionKey() abwarten — sonst
                // liefert die synchrone Cache-Pruefung direkt nach einem
                // frischen Seiten-Load ein falsches Negativ (initialLoad ist
                // noch nicht durchgelaufen) und das Key-Gate greift faelschlich.
                const cs = window.crypto_session;
                await cs?.awaitReady?.();
                const hasKey = cs && cs.hasSessionKey ? cs.hasSessionKey() : false;
                // Refs #1352: ohne Schluessel keine Loeschentscheidung — das
                // Gate umschliesst jetzt auch purgeExpired(), nicht nur die
                // Re-Validierung. Ohne Key ist die Session ohnehin idle-
                // gelockt (#1324); der naechste Online-Kontakt mit
                // gueltigem Schluessel holt beides nach.
                if (hasKey) {
                    await purgeExpired(Date.now());
                    // Refs #1760: auch im Sync-Orchestrator-losen Fallback zuerst die
                    // Widerrufe anwenden — sonst haette eine Offline-Shell
                    // (ohne base.html) keinen Zugang zum Signal und zeigte eine
                    // anonymisierte Person bis zum TTL-Ablauf weiter.
                    // Refs #1838 (Review-Befund, critical): beide Funktionen
                    // leben seit dem Split in Schwester-Modulen — als freie
                    // Bezeichner waeren sie hier ein ReferenceError, den der
                    // try/catch STILL schluckte (Art.-17-Purge tot auf den
                    // Seiten ohne Sync-Orchestrator). Aufloesung zur Callzeit ueber
                    // die Fassade; gepinnt in offline-store-split.test.mjs.
                    await window.offlineStore.applyClientRevocations();
                    await window.offlineStore.revalidateCachedClients();
                }
            } catch (_e) {
                // eslint-disable-next-line no-console
                console.debug("[offline-store] online-revalidation skipped");
            }
        });
    }

    /*
     * Refs #1412 (M17b, Design-Entscheidung 4): minimaler, gebundener
     * Re-Prompt nach PWA-Installation. Installierte PWAs bekommen von den
     * meisten Browsern grosszuegiger persistenten Speicher gewaehrt als
     * Tab-Kontexte — ein Grant, der VOR der Installation verweigert wurde,
     * lohnt daher einen erneuten Versuch. Kein sofortiger Prompt hier (kein
     * Browser-Dialog ausserhalb des etablierten Take-Flows): nur die
     * Cache-Invalidierung, der naechste ensurePersistentStorage()-Aufruf
     * (naechste Mitnahme/Edit) darf danach erneut fragen. offline-store.js
     * ist auf jeder Seite geladen, die einen Install-Prompt zeigen kann
     * (Login UND base.html) — der passende, bereits geladene Ort dafuer.
     */
    if (typeof window !== "undefined" && window.addEventListener) {
        window.addEventListener("appinstalled", () => {
            db.meta.delete("storagePersist").catch(function () {
                // Nicht fatal — der naechste Take fragt im Zweifel einfach
                // aus dem (dann noch bestehenden) Cache erneut nicht.
            });
        });
    }

    // Refs #1838 (Review-Befund, major): Faellt ein MITTLERES Modul des
    // Verbunds aus (Einzel-Netzfehler, Blocker-Filter, korrupter
    // Cache-Eintrag ausserhalb des SW-Precache), laufen take()-Budget und
    // Fail-closed-Guards trotzdem still durch — die Fassade fehlte dann
    // lautlos um dessen Exporte. Als letzte Datei der Kette prueft dieses
    // Modul deshalb je Schwester einen Anker-Export und meldet den Ausfall
    // HOERBAR (kein Abbruch: die uebrigen Teile bleiben nutzbar, aber die
    // Ursache steht in der Konsole statt als spaeter TypeError irgendwo tief
    // im Aufrufpfad).
    for (const [sibling, probe] of [
        ["offline-bundles.js", "saveClientBundle"],
        ["offline-revocations.js", "applyClientRevocations"],
    ]) {
        if (typeof window.offlineStore[probe] !== "function") {
            // eslint-disable-next-line no-console
            console.error(
                "[offline-store] " + sibling + " hat nicht geladen — Fassade unvollstaendig (Refs #1838)."
            );
        }
    }
})();
