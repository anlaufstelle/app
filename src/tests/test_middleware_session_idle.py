"""Tests fuer SessionIdleRefreshMiddleware (Refs #1858, #1868).

Die Middleware traegt zwei Mechanismen: das absolute Sitzungs-Maximum ab
Login (#1868, ``TestSessionAbsoluteCap*``) und das Inaktivitaets-Fenster
(#1858, ``TestSessionIdleRefresh*``). Beide Kopfteile unten beschreiben das
Inaktivitaets-Fenster; das Cap laeuft davor und ohne dessen Ausnahmen.

Mit ``SESSION_SAVE_EVERY_REQUEST = False`` (Refs #733) verlaengerte bisher
nichts im Request-Pfad das Session-Fenster — der Timeout wirkte ABSOLUT ab
Login statt nach Inaktivitaet. Die Middleware erneuert das Fenster bei
authentifizierter Aktivitaet, aber hoechstens einmal je
``RENEWAL_FRACTION``-Anteil der konfigurierten Laufzeit, damit die
Write-Amplifikation aus #733 nicht zurueckkommt.

Mechanik-Detail: ``session.get_expiry_age()`` liefert bei int-basiertem
``_session_expiry`` (Login setzt ``set_expiry(<facility-timeout>)``) die
KONFIGURIERTE Laufzeit, nicht die Restlaufzeit — die Restlaufzeit steht nur
in ``django_session.expire_date``. Deshalb fuehrt die Middleware einen
eigenen Erneuerungs-Zeitstempel in der Session.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.db import InterfaceError, OperationalError
from django.http import HttpResponse
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from core.middleware.session_idle import (
    ABSOLUTE_DEADLINE_KEY,
    LAST_RENEWAL_KEY,
    RENEWAL_FRACTION,
    ZEITSTROM_WATCH_FOLLOWUP_PATHS,
    ZEITSTROM_WATCH_PATH,
    SessionIdleRefreshMiddleware,
)
from core.models import AuditLog
from core.models.settings import DEFAULT_SESSION_ABSOLUTE_HOURS

WINDOW = 1800  # Seed-Default: 30 Minuten

# Refs #1868: Deadline weit in der Zukunft — der Default fuer alle Tests, die
# das Inaktivitaets-Fenster (nicht das absolute Maximum) pruefen.
FAR_FUTURE = 12 * 3600

NAV_BADGES_PATH = "/partials/navigation/badges/"
SCRIPT_PREFIX = "/sub"

# Headers of the start page's ban poll (ban_watch.html); htmx adds HX-Request.
BAN_WATCH_HEADERS = {
    "HX-Request": "true",
    "X-Dashboard-Bans-Revision": "stale",
    "X-Dashboard-Layout-Revision": "stale",
}
TIMELINE_TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "core" / "zeitstrom" / "index.html"


def _make_middleware():
    return SessionIdleRefreshMiddleware(lambda r: HttpResponse("ok"))


def _request_with_session(
    user,
    *,
    expiry=WINDOW,
    renewed_ago=None,
    headers=None,
    deadline_in=FAR_FUTURE,
    path="/clients/",
    script_name="",
    method="get",
    data=None,
):
    """RequestFactory-Request mit frischer (ungespeicherter) DB-Session.

    ``renewed_ago=None`` laesst den Erneuerungs-Zeitstempel weg
    (Alt-Session von vor dem Deploy), sonst liegt er ``renewed_ago``
    Sekunden in der Vergangenheit.

    ``deadline_in`` stempelt das absolute Sitzungs-Maximum (Refs #1868) so
    viele Sekunden in die Zukunft; ``None`` laesst den Schluessel weg
    (Alt-Session / ``force_login``), negative Werte legen ihn in die
    Vergangenheit.

    ``script_name`` simulates an installation below a URL prefix: ``path``
    stays the routed ``PATH_INFO`` while ``request.path`` gains the prefix.

    ``method`` and ``data`` build a request of another HTTP method, e.g. the
    POST of a form on the same page.
    """
    build = getattr(RequestFactory(), method)
    request = build(path, data=data, headers=headers or {}, SCRIPT_NAME=script_name)
    request.user = user
    session = SessionStore()
    session.set_expiry(expiry)
    if renewed_ago is not None:
        session[LAST_RENEWAL_KEY] = timezone.now().timestamp() - renewed_ago
    if deadline_in is not None:
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() + deadline_in
    session.modified = False
    request.session = session
    return request


class TestSessionIdleRefreshUnit:
    """Verhalten isoliert per RequestFactory — ohne DB."""

    def test_stale_stamp_renews_window(self, staff_user):
        """Liegt die letzte Erneuerung laenger als RENEWAL_FRACTION*Laufzeit
        zurueck, wird die Session als modified markiert (SessionMiddleware
        berechnet expire_date beim Speichern neu)."""
        request = _request_with_session(staff_user, renewed_ago=WINDOW * RENEWAL_FRACTION + 1)

        _make_middleware()(request)

        assert request.session.modified is True
        assert request.session[LAST_RENEWAL_KEY] == pytest.approx(timezone.now().timestamp(), abs=5)

    def test_fresh_stamp_skips_write(self, staff_user):
        """Innerhalb des Erneuerungs-Intervalls bleibt die Session unangetastet
        — genau das schuetzt vor der Write-Amplifikation aus #733."""
        request = _request_with_session(staff_user, renewed_ago=10)

        _make_middleware()(request)

        assert request.session.modified is False

    def test_missing_stamp_renews_window(self, staff_user):
        """Alt-Sessions ohne Zeitstempel (Bestand vor dem Deploy) werden beim
        naechsten Request einmalig erneuert und gestempelt."""
        request = _request_with_session(staff_user, renewed_ago=None)

        _make_middleware()(request)

        assert request.session.modified is True
        assert LAST_RENEWAL_KEY in request.session

    def test_threshold_scales_with_facility_window(self, staff_user):
        """Der Schwellwert haengt an der KONFIGURIERTEN Laufzeit
        (facility.settings.session_timeout_minutes via set_expiry), nicht an
        der globalen SESSION_COOKIE_AGE."""
        stale_for_default_but_fresh_for_long = WINDOW * RENEWAL_FRACTION + 1
        request = _request_with_session(staff_user, expiry=7200, renewed_ago=stale_for_default_but_fresh_for_long)

        _make_middleware()(request)

        assert request.session.modified is False

    def test_offline_replay_is_not_user_activity(self, staff_user):
        """Ein Offline-Queue-Replay (Hintergrund-Sync, ``X-Offline-Replay``)
        darf das Fenster nicht verlaengern."""
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            headers={"X-Offline-Replay": "1"},
        )

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize(
        "path",
        [
            "/api/v1/offline/revocations/",
            "/api/v1/offline/csrf/",
            "/api/v1/offline/bundle/facility/",
        ],
    )
    def test_offline_sync_api_is_not_user_activity(self, staff_user, path):
        """Die uebrigen Schritte der Sync-Sequenz (Widerrufsliste, CSRF-Refresh,
        Bundle-Revalidierung) laufen OHNE ``X-Offline-Replay`` und werden vom
        ``online``-Event ohne jede Nutzerinteraktion ausgeloest
        (sync-orchestrator.js) — ein flappendes WLAN darf die Sitzung nicht
        unbegrenzt offen halten. Ausschluss per Pfad-Praefix."""
        request = RequestFactory().get(path)
        request.user = staff_user
        session = SessionStore()
        session.set_expiry(WINDOW)
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() + FAR_FUTURE
        session.modified = False
        request.session = session

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize(
        ("path", "headers"),
        [
            (ZEITSTROM_WATCH_PATH, None),
            *[(path, {"X-Zeitstrom-Watch": "1"}) for path in sorted(ZEITSTROM_WATCH_FOLLOWUP_PATHS)],
        ],
    )
    def test_zeitstrom_watch_requests_are_not_user_activity(self, staff_user, path, headers):
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            path=path,
            headers=headers,
        )

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize(
        ("path", "headers"),
        [
            ("/partials/timeline/feed/", None),
            ("/clients/", {"X-Zeitstrom-Watch": "1"}),
        ],
    )
    def test_watch_exemption_requires_exact_path_and_header_contract(self, staff_user, path, headers):
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            path=path,
            headers=headers,
        )

        _make_middleware()(request)

        assert request.session.modified is True

    def test_nav_badge_refresh_is_not_user_activity(self, staff_user):
        request = _request_with_session(staff_user, renewed_ago=WINDOW, path=NAV_BADGES_PATH)

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize("script_name", ["", SCRIPT_PREFIX], ids=["root", "below-script-prefix"])
    def test_start_page_ban_poll_is_not_user_activity(self, staff_user, script_name):
        """The start page polls its ban list every 12 seconds and on window
        focus. An open start page nobody uses must still be logged out after
        the idle window instead of living until the absolute maximum."""
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            path=reverse("core:dashboard") + "?partial=bans",
            headers=BAN_WATCH_HEADERS,
            script_name=script_name,
        )

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize(
        ("method", "path", "headers", "data"),
        [
            ("get", "/start/", None, None),
            ("get", "/start/?partial=bans", None, None),
            ("get", "/start/?partial=feed", {"HX-Request": "true"}, None),
            ("post", "/start/", {"HX-Request": "true"}, {"ban_details": "show"}),
            ("post", "/start/?partial=bans", BAN_WATCH_HEADERS, {"ban_details": "show"}),
            ("get", "/?partial=bans", BAN_WATCH_HEADERS, None),
            ("get", "/clients/?partial=bans", BAN_WATCH_HEADERS, None),
        ],
        ids=[
            "page",
            "ban-partial-without-htmx-is-the-page",
            "feed-refresh-after-own-save",
            "ban-details-toggle",
            "post-with-poll-headers",
            "home-address",
            "other-page",
        ],
    )
    def test_start_page_use_still_renews(self, staff_user, method, path, headers, data):
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            path=path,
            headers=headers,
            method=method,
            data=data,
        )

        _make_middleware()(request)

        assert request.session.modified is True

    @pytest.mark.parametrize("url_name", ["core:zeitstrom_bans_partial", "core:handover_note"])
    def test_watch_ban_and_handover_note_followups_are_not_user_activity(self, staff_user, url_name):
        """The live watcher reloads the ban banner and the shift note when a
        colleague changes them; these follow-ups carry the watch header and
        happen without any input on this device."""
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            path=reverse(url_name),
            headers={"X-Zeitstrom-Watch": "1"},
        )

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize(
        ("method", "url_name", "data"),
        [
            ("get", "core:zeitstrom_bans_partial", None),
            ("get", "core:handover_note", None),
            ("post", "core:handover_note", {"note": "Handover note"}),
        ],
        ids=["bans-without-watch-header", "note-without-watch-header", "note-save"],
    )
    def test_ban_and_handover_note_requests_without_watch_header_renew(self, staff_user, method, url_name, data):
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            path=reverse(url_name),
            headers={"HX-Request": "true"},
            method=method,
            data=data,
        )

        _make_middleware()(request)

        assert request.session.modified is True

    def test_every_watch_followup_url_of_the_timeline_page_is_exempt(self):
        """The watcher fetches each ``data-*-url`` of its root element with the
        watch header. A follow-up added there without an exemption would let an
        open timeline or handover page keep the session alive."""
        followups = {
            name: reverse(url_name)
            for name, url_name in re.findall(
                r"data-([a-z-]+)-url=\"\{% url '([\w:]+)' %\}\"", TIMELINE_TEMPLATE.read_text(encoding="utf-8")
            )
            if name != "watch"
        }

        assert len(followups) >= 6
        assert {name: path for name, path in followups.items() if path not in ZEITSTROM_WATCH_FOLLOWUP_PATHS} == {}

    @pytest.mark.parametrize(
        ("path", "headers"),
        [
            (NAV_BADGES_PATH, None),
            ("/api/v1/offline/bundle/facility/", None),
            (ZEITSTROM_WATCH_PATH, None),
            ("/partials/timeline/feed/", {"X-Zeitstrom-Watch": "1"}),
        ],
        ids=["nav-badges", "offline-sync-api", "watch-endpoint", "watch-followup"],
    )
    def test_background_exemptions_match_the_routed_path_below_a_script_prefix(self, staff_user, path, headers):
        """Below ``SCRIPT_NAME`` the exemptions compare the routed path, not the
        prefixed ``request.path`` (Refs #2036)."""
        request = _request_with_session(
            staff_user, renewed_ago=WINDOW, path=path, headers=headers, script_name=SCRIPT_PREFIX
        )
        assert request.path == SCRIPT_PREFIX + path

        _make_middleware()(request)

        assert request.session.modified is False

    @pytest.mark.parametrize(
        ("path", "headers"),
        [
            ("/clients/", None),
            ("/partials/timeline/feed/", None),
            (SCRIPT_PREFIX + NAV_BADGES_PATH, None),
        ],
        ids=["page", "watch-followup-without-header", "prefix-inside-routed-path"],
    )
    def test_user_activity_below_a_script_prefix_still_renews(self, staff_user, path, headers):
        request = _request_with_session(
            staff_user, renewed_ago=WINDOW, path=path, headers=headers, script_name=SCRIPT_PREFIX
        )

        _make_middleware()(request)

        assert request.session.modified is True

    def test_anonymous_user_is_not_touched(self):
        request = _request_with_session(AnonymousUser(), renewed_ago=None)

        _make_middleware()(request)

        assert request.session.modified is False
        assert LAST_RENEWAL_KEY not in request.session

    def test_missing_user_attribute_is_no_op(self):
        """Ohne gelaufene AuthenticationMiddleware darf nichts crashen."""
        request = RequestFactory().get("/health/")

        response = _make_middleware()(request)

        assert response.status_code == 200


