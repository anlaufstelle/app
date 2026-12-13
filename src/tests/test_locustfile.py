"""Regression tests for the Locust authentication helpers."""

import sys
import types
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

try:
    import locustfile
except ModuleNotFoundError as error:
    if error.name != "locust":
        raise
    fake_locust = types.ModuleType("locust")

    class FakeHttpUser:
        pass

    fake_locust.HttpUser = FakeHttpUser
    fake_locust.between = lambda _minimum, _maximum: None

    def fake_task(*args, **_kwargs):
        if args and callable(args[0]):
            return args[0]
        return lambda function: function

    fake_locust.task = fake_task
    sys.modules["locust"] = fake_locust
    import locustfile


pytestmark = pytest.mark.architecture


@dataclass
class FakeResponse:
    text: str
    status_code: int = 200
    url: str | None = "http://testserver/login/"
    headers: dict[str, str] | None = None
    failure_messages: list[str] | None = None

    def __post_init__(self) -> None:
        if self.headers is None:
            self.headers = {}
        if self.failure_messages is None:
            self.failure_messages = []

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def failure(self, message: str) -> None:
        self.failure_messages.append(message)


class FakeClient:
    def __init__(
        self,
        login_response: FakeResponse,
        login_page: FakeResponse | None = None,
        authenticated_response: FakeResponse | None = None,
    ) -> None:
        self.login_response = login_response
        self.login_page = login_page or FakeResponse('name="csrfmiddlewaretoken" value="token"')
        self.authenticated_response = authenticated_response or FakeResponse("", url="http://testserver/")
        self.posts: list[dict[str, object]] = []
        self.requests: list[tuple[str, dict[str, object]]] = []

    def get(self, path: str, **kwargs: object) -> FakeResponse:
        if path == "/login/":
            return self.login_page
        self.requests.append((path, kwargs))
        return self.authenticated_response

    def post(self, path: str, **kwargs: object) -> FakeResponse:
        self.posts.append(kwargs)
        return self.login_response


def _user(client: FakeClient) -> SimpleNamespace:
    return SimpleNamespace(client=client, host="http://testserver")


def test_staff_login_rejects_a_failed_login_page() -> None:
    user = _user(FakeClient(FakeResponse('name="csrfmiddlewaretoken" value="token"')))

    with pytest.raises(RuntimeError, match="login"):
        locustfile.login_user(user, "miriam", "password")


def test_login_rejects_missing_csrf_token() -> None:
    client = FakeClient(
        FakeResponse("welcome", status_code=302, url="http://testserver/"),
        login_page=FakeResponse("login"),
    )

    with pytest.raises(RuntimeError, match="CSRF"):
        locustfile.login_user(_user(client), "miriam", "password")


def test_login_accepts_a_redirect_away_from_login() -> None:
    client = FakeClient(FakeResponse("", status_code=302, url="http://testserver/"))

    locustfile.login_user(_user(client), "miriam", "password")

    assert client.posts[0]["data"] == {
        "csrfmiddlewaretoken": "token",
        "username": "miriam",
        "password": "password",
    }


def test_login_rejects_a_transport_error_without_a_url() -> None:
    client = FakeClient(FakeResponse("", status_code=0, url=None))

    with pytest.raises(RuntimeError, match="login failed"):
        locustfile.login_user(_user(client), "miriam", "password")


def test_staff_user_uses_a_seeded_staff_account() -> None:
    assert locustfile.STAFF_USERNAME == "miriam"


def test_heavy_export_user_uses_a_seeded_lead_account() -> None:
    assert locustfile.LEAD_USERNAME == "emma"


def test_lead_user_measures_the_statistics_dashboard() -> None:
    client = FakeClient(FakeResponse(""))
    user = object.__new__(locustfile.HeavyExportUser)
    user.client = client
    user.host = "http://testserver"

    locustfile.HeavyExportUser.statistics(user)

    assert client.requests == [("/statistics/?zeitraum=letzte30", {"catch_response": True, "name": "/statistics"})]


