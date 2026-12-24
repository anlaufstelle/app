/*
 * Encrypted-at-rest IndexedDB store for the offline mode.
 *
 * Wraps Dexie.js with a thin envelope that runs every payload through
 * window.crypto_session.encryptPayload before write and decryptPayload after
 * read. A PERMANENT decrypt failure (salt rotated, password changed) drops
 * the offending row silently — the auto-discard behaviour specified for
 * #573 / #576. A TRANSIENT failure (no key loaded — Idle-Lock #1324, or a
 * fresh boot before re-login) leaves the row untouched instead (Refs #1352,
 * see `_isTransientDecryptError`).
 *
 * Unsynced work — `events` rows with `localStatus` in
 * {modified, new, conflict, dead} and every `queue` row — is never dropped
 * silently by TTL expiry or a client re-take. Only an explicit user action
 * (P1/M8), the security purge on access revocation
 * (`revalidateCachedClient` at 404/410, F-10/#1110) or `purgeAll` (logout)
 * may remove it. See `removeOfflineClient`'s `force` parameter (Refs #1353).
 * If the key of the same account has ended, the content is deleted and a
 * notice without content stays until the person discards it. Entries of another
 * account on the device stay as they are (Refs #3361, `_discardOrTombstone`).
 *
 * Schema v1 (Stage 1, #576):
 *   queue:  ++id, url, createdAt, lastError, retryAfter, attempts
 *   drafts: formKey, updatedAt
 *   meta:   key
 *
 * Schema v2 (Stage 2, #574):
 *   clients: pk, lastSynced
 *   cases:   pk, clientPk, lastSynced
 *   events:  pk, clientPk, occurredAt, localStatus
 * Every record's `data` field is { iv, ct } (never plaintext).
 *
 * Schema v3 (Refs #1351/#1384): `queue` gains an indexed `localStatus`
 * (`null | "conflict" | "dead"`) so the generic replay queue can exclude
 * conflicting/dead-lettered rows from auto-replay the same way `events`
 * already does. `lastError`/`attempts` stay plain (unindexed) row fields —
 * Dexie stores them regardless of whether they're listed in the index
 * string, only `.where()` queries need the index.
 *   queue: ++id, url, createdAt, retryAfter, localStatus
 *
 * Schema v5 (Refs #1476, R9): `occurredAt` faellt aus dem events-Index und aus
 * dem Plaintext-Row-Feld (unverschluesselte PII-Verknuepfungsmetadaten, nie per
 * Index abgefragt). Der Zeitstempel lebt weiter im verschluesselten
 * `data`-Envelope. `.upgrade` strippt das Feld auch aus Bestands-Rows.
 *   events: pk, clientPk, localStatus
 *
 * Refs #1838: Diese Datei ist Teil 1/4 des offline-store-Verbunds
 * (offline-db → offline-bundles → offline-revocations → offline-store;
 * Script-Tag-Reihenfolge fix, siehe base.html/offline_base.html). Sie traegt
 * Dexie-Schema, Krypto-Anbindung, die verschluesselten Primitive und den
 * TTL-Purge. window.offlineStore bleibt EINE Fassade — jede Datei haengt
 * ihre Exporte per Object.assign daran. Die privaten Helfer wandern ueber
 * einen VERBRAUCHBAREN internen Kanal (window.__offlineStoreInternals) an
 * die Schwester-Module: je Modul eine Abholung, danach null, die letzte
 * Datei raeumt ab — ein dauerhafter Fassaden-Export der Internals waere
 * exakt das Entschluesselungs-Orakel, das die R8-Haertung (#1476)
 * geschlossen hat. Primaere Kontrolle bleibt die script-src-'self'-CSP.
 */