class TestSessionIdleRefreshIntegration:
    """End-to-End ueber den vollen Middleware-Stack (Test-Client + DB-Backend)."""

    def test_middleware_is_registered_after_authentication(self):
        mw = "core.middleware.session_idle.SessionIdleRefreshMiddleware"
        assert mw in settings.MIDDLEWARE
        assert settings.MIDDLEWARE.index(mw) > settings.MIDDLEWARE.index(
            "django.contrib.auth.middleware.AuthenticationMiddleware"
        )

    @pytest.mark.django_db
    def test_activity_extends_expire_date(self, client, staff_user):
        """Requests nach Ablauf des Erneuerungs-Intervalls schieben
        ``django_session.expire_date`` auf jetzt + konfigurierte Laufzeit."""
        client.force_login(staff_user)
        session = client.session
        session[LAST_RENEWAL_KEY] = timezone.now().timestamp() - (WINDOW * RENEWAL_FRACTION + 1)
        session.save()
        stale_expiry = Session.objects.get(session_key=session.session_key).expire_date

        response = client.get("/clients/")

        assert response.status_code == 200
        new_expiry = Session.objects.get(session_key=session.session_key).expire_date
        assert new_expiry > stale_expiry
        remaining = (new_expiry - timezone.now()).total_seconds()
        assert remaining == pytest.approx(settings.SESSION_COOKIE_AGE, abs=30)

    @pytest.mark.django_db
    def test_quiet_interval_does_not_write_session(self, client, staff_user):
        """Innerhalb des Erneuerungs-Intervalls bleibt expire_date exakt
        unveraendert — kein Session-Write pro Request (Refs #733)."""
        client.force_login(staff_user)
        session = client.session
        session[LAST_RENEWAL_KEY] = timezone.now().timestamp()
        # Refs #1868: ``force_login`` stempelt das absolute Maximum nicht (nur
        # der echte Login-View tut das) — ohne diesen Setup-Stempel schriebe
        # die Middleware einmalig den Grace-Stempel und der Test maesse ihn
        # statt der Erneuerungs-Drosselung.
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() + FAR_FUTURE
        session.save()
        expiry_before = Session.objects.get(session_key=session.session_key).expire_date

        response = client.get("/clients/")

        assert response.status_code == 200
        expiry_after = Session.objects.get(session_key=session.session_key).expire_date
        assert expiry_after == expiry_before

    @pytest.mark.django_db
    @pytest.mark.parametrize(
        ("query", "headers", "renews"),
        [
            ({"partial": "bans"}, {"HX-Request": "true"}, False),
            ({}, {}, True),
        ],
        ids=["ban-poll", "page-view"],
    )
    def test_start_page_ban_poll_keeps_expire_date(self, client, staff_user, query, headers, renews):
        client.force_login(staff_user)
        session = client.session
        session[LAST_RENEWAL_KEY] = timezone.now().timestamp() - (WINDOW * RENEWAL_FRACTION + 1)
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() + FAR_FUTURE
        session.save()
        expiry_before = Session.objects.get(session_key=session.session_key).expire_date

        response = client.get(reverse("core:dashboard"), query, headers=headers)

        assert response.status_code == 200
        expiry_after = Session.objects.get(session_key=session.session_key).expire_date
        assert (expiry_after > expiry_before) is renews
        assert expiry_after >= expiry_before


