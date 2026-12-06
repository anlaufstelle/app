"""Tests für Auth-Middleware und Rollen."""

import time

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed

from core.middleware.facility_scope import FacilityScopeMiddleware
from core.middleware.password_change import ForcePasswordChangeMiddleware
from core.models import AuditLog, User
from core.views.mixins import FacilityAdminRequiredMixin, LeadOrAdminRequiredMixin, StaffRequiredMixin

# --- Fixtures ---


# --- B.1: FacilityScopeMiddleware ---


class TestFacilityScopeMiddleware:
    def test_authenticated_user_gets_facility(self, rf, staff_user):
        request = rf.get("/")
        request.user = staff_user
        middleware = FacilityScopeMiddleware(lambda r: r)
        middleware(request)
        assert request.current_facility == staff_user.facility

    def test_anonymous_user_gets_none(self, rf, db):
        request = rf.get("/")
        request.user = AnonymousUser()
        middleware = FacilityScopeMiddleware(lambda r: r)
        middleware(request)
        assert request.current_facility is None

    def test_user_without_facility_gets_none(self, rf, db):
        user = User.objects.create_user(username="nofacility", role=User.Role.STAFF)
        request = rf.get("/")
        request.user = user
        middleware = FacilityScopeMiddleware(lambda r: r)
        middleware(request)
        assert request.current_facility is None


# --- B.2: Audit-Signals ---


class TestAuditSignals:
    def test_login_creates_audit_entry(self, rf, staff_user):
        request = rf.get("/")
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        user_logged_in.send(sender=User, request=request, user=staff_user)
        entry = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN).first()
        assert entry is not None
        assert entry.facility == staff_user.facility
        assert entry.ip_address == "127.0.0.1"

    def test_logout_creates_audit_entry(self, rf, staff_user):
        request = rf.get("/")
        request.META["REMOTE_ADDR"] = "10.0.0.1"
        user_logged_out.send(sender=User, request=request, user=staff_user)
        entry = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGOUT).first()
        assert entry is not None
        assert entry.ip_address == "10.0.0.1"

    def test_login_failed_creates_audit_entry(self, rf, staff_user):
        request = rf.get("/")
        request.META["REMOTE_ADDR"] = "192.168.1.1"
        user_login_failed.send(
            sender=User,
            credentials={"username": staff_user.username},
            request=request,
        )
        entry = AuditLog.objects.filter(action=AuditLog.Action.LOGIN_FAILED).first()
        assert entry is not None
        assert entry.detail["username"] == staff_user.username

    def test_login_failed_unknown_user_creates_entry(self, rf, db):
        """AuditLog wird auch bei unbekanntem User erstellt (ohne Facility)."""
        request = rf.get("/")
        request.META["REMOTE_ADDR"] = "1.2.3.4"
        user_login_failed.send(
            sender=User,
            credentials={"username": "nonexistent"},
            request=request,
        )
        entry = AuditLog.objects.filter(action=AuditLog.Action.LOGIN_FAILED).first()
        assert entry is not None
        assert entry.facility is None
        assert entry.detail["username"] == "nonexistent"

    def test_logout_none_user_no_entry(self, rf, db):
        """Kein AuditLog bei Logout ohne User."""
        request = rf.get("/")
        user_logged_out.send(sender=User, request=request, user=None)
        assert AuditLog.objects.filter(action=AuditLog.Action.LOGOUT).count() == 0

    def test_x_forwarded_for_header(self, rf, staff_user):
        request = rf.get("/")
        request.META["HTTP_X_FORWARDED_FOR"] = "203.0.113.50, 70.41.3.18"
        request.META["REMOTE_ADDR"] = "127.0.0.1"
        user_logged_in.send(sender=User, request=request, user=staff_user)
        entry = AuditLog.objects.filter(user=staff_user, action=AuditLog.Action.LOGIN).first()
        assert entry.ip_address == "70.41.3.18"


# --- B.4: Rollen-Mixins ---


class TestRoleMixins:
    """Testet die test_func()-Methoden der Mixins direkt."""

    def _make_view(self, mixin_class, user, rf):
        class DummyView(mixin_class):
            pass

        view = DummyView()
        request = rf.get("/")
        request.user = user
        view.request = request
        return view

    def test_staff_mixin_allows_staff(self, rf, staff_user):
        view = self._make_view(StaffRequiredMixin, staff_user, rf)
        assert view.test_func() is True

    def test_staff_mixin_allows_lead(self, rf, lead_user):
        view = self._make_view(StaffRequiredMixin, lead_user, rf)
        assert view.test_func() is True

    def test_staff_mixin_allows_admin(self, rf, admin_user):
        view = self._make_view(StaffRequiredMixin, admin_user, rf)
        assert view.test_func() is True

    def test_staff_mixin_denies_assistant(self, rf, assistant_user):
        view = self._make_view(StaffRequiredMixin, assistant_user, rf)
        assert view.test_func() is False

    def test_lead_mixin_allows_lead(self, rf, lead_user):
        view = self._make_view(LeadOrAdminRequiredMixin, lead_user, rf)
        assert view.test_func() is True

    def test_lead_mixin_allows_admin(self, rf, admin_user):
        view = self._make_view(LeadOrAdminRequiredMixin, admin_user, rf)
        assert view.test_func() is True

    def test_lead_mixin_denies_staff(self, rf, staff_user):
        view = self._make_view(LeadOrAdminRequiredMixin, staff_user, rf)
        assert view.test_func() is False

    def test_admin_mixin_allows_admin(self, rf, admin_user):
        view = self._make_view(FacilityAdminRequiredMixin, admin_user, rf)
        assert view.test_func() is True

    def test_admin_mixin_denies_lead(self, rf, lead_user):
        view = self._make_view(FacilityAdminRequiredMixin, lead_user, rf)
        assert view.test_func() is False

    def test_admin_mixin_denies_staff(self, rf, staff_user):
        view = self._make_view(FacilityAdminRequiredMixin, staff_user, rf)
        assert view.test_func() is False


