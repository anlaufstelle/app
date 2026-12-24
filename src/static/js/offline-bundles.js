/*
 * offline-bundles.js — Teil 2/4 des offline-store-Verbunds (Refs #1838):
 * Client-Bundles (Speichern/Lesen/Overlay-Merge/Normalisierer), die
 * Aggregations-Reader der Offline-Shells, Mitnahme-Verwaltung
 * (remove/isOffline/count) sowie die Client- und Facility-Revalidierung.
 * Architektur-Uebersicht + Dexie-Schema-Doku: offline-db.js. Laedt NACH
 * offline-db.js und VOR offline-revocations.js/offline-store.js
 * (Script-Tag-Reihenfolge fix, siehe base.html/offline_base.html).
 *
 * Refs #574, #618, #1110, #1499, #1520 — Historie siehe offline-db.js.
 */
(function () {
    "use strict";

    // Refs #1838: private Helfer aus offline-db.js — verbrauchbarer
    // Einmal-Kanal (Details + Sicherheitsbegruendung dort). Fail-closed wie
    // in offline-store.js: ohne Kanal bleibt das Modul inert.
    const _internals = window.__offlineStoreInternals && window.__offlineStoreInternals.take();
    if (!_internals) {
        // eslint-disable-next-line no-console
        console.error("[offline-bundles] interner Kanal fehlt — Ladereihenfolge pruefen (Refs #1838).");
        return;
    }
    const {
        db,
        _crypto,
        _aad,
        _isTransientDecryptError,
        _isExpired,
        _isSchemaMismatch,
        _isQuotaError,
        FACILITY_ROW_KEY,
        ROSTER_ROW_KEY,
        FACILITY_BUNDLE_SCHEMA_VERSION,
        CLIENT_REQUEST_PREFIX,
        listDecrypted,
        getDecrypted,
        _UNSYNCED_EVENT_STATUS,
        _removable,
    } = _internals;

    /*
     * Refs #3349: request markers. Every request for a person bundle first
     * stores a marker (see CLIENT_REQUEST_PREFIX in offline-db.js). Each
     * removal that invalidates the copy deletes all markers of the person in
     * the same transaction, and `saveClientBundle` stores an answer only while
     * the marker of its request still exists. IndexedDB orders transactions
     * across tabs as well, so an answer requested before a 401/404/410, a
     * revocation, the expiry cleanup, a removal by the user or a logout cannot
     * bring the person back. A request started afterwards gets a new marker.
     *
     * A device without free storage cannot store a marker, but it can still
     * delete. The marker therefore never decides whether the server is asked:
     * without one the request is sent, a refusal removes the copy as usual,
     * and only a new copy is not stored.
     */
    function _clientRequestPrefix(pk) {
        return CLIENT_REQUEST_PREFIX + String(pk).toLowerCase() + ":";
    }

    // Refs #3330: a request for the facility copy leaves the same marker under
    // a key no person has. A refused facility copy deletes these markers with
    // the copy, `purgeAll` and `purgeExpired` like those of person requests.
    const FACILITY_REQUEST = "facility";

    // Rejects when the marker cannot be stored, on a full device with the same
    // QuotaExceededError as `saveClientBundle`.
    async function beginClientRequest(pk) {
        const random = Array.from(window.crypto.getRandomValues(new Uint8Array(16)), (byte) =>
            byte.toString(16).padStart(2, "0")
        ).join("");
        const request = _clientRequestPrefix(pk) + random;
        try {
            await db.meta.put({ key: request, value: { startedAt: Date.now() } });
        } catch (e) {
            if (_isQuotaError(e)) {
                const quotaErr = new Error("OfflineQuotaExceeded");
                quotaErr.name = "QuotaExceededError";
                throw quotaErr;
            }
            throw e;
        }
        return request;
    }

    // Drops the marker once the answer is handled. A marker left behind is
    // removed by `purgeExpired`, so a failed delete is not reported.
    async function endClientRequest(request) {
        if (typeof request !== "string" || !request.startsWith(CLIENT_REQUEST_PREFIX)) return;
        try {
            await db.meta.delete(request);
        } catch (_e) {
            // left for purgeExpired
        }
    }

    /*
     * Refs #3349: server time of a copy in microseconds since the epoch. The
     * server writes up to six fraction digits, Date.parse keeps three. A value
     * that cannot be read gives null and decides nothing.
     */
    const SERVER_TIME = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,6})\d*)?(?:Z|([+-])(\d{2}):(\d{2}))$/;

    function _serverTimeMicros(value) {
        const parts = typeof value === "string" ? SERVER_TIME.exec(value) : null;
        if (!parts) return null;
        const [, year, month, day, hour, minute, second, fraction = "", sign, offsetHours, offsetMinutes] = parts;
        let seconds = Date.UTC(+year, +month - 1, +day, +hour, +minute, +second) / 1000;
        if (sign) seconds -= (sign === "-" ? -1 : 1) * (+offsetHours * 3600 + +offsetMinutes * 60);
        return seconds * 1e6 + Number(fraction.padEnd(6, "0"));
    }

    /*
     * Refs #3330: the shared list of accounts (ROSTER_ROW_KEY in offline-db.js).
     *
     * `_rosterRow` encrypts the list of a server copy before the write
     * transaction (#1414); `_putRoster` then stores it inside, against the row
     * stored at that moment. Within one millisecond the microseconds decide, and
     * at an equal time the list stored last: the younger list wins, never the
     * intersection of both. An answer whose time cannot be read cannot add an
     * account: it only removes the accounts it does not list. A copy without a
     * list (or of another layout version) leaves the row as it is.
     *
     * SHARED_ROSTER_KEY in `meta` marks a device that keeps the shared row. It
     * comes with the first list stored and with a refused facility copy, and
     * goes only with `purgeAll`. With the mark, a missing row means nobody is
     * nameable; without it, the device was written by a version without the
     * shared row (`_earlierRoster`).
     */
    const SHARED_ROSTER_KEY = "sharedRoster";

    async function _rosterRow(users, generatedAt, expiresAt) {
        if (!Array.isArray(users)) return null;
        const at = _serverTimeMicros(generatedAt);
        const roster = { users: users, generatedAt: at === null ? null : generatedAt, expiresAt: expiresAt };
        return {
            at: at,
            roster: roster,
            row: {
                key: ROSTER_ROW_KEY,
                generatedAt: roster.generatedAt,
                data: await _crypto().encryptPayload(roster, _aad("facility", ROSTER_ROW_KEY)),
            },
        };
    }

    async function _putRoster(next) {
        if (!next) return;
        await db.meta.put({ key: SHARED_ROSTER_KEY, value: true });
        const current = await db.facility.get(ROSTER_ROW_KEY);
        const currentAt = _serverTimeMicros(current && current.generatedAt);
        if (next.at === null) {
            // Nothing to compare: keep only what both lists name, with the
            // time already stored. Decrypting cannot run in here, so the
            // narrowed list was prepared outside (`narrowed`).
            if (current && next.narrowed && next.narrowed.base === current.data.iv) {
                await db.facility.put(next.narrowed.row);
            } else if (!current) {
                await db.facility.put(next.row);
            }
            return;
        }
        if (currentAt !== null && currentAt > next.at) return;
        await db.facility.put(next.row);
    }

    // For an answer without a readable time: the stored list without the
    // accounts the answer does not name, prepared before the transaction.
    async function _narrowRoster(next) {
        if (!next || next.at !== null) return next;
        const stored = await db.facility.get(ROSTER_ROW_KEY);
        const current = await _storedRoster();
        if (!stored || !current) return next;
        const listed = _roster(next.roster.users);
        const narrowed = { ...current, users: current.users.filter((user) => listed.has(String(user.pk))) };
        next.narrowed = {
            base: stored.data.iv,
            row: {
                key: ROSTER_ROW_KEY,
                generatedAt: stored.generatedAt,
                data: await _crypto().encryptPayload(narrowed, _aad("facility", ROSTER_ROW_KEY)),
            },
        };
        return next;
    }

    // The stored list as written, or null without a row or a key. A row the
    // current key cannot open counts as no list (#576/F-03).
    async function _storedRoster() {
        const row = await db.facility.get(ROSTER_ROW_KEY);
        if (!row) return null;
        try {
            const roster = await _crypto().decryptPayload(row.data, _aad("facility", ROSTER_ROW_KEY));
            return Array.isArray(roster.users) ? roster : null;
        } catch (_e) {
            return null;
        }
    }

    /*
     * Refs #3330: the accounts every offline view names, `{users, generatedAt}`.
     * Once its 48 hours are over the list is empty, and an older copy does not
     * name anybody in its place. Without a stored list it is empty as well, so
     * a refused facility copy or a removed person leaves nobody nameable until
     * a fetch succeeds.
     *
     * A device updated from a version without the shared row holds only the
     * copies it wrote then. Until the next copy is stored, their lists stand in
     * (`_earlierRoster`).
     */
    async function _currentRoster() {
        const stored = await _storedRoster();
        if (stored) return _isExpired(stored.expiresAt) ? { users: [], generatedAt: null } : stored;
        if (await _keepsSharedRoster()) return { users: [], generatedAt: null };
        return _earlierRoster();
    }

    // A row the current key cannot open, the mark, or a facility copy with the
    // plaintext server time: this device keeps the shared row.
    async function _keepsSharedRoster() {
        if (await db.meta.get(SHARED_ROSTER_KEY)) return true;
        if (await db.facility.get(ROSTER_ROW_KEY)) return true;
        const facility = await db.facility.get(FACILITY_ROW_KEY);
        return Boolean(facility && Object.hasOwn(facility, "generatedAt"));
    }

    /*
     * Refs #3330: the list of a device written by a version without the shared
     * row. Every valid copy, of the facility and of each person, still carries
     * its own list; as that version did for each person, the youngest list by
     * server time counts, and at an equal time only the accounts all of these
     * lists name. A list whose time cannot be read only takes accounts away.
     *
     * `complete` is false when a copy could not be read only because no key
     * is loaded: its list is out of reach, not gone, and counts again with
     * the key. The answer then says nothing lasting about this device.
     */
    async function _earlierRoster() {
        const envelopes = [];
        const unread = { locked: false };
        const facility = await db.facility.get(FACILITY_ROW_KEY);
        if (facility) {
            try {
                const envelope = await _crypto().decryptPayload(facility.data, _aad("facility", FACILITY_ROW_KEY));
                if (!_isFacilitySchemaMismatch(envelope.schemaVersion)) envelopes.push(envelope);
            } catch (e) {
                // No key or another key: no list.
                if (_isTransientDecryptError(e)) unread.locked = true;
            }
        }
        for (const bundle of (await _validClientBundles(unread)).values()) envelopes.push(bundle.envelope);
        let youngest = null;
        const untimed = [];
        for (const envelope of envelopes) {
            if (!Array.isArray(envelope.assignable_users) || _isExpired(envelope.expiresAt)) continue;
            const at = _serverTimeMicros(envelope.generatedAt);
            if (at === null) {
                untimed.push(envelope);
            } else if (!youngest || at > youngest.at) {
                youngest = {
                    at: at, users: envelope.assignable_users, generatedAt: envelope.generatedAt, expiresAt: envelope.expiresAt,
                };
            } else if (at === youngest.at) {
                const listed = _roster(envelope.assignable_users);
                youngest.users = youngest.users.filter((user) => listed.has(String(user.pk)));
            }
        }
        if (!youngest && untimed.length) {
            youngest = { users: untimed[0].assignable_users, generatedAt: null, expiresAt: untimed[0].expiresAt };
        }
        if (!youngest) return { users: [], generatedAt: null, complete: !unread.locked };
        let users = youngest.users;
        for (const envelope of untimed) {
            const listed = _roster(envelope.assignable_users);
            users = users.filter((user) => listed.has(String(user.pk)));
        }
        return {
            users: users, generatedAt: youngest.generatedAt, expiresAt: youngest.expiresAt, complete: !unread.locked,
        };
    }

    /*
     * Refs #3330: before the copy of person `pk` goes from a device without
     * the shared row, the list its copies name now becomes the shared row.
     * Otherwise an older copy would name an account again that the younger
     * one hid. A tab that stored a list or refused the facility copy meanwhile
     * left the mark; then nothing is written.
     *
     * This only helps the copies that stay, and the removal never depends on
     * it: it does not reject, whatever fails. Nothing is stored
     *   - on a device without free storage, which can still delete;
     *   - while a copy cannot be read because no key is loaded, since a list
     *     taken from the readable part, or the mark alone, would outlast the
     *     lists the key opens again;
     *   - without any list to keep, or without a copy of the person.
     * In all of these the device stays as the earlier version left it and the
     * copies that stay name the accounts.
     */
    async function _keepEarlierRoster(pk) {
        try {
            if ((await _keepsSharedRoster()) || !(await db.clients.get(pk))) return;
            const earlier = await _earlierRoster();
            if (!earlier.complete || !earlier.expiresAt) return;
            const next = await _rosterRow(earlier.users, earlier.generatedAt, earlier.expiresAt);
            await db.transaction("rw", db.facility, db.meta, async () => {
                if (!(await db.meta.get(SHARED_ROSTER_KEY))) await _putRoster(next);
            });
        } catch (_e) {
            // Nothing kept; the removal runs all the same.
        }
    }

    /*
     * Save a full offline client bundle produced by the server:
     *   {client, cases, workitems, events, document_types, generated_at, ttl}
     *
     * Each subtree lands in its own Dexie table with the payload encrypted
     * under the session key. The `clients` row also stores the list of
     * document types and workitems in its `data` envelope, so reading a
     * client is a single decrypt even for rarely-visited records.
     *
     * Refs #3349: `request` is the marker from `beginClientRequest`. With a
     * marker, nothing is written once it is gone, and the result reports
     * `stored: false`; the stored marker is used up by the write. An answer
     * the server made before the stored copy is not written either; the
     * stored copy keeps its ETag.
     */
    async function saveClientBundle(bundle, etag = null, request = null) {
        const crypto = _crypto();
        const pk = bundle.client && bundle.client.pk;
        if (!pk) throw new Error("MalformedBundle");
        const now = Date.now();

        // Refs #1414: ALLE WebCrypto-`encrypt()`-Aufrufe VOR `db.transaction`.
        // Ein `await` auf ein Nicht-IDB-Promise (WebCrypto) innerhalb einer
        // Dexie-`rw`-Transaktion schliesst diese vorzeitig (stiller
        // Teil-Commit). Darum hier vorab ALLE Envelopes verschluesseln; die
        // Transaktion unten fuehrt ausschliesslich IDB-Operationen aus.
        const clientEnvelope = await crypto.encryptPayload({
            client: bundle.client,
            document_types: bundle.document_types || [],
            workitems: bundle.workitems || [],
            heldEvents: (bundle.events || []).filter((event) => event.active_legal_hold).map((event) => event.pk),
            heldCases: (bundle.cases || []).filter((record) => record.active_legal_hold).map((record) => record.pk),
            // Refs #1398 (P3): zuweisbare Nutzer:innen (Staff-Roster, nur
            // fuer Staff+ befuellt) fuers Offline-Create-Dropdown
            // ``assigned_to`` mitspeichern — sonst fehlt der Overlay-
            // Render-Pfad die Anzeigenamen und der Create-Replay koennte
            // niemanden zuweisen.
            assignable_users: bundle.assignable_users,
            generatedAt: bundle.generated_at,
            expiresAt: bundle.expires_at,
            ttl: bundle.ttl,
            schemaVersion: bundle.schema_version,
        }, _aad("clients", pk));

        const caseRows = [];
        for (const caseRec of bundle.cases || []) {
            caseRows.push({
                pk: caseRec.pk,
                clientPk: pk,
                lastSynced: now,
                data: await crypto.encryptPayload(caseRec, _aad("cases", caseRec.pk)),
            });
        }

        const eventRows = [];
        for (const event of bundle.events || []) {
            eventRows.push({
                pk: event.pk,
                clientPk: pk,
                // Refs #1476 (R9): occurred_at NICHT plaintext ablegen — steckt
                // im verschluesselten Envelope (`event.occurred_at`).
                localStatus: "clean",
                data: await crypto.encryptPayload(event, _aad("events", event.pk)),
            });
        }

        // Refs #1414: Remove-Altbestand + Survivor-Scan + alle Puts ATOMAR in
        // EINER `rw`-Transaktion. Bricht ein Write ab (Quota, Tab-Kill), rollt
        // Dexie die gesamte Transaktion zurueck — der alte Bundle-Stand bleibt
        // vollstaendig erhalten (kein Partial-Bundle, das `getOfflineClient`
        // faelschlich als „vollstaendig" rendert). Innerhalb der Transaktion
        // ausschliesslich IDB-Operationen (kein WebCrypto-`await`, s.o.).
        let survivingEdits = 0;
        let stored = true;
        // Refs #3330: the list of accounts of this copy for the shared row.
        const roster = _isSchemaMismatch(bundle.schema_version) ? null :
            await _narrowRoster(await _rosterRow(bundle.assignable_users, bundle.generated_at, bundle.expires_at));
        try {
            await db.transaction("rw", db.clients, db.cases, db.events, db.meta, db.facility, async () => {
                // Refs #3349: the copy was invalidated after the request started.
                if (request !== null && (!request.startsWith(_clientRequestPrefix(pk)) || !(await db.meta.get(request)))) {
                    stored = false;
                    return;
                }
                // Refs #3349: the server time of the copies decides, not the
                // order in which the answers arrive.
                const current = await db.clients.get(pk);
                const storedAt = _serverTimeMicros(current && current.generatedAt);
                const answerAt = _serverTimeMicros(bundle.generated_at);
                if (storedAt !== null && answerAt !== null && storedAt > answerAt) {
                    stored = false;
                    return;
                }
                if (request !== null) {
                    await db.meta.delete(request);
                    // Refs #3330: the module is on again (`_allowClients`).
                    await db.meta.delete(CLIENTS_REFUSED_KEY);
                }
                await _putRoster(roster);

                // Remove stale per-client state in case of a re-sync (Refs
                // #1353: Re-Take ist KEIN Sicherheits-Purge — ohne force
                // ueberleben unsynced Events dieses Klienten). Joint via
                // Dexie-Zone dieselbe Transaktion (nur IDB-Operationen).
                // Replacing the copy keeps other running requests valid (Refs #3349).
                await _removeClientRows(pk, false, false);

                // Refs #1353 (Ueberschreib-Falle): Nach dem non-force-Remove
                // koennen noch unsynced events-Rows dieses Klienten
                // existieren. Die Bundle-Schleife unten schreibt jedes Event
                // mit localStatus:"clean" — traefe sie eine ueberlebende
                // unsynced Row derselben pk, wuerde der lokale Edit durch die
                // Server-Version ueberschrieben und waere verloren. Deshalb
                // zuerst die pks der Ueberlebenden sammeln; die Bundle-Schleife
                // ueberspringt sie. Der Edit-Envelope traegt via
                // `expectedUpdatedAt` den Konflikt-Token — Replay/409 klaert
                // die Divergenz, nicht der Re-Take.
                const survivingUnsyncedPks = new Set(
                    (
                        await db.events
                            .where("clientPk")
                            .equals(pk)
                            .filter((e) => e.localStatus && e.localStatus !== "clean")
                            .toArray()
                    ).map((e) => e.pk)
                );
                survivingEdits = survivingUnsyncedPks.size;

                // Refs #1410 (a): den vom Server gelieferten Content-ETag
                // PLAINTEXT in der clients-Row ablegen (nicht in den
                // verschluesselten Envelope — er muss vor dem Decrypt als
                // ``If-None-Match`` sendbar sein; ein ETag ist wie ``pk``/
                // ``lastSynced`` keine PII, sondern ein Content-Hash). Nicht-
                // indiziertes Feld ⇒ kein Dexie-Version-Bump noetig. Fehlt der
                // ETag (Header nicht gesetzt), bleibt er ``null`` ⇒ die naechste
                // Revalidierung schickt kein If-None-Match und holt voll (200).
                //
                // A server record skipped below for an unsent edit is not
                // stored. The ETag then stays empty, so the next request
                // fetches the bundle in full and restores the record once the
                // edit is sent or discarded (Refs #3316).
                const skipsServerRecord = eventRows.some((row) => survivingUnsyncedPks.has(row.pk));
                // Refs #3349: the server time, plaintext like the ETag and not
                // indexed, so the next answer can be compared before a write.
                await db.clients.put({
                    pk: pk,
                    lastSynced: now,
                    data: clientEnvelope,
                    etag: skipsServerRecord ? null : etag || null,
                    generatedAt: typeof bundle.generated_at === "string" ? bundle.generated_at : null,
                });
                for (const row of caseRows) {
                    await db.cases.put(row);
                }
                for (const row of eventRows) {
                    if (survivingUnsyncedPks.has(row.pk)) continue;
                    await db.events.put(row);
                }
            });
            if (stored && request !== null) clientsRefusedByServer = false;
        } catch (e) {
            // Refs #1414: QuotaExceededError gesondert und SICHTBAR melden
            // (kein stilles Ueberspringen). Die Transaktion ist bereits
            // zurueckgerollt — der alte Bundle-Stand bleibt intakt. Als
            // stabilen Vertrag fuer die aufrufende Fehler-UI (M17-anschluss-
            // faehig) auf einen Error mit `name === "QuotaExceededError"`
            // normalisieren.
            if (_isQuotaError(e)) {
                const quotaErr = new Error("OfflineQuotaExceeded");
                quotaErr.name = "QuotaExceededError";
                throw quotaErr;
            }
            throw e;
        }

        // Refs #1351/#1385 (M8/Task 4): Re-Take-Rueckmeldung — wie viele
        // ungesyncte Aenderungen dieses Klienten den (Re-)Sync ueberlebt
        // haben (Anzeige "<N> lokale Aenderungen beibehalten" im Aufrufer).
        return { survivingEdits: survivingEdits, stored: stored };
    }

    /*
     * Refs #1111: Bring a decrypted `events`-row into one canonical shape the
     * offline viewer can render, regardless of whether it is a CLEAN bundle
     * event or an offline EDIT envelope written by `offline-edit.js`.
     *
     * A clean record's `data` is the full serialized event (carries its own
     * `pk`/`occurred_at`/`document_type_name`/`data_fields`). A modified or
     * conflict record's `data` is the edit envelope (`formData`,
     * `expectedUpdatedAt`, `documentTypeName`, `documentTypePk`, `occurredAt`)
     * — markEventModified overwrites the clean record, so we reconstruct the
     * display/edit fields from the envelope here instead of leaving the row
     * with undefined date/type/values.
     */
    function normalizeOfflineEventRecord(r) {
        const data = r.data || {};
        const localStatus = r.localStatus || "clean";
        if (data.pk) {
            // Clean serialized event — pass through, only attach status.
            return { ...data, localStatus: localStatus };
        }
        // Edit envelope (modified/conflict) — map back to the canonical event
        // keys the read template + edit form expect.
        return {
            pk: r.pk,
            // Refs #1476 (R9): occurredAt kommt aus dem verschluesselten
            // Envelope, nicht mehr aus dem (entfernten) Plaintext-Row-Feld.
            occurred_at: data.occurredAt || "",
            document_type_name: data.documentTypeName || "",
            document_type_pk: data.documentTypePk || "",
            // Refs #1111: Datei-Marker (display-only) wieder einmischen, damit der
            // "Datei vorhanden"-Hinweis nicht verschwindet, solange der Edit pending
            // ist. formData enthaelt keine FILE-Felder (nicht offline-editierbar).
            data_fields: Object.assign({}, data.formData || {}, data.fileMarkers || {}),
            updated_at: data.expectedUpdatedAt || "",
            // Refs #2798: Recording time for the feed order. A copy of the
            // server's created_at, or the save time of an entry that was
            // created offline (envelopes written before the copy existed fall
            // back to the last save of a new entry).
            created_at: data.createdAt || (localStatus === "new" && data.lastEditedAt ? new Date(data.lastEditedAt).toISOString() : ""),
            localStatus: localStatus,
            // Refs #1351/#1385 (M8/Task 4): deadReason aus dem Envelope
            // durchreichen — der Offline-Viewer braucht ihn fuers dead-Badge
            // (deadReason-Mapping ueber data-*-Texte, siehe
            // offline-client-view.js).
            deadReason: data.deadReason || "",
            // Refs #2720: Server edit permission kept in the envelope and the
            // dead-letter detail, so a background-rejected edit of an existing
            // event can be offered for correction on the person's view. Only
            // dead entries carry it on: an edit that was already sent stays as a
            // finished envelope holding the token from before its own save, so
            // editing it again would raise a conflict with itself.
            can_edit: localStatus === "dead" && data.canEdit === true,
            was_new: data.wasNew === true,
            // Refs #3316: the values stay the person's own draft after the edit was
            // sent (status "clean"), until a bundle replaces the record.
            is_local_copy: true,
            // Refs #3374: fields whose stored value this device never had.
            unknown_fields: data.unknownFields || [],
            // Refs #3386: the types the draft was entered in, by slug.
            field_types: data.fieldTypes || {},
            last_error: data.lastError || "",
        };
    }

    function _eventProtection(envelope, cases = []) {
        const heldCases = envelope.heldCases ?? cases.filter(row => row.data.active_legal_hold === true).map(row => row.pk);
        return {
            events: new Set(envelope.heldEvents || []),
            cases: new Set(heldCases),
        };
    }

    function _eventWithProtection(row, protection) {
        const event = normalizeOfflineEventRecord(row);
        // A new local contact has no server ID yet. Its case, if present,
        // supplies the last known hold. Standalone contacts remain independent.
        if (protection && (protection.events.has(event.pk) || protection.cases.has(row.data?.casePk))) {
            event.active_legal_hold = true;
            event.can_edit = false;
        }
        return event;
    }

    /*
     * Refs #2798: Same order as the online feed. The minute shown on the card
     * decides first (newest first), the recording time breaks ties inside one
     * minute (last recorded first). Contact times come from the form at minute
     * precision, so several contacts share a minute; a back-dated contact keeps
     * its contact time. Unparseable values sort last, and the primary key keeps
     * the order stable when nothing else tells two entries apart.
     */
    function _feedTime(value) {
        const t = Date.parse(value || "");
        return Number.isNaN(t) ? -Infinity : t;
    }

    function compareFeedEvents(a, b) {
        const minuteA = Math.floor(_feedTime(a.occurred_at) / 60000);
        const minuteB = Math.floor(_feedTime(b.occurred_at) / 60000);
        if (minuteA !== minuteB) return minuteA < minuteB ? 1 : -1;
        const recordedA = _feedTime(a.created_at);
        const recordedB = _feedTime(b.created_at);
        if (recordedA !== recordedB) return recordedA < recordedB ? 1 : -1;
        return String(a.pk || "").localeCompare(String(b.pk || ""));
    }

    /*
     * Refs #1398 (P3): Record-Diskriminator fuer den WorkItem-Track (Spiegel
     * von ``_isWorkItemRecord`` in offline-edit.js — der `kind`-Marker liegt IM
     * verschluesselten ``data``, nie top-level). WorkItem-Records teilen sich
     * die ``events``-Tabelle mit Events; ``getOfflineClient`` muss sie darum
     * beim Rendern trennen: nur echte Events gehen durch
     * ``normalizeOfflineEventRecord``, WorkItems bilden ein eigenes Overlay
     * ueber die Bundle-``workitems``.
     */
    function _isWorkItemRow(r) {
        return Boolean(r && r.data && r.data.kind === "workitem");
    }

    // The replay stores field names with error codes; "{}" names nothing to correct.
    function _namesFields(lastError) {
        try {
            const fields = JSON.parse(lastError);
            return fields !== null && typeof fields === "object" && Object.keys(fields).length > 0;
        } catch (_e) {
            return false;
        }
    }

    /*
     * Refs #1398 (P3): Einen dekryptierten WorkItem-``events``-Record in die
     * kanonische WorkItem-Anzeige-Form bringen (Spiegel von
     * ``normalizeOfflineEventRecord`` fuer den WorkItem-Track).
     *
     * Der Record traegt IMMER ein Edit-Envelope (``data.formData`` mit den
     * WorkItemForm-Feldnamen + ``expectedUpdatedAt``) — anders als Events gibt
     * es keinen CLEAN-Bundle-Record in dieser Tabelle (WorkItems liegen im
     * clients-Envelope). Wir mappen die Formularfelder zurueck auf die
     * Bundle-Feldnamen (``assigned_to`` → ``assigned_to_pk``), damit
     * Overlay-Merge und Edit-Prefill dieselbe Form sehen wie ein Bundle-WorkItem.
     */
    function normalizeOfflineWorkItemRecord(r) {
        const data = r.data || {};
        const fd = data.formData || {};
        const wasNew = r.localStatus === "new" || data.wasNew === true;
        // Refs #3350: a refused new task can be corrected if the refusal names a field.
        const correctable = wasNew
            ? r.localStatus === "dead" && data.deadReason === "invalid" && _namesFields(data.lastError)
            : data.canEdit === true;
        return {
            pk: r.pk,
            title: fd.title || "",
            status: data.status || "open",
            completed_at: data.completedAt || null,
            priority: fd.priority || "normal",
            item_type: fd.item_type || "task",
            due_date: fd.due_date || "",
            // Not named by a draft from before the time existed (Refs #3179, #3374).
            due_time: fd.due_time,
            remind_at: fd.remind_at || "",
            recurrence: fd.recurrence || "none",
            assigned_to_pk: fd.assigned_to || "",
            updated_at: data.expectedUpdatedAt || "",
            localStatus: r.localStatus || "clean",
            can_edit: correctable,
            was_new: wasNew,
            // Type and additional fields of a task the server does not know yet.
            draft: wasNew ? fd : null,
            deadReason: data.deadReason || "",
            // Refs #2720: rejected field names + codes for the correction form.
            last_error: data.lastError || "",
        };
    }

    /*
     * Refs #3316: whether the facility may name a task's assignee. The
     * server's marker decides for the assignee the server copy itself names;
     * any other assignee counts only while the server's current roster names
     * it. Without that evidence no assignee id finds the task.
     */
    function _assigneeVisible(assigneePk, serverTask, roster, rosterIsNewer = false) {
        const assignee = String(assigneePk || "");
        if (!assignee) return true;
        if (
            serverTask &&
            assignee === String(serverTask.assigned_to_pk || "") &&
            typeof serverTask.assigned_to_visible === "boolean"
        ) {
            // Refs #3330: the marker holds as of its copy; a younger list of
            // accounts can take it back, never give it.
            return serverTask.assigned_to_visible && (!rosterIsNewer || roster.has(assignee));
        }
        return roster.has(assignee);
    }

    function _roster(users) {
        return new Set(Array.isArray(users) ? users.map((user) => String(user.pk)) : []);
    }

    function _workItemsHeld(envelope) {
        // Previous snapshots carry the same hold on any bundled task.
        return envelope.client?.workitems_held ?? Boolean(
            envelope.workitems?.some(item => item.active_legal_hold === true)
        );
    }

    /*
     * Refs #1398 (P3): Die Bundle-``workitems`` mit den offline erfassten
     * WorkItem-Records ueberlagern — analog zum Event-Overlay:
     *   - modified/conflict/dead ueber einen bestehenden Bundle-WorkItem:
     *     editierbare Felder aus dem Envelope ziehen, nicht editierbare
     *     Bundle-Felder (``status``/``can_edit``) bewahren, ``localStatus`` setzen;
     *   - offline NEU angelegte WorkItems (kein Bundle-Pendant): als neue Zeile
     *     mit ``localStatus:"new"`` VORNE einreihen (erscheinen sofort).
     */
    function _mergeWorkItemOverlay(envelope, workitemRows, roster) {
        const bundleWorkitems = envelope.workitems;
        const held = _workItemsHeld(envelope);
        // Refs #3330: the shared list of accounts (`_currentRoster`) names the
        // assignees; an empty list still counts (Refs #3316). It is younger than
        // this copy unless this copy wrote it.
        const nameable = _roster(roster.users);
        const ownAt = _serverTimeMicros(envelope.generatedAt);
        const rosterAt = _serverTimeMicros(roster.generatedAt);
        const newer = ownAt === null || rosterAt === null || rosterAt > ownAt;
        const overlay = new Map();
        for (const row of workitemRows) {
            overlay.set(row.pk, normalizeOfflineWorkItemRecord(row));
        }
        const merged = (bundleWorkitems || []).map((wi) => {
            const ov = overlay.get(wi.pk);
            if (!ov) {
                return Object.assign({}, wi, {
                    assigned_to_visible: _assigneeVisible(wi.assigned_to_pk, wi, nameable, newer),
                    localStatus: "clean",
                });
            }
            overlay.delete(wi.pk);
            return Object.assign({}, wi, {
                title: ov.title,
                priority: ov.priority,
                item_type: ov.item_type,
                due_date: ov.due_date,
                due_time: ov.due_time ?? wi.due_time,
                remind_at: ov.remind_at,
                recurrence: ov.recurrence,
                assigned_to_pk: ov.assigned_to_pk,
                // An unchanged assignee keeps the server's marker. A different one
                // counts as visible only while the current roster names it: the
                // local edit may keep a hidden assignee the server has since
                // replaced (Refs #3316).
                assigned_to_visible: _assigneeVisible(ov.assigned_to_pk, wi, nameable, newer),
                updated_at: ov.updated_at || wi.updated_at,
                localStatus: ov.localStatus,
                deadReason: ov.deadReason,
                last_error: ov.last_error,
            });
        });
        // Uebrig gebliebene Overlays = offline neu angelegte WorkItems ohne
        // Bundle-Pendant. Ersteller:in darf sie editieren (``can_edit:true``),
        // Status defaultet auf "open". Also a local edit of a task the server
        // no longer lists: its assignee follows the roster (Refs #3316).
        const created = Array.from(overlay.values()).map((ov) =>
            Object.assign({}, ov, {
                assigned_to_visible: _assigneeVisible(ov.assigned_to_pk, null, nameable),
                status: "open",
                active_legal_hold: held,
                can_edit: !held && (ov.localStatus === "new" || ov.can_edit),
            })
        );
        return created.concat(merged);
    }

    // The server switched the people module off (HTTP 404 with
    // X-Offline-Module-Disabled). The mark lives in the `meta` table, so every
    // tab of the device hides the persons, not only the tab that heard it; the
    // next stored facility copy removes it, and so does a person answer to a
    // request started after the mark (`_allowClients`). On a device too full
    // to write the mark, the tab that heard it keeps it in memory.
    const CLIENTS_REFUSED_KEY = "clientsRefused";
    let clientsRefusedByServer = false;

    function clientsAllowed(facility) {
        return !facility?.navigation?.client_modules || Boolean(facility.features?.includes("clients"));
    }

    async function allowsCachedClients() {
        if (clientsRefusedByServer || (await db.meta.get(CLIENTS_REFUSED_KEY))) return false;
        return clientsAllowed(await getOfflineFacility({ policyOnly: true }));
    }

    async function _refuseClients() {
        clientsRefusedByServer = true;
        try {
            // Answers to person requests started before tell nothing about the module now.
            await db.meta.where("key").startsWith(CLIENT_REQUEST_PREFIX)
                .filter((row) => !row.key.startsWith(_clientRequestPrefix(FACILITY_REQUEST)))
                .delete();
            await db.meta.put({ key: CLIENTS_REFUSED_KEY, value: true });
            clientsRefusedByServer = false;
        } catch (_e) {
            // Full device: this tab keeps the mark in memory.
        }
    }

    // Refs #3330: the server answered a person request started after the mark,
    // so the module is on again (`saveClientBundle` for a new copy).
    async function _allowClients(request) {
        if (request === null) return;
        try {
            const allowed = await db.transaction("rw", db.meta, async () => {
                if (!(await db.meta.get(request))) return false;
                await db.meta.delete(CLIENTS_REFUSED_KEY);
                return true;
            });
            if (allowed) clientsRefusedByServer = false;
        } catch (_e) {
            // The mark stays until the next answer.
        }
    }

    async function getOfflineClient(pk, includeStatus = false) {
        if (!(await allowsCachedClients())) return includeStatus ? {unavailableReason: "module_disabled"} : null;
        const crypto = _crypto();
        const row = await db.clients.get(pk);
        if (!row) return null;
        let envelope;
        try {
            envelope = await crypto.decryptPayload(row.data, _aad("clients", row.pk));
        } catch (e) {
            if (_isTransientDecryptError(e)) {
                // Refs #1352: kein Schluessel geladen — Row behalten, nur
                // null liefern (Idle-Lock #1324 statt Loeschentscheidung).
                return includeStatus ? {unavailableReason: "locked"} : null;
            }
            // Permanent unentschluesselbar -> restloser F-03-Purge wie in
            // purgeExpiredBundles, sonst blieben cases dieses Klienten als
            // verwaiste Chiffrate liegen (die pk wird ohne clients-Row nie
            // wieder besucht) (#576/F-03, Refs #1352).
            await removeUnreadableClient(row);
            return null;
        }

        // F-05 (#1425, ADR-022): ein Bundle mit veralteter/fehlender
        // `schemaVersion` (nicht-abwaertskompatibler Layout-Wechsel) darf
        // ebenfalls nicht gerendert werden. Gleiches Muster wie das
        // TTL-Gate direkt darunter — OHNE force (Refs #1353): nur der
        // Server-Spiegel faellt weg, unsynced Events dieses Klienten
        // bleiben erhalten. "Re-Fetch anstoßen" (Akzeptanzkriterium) ist
        // hier bewusst kein neuer Mechanismus: der naechste Online-Kontakt
        // (revalidateCachedClients) bzw. ein erneutes "Offline mitnehmen"
        // schreibt ohnehin ein frisches Bundle mit aktueller Version.
        if (_isSchemaMismatch(envelope.schemaVersion)) {
            // A running request brings the current version (Refs #3349), but
            // must not restore an expired copy (Refs #3358).
            await removeOfflineClient(pk, { invalidate: _isExpired(envelope.expiresAt), expected: row });
            return null;
        }

        // F-04/F-10 (#1110): Ein abgelaufener Bundle darf NICHT mehr gerendert
        // werden (veraltetes/anonymisiertes PII). Beim Lesen verwerfen — OHNE
        // force (Refs #1353): der Server-Spiegel (clients/cases/clean-events)
        // faellt weg, unsynced Events dieses Klienten bleiben erhalten und
        // sind hier bewusst NICHT Teil von "so tun, als sei nichts gecacht".
        if (_isExpired(envelope.expiresAt)) {
            await removeOfflineClient(pk, { expected: row });
            return includeStatus ? {unavailableReason: "expired"} : null;
        }

        const cases = await listDecrypted("cases", (r) => r.clientPk === pk);
        const allRows = await listDecrypted("events", (r) => r.clientPk === pk);
        // Refs #1398 (P3): WorkItem-Records aus der Event-Liste heraustrennen —
        // sonst rendert normalizeOfflineEventRecord sie als (kaputte) Events.
        const eventRows = allRows.filter((r) => !_isWorkItemRow(r));
        const workitemRows = allRows.filter((r) => _isWorkItemRow(r));
        const protection = _eventProtection(envelope, cases);
        const roster = await _currentRoster();

        return {
            pk: pk,
            lastSynced: row.lastSynced,
            client: envelope.client,
            documentTypes: envelope.document_types,
            workitemsHeld: _workItemsHeld(envelope),
            // Refs #1398 (P3): Bundle-WorkItems mit dem Offline-Overlay (neu +
            // modifiziert/conflict/dead) zusammenfuehren, inkl. localStatus fuer
            // die Status-Badges.
            workitems: _mergeWorkItemOverlay(envelope, workitemRows, roster),
            // Refs #1398 (P3): zuweisbare Nutzer:innen fuers Create-Dropdown,
            // from the shared list of accounts (Refs #3330).
            assignableUsers: roster.users,
            generatedAt: envelope.generatedAt,
            expiresAt: envelope.expiresAt,
            ttl: envelope.ttl,
            schemaVersion: envelope.schemaVersion,
            cases: cases.map((r) => r.data),
            // Surface the indexed `localStatus` alongside the decrypted
            // payload so the offline-detail template can badge unsynced
            // or conflicting edits without another IndexedDB round-trip.
            events: eventRows
                .map((r) => _eventWithProtection(r, protection))
                .sort(compareFeedEvents),
        };
    }

    // Refs #2983: the order of the online person list, German rules with
    // numbers by value (ICU collation de_natural, locale de-u-kn, migration
    // 0254); code points where the collator sees two names as equal, like
    // PostgreSQL's deterministic collation. Same collator in
    // offline-client-list.js.
    const PERSON_ORDER = new Intl.Collator("de", { numeric: true });

    function comparePseudonyms(left, right) {
        const order = PERSON_ORDER.compare(left, right);
        if (order || left === right) return order;
        const a = Array.from(left);
        const b = Array.from(right);
        for (let i = 0; i < Math.min(a.length, b.length); i++) {
            const difference = a[i].codePointAt(0) - b[i].codePointAt(0);
            if (difference) return difference;
        }
        return a.length - b.length;
    }

    async function listOfflineClients() {
        if (!(await allowsCachedClients())) return [];
        // Return a thin list (pk + lastSynced) without decrypting every
        // bundle — the detail view decrypts on demand.
        const rows = await db.clients.toArray();
        return rows.map((r) => ({ pk: r.pk, lastSynced: r.lastSynced }));
    }

    /*
     * Refs #1321: Anzeige-Liste fuer den Offline-Arbeitsplatz. Pseudonym und
     * `expiresAt` stecken im verschluesselten clients-Envelope, daher wird
     * dieser pro Zeile EINMAL entschluesselt (die schwereren cases/events
     * bleiben ungelesen). Abgelaufene Bundles (TTL) werden uebersprungen; ein
     * Decrypt-Fehler (kein/falscher Schluessel nach Idle-Wipe/Re-Login) laesst
     * die Zeile still aus — die Home zeigt dann ihren "bitte neu anmelden"-
     * Zustand. Bewusst read-only: kein Purge als Render-Seiteneffekt (das
     * uebernehmen getOfflineClient beim Lesen und der online-Re-Validate).
     */
    async function listOfflineClientsDetailed() {
        if (!(await allowsCachedClients())) return [];
        const crypto = _crypto();
        const rows = await db.clients.toArray();
        const out = [];
        for (const row of rows) {
            let envelope;
            try {
                envelope = await crypto.decryptPayload(row.data, _aad("clients", row.pk));
            } catch (_e) {
                continue;
            }
            // F-05 (#1425, ADR-022): List-Gate analog zum getOfflineClient-Gate
            // oben -- bewusst read-only (kein Purge als Render-Seiteneffekt,
            // wie schon beim TTL-Ausschluss darunter): ein Bundle mit
            // veralteter/fehlender schemaVersion wird nur nicht gelistet, der
            // tatsaechliche Purge passiert beim naechsten getOfflineClient-Read
            // bzw. der naechsten Online-Revalidierung.
            if (_isSchemaMismatch(envelope.schemaVersion)) continue;
            if (_isExpired(envelope.expiresAt)) continue;
            const client = envelope.client || {};
            out.push({
                pk: row.pk,
                pseudonym: client.pseudonym || "",
                active_legal_hold: client.active_legal_hold === true,
                workitems_held: _workItemsHeld(envelope),
                can_create_workitem: client.can_create_workitem,
                // Refs #1520/#1499: Kontaktstufe fuer den Person-Picker-
                // Vorfilter der Offline-Create-Shell durchreichen (Server
                // liefert `contact_stage` bereits im Klient-Bundle) — DocTypes
                // mit `min_contact_stage` sind bei "ohne Person"/anonym nicht
                // waehlbar.
                contactStage: client.contact_stage || "",
                lastSynced: row.lastSynced,
                expiresAt: envelope.expiresAt || "",
                // Refs #1530/#1499: additive Felder fuer die Offline-
                // Personenliste (#1499) -- reine Passthroughs aus dem
                // Server-Bundle (offline.py `client`-Dict), keine
                // eigene Ableitung/Formatierung hier. Bestehende Konsumenten
                // (offline-home.js, offline-create.js) lesen weiterhin nur
                // die Felder oben; diese sind rein additiv.
                ageCluster: client.age_cluster || "",
                ageClusterDisplay: client.age_cluster_display || "",
                contactStageDisplay: client.contact_stage_display || "",
                // server-seitig cutoff-frei berechnet, ISO-8601-String
                // oder null (kontaktloser Klient) -- null bewusst NICHT auf
                // "" gemappt (JSON-clean Unterscheidung "kein Kontakt" vs.
                // "unbekannt" bleibt fuer die Personenliste erhalten).
                lastContact: client.last_contact != null ? client.last_contact : null,
                // Default true, falls ein Alt-Bundle das Feld (noch) nicht
                // gesetzt hat -- das Schema-Gate oben laesst nur v2-Bundles
                // durch, die is_active immer setzen; die Absicherung ist
                // defensiv, nicht der Regelfall.
                isActive: client.is_active !== false,
            });
        }
        out.sort((a, b) => comparePseudonyms(a.pseudonym || "", b.pseudonym || ""));
        return out;
    }

    /*
     * W3 (#1499): Gemeinsame Basis fuer die aggregierten Reader
     * (`listOfflineEventsAggregated`/`listOfflineWorkItemsAggregated`).
     * Entschluesselt jede `clients`-Row EINMAL und liefert nur GUELTIGE (nicht
     * abgelaufene, schema-konforme) Bundles als Map `pk -> {pseudonym, envelope}`.
     * Spiegelt exakt das read-only List-Gate aus `listOfflineClientsDetailed`
     * (kein Purge als Render-Seiteneffekt) — der tatsaechliche Purge bleibt bei
     * `getOfflineClient`/Re-Validierung. Ein Decrypt-Fehler (Idle-Lock/Re-Login)
     * laesst die Zeile still aus.
     */
    async function _validClientBundles(unread = null) {
        const crypto = _crypto();
        const rows = await db.clients.toArray();
        const map = new Map();
        for (const row of rows) {
            let envelope;
            try {
                envelope = await crypto.decryptPayload(row.data, _aad("clients", row.pk));
            } catch (e) {
                // Refs #3330: `unread.locked` tells a caller that a copy is
                // only out of reach until a key is loaded.
                if (unread && _isTransientDecryptError(e)) unread.locked = true;
                continue;
            }
            if (_isSchemaMismatch(envelope.schemaVersion)) continue;
            if (_isExpired(envelope.expiresAt)) continue;
            map.set(row.pk, {
                pseudonym: (envelope.client || {}).pseudonym || "",
                envelope: envelope,
                protection: _eventProtection(envelope),
            });
        }
        return map;
    }

    // Refs #1353: die vier "unsynced"-Status, die Bundle-Ablauf ueberleben.
    // Refs #1838 (Konsolidierung, Integrator-Auflage): identische Menge wie
    // _UNSYNCED_EVENT_STATUS in offline-db.js — dort ist die eine Quelle,
    // geteilt ueber den internen Kanal (vorher zwei driftfaehige Kopien).
    const _UNSYNCED_STATUSES = _UNSYNCED_EVENT_STATUS;

    /*
     * W3-A (#1539/#1499): Chronologische "lokale Chronik" fuer die
     * Zeitstrom-Offline-Shell (`/`). Aggregiert Events ueber ALLE offline
     * mitgenommenen Personen hinweg PLUS personlose (anonyme) Offline-Eintraege
     * — jede `events`-Row EINMAL entschluesselt (via `listDecrypted`, das
     * Transient-/Permanent-Decrypt-Fehler bereits korrekt behandelt),
     * WorkItem-Rows heraus-gefiltert.
     *
     * Gate (spiegelt `getOfflineClient`/`listOfflineClientsDetailed`, read-only):
     *   - CLEAN Events (Server-Spiegel) erscheinen NUR, solange ihr Bundle
     *     gueltig ist (nicht abgelaufen, schema-konform) — sonst waere es
     *     veraltetes/anonymisiertes PII (F-04/F-10). Kein Purge hier; die Row
     *     wird nur ausgelassen.
     *   - UNSYNCED Events (modified/new/conflict/dead) erscheinen IMMER — sie
     *     ueberleben Bundle-Ablauf laut Kern-Invariante (S1) und sind die
     *     eigentliche lokale Arbeit. Personlose (`clientPk===""`) Eintraege sind
     *     stets unsynced-new und werden als anonym markiert (ohne Pseudonym).
     *
     * Order as in the online feed: shown minute descending, then recording time (Refs #2798).
     */
    async function listOfflineEventsAggregated() {
        const allowPeople = await allowsCachedClients();
        const bundles = allowPeople ? await _validClientBundles() : new Map();
        const rows = await listDecrypted("events", (r) => !_isWorkItemRow(r));
        const previousCases = new Map();
        const out = [];
        for (const r of rows) {
            const clientPk = r.clientPk || "";
            if (clientPk && !allowPeople) continue;
            const isUnsynced = _UNSYNCED_STATUSES.indexOf(r.localStatus) !== -1;
            // Stale CLEAN Event eines abgelaufenen/entfernten Bundles: auslassen.
            if (!isUnsynced && clientPk && !bundles.has(clientPk)) continue;
            const bundle = bundles.get(clientPk);
            const casePk = r.data?.casePk;
            if (bundle && bundle.envelope.heldCases == null && casePk) {
                // Earlier v4 snapshots kept case holds in the individual case rows.
                if (!previousCases.has(casePk)) previousCases.set(casePk, await getDecrypted("cases", casePk));
                const record = previousCases.get(casePk);
                if (record?.clientPk === clientPk && record.data.active_legal_hold === true) {
                    bundle.protection.cases.add(casePk);
                }
            }
            const ev = _eventWithProtection(r, bundle?.protection);
            ev.clientPk = clientPk;
            ev.isAnonymous = !clientPk;
            ev.pseudonym =
                clientPk && bundles.has(clientPk) ? bundles.get(clientPk).pseudonym : "";
            out.push(ev);
        }
        out.sort(compareFeedEvents);
        return out;
    }

    /*
     * W3-B (#1540/#1499): Aggregierte "lokale Aufgaben"-Sicht fuer die
     * WorkItem-Offline-Shell (`/workitems/`). Fuehrt die Bundle-`workitems` JEDER
     * gueltigen offline mitgenommenen Person mit ihren Offline-Overlays
     * (neu/modified/conflict/dead) zusammen — Semantik `_mergeWorkItemOverlay`,
     * das bislang nur per-Client in `getOfflineClient` lief — und ergaenzt
     * personlose (standalone/anonyme) Offline-WorkItems.
     *
     * Gate wie bei den Events: nur gueltige Bundles liefern ihre `workitems`;
     * unsynced WorkItem-Rows eines abgelaufenen/entfernten Bundles ueberleben
     * (orphaned) und erscheinen ohne Pseudonym. Read-only (kein Purge).
     */
    async function listOfflineWorkItemsAggregated() {
        // Personless and orphaned tasks name their assignee by the shared list of
        // accounts; without one no assignee counts as visible (Refs #3316, #3330).
        const roster = await _currentRoster();
        const facilityRoster = _roster(roster.users);
        const allowPeople = await allowsCachedClients();
        const bundles = allowPeople ? await _validClientBundles() : new Map();
        const wiRows = await listDecrypted("events", (r) => _isWorkItemRow(r));
        const byClient = new Map();
        const standalone = [];
        for (const r of wiRows) {
            const clientPk = r.clientPk || "";
            if (!clientPk) {
                standalone.push(r);
                continue;
            }
            if (!allowPeople) continue;
            if (!byClient.has(clientPk)) byClient.set(clientPk, []);
            byClient.get(clientPk).push(r);
        }
        const out = [];
        for (const [clientPk, meta] of bundles) {
            const merged = _mergeWorkItemOverlay(meta.envelope, byClient.get(clientPk) || [], roster);
            for (const wi of merged) {
                out.push(
                    Object.assign({}, wi, {
                        clientPk: clientPk,
                        pseudonym: meta.pseudonym,
                        isAnonymous: false,
                    })
                );
            }
            byClient.delete(clientPk);
        }
        // Personlose (anonyme) Offline-WorkItems: nie ein Bundle-Pendant.
        for (const r of standalone) {
            const wi = normalizeOfflineWorkItemRecord(r);
            out.push(
                Object.assign({}, wi, {
                    assigned_to_visible: _assigneeVisible(wi.assigned_to_pk, null, facilityRoster),
                    status: wi.status || "open",
                    can_edit: wi.localStatus === "new" || wi.can_edit,
                    clientPk: "",
                    pseudonym: "",
                    isAnonymous: true,
                })
            );
        }
        // Orphaned: unsynced WorkItem-Rows, deren Bundle abgelaufen/entfernt ist,
        // ueberleben laut S1-Invariante und bleiben sichtbar (ohne Pseudonym).
        for (const [clientPk, rows] of byClient) {
            for (const r of rows) {
                const wi = normalizeOfflineWorkItemRecord(r);
                out.push(
                    Object.assign({}, wi, {
                        assigned_to_visible: _assigneeVisible(wi.assigned_to_pk, null, facilityRoster),
                        status: wi.status || "open",
                        can_edit: wi.localStatus === "new" || wi.can_edit,
                        clientPk: clientPk,
                        pseudonym: "",
                        isAnonymous: false,
                    })
                );
            }
        }
        await _mergeQueuedWorkItemStatuses(out);
        return out;
    }

    async function _mergeQueuedWorkItemStatuses(workitems) {
        const byPk = new Map(workitems.map(task => [task.pk, task]));
        const patterns = window.URL_PATTERNS;
        if (!patterns || !byPk.size) return;
        for (const queued of await _waitingRequests()) {
            if (!patterns.matchesPath(patterns.WORKITEM_STATUS, queued.url)) continue;
            const pk = new URL(queued.url, window.location.origin).pathname.split("/")[3].toLowerCase();
            const task = byPk.get(pk);
            if (!task) continue;
            task.statusChange = true;
            if (queued.localStatus === "conflict" || queued.localStatus === "dead") continue;
            const request = await getDecrypted("queue", queued.id);
            const body = new URLSearchParams(request?.data?.body || "");
            const status = body.get("status");
            if (body.get("expected_updated_at") !== task.updated_at ||
                !["open", "in_progress", "done", "dismissed"].includes(status)) continue;
            task.status = status;
            task.completed_at = ["done", "dismissed"].includes(status) ? queued.createdAt : null;
        }
    }

    /*
     * Refs #1353: Invariante — Rows mit `localStatus` in
     * {modified, new, conflict, dead} ("unsynced") loescht NUR: (1) eine
     * explizite Nutzeraktion (P1/M8), (2) der Security-Purge bei
     * Rechteentzug/Loeschung (`revalidateCachedClient` bei 404/410,
     * F-10/#1110), (3) `purgeAll` (Logout). TTL-Ablauf und Re-Take gehoeren
     * NICHT dazu, eine mit 404/410 abgelehnte Mitnahme ebenso wenig
     * (`removeRefusedClient`, Refs #3358). Endet der Schluessel, bleibt ein
     * Hinweis ohne Inhalt (`removeUnreadableClient`, Refs #3361).
     *
     * Ohne `{force: true}` (Default) loescht diese Funktion daher nur die
     * `clients`-Row, alle `cases` des Klienten und NUR jene `events` mit
     * `localStatus === "clean"` (bzw. fehlendem `localStatus` bei
     * Altdaten) — unsynced Events bleiben erhalten. Mit `{force: true}`
     * gilt weiterhin das alte Verhalten: restlos alles weg, fuer die drei
     * oben genannten erlaubten Loeschgruende.
     *
     * Refs #3349: one transaction, which by default also deletes the request
     * markers of the person, so no answer requested before is stored.
     * `invalidate: false` keeps them where the copy only has an old layout.
     * With `expected` (a clients row read before), nothing is removed unless
     * the stored row is still that one.
     *
     * Refs #3361: `ownOnly` restricts `force` to the entries proven to be own
     * to `account`, the mark of the account the refusal was asked for (`null`
     * without a key). Unsent entries of another account, or of nobody known,
     * wait for their own sign-in and their own answer (`_mayRemove` in
     * offline-db.js).
     */
    async function removeOfflineClient(pk, opts) {
        await _keepEarlierRoster(pk);
        const force = !!(opts && opts.force);
        let kept = () => false;
        if (force && opts.ownOnly) {
            // Whose an entry is decides the key, not the mark stored at it. An
            // entry stored since this look was not judged and stays as well.
            const rows = await db.events.where("clientPk").equals(pk).toArray();
            const removable = await _removable("events", rows, opts.account);
            kept = (row) => !removable(row);
        }
        const invalidate = !(opts && opts.invalidate === false);
        const expected = opts && opts.expected;
        const tables = [db.clients, db.cases, db.events];
        if (invalidate) tables.push(db.meta);
        await db.transaction("rw", tables, async () => {
            if (expected) {
                const current = await db.clients.get(pk);
                if (!current || JSON.stringify(current.data) !== JSON.stringify(expected.data)) return;
            }
            await _removeClientRows(pk, force, invalidate, kept);
        });
    }

    /*
     * Refs #3361: the current key does not open this copy. Reading an unsent
     * entry of the person once more decides about it: if its key has ended, a
     * notice without content replaces it, which no longer belongs to the
     * person. Any other entry stays, above all one of another account. A copy
     * stored again while this one was decrypted stays, too (Refs #3349).
     */
    async function removeUnreadableClient(row) {
        const unsent = await db.events
            .where("clientPk")
            .equals(row.pk)
            .filter((event) => _UNSYNCED_STATUSES.includes(event.localStatus))
            .primaryKeys();
        for (const pk of unsent) await getDecrypted("events", pk);
        await removeOfflineClient(row.pk, { expected: row });
    }

    // Runs inside the caller's transaction; `saveClientBundle` replaces the
    // copy without invalidating other running requests.
    async function _removeClientRows(pk, force, invalidate, kept = () => false) {
        await db.clients.delete(pk);
        await db.cases.where("clientPk").equals(pk).delete();
        if (force) {
            const unsent = (e) => _UNSYNCED_STATUSES.includes(e.localStatus);
            await db.events.where("clientPk").equals(pk).filter((e) => !(unsent(e) && kept(e))).delete();
        } else {
            await db.events
                .where("clientPk")
                .equals(pk)
                .filter((e) => !e.localStatus || e.localStatus === "clean")
                .delete();
        }
        if (invalidate) await _deleteClientRequests(pk);
    }

    function _deleteClientRequests(pk) {
        return db.meta.where("key").startsWith(_clientRequestPrefix(pk)).delete();
    }

    // A notice of a lost entry holds no content and is about nobody (Refs #3361).
    function _waitingRequests() {
        return db.queue.filter((entry) => Boolean(entry.data)).toArray();
    }

    /*
     * Refs #3358: waiting requests that are not about this person, as queue ID
     * to ciphertext. A request belongs to the person if its address or content
     * names the person or one of their contacts, tasks or cases. What cannot be
     * read is left out and thereby counts as a change of the person.
     */
    async function _unrelatedRequests(pk) {
        const queued = await _waitingRequests();
        if (!queued.length) return new Map();
        const ids = [pk];
        for (const table of [db.events, db.cases]) {
            ids.push(...await table.where("clientPk").equals(pk).primaryKeys());
        }
        const unrelated = new Map();
        try {
            const row = await db.clients.get(pk);
            if (row) {
                const envelope = await _crypto().decryptPayload(row.data, _aad("clients", pk));
                ids.push(...(envelope.workitems || []).map((task) => task.pk));
            }
            for (const entry of queued) {
                const request = await _crypto().decryptPayload(entry.data, _aad("queue", entry.id));
                const text = (entry.url + JSON.stringify(request)).toLowerCase();
                if (!ids.some((id) => text.includes(String(id).toLowerCase()))) unrelated.set(entry.id, entry.data.ct);
            }
        } catch (_e) {
            // Undecided requests stay out of the map.
        }
        return unrelated;
    }

    /*
     * Refs #3358: the server refused to hand out the person (HTTP 404/410 on a
     * take). Removes the copy, unless a local change of the person still waits;
     * then the copy stays as it is. The check and the removal share one
     * transaction, so a change saved meanwhile in another tab is seen. Requests
     * started earlier lose their markers in both cases and store nothing.
     */
    async function removeRefusedClient(pk) {
        await _keepEarlierRoster(pk);
        const unrelated = await _unrelatedRequests(pk);
        await db.transaction("rw", [db.clients, db.cases, db.events, db.queue, db.meta], async () => {
            await _deleteClientRequests(pk);
            if (await _hasUnsyncedEvents(pk)) return;
            const queued = await _waitingRequests();
            if (queued.some((entry) => unrelated.get(entry.id) !== entry.data.ct)) return;
            await _removeClientRows(pk, false, false);
        });
    }

    /*
     * Refs #3358: whether a stored copy can be opened without a network, by the
     * same checks as `getOfflineClient`, but without deleting anything.
     * "outdated": old layout version, expired or encrypted with another key;
     * only a new take helps. "locked": no key is loaded, signing in may be enough.
     */
    async function _copyState(row) {
        let envelope;
        try {
            envelope = await _crypto().decryptPayload(row.data, _aad("clients", row.pk));
        } catch (e) {
            return _isTransientDecryptError(e) ? "locked" : "outdated";
        }
        return _isSchemaMismatch(envelope.schemaVersion) || _isExpired(envelope.expiresAt) ? "outdated" : "available";
    }

    async function _clientCopyState(pk) {
        if (!(await allowsCachedClients())) return "missing";
        const row = await db.clients.get(pk);
        return row ? _copyState(row) : "missing";
    }

    async function isClientOffline(pk) {
        return (await _clientCopyState(pk)) === "available";
    }

    async function isClientCopyOutdated(pk) {
        return (await _clientCopyState(pk)) === "outdated";
    }

    // `stored: true` also counts copies that cannot be opened any more. The
    // revocation check needs them: they are still on the device (Refs #3358).
    async function countOfflineClients({ stored = false } = {}) {
        if (!(await allowsCachedClients())) return 0;
        if (stored) return db.clients.count();
        const states = await Promise.all((await db.clients.toArray()).map(_copyState));
        return states.filter((state) => state === "available").length;
    }

    /*
     * F-10 (#1110): Beim naechsten Online-Kontakt jeden gecachten Klientel
     * gegen den Server re-validieren. Der Bundle-Endpoint wendet alle
     * Sichtbarkeits-Gates serverseitig an und liefert 404, sobald der Klient
     * geloescht ist oder nicht mehr im Facility-Scope/der Rolle des Users
     * liegt (`get_object_or_404(... facility=...)` in views/offline.py).
     *
     * Invalidierungs-Statuscodes (401/404/410) -> lokalen Eintrag samt
     * cases/events purgen (Loeschung/Anonymisierung, F-10/#1110 — der
     * force-Purge aus M2/#1353 bleibt unveraendert): der Klient darf offline
     * nicht im Klartext fortbestehen. 200 -> frisches (ggf. anonymisiertes/
     * leeres) Bundle zurueckschreiben, damit eine serverseitige
     * Anonymisierung den lokalen Klartext ueberschreibt. Netz-/Serverfehler
     * (offline, 5xx, sonstige) lassen den Cache UNANGETASTET — fail-open,
     * sonst wuerde ein flapatender Server den Aussendienst-Cache leeren.
     *
     * Refs #1354: 403 ist bewusst KEIN Invalidierungs-Status mehr. Echter
     * Rechteentzug erreicht den Client nie als 403 — `signals/
     * offline_invalidation.py` rotiert bei Entzug den Salt UND flusht die
     * Sessions serverseitig, der naechste Bundle-Fetch landet also auf dem
     * Login-Redirect (dem `fetch` folgt) -> eine 200-Loginseite, deren
     * `response.json()` wirft -> "error", Cache bleibt. Die eigentliche
     * Datenvernichtung nach Entzug leistet ohnehin die Salt-Rotation ueber
     * den permanenten Decrypt-Fehler (M1/#1352). Ein tatsaechliches 403 ist
     * damit CSRF-/Rate-Limit-/Proxy-Rauschen -> Cache behalten statt purgen.
     *
     * Idempotent and without effect on unsent edits: a person with locally
     * modified or conflicting records is fetched as well (Refs #3316), and
     * `saveClientBundle` keeps every unsent record (Refs #1353). While it
     * skips a server record for such an edit it stores no ETag, so the next
     * request is answered in full. The queue and edit replay send the edits.
     */
    const INVALIDATION_STATUSES = [401, 404, 410];

    /*
     * Refs #2067 (Cross-Review Finding 1): Archivierung der EINRICHTUNG.
     *
     * Der Absatz darueber erklaert, warum ein nacktes 403 bewusst KEIN
     * Invalidierungsgrund ist (CSRF-/Rate-Limit-/Proxy-Rauschen). Genau
     * deshalb setzt die Middleware auf ihrer Sperr-403 einen eigenen Header:
     * er unterscheidet "Rauschen" von "diese Einrichtung ist stillgelegt",
     * ohne 403 pauschal wieder zum Purge-Grund zu machen.
     *
     * Rechtsfolge ist haerter als bei 401/404/410: dort faellt EIN Klient weg,
     * hier der gesamte Zugang. Bundles allein zu loeschen genuegte nicht — der
     * abgeleitete Sitzungsschluessel liegt in einer zweiten IndexedDB und
     * entschluesselte, was ein spaeterer Fetch noch hereinholt. Gewipet wird
     * deshalb ueber denselben Pfad wie Logout und Idle-Timeout:
     * CryptoKey + Aktivitaetsstempel + alle Dexie-Tabellen.
     */
    const FACILITY_ARCHIVED_HEADER = "X-Facility-Archived";

    function _isFacilityArchived(response) {
        return response.status === 403 && response.headers.get(FACILITY_ARCHIVED_HEADER) === "1";
    }

    /*
     * Wipe-Pfad wie in sw-register.js (Logout): crypto.js besitzt den
     * gemeinsamen Ablauf, der Fallback greift nur, wenn crypto.js auf dieser
     * Seite gar nicht geladen ist. Fehler werden geschluckt — ein klemmender
     * Purge darf die Revalidierungs-Schleife nicht aufhalten; ohne Schluessel
     * ist das zurueckbleibende Chiffrat ohnehin unlesbar (F-01).
     */
    async function _wipeAllOfflineState() {
        try {
            if (window.crypto_session && window.crypto_session.wipeOfflineState) {
                await window.crypto_session.wipeOfflineState();
            } else if (window.offlineStore && window.offlineStore.purgeAll) {
                await window.offlineStore.purgeAll();
            }
        } catch (_e) {
            // ignore — siehe oben.
        }
    }

    // Refs #1828: Endpunkt-Literal zentral in url-patterns.js (ENDPOINTS);
    // base.html/offline_base.html laden url-patterns.js vor diesem Modul.
    function _bundleUrl(clientPk) {
        return window.URL_PATTERNS.ENDPOINTS.clientBundle(clientPk);
    }

    /*
     * Liefert die ANZAHL ungesyncter Events (modified/new/conflict/dead)
     * dieses Klienten — nicht nur bool. `revalidateCachedClient` unten
     * braucht nur Truthy/Falsy (eine Number > 0 ist truthy, unveraendertes
     * Verhalten); Refs #1351/#1385 (M8/Task 4) braucht den echten Zaehlwert
     * fuer die Toggle-Warnung (`countUnsyncedEventsFor`) und den
     * bool-Wrapper (`hasUnsyncedEventsFor`).
     */
    async function _hasUnsyncedEvents(pk) {
        return db.events
            .where("clientPk")
            .equals(pk)
            .filter((e) => e.localStatus && e.localStatus !== "clean")
            .count();
    }

    /*
     * Refs #1351/#1385 (M8/Task 4): oeffentlicher, benannter Wrapper um das
     * bisher rein interne `_hasUnsyncedEvents`-Praedikat (nur von
     * `revalidateCachedClient` genutzt) — fuer die Toggle-Warnung vor
     * `removeClientFromOffline` exportiert, damit Konsumenten nicht auf eine
     * `_`-praefigierte Funktion zugreifen muessen.
     */
    async function hasUnsyncedEventsFor(pk) {
        return (await _hasUnsyncedEvents(pk)) > 0;
    }

    /*
     * Refs #1351/#1385: echter Zaehlwert (statt nur bool) fuer die
     * Toggle-Warnung — der Confirm-Text nennt die Anzahl ungesyncter
     * Aenderungen, die beim Entfernen aus dem Offline-Cache lokal erhalten
     * bleiben (S1: kein Datenverlust, nur ein Hinweis).
     */
    async function countUnsyncedEventsFor(pk) {
        return _hasUnsyncedEvents(pk);
    }

    /*
     * Refs #3349: the marker is stored before the stored ETag is read. An
     * answer discarded because the copy was invalidated in the meantime or is
     * newer than the answer gives "discarded"; it does not count as refreshed.
     * Without a marker a new copy is not stored and gives "error", as when the
     * copy itself cannot be written.
     */
    async function revalidateCachedClient(pk, { storedOnly = false } = {}) {
        return _revalidateWithRequest(pk, storedOnly);
    }

    // The batch and an open offline record (Refs #3358) refresh only copies
    // that are still stored once the marker exists: a person removed in the
    // meantime stays removed ("missing", not counted).
    async function _revalidateWithRequest(pk, storedOnly) {
        let request = null;
        try {
            request = await beginClientRequest(pk);
        } catch (_e) {
            // No marker, e.g. a full device: ask the server all the same.
        }
        try {
            if (storedOnly && !(await db.clients.get(pk))) return "missing";
            return await _revalidateCachedClient(pk, request);
        } finally {
            await endClientRequest(request);
        }
    }

    // Refs #3361: the mark of the account whose key is stored now, or null.
    async function _sessionAccount() {
        try {
            return (await _crypto().sessionAccount?.()) || null;
        } catch (_e) {
            return null;
        }
    }

    async function _revalidateCachedClient(pk, request) {
        // Refs #1410 (a): gespeicherten Content-ETag lesen und als
        // ``If-None-Match`` mitschicken. Trifft er serverseitig, antwortet der
        // Endpoint 304 (kein Body) und wir sparen die volle Bundle-Uebertragung.
        // Fehlt der ETag (Altbestand vor #1410, oder Server lieferte keinen),
        // bleibt es beim vollen 200-Fetch — kein Bruch.
        const existing = await db.clients.get(pk);
        const storedEtag = existing && existing.etag;
        const headers = { Accept: "application/json" };
        if (storedEtag) headers["If-None-Match"] = storedEtag;

        // Refs #3361: the account this request is asked for. A refusal answers
        // it, not one that signs in before the answer arrives.
        const account = await _sessionAccount();
        let response;
        try {
            response = await fetch(_bundleUrl(pk), {
                method: "GET",
                credentials: "same-origin",
                headers: headers,
            });
        } catch (_e) {
            // Offline / Netzfehler -> Cache bewusst behalten.
            return "error";
        }

        // Refs #2067: VOR allen anderen Zweigen — die Archivierung der
        // Einrichtung schlaegt jede feinere Unterscheidung, und sie betrifft
        // nicht diesen einen Klienten, sondern den ganzen lokalen Bestand.
        if (_isFacilityArchived(response)) {
            await _wipeAllOfflineState();
            return "archived";
        }

        // Refs #1354: 429 (Rate-Limit) ist weder Rechteentzug noch eine
        // Aussage ueber den Klienten selbst -> eigenes Ergebnis, Cache
        // unangetastet. `revalidateCachedClients` bricht die Batch-Schleife
        // darauf ab, statt das Request-Budget weiter zu verbrennen.
        if (response.status === 429) {
            return "ratelimited";
        }

        if (response.status === 404 && response.headers?.get("X-Offline-Module-Disabled") === "clients") {
            await _refuseClients();
            return "module-disabled";
        }

        // F-10 (#1110/#1111): Zugriff entzogen oder Client weg -> IMMER purgen,
        // AUCH bei offenen unsynced Edits. Entschluesselte PII darf nach
        // Rechteentzug nicht offline ueberleben; ein haengender Edit darf den
        // Sicherheits-Purge nicht blockieren. (Vorher stand der unsynced-Check
        // davor und uebersprang den Purge -> Befund #1111.) Refs #1353: dies
        // ist einer der wenigen erlaubten Loeschgruende fuer unsynced Arbeit
        // -> bewusst mit {force: true}, unveraendert gegenueber F-10.
        if (INVALIDATION_STATUSES.includes(response.status)) {
            await removeOfflineClient(pk, { force: true, ownOnly: true, account: account });
            return "purged";
        }

        // Refs #1410 (a): 304 = the server confirms that the bundle is unchanged
        // since the stored ETag. No body, nothing is saved, the stored copy
        // stays as it is. An ETag is stored only when every server record of
        // the answer was stored with it (Refs #3316).
        if (response.status === 304) {
            await _allowClients(request);
            return "not-modified";
        }

        // Access still valid: take the fresh server copy even while local
        // edits wait. The stored copy may name an account the facility no
        // longer may see (Refs #3316); `saveClientBundle` keeps every unsent
        // edit, as when the person is taken offline again (Refs #1353).

        if (response.ok) {
            // `saveClientBundle` without a marker would store the copy unchecked.
            if (request === null) return "error";
            try {
                const bundle = await response.json();
                // Refs #1410 (a): neuen ETag mitspeichern, damit die naechste
                // Revalidierung wieder bedingt fragen kann.
                const newEtag = response.headers.get("ETag");
                const saved = await saveClientBundle(bundle, newEtag, request);
                return saved.stored ? "refreshed" : "discarded";
            } catch (_e) {
                return "error";
            }
        }
        // 5xx oder unerwartet -> nichts tun.
        return "error";
    }

    async function revalidateCachedClients() {
        const rows = await db.clients.toArray();
        let purged = 0;
        let refreshed = 0;
        let ratelimited = false;
        let archived = false;
        for (const row of rows) {
            const result = await _revalidateWithRequest(row.pk, true);
            if (result === "archived") {
                // Refs #2067: der erste Treffer hat den GESAMTEN lokalen
                // Bestand gewiped — jede weitere Runde liefe gegen bereits
                // geloeschte Zeilen und holte im schlimmsten Fall neue.
                archived = true;
                break;
            }
            if (result === "module-disabled") break;
            if (result === "purged") purged += 1;
            else if (result === "refreshed") refreshed += 1;
            else if (result === "ratelimited") {
                // Refs #1354: Budget nicht weiter verbrennen -> Schleife
                // abbrechen; das naechste online-Event/Boot revalidiert die
                // restlichen Klienten erneut.
                ratelimited = true;
                break;
            }
        }
        return {
            purged: purged,
            refreshed: refreshed,
            total: rows.length,
            ratelimited: ratelimited,
            archived: archived,
        };
    }

    /* ─── Refs #1520/#1499 — personenloses Facility-Meta-Bundle ───────────── */

    function _facilityBundleUrl() {
        return window.URL_PATTERNS.ENDPOINTS.FACILITY_BUNDLE;
    }

    /*
     * Refs #1520/#1499: Spiegel von `_isSchemaMismatch` fuer die EIGENE
     * Facility-Schema-Version. Fail-closed: ein fehlender/`undefined` Wert
     * gilt als Mismatch (kein automatisches Gueltig).
     */
    function _isFacilitySchemaMismatch(schemaVersion) {
        return schemaVersion !== FACILITY_BUNDLE_SCHEMA_VERSION;
    }

    /*
     * Refs #1520/#1499: Personenloses Facility-Meta-Bundle vom Server
     * speichern (Analog `saveClientBundle`, aber ein Singleton ohne
     * Roster/PII):
     *   {schema_version, generated_at, ttl, expires_at, document_types,
     *    assignable_users, tally}
     *
     * Das GESAMTE Envelope wird VOR `db.transaction` verschluesselt (#1414):
     * ein WebCrypto-`await` innerhalb einer Dexie-`rw`-Transaktion schliesst
     * diese vorzeitig (stiller Teil-Commit). Die Transaktion unten fuehrt
     * ausschliesslich IDB-Operationen aus. Der Content-ETag liegt PLAINTEXT
     * auf der Row (wie bei `clients`) — er muss vor dem Decrypt als
     * `If-None-Match` sendbar sein und ist ein Content-Hash, keine PII.
     */
    async function saveFacilityBundle(bundle, etag = null, request = null) {
        const crypto = _crypto();
        if (!bundle || !bundle.schema_version) throw new Error("MalformedFacilityBundle");
        const now = Date.now();

        // Refs #1414: ALLE WebCrypto-`encrypt()` VOR `db.transaction`.
        const envelope = await crypto.encryptPayload({
            document_types: bundle.document_types || [],
            workitem_document_types: bundle.workitem_document_types || [],
            // Refs #3350: stays undefined for a bundle that does not say it.
            workitem_document_type_required: bundle.workitem_document_type_required,
            assignable_users: bundle.assignable_users,
            features: bundle.features || null,
            navigation: bundle.navigation || null,
            user_pk: bundle.user_pk || "",
            // Refs #3361: tells an offline page which facility it belongs to.
            facility_pk: bundle.facility_pk || "",
            // Refs #2983: the facility line of the offline sidebar head.
            facility_name: bundle.facility_name || "",
            // #1912: Tally-Metadaten + bestaetigte Counts bleiben im selben
            // AES-GCM-Umschlag wie der Facility-Katalog. Keine zweite oder
            // Klartext-Ablage.
            tally: bundle.tally || null,
            generatedAt: bundle.generated_at,
            expiresAt: bundle.expires_at,
            ttl: bundle.ttl,
            schemaVersion: bundle.schema_version,
        }, _aad("facility", FACILITY_ROW_KEY));
        // Refs #3330: the list of accounts of this copy for the shared row.
        const roster = _isFacilitySchemaMismatch(bundle.schema_version) ? null :
            await _narrowRoster(await _rosterRow(bundle.assignable_users, bundle.generated_at, bundle.expires_at));

        let stored = true;
        try {
            await db.transaction("rw", db.facility, db.meta, async () => {
                // Refs #3330: the copy was refused or removed after the request
                // started (#3349 for person copies).
                if (request !== null &&
                    (!request.startsWith(_clientRequestPrefix(FACILITY_REQUEST)) || !(await db.meta.get(request)))) {
                    stored = false;
                    return;
                }
                // Refs #3330: an answer the server made before the stored copy
                // keeps neither its document types nor its accounts.
                const current = await db.facility.get(FACILITY_ROW_KEY);
                const storedAt = _serverTimeMicros(current && current.generatedAt);
                const answerAt = _serverTimeMicros(bundle.generated_at);
                if (storedAt !== null && answerAt !== null && storedAt > answerAt) {
                    stored = false;
                    return;
                }
                if (request !== null) await db.meta.delete(request);
                await db.meta.delete(CLIENTS_REFUSED_KEY);
                await _putRoster(roster);
                await db.facility.put({
                    key: FACILITY_ROW_KEY,
                    lastSynced: now,
                    etag: etag || null,
                    // Refs #3330: the server time, plaintext like the ETag. Its
                    // presence also tells a copy written with the shared list of
                    // accounts from one written before (`_currentRoster`).
                    generatedAt: typeof bundle.generated_at === "string" ? bundle.generated_at : null,
                    data: envelope,
                });
            });
            if (stored) clientsRefusedByServer = false;
        } catch (e) {
            // Refs #1414: QuotaExceededError sichtbar und stabil normalisiert
            // melden (kein stilles Ueberspringen) — die Transaktion ist bereits
            // zurueckgerollt, der alte Meta-Stand bleibt intakt.
            if (_isQuotaError(e)) {
                const quotaErr = new Error("OfflineQuotaExceeded");
                quotaErr.name = "QuotaExceededError";
                throw quotaErr;
            }
            throw e;
        }
        return { stored: stored };
    }

    /*
     * Refs #1520/#1499: das gespeicherte Facility-Meta-Bundle lesen (Analog
     * `getOfflineClient`, ohne cases/events). Gleiche Gates: TRANSIENT-Decrypt
     * -> null ohne Loeschen (#1352); PERMANENT-Decrypt -> Row verwerfen
     * (personenlos, kein force-Sonderfall); Schema-Mismatch (gegen die eigene
     * FACILITY_BUNDLE_SCHEMA_VERSION) -> verwerfen; Expiry (48h) -> verwerfen.
     * Ein neuer Fetch (revalidateCachedFacility / Login-Bootstrap) schreibt
     * danach ein frisches Bundle.
     */
    async function getOfflineFacility({ policyOnly = false } = {}) {
        const row = await db.facility.get(FACILITY_ROW_KEY);
        if (!row) return null;
        const crypto = _crypto();
        let envelope;
        try {
            envelope = await crypto.decryptPayload(row.data, _aad("facility", FACILITY_ROW_KEY));
        } catch (e) {
            if (_isTransientDecryptError(e)) {
                // Refs #1352: kein Schluessel geladen — Row behalten, null liefern.
                return null;
            }
            // Permanent unentschluesselbar (Salt/Passwort rotiert) — verwerfen.
            await db.facility.delete(FACILITY_ROW_KEY);
            return null;
        }
        if (_isFacilitySchemaMismatch(envelope.schemaVersion)) {
            await db.facility.delete(FACILITY_ROW_KEY);
            return null;
        }
        if (policyOnly) return {features: envelope.features, navigation: envelope.navigation};
        if (_isExpired(envelope.expiresAt)) {
            // Keep the last known opt-out encrypted until a fresh catalogue
            // arrives. The expired catalogue is never usable for editing.
            if (clientsAllowed(envelope)) await db.facility.delete(FACILITY_ROW_KEY);
            return null;
        }
        return {
            lastSynced: row.lastSynced,
            documentTypes: envelope.document_types || [],
            workitemDocumentTypes: envelope.workitem_document_types || [],
            workitemTypeRequired: envelope.workitem_document_type_required,
            // Refs #3330: the shared list of accounts, not the one of this copy.
            assignableUsers: (await _currentRoster()).users,
            features: envelope.features || null,
            navigation: envelope.navigation || null,
            userPk: envelope.user_pk || "",
            facilityName: envelope.facility_name || "",
            tally: envelope.tally || null,
            generatedAt: envelope.generatedAt,
            expiresAt: envelope.expiresAt,
            ttl: envelope.ttl,
            schemaVersion: envelope.schemaVersion,
        };
    }

    /*
     * Refs #3361: the facility the open page belongs to, or "" if unknown. An
     * entry keeps it in its encrypted content and states it with the transfer.
     *
     * An online page names it on the body. The precached pages are the same for
     * every account, so there the stored facility bundle answers, also when it
     * has expired. The answer is remembered: another tab may sign in elsewhere
     * and replace the bundle, but what is written on this page still belongs to
     * the facility it was opened in. Reading never deletes anything.
     */
    let _pageFacility = "";

    async function pageFacilityId() {
        const stated = document.body?.dataset.facilityId;
        if (stated) return stated;
        if (!_pageFacility) {
            try {
                const row = await db.facility.get(FACILITY_ROW_KEY);
                const envelope = row && (await _crypto().decryptPayload(row.data, _aad("facility", FACILITY_ROW_KEY)));
                _pageFacility ||= envelope?.facility_pk || "";
            } catch (_e) {
                // No key, another key or no storage: the facility stays unknown.
            }
        }
        return _pageFacility;
    }

    // Refs #3330: the accounts every offline view names (`_currentRoster`).
    async function getAccountList() {
        return (await _currentRoster()).users;
    }

    async function isModuleEnabled(key) {
        const bundle = await getOfflineFacility();
        // Earlier bundles predate module switches and represented all modules as enabled.
        return bundle !== null && (bundle.features === null || bundle.features.includes(key));
    }

    /*
     * Refs #1520/#1499: das Facility-Meta-Bundle gegen den Server
     * re-validieren (Analog `revalidateCachedClient`). Gespeicherten ETag als
     * `If-None-Match` mitschicken; 304 -> `not-modified` (Cache bleibt); 200 ->
     * frisch speichern; 429 -> `ratelimited`; INVALIDATION_STATUSES (401/404/
     * 410) -> lokalen Meta-Cache verwerfen (Rolle/Facility-Kontext verloren);
     * Netz-/Serverfehler -> `error`, Cache unangetastet (fail-open). Personenlos
     * -> kein unsynced-Edit-Skip und kein force-Sicherheits-Purge noetig; auch
     * fuer den Erst-Fetch nutzbar (keine Row -> kein ETag -> voller 200).
     * Refs #3330: an answer requested before a refusal or a wipe, or made
     * before the stored copy, gives "discarded" and changes nothing.
     */
    async function revalidateCachedFacility() {
        // Refs #3330: the marker comes first, as for person copies (#3349).
        let request = null;
        try {
            request = await beginClientRequest(FACILITY_REQUEST);
        } catch (_e) {
            // No marker, e.g. a full device: ask the server all the same.
        }
        try {
            return await _revalidateCachedFacility(request);
        } finally {
            await endClientRequest(request);
        }
    }

    async function _revalidateCachedFacility(request) {
        const existing = await db.facility.get(FACILITY_ROW_KEY);
        const storedEtag = existing?.etag && await getOfflineFacility() ? existing.etag : null;
        const headers = { Accept: "application/json" };
        if (storedEtag) headers["If-None-Match"] = storedEtag;

        let response;
        try {
            response = await fetch(_facilityBundleUrl(), {
                method: "GET",
                credentials: "same-origin",
                headers: headers,
            });
        } catch (_e) {
            // Offline / Netzfehler -> Cache bewusst behalten.
            return "error";
        }

        // Refs #2067: wie in `revalidateCachedClient` — Archivierung der
        // Einrichtung wipet den gesamten lokalen Bestand, nicht nur die
        // Meta-Zeile.
        if (_isFacilityArchived(response)) {
            await _wipeAllOfflineState();
            return "archived";
        }
        if (response.status === 429) {
            return "ratelimited";
        }
        if (INVALIDATION_STATUSES.includes(response.status)) {
            // Refs #3330: the list of accounts goes with the copy. A person copy
            // names nobody until the next fetch succeeds, and no answer
            // requested before brings either of them back.
            const remove = (mark) => db.transaction("rw", db.facility, db.meta, async () => {
                await _deleteClientRequests(FACILITY_REQUEST);
                await db.facility.bulkDelete([FACILITY_ROW_KEY, ROSTER_ROW_KEY]);
                // The lists of copies written before the shared row do not stand in.
                if (mark && !(await db.meta.get(SHARED_ROSTER_KEY))) {
                    await db.meta.put({ key: SHARED_ROSTER_KEY, value: true });
                }
            });
            try {
                await remove(true);
            } catch (_e) {
                // A device without free storage cannot store the mark, but it
                // can still delete: the copy and the list go without it.
                await remove(false);
            }
            return "purged";
        }
        if (response.status === 304) {
            return "not-modified";
        }
        if (response.ok) {
            // Without a marker the answer would be stored unchecked (Refs #3330).
            if (request === null) return "error";
            try {
                const bundle = await response.json();
                const newEtag = response.headers.get("ETag");
                const saved = await saveFacilityBundle(bundle, newEtag, request);
                return saved.stored ? "refreshed" : "discarded";
            } catch (_e) {
                return "error";
            }
        }
        // 5xx oder unerwartet -> nichts tun.
        return "error";
    }

    // Refs #1838: Exporte dieser Datei auf die EINE Fassade (siehe offline-db.js).
    window.offlineStore = Object.assign(window.offlineStore || {}, {
        saveClientBundle: saveClientBundle,
        getOfflineClient: getOfflineClient,
        listOfflineClients: listOfflineClients,
        listOfflineClientsDetailed: listOfflineClientsDetailed,
        // W3 (#1499) — cross-client + anonyme Aggregatoren fuer die
        // Zeitstrom-/Aufgaben-Offline-Shells (/ bzw. /workitems/)
        listOfflineEventsAggregated: listOfflineEventsAggregated,
        listOfflineWorkItemsAggregated: listOfflineWorkItemsAggregated,
        removeOfflineClient: removeOfflineClient,
        // Refs #3361 — the copy cannot be read any more, unsent entries leave a notice
        removeUnreadableClient: removeUnreadableClient,
        // Refs #3358 — a take was refused with HTTP 404/410
        removeRefusedClient: removeRefusedClient,
        // Refs #3349 — request markers for person requests
        beginClientRequest: beginClientRequest,
        endClientRequest: endClientRequest,
        isClientOffline: isClientOffline,
        // Refs #3358 — stored copy that has to be taken offline again
        isClientCopyOutdated: isClientCopyOutdated,
        countOfflineClients: countOfflineClients,
        // F-10 (#1110) — Re-Validierung gegen den Server beim Online-Kontakt
        revalidateCachedClient: revalidateCachedClient,
        revalidateCachedClients: revalidateCachedClients,
        hasUnsyncedEventsFor: hasUnsyncedEventsFor,
        countUnsyncedEventsFor: countUnsyncedEventsFor,
        // Refs #1520/#1499 — personenloses Facility-Meta-Bundle
        saveFacilityBundle: saveFacilityBundle,
        getOfflineFacility: getOfflineFacility,
        // Refs #3330 — the shared list of accounts
        getAccountList: getAccountList,
        allowsCachedClients: allowsCachedClients,
        isModuleEnabled: isModuleEnabled,
        revalidateCachedFacility: revalidateCachedFacility,
        // Refs #3361 — the facility an entry of this page belongs to
        pageFacilityId: pageFacilityId,
    });

    // Refs #3361: remember it while the page opens, before another tab can
    // sign in elsewhere and replace the stored bundle.
    void pageFacilityId();
})();
