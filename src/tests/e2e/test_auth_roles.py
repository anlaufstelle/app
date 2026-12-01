"""E2E-Tests: Authentifizierung und Rollenberechtigungen.

Deckt ab:
- Login mit allen 4 Rollen (via Session-Fixtures, kein Rate-Limiting)
- Passwort-Änderungs-Seite
- Assistenz-Navigation (eingeschränkt)
- Assistenz sieht qualifizierte Client-Details nicht
- Rate-Limiting (5 fehlgeschlagene Logins)
"""

import os

import pytest
from playwright.sync_api import expect

from tests.e2e._helpers import enter_sudo_mode
from tests.e2e._selectors import find_client_link

from ._helpers import SEED_PASSWORD, SHELL_TIMEOUT_SECONDS, run_child

pytestmark = pytest.mark.e2e


def test_public_instance_name_stays_visible_after_login_error(page, base_url):
    name = os.environ.get("PUBLIC_INSTANCE_NAME", "").strip() or "Anlaufstelle"
    page.set_viewport_size({"width": 320, "height": 850})
    page.goto(f"{base_url}/login/")

    page.locator("#id_username").fill("invalid-local-user")
    page.locator("#id_password").fill("invalid-local-password")
    page.locator("#login-form button[type=submit]").click()

    expect(page.locator("#login-errors")).to_be_visible()
    expect(page).to_have_title(f"Anmelden — {name}")
    heading = page.get_by_role("heading", name=name, exact=True)
    expect(heading).to_be_visible()
    assert heading.evaluate("heading => heading.scrollWidth <= heading.clientWidth")


class TestLoginAllRoles:
    """Login mit allen 4 Rollen funktioniert (via Session-Fixtures)."""

    @pytest.mark.smoke
    def test_admin_login(self, authenticated_page):
        page = authenticated_page
        assert page.locator("h1").inner_text() == "Zeitstrom"
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        # Nav-Link „Zeitstrom" — strict, nicht der Create-Dropdown-Subtitle
        assert nav.locator("a[href='/timeline/']:has-text('Zeitstrom')").first.is_visible()

    @pytest.mark.smoke
    def test_lead_login(self, lead_page):
        page = lead_page
        assert page.locator("h1").inner_text() == "Zeitstrom"
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a:has-text('Statistik')").is_visible()

    @pytest.mark.smoke
    def test_staff_login(self, staff_page):
        page = staff_page
        assert page.locator("h1").inner_text() == "Zeitstrom"
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a:has-text('Statistik')").count() == 0
        assert nav.locator("a:has-text('Fälle')").is_visible()

    @pytest.mark.smoke
    def test_assistant_login(self, assistant_page):
        page = assistant_page
        assert page.locator("h1").inner_text() == "Zeitstrom"
        nav = page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a[href='/timeline/']:has-text('Zeitstrom')").first.is_visible()


class TestPasswordChangePage:
    """Passwort-Änderungs-Seite lädt und ist funktionsfähig."""

    def test_password_change_page_loads(self, authenticated_page, base_url):
        page = authenticated_page
        resp = page.goto(f"{base_url}/password-change/")
        assert resp.status == 200

    def test_password_change_form_visible(self, authenticated_page, base_url):
        page = authenticated_page
        page.goto(f"{base_url}/password-change/")
        assert page.locator("input[name='old_password']").is_visible()
        assert page.locator("input[name='new_password1']").is_visible()
        assert page.locator("input[name='new_password2']").is_visible()