# --- B.3: Login/Logout Views ---


@pytest.mark.django_db
class TestLoginLogout:
    def test_login_page_loads(self, client):
        response = client.get("/login/")
        assert response.status_code == 200

    @pytest.mark.parametrize(("language", "title"), [("de", "Anmelden"), ("en", "Log in")])
    def test_login_displays_public_instance_name(self, client, settings, language, title):
        settings.PUBLIC_INSTANCE_NAME = "Wärmestube & <Beratung>"
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        for response in (
            client.get("/login/"),
            client.post("/login/", {"username": "unknown", "password": "wrong"}),
        ):
            html = response.content.decode()
            assert response.status_code == 200
            assert f"<title>{title} — Wärmestube &amp; &lt;Beratung&gt;</title>" in html
            assert "Wärmestube &amp; &lt;Beratung&gt;</h1>" in html

    def test_login_without_public_instance_name_uses_product_name(self, client, settings):
        settings.PUBLIC_INSTANCE_NAME = ""
        html = client.get("/login/").content.decode()
        assert "<title>Anmelden — Anlaufstelle</title>" in html
        assert ">Anlaufstelle</h1>" in html

    def test_login_success_redirects(self, client, staff_user):
        response = client.post("/login/", {"username": "teststaff", "password": "testpass123"})
        assert response.status_code == 302
        assert response.url == "/"

    def test_bare_root_opens_login_without_a_resume_target(self, client):
        response = client.get("/")
        assert response.url == "/login/"

    def test_timeline_link_with_filters_carries_its_resume_target(self, client):
        response = client.get("/?view=uebergabe")
        assert response.url == "/login/?next=/%3Fview%3Duebergabe"

    def test_login_failure_shows_form(self, client, staff_user):
        response = client.post("/login/", {"username": "teststaff", "password": "wrong"})
        assert response.status_code == 200

    def test_logout_redirects_to_login(self, client, staff_user):
        client.login(username="teststaff", password="testpass123")
        response = client.post("/logout/")
        assert response.status_code == 302
        assert "/login/" in response.url

    def test_logout_clear_site_data_includes_storage_and_cache(self, client, staff_user):
        """Refs #1065: Logout muss neben "storage" (IndexedDB/localStorage)
        auch "cache" senden — sonst überleben gecachte Art.-9-Responses
        (Offline-Bundles, Detailseiten) den Logout im HTTP-Cache."""
        client.login(username="teststaff", password="testpass123")
        response = client.post("/logout/")
        assert response["Clear-Site-Data"] == '"storage", "cache"'

    def test_password_change_page_loads(self, client, staff_user):
        client.login(username="teststaff", password="testpass123")
        response = client.get("/password-change/")
        assert response.status_code == 200

    def test_password_change_success(self, client, staff_user):
        staff_user.must_change_password = True
        staff_user.save()
        client.login(username="teststaff", password="testpass123")
        response = client.post(
            "/password-change/",
            {
                "old_password": "testpass123",
                "new_password1": "newSecurePass42",
                "new_password2": "newSecurePass42",
            },
        )
        assert response.status_code == 302
        # The start page is the default after signing in (maintainer decision,
        # Refs #1813); the native redirect matches the scripted one, which takes
        # its target from the offline-key-salt endpoint.
        assert response.url == "/"
        staff_user.refresh_from_db()
        assert staff_user.must_change_password is False

    def test_password_change_sends_super_admin_to_system_area(self, client, super_admin_user):
        client.login(username="testsuperadmin", password="testpass123")
        response = client.post(
            "/password-change/",
            {
                "old_password": "testpass123",
                "new_password1": "newSecurePass42",
                "new_password2": "newSecurePass42",
            },
        )
        assert response.status_code == 302
        assert response.url == "/system/"

    def test_password_change_clears_sudo_mode(self, client, staff_user):
        """I8 (Refs #1376): Passwortwechsel muss das SudoMode-Fenster leeren —
        sonst bleibt eine per gestohlener Session bereits erreichte Re-Auth
        nach dem Passwortwechsel weiter gueltig."""
        from core.services.security import SUDO_SESSION_KEY

        client.login(username="teststaff", password="testpass123")
        session = client.session
        session[SUDO_SESSION_KEY] = int(time.time()) + 900
        session.save()

        response = client.post(
            "/password-change/",
            {
                "old_password": "testpass123",
                "new_password1": "newSecurePass42",
                "new_password2": "newSecurePass42",
            },
        )
        assert response.status_code == 302
        assert SUDO_SESSION_KEY not in client.session

    def test_password_change_writes_credentials_revoked_audit(self, client, staff_user):
        """Refs #1965: Der Passwortwechsel hinterlaesst eine Rechenschaftszeile.

        Die Nebenwirkungen des Wechsels (Salt-Rotation, Sudo-Fenster,
        Zwangswechsel-Flag) liefen bis dahin voellig unprotokolliert — im
        ``/audit/`` war ein Passwortwechsel nur als *Ausbleiben* weiterer
        Ereignisse erkennbar. Die zentrale Funktion schreibt genau eine Zeile
        mit dem ausloesenden Grund.
        """
        client.login(username="teststaff", password="testpass123")

        response = client.post(
            "/password-change/",
            {
                "old_password": "testpass123",
                "new_password1": "newSecurePass42",
                "new_password2": "newSecurePass42",
            },
        )
        assert response.status_code == 302

        eintrag = AuditLog.objects.filter(
            action=AuditLog.Action.CREDENTIALS_REVOKED,
            target_id=str(staff_user.pk),
        ).get()
        assert eintrag.detail["reason"] == "password_change"
        assert eintrag.target_type == "User"


