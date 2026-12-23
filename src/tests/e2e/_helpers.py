"""Wiederverwendbare Helfer für E2E-Tests."""

import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from django.utils import timezone

SEED_PASSWORD = "anlaufstelle2026"
"""Passwort aller geseedeten E2E-Benutzer (Refs #1839).

Stand vorher: 49× als Literal in 29 Dateien unter ``src/tests/e2e/``.
NICHT verwenden, wo ein Test das Passwort selbst ÄNDERT und danach mit dem
neuen Wert weiterarbeitet — ``test_password_change_unsynced_guard.py`` und
``test_onboarding_journey.py`` tragen dafür bewusst eigene Konstanten.
"""


def python_bin() -> str:
    """Pfad zum Python-Interpreter fuer ``subprocess``-Aufrufe aus E2E-Tests.

    Refs #1829: ``.venv/bin/python`` falls vorhanden, sonst ``sys.executable``
    — stand als ``_python()`` byte-identisch in 10 E2E-Testdateien. Diese
    Fassung wird ueberall unter dem lokalen Namen ``_python`` importiert
    (``from ._helpers import python_bin as _python``), damit die Aufrufstellen
    unveraendert bleiben.
    """
    return ".venv/bin/python" if os.path.exists(".venv/bin/python") else sys.executable


SHELL_TIMEOUT_SECONDS = 90
"""Limit for one ``manage.py shell -c`` call (Refs #2723).

Measured start-up of ``manage.py shell`` is about 1.3 s on an idle host; the
limit is roughly 70 times that, so a host under heavy load still passes, and
it stays below the 120 s per-test limit of the browser runs so that a hung
child is reported with its own stderr before the test limit dumps a bare stack.
"""

SETUP_TIMEOUT_SECONDS = 300
"""Limit for the session-fixture children (``migrate``, ``seed``, ``collectstatic``, database creation).

These run inside the first test's setup, which the 120 s per-test limit of the
browser runs already bounds. The limit here is a backstop for runs that do
not apply that limit (2.5 times that value), not a tuning knob.
"""

PROBE_TIMEOUT_SECONDS = 30
"""Limit for quick probes such as ``lsof``."""


class ChildProcessTimeout(RuntimeError):
    """A child process of the test harness did not finish within its limit."""


def _as_text(value) -> str:
    if value is None:
        return ""
    return value.decode(errors="replace") if isinstance(value, bytes) else value


def run_child(cmd, *, timeout, label=None, check=True, env=None, **kwargs):
    """``subprocess.run`` with a mandatory time limit; output is captured as text.

    A child that does not end within ``timeout`` seconds is killed and
    :class:`ChildProcessTimeout` is raised with whatever the child had written to
    stdout and stderr up to then, so the failure names the cause instead of the
    run hanging inside ``communicate`` (Refs #2723). A failing child still raises
    :class:`subprocess.CalledProcessError` when ``check`` is true.
    """
    label = label or " ".join(str(part) for part in cmd[:3])
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=env,
            check=check,
            timeout=timeout,
            **kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise ChildProcessTimeout(
            f"FAIL: {label} did not finish within {timeout} s and was killed\n"
            f"--- STDOUT ---\n{_as_text(exc.stdout)}\n"
            f"--- STDERR ---\n{_as_text(exc.stderr)}\n"
        ) from exc


BULK_TIMEOUT_SECONDS = 900
"""Limit for the opt-in authorization audit, which seeds a medium-sized data set and runs
without the per-test limit of the browser runs; it is a backstop against a hung child."""

STOP_TIMEOUT_SECONDS = 10
"""Grace period of a long-running child after SIGTERM, before it is killed."""


def stop_child(process, timeout=STOP_TIMEOUT_SECONDS):
    """End a long-running child (a test server): SIGTERM, wait with a limit, then SIGKILL.

    The teardown of a fixture must not wait without a limit for a server that ignores
    SIGTERM (Refs #2723). An already ended child is only reaped.
    """
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
    process.wait(timeout=timeout)


def stop_children(processes, timeout=STOP_TIMEOUT_SECONDS):
    """End several long-running children; one that cannot be stopped does not spare the others.

    Every child gets its turn, whatever happens to the ones before. Afterwards the first failure is raised
    and every further failure is attached to it as a note, so a hung child is still reported and nothing
    is lost (Refs #2723).
    """
    errors = []
    for process in processes:
        try:
            stop_child(process, timeout=timeout)
        except Exception as error:
            errors.append(error)
    if errors:
        first, *others = errors
        for other in others:
            first.add_note(f"further failure while stopping the children: {type(other).__name__}: {other}")
        raise first