class TestSessionAbsoluteCap:
    """Absolutes Sitzungs-Maximum ab Login (Refs #1868).

    Das Inaktivitaets-Fenster aus #1858 kennt keine Obergrenze: eine Sitzung
    lebt, solange irgendetwas pingt. Das Cap friert beim Login eine Deadline
    in der Session ein (``ABSOLUTE_DEADLINE_KEY``); ab ihr beendet die
    Middleware die Sitzung, unabhaengig von jeder Aktivitaet.
    """

    def test_expired_deadline_ends_session_without_renewal(self, staff_user):
        """Ueberschritten -> Session geflusht, Request laeuft anonym weiter,
        und die Erneuerungs-Logik stempelt NICHTS mehr."""
        request = _request_with_session(staff_user, renewed_ago=WINDOW, deadline_in=-1)

        response = _make_middleware()(request)

        assert response.status_code == 200
        assert request.user.is_anonymous
        # Flush raeumt die ganze Session — insbesondere darf die Erneuerung
        # danach nicht doch noch gestempelt haben.
        assert LAST_RENEWAL_KEY not in request.session
        assert ABSOLUTE_DEADLINE_KEY not in request.session

    @pytest.mark.parametrize(
        ("headers", "path"),
        [
            ({"X-Offline-Replay": "1"}, "/clients/"),
            (None, "/api/v1/offline/bundle/facility/"),
        ],
        ids=["offline-replay-header", "offline-sync-api-path"],
    )
    def test_cap_ignores_the_background_sync_exemptions(self, staff_user, headers, path):
        """Die Ausnahmen des Inaktivitaets-Fensters gelten fuer das Cap NICHT.

        Hintergrund-Sync darf das Fenster nicht *verlaengern* — aber ein
        abgelaufenes absolutes Maximum muss die Sitzung auch dann beenden,
        wenn der Request ein Replay oder ein Sync-Aufruf ist. Sonst haette
        ein dauersyncendes Geraet ein Schlupfloch am Cap vorbei.
        """
        request = _request_with_session(staff_user, renewed_ago=WINDOW, deadline_in=-1, headers=headers, path=path)

        _make_middleware()(request)

        assert request.user.is_anonymous
        assert ABSOLUTE_DEADLINE_KEY not in request.session

    @pytest.mark.parametrize(
        ("headers", "path"),
        [
            (None, ZEITSTROM_WATCH_PATH),
            ({"X-Zeitstrom-Watch": "1"}, "/partials/timeline/feed/"),
            (None, NAV_BADGES_PATH),
        ],
        ids=["watch-endpoint", "watch-followup", "nav-badges"],
    )
    def test_cap_still_applies_to_watch_background_requests(self, staff_user, headers, path):
        request = _request_with_session(
            staff_user,
            renewed_ago=WINDOW,
            deadline_in=-1,
            headers=headers,
            path=path,
        )

        _make_middleware()(request)

        assert request.user.is_anonymous
        assert ABSOLUTE_DEADLINE_KEY not in request.session

    def test_future_deadline_leaves_renewal_untouched(self, staff_user):
        """Deadline in der Zukunft -> die bestehende Erneuerungs-Logik laeuft
        unveraendert weiter."""
        request = _request_with_session(staff_user, renewed_ago=WINDOW * RENEWAL_FRACTION + 1, deadline_in=FAR_FUTURE)
        deadline_before = request.session[ABSOLUTE_DEADLINE_KEY]

        _make_middleware()(request)

        assert request.user.is_authenticated
        assert request.session.modified is True
        assert request.session[LAST_RENEWAL_KEY] == pytest.approx(timezone.now().timestamp(), abs=5)
        # Die Erneuerung darf die Deadline NIE nachschieben — sonst waere das
        # Maximum wieder ein Sliding Window.
        assert request.session[ABSOLUTE_DEADLINE_KEY] == deadline_before

    def test_missing_deadline_gets_grace_stamp_instead_of_logout(self, staff_user):
        """Alt-Sessions (Bestand vor dem Deploy) und ``force_login`` tragen
        keine Deadline. Sie werden nicht sofort ausgeloggt, sondern bekommen
        einmalig den Default-Cap ab jetzt gestempelt."""
        request = _request_with_session(staff_user, renewed_ago=10, deadline_in=None)

        _make_middleware()(request)

        assert request.user.is_authenticated
        assert request.session.modified is True
        assert request.session[ABSOLUTE_DEADLINE_KEY] == pytest.approx(
            timezone.now().timestamp() + DEFAULT_SESSION_ABSOLUTE_HOURS * 3600, abs=5
        )

    def test_anonymous_request_is_not_stamped(self):
        request = _request_with_session(AnonymousUser(), renewed_ago=None, deadline_in=None)

        _make_middleware()(request)

        assert request.session.modified is False
        assert ABSOLUTE_DEADLINE_KEY not in request.session