# --- B.5: ForcePasswordChange Middleware ---


class TestForcePasswordChangeMiddleware:
    def test_redirects_when_must_change(self, rf, staff_user):
        staff_user.must_change_password = True
        request = rf.get("/")
        request.user = staff_user
        middleware = ForcePasswordChangeMiddleware(lambda r: r)
        response = middleware(request)
        assert response.status_code == 302
        assert "/password-change/" in response.url

    def test_no_redirect_when_not_required(self, rf, staff_user):
        staff_user.must_change_password = False
        request = rf.get("/")
        request.user = staff_user
        middleware = ForcePasswordChangeMiddleware(lambda r: r)
        response = middleware(request)
        assert response == request

    def test_exempt_urls_not_redirected(self, rf, staff_user):
        staff_user.must_change_password = True
        for url in ["/login/", "/logout/", "/password-change/", "/static/foo.css"]:
            request = rf.get(url)
            request.user = staff_user
            request.path = url
            middleware = ForcePasswordChangeMiddleware(lambda r: r)
            response = middleware(request)
            assert response == request, f"URL {url} sollte exempt sein"

    def test_admin_mgmt_not_exempt_from_password_change(self, rf, staff_user):
        """Admin-UI darf nicht als Bypass für erzwungene Passwort-Änderung
        dienen (Refs #582)."""
        staff_user.must_change_password = True
        request = rf.get("/admin-mgmt/")
        request.user = staff_user
        request.path = "/admin-mgmt/"
        middleware = ForcePasswordChangeMiddleware(lambda r: r)
        response = middleware(request)
        assert response.status_code == 302
        assert "/password-change/" in response.url

    def test_anonymous_user_not_redirected(self, rf, db):
        request = rf.get("/")
        request.user = AnonymousUser()
        middleware = ForcePasswordChangeMiddleware(lambda r: r)
        response = middleware(request)
        assert response == request


# Refs #958: Auto-Initialpasswort-Tests entfernt — Inline-Logik in core.admin
# wird durch ``test_admin_actions.TestUserAdminSaveModel.test_save_model_without_email_sets_initial_password``
# end-to-end abgedeckt (prueft ``has_usable_password``).


# --- B.7: Rate-Limiting ---