def django_shell(e2e_env, script, timeout=SHELL_TIMEOUT_SECONDS):
    """``manage.py shell -c`` gegen die E2E-Datenbank; liefert die Ausgabezeilen.

    Für Vorbedingungen, die sich nicht durchklicken lassen (eine Person mit
    einem bestimmten Pseudonym, ein Ereignis genau ohne Fallbezug). ``e2e_env``
    ist die Session-Fixture aus ``conftest.py`` — sie trägt
    ``DJANGO_SETTINGS_MODULE=anlaufstelle.settings.e2e``, ohne das das Skript
    die falsche Datenbank träfe. Läuft das Kind länger als ``timeout`` Sekunden,
    schlägt der Aufruf mit :class:`ChildProcessTimeout` und der stderr des Kinds
    fehl, statt den Lauf zu blockieren (Refs #2723).
    """
    out = run_child(
        [python_bin(), "src/manage.py", "shell", "--no-imports", "-c", script],
        timeout=timeout,
        label="manage.py shell",
        env=e2e_env,
    )
    return [ln for ln in out.stdout.strip().splitlines() if ln.strip()]


def _remove_doctypes_with_templates(e2e_env, doctype_names, template_names):
    """Remove throwaway document types, their contacts and their field templates.

    Deleting through the pages is not enough: a contact in the trash keeps its
    type (PROTECT), the form of a person or case does not give up a type while
    others are active (Refs #2666), and type and record keep the templates. A
    template left behind turned up in the searches of other files (Refs #3374,
    #3345). Persons, cases, episodes and tasks stay and only lose the type with
    its values.

    Whatever cannot be removed fails the test. Only names with the throwaway
    prefix are accepted, so no other test loses its data.
    """
    names = [*doctype_names, *template_names]
    assert all(name.startswith("E2E-") for name in names), f"not a throwaway name: {names}"
    _remove_doctypes(e2e_env, {"name__in": list(doctype_names)}, template_names)


def _remove_doctype(e2e_env, pk):
    """Remove one throwaway document type by its primary key, with its contacts.

    For tests that rename the type or only know it from the address of its
    page. A type the test has already deleted is fine; whatever cannot be
    removed fails the test (Refs #3345).
    """
    _remove_doctypes(e2e_env, {"pk": str(pk)}, [])


def _remove_doctypes(e2e_env, lookup, template_names):
    django_shell(
        e2e_env,
        f"""
from django.db import connection
from core.models import Case, Client, DocumentType, Episode, Event, EventHistory, FieldTemplate, WorkItem
types = DocumentType.objects.filter(**{lookup!r})
names = list(types.values_list('name', flat=True))
assert all(name.startswith('E2E-') for name in names), f'not a throwaway type: {{names}}'
with connection.cursor() as cursor:
    cursor.execute('ALTER TABLE core_eventhistory DISABLE TRIGGER eventhistory_no_delete')
    try:
        EventHistory.objects.filter(event__document_type__in=types).delete()
        Event.objects.filter(document_type__in=types).delete()
    finally:
        cursor.execute('ALTER TABLE core_eventhistory ENABLE ALWAYS TRIGGER eventhistory_no_delete')
for model in (Client, Case, Episode, WorkItem):
    model.objects.filter(document_type__in=types).update(document_type=None, data_json={{}})
types.delete()
FieldTemplate.objects.filter(name__in={list(template_names)!r}).delete()
""",
    )


SHIFT_BOUNDARY_LEAD = timedelta(seconds=90)
"""Time a test needs between its first and last look at the running shift."""

SHIFT_BOUNDARY_TEST_TIMEOUT = 300
"""Per-test timeout in seconds for tests that may wait for a shift boundary.

The suite runs with ``--timeout=120``, less than the longest wait plus a test.
"""