@pytest.mark.django_db
class TestSessionAbsoluteCapIntegration:
    """Cap ueber den vollen Middleware-Stack (Refs #1868)."""

    def _expire(self, client, staff_user):
        client.force_login(staff_user)
        session = client.session
        session[ABSOLUTE_DEADLINE_KEY] = timezone.now().timestamp() - 1
        session.save()
        return session.session_key

    def test_expired_cap_redirects_to_login_and_deletes_session_row(self, client, staff_user):
        session_key = self._expire(client, staff_user)

        response = client.get("/clients/")

        assert response.status_code == 302
        assert response.url.startswith("/login/")
        assert not Session.objects.filter(session_key=session_key).exists()
        assert AuditLog.objects.filter(action=AuditLog.Action.LOGOUT, user=staff_user).exists()

    def test_expired_cap_gives_htmx_an_hx_redirect(self, client, staff_user):
        """Die Middleware antwortet NICHT selbst — der LoginRequiredMixin-302
        laeuft durch ``HtmxSessionMiddleware``, die ihn fuer HTMX in
        ``200 + HX-Redirect`` uebersetzt (sonst landete die Login-Seite im
        Partial-Swap)."""
        self._expire(client, staff_user)

        response = client.get("/clients/", headers={"HX-Request": "true"})

        assert response.status_code == 200
        assert response["HX-Redirect"].startswith("/login/")

    def test_expired_cap_gives_offline_replay_the_raw_302(self, client, staff_user):
        """Ein Offline-Replay traegt den eingefrorenen ``HX-Request``-Header,
        braucht aber den ROHEN 302: nur daran haelt der Queue-Klassifikator an,
        ohne die Zeile zu loeschen (ADR-030 §3, Refs #1419)."""
        self._expire(client, staff_user)

        response = client.get(
            "/clients/",
            headers={"HX-Request": "true", "X-Offline-Replay": "1"},
        )

        assert response.status_code == 302
        assert response["Location"].startswith("/login/")

    def test_expired_cap_gives_watch_json_401_and_deletes_session(self, client, staff_user):
        session_key = self._expire(client, staff_user)

        response = client.get(ZEITSTROM_WATCH_PATH, headers={"Accept": "application/json"})

        assert response.status_code == 401
        assert response["Content-Type"].startswith("application/json")
        assert response.json()["detail"] == "authentication_required"
        assert not Session.objects.filter(session_key=session_key).exists()
        assert AuditLog.objects.filter(action=AuditLog.Action.LOGOUT, user=staff_user).exists()

    def test_login_view_stamps_the_deadline(self, client, staff_user, settings_obj):
        """Der echte Login-Pfad stempelt die Deadline aus den Facility-Settings
        — ohne ihn griffe nur der Grace-Stempel der Middleware."""
        settings_obj.session_absolute_hours = 3
        settings_obj.save()
        staff_user.set_password("testpass123")
        staff_user.save()

        response = client.post(
            "/login/",
            {"username": staff_user.username, "password": "testpass123"},
        )

        assert response.status_code == 302
        assert client.session[ABSOLUTE_DEADLINE_KEY] == pytest.approx(timezone.now().timestamp() + 3 * 3600, abs=30)


@pytest.mark.django_db
class TestExpiredSessionDuringOutage:
    """Ending the session writes to the database (Refs #3341)."""

    @staticmethod
    def _call(staff_user, path, error):
        request = RequestFactory().get(path)
        request.user = staff_user
        request.session = {ABSOLUTE_DEADLINE_KEY: timezone.now().timestamp() - 1}

        def view(request):
            raise AssertionError("no view may run with an expired session")

        with patch("core.middleware.session_idle.logout", side_effect=error):
            return SessionIdleRefreshMiddleware(view)(request)

    @pytest.mark.parametrize("error_class", [OperationalError, InterfaceError])
    def test_health_probe_gets_public_outage_answer(self, staff_user, error_class):
        response = self._call(staff_user, "/health/", error_class("private connection details"))

        assert response.status_code == 503
        assert response.content == b'{"status": "error"}'

    @pytest.mark.parametrize(
        ("path", "error"),
        [("/start/", OperationalError("database unavailable")), ("/health/", TypeError("programming error"))],
    )
    def test_other_errors_and_pages_keep_failing(self, staff_user, path, error):
        with pytest.raises(type(error)):
            self._call(staff_user, path, error)
