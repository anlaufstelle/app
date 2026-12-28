# FAQ — retention, erasure, offline work and statistics

This English FAQ covers sign-in help for archived facilities, document type defaults, the Timeline, the Contacts list, the updated retention topic, the offline key lifetime
and revocation check addendum and the statistics guidance. Other topics remain in the
[German FAQ](../faq.md); see the [English user guide](user-guide.md) for daily work.

## Why does the sign-in page mention archived facilities?

The app and the admin site show the same help for a wrong password, a locked account and an archived facility. The message does not tell you which applies. If your facility has been archived, contact the system administrator to reactivate it. Unlocking the account alone will not restore access.

## How do I set a default document type?

Open **Management → Settings → Document types**. Set **Default document type for contacts and events** or the defaults for people, cases, episodes, tasks and knowledge articles. New forms preselect the configured type and load its fields when your role can use it.

## Which date format should I enter?

With JavaScript loaded, fields follow the application language: German `DD.MM.YYYY`, English `YYYY-MM-DD`; times use the 24-hour clock (`HH:MM`, also `:SS` where second precision is supported). Correct invalid calendar dates and values outside the field bounds before saving. Without JavaScript, the native field uses the browser display.

Use the button next to the field to open the browser’s date or time picker.

## Timeline and shift selection

The Timeline is at `/timeline/`; the home page for your role is at `/`. The date and **Shift** select share one header. Open **Handover** from the sidebar or from **More → Handover** on phones. Choose **All day** or a configured shift with times; night shifts show `(+1)` after the end time. The shift matching the current time is selected when opening the page. On a phone, tap date/shift to open the selection sheet; **Esc** closes it and returns focus.

Below it, the **key figures row** shows contacts for the selected day and shift without tally entries, tallies in the live window, and your own open and overdue tasks. Figures with arrows open the corresponding lists; active facility bans appear as a red figure with detail rows below. When viewing a different selection, the hint returns **to the current shift**, or **to today** outside a running shift. The handover holds the full shift summary.