def wait_clear_of_shift_boundary(e2e_env, facility_name="Hauptstelle"):
    """Sleep past a shift change that the following test steps could straddle.

    Shift windows are half-open ``[start, end)``: at the boundary instant the
    incoming shift is already running. A boundary shortly ahead would move the
    running shift in the middle of a test, for example between two page loads.
    Waits at most ``SHIFT_BOUNDARY_LEAD``, and only shortly before a start or
    end of one of the facility's active time filters.
    """
    boundaries = django_shell(
        e2e_env,
        "from core.models import TimeFilter;"
        f" shifts = TimeFilter.objects.filter(facility__name={facility_name!r}, is_active=True);"
        " [print(t.isoformat()) for s in shifts for t in (s.start_time, s.end_time)]",
    )
    # An empty answer would turn the helper into a silent no-op.
    assert boundaries, f"no active time filters for facility {facility_name!r}"
    now = timezone.localtime()
    now_utc = now.astimezone(UTC)
    waits = [0.0]
    for boundary in boundaries:
        wall_clock = datetime.strptime(boundary, "%H:%M:%S").time()
        for offset in (-1, 0, 1):
            local = datetime.combine(now.date() + timedelta(days=offset), wall_clock, now.tzinfo)
            # Subtract in UTC: same-zone arithmetic ignores offset changes. A repeated time has two instants.
            for fold in (0, 1):
                instant = local.replace(fold=fold).astimezone(UTC)
                if instant - SHIFT_BOUNDARY_LEAD <= now_utc < instant:
                    waits.append((instant - now_utc).total_seconds())
    time.sleep(max(waits))


_CREATE_STEADY_SHIFT = """
from datetime import timedelta
from django.utils import timezone
from core.models import Facility, TimeFilter
start = timezone.localtime().replace(second=0, microsecond=0) - timedelta(hours=12)
shift = TimeFilter.objects.create(
    facility=Facility.objects.get(name={facility_name!r}),
    label="E2E steady shift",
    start_time=start.time(),
    end_time=(start - timedelta(minutes=1)).time(),
    sort_order=-1,
)
print("SHIFT|" + str(shift.pk))
"""
_DELETE_STEADY_SHIFT = "from core.models import TimeFilter; TimeFilter.objects.filter(pk={pk!r}).delete()"


@contextmanager
def running_steady_shift(e2e_env, facility_name="Hauptstelle"):
    """Let one shift of the facility run during the whole block; see the fixture ``steady_shift``."""
    lines = django_shell(e2e_env, _CREATE_STEADY_SHIFT.format(facility_name=facility_name))
    pk = next(line.removeprefix("SHIFT|") for line in lines if line.startswith("SHIFT|"))
    try:
        yield pk
    finally:
        django_shell(e2e_env, _DELETE_STEADY_SHIFT.format(pk=pk))


def next_totp_code(e2e_env, username: str, secret: str) -> str:
    """Use the confirmed device's next unused window, including its stored drift."""
    script = (
        "import base64; "
        "from core.models import EncryptedTOTPDevice; "
        "from django_otp.oath import TOTP, hotp; "
        f"d = EncryptedTOTPDevice.objects.get(user__username={username!r}, confirmed=True); "
        f"assert d.bin_key == base64.b32decode({(secret + '=' * (-len(secret) % 8))!r}); "
        "current = TOTP(d.bin_key, d.step, d.t0, d.digits, d.drift).t(); "
        "counter = max(d.last_t + 1, current); "
        "print('TOKEN|' + str(hotp(d.bin_key, counter, digits=d.digits)).zfill(d.digits))"
    )
    return next(line.removeprefix("TOKEN|") for line in django_shell(e2e_env, script) if line.startswith("TOKEN|"))


def tally_tile(scope, name):
    """The tally tile of the document type called ``name``.

    The tile shows its counter first and the type name below it, so the tile text does not
    start with the name; match the name element of the tile exactly instead.
    """
    page = getattr(scope, "page", scope)
    name_element = page.locator('[data-testid^="tally-name-"]', has_text=re.compile(rf"^\s*{re.escape(name)}\s*$"))
    return scope.locator('[data-testid^="tally-row-"]').filter(has=name_element)