@pytest.mark.django_db
class TestRateLimiting:
    @pytest.fixture(autouse=True)
    def _enable_ratelimit(self, ratelimit_enabled):
        """Rate-Limiting explizit aktivieren (in Test-Settings deaktiviert).

        ``ratelimit_enabled`` (conftest) leert den Cache vor und nach dem Test
        — django-ratelimit nutzt den Django-Cache (LocMem), der zwischen Tests
        persistiert und sonst Zaehler mitschleppt — und haelt zusaetzlich das
        Zaehlfenster fest (Refs #1900).
        """
        return ratelimit_enabled

    def test_rate_limit_blocks_after_threshold(self, client, staff_user):
        """Nach 5 fehlerhaften POST-Requests von derselben IP → 429 (Ratelimited
        via handler403, Refs #1354)."""
        for i in range(6):
            response = client.post(
                "/login/",
                {"username": "teststaff", "password": "wrong"},
                REMOTE_ADDR="10.99.99.99",
            )
        assert response.status_code == 429

    def test_rate_limit_zaehler_ueberlebt_cache_druck(self, client, staff_user):
        """Refs #1775: ``test_rate_limit_blocks_after_threshold`` fiel im
        Parallel-Lauf einmalig aus — nicht wegen des Ratelimits, sondern wegen
        des Caches.

        Djangos LocMem-Default deckelt auf ``MAX_ENTRIES = 300`` und wirft bei
        Ueberschreitung jeden dritten Eintrag weg (``CULL_FREQUENCY = 3``).
        Faellt dabei der Ratelimit-Zaehler heraus, faengt die Zaehlung bei null
        an und der Test sieht statt 429 eine 200 — ein Flake, der wie ein
        echter Ratelimit-Ausfall aussieht und beim Nachlauf verschwindet.

        Hier wird der Druck absichtlich erzeugt. Mit dem LocMem-Default ist der
        Test rot; ``settings/test.py`` hebt ``MAX_ENTRIES`` deshalb an.
        """
        from django.core.cache import cache

        ip = "10.99.99.98"
        for _ in range(5):
            client.post("/login/", {"username": "teststaff", "password": "wrong"}, REMOTE_ADDR=ip)

        # Fremde Eintraege, wie sie ein paralleler Lauf nebenher erzeugt.
        for i in range(400):
            cache.set(f"fremdlast-{i}", i)

        response = client.post("/login/", {"username": "teststaff", "password": "wrong"}, REMOTE_ADDR=ip)

        assert response.status_code == 429, "Cache-Verdraengung hat den Ratelimit-Zaehler geleert"

    def test_zaehlfenster_ist_ein_festes_intervall(self, client, staff_user, ratelimit_enabled):
        """Refs #1900: dokumentiert die zweite Flake-Quelle der Ratelimit-Tests.

        ``test_download_rate_limited_after_120_requests`` fiel in der CI mit
        ``assert 200 == 429`` aus, lokal blieb er gruen. Ursache ist keine Last
        und kein Cache-Druck, sondern die Fensterlogik von django-ratelimit:
        ``_get_window`` bildet feste Perioden
        (``ts - (ts % periode) + (crc32(schluessel) % periode)``), kein
        gleitendes Fenster. Faellt diese Grenze in die Zaehlschleife, zaehlt ein
        frischer Eimer ab null — der Request, der abgewiesen werden sollte,
        kommt mit 200 zurueck.

        Der Test haelt beide Haelften fest: im Fenster greift das Limit, hinter
        der Grenze zaehlt es neu. Deshalb nagelt ``ratelimit_enabled`` die
        Zeitquelle fest, statt Timeouts hochzudrehen — an einer Fenstergrenze
        haette mehr Zeit nichts geholfen, im Gegenteil.
        """
        ip = "10.99.99.97"
        for _ in range(5):
            client.post("/login/", {"username": "teststaff", "password": "wrong"}, REMOTE_ADDR=ip)

        gesperrt = client.post("/login/", {"username": "teststaff", "password": "wrong"}, REMOTE_ADDR=ip)
        assert gesperrt.status_code == 429, "Im selben Zaehlfenster muss der 6. Versuch abgewiesen werden"

        # Eine volle Periode weiter: neues Fenster, neuer Zaehler.
        ratelimit_enabled.advance(3600)

        nach_fensterwechsel = client.post("/login/", {"username": "teststaff", "password": "wrong"}, REMOTE_ADDR=ip)
        assert nach_fensterwechsel.status_code == 200, (
            "Hinter der Fenstergrenze zaehlt django-ratelimit neu — genau dieser Effekt "
            "liess den CI-Lauf 200 statt 429 sehen"
        )

    def test_password_reset_post_rate_limited(self, client):
        """Nach 5 POST-Requests auf password-reset von derselben IP → 429
        (Ratelimited via handler403, Refs #1354)."""
        for i in range(6):
            response = client.post(
                "/password-reset/",
                {"email": "test@example.com"},
                REMOTE_ADDR="10.88.88.88",
            )
        assert response.status_code == 429

    def test_rate_limit_per_username_blocks_distributed_brute_force(self, client, staff_user):
        """Refs #598: Nach 10 fehlgeschlagenen Login-Versuchen auf den
        gleichen Usernamen — auch von unterschiedlichen IPs — greift der
        User-basierte Ratelimit (10/h) und Versuch 11 liefert 429
        (Ratelimited via handler403, Refs #1354).

        IP-Rate-Limit wird durch rotierende REMOTE_ADDR umgangen (simuliert
        Botnet). User-Rate-Limit muss trotzdem greifen.
        """
        # 10 Versuche mit jeweils anderer IP — IP-Limit greift nie.
        for i in range(10):
            response = client.post(
                "/login/",
                {"username": "teststaff", "password": "wrong"},
                REMOTE_ADDR=f"10.77.77.{i + 1}",
            )
            assert response.status_code == 200, (
                f"Versuch {i + 1}: unerwarteter Status {response.status_code} "
                f"(User-Limit sollte erst beim 11. Versuch greifen)."
            )
        # 11. Versuch: User-Limit greift.
        response = client.post(
            "/login/",
            {"username": "teststaff", "password": "wrong"},
            REMOTE_ADDR="10.77.77.250",
        )
        assert response.status_code == 429

    def test_rate_limit_per_username_is_case_insensitive(self, client, staff_user):
        """The key normalizes the username like the login form (strip, NFKC)
        and lowercases it; otherwise ``Alice`` vs. ``alice`` would be a
        trivial bypass."""
        for i in range(10):
            response = client.post(
                "/login/",
                {"username": "TESTSTAFF", "password": "wrong"},
                REMOTE_ADDR=f"10.66.66.{i + 1}",
            )
            assert response.status_code == 200
        # Gleicher User, aber andere Schreibweise → muss in denselben Bucket.
        response = client.post(
            "/login/",
            {"username": " teststaff ", "password": "wrong"},
            REMOTE_ADDR="10.66.66.250",
        )
        assert response.status_code == 429

    def test_rate_limit_per_username_merges_unicode_spellings(self, client, staff_user):
        """The login form applies NFKC to the username, so full-width or
        mathematical letters reach the same account. Each such spelling must
        count against that account's bucket; otherwise every spelling buys a
        fresh quota and the per-name limit stops distributed guessing no more."""
        spellings = unicode_spellings_of(staff_user.username, 10)

        for i, spelling in enumerate(spellings):
            response = client.post(
                "/login/",
                {"username": spelling, "password": "wrong"},
                REMOTE_ADDR=f"10.55.55.{i + 1}",
            )
            assert response.status_code == 200, f"attempt {i + 1} ({spelling!r}) was limited too early"

        response = client.post(
            "/login/",
            {"username": staff_user.username, "password": "wrong"},
            REMOTE_ADDR="10.55.55.250",
        )
        assert response.status_code == 429

    def test_rate_limit_per_username_keeps_other_names_apart(self, client, staff_user, lead_user):
        for i in range(10):
            client.post(
                "/login/",
                {"username": staff_user.username, "password": "wrong"},
                REMOTE_ADDR=f"10.44.44.{i + 1}",
            )

        response = client.post(
            "/login/",
            {"username": lead_user.username, "password": "wrong"},
            REMOTE_ADDR="10.44.44.250",
        )
        assert response.status_code == 200

    def test_unicode_spelling_signs_in_as_the_plain_name(self, client, staff_user):
        """Why the key needs NFKC: a full-width spelling is a valid login."""
        response = client.post(
            "/login/",
            {"username": unicode_spellings_of(staff_user.username, 1)[0], "password": "testpass123"},
            REMOTE_ADDR="10.33.33.1",
        )

        assert response.status_code == 302
        assert client.session["_auth_user_id"] == str(staff_user.pk)