(function () {
    "use strict";


    const DB_NAME = "anlaufstelle-offline";
    // Refs #1520/#1499: `facility` ist Teil von TABLES, damit purgeAll
    // (Logout/Passwortwechsel) das personenlose Meta-Bundle mitloescht.
    const TABLES = ["queue", "drafts", "meta", "clients", "cases", "events", "facility"];
    const TTL_MS = 48 * 60 * 60 * 1000; // 48h
    const MAX_OFFLINE_CLIENTS = 20;
    // F-05 (#1425, ADR-022): muss mit BUNDLE_SCHEMA_VERSION in
    // core/services/system/offline.py synchron gehalten werden (kein
    // Build-Sync, analog TTL_MS/BUNDLE_TTL_SECONDS oben) -- ein Mismatch
    // zwingt den Lesepfad zum Purge, siehe _isSchemaMismatch.
    // Refs #1529/#1499: v1->v2 (client.lastContact neu im Bundle) -- Alt-v1-
    // Bundles fallen dadurch im getOfflineClient/listOfflineClientsDetailed-
    // Gate raus und werden gepurged.
    // Version 4 expires person bundles that still included case details for assistants.
    const BUNDLE_SCHEMA_VERSION = 5;
    // Refs #1520/#1499: eigene Schema-Version fuers personenlose
    // Facility-Meta-Bundle -- UNABHAENGIG von BUNDLE_SCHEMA_VERSION (Klient),
    // damit beide Bundles getrennt evolvieren koennen. Muss mit
    // FACILITY_BUNDLE_SCHEMA_VERSION in core/services/system/offline.py
    // synchron bleiben (kein Build-Sync, wie BUNDLE_SCHEMA_VERSION). Ein
    // Mismatch zwingt den Lesepfad zum Purge, siehe _isFacilitySchemaMismatch.
    // #1912: v1->v2 fuegt den policy-gefilterten Tally-Snapshot hinzu. Der
    // bestehende Lesepfad verwirft Alt-v1 fail-closed.
    const FACILITY_BUNDLE_SCHEMA_VERSION = 2;
    // Refs #1520/#1499: das Facility-Bundle ist ein Singleton (genau eine
    // Facility pro Session) -> fixer Primaerkey, kein pk-Fan-out.
    const FACILITY_ROW_KEY = "self";
    // Refs #3330: the accounts the facility may name, as the latest server copy
    // of any kind lists them. Person copies and the facility copy are fetched
    // one after the other and each of them may fail, so their own lists can
    // disagree. Every stored copy writes this second row of `facility` when it
    // is younger by server time (plaintext `generatedAt`, like the clients row);
    // every reader takes the list from here. The row outlives the copy that
    // wrote it, so removing a newer copy never brings back an older list. It
    // goes with logout (`purgeAll`), with a facility copy refused by the server
    // and once its own 48 hours are over (`purgeExpired`). No new table and no
    // new schema version: `facility` is keyed by `key` already.
    const ROSTER_ROW_KEY = "roster";
    // Refs #3349: a person request leaves a plaintext control row in `meta`
    // (key = prefix + person ID + random value, value = start time) until its
    // answer is stored or dropped. Removing the copy deletes these rows for the
    // person, and an answer whose row is gone is not stored (offline-bundles.js).
    // Rows of answers that never arrived (closed tab) are removed after an hour
    // by `purgeExpired`; a later answer to such a request is only discarded.
    // Refs #3330: requests for the facility copy use the same markers under the
    // key `facility` instead of a person ID (offline-bundles.js).
    const CLIENT_REQUEST_PREFIX = "clientRequest:";
    const CLIENT_REQUEST_MAX_AGE_MS = 60 * 60 * 1000;

    if (typeof Dexie === "undefined") {
        // eslint-disable-next-line no-console
        console.error("[offline-store] Dexie not loaded — offline mode disabled");
        return;
    }

    const db = new Dexie(DB_NAME);
    db.version(1).stores({
        queue: "++id, url, createdAt, lastError, retryAfter, attempts",
        drafts: "formKey, updatedAt",
        meta: "key",
    });
    db.version(2).stores({
        queue: "++id, url, createdAt, lastError, retryAfter, attempts",
        drafts: "formKey, updatedAt",
        meta: "key",
        clients: "pk, lastSynced",
        cases: "pk, clientPk, lastSynced",
        events: "pk, clientPk, occurredAt, localStatus",
    });
    // Refs #1351/#1384: additiver Upgrade — bestehende Rows behalten
    // `localStatus` undefined (= aktiv/pending), niemand wird beim Upgrade
    // umgeschrieben oder verworfen.
    db.version(3).stores({
        queue: "++id, url, createdAt, retryAfter, localStatus",
        drafts: "formKey, updatedAt",
        meta: "key",
        clients: "pk, lastSynced",
        cases: "pk, clientPk, lastSynced",
        events: "pk, clientPk, occurredAt, localStatus",
    });
    // Refs #1520/#1499: additiver Upgrade — neue `facility`-Tabelle fuers
    // personenlose Offline-Create-Meta-Bundle (Singleton, Primaerkey "key",
    // fixer Wert "self"). Dexie verlangt die vollstaendige Wiederholung ALLER
    // Tabellen der Vorversion — v3-Tabellen unveraendert uebernommen, niemand
    // wird beim Upgrade umgeschrieben oder verworfen.
    db.version(4).stores({
        queue: "++id, url, createdAt, retryAfter, localStatus",
        drafts: "formKey, updatedAt",
        meta: "key",
        clients: "pk, lastSynced",
        cases: "pk, clientPk, lastSynced",
        events: "pk, clientPk, occurredAt, localStatus",
        facility: "key",
    });
    // Refs #1476 (R9): `occurredAt` (Ereignis-Zeitstempel) faellt aus dem
    // events-Index UND aus dem Plaintext-Row-Feld — es war unverschluesselte
    // PII-Verknuepfungsmetadaten (wann fand welcher Kontakt statt) und wurde
    // nie per Index abgefragt (`.where("occurredAt")` existiert nicht). Der
    // Zeitstempel steckt ohnehin im verschluesselten `data`-Envelope (clean:
    // `occurred_at`; Edit/New: `occurredAt`) und wird von dort gerendert
    // (`normalizeOfflineEventRecord`). Die `.upgrade`-Modify entfernt das
    // Plaintext-Feld auch aus BESTEHENDEN Rows (reine Plaintext-Aenderung,
    // kein Decrypt/Re-Encrypt, der verschluesselte `data`-Envelope bleibt
    // unangetastet). `pk` (Primaerschluessel) und `clientPk` (Fremdschluessel-
    // Index fuer per-Klient-Operationen) bleiben — sie sind funktional
    // zwingend und opake Zufalls-UUIDs.
    db.version(5)
        .stores({
            queue: "++id, url, createdAt, retryAfter, localStatus",
            drafts: "formKey, updatedAt",
            meta: "key",
            clients: "pk, lastSynced",
            cases: "pk, clientPk, lastSynced",
            events: "pk, clientPk, localStatus",
            facility: "key",
        })
        .upgrade((tx) =>
            tx
                .table("events")
                .toCollection()
                .modify((row) => {
                    delete row.occurredAt;
                })
        );

    // Refs #1476 (R8): Die Krypto-Primitive per Einmal-Handshake beziehen und
    // cachen — crypto.js stellt encrypt/decrypt nicht mehr auf der
    // oeffentlichen `window.crypto_session`-Oberflaeche bereit. Faellt `_link`
    // (aeltere crypto.js oder ein Test-Mock, der encrypt/decrypt direkt auf das
    // Objekt legt), wird die Oberflaeche direkt genutzt.
    let _cryptoImpl = null;
    function _crypto() {
        if (_cryptoImpl) return _cryptoImpl;
        const cs = window.crypto_session;
        if (!cs) {
            throw new Error("CryptoSessionNotLoaded");
        }
        if (typeof cs._link === "function") {
            const primitives = cs._link();
            if (!primitives) {
                // Der Einmal-Handshake wurde bereits konsumiert — darf nur EINEN
                // legitimen Konsumenten geben (dieses Modul). Laut aufschlagen
                // statt still ein kaputtes Krypto zu benutzen.
                throw new Error("CryptoPrimitivesAlreadyConsumed");
            }
            _cryptoImpl = primitives;
        } else {
            _cryptoImpl = cs;
        }
        return _cryptoImpl;
    }

    /*
     * Refs #1476 (R7): AES-GCM-AAD-Kontext fuer einen Record. Bindet jeden
     * Umschlag an seine logische Identitaet (Tabelle + Primaerschluessel), damit
     * ein Chiffrat nicht innerhalb von IndexedDB auf einen anderen Record/eine
     * andere Tabelle umgezogen werden kann (Umzug/Rollback-Schutz). Der
     * ``queue``-Primaerschluessel ist ``++id`` (autoincrement) und steht beim
     * Ersteinreihen noch nicht fest; ein Zwei-Phasen-Write scheidet aus, weil
     * ein WebCrypto-``await`` innerhalb einer Dexie-rw-Transaktion diese
     * vorzeitig schliesst (#1414). Die generische Replay-Queue wird daher nur an
     * ihre TABELLE gebunden — ihre Rows sind selbstbeschreibende Requests, die
     * beim Replay serverseitig neu autorisiert werden (Restposten in #1476
     * dokumentiert). Alle PII-tragenden Tabellen (clients/cases/events/facility/
     * drafts/meta) binden Tabelle + Primaerschluessel.
     */
    function _aad(table, primaryKey) {
        if (table === "queue") return "queue";
        return table + ":" + String(primaryKey);
    }

    function _primKeyName(table) {
        return db[table].schema.primKey.name;
    }

    /*
     * Refs #1352: Unterscheidet einen TRANSIENTEN Decrypt-Fehler (kein
     * Schluessel geladen — Idle-Lock #1324 oder frischer Boot vor Re-Login)
     * von einem PERMANENTEN (Salt rotiert/Passwort gewechselt, kaputter
     * Datensatz). Nur bei PERMANENT bleibt der Auto-Discard-Mechanismus
     * (#576/F-03) aktiv; bei TRANSIENT darf keine der Discard-Stellen unten
     * die Row anfassen — sie ist mit dem naechsten gueltigen Schluessel
     * wieder lesbar.
     */
    function _isTransientDecryptError(e) {
        return (
            e &&
            (e.name === "NoSessionKeyError" ||
                e.message === "NoSessionKey" ||
                // Refs #1476 (R7): Ein v1-Umschlag ohne mitgegebenen AAD-Kontext
                // ist ein Programmierfehler an einer neuen Aufrufstelle — als
                // TRANSIENT behandeln (Row NICHT verwerfen), damit ein
                // uebersehener Kontext keinen stillen Datenverlust ausloest,
                // sondern in Tests/Read als null auffaellt.
                e.name === "AadRequiredError" ||
                e.message === "AadRequired")
        );
    }

    // Refs R1 (Sicherheitsreview 2026-07-05): Ungesyncte Arbeit — jede
    // `queue`-Row und `events` mit `localStatus` in {new, modified, conflict,
    // dead}. Nur diese darf bei einem PERMANENTEN Decrypt-Fehler nicht STILL
    // verschwinden; rein gecachte, serverseitig erneut abrufbare Read-Kopien
    // (clients/cases/drafts/synced events) bleiben beim #576-Auto-Discard.
    // Refs #1838 (Review): eingefroren — seit der Konsolidierung ist das
    // EINE geteilte Liste zweier Module; niemand darf sie mutieren.
    const _UNSYNCED_EVENT_STATUS = Object.freeze(["new", "modified", "conflict", "dead"]);

    function _isUnsyncedWorkRow(table, row) {
        if (table === "queue") return true;
        if (table === "events") return _UNSYNCED_EVENT_STATUS.includes(row && row.localStatus);
        return false;
    }

    /*
     * Refs #3361: what is left of unsent work whose key has ended. A changed
     * facility, role or password ends the key, so nobody can read the content
     * any more: it is deleted, and the person sees in the conflict list that
     * an entry was lost. The notice holds no content and no reference to a
     * person, so removing the copy of the person does not remove it.
     */
    function _isNotice(row) {
        return Boolean(row && row.keyRotated && !row.data);
    }

    // Refs #3361: the mark at a row or at the seal of a notice; "" for rows
    // written before the marks existed. A hint, never the proof of whose a row
    // is (see `_owners`).
    function _accountOf(row) {
        return row?.data?.account || row?.seal?.account || row?.account || "";
    }

    function _sameContent(stored, row) {
        return JSON.stringify(stored?.data) === JSON.stringify(row?.data);
    }

    // Refs #3361: opens an envelope and tells the mark of the account whose key did.
    async function _openPayload(envelope, aad) {
        const crypto = _crypto();
        if (crypto.openPayload) return crypto.openPayload(envelope, aad);
        return { plain: await crypto.decryptPayload(envelope, aad), account: "" };
    }

    // The seal of a notice is bound to it like the content of a row to the row.
    function _noticeAad(table, key) {
        return "notice:" + table + ":" + String(key);
    }

    // One row at one moment: its key and what is stored under it.
    function _rowId(table, row) {
        return String(row[_primKeyName(table)]) + "|" + ((row.data || row.seal || {}).iv || "");
    }

    /*
     * Refs #3361: whose `row` is, seen from the account whose mark is `account`.
     *
     * A row belongs to the account whose key opens it. The server computes the
     * marks with its own key and names the same account differently once that
     * key was replaced, so different marks alone prove nothing.
     *
     *   - "own": equal marks (the same server key, the same account), or the key
     *     of this account opens the content or the seal.
     *   - "other": the marks differ and the key opens nothing.
     *   - "unknown": no key, a key that runs out while it is tried, a key of
     *     another account signed in meanwhile, a sign-in or a row without
     *     marks, or a damaged row.
     */
    async function _ownerOf(table, row, account) {
        const mark = _accountOf(row);
        if (!mark || !account) return "unknown";
        if (mark === account) return "own";
        const proof = row.data || row.seal;
        if (!proof) return "other";
        const key = row[_primKeyName(table)];
        try {
            const opened = await _openPayload(proof, row.data ? _aad(table, key) : _noticeAad(table, key));
            return opened.account === account ? "own" : "unknown";
        } catch (e) {
            return e.name === "OtherAccountError" ? "other" : "unknown";
        }
    }

    /*
     * Refs #3361: tells for `rows` whose they are (see `_ownerOf`); "unseen" for a
     * row that was not among them or was stored again since. Rows without marks
     * never ask for the key, and rows with the marks of this sign-in are not
     * opened: counting stays as cheap as before for everything but the entries
     * of somebody else.
     *
     * `asked` is the mark of the account an answer of the server was asked for
     * (`null` without a key). Is another account signed in by now, or none, no
     * row is that account's own.
     */
    async function _owners(table, rows, asked) {
        let account = rows.some(_accountOf) ? (await _crypto().sessionAccount?.()) || null : null;
        if (asked !== undefined && (asked || null) !== account) account = null;
        const owners = new Map();
        for (const row of rows) owners.set(_rowId(table, row), await _ownerOf(table, row, account));
        return (row) => owners.get(_rowId(table, row)) || "unseen";
    }

    /*
     * Refs #3361: the one rule for deleting or discarding unsent work, for any
     * other decision about it and for showing the notice of a lost entry. An
     * entry with marks only if it is proven to be own; "unknown", "other" and
     * "unseen" keep it, whatever happens meanwhile. An entry without marks was
     * written before they existed and is treated as before.
     */
    function _mayRemove(row, owner) {
        if (owner === "unseen") return false;
        return !_accountOf(row) || owner === "own";
    }

    // Which of `rows` may be removed (see `_mayRemove` and `_owners` for `asked`).
    async function _removable(table, rows, asked) {
        const ownerOf = await _owners(table, rows, asked);
        return (row) => _mayRemove(row, ownerOf(row));
    }

    function _otherAccountError() {
        const error = new Error("OtherAccount");
        error.name = "OtherAccountError";
        return error;
    }

    /*
     * Refs #3361: decides about a row that the current key does not open.
     *
     *   - Read copies are deleted; the server has them (#576).
     *   - Unsent work of another account stays exactly as it is. Its key may
     *     still be valid, and that account reads and sends it after signing in.
     *   - Unsent work of this account whose key has ended is lost for good: the
     *     content is deleted and a notice stays. The notice carries a seal
     *     written with the key that proved the loss, so the account finds it
     *     again whatever the server calls it later.
     *   - Otherwise nobody knows whose it is (written before the marks existed)
     *     or what happened to it. It stays, blocked for the automatic transfer.
     */
    async function _discardOrTombstone(table, primaryKey, row, error) {
        if (!_isUnsyncedWorkRow(table, row)) {
            await db[table].delete(primaryKey);
            return;
        }
        if (error.name === "OtherAccountError") return;
        const ended = error.name === "KeyEndedError";
        if (!ended && row.localStatus === "dead" && row.keyRotated) return;
        // A key of its own for the notice of an entry: a fresh copy of the person
        // can hold the same record of the server and must not overwrite it.
        const noticeKey = table === "queue" ? primaryKey : window.crypto.randomUUID();
        let seal = null;
        if (ended) {
            try {
                seal = await _crypto().encryptPayload({ notice: true }, _noticeAad(table, noticeKey));
            } catch (_e) {
                return;
            }
            // Somebody else has signed in since: the next read decides again.
            if ((seal.account || "") !== _accountOf(row)) return;
        }
        await db.transaction("rw", db[table], async () => {
            const stored = await db[table].get(primaryKey);
            // Saved again while the old content was tried: that one can be read.
            if (!stored || !_sameContent(stored, row)) return;
            if (!ended) {
                await db[table].update(primaryKey, { localStatus: "dead", keyRotated: true });
                return;
            }
            const notice = { localStatus: "dead", keyRotated: true, noticedAt: Date.now(), seal: seal };
            if (table === "queue") {
                // Address and time of a waiting request were never encrypted;
                // they tell the kind of the entry and when it was written.
                Object.assign(notice, { id: noticeKey, url: stored.url, createdAt: stored.createdAt });
            } else {
                notice.pk = noticeKey;
                await db.events.delete(primaryKey);
            }
            await db[table].put(notice);
        });
        window.offlineEdit?.refreshCounts?.();
        window.offlineQueue?.refreshCount?.();
    }

    // The notices of the account signed in now, from both tables: key, time and
    // address, never content. Nobody learns of the lost entries of another account.
    async function listNotices() {
        const notices = [];
        for (const table of ["events", "queue"]) {
            const rows = await db[table].where("localStatus").equals("dead").filter(_isNotice).toArray();
            const own = await _removable(table, rows);
            for (const row of rows) {
                if (!own(row)) continue;
                notices.push({
                    table: table,
                    key: row[_primKeyName(table)],
                    url: row.url || "",
                    createdAt: row.createdAt || null,
                    noticedAt: row.noticedAt || null,
                });
            }
        }
        return notices;
    }

    // Discards the notice only, never an entry that can be read.
    async function discardNotice(table, key) {
        if (table !== "events" && table !== "queue") throw new Error("NoNoticeTable");
        const row = await db[table].get(key);
        if (!_isNotice(row)) return;
        if (!(await _removable(table, [row]))(row)) throw _otherAccountError();
        await db[table].where(_primKeyName(table)).equals(key).filter(_isNotice).delete();
    }

    /*
     * Refs #3361: a decision about an entry belongs to the account that wrote
     * it. A tab that stayed open still shows it after somebody else signed in,
     * or after the key ran out (see `_mayRemove`).
     */
    async function assertOwnRow(table, key) {
        const row = await db[table].get(key);
        if (row && !(await _removable(table, [row]))(row)) throw _otherAccountError();
    }

    /*
     * Refs #3361: unsent work that this session cannot read is never replaced: it
     * belongs to another account, or nobody knows to whom. Decrypting cannot run
     * inside the write transaction, so the entry is read first; the returned
     * check then runs inside, against the row stored at that moment. It also
     * refuses content that was opened with the key of one account and encrypted
     * with the key of the next: the mark of the key that opened the entry must
     * be the one of the key that wrote `envelope`. Both come from sign-ins of
     * this moment. The mark stored at the entry may be older than the server
     * key and is not compared.
     */
    async function _replaceCheck(table, primaryKey, envelope) {
        const before = await db[table].get(primaryKey);
        const unsent = _isUnsyncedWorkRow(table, before);
        const opened = unsent ? await _openRow(table, primaryKey, before) : null;
        return (stored) => {
            if (!stored || !_isUnsyncedWorkRow(table, stored)) return true;
            if (_isNotice(stored)) return false;
            if (unsent && _sameContent(stored, before)) {
                return Boolean(opened) && opened.account === (envelope.account || "");
            }
            // Stored again since the look above, with marks as fresh as the envelope's.
            return !_accountOf(stored) || !envelope.account || _accountOf(stored) === envelope.account;
        };
    }

    /*
     * Refs #3361: the last look at a waiting entry before each transfer. Returns
     * the mark of the account whose key opens it now, for the server to compare
     * with the session the request really carries, or `null` if the entry is
     * gone or this session cannot read it (any more). The mark stored at the
     * entry is not stated: after a new server key it would keep an own entry
     * from its own account.
     */
    async function claimForTransfer(table, key) {
        const opened = await _openRow(table, key);
        return opened && { account: opened.account };
    }

    async function putEncrypted(table, record, expectedDraftJson) {
        const crypto = _crypto();
        const { data, ...rest } = record;
        // Refs #1476 (R7): an Tabelle + Primaerschluessel binden. Fuer die
        // ``queue`` bindet ``_aad`` tabellenweit (id noch unbekannt); fuer alle
        // anderen Tabellen traegt ``rest`` den Primaerschluessel bereits.
        const aad = _aad(table, rest[_primKeyName(table)]);
        const envelope = await crypto.encryptPayload(data, aad);
        // Refs #2561: autosave may only replace the snapshot it opened or
        // last wrote, or recreate a missing draft after new input. Compare
        // under the same write lock as the replacement.
        if (table === "drafts" && expectedDraftJson !== undefined) {
            return db.transaction("rw", db.drafts, async () => {
                const current = await db.drafts.get(rest.formKey);
                const currentData = current ? await Dexie.waitFor(
                    crypto.decryptPayload(current.data, aad), 3000
                ) : null;
                if (current && JSON.stringify(currentData) !== expectedDraftJson) return false;
                await db.drafts.put({ ...rest, data: envelope });
                return true;
            });
        }
        // A replay response may arrive after a status intent was superseded
        // or discarded. Only the original queue entry can receive that result.
        if (table === "queue" && rest.id !== undefined) {
            // Refs #3361: somebody can sign in in another tab while the transfer
            // of this entry runs. Storing the opened content again would make it
            // readable with the new key.
            const mayReplace = await _replaceCheck("queue", rest.id, envelope);
            return db.transaction("rw", db.queue, async () => {
                const stored = await db.queue.get(rest.id);
                if (!stored || !mayReplace(stored)) return 0;
                return db.queue.update(rest.id, { ...rest, data: envelope });
            });
        }
        return db[table].put({ ...rest, data: envelope });
    }

    // Opens a row, or the given copy of it. `account` is the mark of the account
    // whose key did (Refs #3361).
    async function _openRow(table, primaryKey, given) {
        const row = given ? { ...given } : await db[table].get(primaryKey);
        if (!row || _isNotice(row)) return null;
        try {
            const opened = await _openPayload(row.data, _aad(table, primaryKey));
            return { row: { ...row, data: opened.plain }, account: opened.account };
        } catch (e) {
            if (_isTransientDecryptError(e)) {
                // Refs #1352: kein Schluessel geladen — TRANSIENT, Row
                // behalten und nur null liefern.
                return null;
            }
            // PERMANENT decrypt failure: discard a re-fetchable cache row, but
            // never lose unsynced work silently (Refs R1).
            await _discardOrTombstone(table, primaryKey, row, e);
            return null;
        }
    }

    async function getDecrypted(table, primaryKey) {
        const opened = await _openRow(table, primaryKey);
        return opened && opened.row;
    }

    async function listDecrypted(table, filterFn, keyPrefix) {
        const crypto = _crypto();
        const pkName = _primKeyName(table);
        // Mixed metadata contains plaintext control records. Restrict the
        // key range before decrypting or considering any cleanup.
        const rows = await (keyPrefix === undefined ? db[table] :
            db[table].where(pkName).startsWith(keyPrefix)).toArray();
        const out = [];
        for (const row of rows) {
            if (_isNotice(row)) continue;
            try {
                const decrypted = {
                    ...row,
                    // Refs #1476 (R7): mit demselben Kontext (Tabelle + pk)
                    // entschluesseln, mit dem geschrieben wurde.
                    data: await crypto.decryptPayload(row.data, _aad(table, row[pkName])),
                };
                if (!filterFn || filterFn(decrypted)) {
                    out.push(decrypted);
                }
            } catch (e) {
                // A scoped confirmation read must report uncertainty without
                // dropping the evidence or authorizing automatic recovery.
                if (keyPrefix !== undefined) throw e;
                if (_isTransientDecryptError(e)) {
                    // Refs #1352: kein Schluessel — Row NICHT loeschen, nur
                    // in dieser Liste ueberspringen.
                    continue;
                }
                // PERMANENT decrypt failure: discard cache, but never lose
                // unsynced work silently (Refs R1).
                await _discardOrTombstone(table, row[pkName], row, e);
            }
        }
        return out;
    }

    // Refs #2561: compare and delete under one IndexedDB write lock.
    // Keep the transaction alive during WebCrypto; errors retain the draft.
    async function deleteConfirmedDraft(formKey, token) {
        if (!token) return false;
        return db.transaction("rw", db.drafts, async () => {
            const row = await db.drafts.get(formKey);
            if (!row) return false;
            const data = await Dexie.waitFor(_crypto().decryptPayload(row.data, _aad("drafts", formKey)), 3000);
            if (data.__submissionToken !== token) return false;
            await db.drafts.delete(formKey);
            return true;
        });
    }

    async function deleteRow(table, primaryKey) {
        return db[table].delete(primaryKey);
    }

    async function purgeAll() {
        await Promise.all(TABLES.map((t) => db[t].clear()));
    }

    async function purgeExpired(now) {
        const ts = now || Date.now();
        const cutoff = ts - TTL_MS;
        // Refs #1353: KEIN TTL-Delete mehr fuer `queue` — Queue-Rows sind per
        // Definition ungesyncte Arbeit (wartende Requests) und verfallen
        // nicht stumm, nur weil sie >48h alt sind (vorher ging ein laenger
        // offline arbeitender Einsatz beim naechsten Online-Kontakt verloren).
        // Sichtbarkeit/expliziter Verwurf kommt mit der Sync-Status-UI
        // (#1351-M8).
        // Drafts with updatedAt < cutoff
        await db.drafts.where("updatedAt").below(cutoff).delete();
        // Refs #3349: request markers left behind by answers that never arrived.
        const requestCutoff = ts - CLIENT_REQUEST_MAX_AGE_MS;
        await db.meta
            .where("key")
            .startsWith(CLIENT_REQUEST_PREFIX)
            .filter((row) => !(row.value && row.value.startedAt > requestCutoff))
            .delete();
        // F-04 (#1110): Klientel-/Case-/Event-Bundles tragen `expiresAt` im
        // verschluesselten Envelope des `clients`-Records (kein Index). Jeden
        // abgelaufenen Bundle-Spiegel (clients/cases/clean-events) verwerfen —
        // sonst ueberlebt veraltetes PII die 48h-TTL, solange der Key lebt.
        // Unsynced Events dieses Klienten ueberleben (Refs #1353, siehe
        // removeOfflineClient).
        await purgeExpiredBundles(ts);
        await _purgeExpiredRoster(ts);
    }

    /*
     * Refs #3330: the list of accounts goes once its 48 hours are over, like the
     * copy it came from. An older list does not come back in its place: readers
     * take nothing but this row. Without a key it stays until one is loaded; a
     * row the current key cannot open goes as well (#576/F-03).
     */
    async function _purgeExpiredRoster(ts) {
        const row = await db.facility.get(ROSTER_ROW_KEY);
        if (!row) return;
        try {
            const roster = await _crypto().decryptPayload(row.data, _aad("facility", ROSTER_ROW_KEY));
            if (!_isExpired(roster.expiresAt, ts)) return;
        } catch (e) {
            if (_isTransientDecryptError(e)) return;
        }
        await db.transaction("rw", db.facility, async () => {
            const current = await db.facility.get(ROSTER_ROW_KEY);
            // Stored again while this one was checked: the newer list stays.
            if (current && current.data.iv === row.data.iv) await db.facility.delete(ROSTER_ROW_KEY);
        });
    }

    /*
     * F-04 (#1110): Entferne jeden Klientel-Bundle, dessen `expiresAt` in der
     * Vergangenheit liegt. `expiresAt` steckt im verschluesselten
     * clients-Envelope, daher muss jeder client-Record entschluesselt werden.
     * Ein Decrypt-Fehler (Key rotiert/Salt gewechselt) ist selbst ein
     * Invalidierungsgrund -> Auto-Discard. Bundles ohne `expiresAt`
     * (Altdaten vor diesem Feld) bleiben unangetastet.
     *
     * Refs #3349: decrypting runs outside a transaction. A copy stored again
     * in the meantime is newer than the one checked here and stays.
     */
    async function purgeExpiredBundles(now) {
        const crypto = _crypto();
        const ts = now || Date.now();
        const rows = await db.clients.toArray();
        for (const row of rows) {
            let envelope;
            try {
                envelope = await crypto.decryptPayload(row.data, _aad("clients", row.pk));
            } catch (e) {
                if (_isTransientDecryptError(e)) {
                    // Refs #1352: kein Schluessel geladen — ob der Bundle
                    // abgelaufen ist, laesst sich gerade nicht entscheiden;
                    // Row unangetastet lassen statt zu verwerfen.
                    continue;
                }
                // The current key does not open this copy (salt or password
                // changed, or another account): it goes completely (#576/F-03).
                // Unsent entries of the person are decided one by one (Refs #3361).
                // Refs #1838: the function lives in offline-bundles.js and is
                // looked up on the facade at call time, never while parsing.
                await window.offlineStore.removeUnreadableClient(row);
                continue;
            }
            if (_isExpired(envelope.expiresAt, ts)) {
                // Refs #1353: TTL-Ablauf ist KEIN Loeschgrund fuer unsynced
                // Arbeit — ohne force bleiben modified/new/conflict/dead
                // Events erhalten, nur der Server-Spiegel (clients/cases/
                // clean-events) faellt weg.
                await window.offlineStore.removeOfflineClient(row.pk, { expected: row });
            }
        }
    }

    // Refs #2528: absent/invalid expiry is expired at both read and list gates.
    function _isExpired(expiresAt, now) {
        if (typeof expiresAt !== "string" || !expiresAt) return true;
        const exp = Date.parse(expiresAt);
        if (!Number.isFinite(exp)) return true;
        return exp <= (now ?? Date.now());
    }

    /*
     * F-05 (#1425, ADR-022): True wenn ein Bundle-Envelope eine andere
     * `schemaVersion` traegt als der aktuelle `BUNDLE_SCHEMA_VERSION` --
     * inklusive fehlendem/`undefined` Wert. Bundles ohne `schemaVersion` gab
     * es nie (das Feld ist seit dem ersten Bundle-Commit gesetzt), trotzdem
     * fail-closed: ein fehlender Wert gilt als Mismatch statt als
     * automatisch gueltig.
     */
    function _isSchemaMismatch(schemaVersion) {
        return schemaVersion !== BUNDLE_SCHEMA_VERSION;
    }

    async function count(table) {
        return db[table].count();
    }

    /*
     * Refs #1760: winziger, UNVERSCHLUESSELTER Key-Value-Zugriff auf
     * die `meta`-Tabelle — wie `storagePersist` bewusst im Klartext: die Werte
     * sind reine Steuer-Metadaten (Booleans/Zeitstempel) ohne jeden Personenbezug,
     * dafuer lohnt sich kein Crypto-Overhead, und sie muessen auch OHNE
     * Session-Key lesbar sein (der Boot-Drossel-Zeitstempel wird gelesen, bevor
     * feststeht, ob ein Schluessel vorliegt).
     *
     * `purgeAll` (Logout/Passwortwechsel) leert `meta` mit — gewollt: nach einem
     * Logout soll der naechste Boot wieder pruefen duerfen.
     */
    async function getMetaValue(key) {
        const row = await db.meta.get(key);
        return row ? row.value : null;
    }

    async function setMetaValue(key, value) {
        return db.meta.put({ key: key, value: value });
    }

    /*
     * Refs #1414: True, wenn `e` ein QuotaExceededError ist (Chromium:
     * `DOMException` mit `name === 'QuotaExceededError'`). Dexie reicht den
     * Fehler beim Transaktions-Abbruch weiter; je nach Pfad steht der Name
     * direkt auf `e` oder im gekapselten `e.inner`.
     */
    function _isQuotaError(e) {
        if (!e) return false;
        if (e.name === "QuotaExceededError") return true;
        return Boolean(e.inner && e.inner.name === "QuotaExceededError");
    }

    /*
     * Refs #2060: True, wenn `e` ein `VersionError` ist — IndexedDB antwortet
     * damit auf den Versuch, eine Datenbank zu oeffnen, deren gespeicherte
     * Version HOEHER ist als die im Code deklarierte. Praktischer Anlass: ein
     * Rollback-Deploy (oder eine zweite, aeltere Instanz auf derselben
     * Origin). Struktur wie bei `_isQuotaError` — je nach Pfad steht der Name
     * direkt auf `e` oder im von Dexie gekapselten `e.inner`.
     */
    function _isVersionError(e) {
        if (!e) return false;
        if (e.name === "VersionError") return true;
        return Boolean(e.inner && e.inner.name === "VersionError");
    }

    /*
     * Refs #2060: Die Meldung fuer genau diesen Zustand. Ohne sie rejecten
     * schlicht ALLE Store-Operationen, die Offline-Daten liegen unerreichbar
     * auf dem Geraet, und die Nutzerin sieht je nach Aufrufer nichts oder
     * etwas Kryptisches — obwohl der Zustand trivial heilbar ist (Update
     * ziehen). Der Text kommt wie beim Service-Worker-Toast als
     * `data-i18n-*`-Attribut vom `<body>` (base.html, Refs #1412); die Form
     * ist bewusst dieselbe wie dort (fixierter Toast unten rechts,
     * wegklickbar), damit zwei Update-Hinweise nicht wie zwei verschiedene
     * Dinge aussehen. `role="alert"` statt `status`: hier ist die Anwendung
     * offline unbrauchbar, das darf nicht bis zum naechsten Vorlesen warten.
     */
    const UPDATE_TOAST_ID = "offline-db-update-toast";
    let _updateRequiredReported = false;

    /*
     * Refs #2060: Deutscher Rueckfall-Text — dokumentierte Ausnahme nach dem
     * Muster von htmx-errors.js (`GENERIC`/`RATE_LIMITED`): eine statisch
     * ausgelieferte Datei kennt die Sprache der Nutzerin nicht.
     *
     * Der Regelfall bleibt das uebersetzte Template-Label; es GEWINNT, wo es
     * existiert — und das tut es in drei der fuenf Layouts, die offline-db.js
     * laden: `base.html`, `auth/login.html`, `auth/password_change.html`.
     *
     * Ohne Label bleiben genau die beiden PRECACHTEN: der terminale
     * Offline-Fallback (`offline.html`) und die In-Place-Shells
     * (`offline_base.html`). Beide stehen im Shell-Hash-Guard (Refs
     * #1575/#1845) — dort kostet ein Attribut einen CACHE_NAME-Bump, also eine
     * release-weite Entscheidung. Bis dahin traegt der Rueckfall die Meldung.
     *
     * Genau dort ist die Meldung am noetigsten: Ein Versionskonflikt macht die
     * Anwendung offline unbrauchbar, und der Zustand ist trivial heilbar —
     * aber nur, wenn jemand es sagt. Schweigen war der Zustand VOR diesem Fix.
     * Der Text hier ist wortgleich mit dem msgid in base.html; ein Guard
     * (src/tests/test_i18n_offline_db_update.py) haelt beide zusammen.
     */
    const UPDATE_REQUIRED_FALLBACK =
        "Die lokal gespeicherten Daten stammen aus einer neueren Programmversion. " +
        "Bitte die Seite neu laden, um die Anwendung zu aktualisieren.";
    const DISMISS_FALLBACK = "Schließen";

    function _showUpdateRequiredToast() {
        if (!document.body || document.getElementById(UPDATE_TOAST_ID)) return;
        const label = document.body.dataset.i18nDbUpdateRequired || UPDATE_REQUIRED_FALLBACK;
        // Der Abweis-Text: eigener Schluessel zuerst, sonst der des
        // Service-Worker-Toasts (gleicher msgid, auf den meisten Layouts schon
        // da), sonst der Rueckfall. Der eigene Schluessel existiert fuer
        // Layouts OHNE Worker-Toast — dort waere dessen Attributname falsch.
        const dismissLabel =
            document.body.dataset.i18nDbUpdateDismiss || document.body.dataset.i18nSwDismiss || DISMISS_FALLBACK;

        const toast = document.createElement("div");
        toast.id = UPDATE_TOAST_ID;
        toast.setAttribute("role", "alert");
        toast.className =
            "fixed bottom-4 right-4 z-50 max-w-sm bg-red-600 text-white " +
            "rounded-lg shadow-lg p-4 flex items-center gap-3";
        // Refs #2387 (Muster #1386): sichtbarkeitskritische Eigenschaften
        // zusaetzlich inline — fehlen die nur hier verwendeten Klassen in der
        // ausgelieferten styles.css, laege der Toast sonst unter dem
        // Seitenende. Die Inline-Werte sind bewusst fuehrend und entsprechen
        // den Klassenwerten (bottom-4/right-4 = 1rem, z-50; Farben ueber die
        // Theme-Variablen von bg-red-600/text-white, Hex nur als Rueckfall,
        // etwa auf Seiten ohne styles.css); die Klassen tragen die uebrige
        // Gestaltung.
        toast.style.position = "fixed";
        toast.style.bottom = "1rem";
        toast.style.right = "1rem";
        toast.style.zIndex = "50";
        toast.style.backgroundColor = "var(--color-red-600, #dc2626)"; // bg-red-600
        toast.style.color = "var(--color-white, #fff)"; // text-white

        const text = document.createElement("span");
        text.className = "text-sm";
        text.textContent = label;
        toast.appendChild(text);

        const dismissBtn = document.createElement("button");
        dismissBtn.type = "button";
        dismissBtn.className = "text-sm underline";
        dismissBtn.textContent = dismissLabel;
        dismissBtn.addEventListener("click", function () {
            toast.remove();
        });
        toast.appendChild(dismissBtn);

        document.body.appendChild(toast);
    }

    function _reportUpdateRequired() {
        if (_updateRequiredReported) return;
        _updateRequiredReported = true;
        // eslint-disable-next-line no-console
        console.error(
            "[offline-store] Die lokale Datenbank ist neuer als dieser Programmstand " +
                "(VersionError) — App-Update erforderlich."
        );
        if (document.readyState === "loading") {
            document.addEventListener("DOMContentLoaded", _showUpdateRequiredToast, { once: true });
        } else {
            _showUpdateRequiredToast();
        }
        window.dispatchEvent(new CustomEvent("offline-db-update-required"));
    }

    // Refs #2626: a failed open must not stay cached. Dexie swallows an error of
    // its post-open schema read and reports a successful open although the table
    // handles were never initialised (`table.core` stays undefined) — every later
    // access then fails with a TypeError and only a reload helped. The ready hook
    // turns that state into a regular failed open. After ANY failed open the
    // handle is reset (one macrotask later, so that accesses already waiting on
    // the failed open settle first and cannot spin) and the next access opens the
    // store again; a repeated failure rejects again and reaches the caller as before.
    // The ready hook is deliberately not sticky: it only guards the first successful
    // open, later re-openings are not checked by it.
    db.on("ready", function () {
        if (db.tables.some(function (table) { return !table.core; })) {
            throw new Error("StoreOpenIncomplete");
        }
    });

    let _resettingFailedOpen = false;
    db.on("close", function () {
        // hasFailed() is true here only for a close caused by a failed open. A
        // deliberate db.close() on a handle that had failed before would be reopened
        // by the reset below; this is safe because the app never calls close() or
        // delete() on this Dexie handle itself.
        if (_resettingFailedOpen || !db.hasFailed()) return;
        _resettingFailedOpen = true;
        window.setTimeout(function () {
            try {
                // A version conflict is permanent until the app is updated.
                if (db.hasFailed() && !_updateRequiredReported) {
                    db.close({ disableAutoOpen: false });
                }
            } finally {
                _resettingFailedOpen = false;
            }
        }, 0);
    });

    /*
     * Refs #2060: Das Oeffnen ist der EINE Ort, an dem der Versionskonflikt
     * entsteht — hier abgefangen statt in acht Aufrufern erraten. Dexie
     * oeffnet ohnehin lazy bei der ersten Operation, und die faellt auf jeder
     * Seite an (sync-orchestrator.js prueft beim Start Zaehler); das
     * vorgezogene `open()` legt also keine Datenbank an, die nicht ohnehin
     * angelegt wuerde. Andere Oeffnungsfehler werden hier bewusst nur
     * verschluckt, damit keine unbehandelte Rejection entsteht — sie
     * erreichen ihre Aufrufer unveraendert ueber deren eigene Operation.
     */
    db.open().catch(function (e) {
        if (_isVersionError(e)) _reportUpdateRequired();
    });

    // Refs #1838: EINE Fassade — hier angelegt, die Schwester-Module haengen
    // ihre Exporte per Object.assign daran.
    window.offlineStore = Object.assign(window.offlineStore || {}, {
        db: db,
        putEncrypted: putEncrypted,
        getDecrypted: getDecrypted,
        listDecrypted: listDecrypted,
        // Refs #3361 — unsent work whose key has ended
        listNotices: listNotices,
        discardNotice: discardNotice,
        assertOwnRow: assertOwnRow,
        claimForTransfer: claimForTransfer,
        deleteRow: deleteRow,
        deleteConfirmedDraft: deleteConfirmedDraft,
        purgeAll: purgeAll,
        purgeExpired: purgeExpired,
        purgeExpiredBundles: purgeExpiredBundles,
        count: count,
        // Refs #1760 — unverschluesselte Steuer-Metadaten (kein PII, kein Key noetig)
        getMetaValue: getMetaValue,
        setMetaValue: setMetaValue,
        TTL_MS: TTL_MS,
        MAX_OFFLINE_CLIENTS: MAX_OFFLINE_CLIENTS,
        // F-05 (#1425) — Lesepfad-Gate vergleicht dagegen, siehe _isSchemaMismatch
        BUNDLE_SCHEMA_VERSION: BUNDLE_SCHEMA_VERSION,
        // Refs #1520/#1499 — Facility-Meta-Bundle-Gate, siehe _isFacilitySchemaMismatch
        FACILITY_BUNDLE_SCHEMA_VERSION: FACILITY_BUNDLE_SCHEMA_VERSION,
    });

    // Refs #1838: Verbrauchbarer interner Kanal fuer die Schwester-Module —
    // Muster crypto_session._link() (R8, #1476): take() liefert die privaten
    // Helfer je Abholung genau einmal. Der Kanal entwaffnet sich DREIFACH
    // (Integrationsfenster-Review #1838 — das fruehere alleinige Abraeumen
    // durch offline-store.js liess den Slot samt _crypto-Orakel unbefristet
    // auf window liegen, wenn genau DIESE Datei nicht laedt):
    //   1. take() schliesst bei erschoepftem Budget selbst ab (loescht den
    //      window-Slot);
    //   2. budget-unabhaengig entwaffnet DOMContentLoaded (+ pagehide) —
    //      der Parser feuert es erst, NACHDEM alle parser-blockierenden
    //      <script src>-Tags ausgefuehrt sind. Ein setTimeout(0) traegt diese
    //      Garantie NICHT: beim Warten auf ein noch nicht bereites
    //      Schwester-Script spinnt der Parser das Event-Loop und fuehrt
    //      faellige Timer AUS (WHATWG-HTML); unter dem cache-first-SW der
    //      Offline-Seiten empirisch reproduziert — der 0ms-Disarm feuerte
    //      ZWISCHEN den Tags und entwaffnete den Slot vor den Abholern
    //      (Verify-Pass zu c6d451bd). Ausserhalb eines laufenden Parses
    //      (readyState nicht "loading", z.B. Test-Harness via dynamic
    //      import) bleibt der Makrotask-Fallback;
    //   3. offline-store.js loescht als letzte Datei zusaetzlich (Guertel +
    //      Hosentraeger, deckt exotische Timer-Unterdrueckung ab).
    // Ein spaeter injiziertes Skript findet weder den Slot noch die
    // Primitive; die Fassade selbst traegt NIE Krypto-Interna (vitest-Pins:
    // offline-store-split.test.mjs). Der Slot traegt NUR die 19 von den
    // Schwestern tatsaechlich destrukturierten Schluessel und ist
    // eingefroren — wer ihn abgreift, bekommt nicht mehr als noetig und
    // kann ihn nicht als Schmuggelpfad mutieren.
    // _TAKE_BUDGET == Anzahl der Schwester-Module (Refs #1838-Schnittplan).
    const _TAKE_BUDGET = 3;
    let _takesLeft = _TAKE_BUDGET;
    let _internals = Object.freeze({
        db,
        _crypto,
        _aad,
        _isTransientDecryptError,
        _isExpired,
        _isSchemaMismatch,
        _isQuotaError,
        _UNSYNCED_EVENT_STATUS,
        FACILITY_ROW_KEY,
        ROSTER_ROW_KEY,
        FACILITY_BUNDLE_SCHEMA_VERSION,
        CLIENT_REQUEST_PREFIX,
        putEncrypted,
        getDecrypted,
        listDecrypted,
        purgeExpired,
        _owners,
        _removable,
        _openPayload,
        _replaceCheck,
        assertOwnRow,
    });

    function _disarmInternals() {
        _internals = null;
        _takesLeft = 0;
        delete window.__offlineStoreInternals;
    }

    window.__offlineStoreInternals = {
        take() {
            if (_takesLeft <= 0 || _internals === null) return null;
            _takesLeft -= 1;
            const handed = _internals;
            if (_takesLeft === 0) _disarmInternals();
            return handed;
        },
    };
    if (document.readyState === "loading") {
        // Browser-Pfad: siehe Punkt 2 der Entwaffnungs-Doku oben.
        document.addEventListener("DOMContentLoaded", _disarmInternals, { once: true });
        window.addEventListener("pagehide", _disarmInternals, { once: true });
    } else {
        // Nicht-Parser-Kontext (Test-Harness laedt per dynamic import bei
        // readyState "complete"): Makrotask-Fallback. Seit #1994 erzwingt der
        // Verbund-Harness tests/js/_offline_store_modules.mjs den echten
        // DCL-Pfad (readyState "loading"); diesen Fallback nimmt nur noch
        // loadPartial() in tests/js/offline-store-split.test.mjs.
        window.setTimeout(_disarmInternals, 0);
    }
})();
