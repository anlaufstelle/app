"""Tests fuer MaintenanceModeMiddleware (Refs #700)."""

import os
import tempfile

import pytest
from django.test import RequestFactory, override_settings
from django.urls import reverse

from core.middleware.maintenance import MaintenanceModeMiddleware


@pytest.fixture
def flag_file():
    fd, path = tempfile.mkstemp(prefix="maintenance_test_", suffix=".flag")
    os.close(fd)
    os.unlink(path)  # Default: kein Flag, Test setzt es bei Bedarf.
    yield path
    if os.path.exists(path):
        os.unlink(path)


@pytest.fixture(autouse=True)
def _reset_cache():
    """Klassen-Cache zwischen Tests leeren — sonst leakt State."""
    MaintenanceModeMiddleware._cache = None
    yield
    MaintenanceModeMiddleware._cache = None


class TestMaintenanceModeOff:
    """Default: kein Flag-File → Middleware ist No-Op."""

    @override_settings(MAINTENANCE_FLAG_FILE=None)
    def test_no_flag_file_passes_through(self):
        rf = RequestFactory()
        request = rf.get("/")
        sentinel = object()
        response = MaintenanceModeMiddleware(lambda r: sentinel)(request)
        assert response is sentinel

    def test_flag_file_missing_passes_through(self, flag_file):
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            rf = RequestFactory()
            request = rf.get("/")
            sentinel = object()
            response = MaintenanceModeMiddleware(lambda r: sentinel)(request)
        assert response is sentinel