def unicode_spellings_of(name, count):
    """Distinct spellings of an ASCII lowercase ``name`` that NFKC maps back to it."""
    import unicodedata

    alphabets = (0xFF41, 0x1D41A, 0x1D44E, 0x1D482)  # full-width, math bold, italic, bold italic
    spellings = []
    for start in alphabets:
        for index, char in enumerate(name):
            if char == "h" and start == 0x1D44E:
                continue  # the italic alphabet has no small h at this code point
            spellings.append(name[:index] + chr(start + ord(char) - ord("a")) + name[index + 1 :])
            if len(spellings) == count:
                assert all(unicodedata.normalize("NFKC", item) == name for item in spellings)
                return spellings
    raise AssertionError(f"not enough spellings for {name!r}")


class TestLoginUsernameKey:
    """The username bucket follows the login form's own normalization."""

    @staticmethod
    def _key(raw):
        from django.test import RequestFactory

        from core.utils.ratelimit import login_username_key

        return login_username_key(None, RequestFactory().post("/login/", {"username": raw}))

    @pytest.mark.parametrize(
        "raw",
        [
            "ａlice",  # full-width a
            "\U0001d41alice",  # mathematical bold a
            "ａｌｉｃｅ",
            "ALICE",
            "AlＩce",  # full-width capital I
            "  alice\t",
            "　alice",  # ideographic space
        ],
    )
    def test_spellings_of_one_name_share_one_key(self, raw):
        assert self._key(raw) == self._key("alice") == "alice"

    def test_composed_and_decomposed_forms_share_one_key(self):
        assert self._key("José") == self._key("josé")

    @pytest.mark.parametrize(
        "raw",
        ["ａlice", "\U0001d41alice", " ALICE ", "José", "ﬀ", "x" * 151 + "ａ", "", "  "],
    )
    def test_key_matches_the_form_normalization(self, raw):
        """Parity with ``UsernameField`` at the model's length cap."""
        from django.contrib.auth.forms import UsernameField

        from core.utils.ratelimit import LOGIN_USERNAME_MAX_LENGTH

        assert User._meta.get_field("username").max_length == LOGIN_USERNAME_MAX_LENGTH
        normalized = UsernameField(max_length=LOGIN_USERNAME_MAX_LENGTH).to_python(raw)
        assert self._key(raw) == normalized.lower()

    def test_different_names_keep_different_keys(self):
        assert self._key("alice") != self._key("alicia")


# --- B.8: Account-Lockout (Refs #612) ---


