# ADR-015 — backup codes and authenticator replacement

This excerpt translates the current contract in [the German ADR-015](../../adr/015-mfa-totp.md).

Ten codes carry 128 bits of input randomness each (22 Base64url characters). Store only `base64url(HMAC-SHA256(server_key, code))[:16]`, a 96-bit prefix whose purpose-separated key derives from `SECRET_KEY`. A database digest alone is no offline verification oracle without this server key. Earlier SHA digests and the old input format are rejected; no legacy-data migration is provided. Changing `SECRET_KEY` also invalidates issued codes. Generate fresh codes while TOTP works; otherwise use the admin MFA reset.

A backup-code sign-in confirms the existing factor and does not change devices. **Neues Gerät einrichten** (set up a new device) uses `/mfa/change-device/`, also with mandatory 2FA, after verified existing MFA and sudo with password plus TOTP or backup code. Only acknowledgement of new backup codes removes previously confirmed TOTP devices; passkeys remain. `MFA_ENABLED` records the number replaced and confirms session revocation with `sessions_revoked: true`. Voluntary deactivation returns from sudo to a confirmation page whose GET removes nothing and whose protected POST disables the factor. Device change and voluntary deactivation revoke all other signed-in sessions of this account without a session scan; they are signed out on their next request. The initiating session stays signed in and receives a new session ID. The factor change, revocation and audit are committed together; on failure the previous factor remains valid and confirmation can be retried. The password stays valid; previously issued password-reset and invitation links may become invalid because of the hash change. The offline salt is unchanged. Offline devices without a connection cannot be remotely erased; on reconnection the existing revocation check requires signing in again and holds pending transmissions. Without a usable second factor, the admin reset remains the fallback.

Anonymous backup-code unlocking uses 5/min per IP and 10/h per normalized username without increasing device throttling; authenticated device throttling remains. Admin MFA reset is independent of the bounded session scan. A user-to-session index remains a post-1.0 idea.

<!-- translation-source: docs/adr/015-mfa-totp.md -->
<!-- translation-version: v0.99.12 -->
<!-- translation-date: 2026-10-23 -->
**Configuration changes.** Sudo protects writes to document types, field templates and their assignments, and committing a CSV import. Facility administrators can open lists, type details and the import preview directly. #2782

<!-- source-hash: 42e98a2150529099f520aab4d5453646dfcd0c62 -->