@pytest.mark.parametrize(
    "method,path,name,request_options",
    [
        ("navigation_badges", "/partials/navigation/badges/", "/partials/navigation/badges/", {}),
        (
            "global_search_dropdown",
            "/partials/search/global/?q=Kontakt",
            "/partials/search/global/",
            {"headers": {"HX-Request": "true"}},
        ),
    ],
)
def test_staff_user_measures_authenticated_html_partials(method, path, name, request_options) -> None:
    response = FakeResponse("", url=f"http://testserver{path}", headers={"Content-Type": "text/html; charset=utf-8"})
    client = FakeClient(FakeResponse(""), authenticated_response=response)
    user = object.__new__(locustfile.StaffUser)
    user.client = client
    user.host = "http://testserver"

    getattr(locustfile.StaffUser, method)(user)

    assert client.requests == [(path, {"catch_response": True, "name": name, **request_options})]
    assert response.failure_messages == []


def test_authenticated_request_marks_login_redirect_as_failure() -> None:
    response = FakeResponse("login", url="http://testserver/login/")
    client = FakeClient(FakeResponse(""), authenticated_response=response)
    user = object.__new__(locustfile.AuthenticatedUser)
    user.client = client
    user.host = "http://testserver"

    user._get_authenticated("/clients/", name="/clients/")

    assert response.failure_messages == ["authenticated request was redirected to login"]


def test_authenticated_request_leaves_transport_errors_to_locust() -> None:
    response = FakeResponse("", status_code=0, url=None)
    client = FakeClient(FakeResponse(""), authenticated_response=response)
    user = object.__new__(locustfile.AuthenticatedUser)
    user.client = client
    user.host = "http://testserver"

    user._get_authenticated("/report.pdf", content_type="application/pdf", name="/report.pdf")

    assert response.failure_messages == []


def test_contacts_have_the_same_starting_budget_as_other_lists() -> None:
    assert locustfile._read_budgets()["/events/"] == 500


@pytest.mark.parametrize(
    "method,path,name",
    [
        ("contact_list", "/events/", "/events/"),
        ("contact_field_filters", "/events/?doc_type=event-type&f.perf-bool=1", "/events/ field filters"),
        ("contact_active_bans", "/events/?active_bans=1", "/events/ active bans"),
        ("case_field_filters", "/cases/?doc_type=case-type&f.perf-zahl.min=40", "/cases/ field filters"),
        ("case_contact_filters", "/cases/?e.doc_type=event-type&e.f.perf-bool=1", "/cases/ contact entries"),
    ],
)
def test_field_filter_load_tasks_use_distinct_names(method: str, path: str, name: str) -> None:
    client = FakeClient(FakeResponse(""))
    user = object.__new__(locustfile.StaffUser)
    user.client = client
    user.host = "http://testserver"
    user.field_filter_event_type = "event-type"
    user.field_filter_case_type = "case-type"
    getattr(locustfile.StaffUser, method)(user)
    assert client.requests == [(path, {"catch_response": True, "name": name})]


def test_field_filter_benchmark_rejects_nonisolated_databases_and_production() -> None:
    from scripts.benchmark_field_filters import allowed_database

    assert allowed_database("field_filter_perf", seed_allowed=True)
    assert not allowed_database("anlaufstelle", seed_allowed=True)
    assert not allowed_database("field_filter_perf", seed_allowed=False)


def test_field_filter_benchmark_data_has_all_filter_kinds_and_mixed_empty_forms() -> None:
    from datetime import date

    from scripts.benchmark_field_filters import _field_data

    assert _field_data(1, date(2026, 11, 16)) == {
        "perf-bool": False,
        "perf-auswahl": "b",
        "perf-mehrfach": ["a"],
        "perf-zahl": 1.5,
        "perf-datum": "2026-11-15",
    }
    for index, empty in [(0, None), (10, ""), (20, [])]:
        assert _field_data(index, date(2026, 11, 16))["perf-datum"] == empty
    assert "perf-datum" not in _field_data(30, date(2026, 11, 16))