@pytest.mark.django_db
class TestLoginLockoutService:
    # Refs #1446: Default-Quell-IP der Same-IP-Alt-Tests — die Fehlversuche
    # tragen jetzt eine IP und der Lockout zählt je (User, IP). Same-IP-
    # Aggregation bleibt unverändert; Angreifer-/Opfer-Szenarien geben die IP
    # explizit an.
    _IP = "203.0.113.77"

    def _failed(self, user, ip_address=None):
        return AuditLog.objects.create(
            facility=user.facility,
            user=user,
            action=AuditLog.Action.LOGIN_FAILED,
            ip_address=ip_address or self._IP,
            detail={"username": user.username},
        )

    def test_not_locked_without_failed_attempts(self, staff_user):
        from core.services.security import is_locked

        assert is_locked(staff_user, ip_address=self._IP) is False

    def test_locked_after_threshold(self, staff_user):
        from core.services.security import LOCKOUT_THRESHOLD, is_locked

        for _ in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user)
        assert is_locked(staff_user, ip_address=self._IP) is True

    def test_not_locked_after_unlock(self, staff_user, admin_user):
        from core.services.security import LOCKOUT_THRESHOLD, is_locked, unlock

        for _ in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user)
        assert is_locked(staff_user, ip_address=self._IP) is True
        unlock(staff_user, unlocked_by=admin_user)
        assert is_locked(staff_user, ip_address=self._IP) is False

    def test_unlock_only_affects_prior_failures(self, staff_user, admin_user):
        from core.services.security import LOCKOUT_THRESHOLD, is_locked, unlock

        for _ in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user)
        unlock(staff_user, unlocked_by=admin_user)
        # Neue Fehlversuche nach Unlock zählen wieder bis zum Threshold.
        for _ in range(LOCKOUT_THRESHOLD - 1):
            self._failed(staff_user)
        assert is_locked(staff_user, ip_address=self._IP) is False
        self._failed(staff_user)
        assert is_locked(staff_user, ip_address=self._IP) is True

    def test_old_failures_outside_window_ignored(self, staff_user):
        from datetime import timedelta
        from unittest.mock import patch

        from django.utils import timezone

        from core.services.security import LOCKOUT_THRESHOLD, LOCKOUT_WINDOW, is_locked, login_lockout

        for _ in range(LOCKOUT_THRESHOLD + 2):
            self._failed(staff_user)
        # Fenster in die Zukunft verschieben → alle bisherigen Fehlversuche
        # fallen aus dem Tracking-Fenster. AuditLog-Timestamps sind append-only
        # (DB-Trigger), daher verschieben wir NOW() statt der Entries.
        future = timezone.now() + LOCKOUT_WINDOW + timedelta(minutes=5)
        with patch.object(login_lockout, "timezone") as mock_tz:
            mock_tz.now.return_value = future
            assert is_locked(staff_user, ip_address=self._IP) is False

    def test_none_user_is_not_locked(self, db):
        from core.services.security import is_locked

        assert is_locked(None) is False

    def test_lockout_is_per_user(self, staff_user, lead_user):
        from core.services.security import LOCKOUT_THRESHOLD, is_locked

        for _ in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user)
        assert is_locked(staff_user, ip_address=self._IP) is True
        assert is_locked(lead_user, ip_address=self._IP) is False

    # --- N9 (Refs #1446): Lockout je Quell-IP statt global je Username ---

    def test_failures_from_other_ip_do_not_lock_victims_login(self, staff_user):
        """Refs #1446: Falschpasswörter von einer Angreifer-IP dürfen den Login
        des Opfers von dessen EIGENER IP nicht sperren — der Lockout zählt je
        Quell-IP, nicht global je Username (sonst gezielter Verfügbarkeits-DoS
        gegen bekannte Usernamen)."""
        from core.services.security import LOCKOUT_THRESHOLD, is_locked

        for _ in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user, ip_address="198.51.100.9")  # Angreifer-IP
        # Prüfung aus Sicht des Opfer-Logins (eigene IP): NICHT gesperrt.
        assert is_locked(staff_user, ip_address="203.0.113.5") is False

    def test_failures_from_same_ip_still_lock(self, staff_user):
        """Refs #1446: Klassischer Single-Source-Bruteforce (10× von derselben
        IP) sperrt dieses (User, IP)-Paar weiterhin — Kern-Schutz bleibt."""
        from core.services.security import LOCKOUT_THRESHOLD, is_locked

        for _ in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user, ip_address="198.51.100.9")
        assert is_locked(staff_user, ip_address="198.51.100.9") is True

    def test_lockout_without_ip_context_counts_all(self, staff_user):
        """Refs #1446: Ohne IP-Kontext (Alt-Aufrufer / Admin-Anzeige) zählt der
        Lockout konservativ ALLE Fehlversuche quer über alle Quell-IPs — das
        Legacy-Verhalten bleibt erhalten. Pro Einzel-IP liegt die Zahl unter
        dem Threshold, sodass die IP-scoped-Prüfung nicht greift."""
        from core.services.security import LOCKOUT_THRESHOLD, is_locked

        for i in range(LOCKOUT_THRESHOLD):
            self._failed(staff_user, ip_address=f"198.51.100.{i % 2}")
        assert is_locked(staff_user) is True  # ohne IP → alle zählen
        assert is_locked(staff_user, ip_address="198.51.100.0") is False  # nur 5 < Threshold


