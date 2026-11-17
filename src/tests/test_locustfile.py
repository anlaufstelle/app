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
    url: str = "http://testserver/login/"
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


def test_authenticated_request_marks_login_redirect_as_failure() -> None:
    response = FakeResponse("login", url="http://testserver/login/")
    client = FakeClient(FakeResponse(""), authenticated_response=response)
    user = object.__new__(locustfile.AuthenticatedUser)
    user.client = client
    user.host = "http://testserver"

    user._get_authenticated("/clients/", name="/clients/")

    assert response.failure_messages == ["authenticated request was redirected to login"]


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