@pytest.mark.django_db
def test_benchmark_preparation_preserves_ban_contact_stage(
    staff_user, client_qualified, client_identified, monkeypatch
):
    from scripts import benchmark_field_filters as benchmark

    from core.models import DocumentType, Event

    staff_user.username = "miriam"
    staff_user.save(update_fields=["username"])
    original = DocumentType.objects.create(
        facility=staff_user.facility,
        name="Hausverbot",
        system_type="ban",
        min_contact_stage="qualified",
    )
    # Existing test fixtures replace the seed; keep the real preparation at a tiny scale.
    monkeypatch.setattr("django.core.management.call_command", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(benchmark, "range", lambda *args: range(*args)[:2], raising=False)

    benchmark._prepare()

    ban_type = DocumentType.objects.get(pk=benchmark.BAN_TYPE_ID)
    assert ban_type.min_contact_stage == original.min_contact_stage
    assert Event.objects.filter(document_type=ban_type, client=client_qualified).exists()
    assert not Event.objects.filter(document_type=ban_type, client=client_identified).exists()


@pytest.mark.parametrize(
    "method,path,name",
    [
        ("person_field_filters", "/clients/?doc_type=person-type&f.perf-bool=1", "/clients/ field filters"),
        ("person_contact_filters", "/clients/?e.doc_type=event-type&e.f.perf-bool=1", "/clients/ contact entries"),
        ("person_active_bans", "/clients/?active_bans=1", "/clients/ active bans"),
    ],
)
def test_person_field_filter_load_tasks(method, path, name):
    client = FakeClient(FakeResponse(""))
    user = object.__new__(locustfile.StaffUser)
    user.client = client
    user.host = "http://testserver"
    user.field_filter_event_type = "event-type"
    user.field_filter_person_type = "person-type"
    getattr(locustfile.StaffUser, method)(user)
    assert client.requests == [(path, {"catch_response": True, "name": name})]


@pytest.mark.django_db
def test_benchmark_person_queryset_uses_person_type_and_field_constraints(facility, staff_user):
    from scripts.benchmark_field_filters import _queryset

    from core.models import Client, DocumentType, DocumentTypeField, FieldTemplate

    document_type = DocumentType.objects.create(facility=facility, name="Perf Person", entity_type="client")
    field = FieldTemplate.objects.create(facility=facility, name="Perf Bool", slug="perf-bool", field_type="boolean")
    DocumentTypeField.objects.create(document_type=document_type, field_template=field)
    expected = Client.objects.create(
        facility=facility,
        pseudonym="Ja",
        document_type=document_type,
        data_json={"perf-bool": True},
        contact_stage="qualified",
    )
    Client.objects.create(facility=facility, pseudonym="Nein", document_type=document_type, contact_stage="qualified")
    queryset = _queryset("/clients/", {"doc_type": str(document_type.pk), "f.perf-bool": "1"}, staff_user)
    assert queryset.model is Client
    assert list(queryset.values_list("pk", flat=True)) == [expected.pk]


@pytest.mark.django_db
@pytest.mark.parametrize("measure_only", [False, True])
def test_benchmark_measure_only_skips_setup_and_restores_scope(
    staff_user, sample_event, monkeypatch, capsys, measure_only
):
    import json

    from django.db import connection
    from django.utils import timezone
    from scripts import benchmark_field_filters as benchmark

    from core.models import Event, FieldTemplate
    from core.services.system import bans
    from core.signals.audit import _set_session_vars

    staff_user.username = "miriam"
    staff_user.save(update_fields=["username"])
    for slug, kind in [("perf-zahl", "number"), ("perf-datum", "date")]:
        FieldTemplate.objects.create(facility=staff_user.facility, name=slug, slug=slug, field_type=kind)
    prepared = []
    planned, requested = [], []

    def prepare():
        prepared.append(True)
        return staff_user, timezone.localdate()

    def assert_scope():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('app.current_facility_id'), current_setting('app.is_super_admin')")
            assert cursor.fetchone() == (str(staff_user.facility_id), "")

    def scoped_query(path, params, _user):
        assert_scope()
        planned.append((path, params))

    def explain(_queryset):
        assert_scope()
        return {"Execution Time": 1}, {"Execution Time": 2}

    class HttpClient:
        def force_login(self, _user):
            pass

        def get(self, path, params):
            requested.append((path, params))
            # Real requests clear the connection's facility scope on completion.
            _set_session_vars(None, is_super_admin=False)
            return SimpleNamespace(status_code=200)

    original_count = Event.objects.count

    def scoped_count():
        assert_scope()
        return original_count()

    def prohibit_setup_sql(execute, sql, params, many, context):
        if measure_only:
            assert sql.split()[0].upper() not in {"ANALYZE", "CREATE", "ALTER", "DROP"}
        return execute(sql, params, many, context)

    monkeypatch.setattr(benchmark, "_prepare", prepare)
    # The real guard is covered separately; this test uses the isolated pytest DB.
    monkeypatch.setattr(benchmark, "allowed_database", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(benchmark, "_queryset", scoped_query)
    monkeypatch.setattr(benchmark, "_explain", explain)
    monkeypatch.setattr(bans, "active_ban_event_ids", lambda _facility: assert_scope() or [])
    monkeypatch.setattr("django.test.Client", HttpClient)
    monkeypatch.setattr(Event.objects, "count", scoped_count)
    try:
        with connection.execute_wrapper(prohibit_setup_sql):
            benchmark.main(["--measure-only"] if measure_only else [])
        result = json.loads(capsys.readouterr().out)
        assert prepared == ([] if measure_only else [True])
        assert len(result["measurements"]) == 27
        assert {row["scenario"] for row in result["measurements"]} >= {
            "contacts_exclude_option",
            "contacts_exclude_type",
            "persons_without_contact",
            "cases_without_contact",
        }
        assert requested[::21] == planned
        assert {row["scenario"] for row in result["measurements"][-6:]} == {
            "contacts_order_time",
            "contacts_order_number",
            "contacts_order_date",
            "contacts_order_person_number",
            "persons_order_number",
            "cases_order_number",
        }
        assert result["events"] == 1
        assert result["rls_role"]["name"] == connection.settings_dict["USER"]
        assert isinstance(result["rls_role"]["superuser"], bool)
        assert isinstance(result["rls_role"]["bypassrls"], bool)
    finally:
        _set_session_vars(None, is_super_admin=False)


@pytest.mark.django_db
def test_benchmark_measure_only_keeps_the_isolated_database_guard():
    from scripts import benchmark_field_filters as benchmark

    with pytest.raises(SystemExit, match="POSTGRES_DB=field_filter_perf"):
        benchmark.main(["--measure-only"])


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path,entity,source",
    [
        ("/events/", "event", "own"),
        ("/events/", "event", "client"),
        ("/clients/", "client", "own"),
        ("/cases/", "case", "own"),
    ],
)
def test_benchmark_queryset_orders_numeric_values_before_page_slice(
    facility, staff_user, client_qualified, path, entity, source
):
    from django.utils import timezone
    from scripts.benchmark_field_filters import _queryset

    from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate

    document_type = DocumentType.objects.create(facility=facility, name="Ordered list", entity_type=entity)
    person_type = DocumentType.objects.create(facility=facility, name="Linked person", entity_type="client")
    field = FieldTemplate.objects.create(facility=facility, name="Perf Zahl", slug="perf-zahl", field_type="number")
    DocumentTypeField.objects.create(
        document_type=person_type if source == "client" else document_type, field_template=field
    )
    rows = []
    for index, value in enumerate([10, 2, 2, None]):
        data = {field.slug: value}
        if entity == "event":
            person = (
                Client.objects.create(
                    facility=facility, pseudonym=f"Linked {index}", document_type=person_type, data_json=data
                )
                if source == "client"
                else client_qualified
            )
            row = Event.objects.create(
                facility=facility,
                document_type=document_type,
                client=person,
                occurred_at=timezone.now(),
                data_json=data if source == "own" else {},
            )
        elif entity == "client":
            row = Client.objects.create(
                facility=facility, document_type=document_type, pseudonym=f"Person {index}", data_json=data
            )
        else:
            row = Case.objects.create(
                facility=facility,
                document_type=document_type,
                client=client_qualified,
                title=f"Case {index}",
                data_json=data,
            )
        rows.append(row)
    tied = sorted([rows[1].pk, rows[2].pk])
    for direction, expected in [("", [*tied, rows[0].pk, rows[3].pk]), ("-", [rows[0].pk, *tied, rows[3].pk])]:
        qs = _queryset(
            path, {"doc_type": str(document_type.pk), "sort": f"{direction}{source}:field:{field.pk}"}, staff_user
        )
        assert list(qs[:2].values_list("pk", flat=True)) == expected[:2]
        assert list(qs[2:].values_list("pk", flat=True)) == expected[2:]
    import json

    pending = [(json.loads(qs[:2].explain(analyze=True, format="json"))[0]["Plan"], False)]
    source_table = qs.model._meta.db_table if source == "own" else Client._meta.db_table
    source_scans = []
    while pending:
        node, repeated_subplan = pending.pop()
        repeated_subplan = repeated_subplan or ("Subplan Name" in node and node["Actual Loops"] > 1)
        if node.get("Relation Name") in (source_table, DocumentTypeField._meta.db_table):
            assert not repeated_subplan
        if node.get("Relation Name") == source_table:
            source_scans.append(node)
        pending.extend((child, repeated_subplan) for child in node.get("Plans", []))
    assert source_scans
    if source == "own":
        assert all(node["Actual Loops"] <= 1 for node in source_scans)


@pytest.mark.parametrize("content_type", ["application/pdf", "text/html; charset=utf-8"])
def test_pdf_export_uses_report_route_and_checks_response(content_type):
    from datetime import date, timedelta

    response = FakeResponse(
        "", url="http://testserver/statistics/reports/export/", headers={"Content-Type": content_type}
    )
    client = FakeClient(FakeResponse(""), authenticated_response=response)
    user = object.__new__(locustfile.HeavyExportUser)
    user.client = client

    user.pdf_export()

    today = date.today()
    assert client.requests == [
        (
            "/statistics/reports/export/",
            {
                "catch_response": True,
                "name": "/statistics/reports/export/ (PDF)",
                "params": {
                    "backend": "sample-report-1",
                    "format": "pdf",
                    "date_from": (today - timedelta(days=30)).isoformat(),
                    "date_to": today.isoformat(),
                },
            },
        )
    ]
    assert bool(response.failure_messages) is (content_type != "application/pdf")
    assert locustfile._read_budgets()["/statistics/reports/export/ (PDF)"] == 5000


def test_write_profile_checks_the_server_acknowledgement():
    response = FakeResponse("", url="http://testserver/events/new/")
    client = FakeClient(response)
    client.cookies = {"csrftoken": "session-csrf"}
    user = object.__new__(locustfile.StaffUser)
    user.client = client
    user.host = "http://testserver"

    assert user._create_record("/events/new/", {"document_type": "test-type"}) is None
    assert response.failure_messages == ["expected a confirmed write"]
    assert client.posts[0]["headers"]["X-CSRFToken"] == "session-csrf"
    assert client.posts[0]["allow_redirects"] is False


def test_status_profile_advances_only_after_a_confirmed_request():
    response = FakeResponse("", status_code=409, url="http://testserver/partials/workitems/item/status/")
    client = FakeClient(response)
    client.cookies = {"csrftoken": "session-csrf"}
    user = object.__new__(locustfile.StaffUser)
    user.client = client
    user.host = "http://testserver"
    user.write_fixture = {"workitem": "item"}
    user.workitem_status = "open"

    user.workitem_write()
    assert response.failure_messages == ["expected a successful task status change"]
    assert user.workitem_status == "open"

    response.status_code = 200
    user.workitem_write()
    assert user.workitem_status == "in_progress"


@pytest.fixture
def write_fixture(tmp_path, monkeypatch):
    path = tmp_path / "fixture.json"
    path.write_text('{"document_type":"demo-type","client":"demo-person"}')
    monkeypatch.setenv("ANLAUFSTELLE_PERF_WRITE_FIXTURE", str(path))


@pytest.mark.usefixtures("write_fixture")
@pytest.mark.parametrize(
    "host",
    [
        "https://crm.example",
        "http://localhost.evil.com",
        "http://localhost@evil.com",
        "http://127.0.0.2",
        "http://0.0.0.0",
        "localhost:8000",
        "127.0.0.1",
    ],
)
def test_write_fixture_is_refused_for_non_loopback_hosts(host):
    with pytest.raises(RuntimeError, match="loopback"):
        locustfile._synthetic_fixture(host)


@pytest.mark.usefixtures("write_fixture")
@pytest.mark.parametrize(
    "host", ["http://127.0.0.1:8000", "http://localhost:8000", "http://[::1]:8000", "http://LOCALHOST"]
)
def test_write_fixture_is_used_for_loopback_hosts(host):
    assert locustfile._synthetic_fixture(host)["client"] == "demo-person"