@pytest.mark.django_db
class TestLoginLockoutIntegration:
    """Korrektes Passwort wird bei gesperrtem Account abgewiesen."""

    def test_correct_password_blocked_when_locked(self, client, staff_user):
        from core.services.security import LOCKOUT_THRESHOLD

        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(
                facility=staff_user.facility,
                user=staff_user,
                action=AuditLog.Action.LOGIN_FAILED,
                # Refs #1446: Same-IP-Sperre — 127.0.0.1 ist die Client-IP des
                # Test-Clients (REMOTE_ADDR ohne XFF-Header), sodass der jetzt
                # IP-scoped Lockout auch den Test-Login-POST greift.
                ip_address="127.0.0.1",
                detail={"username": staff_user.username},
            )
        response = client.post(
            "/login/",
            {"username": "teststaff", "password": "testpass123"},
        )
        # Kein Redirect → Form wird mit Fehler erneut gerendert.
        assert response.status_code == 200
        assert response.wsgi_request.user.is_anonymous, "User darf nicht eingeloggt sein"
        # Eigener AuditLog-Eintrag mit reason=locked.
        locked_entry = AuditLog.objects.filter(
            user=staff_user,
            action=AuditLog.Action.LOGIN_FAILED,
            detail__reason="locked",
        ).first()
        assert locked_entry is not None

    def test_correct_password_works_after_unlock(self, client, staff_user, admin_user):
        from core.services.security import LOCKOUT_THRESHOLD, unlock

        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(
                facility=staff_user.facility,
                user=staff_user,
                action=AuditLog.Action.LOGIN_FAILED,
                ip_address="127.0.0.1",  # Refs #1446: Client-IP des Test-Clients
                detail={"username": staff_user.username},
            )
        unlock(staff_user, unlocked_by=admin_user)
        response = client.post(
            "/login/",
            {"username": "teststaff", "password": "testpass123"},
        )
        assert response.status_code == 302
        assert response.url == "/"

    def test_attacker_ip_failures_do_not_block_victim_own_ip_login(self, client, staff_user):
        """Refs #1446 (End-to-End): Ein Angreifer feuert von SEINER IP
        LOCKOUT_THRESHOLD Fehlversuche gegen einen bekannten Usernamen ab; das
        Opfer muss sich anschließend von der EIGENEN IP mit korrektem Passwort
        weiterhin einloggen können.

        Aufbau der Angreifer-Fehlversuche via ORM (Angreifer-IP), nur der
        entscheidende Opfer-Login wird real gepostet. Der Django-Test-Client
        setzt ohne ``X-Forwarded-For`` die Client-IP aus ``REMOTE_ADDR``
        (get_client_ip fällt bei TRUSTED_PROXY_HOPS≥1 ohne XFF darauf zurück).
        Ratelimit ist in Test-Settings aus → ein einzelner POST trifft das
        10/h-Username-Limit nicht.
        """
        from core.services.security import LOCKOUT_THRESHOLD

        for _ in range(LOCKOUT_THRESHOLD):
            AuditLog.objects.create(
                facility=staff_user.facility,
                user=staff_user,
                action=AuditLog.Action.LOGIN_FAILED,
                ip_address="198.51.100.9",  # Angreifer-IP
                detail={"username": staff_user.username},
            )
        response = client.post(
            "/login/",
            {"username": "teststaff", "password": "testpass123"},
            REMOTE_ADDR="203.0.113.5",  # Opfer-IP (≠ Angreifer)
        )
        assert response.status_code == 302, "Opfer muss sich von eigener IP einloggen können"
        assert response.url == "/"
        assert not response.wsgi_request.user.is_anonymous


@pytest.mark.django_db
class TestPasswordResetAuditHash:
    """Refs #791 (C-23): Reset-Anfragen schreiben HMAC-Hash, keinen Klartext."""

    def test_existing_user_email_logged_as_hash(self, client, staff_user):
        from core.services.audit import hmac_hash_email

        staff_user.email = "miriam@example.org"
        staff_user.save(update_fields=["email"])
        response = client.post(
            "/password-reset/",
            {"email": "miriam@example.org"},
            REMOTE_ADDR="10.55.55.10",
        )
        assert response.status_code in (200, 302), response.status_code
        entry = AuditLog.objects.filter(action=AuditLog.Action.PASSWORD_RESET_REQUESTED).latest("timestamp")
        assert "email" not in entry.detail, (
            f"Klartext-E-Mail darf nicht im AuditLog stehen, gemessen: {entry.detail}. Refs #791."
        )
        assert entry.detail.get("email_hash") == hmac_hash_email("miriam@example.org")

    def test_unknown_email_logged_as_hash_only(self, client, db):
        response = client.post(
            "/password-reset/",
            {"email": "tippfehler@nirgendwo.example"},
            REMOTE_ADDR="10.55.55.11",
        )
        assert response.status_code in (200, 302)
        entry = AuditLog.objects.filter(action=AuditLog.Action.PASSWORD_RESET_REQUESTED).latest("timestamp")
        assert "email" not in entry.detail
        # Kein Match → user/target leer, aber Hash trotzdem da fuer Forensik.
        assert entry.user is None
        assert isinstance(entry.detail.get("email_hash"), str)
        assert len(entry.detail["email_hash"]) == 64  # Hex-SHA256

    def test_shared_address_names_no_account(self, client, staff_user, second_facility_user):
        """An address of several active accounts is audited like an unknown one."""
        from core.services.audit import hmac_hash_email

        for user in (staff_user, second_facility_user):
            user.email = "shared@example.org"
            user.save(update_fields=["email"])
        response = client.post(
            "/password-reset/",
            {"email": "shared@example.org"},
            REMOTE_ADDR="10.55.55.12",
        )
        assert response.status_code in (200, 302)
        entry = AuditLog.objects.filter(action=AuditLog.Action.PASSWORD_RESET_REQUESTED).latest("timestamp")
        assert entry.user is None
        assert entry.facility is None
        assert entry.target_type == ""
        assert entry.target_id == ""
        assert entry.detail.get("email_hash") == hmac_hash_email("shared@example.org")

    def test_address_in_other_case_still_names_the_account(self, client, staff_user):
        staff_user.email = "miriam@example.org"
        staff_user.save(update_fields=["email"])

        client.post("/password-reset/", {"email": "Miriam@Example.ORG"}, REMOTE_ADDR="10.55.55.13")

        entry = AuditLog.objects.filter(action=AuditLog.Action.PASSWORD_RESET_REQUESTED).latest("timestamp")
        assert entry.user == staff_user

    def test_lookalike_address_names_no_account(self, client, staff_user, monkeypatch):
        """Django sends no reset mail for an address that only collides under
        ``UPPER()``; the audit row must not name that account either."""
        from django.core import mail

        from tests.test_lockout_recovery import LOOKALIKE_ADDRESS, AccountLookupStub

        staff_user.email = "jane@caritas.de"
        staff_user.save(update_fields=["email"])
        lookup = AccountLookupStub([staff_user])
        monkeypatch.setattr("core.views.auth.User", lookup)

        response = client.post("/password-reset/", {"email": LOOKALIKE_ADDRESS}, REMOTE_ADDR="10.55.55.14")

        assert lookup.lookups == [{"email__iexact": LOOKALIKE_ADDRESS, "is_active": True}]
        assert response.status_code == 302
        assert mail.outbox == []
        entry = AuditLog.objects.filter(action=AuditLog.Action.PASSWORD_RESET_REQUESTED).latest("timestamp")
        assert entry.user is None
        assert (entry.target_type, entry.target_id) == ("", "")

    def test_hash_is_stable_across_case_and_whitespace(self):
        from core.services.audit import hmac_hash_email

        assert hmac_hash_email("Alice@Example.org") == hmac_hash_email("alice@example.org ")
        assert hmac_hash_email("") == ""