def wait_until(page, predicate, timeout_ms=15000, interval_ms=250):
    """Python-seitig auf eine Bedingung pollen; ``True`` wenn sie eintrat.

    **Warum es diesen Helfer gibt (Harness-Falle):** ``page.wait_for_function``
    mit einer **async** Callback ist ein garantierter False-Positive.
    ``wait_for_function`` prüft den Rückgabewert auf Truthiness und ``await``et
    ihn NICHT — eine ``async``-Funktion liefert aber immer ein ``Promise``, und
    ein Promise-Objekt ist immer truthy. Der Aufruf kehrt also sofort zurück
    (gemessen: 0,006 s), egal ob die Bedingung gilt. Jede Zusicherung, die auf
    so einer Barriere aufsetzt, ist in Wahrheit ein Rennen gegen die Uhr.

    Genau daran ist ``test_reedit_of_unsynced_new_event_keeps_new_status_and_
    replays_via_create`` gescheitert, als der Sync-Orchestrator um einen
    Vorab-Schritt (Widerrufsliste, Refs #1760) wuchs: der zusätzliche
    Netz-Roundtrip schob den Replay-POST hinter das bis dahin zufällig
    gewonnene Rennen.

    Alles, was im Browser ein ``await`` braucht (IndexedDB-Zählungen,
    ``offlineStore``-Lookups), gehört deshalb hierher — ``page.evaluate``
    ``await``et Promises korrekt, also ist die Prüfung im Predicate sicher::

        assert wait_until(
            page,
            lambda: page.evaluate("async (pk) => window.offlineStore.getOfflineEvent(pk)", pk) is None,
        ), "Replay hat die lokale Row nicht aufgelöst"

    Rein synchrone Bedingungen (``() => window.foo``) dürfen weiterhin direkt
    mit ``page.wait_for_function`` geprüft werden — die Falle betrifft
    ausschließlich ``async``-Callbacks.

    ACHTUNG: Der Rückgabewert MUSS ausgewertet werden (``assert`` oder
    ``if not ...``). Ein Aufruf als blosse Anweisung wäre wieder genau die
    wirkungslose Barriere, die dieser Helfer ersetzt.
    """
    waited = 0
    while True:
        if predicate():
            return True
        if waited >= timeout_ms:
            return False
        page.wait_for_timeout(interval_ms)
        waited += interval_ms


def wait_until_htmx_bound(page, locator, timeout_ms=10000, interval_ms=50):
    """Warten, bis htmx ein frisch eingeswapptes Element wirklich verdrahtet hat.

    **Warum es diesen Helfer gibt (Refs #1855):** htmx meldet ``htmx:afterSwap``,
    sobald der neue Knoten im DOM haengt — seine Event-Listener bindet es aber
    erst in der Settle-Phase, also ``htmx.config.settleDelay`` (Default 20 ms)
    spaeter (``processNode`` laeuft als Settle-Task). In diesem Fenster ist das
    Element sichtbar *und* bedienbar — ein ``select_option``/``click``
    loest darin aber KEINEN Request aus: das DOM-Event verpufft, htmx bleibt
    still (kein Konsolen-Fehler, kein 4xx, kein Netzverkehr). Ein nachgelagertes
    ``expect_response`` laeuft dann in seinen vollen Timeout — genau das
    Fehlerbild ``Timeout ... while waiting for event "response"``, das #1855
    fuer mehrere E2E-Tests beschreibt.

    Playwrights auto-wartende Assertions decken das NICHT ab:
    ``to_be_visible``/``to_have_count`` sind bereits mit ``htmx:afterSwap``
    erfuellt, also eine Settle-Runde zu frueh — sie sind der Grund, warum der
    Test genau in dieses Fenster hineinlaeuft. Geprueft wird deshalb die
    Bindung selbst: htmx legt seinen Elementzustand als Property
    ``htmx-internal-data`` ab, und zwar erst in ``processNode``.

    Das Fenster ist ~20 ms breit, also eine reine Zeitlotterie: mehr Timeout
    hilft nicht (der Request kommt nie), mehr Host-Last verschiebt es nur — mal
    davor, mal dahinter. Das erklaert "im Voll-Lauf rot, isoliert gruen" ohne
    Codeaenderung.

    Python-seitig pollen (kein ``wait_for_function``, s. :func:`wait_until`).
    """
    if not wait_until(
        page,
        lambda: locator.evaluate("el => !!el['htmx-internal-data']"),
        timeout_ms=timeout_ms,
        interval_ms=interval_ms,
    ):
        raise AssertionError("htmx hat das frisch eingeswappte Element nicht verarbeitet (Settle blieb aus)")


def watch_focus_loss(page, selector):
    """Record every time the element matching ``selector`` loses focus and does not get it back.

    A final ``to_be_focused()`` only sees the end state. A handler that steals the focus and
    gives it back later (a ``focusout`` that is followed by a refocus in a later task) would pass
    it unseen, although a screen reader user was thrown out of the field in between. This
    watcher notes each ``focusout`` of the element and checks in the next task whether the
    element holds the focus again; a swap that replaces the node and restores the focus in the
    same task is not a loss. Read the result with :func:`focus_losses`.
    """
    page.evaluate(
        """(sel) => {
            window.__focusLosses = [];
            document.addEventListener('focusout', (event) => {
                if (!event.target.matches || !event.target.matches(sel)) return;
                const moved = event.relatedTarget ? (event.relatedTarget.id || event.relatedTarget.tagName) : null;
                setTimeout(() => {
                    const active = document.activeElement;
                    if (moved || !active || !active.matches(sel)) {
                        window.__focusLosses.push({ at: Math.round(performance.now()), movedTo: moved,
                            nowActive: active ? (active.id || active.tagName) : null });
                    }
                }, 0);
            }, true);
        }""",
        selector,
    )


