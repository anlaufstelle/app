# Disaster recovery — key rotation and escrow

This excerpt translates the key rotation requirements in the [German recovery guide](../disaster-recovery.md#4-schlüssel--und-secret-wiederbeschaffung).

An older backup set can contain database fields and attachments encrypted under several key generations. Restore requires every key used in that set in `ENCRYPTION_KEYS`, even after the live data has been fully rotated using `reencrypt_fields` and `reencrypt_files`. Rotation does not change existing backups. Keep the key history in escrow separately from backups until the last affected local or off-site set actually expires; longer retention requires longer key retention. A restore using only today's primary key can otherwise leave contents unreadable. Follow [Ops Runbook § 9.5](ops-runbook.md#file-rotation-and-old-key-removal), including its import/staging limits, before removing keys from the active ring. Backup encryption uses the separate `BACKUP_ENCRYPTION_KEY`; successful backup HMAC verification does not prove inner field or attachment decryption.

Field and file encryption uses `ENCRYPTION_KEYS`, a comma-separated ring of Fernet keys (one entry for a single key; the first entry encrypts). A non-empty `ENCRYPTION_KEY` value prevents startup and produces a rename hint.

A **new** `DJANGO_SECRET_KEY` is technically permitted (it ends existing sessions and signatures); recover the old value where possible. Offline entries that a device can no longer open with its key are then assigned to no account: they stay like entries of another account and do not appear as a line without content.

## Audit anchor and media verification

The audit high-water mark uses `DJANGO_AUDIT_HWM_PATH` or the Compose default `/data/audit_hwm.json`, including when the variable is empty or absent. It lives on the separate `audit-anchor` volume. Maintenance services write it; `web` has read access. Initialize the signed anchor before the first backup and preserve the original `DJANGO_AUDIT_HASH_KEY` for recovery. Follow [Ops Runbook § 6.7](ops-runbook.md#67-back-up-and-verify-the-audit-high-water-mark-refs-2022) for volume permissions, migration of an existing anchor and the limitation that this does not protect against the host or owner.

Current `backup.sh` aborts with exit code 1 before publishing a set if the anchor is missing, empty or unreadable. Older sets may lack `audit_hwm-<timestamp>.json`; restoring one is incomplete, and the anchor verification step cannot run. Check the set first and choose an older complete set if necessary.

`restore.sh` uses the configured anchor path or the default and aborts before changes if the set lacks the anchor copy. Restoration still requires confirmation (`--yes` or `RESTORE_CONFIRM=ja`). On a host without a custom anchor path, the explicit `--skip-audit-anchor` option restores without checking or importing the anchor; subsequent anchor verification cannot run. If `DJANGO_AUDIT_HWM_PATH` is set, the option does not bypass checking or importing that anchor. The production recovery drill uses the default even without a custom path: a missing or invalid copy produces `FAIL`, exit code 1 and no compliance evidence. The development backup format has no anchor and remains a drill with gaps (exit code 2). Record the source and reconstructed environment's actual anchor paths, whether custom or default, in the drill report.

**Verification writes state.** A successful `verify_audit_chain` run advances the configured anchor and adds `AUDIT_CHAIN_VERIFIED` to the system chain. `--require-anchor` also writes. The command has no read-only mode. Preserve the original set and the old operational anchor before running it.

On a freshly set up instance the system chain is not anchored by the first regular verification run; only the second run anchors it, which is why the admin guide asks for two runs before the first backup. An older set created after a single run, before backups checked anchor coverage, carries no anchor for that chain, so its `--require-anchor` run aborts on every repetition with the same message and repeating step 4b does not help. Prefer a newer complete set that passes — at the latest the first backup after the second regular `verify_audit_chain` run is unaffected. If there is none, run the verification **once** without the switch, record the deviation in the restore or drill report, and then repeat `--require-anchor`. That run still checks every chain for which the anchor holds a tail against it and only re-anchors chains without an anchor, unchecked; it does not recreate an anchor the set never had.

Media archive verification runs in one disposable maintenance container while `web` and `cron` remain stopped. Its temporary working directory is on the persistent `/media` volume, outside `MEDIA_ROOT`, and is removed afterwards. The German guide's verification command uses `/media/media-verify-$RESTORE_TIMESTAMP` and `${MEDIA_ROOT_CONTAINER:-/media/media}`. Compare SHA-256 and size of the encrypted files with the authenticated archive; original filenames and plaintext sizes require the separate download check. See the [German recovery steps](../disaster-recovery.md#schritt-4--db-backup-entschlüsseln--wiederherstellen) for the complete procedure.

## Media archive lost: restore with `--accept-missing-media`

If a set with file attachments lacks its media archive, `restore.sh` stops: during the preflight checks if the manifest requires the archive, otherwise after the database import and before the switch. In both cases the previous database stays active (#3342).

The `--accept-missing-media` option is right only if the archive is **lost for good** (the off-site destination has no copy either) and the **media volume still exists**. On a brand-new host the volume is empty: the database then refers to attachments that no longer exist. If there is another complete set, consider whether its state is the better choice.

1. **Before the restore**, make a separate copy of the media volume (for example a `tar` of `MEDIA_ROOT_CONTAINER`). The restored database does not know files uploaded after the backup; `cleanup_orphan_storage_files` deletes them once the `cron` service runs.
2. **Start the restore without the second argument.** `--yes` alone is not enough; a non-interactive run needs the option explicitly as well:

   ```bash
   sudo ./scripts/ops/restore.sh --yes --accept-missing-media \
       backups/daily/anlaufstelle_YYYY-MM-DD_HHMMSS.sql.gz.enc || exit 1
   ```

   Before the switch the script states how many attachments the restored database has and how many of their files are missing from the media volume. If it could not check the volume, it says so. It then switches without asking again and leaves the volume unchanged.
3. **Check the attachments** after step 4b and after the migrations of step 5, but before starting `web` and `cron` ([steps 4b and 5 (DE)](../disaster-recovery.md#schritt-4b--audit-hwm-zurückspielen-und-kette-prüfen)). The run decrypts every attachment without changing files, reports missing and unreadable ones by their ID and writes one audit log entry:

   ```bash
   # Full Compose file list in fixed order (admin-guide § 1).
   compose_files=(-f docker-compose.prod.yml)
   [[ ! -f compose.legal.yml ]] || compose_files+=(-f compose.legal.yml)
   [[ ! -f compose.override.yml ]] || compose_files+=(-f compose.override.yml)
   # Let Compose read the complete opt-in list from the environment or .env.
   if [[ -n "${COMPOSE_FILE:-}" ]] || { grep -E '^[[:space:]]*(export[[:space:]]+)?COMPOSE_FILE[[:space:]]*=' .env | tail -n1 | grep -qE "^[^=]*=[[:space:]]*[\"']?[^[:space:]\"'#]"; }; then
       compose_files=()
   fi
   docker compose "${compose_files[@]}" run --rm maintenance reencrypt_files --dry-run
   ```

   Missing files can only be recovered from another backup set. Otherwise record the loss in the restore report and inform the management of the affected facility; the organisation decides whether a notification under Art. 33 GDPR is required.
4. **Create a new backup** (`backup.sh`) once the stack is running and check that it includes the media archive. The old set stays without one.

The option covers only the absence of the archive. If the manifest binds an archive and it lies next to the dump, the script requires it as the second argument; an archive that is passed is checked in full with or without the option, and a damaged or incomplete one still stops the restore. If an archive that the manifest does not bind lies next to the dump, the script names the file as present and not bound before the confirmation and continues without it: nothing proves that it belongs to this set, and the script rejects it as the second argument. If the attachments of the restored database cannot be read, or if it holds an invalid attachment path, the run stops before the switch even with the option, also when the media volume could not be checked.

For the restore proof (`mark_restore_verified`), **neither** value of `--media-scope` is correct after such a restore if the database has attachments, even if the media volume was complete: no media archive was checked. Leave `--media-scope` out (card: “not stated”) and name the missing archive in `--note`.


## Resuming an interrupted activation

Restore preflight, extraction and attachment checks use disposable `maintenance` containers and work while `web` is stopped. The German recovery command no longer starts `web` before restore. Before restoring over an existing installation, make a separate backup of the previous media. A successful media switch removes the previous media tree. Existing databases are preserved as `<POSTGRES_DB>_vor_restore_<timestamp>_<PID>`. What remains after an interrupted restore depends on the phase; first read the actual state from the existing database names (`\l` in `psql`).

After stopping writers and closing remaining connections, `restore.sh` advances the restored quick-exit revisions beyond those issued by the previous database. If the check or update fails, cleanup follows case 1 below. The previous database remains unchanged and `web` and `cron` stay stopped. Without a previous database or a revision sequence in the backup, ordering relies on the database clock. For a custom restore, follow [Ops Runbook § 2.3](ops-runbook.md#23-full-rollback-db-restore).

1. **After the recovery database was created, before the switch begins** (import, manifest comparison, media staging, attachment path check, stopping the services): on an error or a catchable signal (Ctrl-C, `kill`) the script **tries** to drop `<POSTGRES_DB>_restore_<PID>` and the staging directory, and the target stays unchanged. This cleanup does not report its own failures, and after a hard abort (`kill -9`, power loss, host reboot) it does not run at all. In both cases the database can stay behind, possibly incomplete but never active, and so can a staging directory `<MEDIA_ROOT_CONTAINER>.restore.<PID>`. The target is unchanged and the leftover can be dropped safely with `DROP DATABASE "<POSTGRES_DB>_restore_<PID>";` after acceptance. The repeat run creates a new one under its own PID.
2. **During the switch** (starts after the services were stopped, immediately before the first rename, and ends once the second rename succeeded): on an error or catchable signal the script does **not** drop the already verified `<POSTGRES_DB>_restore_<PID>`. It tries to restore the previous state under the target name and prints the `ALTER DATABASE` command to activate the verified state, plus the one to restore the previous state only if that restore did not succeed; if the second rename fails it also tries to rename the previous database back. This can fail, so the target name can be missing after a catchable as well as after a hard abort: the previous state is then `<POSTGRES_DB>_vor_restore_<timestamp>_<PID>` and the verified state is `<POSTGRES_DB>_restore_<PID>`. **Do not drop either.** Repeat the same restore command with `--yes` and the same signed archives; do not start `web` or `cron`. The run builds a new verified state, preserves an existing target and activates the new state even if the target name is missing.
3. **After the second rename:** no `<POSTGRES_DB>_restore_<PID>` exists any more; the backup state is active under the target name and the previous one is `<POSTGRES_DB>_vor_restore_<timestamp>_<PID>`. If anchor installation or media activation fails afterwards, the cleanup reports the resumable state instead of dropping a database; continue as described below. A hard abort in this phase leaves the same state, only without the message.

The preserved previous database is never dropped automatically; remove it with `DROP DATABASE` after acceptance.

If anchor installation or media activation fails after the database switch, the database already contains the backup, while media and the anchor may still differ. The error reports the reached `phase`, active and previous database, media, staging, previous media path, anchor and signed set. Validated media staging remains available. Keep `web` and `cron` stopped, fix the cause, and repeat `sudo ./scripts/ops/restore.sh --yes` with the same options and the same signed DB and media archives. Do not start `web` first. The repeat builds a new verified database and staging directory, installs the anchor again and activates media through maintenance containers. Further preserved databases may result. Wait for the final success message. Verify the imported anchor in [step 4b (DE)](../disaster-recovery.md#schritt-4b--audit-hwm-zurückspielen-und-kette-prüfen), then run migrations in step 5. Start the stack only if both succeed. Keep public access blocked until the smoke checks in section 7 pass. Then clean up leftover staging and preserved databases using the logged paths. This is a recovery path, not a shared transaction across PostgreSQL, media and the anchor. If media rollback itself fails, inspect both reported media paths manually.

<!-- translation-source: docs/disaster-recovery.md -->
<!-- translation-version: v0.99.15 -->
<!-- translation-date: 2026-12-23 -->
<!-- source-hash: e19a707c338be2e6d910eb1345f3a50265d86650 -->