class TestPasswordMinLengthValidator:
    """Refs #789: Mindestlaenge 12 Zeichen (BSI/NIST-Aligned)."""

    @pytest.mark.parametrize("password", ["abcDEF1234!", "12345678901"])
    def test_short_passwords_rejected(self, password):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        with pytest.raises(DjangoValidationError) as excinfo:
            validate_password(password)
        # Mindestens eine der Validation-Errors muss von der Mindestlaenge stammen.
        assert any("12" in str(msg) or "lang" in str(msg).lower() for msg in excinfo.value.messages), (
            f"Erwartete Mindestlaengen-Fehlermeldung, gemessen: {excinfo.value.messages}"
        )

    def test_twelve_char_password_passes_length_check(self):
        from django.contrib.auth.password_validation import validate_password
        from django.core.exceptions import ValidationError as DjangoValidationError

        # Wir testen nur, dass die Mindestlaenge >= 12 nicht greift; andere
        # Validatoren (CommonPassword, Numeric) duerfen weiterhin ablehnen.
        try:
            validate_password("Korrekt-Pferd-Batterie-Heftklammer-12")
        except DjangoValidationError as exc:
            assert not any("12" in str(m) or "lang" in str(m).lower() for m in exc.messages), (
                f"12+-Zeichen-PW darf nicht an MinimumLengthValidator scheitern: {exc.messages}"
            )


@pytest.mark.django_db
class TestPasswordResetConfirmClearsForcedChange:
    """Refs #1969: Ein abgeschlossener Self-Service-Reset loest den Zwangswechsel auf.

    Der Reset ist derselbe Vertrauensanker, der schon den Lockout aufhebt
    (Refs #869): gueltiges Token = bewiesene E-Mail-Kontrolle, und das neue
    Passwort hat der Nutzer selbst gewaehlt. Ein Zwangswechsel unmittelbar
    danach verlangt genau dieses Passwort ein zweites Mal zu ersetzen.
    """

    def _reset_url(self, user):
        from django.contrib.auth.tokens import default_token_generator
        from django.urls import reverse
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        return reverse(
            "password_reset_confirm",
            kwargs={
                "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
                "token": default_token_generator.make_token(user),
            },
        )

    def test_reset_confirm_clears_must_change_password(self, client, staff_user):
        staff_user.email = "staff@example.org"
        staff_user.must_change_password = True
        staff_user.save(update_fields=["email", "must_change_password"])

        response = client.get(self._reset_url(staff_user), follow=True)
        assert response.status_code == 200

        new_password = "Reset-Chos3n!Pwd"
        response = client.post(
            response.redirect_chain[-1][0],
            {"new_password1": new_password, "new_password2": new_password},
            follow=True,
        )
        assert response.status_code == 200

        staff_user.refresh_from_db()
        assert staff_user.must_change_password is False

        assert client.login(username=staff_user.username, password=new_password) is True
        home = client.get("/")
        assert home.status_code == 200, f"Erster Request nach dem Login wurde umgeleitet: {home.get('Location', '')}"

    def test_reset_confirm_clears_sudo_and_writes_audit(self, client, staff_user):
        """Refs #1965: Reset und Wechsel teilen jetzt dieselben Nebenwirkungen.

        Das Sudo-Fenster fehlte im Reset-Pfad — praktisch folgenlos, weil das
        Fenster in der Session liegt und die Session am Auth-Hash stirbt, aber
        genau diese Vollstaendigkeit haing damit an einem Zufall statt an einer
        Regel. Die Rechenschaftszeile fehlte in beiden Pfaden.
        """
        from core.services.security import SUDO_SESSION_KEY

        staff_user.email = "staff@example.org"
        staff_user.save(update_fields=["email"])
        session = client.session
        session[SUDO_SESSION_KEY] = int(time.time()) + 900
        session.save()

        response = client.get(self._reset_url(staff_user), follow=True)
        new_password = "Reset-Chos3n!Pwd"
        response = client.post(
            response.redirect_chain[-1][0],
            {"new_password1": new_password, "new_password2": new_password},
            follow=True,
        )
        assert response.status_code == 200

        assert SUDO_SESSION_KEY not in client.session
        eintrag = AuditLog.objects.filter(
            action=AuditLog.Action.CREDENTIALS_REVOKED,
            target_id=str(staff_user.pk),
        ).get()
        assert eintrag.detail["reason"] == "password_reset"