Tap a **tally tile** to count: **+1** saves directly, **+ …** opens the required number fields. **Undo** remains available for 60 seconds after the last tally. In the feed, one expandable row per hour shows the total and counts by type; **Show counted contacts** opens the corresponding contacts list. See the [Timeline user guide](user-guide.md#2-timeline).

## Contacts list

### Where is the list, and what can it not do?

Select **Events** in the work area of the sidebar, or **More → Events** on mobile (`/events/`). The contact figure in the Timeline carries over day, document type and shift and excludes tally entries; the counted figure opens tally contacts in the live window. From Assistant upwards, the list supports periods across multiple days and other team members’ entries, with the same facility scope and sensitivity limits as the Timeline. Case selection and display require Social worker or higher.

Search covers only **pseudonym and event search text**, from two characters onwards. Encrypted or effectively elevated/high field values, case titles and file contents are excluded. In the filter, choose **Person** and **Case** through search fields for pseudonym and case title with at most 30 matches; if there are more, a note says so. Expand rows to see permitted field values; the **ID** at the entry opens the detail page. Use the search field in the header to search; **Today | Week | Month | Period** and **Filters** are in the toolbar above the list. Changes apply immediately, or through **Filter** without JavaScript; **Person** and **Case** cannot be chosen without JavaScript. Chips remove individual filters, and **Entry channel** separates tallies from other contacts. The result count and day headings show full filtered totals, even across page boundaries. The list offers no export; its only bulk action, from Social worker upwards, is deleting entries or requesting their deletion. List and filter requests create no audit entry, unless you show dynamic person or case columns. Filters stay in the address across pagination and Back/Forward. See the [Contacts list user guide](user-guide.md#contacts-list) and its [permissions table](user-guide.md#who-can-do-what).

## Retention and erasure

### How do retention periods work?

The regular daily `enforce_retention` run deletes anonymous and pseudonym-only
events after expiry. Events with additional details receive proposals;
two different eligible people with deletion confirmation permission must approve deletion. Deferral
protects until its date; rejection permits a new proposal no earlier than the
retry interval (default 365 days). Automatic approval remains opt-in.

The run creates the proposal. Manual approval requires two different active people from the same facility, each with the Manager or Application support role and deletion confirmation permission. The first approval leaves the proposal pending (PENDING, “1 of 2 approvals”); only the second, different person gives final approval (APPROVED). With only one eligible account, it remains at “1 of 2”; the first approval alone never permits deletion. Deferral, legal hold (including from person, case or event records) and rejection discard the first approval with an audit record; a new manual approval workflow requires both approvals again. The facility designates at least two eligible accounts. The “Approvers for the retention run” compliance card checks role and count (0 = critical, 1 = warning, at least 2 = OK). The “Approvers for deletion requests” card still counts active deletion-request approvers regardless of role. Exception: the facility may explicitly enable auto-approval after repeated deferrals (opt-in, off by default); after the configured maximum number of deferrals and expiry of the follow-up date, the run approves without a second person. Holds and Art. 18 restrictions protect this path as well.

Without a case the period starts at the event date; in an open case at last
substantive activity (fallback creation); in a closed case at closure. A document
type maximum period shortens only: the earliest deadline wins. Holds and Art. 18
protect retention deletion, person anonymization and history redaction. Lead and
application support create/lift holds directly in person, case and event records;
system administration can lift them in the system list.

Without events, the `retention_identified_days` inactivity period applies only to pseudonym-only people without open cases. The anchor is the latest person change (`updated_at`), substantive case activity (`last_activity_at`), task change or attachment change on the person or case (creation, replacement or removal). People with additional details without events are excluded from automatic anonymization; the proposal path currently supports only events, and automatic retention enforcement for these people is missing. Pseudonym-only people without events but with an open case are excluded from the inactivity path. The facility regularly reviews people with additional details without events and submits a deletion request where necessary; it records the review interval in the deletion concept. See [`anonymization.py`](../../src/core/retention/anonymization.py).
Completed deletion, merge and downgrade requests expire after a configurable
1095 days; pending requests remain. Audit without a facility expires after the
installation period `AUDITLOG_SYSTEM_RETENTION_MONTHS` (24 months, 0 = off).
Documented permanent exceptions remain protected. Facility audit rows for
targets under active holds survive cleanup.
Monthly statistics remain without expiry, including after manual event deletion.
Person records and trash show pending history versions after anonymization.

### How do I delete a milestone?

Staff and higher roles can expand the outcome goal and the milestone in an open case without a legal hold. Select **Delete** and confirm with **Delete** in the same row.

## Offline key lifetime and revocation check

**Offline key and revocation check** (#2528). The non-extractable `CryptoKey` derived from the password and server salt remains stored in browser IndexedDB across tab, browser and device restarts. “Non-extractable” prevents export through WebCrypto; protecting the stored key against access to the browser profile depends on **device encryption and screen locking**, which are mandatory for offline devices. Derivation freezes an absolute deadline using the facility's `session_absolute_hours` (default 12 hours). Activity and navigation never extend it. The app checks on load, before decryption/storage/replay, on tab return and every 60 seconds. At expiry it removes the key and displays “Offline key expired — please sign in online”; unsent work stays encrypted and becomes readable after another online sign-in with the same password and salt. The idle window still applies separately. Missing or invalid expiry metadata blocks access; bundles without valid `expiresAt` are expired. An observed backwards device clock locks the key, but clock manipulation remains a residual risk. A powered-off app cannot remotely delete the key.

An HTTP/network/processing error fetching revocations (including 500/429), or an invalid response structure, pauses queue and edit replay: “Synchronization is waiting for the revocation check”. The blocking state is stored in local IndexedDB. Each replay run also requires its own fresh, structurally valid, successfully applied and persisted revocation check; an earlier approval never authorizes a later run or another tab, even when metadata writes and fallback deletion both fail. Missing or unreadable metadata blocks replay; recovery from a read failure also requires another successful check. The next sync sequence checks again, as does a direct save from the offline client record. A failed check preserves unsent work in encrypted form. Existing idempotency keys remain intact, and the server gates (422 for revoked people, 409 for status conflicts) remain authoritative. Device encryption does not replace these server checks.

## Can I edit existing tasks offline?

Open a locally available task by its title in the **Tasks** list. With edit permission, you can change tasks with or without a linked person. If you have permission to change status, you can do so in the list. On sync, Anlaufstelle checks whether anyone changed the task in the meantime. If there is a conflict, review it under **Unsynced changes**.

## Statistics FAQ

### 18a. Where can I find guidance on reports?

The [User Guide § 7](https://github.com/anlaufstelle/app/blob/main/docs/en/user-guide.md#7-statistics-and-export) explains how to create reports. Its overview covers these sections:

| Section | Contents |
|---|---|
| [The three tabs at a glance](https://github.com/anlaufstelle/app/blob/main/docs/en/user-guide.md#the-three-tabs-at-a-glance) | Tasks, shared period and reasons for differing figures |
| Statistics dashboard | Period selection, year navigation, charts and document type filter |
| Event list / PDF export | Personal event CSV in the Overview; report PDFs in Dataset reports |
| Example activity report | Fixed-layout example, explicitly not a binding official report |
| Dataset reports (CSV / JSON / XML / PDF) | Select card, preview, download; completeness notes and k-anonymity |
| General key figures | Dataset report card; live evaluation with small-count suppression |
| [Releases](https://github.com/anlaufstelle/app/blob/main/docs/en/user-guide.md#releases-manager--admin) | Marked file releases and overlap warnings |

**The main pitfall: two data sources.** The example activity report PDF reads monthly aggregates with live fallback; its preview and CSV/JSON/XML, and other reports, are live. Monthly aggregates can preserve event counts after retention deadlines, but distinct persons are counted live across the entire period, not added month by month. Reports state source and population; cards explain format differences.

For operating reports, see [Admin Guide § 8](https://github.com/anlaufstelle/app/blob/main/docs/en/admin-guide.md#8-statistics-snapshots--materialized-view). For developing backends, see the [plugin guide](https://github.com/anlaufstelle/app/blob/main/docs/en/reporting-plugins.md).

### 18c. Why does Statistics have three tabs — and why do they show different figures?

The three tabs serve different tasks:

- **Overview:** internal key figures, charts and tables without small-count suppression; top persons are shown by pseudonym. The **Event list (CSV, internal, with pseudonyms)** contains personal event records.
- **Dataset reports:** specialist evaluations with preview and CSV/JSON/XML/PDF, including **General key figures** and **Sum of number fields**. Small counts are suppressed and person pseudonyms are absent; this alone does not guarantee anonymity.
- **Releases:** marked file releases with reporting periods and warnings about distinct, overlapping periods of the same report. Previews and sharing outside the application are absent.

Switching tabs keeps the period. Releases lists releases regardless of it; the document type filter affects only the Overview and its event list.

Report administration offers settings for report cards, columns and permitted display formats. The example chart marks suppressed values as gaps. [Configure facility reports](admin-guide.md#configure-facility-reports).

Figures can differ due to **suppression**, different **populations** and **data sources**. Live queries see only current records. Monthly aggregates can preserve deleted event counts; the example activity report PDF uses them with live fallback, while its preview and other formats are live. Distinct persons are counted live across the entire period, not added from monthly values. Check source and population for each report and format.

Releases displays 50 entries per page; warning checks consider all matching releases still recorded for the same artifact. Identical periods do not trigger a warning but can differ after changes to records. Different recipients are organisationally less risky only if files are not combined. The history is not a complete record of all sharing.

Decision aid: [User Guide § 7 “The Three Tabs at a Glance”](https://github.com/anlaufstelle/app/blob/main/docs/en/user-guide.md#the-three-tabs-at-a-glance). Details: [Releases](https://github.com/anlaufstelle/app/blob/main/docs/en/user-guide.md#releases-manager--admin). Release rules: [Admin Guide § 8](https://github.com/anlaufstelle/app/blob/main/docs/en/admin-guide.md#releasing-reports-what-you-need-to-know).

<!-- translation-source: docs/faq.md -->
<!-- translation-version: v0.99.17 -->
<!-- translation-date: 2026-12-27 -->
<!-- source-hash: 7c79dad830bbcb1ac2a21a793ab413fbb402b5f3 -->