def focus_losses(page) -> list:
    """Focus losses noted by :func:`watch_focus_loss` (empty when the focus never left)."""
    return page.evaluate("() => new Promise((resolve) => setTimeout(() => resolve(window.__focusLosses || []), 50))")


def track_console_errors(page):
    """Sammelt Browser-Konsolen-Errors und JS-Exceptions einer Page in eine Liste.

    Wofür: CSP-Violations tauchen im Browser als Konsolen-``error`` auf ("Refused
    to load … because it violates the following Content Security Policy …"); nicht
    abgefangene JS-Exceptions als ``pageerror``. Beides einzusammeln ist der
    E2E-Verifikationspunkt für „keine CSP-Verstöße / keine JS-Fehler" (M0 P9,
    Refs #1056).

    Muster der Verwendung — **vor** der Navigation registrieren, danach asserten::

        errors = track_console_errors(page)
        page.goto(f"{base_url}/config/document-types/")
        page.wait_for_load_state("domcontentloaded")
        # … weitere Interaktionen …
        assert errors == [], f"Konsolen-Errors aufgetreten: {errors}"

    Rückgabe: die (fortlaufend befüllte) Liste der Fehler-Texte. Konsolen-Events
    feuern asynchron während Playwright-Aktionen/Waits — die Liste daher erst am
    Ende des Tests (nach allen erwarteten Loads/Swaps) prüfen.
    """
    errors: list[str] = []

    def _on_console(msg):
        # msg.type == "error" deckt console.error(...) UND Browser-Fehler wie
        # CSP-Verstöße und fehlgeschlagene Ressourcen-Loads ab.
        if msg.type == "error":
            errors.append(f"console.error: {msg.text}")

    def _on_pageerror(exc):
        errors.append(f"pageerror: {exc}")

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    return errors


def enter_sudo_mode(page, base_url, password=SEED_PASSWORD):
    """SudoMode für die laufende Session aktivieren (Refs #683).

    Sicherheitskritische Aktionen (z.B. Datenauskunft-Export, 2FA-Deaktivierung)
    erfordern eine zusätzliche Passwort-Bestätigung, die 15 Minuten gültig ist.
    E2E-Tests müssen diesen Schritt vor solchen Aktionen einmalig durchlaufen.

    Nach Aufruf navigiert die Page zurück zur Startseite — der Test kann dann
    den eigentlichen Flow (z.B. Download-Klick) starten.

    Refs #2034: Der Sudo-Grant ist eine Rechteanhebung und **rotiert die
    Django-Session-ID** — der Server löscht dabei die alte Sitzungszeile. Der
    Kontext dieser Page bekommt den neuen ``sessionid``-Cookie über die Antwort
    und läuft normal weiter; der session-weit gecachte Storage-State desselben
    Nutzers würde ohne Nachzug aber den toten Cookie behalten. Das erledigt
    ``conftest._sync_storage_state`` beim Abbau der Page-Fixture. Wer diesen
    Helfer in einem selbst gebauten Kontext benutzt und danach einen ZWEITEN
    Kontext aus einem gecachten State öffnet, muss den State selbst erneuern.
    """
    page.goto(f"{base_url}/sudo/?next=/", wait_until="domcontentloaded")
    page.fill('input[name="password"]', password)
    # Form mit Passwort-Feld hat einen einzigen Submit-Button "Bestätigen und fortfahren";
    # die anderen Submit-Buttons auf der Seite (Sprach-Switch, Logout) gehören zu
    # eigenständigen Forms — ``form:has(input[name="password"])`` selektiert
    # eindeutig die Sudo-Form.
    page.locator('form:has(input[name="password"]) button[type="submit"]').click()
    page.wait_for_url(lambda url: "/sudo/" not in url, timeout=10000)


def set_facility_module(page, base_url, field, enabled):
    """Toggle a module through the facility settings form."""
    url = f"{base_url}/administration/settings/"
    page.goto(url, wait_until="domcontentloaded")
    switch = page.locator(f'input[name="{field}"]')
    if not switch.count():
        enter_sudo_mode(page, base_url)
        page.goto(url, wait_until="domcontentloaded")
    switch.set_checked(enabled)
    page.locator('form:has(input[name="expected_updated_at"]) button[type="submit"]').click()
    page.get_by_text("Einstellungen wurden gespeichert.").wait_for(state="visible")


