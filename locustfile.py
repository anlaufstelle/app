"""Last-Test-Profile fuer Anlaufstelle (Refs #825 / C-58).

Benutzung lokal:

    .venv/bin/pip install locust
    .venv/bin/python src/manage.py seed --scale large
    .venv/bin/python src/manage.py runserver 0.0.0.0:8000
    .venv/bin/locust -f locustfile.py --host=http://localhost:8000

In der Web-UI (http://localhost:8089) Anzahl Users + Spawn-Rate setzen
und das Szenario starten. Im Nightly-Lauf wird Locust headless mit
``--users``, ``--spawn-rate``, ``--run-time`` und ``--csv``-Output
aufgerufen — siehe ``.github/workflows/perf-nightly.yml``.

Performance-Budgets (95-Perzentil) sind in
:file:`docs/performance-budgets.md` dokumentiert; der Nightly-Workflow
parst die Locust-CSV und scheitert bei Overrun.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from urllib.parse import urlsplit

from locust import HttpUser, between, task

# Seed-Default aus core/management/commands/seed.py — bleibt mit der Doku
# konsistent (siehe CONTRIBUTING.md "Seed-Daten laden").
STAFF_USERNAME = "miriam"
LEAD_USERNAME = "emma"
SEED_PASSWORD = "anlaufstelle2026"  # noqa: S105 — public Seed-Passwort


CSRF_RE = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


def login_user(user: HttpUser, username: str, password: str) -> None:
    """Log in and fail loudly when the response is not an authenticated page."""
    login_page = user.client.get("/login/")
    match = CSRF_RE.search(login_page.text)
    if not match:
        raise RuntimeError("CSRF token missing from login page")

    response = user.client.post(
        "/login/",
        data={
            "csrfmiddlewaretoken": match.group(1),
            "username": username,
            "password": password,
        },
        headers={"Referer": f"{user.host}/login/"},
    )
    if urlsplit(response.url).path.rstrip("/") == "/login":
        raise RuntimeError(f"login failed for {username}")


class AuthenticatedUser(HttpUser):
    """Shared login and response validation for authenticated profiles."""

    abstract = True

    def _get_authenticated(self, path: str, *, content_type: str | None = None, **kwargs: object) -> None:
        with self.client.get(path, catch_response=True, **kwargs) as response:
            if urlsplit(response.url).path.rstrip("/") == "/login":
                response.failure("authenticated request was redirected to login")
            elif content_type and response.headers.get("Content-Type", "").split(";", 1)[0] != content_type:
                response.failure(f"expected {content_type}")


class StaffUser(AuthenticatedUser):
    """Realistic staff user: login, dashboard, list views, search."""

    wait_time = between(1, 3)

    def on_start(self):
        login_user(self, STAFF_USERNAME, SEED_PASSWORD)
        from scripts.benchmark_field_filters import CASE_TYPE_ID, EVENT_TYPE_ID, PERSON_TYPE_ID

        response = self.client.get("/events/", name="/events/ setup")
        prepared = str(EVENT_TYPE_ID) in response.text
        self.field_filter_event_type = str(EVENT_TYPE_ID) if prepared else None
        self.field_filter_case_type = str(CASE_TYPE_ID) if prepared else None
        people = self.client.get("/clients/", name="/clients/ setup")
        self.field_filter_person_type = str(PERSON_TYPE_ID) if str(PERSON_TYPE_ID) in people.text else None

    # Locust prefixt das HTTP-Verb automatisch — ``name=`` darf nur den
    # Pfad enthalten, sonst entsteht "GET GET /xyz" im Stats-CSV.
    @task(5)
    def zeitstrom(self):
        self._get_authenticated("/", name="/zeitstrom")

    @task(3)
    def client_list(self):
        self._get_authenticated("/clients/", name="/clients/")

    @task(3)
    def case_list(self):
        self._get_authenticated("/cases/", name="/cases/")

    @task(3)
    def contact_list(self):
        self._get_authenticated("/events/", name="/events/")

    @task
    def contact_field_filters(self):
        if self.field_filter_event_type:
            self._get_authenticated(
                f"/events/?doc_type={self.field_filter_event_type}&f.perf-bool=1", name="/events/ field filters"
            )

    @task
    def contact_active_bans(self):
        self._get_authenticated("/events/?active_bans=1", name="/events/ active bans")

    @task
    def case_field_filters(self):
        if self.field_filter_case_type:
            self._get_authenticated(
                f"/cases/?doc_type={self.field_filter_case_type}&f.perf-zahl.min=40", name="/cases/ field filters"
            )

    @task
    def case_contact_filters(self):
        if self.field_filter_event_type:
            self._get_authenticated(
                f"/cases/?e.doc_type={self.field_filter_event_type}&e.f.perf-bool=1", name="/cases/ contact entries"
            )

    @task
    def person_field_filters(self):
        if self.field_filter_person_type:
            self._get_authenticated(
                f"/clients/?doc_type={self.field_filter_person_type}&f.perf-bool=1", name="/clients/ field filters"
            )

    @task
    def person_contact_filters(self):
        if self.field_filter_event_type:
            self._get_authenticated(
                f"/clients/?e.doc_type={self.field_filter_event_type}&e.f.perf-bool=1", name="/clients/ contact entries"
            )

    @task
    def person_active_bans(self):
        self._get_authenticated("/clients/?active_bans=1", name="/clients/ active bans")

    @task(2)
    def workitem_inbox(self):
        self._get_authenticated("/workitems/", name="/workitems/")

    @task(2)
    def search(self):
        self._get_authenticated("/search/?q=Kontakt", name="/search?q=Kontakt")


class HeavyExportUser(AuthenticatedUser):
    """Lower-frequency user that hits the slow paths (PDF export, Sachbericht)."""

    wait_time = between(10, 30)

    def on_start(self):
        login_user(self, LEAD_USERNAME, SEED_PASSWORD)

    @task
    def pdf_export(self):
        today = date.today()
        self._get_authenticated(
            "/statistics/reports/export/",
            name="/statistics/reports/export/ (PDF)",
            content_type="application/pdf",
            params={
                "backend": "sample-report-1",
                "format": "pdf",
                "date_from": (today - timedelta(days=30)).isoformat(),
                "date_to": today.isoformat(),
            },
        )

    @task
    def csv_export(self):
        self._get_authenticated(
            "/statistics/export/csv/?date_from=2026-01-01&date_to=2026-06-30",
            name="/statistics/export/csv",
        )

    @task
    def statistics(self):
        self._get_authenticated("/statistics/?zeitraum=letzte30", name="/statistics")


def _read_budgets(path: str = "docs/performance-budgets.json") -> dict[str, float]:
    """Helper fuer Nightly-CI — liest die Budgets aus der JSON-Tabelle."""
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)
