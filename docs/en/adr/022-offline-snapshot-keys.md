# Offline snapshot keys — lifetime, revocation check and demo bootstrap

This excerpt translates the offline key lifetime, revocation check, task assignment, demo key and shared account list addenda of the German source.

**Offline key and revocation check** (#2528). The non-extractable `CryptoKey` derived from the password and server salt remains stored in browser IndexedDB across tab, browser and device restarts. “Non-extractable” prevents export through WebCrypto; protecting the stored key against access to the browser profile depends on **device encryption and screen locking**, which are mandatory for offline devices. Derivation freezes an absolute deadline using the facility's `session_absolute_hours` (default 12 hours). Activity and navigation never extend it. The app checks on load, before decryption/storage/replay, on tab return and every 60 seconds. At expiry it removes the key and displays “Offline key expired — please sign in online”; unsent work stays encrypted and becomes readable after another online sign-in with the same password and salt. The idle window still applies separately. Missing or invalid expiry metadata blocks access; bundles without valid `expiresAt` are expired. An observed backwards device clock locks the key, but clock manipulation remains a residual risk. A powered-off app cannot remotely delete the key.

An HTTP/network/processing error fetching revocations (including 500/429), or an invalid response structure, pauses queue and edit replay: “Synchronization is waiting for the revocation check”. The blocking state is stored in local IndexedDB. Each replay run also requires its own fresh, structurally valid, successfully applied and persisted revocation check; an earlier approval never authorizes a later run or another tab, even when metadata writes and fallback deletion both fail. Missing or unreadable metadata blocks replay; recovery from a read failure also requires another successful check. The next sync sequence checks again, as does a direct save from the offline client record. A failed check preserves unsent work in encrypted form. Existing idempotency keys remain intact, and the server gates (422 for revoked people, 409 for status conflicts) remain authoritative. Device encryption does not replace these server checks.

## Offline task assignments

The person and facility snapshots keep separate `assignable_users` lists (#3316). Each task in a person snapshot (schema 5) also carries `assigned_to_visible`. The account ID filter requires `assigned_to_visible: true`. If the account IDs match, the server task’s boolean value applies. If the IDs differ or the server value is missing, the newer list according to `generatedAt` applies, including for local-only tasks. Only snapshots that can be decrypted, have not expired and contain an account list count. If the timestamps match, are missing or cannot be parsed, both valid lists must include the ID. If only one list is valid, that list decides. For tasks without a person or a valid person snapshot, only the facility list can apply. Without a valid list, there is no match. An HTTP 304 leaves the corresponding snapshot unchanged. A facility sync updates neither the person snapshot nor the choices in an open task form. **Superseded by the shared account list, see the [addendum of 2026-12-26](#addendum-2026-12-26-shared-account-list-refs-3330).**

## Addendum: Demo key after starting the demo

**Demo entry** (#2511): After “Start demo”, only demo mode (`DEMO_MODE`) derives the offline key from the publicly known demo password and the account-specific server salt; the absolute maximum lifetime also applies here. When starting the demo or switching facility or role, the server requests clearing of old browser storage via `Clear-Site-Data` as before; the destination page then derives the new key. If the account password differs, the start is rejected with a visible error before that clearing; salt-fetch or derivation failures are also displayed. If navigation interrupts preparation, the next authenticated page retries it; no demo restart is needed for this. An existing valid key is confirmed without deriving it again or extending its lifetime. The account password is never reset by this flow. Demo data is synthetic; the known password offers no confidentiality against other demo visitors.

Seed and offline bootstrap use the same runtime constant in `core.demo`. Every authenticated page after a successful demo start receives the public password data constant for the external auth bootstrap script until the browser confirms an available key through the CSRF-protected confirmation endpoint; there is no inline script literal. For demo bootstrap requests, the existing salt endpoint rechecks the mode and password match while retaining auditing and rate limiting. Outside `DEMO_MODE`, neither the data constant nor a demo bootstrap flag is created.

## Addendum 2026-12-26: Shared account list (Refs #3330)

The section “Offline task assignments” above, added for #3316, describes separate account lists from the person and facility snapshots. Since v0.99.16 this no longer applies. The device keeps one shared account list as its own encrypted row of the `facility` table (`offline-db.js`, `ROSTER_ROW_KEY`).

- **Writing:** Every stored person or facility snapshot with an `assignable_users` list writes it, unless the stored list is younger by server time. The comparison uses microseconds; at an equal time the list stored last applies. An answer without a readable time can only shorten an existing list. Otherwise two lists are no longer intersected. An HTTP 304 leaves the list unchanged.
- **Reading:** The offline record, the task list, the task form and the conflict view take assignee names only from this list (`offline-bundles.js`, `_currentRoster`). The task list, the task form and the offline record read it again after a sync and when the tab is shown again; the form keeps its draft.
- **Account ID filter:** `assigned_to_visible` applies to the assignment delivered by the server. A younger account list can take visibility away but not grant it. For a changed assignment, a missing server value and local-only tasks, the account list decides.
- **Removal:** The list goes with sign-out, with a facility snapshot refused by HTTP 401, 404 or 410, and after 48 hours. After that nobody can be named on tasks until a snapshot is stored again; older snapshots do not stand in.
- **Device from a version without the shared list:** Until the first newly stored snapshot, the youngest list of the existing snapshots applies, at an equal time their intersection. Before a person snapshot is removed, the device turns this list into the shared one.

Known limits (#3577, #3665):

- If the answer to an earlier person request arrives after a refused facility snapshot, its older list fills the emptied one again until the next younger snapshot, for at most 48 hours.
- On a device without the shared list, the list cannot be created while the storage is full or the key is not loaded. If the younger person snapshot is removed then, an older snapshot can name a hidden account again until the next snapshot is stored.
- A form that stays open after a new sign-in does not read the list again. The task form, and the record around an open form, name a hidden account until the page is reloaded.
- The list applies to task assignments. The name of a contact’s author (`created_by_display`) is part of the person snapshot and changes only with it.

<!-- translation-source: docs/adr/022-offline-snapshot-keys.md -->
<!-- translation-version: v0.99.16 -->
<!-- translation-date: 2026-12-26 -->
<!-- source-hash: 219697c983c6549fe8d7e6b90800a1c9a7909c52 -->
