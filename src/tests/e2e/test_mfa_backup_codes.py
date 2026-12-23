"""E2E-Tests: 2FA Backup-Codes (Refs #588).

Deckt den kompletten Flow ab: Login → Backup-Code-Eingabe statt TOTP →
Session ist als verifiziert markiert, User landet auf der Startseite.
"""

import re
import sys

import pytest
from playwright.sync_api import expect

from ._helpers import SEED_PASSWORD, SHELL_TIMEOUT_SECONDS, django_shell, run_child

pytestmark = pytest.mark.e2e

MOBILE_VIEWPORT = {"width": 390, "height": 844}


def _enable_totp_and_generate_codes(username: str, e2e_env) -> list[str]:
    """Django-Shell-Helper: Confirmed TOTPDevice + frische Backup-Codes anlegen.

    Gibt die Codes zurück, damit der Test sie im UI eingeben kann.

    ``e2e_env`` aus der Fixture trägt ``E2E_DATABASE_NAME`` für den aktuellen
    xdist-Worker — sonst landen TOTPDevice und Backup-Codes in der default-
    DB ``anlaufstelle_e2e`` und kollidieren mit Tests anderer Workers.
    """
    result = run_child(
        [
            sys.executable,
            "src/manage.py",
            "shell",
            "--no-imports",
            "-c",
            (
                "from core.models import User; "
                "from django_otp.plugins.otp_totp.models import TOTPDevice; "
                "from core.services.security import generate_backup_codes; "
                f"u = User.objects.get(username='{username}'); "
                "TOTPDevice.objects.filter(user=u).delete(); "
                "TOTPDevice.objects.create(user=u, name='default', confirmed=True); "
                "print('|'.join(generate_backup_codes(u)))"
            ),
        ],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"Shell-Setup fehlgeschlagen: {result.stderr}"
    # Letzte Zeile (nach „System check" etc.) enthält die Codes.
    lines = [line for line in result.stdout.splitlines() if "|" in line]
    assert lines, f"Keine Codes ausgegeben: {result.stdout}"
    return lines[-1].split("|")


def _enable_totp_and_current_code(username: str, e2e_env) -> str:
    """Wie ``_enable_totp_and_generate_codes``, gibt aber einen aktuell
    gültigen TOTP-Code des frischen Devices zurück (Refs #1378: der
    TOTP-Modus von ``/mfa/verify/`` braucht echte Browser-Abdeckung —
    vor dem Fix gingen BEIDE ``token``-Inputs in den POST und
    ``QueryDict.get("token")`` las das leere Backup-Feld)."""
    result = run_child(
        [
            sys.executable,
            "src/manage.py",
            "shell",
            "--no-imports",
            "-c",
            (
                "from core.models import User; "
                "from django_otp.plugins.otp_totp.models import TOTPDevice; "
                "from django_otp.oath import totp; "
                f"u = User.objects.get(username='{username}'); "
                "TOTPDevice.objects.filter(user=u).delete(); "
                "d = TOTPDevice.objects.create(user=u, name='default', confirmed=True); "
                "print('CODE:' + str(totp(d.bin_key, step=d.step, t0=d.t0, digits=d.digits)).zfill(d.digits))"
            ),
        ],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"Shell-Setup fehlgeschlagen: {result.stderr}"
    lines = [line for line in result.stdout.splitlines() if line.startswith("CODE:")]
    assert lines, f"Kein Code ausgegeben: {result.stdout}"
    return lines[-1].removeprefix("CODE:")


def _cleanup_totp(username: str, e2e_env) -> None:
    run_child(
        [
            sys.executable,
            "src/manage.py",
            "shell",
            "--no-imports",
            "-c",
            (
                "from core.models import User; "
                "from django_otp.plugins.otp_totp.models import TOTPDevice; "
                "from django_otp.plugins.otp_static.models import StaticDevice; "
                f"u = User.objects.get(username='{username}'); "
                "TOTPDevice.objects.filter(user=u).delete(); "
                "StaticDevice.objects.filter(user=u).delete()"
            ),
        ],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )


class TestZZMFABackupCodeLogin:
    """ZZ-Prefix: wir seeden TOTP in die DB und räumen danach wieder auf; andere
    Tests sollen den ungewöhnlichen Zustand nicht sehen."""

    @pytest.mark.parametrize(
        "context_options",
        [pytest.param({}, id="default"), pytest.param({"viewport": MOBILE_VIEWPORT}, id="390x844")],
    )
    def test_verification_focus_follows_active_code_field(self, base_url, browser, e2e_env, context_options):
        _enable_totp_and_generate_codes("lena", e2e_env)
        try:
            with browser.new_context(locale="de-DE", **context_options) as context:
                page = context.new_page()
                page.goto(f"{base_url}/login/")
                page.fill("#id_username", "lena")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"))

                totp = page.get_by_test_id("mfa-token-input")
                backup = page.get_by_test_id("mfa-backup-input")
                toggle = page.get_by_test_id("mfa-toggle-mode")

                expect(totp).to_be_focused()
                page.keyboard.type("1234567")
                expect(totp).to_have_value("1234567")
                page.keyboard.press("Enter")
                expect(totp).to_have_attribute("aria-invalid", "true")
                expect(totp).to_be_focused()
                page.keyboard.type("1")
                expect(totp).to_have_value("1")

                page.keyboard.press("Tab")  # submit button
                page.keyboard.press("Tab")  # switch to the backup code
                expect(toggle).to_be_focused()
                page.keyboard.press("Enter")
                expect(backup).to_be_focused()
                page.keyboard.type("Ab12-_Cd")
                expect(backup).to_have_value("Ab12-_Cd")
                page.keyboard.press("Enter")
                expect(backup).to_have_attribute("aria-invalid", "true")
                expect(backup).to_be_focused()
                page.keyboard.type("A")
                expect(backup).to_have_value("A")

                page.keyboard.press("Tab")  # Anmelden
                page.keyboard.press("Tab")  # Zurück zur Authenticator-App
                expect(toggle).to_be_focused()
                page.keyboard.press("Enter")
                expect(totp).to_be_focused()
                page.keyboard.type("2")
                expect(totp).to_have_value("2")

                # Pointer activation moves the focus as well.
                toggle.click()
                expect(backup).to_be_focused()
        finally:
            _cleanup_totp("lena", e2e_env)

    def test_verification_focus_survives_repeated_switches_after_errors(self, base_url, browser, e2e_env):
        """Refs #2957: the focus loss was intermittent at 390x844, so one round trip proves little.

        No clicks or fills after the login: the typed value only matches if the
        first key already lands in the newly shown field.
        """
        _enable_totp_and_generate_codes("lena", e2e_env)
        try:
            with browser.new_context(locale="de-DE", viewport=MOBILE_VIEWPORT) as context:
                page = context.new_page()
                page.goto(f"{base_url}/login/")
                page.fill("#id_username", "lena")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"))

                totp = page.get_by_test_id("mfa-token-input")
                backup = page.get_by_test_id("mfa-backup-input")
                toggle = page.get_by_test_id("mfa-toggle-mode")
                methods = [(totp, backup, "1234567"), (backup, totp, "Ab12-_Cd")]

                for _round_trip in range(4):
                    for field, other, wrong_code in methods:
                        expect(field).to_be_visible()
                        expect(other).to_be_hidden()
                        expect(field).to_be_focused()
                        page.keyboard.type(wrong_code)
                        expect(field).to_have_value(wrong_code)
                        # Wait for the new document, so no assertion passes on the old one.
                        with page.expect_navigation():
                            page.keyboard.press("Enter")
                        expect(field).to_have_attribute("aria-invalid", "true")
                        expect(field).to_be_visible()
                        expect(other).to_be_hidden()
                        expect(field).to_be_focused()

                        page.keyboard.press("Tab")  # submit button
                        page.keyboard.press("Tab")  # method switch
                        expect(toggle).to_be_focused()
                        page.keyboard.press("Enter")
                        expect(other).to_be_visible()
                        expect(field).to_be_hidden()
                        expect(other).to_be_focused()

                page.keyboard.type("2")
                expect(totp).to_have_value("2")
        finally:
            _cleanup_totp("lena", e2e_env)

    def test_user_can_login_with_backup_code(self, base_url, browser, e2e_env):
        codes = _enable_totp_and_generate_codes("lena", e2e_env)
        try:
            context = browser.new_context(locale="de-DE")
            page = context.new_page()
            try:
                page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
                page.fill("#id_username", "lena")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                # Redirect zum MFA-Prompt
                page.wait_for_url(re.compile(r"/mfa/verify/"), timeout=8000)

                # Umschalten auf Backup-Code-Eingabe
                page.locator("[data-testid='mfa-toggle-mode']").click()
                backup_input = page.locator("[data-testid='mfa-backup-input']")
                backup_input.wait_for(state="visible", timeout=10000)
                backup_input.fill(codes[0])
                page.locator("[data-testid='mfa-verify-button']").click()

                # Persönliche Startseite nach dem zweiten Faktor
                page.wait_for_url(f"{base_url}/", timeout=10000)
                assert page.url == f"{base_url}/"
            finally:
                context.close()
        finally:
            _cleanup_totp("lena", e2e_env)

    def test_backup_login_succeeds_after_code_typed_into_totp_field(self, base_url, browser, e2e_env):
        """Refs #1378: Backup-Code zuerst ins sichtbare TOTP-Feld getippt, dann
        umgeschaltet — das versteckte TOTP-Feld (``pattern="[0-9 ]*"``) darf den
        Submit nicht per Constraint-Validierung blockieren ("invalid form
        control with name='token' is not focusable")."""
        codes = _enable_totp_and_generate_codes("felix", e2e_env)
        try:
            context = browser.new_context(locale="de-DE")
            page = context.new_page()
            try:
                page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
                page.fill("#id_username", "felix")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"), timeout=8000)

                # Realer Fehlbedienungs-Flow: Backup-Code (mit Buchstaben)
                # landet erst im TOTP-Feld, dann fällt der Irrtum auf.
                page.locator("[data-testid='mfa-token-input']").fill(codes[0])
                page.locator("[data-testid='mfa-toggle-mode']").click()
                backup_input = page.locator("[data-testid='mfa-backup-input']")
                backup_input.wait_for(state="visible", timeout=10000)
                backup_input.fill(codes[0])
                page.locator("[data-testid='mfa-verify-button']").click()

                page.wait_for_url(f"{base_url}/", timeout=10000)
                assert page.url == f"{base_url}/"
            finally:
                context.close()
        finally:
            _cleanup_totp("felix", e2e_env)

    def test_backup_codes_settings_page_shows_counter_after_login(self, base_url, browser, e2e_env):
        codes = _enable_totp_and_generate_codes("emma", e2e_env)
        try:
            context = browser.new_context(locale="de-DE")
            page = context.new_page()
            try:
                page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
                page.fill("#id_username", "emma")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"))

                page.locator("[data-testid='mfa-toggle-mode']").click()
                page.locator("[data-testid='mfa-backup-input']").fill(codes[1])
                page.locator("[data-testid='mfa-verify-button']").click()
                page.wait_for_url(f"{base_url}/", timeout=10000)

                # Settings zeigt verbleibende Codes (10 generiert, 1 verbraucht → 9)
                page.goto(f"{base_url}/mfa/settings/")
                counter = page.locator("[data-testid='backup-codes-counter']")
                counter.wait_for(state="visible", timeout=10000)
                assert "9" in counter.inner_text()
            finally:
                context.close()
        finally:
            _cleanup_totp("emma", e2e_env)


class TestZZMFATotpLogin:
    """TOTP-Modus von /mfa/verify/ im echten Browser (Refs #1378).

    Beide Eingabefelder heißen ``token``; ohne das disabled-Gating des
    inaktiven Feldes serialisiert der Browser beide und der Server liest
    per ``QueryDict.get`` das LEERE Backup-Feld — der Authenticator-Code
    wäre serverseitig immer „ungültig", was kein Unit-Test (Client-POST
    mit nur einem Wert) je sehen kann."""

    def test_user_can_login_with_totp_code(self, base_url, browser, e2e_env):
        code = _enable_totp_and_current_code("miriam", e2e_env)
        try:
            context = browser.new_context(locale="de-DE")
            page = context.new_page()
            try:
                page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
                page.fill("#id_username", "miriam")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"), timeout=8000)

                page.locator("[data-testid='mfa-token-input']").fill(code)
                page.locator("[data-testid='mfa-verify-button']").click()

                page.wait_for_url(f"{base_url}/", timeout=10000)
                assert page.url == f"{base_url}/"
            finally:
                context.close()
        finally:
            _cleanup_totp("miriam", e2e_env)


@pytest.mark.smoke
class TestZZMFASettingsBackupSection:
    """MFA-Settings zeigt Backup-Codes-Sektion, wenn ein TOTP-Device existiert."""

    def test_settings_shows_backup_section_when_totp_enabled(self, base_url, browser, e2e_env):
        codes = _enable_totp_and_generate_codes("admin", e2e_env)
        try:
            context = browser.new_context(locale="de-DE")
            page = context.new_page()
            try:
                page.goto(f"{base_url}/login/", wait_until="domcontentloaded")
                page.fill("#id_username", "admin")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"))
                page.locator("[data-testid='mfa-toggle-mode']").click()
                page.locator("[data-testid='mfa-backup-input']").fill(codes[0])
                page.locator("[data-testid='mfa-verify-button']").click()
                page.wait_for_url(f"{base_url}/")

                page.goto(f"{base_url}/mfa/settings/")
                expect(page.get_by_test_id("backup-codes-counter")).to_be_visible()
                regenerate = page.get_by_test_id("backup-codes-regenerate-toggle")
                expect(regenerate).to_have_count(0)
                expect(page.get_by_text("eine gültige E-Mail-Adresse für dein Konto")).to_be_visible()

                django_shell(
                    e2e_env,
                    "from core.models import User; "
                    "User.objects.filter(username='admin', email='').update(email='recovery@example.org')",
                )
                try:
                    page.reload(wait_until="domcontentloaded")
                    expect(regenerate).to_be_visible()
                    regenerate.click()
                    expect(page.get_by_test_id("backup-codes-regenerate-token")).to_be_visible()
                finally:
                    django_shell(
                        e2e_env,
                        "from core.models import User; "
                        "User.objects.filter(username='admin', email='recovery@example.org').update(email='')",
                    )
            finally:
                context.close()
        finally:
            _cleanup_totp("admin", e2e_env)


class TestZZMFARegenerationError:
    """Refs #3365: a rejected renewal shows its form again and places the focus in the field to correct."""

    @staticmethod
    def _set_email(e2e_env, email: str) -> str:
        output = django_shell(
            e2e_env,
            "from core.models import User; "
            "user = User.objects.get(username='lena'); "
            "print('EMAIL:' + user.email); "
            f"User.objects.filter(pk=user.pk).update(email='{email}')",
        )
        return next(line for line in output if line.startswith("EMAIL:")).removeprefix("EMAIL:")

    @pytest.mark.parametrize(
        "context_options",
        [pytest.param({}, id="default"), pytest.param({"viewport": MOBILE_VIEWPORT}, id="390x844")],
    )
    def test_form_is_open_and_the_rejected_field_has_the_focus(self, base_url, browser, e2e_env, context_options):
        codes = _enable_totp_and_generate_codes("lena", e2e_env)
        previous_email = self._set_email(e2e_env, "recovery@example.org")
        try:
            with browser.new_context(locale="de-DE", **context_options) as context:
                page = context.new_page()
                page.goto(f"{base_url}/login/")
                page.fill("#id_username", "lena")
                page.fill("#id_password", SEED_PASSWORD)
                page.click("#login-form button[type=submit]")
                page.wait_for_url(re.compile(r"/mfa/verify/"))
                page.get_by_test_id("mfa-toggle-mode").click()
                page.get_by_test_id("mfa-backup-input").fill(codes[0])
                page.get_by_test_id("mfa-verify-button").click()
                page.wait_for_url(f"{base_url}/")

                page.goto(f"{base_url}/mfa/settings/")
                toggle = page.get_by_test_id("backup-codes-regenerate-toggle")
                password = page.locator("#id_regen_password")
                token = page.get_by_test_id("backup-codes-regenerate-token")
                message = page.locator("#mfa-settings-message")
                expect(toggle).to_have_attribute("aria-expanded", "false")
                expect(token).to_be_hidden()
                toggle.click()

                # Neither form of a code, so no device counts a failed attempt.
                for entered_password, code, rejected, text in (
                    (SEED_PASSWORD, "Ab12-_Cd", token, "fehlt oder ist ungültig"),
                    ("wrong-password", codes[1], password, "Passwort ist ungültig"),
                ):
                    password.fill(entered_password)
                    token.fill(code)
                    page.locator("input[name='confirm_regeneration']").check()
                    # Wait for the new document, so no assertion passes on the old one.
                    with page.expect_navigation():
                        page.get_by_test_id("backup-codes-regenerate-submit").click()
                    expect(toggle).to_have_attribute("aria-expanded", "true")
                    expect(rejected).to_be_visible()
                    expect(rejected).to_be_focused()
                    expect(rejected).to_have_attribute("aria-invalid", "true")
                    expect(rejected).to_have_attribute("aria-describedby", "mfa-settings-message")
                    expect(message).to_contain_text(text)

                page.reload(wait_until="domcontentloaded")
                expect(toggle).to_have_attribute("aria-expanded", "false")
                expect(token).to_be_hidden()
        finally:
            self._set_email(e2e_env, previous_email)
            _cleanup_totp("lena", e2e_env)