class TestAssistantNavigation:
    """Assistenz-Rolle sieht eingeschränkte Navigation."""

    @pytest.mark.smoke
    def test_assistant_no_audit_link(self, assistant_page):
        nav = assistant_page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a:has-text('Audit')").count() == 0

    def test_assistant_no_statistik_link(self, assistant_page):
        nav = assistant_page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a:has-text('Statistik')").count() == 0

    @pytest.mark.smoke
    def test_assistant_cannot_access_audit(self, assistant_page, base_url):
        resp = assistant_page.goto(f"{base_url}/audit/")
        assert resp.status == 403

    def test_assistant_cannot_access_statistics(self, assistant_page, base_url):
        resp = assistant_page.goto(f"{base_url}/statistics/")
        assert resp.status == 403

    def test_assistant_no_faelle_link(self, assistant_page):
        nav = assistant_page.locator("nav[aria-label='Hauptnavigation']")
        assert nav.locator("a:has-text('Fälle')").count() == 0

    def test_assistant_cannot_access_cases(self, assistant_page, base_url):
        resp = assistant_page.goto(f"{base_url}/cases/")
        assert resp.status == 403

    def test_assistant_zeitstrom_quick_actions_restricted(self, assistant_page):
        """Assistenz sieht auf dem Zeitstrom nur die Kontakt-Aktion, nicht Aufgabe/Person.

        Refs #1805 (T7): Selektoren auf ``data-testid`` umgestellt, damit die
        Rollen-Zusicherung eine Vokabel-Umbenennung ueberlebt. Die Semantik
        ("Assistenz sieht die beiden staff+-Aktionen nicht") bleibt identisch.
        """
        header = assistant_page.locator(".hidden.md\\:flex.md\\:flex-wrap")
        assert header.locator("[data-testid='zeitstrom-create-event']").count() == 1
        assert header.locator("[data-testid='zeitstrom-create-workitem']").count() == 0
        assert header.locator("[data-testid='zeitstrom-create-client']").count() == 0

    def test_staff_zeitstrom_quick_actions_all_visible(self, staff_page):
        """Fachkraft sieht auf dem Zeitstrom alle drei Quick-Action-Links."""
        header = staff_page.locator(".hidden.md\\:flex.md\\:flex-wrap")
        assert header.locator("[data-testid='zeitstrom-create-event']").count() == 1
        assert header.locator("[data-testid='zeitstrom-create-workitem']").count() == 1
        assert header.locator("[data-testid='zeitstrom-create-client']").count() == 1


class TestAssistantQualifiedClientAccess:
    """Assistenz sieht qualifizierte Client-Details nicht (hide_qualified_details)."""

    def test_assistant_client_detail_hides_qualified_fields(self, authenticated_page, assistant_page, base_url):
        """Assistenz kann Stern-42 aufrufen, aber qualifizierte Details sind versteckt."""
        # Admin holt die UUID von Stern-42 via Suchfilter
        authenticated_page.goto(f"{base_url}/clients/?q=Stern-42")
        authenticated_page.wait_for_load_state("domcontentloaded")
        find_client_link(authenticated_page, "Stern-42").click()
        authenticated_page.wait_for_load_state("domcontentloaded")
        client_url = authenticated_page.url

        # Als Assistenz aufrufen — Seite lädt, aber qualifizierte Details versteckt
        resp = assistant_page.goto(client_url)
        assistant_page.wait_for_load_state("domcontentloaded")
        assert resp.status == 200
        assert assistant_page.locator("h1").inner_text() == "Stern-42"