def do_real_login(page, base_url, username="miriam", password=SEED_PASSWORD):
    """Echter Login-POST inkl. ``crypto_session``-Handshake (kein storage_state).

    ``storage_state`` würde den Browser zwar mit gültigem Session-Cookie
    ausstatten, aber den ``login.html``-fetch-Hook überspringen, der
    ``crypto_session.deriveSessionKey`` auslöst und den Schlüssel in IndexedDB
    persistiert. Ohne diesen In-Memory-Schlüssel scheitert
    ``offlineStore.saveClientBundle`` an ``EncryptionKeyMissing`` — verschlüsselte
    Person-Bundles lassen sich weder schreiben noch offline entschlüsseln.

    Die Storage-State-Fixtures aus ``conftest.py`` (``authenticated_page`` &
    Verwandte) sind daher **kein** Ersatz und umgekehrt: Dateien, die beide
    Pfade nutzen, tun das bewusst.

    Refs #1839: stand vorher 9× dateilokal als ``_do_real_login`` (7×
    ``#id_*``-Selektoren + Regex-Wait, 2× ``input[name=…]`` + Lambda-Wait —
    Playwright-äquivalent, kein dokumentierter Flake-Fix). Wird per Konvention
    unter dem alten lokalen Namen importiert
    (``from ._helpers import do_real_login as _do_real_login``), damit die
    Aufrufstellen unverändert bleiben.
    """
    page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
    page.fill("#id_username", username)
    page.fill("#id_password", password)
    page.click("#login-form button[type=submit]")
    page.wait_for_url(re.compile(r"^(?!.*/login/)"), timeout=15000)
    # Warten, bis der In-Memory-Key aus IndexedDB rehydriert wurde.
    page.evaluate("async () => { await window.crypto_session.ready(); }")


def wait_for_active_service_worker(page, timeout_ms=8000):
    """Service Worker ist registriert, aktiviert UND kontrolliert die Page.

    Das erste ``page.goto`` registriert den SW; ein zweites ``goto``/``reload``
    ist nötig, damit er die Page tatsächlich kontrolliert
    (``navigator.serviceWorker.controller`` ist sonst ``null`` und Requests
    laufen am SW vorbei — der Precache greift dann offline nicht).

    Standardmuster der Offline-Journeys: erst diese Barriere, DANN
    ``context.set_offline(True)``.

    ``timeout_ms`` deckt nur den abschließenden ``controller``-Wait nach dem
    Reload ab. Refs #1839: stand vorher 10× dateilokal, 9× mit 5000 ms und
    1× (``test_offline_workitem_ui.py``) mit 8000 ms; die strengste Fassung ist
    hier Default, damit kein Aufrufer einen kürzeren Wait bekommt als vorher.
    Die Herkunft der 8000 ms ist nicht durch einen Fix-Commit belegt (sie stand
    schon im Erstcommit der Datei).

    Refs #2165: ``test_logout_cleanup.py`` und ``test_offline_login_bootstrap.py``
    hielten bis dahin eine byte-identische ``_ensure_service_worker_controls``,
    die nur die zweite Hälfte dieses Helfers abdeckte (``controller``-Wait ohne
    die vorgelagerte Aktivierungs-Promise), dafür mit 10000 ms statt 8000 ms.
    Dieser Helfer ist eine Obermenge (zusätzliche Aktivierungs-Promise-Stufe
    VOR dem ``controller``-Wait) — beide Aufrufstellen rufen ihn jetzt mit
    ``timeout_ms=10000`` auf, damit der bisherige Timeout-Wert erhalten bleibt.
    """
    page.evaluate(
        """
        async () => {
            const reg = await navigator.serviceWorker.getRegistration('/');
            if (!reg) return;
            const sw = reg.active || reg.installing || reg.waiting;
            if (!sw || sw.state === 'activated') return;
            return new Promise((resolve) => {
                sw.addEventListener('statechange', () => {
                    if (sw.state === 'activated') resolve();
                });
                setTimeout(resolve, 5000);
            });
        }
        """
    )
    if not page.evaluate("() => !!navigator.serviceWorker.controller"):
        page.reload(wait_until="domcontentloaded")
        page.wait_for_function("() => !!navigator.serviceWorker.controller", timeout=timeout_ms)