class TestMaintenanceModeOn:
    """Flag-File existiert → 503 + Retry-After + Template."""

    def test_returns_503_with_retry_after(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file, MAINTENANCE_RETRY_AFTER=42):
            rf = RequestFactory()
            request = rf.get("/clients/")
            response = MaintenanceModeMiddleware(lambda r: r)(request)
        assert response.status_code == 503
        assert response["Retry-After"] == "42"
        assert response["content-type"].startswith("text/html")

    def test_template_contains_maintenance_marker(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            rf = RequestFactory()
            response = MaintenanceModeMiddleware(lambda r: r)(rf.get("/clients/"))
        body = response.content.decode()
        assert "503" in body
        assert "Wartung" in body  # Marker aus 503.html

    def test_maintenance_page_carries_head_metadata(self, flag_file):
        """Refs #2102: auch die Wartungsseite traegt Favicon/Manifest/theme-color.

        ``503.html`` traegt bewusst weiterhin KEINEN Footer — die Seite wird
        ohne Context-Processor-Stack gerendert (``render_to_string`` ohne
        ``request``), ``SOURCE_CODE_URL`` und die Rechtstext-URLs sind dort
        nicht im Kontext. Der ``<style>``-Block bleibt unangetastet (sein
        sha256 ist in der CSP gepinnt).
        """
        open(flag_file, "w").close()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            rf = RequestFactory()
            response = MaintenanceModeMiddleware(lambda r: r)(rf.get("/clients/"))
        body = response.content.decode()
        for needle in ('rel="icon"', 'rel="manifest"', 'rel="apple-touch-icon"', 'name="theme-color"'):
            assert needle in body, f"503.html: Kopf-Metadaten fehlen -> {needle} (Refs #2102)"


class TestMaintenanceModeWhitelist:
    """Health-Check, Static-Assets und Whitelist-IPs muessen durchkommen."""

    def test_health_endpoint_passes_through(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            rf = RequestFactory()
            request = rf.get("/health/")
            sentinel = object()
            response = MaintenanceModeMiddleware(lambda r: sentinel)(request)
        assert response is sentinel, "Health-Check muss auch im Wartungsmodus erreichbar sein."

    def test_static_assets_pass_through(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            rf = RequestFactory()
            request = rf.get("/static/css/styles.css")
            sentinel = object()
            response = MaintenanceModeMiddleware(lambda r: sentinel)(request)
        assert response is sentinel

    def test_whitelisted_ip_passes_through(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(
            MAINTENANCE_FLAG_FILE=flag_file,
            MAINTENANCE_ALLOW_IPS=["10.0.0.42"],
        ):
            rf = RequestFactory()
            request = rf.get("/clients/", HTTP_X_FORWARDED_FOR="10.0.0.42")
            sentinel = object()
            response = MaintenanceModeMiddleware(lambda r: sentinel)(request)
        assert response is sentinel

    @pytest.mark.parametrize("path", ["/mfa/setup/", "/password-change/", "/webauthn/registration/begin/"])
    def test_whitelisted_ip_reaches_the_blocked_setup_steps(self, flag_file, path):
        """Refs #3037: the documented way out for an account with a pending setup step."""
        open(flag_file, "w").close()
        sentinel = object()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file, MAINTENANCE_ALLOW_IPS=["10.0.0.42"]):
            middleware = MaintenanceModeMiddleware(lambda r: sentinel)
            allowed = middleware(RequestFactory().get(path, HTTP_X_FORWARDED_FOR="10.0.0.42"))
            other = middleware(RequestFactory().get(path, HTTP_X_FORWARDED_FOR="10.0.0.43"))
        assert allowed is sentinel
        assert other.status_code == 503

    def test_non_whitelisted_ip_blocked(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(
            MAINTENANCE_FLAG_FILE=flag_file,
            MAINTENANCE_ALLOW_IPS=["10.0.0.42"],
        ):
            rf = RequestFactory()
            request = rf.get("/clients/", HTTP_X_FORWARDED_FOR="192.168.1.1")
            response = MaintenanceModeMiddleware(lambda r: r)(request)
        assert response.status_code == 503

    def test_xff_spoof_attempt_blocked(self, flag_file):
        """Refs #773: Angreifer setzt ``X-Forwarded-For: <ops-ip>, <attacker>``,
        um die IP-Allowlist zu umgehen. Vor dem Fix nahm ``_client_ip`` das
        **erste** Element (vom Client setzbar) — Wartungsmauer faellt.

        Mit dem ``get_client_ip``-Helper aus ``signals/audit`` wird der
        rechtsbuendige Eintrag (TRUSTED_PROXY_HOPS=1) genommen — der
        attacker-Eintrag wird sichtbar, der Spoof haelt die Mauer.
        """
        open(flag_file, "w").close()
        with override_settings(
            MAINTENANCE_FLAG_FILE=flag_file,
            MAINTENANCE_ALLOW_IPS=["10.0.0.42"],
            TRUSTED_PROXY_HOPS=1,
        ):
            rf = RequestFactory()
            # Angreifer: client setzt XFF mit Ops-IP an erster Stelle.
            request = rf.get("/clients/", HTTP_X_FORWARDED_FOR="10.0.0.42, 203.0.113.99")
            response = MaintenanceModeMiddleware(lambda r: r)(request)
        assert response.status_code == 503, (
            "XFF-Spoof darf die IP-Allowlist nicht umgehen — die ops-IP an "
            "erster Stelle ist client-kontrolliert; nur der rechte Eintrag "
            "stammt vom vertrauenswuerdigen Reverse-Proxy."
        )


class TestMaintenanceModeCache:
    """File-Exists-Check ist gecached, damit hohe Last den Disk nicht hammert."""

    def test_repeated_calls_use_cache_within_ttl(self, flag_file):
        open(flag_file, "w").close()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file, MAINTENANCE_CACHE_TTL=999):
            mw = MaintenanceModeMiddleware(lambda r: r)
            rf = RequestFactory()
            response_a = mw(rf.get("/clients/"))
            assert response_a.status_code == 503

            # Flag waehrenddessen entfernen — Cache haelt 999s, also
            # sehen wir weiter 503.
            os.unlink(flag_file)
            response_b = mw(rf.get("/clients/"))
            assert response_b.status_code == 503, (
                "Cache muss den Flag-Status fuer TTL-Sekunden festhalten — "
                "sonst hammern wir den Filesystem bei hohem Traffic."
            )


@pytest.mark.django_db
class TestMaintenanceOffSwitchReachable:
    """Refs #3029: the way back to ``/system/maintenance/`` stays open."""

    def test_expired_sudo_leads_to_a_reachable_sudo_page(self, client, super_admin_user, settings, flag_file):
        open(flag_file, "w").close()
        settings.MAINTENANCE_FLAG_FILE = flag_file
        settings.SUDO_MODE_ENABLED = True
        client.force_login(super_admin_user)

        response = client.get(reverse("core:system_maintenance"))

        assert response.status_code == 302
        assert response.url.startswith(reverse("sudo_mode"))
        assert client.get(response.url).status_code == 200
        assert client.get(reverse("core:system_dashboard")).status_code == 503

    @pytest.mark.parametrize(
        ("path", "passes"),
        [
            ("/login/", True),
            ("/logout/", True),
            ("/sudo/", True),
            ("/mfa/verify/", True),
            ("/webauthn/authentication/begin/", True),
            ("/webauthn/authentication/complete/", True),
            ("/webauthn/jsi18n/", True),
            ("/auth/offline-key-salt/", True),
            ("/mfa/settings/", False),
            ("/mfa/disable/", False),
            ("/webauthn/registration/begin/", False),
            # Refs #3037: setup steps of the sign-in chain stay blocked; the
            # ops runbook names the way out (flag file, MAINTENANCE_ALLOW_IPS).
            ("/mfa/setup/", False),
            ("/password-change/", False),
            ("/webauthn/registration/complete/", False),
            ("/password-reset/", False),
            ("/system/", False),
            ("/", False),
        ],
    )
    def test_only_the_reauthentication_chain_passes(self, flag_file, path, passes):
        open(flag_file, "w").close()
        sentinel = object()
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            response = MaintenanceModeMiddleware(lambda r: sentinel)(RequestFactory().get(path))
        assert (response is sentinel) is passes


SCRIPT_PREFIX = "/sub"


class TestMaintenanceWhitelistBelowAScriptPrefix:
    """The whitelist compares the routed path (``path_info``), so it also holds
    when the app runs below a ``SCRIPT_NAME`` prefix (Refs #2036)."""

    @staticmethod
    def _call(flag_file, path, script_name=SCRIPT_PREFIX):
        open(flag_file, "w").close()
        sentinel = object()
        request = RequestFactory().get(path, SCRIPT_NAME=script_name)
        with override_settings(MAINTENANCE_FLAG_FILE=flag_file):
            response = MaintenanceModeMiddleware(lambda r: sentinel)(request)
        return request, response is sentinel

    @pytest.mark.parametrize(
        "path",
        ["/health/", "/static/css/app.css", "/system/maintenance/", "/sudo/", "/login/", "/mfa/verify/"],
    )
    def test_whitelisted_path_passes_below_the_prefix(self, flag_file, path):
        request, passed = self._call(flag_file, path)

        assert request.path == SCRIPT_PREFIX + path
        assert passed is True

    @pytest.mark.parametrize(
        ("path", "script_name"),
        [
            ("/clients/", SCRIPT_PREFIX),
            ("/system/", SCRIPT_PREFIX),
            # The prefix inside the routed path is no whitelisted path.
            (SCRIPT_PREFIX + "/health/", SCRIPT_PREFIX),
            # Mounted at a whitelisted prefix: the mount point exempts nothing.
            ("/clients/", "/static"),
        ],
        ids=["page", "system", "prefix-inside-routed-path", "mounted-at-whitelisted-prefix"],
    )
    def test_other_paths_stay_in_maintenance_below_a_prefix(self, flag_file, path, script_name):
        _, passed = self._call(flag_file, path, script_name)

        assert passed is False
