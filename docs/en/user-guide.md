> This is the English translation of [user-guide.md](../user-guide.md).

# Anlaufstelle -- User Guide

This guide is intended for social workers, managers, and assistants working in open consultation hours and advice centers, drop-in centers, emergency shelters, awareness teams, women's shelters, youth work, and other low-threshold social service facilities that use Anlaufstelle.

This guide and the [FAQ](../faq.md) ([English offline excerpt](faq.md)) are linked inside the application under "Help" (`/help/`) (Refs #1904).

---

## Table of Contents

1. [Login and Password](#1-login-and-password)
2. [Timeline](#2-timeline)
   - [Tally](#tally)
   - [Work Center](#2a-work-center)
   - [Personal list views](#2b-personal-list-views)
   - [Knowledge base](#2c-knowledge-base)
3. [Documenting a Contact (Creating an Event)](#3-documenting-a-contact-creating-an-event)
   - [Files Overview](#3a-files-overview)
4. [Managing People](#4-managing-people)
5. [Hints and Tasks (Work Items)](#5-hints-and-tasks-work-items)
6. [Search](#6-search)
7. [Statistics and Export](#7-statistics-and-export)
8. [Installing the PWA and Working Offline](#8-installing-the-pwa-and-working-offline)
9. [Roles and Permissions](#9-roles-and-permissions)
10. [Case Management](#10-case-management)

---

## 1. Login and Password

### Signing In

> **Language before signing in:** Use **DE/EN** on the login page and demo selection to choose a language. Direct links with `?lang=en` or `?lang=de` also work on public pages without signing in. The choice is stored in the language cookie and survives sign-in or demo start; it does not change shared demo accounts’ language preferences. Without a visit choice, the account language applies after sign-in and German beforehand. Operator-provided legal texts are not translated automatically.

1. Open your facility's Anlaufstelle URL in a browser (e.g., `https://anlaufstelle.meine-einrichtung.de`).
2. You will be automatically redirected to the login page (`/login/`).
3. Enter your **username** and **password**.
4. Click **Sign In**.

> **Note:** If you were told to change your password on first login, you will be redirected to the password change page immediately after signing in.

> **Account locked after multiple failed attempts?** After **10 failed sign-in attempts within 15 minutes** from the same IP address, your account is locked for sign-ins from that address. System administration (`super_admin`) is exempt from this account lock; rate limits and 2FA are unaffected. During the lock the correct password is refused as well, and the login page shows the same message as for a wrong password; below it, every failed attempt shows the same notice that an account can be locked after several failed attempts and how to unlock it (#3232). The lock ends by itself once fewer than 10 failed attempts lie within the last 15 minutes -- without new failed attempts at the latest 15 minutes after the last one. Another attempt with a wrong or the correct password counts as well and keeps the lock in place. Independently, sign-in accepts at most 5 attempts per minute from the same IP address and 10 per hour for the same username; beyond that the browser shows only an empty error page (HTTP 429) instead of the login page, and only waiting until the time window ends helps. After ten failed attempts this is often what you see first; these rejected attempts do not count for the lock. You can lift the lock itself faster through three self-service options on the login page (Refs #869):
>
> - **Forgot password?** -- Classic reset by email. Setting a new password automatically unlocks your account.
> - **Unlock account by email** -- Sends an unlock link to your registered email address, valid for 30 minutes. No new password required.
> - **Redeem a backup code** -- If you have 2FA enabled, enter your username plus one of your backup codes. Each code is single-use.
>
> An unlock does not lift the sign-in limit of 10 attempts per hour per username; once it is used up, only waiting until the hourly window ends helps. If none of these options works, ask the application support of your facility to unlock the account (Management > Access). All actions are recorded in the audit log.

> **Has your facility been archived?** Contact the system administrator. Only they can reactivate the facility. The general sign-in error does not reveal whether your facility has been archived.

### Changing Your Password

1. Click your name at the foot of the sidebar (mobile: **More → Profile**) to open **My Profile**.
2. Select **Change Password** (URL: `/password-change/`).
3. Enter your current password.
4. Enter the new password twice.
5. Click **Change Password**.

> **Tip:** Choose a secure password (at least 12 characters, including upper and lower case letters and digits). The system enforces minimum requirements.

> **Inviting new users:** The first invitation for a new user now arrives as a token link (no more plaintext initial password). The first time you open the link, you set your own password.

### Two-Factor Authentication (2FA)

Anlaufstelle supports time-based one-time passwords (TOTP) as a second login factor. In production 2FA is mandatory for all roles: immediately for the system administration and the application support, and for manager, social workers and assistant after a transition period of 30 days from the first sign-in. During that period a notice reminds you from 14 remaining days on; afterwards sign-in leads directly to setup. Operations can change this role default, and the application support can additionally make 2FA mandatory immediately for individual accounts or the whole facility. Where there is no obligation, you can enable 2FA voluntarily.

**Initial setup:**

1. Name at the foot of the sidebar (mobile: **More → Profile**) → **My Profile → Manage 2FA** (URL: `/mfa/settings/`).
2. Click **Set up 2FA** -- a QR code is displayed.
3. Install an authenticator app and scan the QR code. Tested apps:
   - **Google Authenticator** (Android/iOS)
   - **Microsoft Authenticator** (Android/iOS)
   - **Authy** (Android/iOS/Desktop)
   - **FreeOTP / FreeOTP+** (Android, open source)
   - **1Password**, **Bitwarden**, **Proton Pass** (as built-in authenticator)
4. Enter the 6-digit code shown by the app and click **Confirm & activate**.
5. Store the displayed backup codes securely, select the required **I have stored the codes safely.** checkbox, and confirm. Setup is complete only after this step. If you leave the page first, the next attempt starts again at `/mfa/setup/`.

> **Tip:** If the QR code cannot be scanned, click **Enter secret manually** and copy the string into the app (field "Secret" / "Key" -- Base32, no spaces). In the app, pick type **TOTP / time-based**.

**Signing in with 2FA:**

1. Enter username and password as usual.
2. On the next page, enter the 6-digit code currently shown by the app.
3. Each code is valid for **30 seconds** -- if it expires, just use the next one.

After several incorrect entries, `django-otp` increasingly throttles further checks. A correct code can therefore also be rejected during that waiting period; wait for the lockout interval instead of entering more codes in quick succession.

**Disabling 2FA:**

Under `/mfa/settings/` > **Disable 2FA**. Your backup codes expire as well and no longer unlock the account. This is **not possible** if 2FA is mandatory for you -- through your role, your facility or your account. In that case, contact your administrator.

**Backup codes (for emergencies):**

When setting up 2FA, you receive **10 single-use backup codes**. Store them safely -- e.g., printed and kept in your wallet, or in your password manager. If you lose your phone or your authenticator app has been reset, you can enter a backup code instead of a TOTP code at the 2FA login screen. Each code only works once.

> **All codes used up or lost?** Contact the application support of your facility. They can reset your second factor: this removes all authenticator apps, passkeys and backup codes of your account and signs you out everywhere. Your password stays valid. If 2FA is mandatory for you, you set up 2FA and new backup codes at your next sign-in.

**Set up a new authenticator device:** After signing in with TOTP or a backup code, choose **Set up new device** at `/mfa/settings/`. If sudo is requested, enter your password and a current TOTP or another unused backup code. Scan the new QR code, confirm the new app's code, store the new backup codes and acknowledge them. Only acknowledgement replaces the previously confirmed authenticator devices; your passkeys remain. This works even with mandatory 2FA. A backup-code sign-in alone does not replace the device. Device change, voluntary deactivation and removing a passkey revoke all other signed-in sessions of this account without a session scan; they are signed out on their next request. Removing the last confirmed second factor is rejected. The initiating session stays signed in and receives a new session ID. The factor change, revocation and audit are committed together; on failure the previous factor remains valid and confirmation can be retried. The password stays valid; previously issued password-reset and invitation links may become invalid because of the hash change. The offline salt is unchanged. Offline devices without a connection cannot be remotely erased; on reconnection the existing revocation check requires signing in again and holds pending transmissions. Without a usable second factor, the admin reset remains the fallback.

**Removing a passkey and confirming the password again:** If removing a passkey requires confirmation again, enter your password and, if required, a current TOTP or unused backup code. You return to the 2FA settings afterwards. The passkey is still present; choose **Remove** again to carry out the action. The previously submitted action and its form data are not replayed automatically.

**Replace earlier backup codes:** Codes generated before this hardening are invalid. Generate new codes using your working authenticator app; without a usable factor, contact application support. A change of the server key (`SECRET_KEY`) also requires new codes.

**Passkey / security key (optional, in addition to the authenticator app):**

In addition to the authenticator app, you can register a **passkey** as a second factor -- e.g., your device's biometrics (fingerprint/face), a smartphone, or a USB security key (FIDO2). A passkey is phishing-resistant because it is bound to the application's address.

1. Set up the authenticator app (TOTP) **first** -- a passkey is only possible **in addition** to it. This keeps your backup codes as the recovery path in case a passkey is lost.
2. Under `/mfa/settings/`, in the **Passkeys** section, click **Add passkey** and follow the browser's instructions.
3. You can register multiple passkeys (e.g., laptop and smartphone) and **remove** individual ones again (requires re-confirming your password/2FA).

At login, the 2FA page then offers **Sign in with passkey** -- alternatively, you can still use the authenticator app or a backup code.

> **Note:** Passkeys are bound to the web address. A passkey registered on `dev.anlaufstelle.app` will not work on a different address -- register it where you actually use the application.

### Signing Out

Click **Log out** at the foot of the sidebar (mobile: under **More**). For data protection reasons, you will be automatically signed out after a configured period of inactivity (default: 30 minutes).

Clicking **Log out** deletes all offline data on this device, without asking for confirmation. So sync your entries first, and settle everything under **Awaiting decision** and **Non-transferable** at `/offline/conflicts/`: these entries are not transferred on their own. [Offline Capture](#offline-capture-streetwork) explains what the two lists contain.

### Quick Exit

The red **Quick exit** button sits on the right side of the desktop header. On a phone, **Leave** sits to the left of the search field. The button stays reachable while scrolling. It is meant for situations where someone is reading along or unexpectedly standing next to you, such as at a reception desk, in a women's shelter, or while documenting in a public place.

The button is visible by default. Go to **My profile → Shoulder-surfing protection** to turn **Show the ‘Leave’ button** off or on. The keyboard shortcuts work in both settings. On devices without a keyboard, there is no quick exit left once the button is hidden.

Application support can switch shoulder-surfing protection off for your whole facility (default: on, #3098). The pages of your facility then have no button, no keyboard shortcut and no privacy screen, and the **Shoulder-surfing protection** section is missing from **My profile**.

Online, every page applies on load the state of your facility. Offline views, including the `/offline/` notice page, take the target page and the privacy screen from your device, but show the button until they have queried the state of your session while the server is reachable. If you open an offline view without a server connection, the button is therefore visible there, even when shoulder-surfing protection is off or the button is hidden. After every change on the device, open pages show the button until the own session confirms the state; offline until they are reloaded. A change occurs when a page in another tab of the same browser saves or clears the quick-exit state. This can also be a page of another account. Without a stored state the default applies: the button is visible.

One click does three things, in this order:

1. The screen content is **covered immediately**.
2. With a server connection, **sign-out is requested**; navigation does not wait for confirmation. The `/offline/` notice page does not request server sign-out.
3. The browser navigates to a **neutral page** (your facility decides which one; the default is the Wikipedia home page).

Two **keyboard shortcuts** trigger the same action, including from inside a text field:

| Shortcut | Note |
|---|---|
| `Ctrl` + `Shift` + `X` | on macOS `Cmd` + `Shift` + `X` |
| `Shift` + `Esc` | alternative if the first combination is taken |

> **Unsaved input is lost in the process.** That is not special behavior of this button: every sign-out clears the locally cached drafts. If you have time, save first; if you do not, the protection matters more than the draft.

When a signed-in online page returns from the browser cache after pressing **Back**, it covers itself and reloads. After successful sign-out, the sign-in form appears. Offline views, including a client preview opened online, do not automatically reload on this return; previously displayed content can remain there. Close other open views after leaving.

**Without an internet connection** the button works as well: the content is covered, the local key for the offline data is deleted, and the browser navigates to the neutral page. Signing out on the server is not possible offline -- but the offline data is unreadable without signing in again, the encrypted data initially stays on the device. Restarting does not delete it. The app removes expired offline data (after 48 hours) only with a loaded key, for example when opened after signing in again; entries that have not yet been transferred are not deleted by this expiry.

#### What the button cannot do

One thing is certain: **your screen is cleared immediately.** Everything beyond that the application attempts as best it can -- four limits remain, and they are named here rather than left unsaid:

- **The browser history.** The button only replaces the *current* history entry. Every page you opened earlier in this session stays in the browser's history (`Ctrl`+`H`) -- with address and page title, and the title of a person page contains the pseudonym. **Recommendation:** clear the history at the end of the shift, or work in a private window on shared devices.
- **A second open window.** The button acts on the window you press it in. A second open tab keeps showing its already loaded content until something is clicked or reloaded there -- at which point it ends up on the sign-in form as well. Its access to the local offline data is locked along with the first window, provided the deletion there succeeded (see the next point). **Recommendation:** work in a single window and close any second window beforehand.
- **A dropped connection.** The sign-out is sent to the server without waiting. If there is no network at that exact moment, it may be lost; the session then only ends through the inactivity timeout (30 minutes by default) or the maximum session duration.
- **A stalled or failed deletion of the local key.** Before switching pages the application waits half a second for the key to the offline data to actually be deleted -- which is enough in the normal case. If it does not succeed within that time, the page is switched anyway (your screen matters more), and the key remains until the next regular sign-out, until the automatic lock after a longer period of inactivity, or until the 48-hour offline authorization expires. Whoever opens the device afterwards may therefore still be able to see the locally stored data. **Recommendation:** do not leave the device unattended after quitting.

### Privacy Screen on Window or Tab Change

Your facility can additionally enable the **privacy screen** (default: off). When it is active, a neutral surface covers the content as soon as the window loses focus or the tab moves to the background -- for example when you switch to another program.

To continue, click **Continue** or press `Enter` or the space bar. The cursor then returns to where it was before. There is no countdown and nothing moves; the surface stays until you release it.

---

### Entering dates and times

When JavaScript is loaded, date fields follow the selected application language: German `DD.MM.YYYY`, English `YYYY-MM-DD`. Enter times in 24-hour `HH:MM` format; fields with second precision also allow `:SS`. This also applies to prepared offline forms. Without JavaScript, native browser fields remain; their display follows the browser language.

Use the button by the field to open your browser’s date or time picker. The chosen value appears in the app’s format. Some browsers display the time control below the field.

Invalid calendar dates (such as `2026-02-30`) and values outside the permitted bounds prevent submission. Correct the value using the displayed format. The repeated-hour choice during the daylight-saving transition remains available.

## 2. Timeline

The **Timeline** (`/timeline/`) brings contacts, system activities, tasks and facility bans together in a chronological daily feed. Open the [home page for your role](#2a-work-center) at `/`. Older links to `/` with Timeline filters such as date or shift no longer work: when you are signed in and online, you get “Page not found” (404). Save such bookmarks again under `/timeline/`. While setting up or entering the second factor or a password change is still pending, old links (including those with `?view=uebergabe`) first lead there like any page; only afterwards do they answer 404.

On a phone, the main list title sits next to the exit button. On pages with a back link, the link appears in that spot. Use the search button to open the search field. Press **Esc** to close it and return to the button.

Screenshots: [Timeline on desktop](../screenshots/zeitstrom-en.webp) · [Timeline on mobile](../screenshots/zeitstrom-mobil-en.webp).

### Quick actions

In the desktop sidebar, **Create new** expands the actions available to your role. These include **Event** and, for social workers and above, **Person**, **Task** and **Case**. Press Escape to close the dropdown and return focus to its trigger. On mobile, the preferred action opens its form directly. The button beside it opens the list of actions. Pinned favorites stay first, in the order they were pinned.

Under **Order**, choose **For me** (frequent and recent use), **Recently used** or **Fixed**. Automatic reordering happens only on the next page load; explicit pinning or mode changes apply immediately and retain keyboard focus. Pins, mode and bounded usage history stay in this browser, separated by account and facility; no form or contact contents are stored. Direct links still work without JavaScript, and blocked browser storage does not prevent work.

### What the Timeline shows

The feed combines four sources for the current day:

| Source | What is shown |
|--------|---------------|
| **Contacts** (Events) | Documentation entries with preview fields |
| **Activities** | System operations (created, edited, deleted ...) |
| **Tasks** (Work Items) | Hints and tasks with priority and status |
| **Facility bans** | Active facility bans -- additionally shown as red rows on top (see [Facility ban banner](#facility-ban-banner)) |

**Header row.** At the very top, a single row holds the title, the date switcher and the shift selection. The shift is named only there. On desktop, **New** groups **Create task** and **Create person** for social workers and higher roles. On a phone, date and shift are one shared tap target that opens a sheet from the bottom; **Close**, the Escape key or a tap beside the sheet closes it again, and the focus returns to the tap target.

**Key figures row.** In the feed, this row sits directly below the header row (it scrolls sideways on a phone). Figures with an arrow lead to the corresponding lists:

- **Contacts on shift** -- documented contacts of the selected shift and day (without a selected shift the figure reads **Contacts today**, on an earlier day **Contacts on this day**). The link opens the events list with the same filters plus "without tally"; tally marks do not count here.
- **Counted (tally)** -- tally entries in the live window, including entries of types that have since been disabled; visible only when the tally is visible. The link opens the events list with "tally only" and the same time window. Tiles continue to count all anonymous contacts of their type, so their sum can differ from this figure.
- **My tasks** and **overdue** -- open tasks assigned to you (not the unassigned team tasks); "overdue" is red as soon as the figure is above zero.
- **active facility bans** -- visible only while facility bans exist; it comes first in the row so that it is visible on a phone without scrolling sideways. The details are directly below and can be hidden and shown again through this figure (see [Facility ban banner](#facility-ban-banner)).

The row applies to every role with Timeline access. The figures update with every tally mark, with **Undo**, when the shift or a filter changes, and in the background when other people change something. The handover shows the full summary of the shift instead.

The right sidebar contains **“Team tasks needing attention”**, a team focus box with up to **8 entries**, regardless of assignment. The list fills up in order from **Overdue** through **Due today** and **Urgent · Important** to **In progress**. Each task appears in the first matching group only. Within each group, tasks are sorted by due date and time, then priority and creation time. Tasks without a time come first on each day. Open normal-priority tasks without a deadline remain available through **To task overview**.

### Tally

When the administration has enabled suitable document types, the **tally** appears in the Timeline. It counts anonymous contacts per type for the current time window. When a shift is currently running, its time window applies; otherwise the current calendar day applies.

Above the tiles there is only the time window (for example `14:00–22:00`; if it crosses midnight it reads `22:00–06:00 (+1)`), not shift and date again -- the header row names both.

Each type appears as a **tile** with a large counter, an action mark (`+1` or `+ …`) and the type name. The whole tile is the tap target; it flashes briefly after a tally. While a tally has not yet reached the server, its status is shown on the tile.

- **Without required fields:** One tap on the tile (`+1`) immediately creates one anonymous contact.
- **With required number fields:** The tile carries the mark `+ …`; a tap opens a compact value form, as a popover at the tile on desktop and as a sheet from the bottom on a phone. The tiles do not move while it is open. **Cancel**, the Escape key or a click outside closes it, and the focus returns to the tile. Enter every required value and select **Count contact**. This creates exactly one anonymous contact. For a needle exchange, for example, issued and returned needles belong to the same contact rather than counting multiple contacts. Below the type name you see the shift, date and times the contact is counted for. If the shift has changed or has been given other times since you opened the form, nothing is counted yet: the form comes back with your values, the running shift and a notice. Only selecting **Count contact** again creates the contact. While the form is open, the page does not reload after a shift change; the list and the figures keep updating.
- **Undo:** After a tally, a bar with **Undo** and the remaining time appears for 60 seconds: in the page flow below the tally on desktop, fixed above the bottom navigation on a phone. It always refers to the tally you counted last; it disappears when the time is up.
- A type appears only when it is enabled for the tally and your role may see it as well as every required field. Types with other required field types do not appear in the tally.

**Counted contacts in the feed.** Tally entries appear as one expandable row per hour, for example “18–19 · 15 counted · anonymous · 12 Contact · 3 Needle exchange · Team”. Even a single tally forms a group. Enter or Space on the row opens the counts by type; **Show counted contacts** opens the day's contact list filtered to tally entries. “+1” and “Undo” update the group on the next feed refresh, including in other open Timeline tabs. The group count includes visible tally entries in the selected time window; with an active document-type filter, only entries of that type are included. Entries of types that have since been disabled also count, so the group count may differ from the sum of the available tiles. Anonymous contacts created through the documentation form remain individual rows. Grouping also applies with the contacts or document-type filter; offline, local tallies remain individual entries.

Entries share one list with aligned time, type and person columns; on a phone each entry occupies two rows. An additional kind badge identifies activities, tasks and facility bans; contacts show their document type without a “Contact” badge.

### Changing the date

- **Arrow buttons** in the header row: jump to the previous or next day. Today, "next day" is disabled.
- **Today** link: appears when another day is selected and returns to the current day.
- The date appears in the format of the selected language (for example "Fri, October 23" or "Fr, 23. Oktober").

### Shift filter

In the header row you choose the shift in the **Shift** selection list: **All day** or a configured shift with its times (e.g., "Early shift", "Late shift", "Night shift" -- configurable by the administration; a night shift carries `(+1)` after the end time). In the feed, changing it updates the feed and figures without a page reload; in the handover it opens that shift's handover. When you open the Timeline, the shift that matches the current time is auto-selected; night shifts crossing midnight are handled correctly.

**Shift changes.** Entries count from the start of a shift up to the moment before it ends. With the default shifts, a contact at 08:00 belongs to the early shift, at 16:00 to the late shift and at 22:00 to the night shift. The same rule applies to the tally, the handover and the shift filters in the event and activity lists.

**Changed shifts.** When the administration changes a shift, an open Timeline reloads by itself shortly afterwards and shows the new times. It waits while there is text in the search field of the header or while the number form of the tally is open. If you choose another shift in the meantime, its entries appear nevertheless.

**Daylight-saving changes.** When the clocks go back, the hour starting at 02:00 occurs twice. If a night shift from 20:00 to 02:45 leads straight into the next shift, the change takes place at the **second** 02:45. The first 02:45 still belongs to the night shift. A shift that starts in the repeated hour without a shift ending at that time starts at the first occurrence.

When the clocks go forward, the hour starting at 02:00 disappears. A night shift from 20:00 to 02:45 still lasts 6 hours and 45 minutes. The clock reads 03:45 at the changeover. **All day** covers all 23 hours in spring and all 25 hours in autumn.

Two shifts with a break between them on the clock would sometimes still overlap in these two nights. The contested time then belongs to the shift that is starting: the previous shift ends where the next one starts on the clock.

- **Clocks go forward, 29 March 2026:** A night shift from 20:00 to 02:45 is followed by an early shift from 03:15. The night shift ends at 03:15 instead of 03:45 and is half an hour shorter than usual.
- **Clocks go back, 25 October 2026:** A night shift from 20:00 to 02:15 is followed by an early shift from 02:45. The early shift starts at the first 02:45, and the night shift ends there. On this day, **Day and shift** and the header of the handover therefore show 02:45 as the end of the night shift, although 02:15 is configured. The first 02:10 belongs to the night shift, the second 02:10 to the early shift.

If this leaves a short shift in the repeated hour without any time, the shift is dropped on that day. One example is a shift from 02:00 to 02:15 that directly follows a night shift, when the next shift starts at 02:30. Shifts that overlap on the clock anyway keep their times.

A shift can also be dropped in spring. If it starts in the skipped hour, its start moves by one hour on that day. It is dropped in two cases:

- **Its end has already passed by then.** A shift from 02:45 to 03:15 would not start until 03:45 on 29 March 2026.
- **The next shift has already started by then.** A shift from 02:25 to 02:50 is followed by a shift from 03:05. The first one would not start until 03:25.

A dropped shift contains no entries on that day. **Day and shift** and the header of the handover show the same time as its start and end, 03:15–03:15 in the first example. Contacts appear in the shift that is actually running at that time and under **All day**.

The shift selection in the Timeline and the handover also shows the times that apply on the selected day. Outside the daylight-saving changes these are the configured times.

**Capturing the doubled hour.** A contact that really did take place during that doubled hour can be documented with its true time -- you do not have to fall back on 01:59 or 03:00. Enter the **timestamp** as usual when creating the contact (25 October 2026 at 02:30, say) and save. Because that clock time exists twice on that day, the form asks once: right below the timestamp the select **"Which of the two hours?"** appears, offering **Daylight-saving time -- first hour (CEST)** and **Standard time -- second hour (CET)**. Pick the hour that applies and save again. The select appears in this edge case only; on every other day and at every other time you will not see it.

**Offline capture.** When an hour repeats, select the first or second occurrence, just as you would online. The choice is sent during sync. The time field shows an error for times skipped during the spring change.

For the application the two hours really are different points in time, one hour apart: the contact lands in the shift it took place in, and the order in the Timeline is correct. Afterwards both cases display the same wall-clock time (02:30) -- the difference lives in the stored point in time, not in what is displayed.

**When editing** a contact the timestamp can no longer be changed at all; it is shown there for reference only. So you make the choice when creating the contact. If an entry ended up in the wrong hour by mistake, create it again and have the wrong entry deleted ([Deleting a Contact](#deleting-a-contact)).

On the night the clocks spring forward, by contrast, the hour from 02:00 to 03:00 **does not exist at all** -- there the form still rejects a time from that window and says why. There is nothing to choose: a time that does not exist is not made real by any selection.

If the selection is not the running shift (another day or another shift), a hint "You are viewing …" appears below the header row: **to the current shift** returns to a running shift, otherwise **to today** returns to today. While the running shift is selected, the hint does not appear. The feed shows the key figures row instead of a separate box; the handover contains the full shift summary.

Handover screenshots: [Desktop](../screenshots/uebergabe-en.webp) · [Mobile](../screenshots/uebergabe-mobil-en.webp).

#### Handover note

Open **Handover** from the sidebar, from **More → Handover** on phones, or from the dashboard widget. The menu item and widget appear when the module is enabled. The page is at `/handover/`. Older links with `?view=uebergabe` on `/` or `/timeline/` no longer work: when you are signed in and online, you get “Page not found” (404). Save such bookmarks again under `/handover/`. If you open a crisis, a facility ban or a task from the handover, its back link returns to the handover with the same day and shift. Application support can turn it on or off under **Management → Settings → Modules**.

At the very top of the handover -- before the statistics -- sits the **handover note**: a free-text field for everything no metric captures ("B coped very well today, please follow up"). You see two blocks there: the note of the **shift that just ended**, the one you are taking over, and below it the field for the **current shift** you are working in. If **no shifts** are configured for your facility, the calendar day is the shift: the note from **yesterday** appears at the top, the field for **today** below it.

**Who may.** Social workers, managers and application support may read and write. Assistants do not see the note -- not even a hint that one exists.

**How long it stays editable.** A note stays editable until the **end of the following shift**: whoever writes during the early shift can amend it until the late shift ends; after that the entry is read-only and states until when editing was possible. The deadline is shown below the text field; what counts is the moment of saving. A note cannot be created before its shift has started. A shift that starts no earlier than your own one and ends no later does not count as the following shift: with a day shift from 08:00 to 20:00 and a short shift from 10:00 to 14:00, the note of the day shift stays editable until the end of the shift that follows the day shift, so without further shifts until the end of the next day shift. On the changeover weekends the same shift logic described above applies: what counts is the next shift that actually takes place. If 02:45 to 03:15 is the only configured shift, it is dropped on 29 March 2026; a note from 28 March therefore stays editable until 03:15 on 30 March. **The deadline is fixed when the note is created:** if the application administration later changes the shift times or switches a shift off, that does **not** reopen a note that has already closed -- what was handed over stays handed over.

**Empty field = no note.** Save the field empty and the entry is removed -- an empty note must not mislead the following shift into reading "nothing to report".

**When two people write at once.** If two people create the first note of the same shift at the same moment, one of them wins. If the other one wrote the same text, nothing further happens. With a different text the page shows **both versions**: the one that was saved in the meantime at the top (with author and time), your own input below it in the text field -- nothing is lost. The comparison names the shift and its date and stays possible when the shift has just ended. You then decide: **Use my input and replace** writes your text and replaces **exactly the version shown**, **Discard** keeps the saved one. Nothing is ever overwritten silently -- not even if the stored version changes again while you are comparing: in that case nothing is saved, and the version that is current by then is shown for another comparison, with your input unchanged in the field. Once the deadline has passed, nothing can be replaced any more.

**When a note is not saved.** If the deadline has passed, the shift has not started yet or has been switched off in the meantime, the page states the reason. Your text is then shown under **Your unsaved text** with the name and date of the shift, and you can copy it. It is lost only when you save a note or leave the page; the automatic refresh leaves it in place, and the comparison of two versions as well. If the shift has been deleted in the meantime, name and date are missing.

**If both notes have been started.** When you save one of the two notes, text you have started in the other one stays. It has not been saved yet: click "Notiz speichern" (Save note) there as well.

**Question about started input.** If a handover note or the number form of the tally contains something that has not been saved yet, the page asks before you choose another shift, follow a link, reload or close the page. When reloading and closing, the wording comes from the browser; some phone browsers do not ask then. **Quick exit**, logging out and an expired session never ask, and the input is gone. No draft stays on the device.

**Please no real names.** Use the same pseudonyms as in the rest of the documentation. The note is stored encrypted and is deleted automatically after the retention period configured by the application administration (default: 90 days). It is deliberately **not** part of the Article 15 disclosure and **not** searchable.

If its content matters to a procedure, record it as a case note on the relevant case within that configurable period; the handover note itself cannot be protected by a legal hold and is deleted permanently when the period expires.

Every change to a note appears in the audit log -- shift and timestamp are recorded, never the text itself.

### Filtering the feed

Filter chips and a type selector above the feed:

- **Filter chips**: All · Contacts · Activities · Tasks · Facility bans
- **All document types**: only entries of a specific type (e.g., "Contact", "Crisis counseling") -- you only see types your role is allowed to view.

Filter changes reload only the feed (HTMX), without a full page refresh.

### Facility ban banner

If there are active facility bans in your facility, the red-marked figure **active facility bans** comes first in the key figures row, and directly below it one red row per ban appears with the pseudonym and, depending on permissions and available content, the reason and "Until" date. The detail rows sit outside the sideways-scrolling key figures row and are visible at first.

- **Hide:** The **×** next to the rows hides the whole block once the server has confirmed the choice; without an answer, or if the list changes in the meantime, the rows stay visible. The figure stays in red and is then the only notice; the focus moves to it.
- **Show:** A click on the figure shows the rows again (and hides them). The figure tells screen readers whether the details are expanded.
- **Saved:** Your choice belongs to your user account and stays after a reload, in new tabs, after signing out and on other devices. Only a check value of the hidden list is stored (a hash formed with a server secret), no names and no reasons.
- **Change of the list:** When a facility ban is created, changed, expired or deleted, the rows reappear, also in the open page in the background. Changes that your role does not see in the list (for example a reason you may not read, or words behind the shown excerpt of the reason) do not show anything again.
- **Handover:** In the handover the rows are always shown, without **×**.
- **Without JavaScript:** **×** and the figure work as form buttons and reload the page.

In the **people list** (`/clients/`) every person with an active facility ban carries the red badge **Facility ban** next to the pseudonym, in the table and in the card on a phone. It names no reason and follows the same visibility rule as the red rows in the Timeline.

**Creating a facility ban:** Choose the document type "Hausverbot" and assign a person; without a person the application rejects the ban. "Pseudonym only" is enough as a contact stage. Existing bans without a person stay editable and can be deactivated.

---

<a id="contacts-list"></a>

### Events list

The **Events list** (`/events/`) is a working list spanning multiple days, for example “all crisis conversations last month” or “my entries this week”. The Timeline remains the daily view with activities, tasks and facility bans.

Events list screenshots: [Desktop](../screenshots/kontakte-en.webp) · [Mobile](../screenshots/kontakte-mobil-en.webp).

**Open it:** Select **Events** in the work area of the sidebar, or **More → Events** on mobile. This entry is active only on `/events/`; contact detail pages remain assigned to the Timeline. The contact figure in the Timeline key figures row also opens the list, carrying over the selected day, document type and shift and showing contacts **without tally**. The neighbouring **Counted (tally)** figure opens tally contacts in the live window.

**Combine filters:** The toolbar at the top of the list (see [How the lists are laid out](#how-the-lists-are-laid-out)) shows the period quick selection **Today | Week | Month | Period** and the **Filters** button on the left. The button opens the filter panel (below the button in a wide window, otherwise as a sheet at the bottom edge) and shows the number of active filters in brackets. While filters are active, each one appears below the toolbar as a chip; **×** on a chip removes exactly that filter, and **Reset all** opens the unfiltered list. Changes apply immediately. Selecting a type adds its permitted field filters to the panel. When the panel opens, focus moves to its first field; **Esc** closes it and returns focus to the button; while a list of matches is open under **Person** or **Case**, **Esc** closes only that list first. Without JavaScript the panel can still be expanded and **Filter** replaces immediate filtering. **Person** and **Case** cannot be chosen then; a choice from a link is kept when filtering and can be removed with **×** on its chip.

**Day and shift:** The **Day and shift** button in the toolbar switches on a day selection. It shows a day with arrows to the previous and the next day and, next to it, the choice of **All day** or a configured shift with its times; a night shift reaches into the following day. The list then shows the same contacts for this shift as the Timeline. If a link or bookmark does not name a valid date, today opens. If the shift from the link no longer exists, the event list and the Timeline show the whole day and say so. **Off** removes the day and shift again; search, other filters and sorting stay. The selection also works with the keyboard and without JavaScript. The **Day and shift** widget on the [home page](#2a-work-center) opens the list with the selection switched on.

| Filter | Use |
|---|---|
| **Today / Week / Month** | Quick selection for today, the current week (Monday to Sunday) or the current month; selecting the chosen quick selection again clears it. **Last month** is in the panel |
| **Period, From / To** | Your own date bounds on the contact timestamp; no bounds means all remaining contacts. A quick selection and your own bounds exclude each other: when you select **Period**, From and To take over the days of the previous quick selection. If an older link names both with differing dates, the dates apply; the quick selection is dropped and the chip shows the period |
| **Type** | Document type within your role's visibility |
| **Person** | Search field for active people: type part of the pseudonym and click a match, or choose it with the arrow keys and Enter. The list shows at most 30 matches; if there are more, a note asks you to refine the search. Only choosing a match changes the filter; **×** next to the field or an emptied field removes it |
| **Case** | Search field as for **Person**, searching the case title; the filter and case display are available from Social worker upwards |
| **Recorded by / Only mine** | Other team members' contacts or your own; both filters apply together |
| **Shift** | The configured time window on every day of the period; an overnight shift belongs to its start day |
| **Anonymous** | All, only anonymous or only non-anonymous contacts |
| **Entry channel** | **Without tally** shows contacts not created through the tally, **Tally only** those counted through it |
| **Field filters** | Choose the type first, then filter Yes/No, single choice, multiple choice, number range or date range |
| **Current facility bans only** | Same rule as the banner: Active is Yes and Until is empty or has not expired; available only if you may see every active facility-ban type |

**Field conditions:** Different fields apply together (**AND**); several selected values within one field are alternatives (**OR**). Number and date bounds are inclusive. **No** also includes `null` and a missing key. **Not filled in** for single choice, multiple choice, number and date includes missing values, `null`, `""` and `[]`; it can be combined with options or a range. Only active, assigned, unencrypted fields within your role's sensitivity limit and with **Offer as a field filter** enabled are offered. Text and file fields cannot be filtered; inactive choice options remain selectable for old entries. Changing the type or removing its chip clears its field conditions. Chips show active conditions and can be removed individually. Without JavaScript, first apply the type with **Filter**, then choose field conditions and select **Filter** again.

Under **Exclude**, choose which options to leave out. Excluding an option also includes records with an empty field. To show only filled fields, exclude **Not filled in** or **No date**. You can do this in People and Cases too, including for fields of a selected contact type. Contacts also offers **Exclude document type** and **Exclude creator**.

**Facility bans:** **Active: Yes** checks the field value alone and also shows expired bans. **Current facility bans only** additionally checks the end date, using the banner's rule. The switch and the link in the Timeline's facility-ban block are absent if no active facility-ban type exists or your role cannot see all active facility-ban types; individual ban-field sensitivity levels do not determine this permission.

On this page the header search field searches the Events list: the list filters as you type, and the term appears as a **Search: …** chip beside the active filters. The list has no second search field. The search scope matches global search (#1862, [ADR-043](../adr/043-suchraum-volltextsuche.md)): event search text contains only unencrypted fields with effective **Normal** sensitivity. Encrypted, elevated or high field values, case titles and file contents are excluded. Global search suggestions open here only with **Search everywhere ↓** or the Arrow-down key (see [Search](#6-search)). Contacts belonging to people in the trash are excluded when a search term is used. **Reset all** opens the unfiltered list again and also clears the search term.

**Visibility:** Assistant, Social worker, Manager and Application support see contacts within their own facility, including entries by other team members, with the same sensitivity limit as the Timeline: Assistant sees **Normal**, Social worker up to **Elevated**, Manager and Application support also **High**. Deleted contacts and contacts in the trash are absent. System administration has no access to this working list.

**Results:** In the default order, newest contacts appear first, with 25 entries per page. The total number of filtered results appears beside the heading and updates when filtering. Day headings show the locale-specific short date (for example “Fri, Oct 23” in English, “Fr, 23. Okt” in German) and the number of all filtered results for that day, even when the day spans several pages. The local calendar day of the contact timestamp in the application’s time zone applies, rather than the start of an overnight shift. In this default view, the time column shows only the time. Beside it are type, person or “Anonymous”, preview details, case from Social worker upwards, and “Recorded by”; on wide screens a header labels the columns, while on narrower screens entries remain on two lines. Click the row or focus its row button and press Enter or Space to expand and collapse the details. The visible field values follow the same role permissions as the Timeline. The **ID** to the left of the entry opens the detail view; where the list shows selection checkboxes for bulk actions, it sits below the checkbox beside the second line on smartphones. At medium widths “Recorded by” appears in the second line below the person; on smartphones the name is not shown, but screen readers announce it with the row button, also in a sorted list. Under a legal hold the details start with the short note “Legal Hold”, followed by the preview details. With your own column selection, the details keep your order and use the typography and marking of the timeline. Filters remain in the address when sharing, changing pages and using Back/Forward, including the form values.

The list offers no export; export options remain under [Statistics and Export](#7-statistics-and-export). [Personal list views](#2b-personal-list-views) explains personal columns, saved filters and permitted bulk actions. Contact field filters alone create no access audit. Delivering selected dynamic person or case columns does create their separate aggregate audit; opening a detail view follows that view's access rules.

### Activity list

The **activity list** (`/activities/`) shows the Timeline's activities across several days. Open it through **Activities** in the sidebar, **More → Activities** on mobile, or in the Timeline with the **Activities** filter through **Open activity list**; the list then carries over the day and a selected shift. The toolbar filters by **Action**, **Object type**, period (**From** / **To**) and **Shift**; the header search field finds activities by the person's pseudonym or the name of the account that performed them. As in the event list, **Day and shift** switches on the day selection with arrows and shift choice; the list then shows the same activities for this shift as the Timeline, and **Off** removes the selection again.

The newest activities come first, split into pages. Clicking the **Description** expands the details in the same row, also with the keyboard and without JavaScript; **Go to object** opens the affected entry if you may open it. You see the same activities as in the Timeline; assistants see no activities on cases and milestones.

## 2a. Work Center

If you sign in without a direct link, the overview for your role opens at `/`. In the menu, your overview sits above the Timeline; the logo leads there as well. The address `/start/` shows the same page.

- **Social workers, assistants and application support** open **Home** (`/`). By role default it starts with **Key figures**, the **Tally** and, directly below it, the **Feed** with the latest entries; further widgets such as quick templates, handover and tasks follow. Application support can open the administration overview from the **Management** widget.
- **Managers** open the **Work Center** (`/`).
- **System administrators** open the **system area** (`/system/`).

Use **Customize dashboard** to choose and rearrange the widgets for your role. The preference belongs to your account within the facility. **Restore role defaults** resets the layout.

The home page offers widgets for reminders, your recent edits and quick templates. Each area has its own quick template widget: **Contact quick templates** from Assistant upwards, **Person quick templates**, **Case quick templates**, **Episode quick templates** and **Task quick templates** from Social worker upwards, and **Article quick templates** for Managers and Application support. Each widget shows only the templates you may also use in the matching create form. A click opens the form with the template's values; an episode template first asks for the open case the episode belongs to. If an area has no template, the widget shows a link to the create form, for episodes to the cases area.

The **Day and shift** widget leads to the Timeline, events and activities of a given day and shift. The arrows change the day, and the selection next to them offers **All day** and the configured shifts with their times. The **Timeline**, **Events** and **Activities** links then open exactly this day and shift; all three show the same entries for the same shift. Add the widget under **Customize dashboard**.

To pin a shortcut to the home page, open the details of a saved view or filter. Your home page shows up to ten pinned views. If a view can no longer be used, its shortcut opens the view details, where you can adjust or unpin it.

Active **facility bans** appear as a red figure at the very front of the **Key figures**; it follows changes while the page is open. A click on the figure expands the details and collapses them again. If you have collapsed them, a change to the visible facility bans brings them back. The **Facility bans** widget shows the details from the start; add it under **Customize dashboard**. Without the **Key figures** and **Facility bans** widgets, the red figure sits above the other widgets.

**Manager** -- title "Lead work center", GDPR workflows, retention, and statistics:

- **Deletion requests** -- pending requests (links to the deletion-request list)
- **Retention proposals** -- pending retention proposals (links to the retention dashboard)
- **Statistics** -- month/year of the last statistics snapshot

Alongside the cards, **Storage** shows current usage, the quota and a link to the **Files** page.

---

## 2b. Personal list views

### How the lists are laid out

People, Contacts, Cases and the field-template overview share one table frame. **One toolbar** sits at its top: on the left the list's quick filters (People: **Contact stage** and **Age group**; Cases: **Status**; Contacts: period; field templates: field type and status) and the **Filters** button with the number of active filters, on the right the name of a loaded filter or view and the **Views** menu. The field-template overview has no filter panel. While filters are active, People, Contacts and Cases show a row of removable chips and **Reset all** below the toolbar. The header search field filters the list directly (see [Search](#6-search)).

Below the entries, the footer states the range shown, for example “1–25 of 40 entries”, even when there is only one page; with several pages the page links appear there. People, Contacts and Cases also show the total beside the heading, for example “40 people” or “12 cases”.

While the list reloads, the previous rows stay dimmed and “Updating list …” appears beside the heading. If reloading fails, the notice “The list could not be updated. The last loaded state is shown.” with **Try again** appears above the table.

The other tables, such as the audit log, files, trash and statistics, use the same frame; on smartphones each of their rows becomes a card with labelled lines.

In People, Contacts, Cases, field templates, document types, **Quick templates**, the audit log, data import, **Access**, **Editorial** and **Files**, the **ID** opens the entry; titles, pseudonyms and names appear as text in the row. The ID shows the first eight characters of the identifier; the full identifier appears when you hover over it with the mouse. In **Access** it is a sequential number. Screen readers announce the shortened ID together with the entry, for example with the pseudonym or “Contact on …”. In **Files** the ID opens the person, case or event the file belongs to; the download remains a separate button. In the trash lists and the system administration tables the ID is not a link.

**Back to where you came from:** If you open an entry from the home page (at `/` or `/start/`), a list, a detail page, search, Knowledge, Help or an overview in Data protection, Statistics, Management or the system area, the back link at the top of the page returns there, with that page's filters. If that page is the previous entry in the browser history, you also return to your earlier scroll position. If you came from a form or from outside the application, the back link leads to the page's fixed target, for example to the Timeline after saving a contact.

### Sorting the complete results list

Sort People, Contacts, Cases and the field-template overview with the **column headings**, in three steps: the first click on a sortable heading sorts ascending, the second descending, and the third restores the list's **Default order**. In narrow windows and on smartphones you do not sort by the headings; there the toolbar offers the **Sort order** selection with column, direction and **Default order**. Without JavaScript, a **Sort** button appears beside that selection. Sorting applies to all filtered results before pagination. Filters and the selected personal view are retained; changing the sort starts on the first page.

Pseudonyms sort like a dictionary under German rules: upper and lower case sit together, umlauts sort with their base letter (ä like a, ß like ss), and numbers by their value (“Stern-2” before “Stern-10”). This applies to the person list, person search and person selection, online and offline alike; the “Person” column in the contact and case lists and the list under **Privacy → Data subject rights** still follow the previous order, with capitals before lower case and umlauts after “z”.

The list sorts by **one column** at a time. The **ID** can be sorted in all four lists as well. Missing or inapplicable values come last in both directions; equal values have a stable order. Readable text, number, date, boolean and single-choice fields can be sorted where offered. Encrypted fields, time fields, files, multiple-choice fields and usage summaries or counts cannot be sorted and are labelled accordingly. Sorting grants no additional read permissions. An explicit sort removes the Events list's day groups; each contact still shows its date and time.

### Saving and reusing filters

People, Contacts, Cases and the field-template overview have the **Views** menu on the right of the toolbar; field templates remain limited to Application support. The menu contains the saved entries to load as well as **Save filter**, **Save view**, **Customize columns** and **Manage**. On smartphones it opens as a sheet at the bottom edge; **Esc** closes it and returns focus to the button. Set the list conditions, choose **Views → Save filter** and enter a name. This filter saves conditions only. Free-text search terms are not saved; remove the term before saving. The filter belongs only to your account, facility and list kind. It is never applied as a default or in the background.

If a chosen condition is no longer available when you save, for example because a person was deleted or the **Cases** module was switched off, nothing is saved. The message names the kind of every missing condition, such as “Person” or “Case”, but neither a name nor the reason. The name and the remaining conditions stay in the form; if you save again, the filter applies without the missing conditions. The same holds for views; if a loaded view is missing a column at the same time, the message names it too. If you can no longer choose the column, for example because your role no longer sees the field, it only says “Column”.

Choose a saved entry in the **Views** menu to load it explicitly; a line below each name says what it holds: **Filter · conditions only** or **View · conditions, columns and sort order**. The name of the loaded entry then appears beside the menu. After editing, **· modified** follows the name and the **Save changes** button appears. It opens a review before overwriting; **Save as a new filter** preserves the earlier definition. **Manage** opens the **Saved filters and views** page: the overview says below each entry what it holds. The detail page shows the kind (filter or view), the conditions and, for views, columns and sort order; it offers **Rename**, **Copy** and **Delete filter**. Deletion removes only the definition, not records. **Reset all** clears the selection and current conditions. If the entry was changed elsewhere in the meantime, your change is not saved: a notice shows the current version and offers **Load current filter** or **Load current view**. Every step works without JavaScript.

Relative periods such as **This week** are recalculated whenever loaded; explicit date bounds stay fixed. Names and conditions are encrypted on the server, never stored in browser or offline storage. A shared list URL can still contain filter values but grants no access to the personal definition.

If a type or field has been removed, deactivated or restricted for your role, or an option has been removed, the **entire saved filter is not executed**. Management shows only conditions still available. Explicitly remove unavailable conditions and review the remaining filter before saving again. Hidden field labels and values are not disclosed. Inactive choice options are valid filter values. Invalid parameters in ordinary unsaved filter URLs are discarded.

### Named views with conditions, columns and sorting

**Views → Save view** saves the current filters together with the selected **columns in output order and the sort order** under a name. These personal views appear in all four lists in the **Views** menu, with the line **View · conditions, columns and sort order**. Existing saved filters remain filter-only definitions and are not converted. Views also exclude free-text search and belong to your account.

Open **Views → Manage**, choose a saved view and select **Set as default view**. The next time you open the list from the menu, that view applies its conditions, columns and sort order. Links with their own conditions take precedence. **Reset all** opens the unfiltered list. **Remove default view** clears the preference for future visits.

Load a view explicitly to apply its conditions, columns and sort together. Changing any of these marks it **modified**. **Save changes** lets you review the new state; **Overwrite view** explicitly replaces the saved version, while **Save as new view** preserves it. **Manage** offers **Rename**, **Copy** and **Delete view**. Loading or editing a named view changes neither your general personal column selection nor other saved views.

With a named view active, **Save** in **Customize columns** initially applies only its column draft. Return to the list and explicitly save the named view afterwards with **Save changes**. Reloading the saved view discards this draft. A draft is not yet a permanently saved view.

Loading and saving recheck conditions, field type and assignment, columns, sorting, facility and role. If any component is no longer available, the **entire saved view is not executed**. **Remove unavailable information and edit** offers an explicit repair: review the remaining conditions and columns; any still-valid sort is retained. The definition changes only when you save again. If its revision has changed or the column draft is stale, reload the saved version instead of silently overwriting concurrent changes.

### Choosing columns and mobile values

**Views → Customize columns** is available on Contacts, People and Cases and the field-template overview and opens the **Customize view** page. At the top, the page says whether you are editing your default columns for this list or the columns of a loaded view. **Add columns** holds a searchable list grouped by source, document type and field group; every item has its own **Add** button, and a status line states how many items are available. Move selected items with **Up/Down** or remove them. Without an active named view, **Save** applies the order to your account, facility and list kind; **Restore default** restores the original output. The selection survives filtering and pagination and also works without JavaScript. Mobile rows show the same selected, labelled values. Entry navigation and mandatory processing-restriction, ban, pending-workflow and offline controls remain available.

Select **Open entry** for each column whose values should open the record. In the editorial list the option is **Open article**. You can link several columns. If a row has no linked value, **Open** under **Actions** takes you to the record. The links belong to your default columns or named view. **Restore default** also resets the links.

People and case lists offer the basic item **Created by** to every role that can see the list. In Files, Data import and the trash for people and cases, **Customize columns** also lets you choose **Created by**. Data import shows the column at first, the other lists hide it. It shows the display name, otherwise first and last name, otherwise the username; in People and Cases the column sorts in the same order. If the account belongs to another facility, the cell shows **Unavailable**; without an account, for example after it was deleted, it shows **Not specified**. The same rule applies to **Created by** on an import run and to **Deleted by** in the trash lists.

Dynamic fields can apply to **all matching types** or **one specific type**. The record's actual field assignment always determines applicability. Contacts also offer data from their directly linked person and, from Social worker upwards, their directly linked case; Cases offer their person's data and the responsible worker's name. There is no automatic Contact → Case → Person traversal. Anonymous contacts never reconstruct a person. The field-template overview offers usage counts and at most five readable type names, with a remaining-count hint.

Related values are labelled **current**: they show today's state even beside older contacts. **Not provided** means empty, **Not applicable** a mismatched type or missing direct relation, **Unavailable** a removed or unreadable target and **Restricted** a blocked field value. **0** and **No** remain real values. Readable encrypted fields may be displayed; this does not make them filterable or searchable. Role and field visibility are checked on every output, including old column selections.

Delivering dynamic person or case values produces one `LIST_COLUMN_READ` entry per list output, with source kinds, column identifiers and the number of affected records, without cell values or person/case identifiers. Basic columns and empty dynamic cells do not produce this entry. Filter-only definitions contain no columns; named views capture them explicitly. Neither changes export columns. Sorting by dynamic person/case values with matching results creates a separate value-free aggregate audit for the complete filtered result set, even when the sorting column is not displayed; output auditing still covers only values actually delivered.

### Working on several entries

Contacts, People, Cases and Deletion requests offer permitted **bulk actions**. Select rows on the **current page**. **Select all on this page** is a checkbox in the table header; on Contacts, Deletion requests and smartphones it is a line above the entries. As soon as at least one row is selected, the selection bar appears with the number of selected entries, **Deselect all**, the hint “Applies to this page. A review page appears before execution.”, the action selection and **Review selection**. On desktop it takes the place of the toolbar above the list; on smartphones it is a sheet at the bottom edge and the toolbar stays visible. On Deletion requests the toolbar also stays on desktop, and on Contacts the **Sort order** selection stays at medium widths. Sorting clears the selection; the selection bar says so. Choose the action and review the preview. There is no selection of every matching record across pages. Filtering, pagination and refreshed lists clear the selection; it is not stored in the browser. Individual checkboxes, preview and confirmation work without JavaScript; page-wide selection and the live counter require JavaScript.

| List | Action | Permission |
|---|---|---|
| People | Request deletion | Social worker, Manager, Application support |
| Contacts | Delete or request deletion | Social workers only for their own contacts; managers and application support also for others |
| Cases | Change or clear the responsible worker | Social worker, Manager, Application support; the target is an active social worker, manager or application support account in the same facility |
| Cases | Close or reopen | Manager and Application support |
| Deletion requests | Approve or reject | **Deletion confirmation** right, still subject to the four-eyes rule |

The preview names each entry's effect. **Contacts belonging to people at “With additional details” stage** require a deletion request; other eligible contacts are **irreversibly deleted, including contents and attachments**. Provide a reason for deletion actions and confirm only after reviewing the preview. For the responsible worker, choose a person or explicitly **— Nobody —**; without a choice nothing changes. People always use a deletion request here. Approved person/case deletions first enter the existing trash; final erasure follows applicable retention and hold rules. An active legal hold blocks moving records to the trash and final erasure. A deletion request can still be filed, but it can only be approved after the hold is lifted.

Your own deletion requests, merges and stage downgrades require individual review or another authorized reviewer. Confirmation is valid for at most 15 minutes and only for the reviewed state. Changed, restricted or unavailable entries are not modified blindly. Results show **performed**, **already done** or the error per row: successful actions remain committed even if other rows fail. **Review entry individually** helps with refused rows; **Back to list** returns to the list. Existing role, processing-restriction, deletion and audit rules still apply to every object.

## 2c. Knowledge base

Under **Knowledge**, every role from Assistant upwards reads the facility's published articles, as far as the role covers the sensitivity level of the article type. Managers and Application support write, publish and archive articles under **Knowledge → Editorial**.

The overview groups the articles by category. The category selection above the articles limits it to one category, and **All categories** removes the limit. The category works together with the header search; **Clear search** keeps the chosen category. Without JavaScript, **Filter** applies the selection.

### Tables in articles

Articles are written in Markdown. A table consists of a header row, a separator row and the data rows; separate columns with `|`. Colons in the separator row align a column: `:--` left, `:-:` centred, `--:` right. Empty cells stay empty. If a table is wider than the article, it scrolls horizontally inside the article, also with the keyboard once you have reached the table with **Tab**. The private note in your profile does not display tables; there the input stays text.

### Article types and additional fields

If the facility has several article types, first choose the **Document type** when you create an article. If the settings define a default for knowledge articles, it is preselected; **Create article** in an editorial list filtered by type takes over that type. A quick template brings its own type, even if the editorial list was filtered by another type. You can still change the selection. The additional fields of that type then appear below the title, category and content fields; without JavaScript, **Load additional fields** loads them. If you save before the fields of the chosen type have loaded, the application loads these fields first and does not save yet. Without a chosen type it does not save either, also when a second article type was added while you were writing; your input stays in the form. As long as no type is chosen, the editor shows “Choose a document type first. Then the article can be saved.” and the save buttons are locked. When you change the type, title, category, content and shared additional fields keep their input. If input in additional fields would be dropped, the application names them and asks first: **Keep type** keeps the type and your input, **Change type** discards the fields it names (see [Changing the document type](#changing-the-document-type)). Without JavaScript the application asks the same question after **Load additional fields** or when saving. A saved article keeps its type; the editor names it below the buttons as **Document type**. Above the fields, a note explains that published articles are visible to staff of the facility whose role covers the sensitivity level of the document type. The article type can arrange additional fields in groups and show single fields only under conditions. In the reading view, filled additional fields appear below the content, in the same order and with the same groups as in the form; empty fields and an unticked yes/no field are not shown there.

### Editorial: filters, views and bulk actions

**Knowledge → Editorial** filters by status, category and document type. The **Filters** panel offers **Last modified on** as a quick selection or with your own date bounds and the field filters of the article types. Without a chosen type, the panel offers the filterable additional fields of all article types; a condition then matches the articles of every type that has all chosen fields. Choosing a type limits the field filters to that type. If you change the type or remove its chip, the field conditions are dropped. Through the **Views** menu you save filters and views with columns, including **Created by**, and sorting as in the other lists (see [Personal list views](#2b-personal-list-views)).

In the details of a saved filter with conditions, **Pin filter** adds it as a button to the Editorial toolbar; a click loads it, and **Unpin filter** removes it again. Selected articles on the current page can be archived or reactivated together after the review page (see [Working on several entries](#working-on-several-entries)).

The Editorial **Article statistics** do not count articles under an active legal hold, just as the overview and Editorial hide them. Once the hold is released, they count again; the same evaluation can therefore show different figures before and after.

Under **Key figure** you choose a number field of the article types instead of **Number of articles**, for example a creation time in minutes. The choice offers the number fields with the **Offer as a field filter** tick, each field once; a new field appears by itself, and whoever removes the tick takes the field out of the statistic and the list filters at the same time. The page then shows the sum, the average and the number of articles with a value, in the breakdowns additionally the sum and average per row, and in the time series the sum per period. The value comes from the currently published version, while the day, the category and thereby the row stay those of the first publication; a later correction of the value therefore also changes past periods, whereas a change of category does not move the row. The average only covers articles with a value: an article without a value, or with a value that is not a number, counts as "no value" and not as 0, whereas an entered 0 is a value. If the measure does not fit the chosen document type, the page shows "0 of N" articles with a value. The page converts no units; the unit is part of the field's name. It rounds values to one decimal place; if the result is a whole number, it appears without a decimal place.

The **By author** breakdown is always on the page, also for the number of articles, and names the person who created the article. Deleted accounts and accounts that do not belong to the facility appear together as "—". Like the whole page, it is reserved for managers and application support.

## 3. Documenting a Contact (Creating an Event)

An **event** is a single documented contact -- for example, a counseling session, a syringe exchange, or an anonymous visit.

With **Time budget** enabled, a new contact inherits the **Billable** setting from its document type. You can change the setting when creating or editing a contact. The case, goal and milestone show the subtotal under **Of which billable**.

### Documenting a Contact

1. Choose **Event** directly under **Create new** in the sidebar (or navigate to `/events/new/`). On mobile, use the preferred quick action or open the other actions beside it.
2. **Select a document type:** Choose the appropriate type from the list (e.g., "Contact", "Crisis counseling", "Syringe exchange"). The available types are configured by your facility.
3. **Fill in the fields:** After selecting the type, the corresponding input fields are loaded. Fill in all relevant fields.
4. **Timestamp:** The "Timestamp" field is automatically set to the current time. You can adjust it if you are recording a contact retroactively.
5. **Assign a person (optional):**
   - For an **anonymous contact** (without a pseudonym): Leave the person field empty. Without an assigned person, the contact is saved anonymously.
   - For a **person with a pseudonym**: Start typing the pseudonym in the person field. A suggestion list appears -- select the matching person.
   - If the person has not been registered yet, create them first under **People** (see [Section 4](#4-managing-people)).
6. Click **Save**.

You will be redirected to the detail view of the newly created entry. A success message confirms the save.

> **Tip:** If you create a contact from the person detail page, the person is already pre-filled.

### Changing the document type

When you create a contact, a person, a case, an episode, a task or an article, you can change the document type without losing your input. Fixed entries such as time, person or title stay, and so do additional fields that the new type also has.

If input in additional fields would be dropped, the dialog **Change the document type?** opens before the change and names every affected field. Values filled in by a quick template, or already in the new form after **Save & next contact**, count as input too. **Keep type** or **Esc** leaves type and input unchanged, **Change type** applies the new type and discards the named fields. Focus then returns to the type selection.

While the fields of the new type load, "Loading additional fields …" is shown and the form does not save yet; on the create pages for people, cases, episodes, tasks and articles the save button is locked meanwhile and refers to this notice. Once loading ends, also after an error, it is available again. If loading fails, the previous fields stay and the message "Could not load the additional fields." offers **Try again**. The dialog requires JavaScript; for articles the application asks the same question without JavaScript too. Offline capture does not offer the dialog. For a type change on a saved person or case, the confirmation described in [File attachments](#file-attachments) applies.

### A Field Goes Away While the Form Is Open

If the application administration deactivates an additional field, replaces it or restricts it for your role while you are filling in a contact, a person, a case, an episode or a task, **Save** does not save anything yet (#3386). The form comes back with your entries, and above them it says **These fields are no longer available:** with the field names. Move the entry to another field if needed, tick **Save without this value** for each listed field and save again. A value that was stored for the field earlier is kept. If the field is available again by then, the form also saves the entry without a tick.

- **Emptied field:** If you deleted a stored value and the field has been deactivated since, the form asks in the same way. The stored value stays in this case.
- **Restricted field:** If you may no longer view the field, the form does not show your entry again. If you emptied a restricted field, no notice appears.
- **Chosen file:** The notice shows the file name. You have to choose the file again if you want to store it somewhere else.
- **Restored draft:** If the draft of a contact holds an entry that no longer has a field, a line above the form shows the technical name of the field. The entry itself is shown by the question when you save.
- **Billable:** If the Time budget module has been turned off since, the same applies to the **Billable** mark.

### Measuring the Duration with the Stopwatch

If your facility has enabled the stopwatch on the **Duration** field, **Start**, **Pause**, **Stop** and **Reset** appear below the field when you create a contact.

1. Press **Start** when the conversation begins. The stopwatch shows the running time and since when it has been running.
2. **Pause** and **Resume** interrupt the measurement.
3. **Stop** enters the duration in whole minutes into the field. You can change the number by hand afterwards.

- **Saving stops it too:** if you save while the stopwatch is running or paused, the measured duration is entered. A number you typed yourself during the measurement is kept.
- **The measurement continues** when you change or reload the page, lock the device or lose the connection. It is there again when you reopen the form. **Reset** discards it.
- **The measurement belongs to your account.** Signing out, Quick exit and switching to another account end it.
- There is no stopwatch when you **edit** a saved contact or in the **tally**.

### Quick Templates

If application support has set up **quick templates** for recurring patterns (e.g., "Counseling 30 min", "Standard check-in"), they appear at the top of the create form for contacts, people, cases, episodes, tasks and knowledge articles. On the [home page](#2a-work-center), a separate quick template widget can be added for each of these areas.

- **Click a template** to open the form with the matching document type and the template's saved values.
- **You can still edit every field** before saving -- the template provides defaults, not a locked form.
- **Your input is kept:** If you have already entered something in the form, a further template opens in a new tab; the current form stays unchanged. Without JavaScript, templates always open in a new tab.
- **Role filter:** You only see templates whose document type you are allowed to access according to your role. Assistants therefore do not see templates for elevated- or high-sensitivity types. Contact templates are available from Assistant upwards, templates for people, cases, episodes and tasks from Social worker upwards, and templates for knowledge articles to Managers and Application support.
- **Self-healing:** If an administrator has deactivated a selection option after the template was created, the corresponding value is silently dropped when you apply the template -- no error, you simply pick an active option yourself.

> **Note:** Application support maintains templates under **Management > Quick templates**. If you find yourself repeating the same documentation pattern, ask them to add a quick template.

### File Attachments

File fields appear when your facility has enabled **Files**. If the module is disabled, records with stored attachments show “File (module disabled)”.

A file can be attached to each event -- for example, a scanned form, a photo of a document, or a PDF.

> **On people and cases as well:** File fields are no longer restricted to events. If your administrator has set up a file field on a **person** or **case type**, it appears in the person's or the case's form and works exactly as described here -- upload, replacement with previous versions, download from the detail view. Two differences: **case files** can only be seen and downloaded by social workers, managers, and administrators (assistants have no access to cases), and files on a person or a case are **deleted together with the person** -- they have no retention period of their own.

- **Upload:** The contact form includes a file upload field. Pick a file from your device and save the event as usual. On people and cases it works identically: pick the file in the form, save the record.
- **Virus scan:** Before saving, every file is automatically checked by a virus scanner (ClamAV). Infected files are rejected -- you receive an error and the event is not saved.
- **Encryption:** All attachments are stored encrypted (Fernet, AES-128-CBC with HMAC-SHA256). Keys are held in the installation-wide `ENCRYPTION_KEYS` key ring, shared by all facilities; facilities do not have separate key rings. That means the file is not readable in cleartext on the server and can only be retrieved through Anlaufstelle itself.
- **Image metadata is removed:** For images (JPG, PNG, WebP, TIFF -- not for GIF and BMP) the embedded metadata is deleted on upload -- above all the **GPS capture location** (on phone photos often the home or current address of the person concerned), plus device model, capture time and the embedded thumbnail, which may still show the uncropped original. The picture itself stays unchanged, and portrait photos stay portrait. This does **not** happen for PDF and Office files -- their document properties may still name the social workers member who worked on them.
- **Image limits:** Raster images may have up to 40 million pixels in total by default, across all frames/pages, and at most 100 frames/pages. An additional conservative image-buffer estimate must fit within 256 MiB. Images exceeding a limit are rejected with a message; small multipage images remain allowed. GIF metadata is still preserved. WebP, PNG/APNG, GIF and ICO headers are checked before opening the image. Approved SVG files are stored unchanged without rasterization. These checks do not guarantee a maximum for total encoder RAM.
- **Maximum size:** By default, **up to 10 MiB per file** are allowed. Your application support can adjust this up to the installation-wide operator cap `FILE_VAULT_MAX_UPLOAD_BYTES` (default: 50 MiB). The stricter of the two limits applies.
- **Supported formats:** PDF, Office documents, and images. Ask your administrator for the exact list allowed in your facility.
- **Download:** Open the detail view of the event (or of the person or the case) and click the file link. The file is automatically decrypted on retrieval and delivered in the browser.
- **Replacing (with version history):** When editing, you can replace the existing file with a new one. The old file is **not** deleted -- it is preserved as a **previous version** and remains downloadable from the detail view via an expandable accordion. Previous versions are only removed when the record itself is fully deleted. This applies to events, people, and cases alike.
- **Removing:** A stored file can be deselected in the form. It disappears from the detail view and can no longer be downloaded; the version chain is kept for traceability until the record itself is deleted. The file remains encrypted on the server and is reported as "removed on ..." in an Art. 15 GDPR access request. This is **not a dead end**: a removed file can still be deleted permanently later (see below and [Section 3a](#deleting-permanently)).
- **Deleting permanently:** For genuine mistakes -- wrong file, wrong person -- there is additionally permanent deletion. It physically destroys the encrypted file including all previous versions. This is **irreversible** and therefore restricted to managers and administration. There are **two** entry points: directly at the file in the detail view of the event, the person, or the case (link "delete permanently" next to the filename) and in the [Files overview](#3a-files-overview).

> **Changing the type discards values *and* files:** If you change the document type on a person or a case -- or remove it ("— No type —") --, the additional fields of the old type no longer apply. A confirmation prompt before saving names both: how many **field values** will be discarded **and** how many stored **files** will be removed. "Cancel" leaves everything unchanged; only "OK" carries it out.

> **Offline note:** Events with file attachments currently **cannot** be saved offline. If you work offline, attaching a file shows an explicit hint. See [Section 8](#8-installing-the-pwa-and-working-offline).

> **Central files overview:** All file attachments in your facility can be browsed and filtered as a single list via the **Files page** -- see [Section 3a: Files Overview](#3a-files-overview).

### Editing a Contact

1. Open the event (via the Timeline or the person chronology).
2. Click **Edit**.
3. Change the desired fields and click **Save**.

> **Note:** Edits are recorded in the event's change history. Previous versions remain visible in the history. Encrypted before-values are also shown in cleartext when your role may see the field; fields above your sensitivity level remain protected as `[Eingeschränkt]` (this fixed history placeholder is currently displayed in German in both interface languages).

> **Concurrent editing:** A version conflict saves nothing. While you still have permission to edit the record and fields, your own input remains in the form; the “Current state” section shows permitted server values and marks differences. Review or copy the input, then deliberately save again: your form values replace the corresponding server values. Permitted text also remains in the form after save or upload errors. Select files again (#2539).

> **Field available only later** (#3374): If the form does not offer a field when you open it, for example because it was deactivated or restricted for your role, saving keeps the stored value of that field, even if the field is available again by then. You can only empty fields that the form shows. The same applies to tasks, episodes, persons, cases and knowledge articles.

### Deleting a Contact

1. Open the event.
2. Click **Delete**.
3. Enter a reason.
4. Confirm the deletion.

> **Important:** If the contact is associated with a **person at the "With additional details" contact stage**, it will not be deleted immediately. Instead, a **deletion request** is automatically created, which must be approved by a second person with the “Deletion confirmation” right (four-eyes principle). You will receive a corresponding notification.

---

## 3a. Files Overview

The files overview is available when your facility has enabled **Files**. Turning the module back on makes retained attachments available again.

The **Files page** (`/attachments/`, sidebar entry **Files**) shows all attachments in your facility as a searchable list -- without having to open the respective record first. It covers files on **events, people, and cases**.

### Access

- **Sidebar navigation -> Files**
- Available to assistants, social workers, managers, and administrators.

### Visibility

You only see files whose record (event, person, or case) **and** whose field reach your sensitivity role:

- Fields with "high" sensitivity remain hidden for social workers at a lower level -- the same gate as in the detail view.
- Attachments of deleted events, people, and cases are not included; neither are files you have removed again in the form.
- **Assistants do not see files on cases** -- cases are not visible to them at all, and consequently neither are their files.
- Facility scoping: you only see files from your own facility.

### "Assigned to" column

Each row states **what** the file is attached to: **Event**, **Person**, or **Case**. The entry is a link and leads directly to the corresponding detail page (for cases only for roles that are allowed to see cases).

### Filters

Three filters above the table:

- **Document type** -- only attachments belonging to records of a specific type (e.g., "Counseling", "Intake form"). Only types you are allowed to view according to your role are offered.
- **Person** -- all attachments for a specific pseudonym. The filter covers **all three** paths by which a file can belong to a person: via their event, directly on the person, and via one of their cases.
- **File type** -- choose a format (PDF, JPEG, PNG, GIF, WebP, TIFF, BMP, SVG, HEIC, DOCX, XLSX, PPTX, ODT, ODS, ODP, DOC, XLS, TXT, CSV, or ZIP); what counts is the type the browser reported at upload, not the detected content. There is no free text field for it.

The filters can be combined and update the list via HTMX without a full page reload.

### Searching by file name

Above the table there is a separate search field with the button **Search file name**. How the search matches depends on what the list is narrowed to:

- **Narrowed to a person, a case, or an event** (the **Person ID** field or the link to the files on the detail page): **part of the file name** is enough.
- **Without such narrowing**, that is across the whole facility: only the **complete file name** including the extension is found. The **Document type** filter does not change this.

Upper and lower case do not matter. Results and the result count only include files that you also see in the list according to the rules under [Visibility](#visibility). The name of the current version is compared, not that of previous versions. In the **Removed files** view (managers and administration) the search covers the removed files. The chosen filters and the sorting of the list apply to the results as well.

If the selection holds more than 5,000 files, the application does not search and asks you to narrow the list instead. Each account can send at most 120 searches per hour; paging through the results counts as well.

File names can contain information about people. The search term therefore does not appear in the address bar and is recorded neither in saved filters nor in the audit log. The back link **Files** returns to the list with the same filters.

### Download

Each row shows the original filename. Clicking it delivers the decrypted file -- exactly as in the detail view of the event, the person, or the case. Downloads are recorded in the audit log.

### Encryption

All files are stored encrypted on the server (Fernet, AES-128-CBC with HMAC-SHA256). Decryption only happens at download request time inside the Django process; admins with direct disk access only see the encrypted binary data.

### Previous versions

Replaced files are preserved as previous versions (see [Section 3 -- File Attachments](#file-attachments)). The Files overview currently only shows the latest version per entry; previous versions are accessible via the entry on the detail page of the event, the person, or the case.

### Deleting permanently

Next to the download, every row carries a trash icon for **managers and administration**: delete permanently. The same entry point sits directly at the file in the detail view of the event, the person, or the case. It is meant for genuine mistakes -- a file that should never have been uploaded (wrong person, wrong file, a real name inside the document).

- The click first opens a **confirmation page**. It names the record in question: filename, size, the assigned record **including the person ID**, the document type, the upload timestamp, and the number of affected versions. Check these details -- two identically named files belonging to two different people are otherwise indistinguishable.
- Once confirmed, the encrypted file **including all previous versions is removed from disk**. **Within the application** there is no trash bin and no way to restore it afterwards -- not even by the administration.
- **Backups are not covered by this.** If your facility runs a media backup, the encrypted file stays there until the backup retention expires and could be brought back by restoring the overall state. If a data subject insists on complete erasure, do not promise otherwise and additionally involve your administration.
- **Legal hold:** if the record or its person is under an active legal hold, the button is disabled and the confirmation page states the reason. Files that must be preserved as evidence cannot be destroyed. The rejected attempt is recorded.
- The operation is recorded in the audit log -- **without** the plaintext filename, but with the record reference and the timestamp. In an Art. 15 GDPR access request it appears there as "attachment deleted"; the file itself is no longer reported as stored, because it no longer is.

**Files already removed.** Anyone who first took a file out of the documentation via the "Remove" checkbox will no longer find it in the regular overview -- yet it remains encrypted on the server. Managers and administration can show these files via **"Show removed files"** above the table and delete them permanently from there.

> **When is removing the better choice?** If the file was professionally correct once and merely should not appear in the running documentation any more, **remove** it via the edit form (see [Section 3 -- File Attachments](#file-attachments)). It then disappears from the interface but stays verifiable -- and the route to permanent deletion stays open via "Show removed files".

---

## 4. Managing People

People in Anlaufstelle are intended to be recorded using pseudonyms. The pseudonym is the primary identifier; the application cannot technically prevent real names.

**Without the People module (anonymous mode).** If application support turns off the **People** module, only anonymous contacts are recorded: the contact form has no person field and states that the contact is recorded anonymously. The person list, person records and cases are then unavailable. Stored people are kept; they and their contacts and tasks are also hidden from the Timeline, event list, search and handover until the module is turned back on. During this time, managers and application support handle data subject requests under **Privacy → Data subject rights** (see [Admin Guide § 7.6](admin-guide.md#76-data-subject-rights-art-15--20-gdpr)).

**Pseudonyms and titles:** Keep person pseudonyms and case, episode and task titles short. Do not enter real names or GDPR Art. 9 data: these navigation labels are stored unencrypted, and no technical check detects all such content. Use the appropriate additional field for details. The shipped `client-notes` and `standard-description` fields are encrypted and elevated; `workitem-details` is encrypted and normal. This remains true only while their encryption configuration stays enabled. Assistants can read task details but not the elevated person, case or episode standard fields.

### Contact Stages

Each person has a **contact stage**:

| Level | Description |
|---|---|
| **Pseudonym only** | Only the pseudonym is stored, plus the age group |
| **With additional details** | Additional personal details are stored (restricted access, opening the person detail page (once per page request) is logged) |

> **Note:** Opening the **detail page** (`/clients/<id>/`) of a person at the "With additional details" contact stage is logged (`VIEW_QUALIFIED`, once per page request), as is opening that person's page under **Privacy → Data subject rights** (`/privacy/data-subject-rights/<id>/`). Free-text review, the edit form for the same person, an event, a case and a search result do not generate this `VIEW_QUALIFIED` entry. Person/case field filters and delivered dynamic person/case columns have the separate list audits described below.

### Creating a Person

1. Navigate to **People** (`/clients/`) and click **Create person** (or go directly to `/clients/new/`).
2. Fill in the form:
   - **Pseudonym:** A unique name within your facility (e.g., a self-chosen nickname). The pseudonym must be unique within a facility.
   - **Contact stage:** Select "Pseudonym only" or "With additional details".
   - **Age group:** "Under 18", "18--26", "27+", or "Unknown".
   - **Document type and additional fields:** In the bundled person type, notes are stored in the standard field `client-notes` (optional, visible according to role and sensitivity).
3. Click **Save**.

### Searching for People

Use header search to find people by pseudonym or by unencrypted fields enabled for search with Normal sensitivity. On the **People list** (`/clients/`) it filters the list directly as you type. Hits appear in the same alphabetical order under German rules as the person list. The toolbar above the list also offers **contact stage**, **age group** and the **filter panel**: choose a person type and its permitted field conditions. When only one person type is offered, the selector is omitted. The [Events list](#events-list) rules apply; people without the matching type satisfy neither **No** nor **Not filled in**. The explanation of the contact stages is a line below the table.

The **Contact entry** block combines a type, field conditions and a period. The period also works on its own. If the end date is before the start date, the list stays empty and says why. **Without a visible matching contact** finds people without a directly assigned contact visible to your role that meets every condition, including people with no visible contact.

**Only with an active facility ban** is offered when an active ban type exists and uses the banner rule. The People filter and row markers show the safety status even without permission to read the ban type; its contents and reason remain protected. Read permissions for contact conditions and business details remain unchanged.

Valid own field conditions or a used contact block produce `LIST_FIELD_FILTER` once per normalized filter state in the session, without values or person identifiers. Type selection alone, stage, age, the ban shortcut alone and discarded conditions do not produce this entry. The search term is not part of this filter state: typing in the search field does not produce an entry per keystroke. The search term is not stored automatically; its chip removes it. [Saved filters and columns](#2b-personal-list-views) are available here too.

> **Note:** People with an active facility ban carry the red badge **Facility ban** in the list (see [Facility ban banner](#facility-ban-banner)).

### Person Detail Page and Chronology

The detail page of a person (`/clients/<id>/`) shows:

- **Master data:** Pseudonym, contact stage, age group, notes
- **Chronology:** All previously documented contacts for this person, newest first
- **Open work items:** Tasks and hints assigned to this person

From the detail page, you can use **Document contact** to record a contact for this person directly, or **Create task** to add a task.

### Editing a Person

1. Open the person detail page.
2. Click **Edit**.
3. Change the desired fields (e.g., upgrading the contact stage).
4. Click **Save**.

> **Note:** Social workers and above may change pseudonyms and upgrade the contact stage. Only managers or application support may downgrade a person from “With additional details”. A change in contact stage is automatically recorded in the audit log.

> **Concurrent editing:** A version conflict saves nothing. While you still have permission to edit the record and fields, your own input remains in the form; the “Current state” section shows permitted server values and marks differences. Review or copy the input, then deliberately save again: your form values replace the corresponding server values. Permitted text also remains in the form after save or upload errors. Select files again (#2539).

### Merging People (Duplicates)

If the same person was accidentally created twice -- for example under two spellings of the pseudonym -- the two records can be merged afterwards. A hint already helps to avoid this at **creation time**: as soon as you type a pseudonym that resembles an existing person, "A similar person already exists" appears below the field with a link to that record. The hint blocks nothing -- you can still save.

If the duplicate already exists:

1. Open the record of the person that is to be **dissolved** and choose **Merge with duplicate** in the **More actions** menu (⋮).
2. Search for the target person -- the record that remains. The search also finds similar spellings.
3. The confirmation page shows **both records side by side** (contact stage, age group, creation date, last contact, number of events/cases/attachments) plus a statistics warning and the deadline note. The page itself tells you which of the two paths applies:
   - **Merge directly** -- if both people are at "Pseudonym only"; only the **manager** may do this.
   - **Request with confirmation** -- as soon as one of the two people carries "With additional details" (or a social workers member takes this path). Enter a reason; confirmation happens under **Privacy → Deletion requests**, where the request appears as its own kind, **Merge**, with its target. Until then the record is flagged as "merge requested" and stays usable.

What happens:

- **Events, cases, tasks and the recent-visits list move completely** to the target record. For the additional details, the target keeps its values; values from the source only fill empty fields. The contact stage rises to the higher of the two -- never the other way around.
- The dissolved record disappears from list, search and selection fields and sits in the **trash** with the note "merged into ...". Until the trash period expires, the application support can use **Revert merge** there -- the moved entries return; entries newly documented since the merge stay with the target. After that, the empty shell is anonymized for good like any deleted person; the reference to the target remains. If a **legal hold** covers either record, reverting is not possible while it lasts -- the application support gets a corresponding message. Reverting is also refused if the kept person had no document type before the merge and holds values in extra fields the merge did not fill (including fields first filled since): empty those fields first, then revert again -- the message says so. A closed case is read-only: if merging, approving the request or reverting would move it to the other person, the action is refused with the message "The case is closed. Changes are only possible after reopening it."; the lead or the application support reopens the case first.
- In an **Art. 15 GDPR access record**, the target record states in its "Merges" section which record was merged into it and when; the access record of the dissolved record conversely states "Merged into". The access log of the dissolved record stays with its own dataset -- a request covering the full history of both predecessors is answered with **both** access records.

> **Offline:** Data of the dissolved record cached on devices is discarded at the next sync. If an event for it was **already documented offline** but not yet transmitted, it is not silently rebooked to the target record -- as with a deletion, it goes to the **conflict list** (dead letter) for follow-up, so that nothing is rewritten in the documenting person's name without their knowledge.

---

## 5. Hints and Tasks (Work Items)

Tasks and reminders appear when your facility has enabled **Tasks**. A disabled module also hides task views in the synchronized offline app. Turning the module back on restores access to saved tasks.

Tasks without a person remain visible. Tasks linked to people in the trash or inactive people are excluded from the inbox, timeline, focus box, profile, navigation counts and handover; their detail links return 404, as do their edit links for users permitted to edit tasks. Timeline contacts, bans and activities targeting people, events, tasks or cases also exclude these people; entries without a person remain visible. Restoring a person who remains active makes the eligible tasks visible again. Profile favorites and recent visits also exclude deleted or inactive people. Profile event lists and contact counts, the contact count in the Timeline key figures row, and handover events include only role-visible documentation that is not deleted and belongs to active people outside the trash or has no person attached.

The ordinary person record and its deletion, merge, contact-stage downgrade and legal-hold forms return 404 for deleted or inactive people. The event list, event detail and attachment links, event search and ordinary event CSV export also exclude events belonging to deleted or inactive people; eligible events without a person remain visible. Status responses and their replays return 404 for these person-linked tasks before returning task content. The completed-task count shown when loading fragments counts only readable tasks. A pending deletion request alone does not block these readers; restoring a person who remains active makes eligible records visible again. The person ranking in statistics shows only active people outside the trash; the next visible person moves up. Aggregate statistics remain unchanged.

**Work items** are used for internal team communication. There are two types:

| Type | Description |
|---|---|
| **Hint** | Information for the team that does not require direct action |
| **Task** | A specific assignment that needs to be completed |

### Status Lifecycle

```
Open → In Progress → Done
           ↓
       Dismissed
```

Work items can have three priority levels: **Normal**, **Important**, or **Urgent**. Urgent tasks appear at the top of the list.

### Opening the Inbox

Navigate to **Tasks** (`/workitems/`). The inbox shows:

- **Open:** New tasks and hints assigned to you or not yet assigned to anyone
- **In Progress:** Tasks that you (or colleagues) have taken on
- **Completed in the last 7 days:** Items completed or dismissed

### Counters in the navigation

On the **Tasks** navigation item, a counter shows the open tasks assigned to you or not yet assigned to anyone; a red counter next to it names the overdue ones. The **Privacy** area and its **Deletion requests** and **Rectifications** tabs show the open requests you may review there. The counters show numbers only, no content; at zero no counter appears.

The counters update themselves without reloading the page: in a visible tab every 30 seconds, and immediately when you return to the tab or the connection comes back. This update does not count as activity; an open tab does not keep your session alive, and after the automatic sign-out your next click leads to the sign-in page as usual. After signing out, or when you lack the permission, the updates stop. During a disruption, the last numbers shown stay in place.

### Changing Status

Directly on the inbox card of a work item, you can change the status with a click:

For an **open** task:

- **"Take over"** -- automatically assigns the task to you
- **"Mark as completed"** -- closes the task
- **"Close as not relevant"** -- discards the task without deleting it

For a task **in progress**: **"Completed"** closes it; **"Reset"** returns it to open.

The list updates without a page reload.

### Creating a Task or Hint

1. Click **Create task** in the inbox (or navigate to `/workitems/new/`).
2. Fill in the form:
   - **Type:** "Task" or "Hint"
   - **Title:** A brief, concise description
   - **Document type and standard field:** Enter details in the configured additional field; the shipped type encrypts this field.
   - **Priority:** Normal, Important, or Urgent
   - **Due by** and **Time:** The task's deadline (optional). The time, such as “15:14”, is only possible together with a date; without a time, the task applies to the whole day.
   - **Assigned to:** A specific person from your facility (optional -- leave blank if the task applies to everyone)
   - **Person:** If the task concerns a specific person (optional)
3. Click **Save**.

> **Tip:** If you create a new task from the person detail page, the person is already pre-filled.

### Editing a Task

1. Open the task by clicking on the title.
2. On the detail page, click **Edit**.
3. Change the desired fields and save.

> **Concurrent editing:** A version conflict saves nothing. The edit page opens again and shows the saved state. Review that state and re-enter your own unsaved changes.

### Filter: Assigned to Me

In the inbox view you can activate the **"Assigned to me"** filter. With it enabled, you only see tasks and hints that are assigned to you personally -- general (unassigned) entries and entries for other people are hidden.

The filter is useful when you want a clear overview of your own open items without being distracted by the whole team list.

### Bulk Edit

If you want to change several tasks at once, use bulk edit mode:

1. In the inbox, select the desired tasks via the **checkbox** to the left of each card.
2. A **bulk dropdown** with the available actions appears at the top.
3. Change **status**, **priority**, or **assignment** centrally for all selected entries at once. For the assignment, choose a person or explicitly **Remove assignment**; without a choice nothing changes.
4. Confirm the change -- all marked entries are updated together.

The selection includes only visible tasks. Changing a filter or collapsing completed tasks removes hidden entries from the selection. For new assignments, the forms offer only active accounts in the same facility with a role eligible for tasks. Inactive accounts remain available in the “Assigned to” filter so that historical tasks can still be found.

### Reminder vs. Due Date

Tasks have two distinct time fields:

| Field | Meaning |
|---|---|
| **Due by** | Deadline -- the latest point at which the task must be completed |
| **Time** | Optional time for the deadline, in the facility's local time. The list and the detail page show it next to the deadline, such as “Today · 15:14” |
| **Follow-up on** | The date from whose preceding day the task is highlighted when you open the inbox/list -- usually before the due date |

**Example:** **Due by** is April 15th, and **Follow-up on** is April 10th. The yellow “Due tomorrow” badge appears on April 9th; the orange “Due today” badge appears from April 10th until the task is closed. There is no email, push message or background notification.

Both fields are optional. You can also create a task with only a due date, or only a reminder.

The time only changes the order within a day: tasks without a time come first, followed by those with a time in ascending order, online and offline. A task still becomes overdue only on the day after its deadline, even if its time has passed; due filters, reminders and counters also count in whole days. To remove the date of a task with a time, also clear the time; otherwise the form reports an error at the “Time” field.

### Recurring Due Dates

For recurring tasks (e.g., monthly counseling sessions, weekly check-ins), you can set a **recurrence rhythm** (e.g., weekly, monthly).

As soon as you set such a task to **"Done"**, a **follow-up task** with the same title and a new date based on the chosen rhythm is created automatically. That way you do not have to recreate the task manually every time.

---

## 6. Search

**Search** finds people by pseudonym or field values and events by person pseudonym or content fields. It searches unencrypted fields enabled for search with Normal sensitivity. People found only by a field value show “Match in field values”. In the case list, the same rule applies to titles and case fields. Person hits appear in quick search, on the search page and in the merge search alphabetically under German rules, as in the person list. Search is accessible in two ways:

### Global Search (Quick Search)

The shared search field is **always visible in the header** on signed-in online pages, on desktop and smartphones. It is shown to roles with access to application search. When **Quick exit** is hidden, search takes up the full row.

1. Start typing in the search field. After a short delay, results appear as a dropdown.
2. A maximum of **5 people** and **5 events** are displayed.
3. Click on a result to jump directly to the detail page. The arrow keys select a suggestion and Enter opens it.
4. Use **"Show all results"** to go to the full search page.

> **Tip:** Press the Escape key to close the search dropdown.

**On list pages:** On People, Contacts, Cases and field templates the search field filters the list directly as you type. On People, Contacts and Cases the term appears as a **Search: …** chip beside the active filters; the address is replaced, so the browser history does not grow with every intermediate term. The dropdown does not open by itself here: from two characters, open it with the **Search everywhere ↓** button inside the field or with the Arrow-down key. Enter still leads to the full search page. Cases and field templates no longer have a search field of their own. Without JavaScript, the filter panel contains a **Search term** field with **Filter**; on field templates a search field with **Filter** is in the toolbar.

**On the management overview:** On the **Management** page, the search field suggests up to five field templates to the application support instead of people and contacts, matching the term in the name or slug; inactive templates are marked “Inactive”. A result opens the template for editing. Below the results, **All field template results** leads to the filtered field-template list and **Search everywhere** to global search. Enter opens the filtered field-template list. The search of the field-template list now also matches the slug.

Search is limited to 30 requests per minute. When the limit is reached, the dropdown and the search page say: “Too many requests in a short time. Please wait a moment and try again.”

### Full Search Page

For more extensive research, the search page at `/search/` is available. It is accessible via the "Show all results" link in the quick search; pressing Enter in the header search field also takes you straight there. On the search page, that same field updates the full results. The search in the document-type overview remains separate.

- The **grouped overview** shows up to **10 results** per group, but the group heading always states the **total number**.
- The filter chips **"All types · Persons only (N) · Events only (N)"** narrow the page to one type (`?type=person` or `?type=event`); within the filtered list you page through all results.
- At the bottom of the page, the block **"What search does not find"** explains which data is deliberately excluded from search.

> **Note:** Fields configured as encrypted are not included in search results.

### Typo-tolerant Search (Fuzzy)

Search also finds results when you make a typo or a name has been stored in a slightly different spelling. Examples:

- Entering **"Muller"** also finds **"Müller"**.
- Entering **"Tomas"** also finds **"Thomas"**.

Technically this is based on trigram similarity in the PostgreSQL database (pg_trgm) -- you do not have to worry about the details.

**Similarity threshold:** Per facility, your administrator can configure how "strict" fuzzy search behaves (value range 0.0--1.0, default around 0.3). A **lower value** returns more results but also more false matches; a **higher value** is stricter and only shows very similar terms.

---

## 7. Statistics and Export

> **Access:** Statistics and exports are only available to **managers** and **application support**.

### The Three Tabs at a Glance

The **Statistics** area has three tabs. They differ by task, protection of the figures and data source. All concern your own facility; access is restricted to managers and application support.

| Tab | Purpose / audience | Small counts and pseudonyms | Data source |
|---|---|---|---|
| **Overview** | Internal view of key figures, charts and tables | no small-count suppression on screen; top persons shown by pseudonym | monthly aggregates with live fallback; person metrics live across the entire period; fully live with a document type filter |
| **Dataset reports** | Preview and files for a specific question, such as **General key figures**, example activity report, counselling hours, needle exchange or **Sum of number fields** | small counts suppressed, no person pseudonyms | live; exception: the example activity report PDF uses monthly aggregates with live fallback and live counts of distinct persons |
| **Releases** | Internal check of released reporting periods | no statistics | marked releases in the audit log |

**Shared period:** Overview and Dataset reports use the same period bar; switching tabs keeps the period. Releases lists releases regardless of that period and passes it on to the other tabs. The document type filter applies only to the Overview and its event list, not to Dataset reports.

**Why figures can differ:**

1. **Suppression:** Dataset reports suppress small values according to the facility's k-anonymity threshold (default 5); additional values may be removed to prevent reconstruction. The Overview shows unsuppressed internal figures. Suppression alone does not guarantee that a release is anonymous.
2. **Population:** The Overview counts events regardless of their report mapping. Reports count, for example, mapped events, events linked to a person, persons or contributions to a numeric-field sum, depending on their definition. Report cards and tables state the population; explicitly excluded types can therefore appear in the Overview but be absent from a report evaluation.
3. **Data source:** Live queries see the current records and lose deleted events. Stored monthly aggregates can preserve past event counts; missing snapshots and partial months are queried live. Distinct persons are counted live across the entire period, **not** by adding monthly person counts. Check the source statement for each format.

| You want to … | Location |
|---|---|
| view the course of the work internally | **Overview** |
| process individual events with pseudonyms internally | **Overview → Event list** |
| release key figures or a specialist evaluation as a file | **Dataset reports**, for example **General key figures** |
| check earlier releases and overlapping periods | **Releases** |

> **Tip:** Use Dataset reports for figures intended for outside parties. Enter recipient and purpose in the export bar and check [Releases](#releases-manager--admin). The preview is not a release; file downloads are logged. Sharing requires a professional and data-protection assessment even with suppression.

### Import CSV Data

The import wizard for people and events is available only to **application support** and is blocked while the **People** module is turned off. See [Admin Guide § 2.12 "Data import"](admin-guide.md#212-import-wizard) for the complete step-by-step instructions covering file limits, mapping, dry run, commit, and abort. Unlike file attachments, the import file is not scanned for viruses.

### Statistics Dashboard

1. Navigate to **Statistics** (`/statistics/`).
2. Select a time period:
   - **Last 30 days** (default)
   - **Last 90 days**
   - **Last 180 days**
   - **Calendar year** (with year navigation, see below)
   - **Custom period:** Enter start and end dates manually.

   > The three "Last N days" windows are **rolling** and end today; both ends count, so "Last 30 days" spans exactly 30 days. Calendar words are reserved for calendar units -- which is why the calendar period is called "Calendar year" and the rolling windows are named after their length.
3. The dashboard updates automatically and displays aggregated key figures for contact numbers, document types, and person groups.

> **Note:** The "Overview" tab -- this dashboard -- counts events in the period **regardless of their report assignment**, including events whose document type is not assigned to a report or is explicitly excluded from reports. The report assignment (called "report key" in the configuration) affects the figures only on the "Dataset reports" tab. The two tabs may therefore show different figures for the same period; the "Dataset reports" section explains further reasons. The population evaluated by an individual table is stated below its heading: "Contacts by age group", for example, counts only events linked to a person.

### Year Navigation

To view data for a specific year:

1. Click **Calendar year**.
2. Use the arrow buttons to the left and right of the year number to navigate to the previous or next year.
3. For the current year, the period from January 1st to today is shown. For past years, the full year (January 1st -- December 31st) is displayed.

### Trend Charts

Below the key figures, the dashboard shows three interactive charts:

| Chart | Description |
|-------|-------------|
| **Contacts Over Time** | Line chart with monthly breakdown of contacts (Total, Anonymous, Pseudonym only, With additional details) |
| **Document Types** | Bar chart showing the distribution by document type (e.g. Contact, Counseling, Needle Exchange) |
| **Age Groups** | Doughnut chart showing the demographic distribution by age group |

The charts update automatically when the time period is changed.

**Data Source Indicator:** Without a document type filter, the line chart legend shows whether a data point comes from a **Snapshot** (pre-computed monthly data) or from **Live Data** (current database query). Snapshots ensure that historical trends are preserved even after retention periods expire; with a document type filter, the chart uses live data throughout.

**Document Type Filter:** Use the "All document types" dropdown above the charts to filter the view to a specific document type.

> **Note:** Charts are not shown when printing. Use the Dataset reports tab for report files.

### Event List (CSV, Internal)

The Overview offers **“Event list (CSV, internal, with pseudonyms)”**. The file contains individual events in the selected period, restricted to the selected document type if one is chosen. Static columns are date, time, document type, person, contact stage and age group, followed by the dynamic fields visible to your role, except file fields (attachments stay in the protected file download). The **“Person”** column can contain a pseudonym. Pseudonyms remain personal data: this is **not anonymised statistics**. Sharing requires an appropriate legal basis; use Dataset reports for figures intended for outside parties. If the **People** module is turned off, the file still contains every contact in the period; the person, contact stage and age group columns are then empty.

When the clocks go back, the times from 02:00 to 02:59 occur twice. Only there does the **“Time”** column also say which hour is meant: `02:30 daylight-saving time` for the first, `02:30 standard time` for the second. If the interface is set to German, the markers are `Sommerzeit` and `Winterzeit`. Spreadsheets read these cells as text.

If a custom field has the same name as one of the static columns, its heading gets a number, for example **“Date (2)”**. The static column keeps its name.

1. In the statistics dashboard select the period and, if applicable, document type.
2. Optionally enter **recipient** and **purpose** in the export bar.
3. Click **Event list (CSV, internal, with pseudonyms)**. The filename is `export_YYYY-MM-DD_YYYY-MM-DD.csv`.

A successful download is recorded as a release in the audit log and appears under **Releases**.

### PDF Export

PDF files are available on the **Dataset reports** tab: every report card offers CSV, JSON, XML and PDF in the shared export bar. Select the report and check its preview, population, suppression and data source; optionally enter recipient and purpose, then click **PDF Export**. The download contains the suppressed report data prepared for that format, without person pseudonyms. The example activity report uses a different data source from its live preview (see below). The Overview itself has no PDF export; `internal=1` does not provide an internal PDF mode either.

### Example Activity Report

The example activity report generates a structured report based on a fixed example layout. It is a customizable example or template -- not a binding or current official proof, and no guarantee for state-specific requirements.

1. Select the time period. It applies to the entire statistics area and is kept when you switch tabs.
2. Open the **Dataset Reports** tab and pick the **Example Activity Report** card.
3. Click **PDF export** below the preview. The file is downloaded (filename: `sample-report-1_YYYY-MM-DD_YYYY-MM-DD.pdf`).

> **Tip:** For semi-annual reports, select "Custom period" and set the start and end dates to 01/01 and 06/30 (or 07/01 -- 12/31). "Last 180 days" is a rolling window and never lines up exactly with a calendar half-year.

**Example activity report PDF source: monthly aggregates with live fallback.** Complete past months are read from available monthly evaluations; missing snapshots and partial months are calculated live. Stored event counts can therefore survive retention deadlines. “Unique persons”, however, is counted live across the entire period, not added up month by month. The footer states the source and, where applicable, the timestamp of the monthly aggregates used. This report's preview and CSV/JSON/XML are calculated live and can therefore differ from its PDF for the same period.

### Dataset Reports (CSV / JSON / XML / PDF)

With **Time budget** enabled, **Contact time report** shows event counts
and documented minutes for each active contact type with a duration
field. It includes billable minutes, minutes linked to a case, and totals.
Contacts without a usable duration still count as events. The preview,
CSV and PDF use the same suppression. Subtotals and totals remain hidden
when differences could reveal small groups. A second breakdown, “Time
by case link”, shows the same contacts without a case, with a case but
no outcome goal, at open and at achieved outcome goals. A goal counts as
achieved when it was marked achieved by the last day of the period. The
current state is what counts: if the mark is withdrawn, the goal no longer
counts as achieved in any period; marking it again sets today's date. A
row appears only with at least k different people; contacts without a
person count individually. The minutes of this second breakdown appear
only when the contacts with a duration in every row come from at least k
people. The “Breakdown” column separates both
tables in the preview, CSV and PDF. It appears only while the first
table shows its total event count; otherwise a notice reports the
suppression. Its minutes appear only in full and only while the totals
are visible too. There are no rows per case,
person or staff member.

The **Dataset Reports** tab lists every reporting standard configured for your facility -- the example activity report as well as any others your administrator has added. The **Sum of number fields** report appears when at least one active, non-excluded event type has an active number field bound to the `quantity_units` report key. Types without a bound number field or with the type report key `excluded` (“Explicitly belongs in no report”) are neither counted nor listed for this report under “Appears in”. It shows events, contributing events, and the quantity total for the selected period by type. The preview and CSV/PDF use the same suppressed values; if fewer than *k* events contribute to a sum, that sum remains hidden.

1. Pick the **card** of the report you want. Each card states in one sentence what the report shows, which population it evaluates, and whether it is calculated live or read from monthly aggregates.
2. A **preview** with the figures for the selected period appears below. The address remembers your choice (`?ansicht=datensaetze&bericht=…`), so bookmarks and the back button work.
3. Use the shared export bar with optional **recipient** and **purpose** to download **CSV**, **JSON**, **XML** or **PDF**. CSV suits spreadsheets, JSON and XML other systems. Each file is generated anew; only the example activity report PDF reads from monthly aggregates with live fallback, its other formats read live.

Clicking a time period does not discard your report selection -- the card and preview stay in place and the figures update.

**Completeness notices:** Above the preview you can see what the report does *not* show -- for example events whose document type maps to no report category, or events without a person reference. A yellow **Note** badge means data is missing, so the figures are too low. A grey **Info** badge means the data is included but missing from individual sub-analyses. If it says "No completeness issues detected", the built-in checks detected no problems; this does not guarantee complete capture.

**Small case numbers are suppressed:** The preview and downloads apply small-count protection -- values below your facility's k-anonymity threshold (default 5) are removed, to make inferences about individual persons harder. Suppression alone does not guarantee anonymity. How a removed value is **displayed** depends on the format: as a dash in the preview, as an empty cell in the CSV (the metadata line at the top of the file points out the suppression), as `null` in JSON, and as an empty element in XML. Occasionally a second, larger value is dropped as well -- this is intentional, because otherwise the suppressed value could be calculated back. For the same reason, completeness notices contain no digits at all when the numbers are very small.

**Data source: live query.** Below the preview you can see where the figures come from. The preview and CSV/JSON/XML recalculate the figures from the current data on **every request**; this also applies to other reports' PDFs. Depending on the report, that data is events, cases or persons. Values based on events therefore appear empty for periods whose events were removed after the retention deadlines -- unlike the example activity report PDF, which reads from the monthly aggregates. Figures that count cases or persons themselves (such as “Example: case key figures” or the new intakes in “Example: person key figures”) do not change when events are deleted. The file formats carry the same statement in machine-readable form: in the CSV metadata line at the top of the file, and in JSON and XML as the field `data_source` (value `live`).

> **Note:** Every download is recorded in the audit log; the preview is not. An empty period looks like suppression in the preview -- when in doubt, check the selected time period.

**Report display after disclosure protection.** The application support can select and reorder columns for configurable reports. They can choose a bar chart preview for **Example: events per document type**. A dash marks a gap where a value was suppressed. **Data as a table** shows the same protected rows. Authorized readers can open available hidden reports at their direct addresses. [Configure facility reports](admin-guide.md#configure-facility-reports).

### Releases (Manager / Admin)

The **Releases** tab shows no statistics, but your facility's marked releases: timestamp, artifact, format, reporting period, recipient and purpose. Display is limited to **50 entries per page**, regardless of the selected statistics period. That period is kept when switching tabs.

**A release is** a successful download of the internal event list or a dataset report as CSV, JSON, XML or PDF with a reporting period and a release marker in the audit log. **Not recorded here** are report previews or sharing outside the application, such as forwarded files and screenshots.

**Overlap warning:** The page marks distinct, overlapping reporting periods of the same artifact. Registered counting dimensions determine related reports: the event family includes **General key figures**, **Sum of number fields**, **Example: Events by document type**, **Sample activity report**, monthly trend, counseling hours, needle exchange balance, ban overview and service distribution, including their categories and subsets. **Client metrics** additionally shares the person dimension with general key figures; case metrics is outside the event family. Across related reports, identical periods also trigger a warning. A relationship means neither equal populations or units nor complete protection against reconstruction across all reports. File format and recipient do not affect this comparison; repeated downloads of the same report for an identical period remain excluded. Older entries without a backend key are grouped by format, falling back to target. Checks consider **all matching releases still recorded** for the facility, including those outside the displayed page and beyond 500 entries. The notice at the top counts only affected releases on the current page. `RELEASE_LOG_LIMIT = 500` is a service-call default, neither the page size nor a limit on this period check.

The warning does not prevent a release. Differences between overlapping files can reveal suppressed information, even without visible suppression. Identical periods of the same report are excluded from the warning algorithm; changes in records or source timestamps can still produce different contents. Check recipients and possible combination: different recipients reduce the risk only under the **organisational assumption** that they do not combine the files; the application does not guarantee this.

Enter the **organisation as recipient**, not a contact person. Recipient and purpose are optional; each allows at most 200 characters. Detected email/phone patterns and typical personal-name pairs are rejected before download. The check is heuristic and cannot detect every personal detail.

The list contains only entries with a release marker; unmarked exports are absent and are not added retroactively. Marked report files are exempt from normal audit retention deadlines; screen views are not. This does not guarantee a permanently complete history: unmarked entries and sharing outside the application remain invisible.

Further organisational rules are in [Admin Guide § 8 “Releasing Reports”](admin-guide.md#releasing-reports-what-you-need-to-know), particularly on short periods and combining files from different sources.

### Reviewing Deletion Requests (“Deletion confirmation” Right)

When a social worker, manager or application support wants to delete a contact belonging to a person at the "With additional details" contact stage, a **deletion request** is created that must be approved by a second person with the “Deletion confirmation” right.

1. View open deletion requests at `/deletion-requests/`.
2. Click on a request to view its reason and the available information about the affected record. **View record (new tab)** opens the event, person record or case in a new tab; the review page stays open in the original tab. A merge has separate links for the source and destination records.
3. Click **Approve** or **Reject** and confirm.

The review page does not extend your reading permissions: event information and links follow sensitivity and your role; case information and links require at least the social worker role and an available case belonging to an active person outside the trash. Hidden, deleted or missing targets receive a neutral notice without a link; hidden events also omit the document type, timestamp and pseudonym. You can still review the request based on the requester and reason. A withdrawn request keeps links to targets that remain visible; the withdrawal notice stays visible and a decision is no longer possible.

> **Important:** The “Deletion confirmation” right is granted independently of the role. When an account is created it is preset for managers and application support and can be deselected; other roles do not get it unless chosen. Without the right, a manager cannot approve either. You cannot approve or reject your own request (four-eyes principle). See [Admin Guide § 7.5](admin-guide.md#75-deletion-requests-four-eyes-principle--dual-approval) for how it is granted.

Regardless of your role: As the requesting person, you can withdraw your own deletion request yourself as long as it is still **pending**. At `/deletion-requests/`, your own pending request shows the **Withdraw** link next to the four-eyes notice. The confirmation dialog explicitly says: **Nothing is deleted — the data remains unchanged.** Afterwards, a new deletion request for the same target is possible at any time. The request remains visible to the approver pool in the **Withdrawn** section, and the withdrawal is logged with the final status **Withdrawn**.

---

## 8. Installing the PWA and Working Offline

Anlaufstelle can be installed on your smartphone or tablet home screen like a native app -- no app store required.

### On Android (Chrome)

1. Open Anlaufstelle in Chrome.
2. Tap the three-dot menu at the top right.
3. Select **Install App** or **Add to Home Screen**.
4. Confirm with **Install**.

The app now appears as an icon on your home screen and opens in full-screen mode without the browser address bar.

### On iOS (Safari)

1. Open Anlaufstelle in Safari.
2. Tap the share icon (square with an upward arrow).
3. Scroll down in the action list and select **Add to Home Screen**.
4. Optionally enter a name and tap **Add**.

### On Desktop (Chrome / Edge)

1. Open Anlaufstelle in the browser.
2. An install icon (screen with arrow) appears on the right side of the address bar.
3. Click on it and confirm with **Install**.

The installed app behaves like a regular program and is accessible via the Start menu or the desktop.

> **Note:** The app is a **Progressive Web App (PWA)**. An **offline mode** is now available for streetwork use (see below) -- you can record events without an internet connection and sync them later.

> **Firefox (Android):** Firefox does offer "Install", but the app always opens with the address bar visible. For the true app mode without the address bar, use **Chrome, Edge, or Samsung Internet** (Android) or **Safari** (iOS).

### Offline Capture (Streetwork)

**Legal holds when working offline.** The dossier and the lists show the last known protection status of people, cases, contacts and tasks. If the app learns about a hold before you save, your input remains visible in the open form. Keep the form open. Once the hold has been lifted and the dossier has been refreshed, you can continue if the record is unchanged.

If a hold prevents a locally saved change from syncing, your draft stays on your device. Open `/offline/conflicts/` and check the notice under **Non-transferable**. Select **Try again** once the hold has been lifted. **Discard** removes your local change.

**Offline tasks.** The person’s record and the facility sync separately. With up-to-date copies, the account ID filter only matches visible accounts, even for local tasks. Choose “All” in the assignee filter to include tasks with hidden assignees. Records and forms already open may still show old names. Check the assignment online after a role change.

The task creation form at `/workitems/new/` offers locally prepared document types and their fields. Use those fields for details. The title is stored unencrypted.

“Last contact” in the person list and offline bundle, and the ordering of person suggestions, use only contacts that are not deleted and whose document type is visible to the current role. With no visible contact the value is empty. Contacts older than the bundle event list’s 90-day window still count toward this value.

People in the trash and inactive or already anonymized people cannot be fetched again as offline bundles, including conditional requests. A pending deletion request alone does not block fetching; restoring a person who remains active permits it again. If the server refuses to provide a person who is no longer available, the application removes an existing copy from the device at once. While changes for that person are still waiting to be transferred, the copy and the changes are kept for the time being.

**Demo entry** (#2511): After “Start demo”, only demo mode (`DEMO_MODE`) derives the offline key from the publicly known demo password and the account-specific server salt; the absolute maximum lifetime also applies here. When starting the demo or switching facility or role, the server requests clearing of old browser storage via `Clear-Site-Data` as before; the destination page then derives the new key. If the account password differs, the start is rejected with a visible error before that clearing; salt-fetch or derivation failures are also displayed. If navigation interrupts preparation, the next authenticated page retries it; no demo restart is needed for this. An existing valid key is confirmed without deriving it again or extending its lifetime. The account password is never reset by this flow. Demo data is synthetic; the known password offers no confidentiality against other demo visitors.

**Offline key and revocation check** (#2528). The non-extractable `CryptoKey` derived from the password and server salt remains stored in browser IndexedDB across tab, browser and device restarts. “Non-extractable” prevents export through WebCrypto; protecting the stored key against access to the browser profile depends on **device encryption and screen locking**, which are mandatory for offline devices. Derivation freezes an absolute deadline using the facility's `session_absolute_hours` (default 12 hours). Activity and navigation never extend it. The app checks on load, before decryption/storage/replay, on tab return and every 60 seconds. At expiry it removes the key and displays “Offline key expired — please sign in online”; unsent work stays encrypted and becomes readable after another online sign-in with the same password and salt. The idle window still applies separately. Missing or invalid expiry metadata blocks access; bundles without valid `expiresAt` are expired. An observed backwards device clock locks the key, but clock manipulation remains a residual risk. A powered-off app cannot remotely delete the key.

An HTTP/network/processing error fetching revocations (including 500/429), or an invalid response structure, pauses queue and edit replay: “Synchronization is waiting for the revocation check”. The blocking state is stored in local IndexedDB. Each replay run also requires its own fresh, structurally valid, successfully applied and persisted revocation check; an earlier approval never authorizes a later run or another tab, even when metadata writes and fallback deletion both fail. Missing or unreadable metadata blocks replay; recovery from a read failure also requires another successful check. The next sync sequence checks again, as does a direct save from the offline client record. A failed check preserves unsent work in encrypted form. Existing idempotency keys remain intact, and the server gates (422 for revoked people, 409 for status conflicts) remain authoritative. Device encryption does not replace these server checks.

For assignments without a reliable internet connection -- for example, outreach work -- you can use Anlaufstelle in offline mode.

**Before the assignment (online):**

1. Open the person list.
2. For each person you want to take along, tap the offline-toggle button in the **Offline** column of the person list -- or, on the person's detail page, tap **Take offline**. Pseudonym, master data, and the most recent events are then encrypted and loaded onto your device for offline use; an **Available locally** badge confirms it. Up to 20 people at a time.
   **Take all offline** above the list takes the listed people along in one go and skips only those whose copy can be used without a network.
3. Watch for the **Update needed** label: the stored copy of this person cannot be opened without a network, for example after an application update or once the 48 hours have passed. Take the person offline again. This also works when 20 people are already taken along; changes not yet transferred are kept. If the application reports a rate limit, the label stays until a later attempt succeeds.
4. An overview of your taken-along people is available any time under **"People"** (`/clients/`) -- this view also works offline (see below).

**During the assignment (offline):**

- **People, tasks, and the timeline stay available at their usual address:** The **person list** (`/clients/`), the **task list** (`/workitems/`), and the **timeline** (`/timeline/`) render offline the same local excerpt as online -- assembled from your taken-along people, in the usual look. The task list and timeline also show **anonymous or person-less entries** (standalone tasks, contacts without a person), clearly marked as such; the timeline is deliberately labeled a "local record" -- it shows only the offline-available activity, not the facility's complete history. If the installed app starts without a connection at `/`, it opens the same local chronology. You no longer need a separate offline start page for this. Like the online list, the offline task list shows each task's ID, offline in full length and without a link.
- Open a taken-along person as usual via their detail page -- the view stays at the **normal address** and is built from the encrypted offline store. The header shows the local data status. Full case records and files are available online.
- **Filter the timeline offline.** Select the date and document type to filter available local records. The tally shows the last confirmed server count and queued or rejected entries for their time window; a tally counted offline shows on its tile as “+1 is being sent”.
- **Find people offline.** The header search matches pseudonyms from people you took offline. Deactivated people do not appear offline, just as online, and the number of hits is shown above the list. You can filter those records by contact stage and age group and change their sort order; the order matches the online list (dictionary order under German rules, also in the person selection of offline forms). A search from the address you opened stays available when you return from a person's record. Search text you enter offline stays in the open tab. If you open a personal view or a field filter, choose **Show local records** to open the person list with the locally available filters.
- **Navigate offline.** The sidebar and mobile navigation show the same entries in the same places as online, **Handover** included, and mark your current section. The head of the sidebar names your facility from the prepared data. **Create new** shows the actions your permissions and prepared data allow. Other destinations open when the server is reachable. The header shows the offline view, server outages, and changes waiting to sync; on a phone it also holds the return link and page heading, as online. Times in the dossier and the person list appear in the same format as online.
- **People deactivated later.** If a person you took offline is later deactivated or anonymized, the app removes them from the device at the next check with a connection, including their unsynced changes; without a connection they disappear after 48 hours at the latest, when the data taken offline expires.
- **Filter and edit tasks offline.** The task list groups locally available tasks under **Open**, **In progress**, and **Done**. You can filter by type, priority, assignee, due date, and status. Open a task by its title to edit it if you have permission. This also works for standalone tasks. **Tasks** returns to the filtered list. If you have permission, you can change the status directly in the list. If someone changes the same task online in the meantime, your local changes appear under **Unsynced changes** for review.
- You can **record new events** (via **"Document contact"**) and **edit existing ones**; entries are stored encrypted locally (AES-GCM-256; the key is derived from your password) and sent automatically once you are back online. **File attachments** cannot be captured offline -- add them once you are back online.
- **Capture anywhere offline:** you no longer need an **open person dossier**. Offline, tap **"Document contact"** or **"Create task"** in the **"+" menu** (or open the forms `/events/new/` / `/workitems/new/` directly) -- a real capture form opens **at the usual address**: pick a document type, optionally assign a person you took offline, and save. The entry is stored encrypted locally and sent automatically at the next connection. If a contact or task form opened online is saved without a connection, it stores the entry locally as well; the status line then says “Saved offline – will sync the next time you're online.” After that the form is complete: the fields and the save buttons are disabled, and **"Another entry"** or **"Another task"** opens an empty form.
- **Contacts without a person** (anonymous contacts) and **standalone tasks** can now be **started offline too** -- choose **"-- no person --"** in the person picker. If the chosen document type requires a contact stage, "no person" is disabled; assign a taken-along person instead (the server re-checks the contact stage on sync).
- **Tasks are checked before local saving:** After trimming surrounding whitespace, the title must not be empty and must contain at most 200 characters. The reminder must not be after the due date. Field errors keep your entries in the form; correct them before saving. Locally saved tasks still await synchronization and validation by the server.
- **Task capture is social workers-only.** As an assistant, opening the task form offline shows a note instead of the fields -- so no entry is created that would be rejected on sync.
- If nothing has been **prepared for offline capture** yet (the facility was never opened online, the local cache is empty, or the installed app is not updated yet), the form shows a short **"open it once online"** hint instead of the fields.
- **`/offline/` is a purely technical fallback**, no longer an entry point: the "No local view available" page appears only when **no** local view matches the requested address (e.g. an unknown URL, or the app has not yet been updated to the current version) -- with links to the person list, tasks, and the timeline, plus "Try again".
- The interface shows a hint that you are working offline and how many entries are still waiting to be synced.
- **People module switched off.** Contacts linked to a person that you already recorded offline still count as changes waiting to sync. The timeline and person record hide them. If the server permanently rejects the transfer, the entry appears under **Non-transferable**.

**Back online:**

- As soon as the device is back online, the queue is **synced automatically**. Events recorded offline land on the server and become visible to the team.

**Resolving conflicts:**

If an event was edited online (by someone else) and offline (by you) at the same time, Anlaufstelle shows a **side-by-side diff** with three choices during sync:

- **Keep my version** -- your offline edit wins.
- **Use server version** -- the online edit wins, your offline version is discarded.
- **Merge manually** -- you decide field by field which content is kept. For a field your version does not contain, “Server” is preselected.

“Keep my version” and “Merge manually” check the revocation list again before sending, within the same exclusive run. If that check or its local storage fails, the form stays usable and shows “Synchronization is waiting for the revocation check”; the selection remains stored in encrypted form. Clicking again performs a fresh check and sends only after valid approval has been successfully stored. If the new list removed the local record, it is not sent and the dialog asks you to reload the conflict overview.

**Managing conflicts and undeliverable entries:**

**`/offline/conflicts/`** shows every entry that needs a decision -- the page opens even without a network connection (#1396). Two sections:

- **"Awaiting decision"** -- open conflicts; click through to the side-by-side diff above.
- **"Non-transferable"** -- entries that could not be sent permanently, each with a reason (e.g. deleted on the server, access revoked, rejected by the server as invalid, no permission). For “Rejected by the server as invalid”, the row lists the affected fields under **Rejected fields** with their technical name and error code, for example when a case chosen offline may no longer be assigned. **Retry** sends an entry created offline as a new entry again, even if it was rejected earlier because a module was switched off. You can **retry** or **discard** these entries -- contacts, tasks and forms can be **exported** first, so nothing is lost.
- **A field you filled in is gone** (#3352) -- If a field you filled in offline is no longer available when the entry is sent, for example because the application administration deactivated it or replaced it with a field of another type, the server does not accept the entry. It stays complete on the device and appears under **Non-transferable** with the field name. **Export** saves the content as a readable text file, **Save without the value** sends the rest of the entry and removes the content of the listed fields from the device, **Discard** deletes the whole entry after a confirmation. If the field is offered again, **Retry** is enough. The same applies if you emptied the stored value of such a field offline, and to **Billable** if the Time budget module has been turned off since (#3386).
- **A field of a contact has another type** (#3386) -- If a field can no longer hold the entry from your draft, for example text in a number field, it stays empty in the edit form. Below it you see “This field can no longer hold your earlier entry. It stays in the draft until you enter something here:” with the entry. If you enter nothing, the server does not accept the contact, and it appears under **Non-transferable** with the field name.
- **A field was missing while you edited** (#3374) -- If a field was not available while you edited the contact offline, its value on the server is kept during the transfer. If you open a refused edit again and the form now offers the field, the line below it reads “The stored value is not known on this device. It is kept if you leave the field empty.” The line appears whether or not a value is stored; what you enter replaces it. To empty such a field, edit the contact online.
- **Facility or role changed** (#3361) -- If the administration changes the facility or the role of your account, you are signed out everywhere. What you recorded offline and had not transferred by then is lost for good. After the next sign-in, **Non-transferable** shows one row for each of these entries: with time, kind and reason, but without content. Record it again if needed and remove the row with **Discard**.
- **Another account on the same device** (#3361) -- If another account signs in after a lock, your entries that were not transferred stay on the device, encrypted. The other account can neither read nor send or discard them; at most its counters include them. After your next sign-in they are back and are transferred. If the other account signs out with **Logout** or changes its password on this device, however, that deletes all offline data on the device, yours included. In v0.99.17 one defect is still open (#3397): without logging out first, unsent entries can be saved under the wrong account or be lost, so on shared devices sync your entries and [log out](#signing-out) before someone else takes over.
- **Written in another facility** (#3361) -- The server saves an entry only in the facility it was written in. If it belongs to another one, it appears under **Non-transferable** with this reason. It may already have arrived there if the transfer was interrupted. You can **export** or **discard** it; **Retry** is not offered.
- **Task of an unknown facility** (#3361) -- A task recorded offline without a person and without a documentation type can only be assigned through the facility stored with it. If that is missing, the task appears once under **Non-transferable** for a decision: **Save in this facility**, **Export** or **Discard**. It is not saved without your decision.

> **Important -- avoid data loss:** **Logout** and **password change** delete the locally stored offline data -- always **sync first** before signing out or changing your password. After a period of inactivity, offline access is **locked** for security reasons; after signing in again, any not-yet-synced entries become available again. Simply **closing the tab**, however, deletes nothing. If you have not-yet-synced entries when changing your password, Anlaufstelle warns you before you submit, showing the number of affected entries. Also sync before your **facility or role** is changed or **another account** uses the device.

> **Sign-in required during the transfer:** If the server asks for a new sign-in, for the second factor or for a password change while syncing, that does **not** count as saved -- the transfer pauses, every not-yet-transferred entry stays unchanged on your device, and the offline view says so, including the number. Sign in again; the transfer then continues without duplicate entries. **Exception, password change:** if the server asks for a password change, the entries cannot be transferred beforehand, and the change deletes the offline data stored on this device (see above) — save their content before you confirm the new password. In that case the in-app notice says so explicitly.

> **No file attachments offline:** Events with file attachments **cannot** be saved offline. For security reasons, no unencrypted file blobs are stored in the browser. In that case, record the event without the file first and attach the file once you are back online.

---

## 9. Roles and Permissions

Anlaufstelle distinguishes five roles. Your role is assigned by the application support (Anwendungsbetreuung) of your facility.

> **Audience of this section:** the **practical** view -- what you are allowed to do with your role in day-to-day work. The professional rationale behind the model is in the [domain concept (Role)](../fachkonzept-anlaufstelle.md#role--die-rolle) (German only), the technical details (DB values, RLS scoping) in [FAQ § C](../faq.md#die-fünf-rollen) ([English offline excerpt](faq.md)) (German only), and creating and managing roles in [Admin Guide § 2.4](admin-guide.md#role-descriptions).

### Role Overview

| Role | Display Name | Brief Description |
|---|---|---|
| `assistant` | Assistant | Limited data entry; view people at either contact stage, additional fields only at effective sensitivity "Normal"; no elevated standard person notes |
| `staff` | Social worker | Default role for employees doing documentation |
| `lead` | Manager | All social worker functions plus reports and management tasks |
| `facility_admin` | Application support | Full access to all areas and settings **of your facility** (audit log, GDPR package, user management) |
| `super_admin` | System administration | Hosting/carrier role: cross-facility, bootstrap tools, separate `/system/` area. **Not visible in the regular staff UI** -- end users do not interact with it. |

> **Note:** The System administration (`super_admin`) is a hosting/carrier role. It sets up the installation and creates the first facility and the first Application support -- both in the Django admin interface (`/admin-mgmt/`); the `/system/` area only displays the organization and its facilities. You will not encounter it in day-to-day operations -- neither area is accessible to facility-bound users.

### Who Can Do What?

Table covers the four facility-bound roles only -- `super_admin` is excluded here because it does not work in the staff UI:

| Function | Assistant | Social worker | Manager | Application support |
|---|---|---|---|---|
| View Timeline / home page | Yes | Yes | Yes | Yes |
| Filter and expand Events list (including others’ entries) | Yes (Normal) | Yes (up to Elevated) | Yes (including High) | Yes (including High) |
| Case filter and case display in Events list | No | Yes | Yes | Yes |
| Document anonymous contacts | Yes | Yes | Yes | Yes |
| Document contacts for people at the "Pseudonym only" level | Yes | Yes | Yes | Yes |
| View and search for people | Yes (both contact stages) | Yes | Yes | Yes |
| Create and edit people | No | Yes | Yes | Yes |
| View additional fields on people | Effective "Normal" only | Up to effective "Elevated" | All levels | All levels |
| View elevated standard person notes | No | Yes | Yes | Yes |
| Edit own events | Yes | Yes | Yes | Yes |
| Edit other users' events | No | Yes | Yes | Yes |
| Create and edit work items | No | Yes | Yes | Yes |
| Use search | Yes | Yes | Yes | Yes |
| Statistics and export | No | No | Yes | Yes |
| Export person data (Art. 15 / 20 GDPR) | No | No | Yes | Yes |
| Download GDPR documentation package | No | No | No | Yes |
| Submit deletion requests | No | Yes | Yes | Yes |
| Approve deletion requests | Only with Deletion confirmation | Only with Deletion confirmation | Only with Deletion confirmation | Only with Deletion confirmation |
| Change pseudonyms / upgrade contact stage | No | Yes | Yes | Yes |
| Downgrade from “With additional details” | No | No | Yes | Yes |
| View audit log (own facility) | No | No | No | Yes |
| Case management (cases, episodes, goals) | No | Yes | Yes | Yes |
| Close / reopen cases | No | No | Yes | Yes |
| Manage users and settings | No | No | No | Yes |

Effective sensitivity is the higher level of document type and field. Field encryption is independent of visibility.

> **Note:** Access is always restricted to your own facility. Employees of one facility cannot see data from other facilities within the same organization -- this applies to the Application support (`facility_admin`) as well.

### Audit Log (Application support Only)

The audit log (`/audit/`) automatically records security-relevant actions: sign-ins, opening the detail page or the data subject rights page of people with additional details (`VIEW_QUALIFIED`, once per page request), exports, deletions, and contact stage changes. It cannot be modified and serves traceability purposes in accordance with the GDPR. Access is granted to the Application support (`facility_admin`) for their own facility.

---

## 10. Case Management

Not every contact with a person stands on its own. When collaboration with a person extends over a longer period -- e.g., a counseling process, crisis support, or housing referral -- you can bundle this work into a **case**.

A case groups related contacts. Case management stays enabled unless application support turns off the **Cases** module. **Episodes** and **Outcome goals** appear in the case record when the corresponding module is enabled.

> **Access:** Case management is available to **social workers**, **managers**, and **application support**. Assistants do not have access.

**Time budget.** The time budget is only available if application support has turned on the **Time budget** module (below **Cases**) under **Management → Settings → Modules**; it is off by default. You then set a planned budget in hours and minutes when creating or editing a case, from one minute up to 10,000 hours. The case record shows planned, used and remaining time in hours and minutes, for example “1 h 15 min”; an exceeded budget shows the remaining time with a minus sign. It also shows how many contacts have no duration. Used and remaining time are based on the contacts your role may see; social workers and managers can therefore see different figures. A contact whose duration field your role may not see counts as a contact without duration. A closed case is read-only, including its budget; reopen the case to change the budget.

Budgets are editable in open cases without a legal hold.

The list shows planned, used and remaining time in hours and minutes,
like the case record, along with the budget status. Filter for planned, nearly used or exceeded budgets. Sort by
utilization in either direction.

[Time budget in the case record](../screenshots/zeitbudget-fallakte-en.webp) · [Budget statuses in the case list](../screenshots/zeitbudget-fallliste-en.webp).

### Case List

1. Navigate to **Cases** (`/cases/`).
2. You see a table of all cases in your facility, sorted by creation date (newest first). The total appears beside the heading, for example “12 cases”.
3. **Search:** Enter a title in the header search field -- the list filters automatically as you type. The case list no longer has a search field of its own.
4. **Status filter:** Select "Open", "Closed", or "All statuses" in the toolbar above the list to narrow the display.

In the **filter panel**, choose a visible active **case type**, then its field conditions. If only one case type is offered, the type selector is omitted. The same field kinds, AND/OR rules, ranges and empty values apply as in the [Events list](#events-list). A case without that type never satisfies a field condition, including **No** or **Not filled in**. Search and status apply as additional conditions; changing the type clears its field conditions.

In the **Contact entry** block, choose a type, its field conditions or a period. The type and period work independently. **Without a visible matching contact** finds cases with no live contact you can see that meets every condition. Conditions on the case itself also apply. Active conditions appear as removable chips above the list.

**Audit:** Valid case field conditions or a used contact block generate one audit entry per normalized filter state in your session, containing list, type, field slugs and result count, without filter values or record IDs. Type selection alone, discarded parameters, page changes and repeating the same state generate no new entry. The search term is not part of the filter state; typing in the search field does not generate an entry per keystroke. Contact field filters alone do not produce this entry. Delivered dynamic person/case columns have a separate aggregate audit. Conditions remain in the shareable address; personal storage requires explicitly choosing [Save filter](#2b-personal-list-views).

### Creating a Case

1. Click **Create case** on the case list (or navigate to `/cases/new/`).
2. Fill in the form:
   - **Title** (required): A short label for the case (e.g., "Housing search", "Addiction counseling").
   - **Person:** Start typing the pseudonym -- a suggestion list appears. Select the matching person. A case requires an assigned person.
   - **Document type and standard field:** Enter details in the configured additional field; the shipped type encrypts this field.
   - **Case owner:** Select the responsible person from the dropdown (optional). Only active social workers, managers, and administrators from your facility are available. If the selected account loses this eligibility before you save, the field reports an error; your other entries are kept.
3. Click **Create case**.

You will be redirected to the detail page of the new case.

> **Tip:** If you start from the person detail page via **Create case**, the person is already pre-filled.

### Case Detail Page

The [case file](../screenshots/fallakte-en.webp) at `/cases/<id>/` uses one column. The sections appear in the same order on a phone and on a computer.

- The header shows the title, status and a link to the person. For an open case without a legal hold, use **Document contact** or **Edit**. Depending on your permissions and the case status, **More actions** (⋮) lets you close, reopen or delete the case.
- **Master data** shows who is responsible, who created the case and when, and the closing date for closed cases. The additional fields you can view for this document type appear below.
- **Time budget** appears if the module is active and the case has a planned budget. The card shows **Planned**, **Used**, **Of which billable** and **Remaining**. It shows **Budget available** below 80% usage, **Nearly used** from 80% through 100% and **Exceeded** above 100%. If your role has no visible duration field, you see the planned time and a notice.
- **Contacts**, **Episodes** and **Outcome goals**. Use the arrow next to a heading to expand or collapse that section. Its summary stays visible. Episodes and goals appear when their modules are enabled. **All files for this case** opens the filtered file list.

Contact counts and recorded times reflect the contacts you may view. A pending deletion request adds **Deletion requested** and a notice to the header. When available, the menu shows **Deletion request pending**.

### Conflict when editing an episode

If an episode has changed since its edit form was opened, saving is refused. A missing or invalid form baseline also prevents saving. Your submitted text and dates remain available; the current episode state appears above them. Compare both states and adjust your inputs before deliberately pressing **Save** again. In particular, if an end date has since been set: leaving the end date empty reopens the episode on that resubmission. Another intervening change is refused again (#2586).

### Editing a Case

1. Open the case detail page.
2. Click **Edit**.
3. Change the title, case owner, document type or its additional fields. The assigned person stays fixed. A stored case owner remains stored even after the account is deactivated or moved to another facility, until you change the selection; after a move the field shows “Unavailable” instead of the name.
4. Click **Save**.

You can edit an open case if there is no legal hold. If the case has been closed in the meantime, the form does not open; on saving, the notice “The case is closed. Changes are only possible after reopening it.” appears and your input stays in the form.

### Closing and Reopening a Case

Managers and application support can close and reopen cases when there is no legal hold.

1. Open **More actions** (⋮) in the case file.
2. Select **Close**. The case receives the current closing date. To resume work later, select **Reopen** from the same menu.

**A closed case is read-only**, even without a legal hold. Reopen it before changing case data, the case owner, the budget, episodes, goals, milestones or contact assignments. The case file shows goal and milestone status as text. The **Change responsible caseworker** bulk action in the case list also identifies closed cases as read-only.

Contacts belong to the person. Where your permissions and any holds allow, you can still edit the contacts, select **Create task**, delete the case or request deletion. Tasks require the tasks module.

A legal hold keeps the case file read-only even when the case is open. The **More actions** menu is hidden. If you have permission to manage the hold, select **Manage** in the notice. With no active hold, authorized users can select **Manage legal hold** from the menu.

### Deleting a Case

A case created by mistake can be deleted. "Closing" is **not** the right tool for that: it is a statement about the course of support, and a case that never existed has no course.

1. Open the case detail page.
2. In the **More actions** menu (⋮), click **Delete**.
3. The next page tells you which of the two paths applies:
   - **Straight to the trash** — for people at contact stage "Pseudonym only".
   - **Deletion request with confirmation** — for a person at stage "With additional details". Enter a reason; the page also names who can confirm the request. Confirmation happens under **Privacy → Deletion requests**, just like for people and contacts. While the request is pending, the case stays fully usable and is flagged as "deletion requested".
4. Confirm.

What happens:

- The case disappears from the case list, statistics and the activity feed, and moves to the **trash**. Episodes, outcome goals and file attachments go with it — and all come back if the case is restored.
- **Assigned contacts stay with the person.** They are not deleted along with the case and do not block its deletion; they only lose their case assignment once the case is purged for good.
- Once the trash period expires (30 days by default, the same one that applies to deleted people), the case is **anonymized** automatically: title, type-bound additional fields including the standard description, episodes, outcome goals and files are then irreversibly gone. Restoring is no longer possible after that.
- Until then, a case in the trash appears in an Art. 15 GDPR access record in its **own section** "Cases in the trash" — stating since when it has been deleted and whether it has already been anonymized for good.

> Only the **application support** can **restore** a case — via **Trash** in the header of the case list. That page also offers **Anonymize permanently now** if waiting for the deadline is not an option.

> **Offline:** a deleted case also disappears from the data cached on your device at the next sync. Cases cannot be created, edited or deleted offline anyway.

### Assigning and Removing Contacts

**Contacts** lists the newest entries first. Select the date, type or duration to open a contact. If you can see the duration field, the row shows the minutes or **no duration**. This works even when the time budget is off. Existing assignments appear next to the contact.

You can change assignments in an open case without a legal hold if you can see the case type and the contact.

1. If the contact has no case yet, select it under **Add an unassigned contact for this person**. Choose **Assign** to add it to the case file.
2. Select **Assign** in the contact row. For an existing assignment, open **Actions for this contact** (⋮) and select **Change assignment**.
3. Choose an **Episode** and, if needed, an **Outcome goal**. If the contact has no episode yet, the case file suggests one that matches the contact date when available. Check the selection. You can also choose **No episode** or **No outcome goal**.
4. If the goal has milestones, select a **Milestone** or **Without a milestone**. Changing the goal resets the milestone selection.
5. Select **Save** to apply the choices together. **Cancel** discards your entries.

Only the controls for enabled modules appear. With both episodes and outcome goals disabled, the row has no **Assign** action.

**Remove an individual link.** Select **Unlink from the episode** or **Unlink from the outcome goal** in the contact menu. Removing the goal link also removes the milestone link. The other link and the case assignment remain in place.

**Remove from case** immediately removes the case, episode, goal and milestone links without asking for confirmation. The contact stays with the person and is available for reassignment.

### Episodes

Episodes divide a case into phases. You can make changes in an open case without a legal hold. A collapsed card shows the title, dates and status. Select the title to see the linked contacts and actions. With the time budget enabled, the card shows the minutes recorded for linked contacts.

- **New Episode** opens the form. Enter a title and start date. You can add an end date and complete the document type's additional fields. The supplied type encrypts its standard field. Select **Create Episode**.
- **Edit** opens the episode details. The end date may be the same as the start date or later. If it is earlier, the form keeps your entries for correction.
- **Complete** sets the end date to today. If the start date is in the future, use **Edit** to correct it or enter a suitable end date. An episode is **active** without an end date and **closed** with one.

If the case has eligible contacts, the expanded card shows **+ Link contact**. Use it to select a contact. Confirm with **Assign**. **Unlink** removes the episode link. To select a goal or milestone at the same time, use the [contact row](#assigning-and-removing-contacts).

### Outcome Goals and Milestones

An outcome goal describes what you want to achieve in a case. Milestones record individual steps. You can change these entries in an open case without a legal hold. Each title can contain up to **200 characters**.

1. Select **New Outcome Goal**. Enter the title and select **Add**.
2. If the goal card is collapsed, select its title to expand it. Use **Edit** to change the title and description. Confirm with **Save**.
3. Select **+ Milestone**, enter a title and select **Add**.
4. Select the milestone title to expand it. Choose **Edit** or **Delete**. At the prompt **Really delete this milestone?** in the row, select **Delete** to confirm or **Cancel**.

The check button next to a title marks the goal as achieved or the milestone as complete. Press it again to reverse the change. Select the title to expand or collapse the card without changing its status.

**Link a contact to the goal.** If more contacts are available, the goal card shows **+ Link contact**. Open the list and choose a contact and, if needed, a milestone. Confirm with **Assign**. To change the link, use the menu in the [contact row](#assigning-and-removing-contacts).

**Time budgets for goals and milestones.** With time budgets enabled, enter hours and minutes when creating or editing an entry. Planned time can range from one minute to 10,000 hours. The cards show planned, used and remaining time. Time used for a goal includes contacts linked to that goal or its milestones. Time used for the case also includes contacts without a goal. A notice appears if the individual budgets add up to more than the overall plan.

> **Example:** Outcome goal "Stable housing situation" with milestones:
> - Initial housing assistance consultation completed
> - Application submitted
> - Housing found

### Permissions in Case Management

| Function | Assistant | Social worker | Manager | Application support |
|---|---|---|---|---|
| View case list | No | Yes | Yes | Yes |
| Create and edit cases | No | Yes | Yes | Yes |
| Close / reopen cases | No | No | Yes | Yes |
| Delete a case / request its deletion | No | Yes | Yes | Yes |
| Case trash: restore, anonymize permanently | No | No | No | Yes |
| Assign / remove contacts | No | Yes | Yes | Yes |
| Manage episodes | No | Yes | Yes | Yes |
| Outcome goals and milestones | No | Yes | Yes | Yes |

---

> **More questions?** The [FAQ](../faq.md) (German; [English offline excerpt](faq.md)) answers common questions about data protection, 2FA, offline mode, retention periods, and more.

---

## Retention and holds

Manager and application support open **Legal Hold verwalten** in a person, case or
event record, enter a reason and optional expiry, and create the hold. They
can lift it there; both actions are audited. Person/case holds protect related
events and audit rows of protected targets. System administration can lift
holds at `/system/legal-holds/`.

**Manage legal hold** only appears while the facility allows new holds for that kind of record (**Management > Settings > Legal holds**). When that is turned off, a record shows the entry only while it carries an active hold itself: you can view and lift that hold there, but you cannot set a new one. The same applies under **Privacy > Data subject rights** and to **Set hold** on deletion proposals.

While a legal hold is active, the person, case, event or task page shows **Legal hold · Read-only** below its heading. The entries in the lists of persons, cases, contacts, tasks, files and activities, in both trash bins and under **Privacy → Data subject rights** carry the same status, also when the hold comes from a linked record. The same status marks the contacts, cases and tasks in the person record, protected files with their prior versions in the record, the entries on the start page, in the timeline (house bans included) and in the search, the lists of deletion and rectification requests, held persons when merging and the articles under **Article legal holds**. Neither the reason for the hold nor the record a hold comes from is shown there. Reading and **Manage legal hold** remain available. Editing, deleting and changes to related episodes, goals, tasks, links and files are blocked; the corresponding buttons are missing, and so is **delete permanently** on protected files. A file is also protected when one of its prior versions belongs to another, held person after an undone merge; the record, the file overview and the confirmation page then show only the status, without naming the other person. An open timeline picks up a hold being set or lifted with its next refresh. In the trash bins, held entries offer neither **Restore** nor **Anonymize permanently now**; **Undo merge** is missing while either of the two persons is held. In the task inbox, tasks of a held person have no status buttons. Held cases and tasks cannot be selected for bulk actions; the preview of a bulk action leaves out held entries with “An active legal hold protects this record.” wherever the action would be refused. Deletion and rectification requests can still be made; they are approved only after the hold has been lifted. Until then, the review pages for deletion, merge, downgrade, rectification and article deletion requests carry the same status and offer only **Reject**. A merge can neither be carried out nor requested while either of the two persons is held. If you open a blocked form from a saved address, you return to the record, which shows “An active legal hold protects this record.” You can still record new contacts for a person under hold, and **Document contact** stays in the person record. A case under hold accepts no new contacts. During a hold, new entries count as case activity as usual. Changes recorded offline for records that have since been put on hold are rejected during synchronization; they remain under **Unsynced changes** for review.

Offline views show the last known hold status. You can still add a new contact without linking it to a case. A direct hold on the person also prevents you from creating a new task for that person. Once the last applicable hold ends, refresh the dossier online to see the available actions again.

The nightly run proposes expired events with additional details; two different eligible people
with **deletion confirmation** permission must approve. Deferral protects until
its date. Rejection deletes nothing; a new proposal can appear after the retry
interval (default 365 days). Automatic approval remains opt-in. Without a case
the stage period starts at the event date; in an open case at last substantive
activity (fallback creation); in a closed case at closure. A type **maximum
period (shortens only)** cannot replace approval.

The run creates the proposal. Manual approval requires two different active people from the same facility, each with the Manager or Application support role and deletion confirmation permission. The first approval leaves the proposal pending (PENDING, “1 of 2 approvals”); only the second, different person gives final approval (APPROVED). With only one eligible account, it remains at “1 of 2”; the first approval alone never permits deletion. Deferral, legal hold (including from person, case or event records) and rejection discard the first approval with an audit record; a new manual approval workflow requires both approvals again. The facility designates at least two eligible accounts. The “Approvers for the retention run” compliance card checks role and count (0 = critical, 1 = warning, at least 2 = OK). The “Approvers for deletion requests” card still counts active deletion-request approvers regardless of role. Exception: the facility may explicitly enable auto-approval after repeated deferrals (opt-in, off by default); after the configured maximum number of deferrals and expiry of the follow-up date, the run approves without a second person. Holds and Art. 18 restrictions protect this path as well.

Downgrading additional details to pseudonym only with existing events also
requires a request and another person with that permission. Without events, the `retention_identified_days` inactivity period applies only to pseudonym-only people without open cases. The anchor is the latest person change (`updated_at`), substantive case activity (`last_activity_at`), task change or attachment change on the person or case (creation, replacement or removal). People with additional details without events are excluded from automatic anonymization; the proposal path currently supports only events, and automatic retention enforcement for these people is missing. Pseudonym-only people without events but with an open case are excluded from the inactivity path. The facility regularly reviews people with additional details without events and submits a deletion request where necessary; it records the review interval in the deletion concept. See [`anonymization.py`](../../src/core/retention/anonymization.py).
Holds and Art. 18 defer retention deletion, anonymization and history redaction.
The trash shows pending history versions after anonymization;
regular redaction happens in the nightly run. Completed deletion, merge and
downgrade requests remain for a configurable 1095 days. Monthly counts remain
without expiry even after manual event deletion.

*Anlaufstelle -- Documentation system for low-threshold social services*

## Free-text review

Open **Privacy → Free-text review** at `/free-text-review/`. The list contains only currently readable, nonempty, unencrypted event free text in the signed-in facility. Leads and application support can review it within existing read permissions; assistants and staff have no access. Type and field protection also apply; encrypted values and fields not configured as text/textarea are excluded. Events belonging to deleted or inactive people are hidden; personless events may remain visible. System administrators receive no access.

The only model is **Event free text**. Optionally filter by **Changed through**, **Created or reviewed by**, and a **Pattern hint**. The facility comes from the signed-in session. **Review text** opens an individual text, where you can mark it through the selected day, inclusive, or revoke the mark. Changed content or an expired date requires another review. Marking and revocation are audited without text content and do not change the original text. **Open source text** links to the event detail page.

The former fixed person notes and case, episode and task descriptions are no longer review targets. The dynamic standard fields for these records are encrypted in the shipped configuration and excluded from the list; dynamic fields configured without encryption for these records are also excluded. Titles and pseudonyms remain plaintext navigation anchors outside the review list.

Phone, email, date and address patterns are detected heuristically and locally on the server. Hints can be false and miss sensitive information; they do not guarantee GDPR compliance. The first suggestion only opens contact creation without prefilled content. Choose an actually encrypted field if you manually create a new record. Other suggestions recommend checking sensitivity with the responsible administrator or manually neutralising the source text. Suggestions never automatically copy, decrypt or change content or sensitivity. Review is available online only.

<!-- translation-source: docs/user-guide.md -->
<!-- translation-version: v0.99.16 -->
<!-- source-hash: 5d22fa3b0ce041ffceedfa20667a3f8c6632578f -->
<!-- translation-date: 2026-12-27 -->