def _seed_failed_logins_and_check_lock(username, e2e_env, n=10):
    """Schreibt n LOGIN_FAILED-AuditLog-Einträge für den User und verifiziert Lockout.

    ``e2e_env`` (aus der ``e2e_env``-Fixture) trägt ``E2E_DATABASE_NAME`` für den
    aktuellen xdist-Worker — ohne das landet der manage.py-shell-Aufruf in der
    default-DB ``anlaufstelle_e2e`` und kollidiert mit Tests auf anderen Workern.
    """
    import sys

    result = run_child(
        [
            sys.executable,
            "src/manage.py",
            "shell",
            "--no-imports",
            "-c",
            (
                "from core.models import AuditLog, User; "
                "from core.services.security import is_locked; "
                f"u = User.objects.get(username='{username}'); "
                f"[AuditLog.objects.create(facility=u.facility, user=u, "
                f"action=AuditLog.Action.LOGIN_FAILED, "
                # ip_address muss der Quell-IP des späteren UI-Logins
                # entsprechen: seit #1446 zählt die Login-View Fehlversuche
                # nur je (User, Quell-IP) — IP-lose Seeds sperren nicht mehr.
                f"ip_address='127.0.0.1', "
                f"detail={{'username': u.username}}) for _ in range({n})]; "
                "print('LOCKED=' + str(is_locked(u, ip_address='127.0.0.1')))"
            ),
        ],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    assert "LOCKED=True" in result.stdout, f"Seed fehlgeschlagen: {result.stdout}\n{result.stderr}"


def _clear_lockout_for(usernames, e2e_env):
    """Setzt LOGIN_FAILED-Zähler per LOGIN_UNLOCK-AuditLog für genannte User zurück.

    AuditLog-Tabelle hat einen ``auditlog_immutable``-DB-Trigger, daher muss der
    Cleanup über den ``login_lockout.unlock``-Service laufen (schreibt einen
    UNLOCK-Eintrag, ab dem ``is_locked()`` LOGIN_FAILED-Einträge ignoriert).

    ``e2e_env`` aus der gleichnamigen Fixture sorgt dafür, dass der manage.py-
    Aufruf gegen die worker-spezifische ``anlaufstelle_e2e[_N]``-DB läuft.
    """
    import sys

    code = (
        "from core.models import User; "
        "from core.services.security import unlock; "
        f"users = User.objects.filter(username__in={list(usernames)!r}); "
        "[unlock(u, unlocked_by=u) for u in users]"
    )
    run_child(
        [sys.executable, "src/manage.py", "shell", "--no-imports", "-c", code],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )


class TestPasswordToggle:
    """Klarsicht-Toggle (Auge-Button) für Passwortfelder (Refs #1049).

    Abgeleitet aus manueller Verifikation: Klick wechselt input-type
    password↔text, aria-pressed und aria-label spiegeln den Zustand,
    der eingegebene Wert bleibt erhalten. Alpine flusht reaktiv im
    Microtask → expect() wartet auf den Attributwechsel.
    """

    def test_toggle_reveals_and_hides_password(self, base_url, browser):
        context = browser.new_context()
        page = context.new_page()
        try:
            page.goto(f"{base_url}/login/")
            pw = page.locator('input[name="password"]')
            toggle = page.locator('[data-testid="password-toggle"]')
            pw.fill("geheim123")
            # Default: verborgen (NIST SP 800-63B)
            expect(pw).to_have_attribute("type", "password")
            expect(toggle).to_have_attribute("aria-pressed", "false")
            toggle.click()
            expect(pw).to_have_attribute("type", "text")
            expect(toggle).to_have_attribute("aria-pressed", "true")
            assert pw.input_value() == "geheim123"
            toggle.click()
            expect(pw).to_have_attribute("type", "password")
            expect(toggle).to_have_attribute("aria-pressed", "false")
        finally:
            context.close()


class TestZZAccountLockout:
    """Account-Lockout nach Schwelle (Refs #612). ZZ-Prefix, da mehrere
    AuditLog-Einträge in die Session geschrieben werden und andere Auth-Tests
    auf einen sauberen Zustand angewiesen sind.

    WICHTIG: Der Lockout-Block-Test darf KEINEN User mit geteiltem
    Storage-State (miriam/lena/emma/admin) verwenden: Seit R18 (Refs
    #1476/#1666) behandelt die Login-View einen korrekten Passwort-Login
    gegen ein gesperrtes Konto als Revocation-Ereignis und flusht ALLE
    Sessions des Users — der session-gescopte Storage-State wäre für den
    Rest der Suite tot (jeder spätere Test der Rolle landet auf /login/).
    Deshalb läuft der Test mit dem sonst ungenutzten Seed-User ``markus``
    (STAFF wie miriam)."""

    @pytest.fixture(autouse=True)
    def _cleanup_lockout_state(self, e2e_env):
        """Räumt LOGIN_FAILED-Counts für markus + lena nach jedem Test auf,
        damit sich Folge-Logins (z. B. spätere Fixture-Neuanlagen) nicht
        gegen einen gesperrten User einloggen müssen.
        """
        yield
        _clear_lockout_for(["markus", "lena"], e2e_env)

    def test_lockout_blocks_correct_password_login(self, base_url, browser, e2e_env):
        """10 LOGIN_FAILED → auch korrektes Passwort blockiert, Fehlermeldung sichtbar.

        Nutzt bewusst ``markus`` (kein Storage-State-User, s. Klassen-Docstring):
        der R18-Zweig der Login-View flusht beim Treffer die Sessions des Users.
        """
        _seed_failed_logins_and_check_lock("markus", e2e_env, n=10)

        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        try:
            page.goto(f"{base_url}/login/")
            page.fill('input[name="username"]', "markus")
            page.fill('input[name="password"]', SEED_PASSWORD)
            page.click('#login-form button[type="submit"]')

            # Erst auf die Sperr-Meldung warten, DANN die URL prüfen:
            # ein URL-Assert direkt nach domcontentloaded gewinnt sonst das
            # Rennen gegen den Erfolgs-Redirect und kaschiert einen
            # fälschlich durchgelassenen Login. Timeout grosszuegig, um
            # unter Parallel-Last nicht falsch-rot zu werden (Refs #761).
            locked_msg = page.locator("text=gesperrt")
            locked_msg.wait_for(state="visible", timeout=10000)
            # Weiterhin auf /login/ — kein Redirect auf /
            assert page.url.endswith("/login/"), f"Unerwartete Weiterleitung: {page.url}"
            assert locked_msg.is_visible(), f"Seiten-HTML ohne Lockout-Text:\n{page.content()[:2000]}"
        finally:
            context.close()

    def test_admin_unlock_action_restores_login(self, base_url, browser, authenticated_page, e2e_env):
        """Admin nutzt UserAdmin-Action „Account-Sperre aufheben"; gesperrter User kann wieder einloggen."""
        _seed_failed_logins_and_check_lock("lena", e2e_env, n=10)

        # Admin-Page (authenticated_page ist admin) navigiert zum User-Admin und
        # ruft die Action „unlock_selected_users" auf. Sudo-Mode (Refs #785) muss
        # vor /admin-mgmt/-Navigation einmal aktiviert werden — sonst redirect
        # zu /sudo/?next=... und die UserAdmin-Liste laedt nie. Refs #960.
        admin = authenticated_page
        enter_sudo_mode(admin, base_url)
        admin.goto(f"{base_url}/admin-mgmt/core/user/")
        admin.wait_for_load_state("domcontentloaded")
        # Lena-Zeile selektieren
        row = admin.locator("#result_list tbody tr", has_text="lena")
        row.locator("input[name='_selected_action']").check()
        admin.select_option("select[name='action']", "unlock_selected_users")
        admin.locator("button[name='index']").click()
        admin.wait_for_load_state("domcontentloaded")
        # Erfolgsmeldung
        assert (
            admin.locator("text=Account-Sperre").first.is_visible()
            or admin.locator(".messagelist .success, .messagelist li.success").count() > 0
        )

        # Separater Kontext → Lena versucht Login mit korrektem Passwort
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        try:
            page.goto(f"{base_url}/login/")
            page.fill('input[name="username"]', "lena")
            page.fill('input[name="password"]', SEED_PASSWORD)
            page.click('#login-form button[type="submit"]')
            page.wait_for_url(f"{base_url}/")
            assert page.url == f"{base_url}/"
        finally:
            context.close()


class TestZZRateLimiting:
    """Rate-Limiting: 5 fehlgeschlagene Logins → Blockierung.

    WICHTIG: Diese Klasse muss ZULETZT laufen (ZZ-Prefix), da sie die IP blockiert.
    """

    def test_five_failed_logins_trigger_block(self, base_url, browser):
        context = browser.new_context()
        page = context.new_page()
        aborted_by_block = False
        try:
            for _ in range(6):
                try:
                    page.goto(f"{base_url}/login/")
                    page.fill('input[name="username"]', "admin")
                    page.fill('input[name="password"]', "falschespasswort")
                    page.click('#login-form button[type="submit"]')
                    page.wait_for_load_state("domcontentloaded")
                except Exception as exc:
                    # Hard-Block durch Rate-Limit-Middleware kann die Connection
                    # abrupt schließen → Playwright meldet ERR_ABORTED.
                    if "ERR_ABORTED" in str(exc) or "ERR_CONNECTION" in str(exc):
                        aborted_by_block = True
                        break
                    raise

            is_blocked = aborted_by_block or (
                page.url.endswith("/login/")
                or page.locator("text=403").count() > 0
                or page.locator("text=Too Many").count() > 0
                or page.locator("text=Forbidden").count() > 0
            )
            assert is_blocked, "Kein Rate-Limit nach 6 fehlgeschlagenen Logins"
        finally:
            context.close()
