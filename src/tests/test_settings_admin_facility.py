"""The settings page of the Django admin writes the settings of one facility only (Refs #3359).

The facility is the primary key of its settings. Two ways led to the settings of
another facility:

* the change form offered the facility. Choosing another one put its key on the
  row being edited, and the ``UPDATE`` went to the settings of that facility;
* a new object that already has its key is saved with an ``UPDATE`` first. New
  settings replaced those created since the add form was validated.

Every test compares all columns of both facilities, not only the edited one.
"""

import uuid

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.messages import get_messages
from django.db import IntegrityError, models, transaction
from django.test import Client as HttpClient
from django.urls import reverse

from core.models import AuditLog, DocumentType, Facility, Settings
from core.models.settings import DEFAULT_DOCUMENT_TYPE_FIELDS
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_admin_audit_completeness import form_data
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db

A = AuditLog.Action
ADD = "admin:core_settings_add"
TAKEN = "Es wurde nichts gespeichert: Diese Einrichtung hat bereits Einstellungen oder ist nicht mehr vorhanden."
TAKEN_IN_ENGLISH = "Nothing was saved: this facility already has settings or no longer exists."

_VALUES = {
    "facility_full_name": ("First facility", "Second facility"),
    "allowed_file_types": ("pdf", "pdf,jpg"),
    "quick_exit_url": ("https://example.org/first", "https://example.org/second"),
    # Accounts of the first facility sign in to the admin here, without a second factor.
    "mfa_enforced_facility_wide": (False, True),
}


def _create_settings(facility, number, *, document_types=False):
    """Settings whose every value differs between the facilities *number* 0 and 1."""
    values = {}
    for field in Settings._meta.concrete_fields:
        if field.name in ("facility", "updated_at"):
            continue
        if field.name in _VALUES:
            values[field.name] = _VALUES[field.name][number]
        elif isinstance(field, models.BooleanField):
            values[field.name] = number == 0
        elif isinstance(field, models.FloatField):
            values[field.name] = field.default + 0.1 * (number + 1)
        elif not field.is_relation:
            values[field.name] = (field.default if field.has_default() else 100) + number + 1
    if document_types:
        for entity_type, name in DEFAULT_DOCUMENT_TYPE_FIELDS.items():
            values[name] = DocumentType.objects.create(
                facility=facility, name=f"Default {entity_type}", entity_type=entity_type
            )
    return Settings.objects.create(facility=facility, **values)


def _stored(facility):
    """Every column of the settings of *facility*, or ``None``."""
    return Settings.objects.filter(pk=facility.pk).values().first()


def _change_path(facility):
    return reverse("admin:core_settings_change", args=[facility.pk])


def _facility_errors(response):
    assert response.status_code == 200
    return response.context["adminform"].form.errors.get("facility")


def _writes():
    """What the admin noted about settings, in the audit log and in Django's log."""
    audit = AuditLog.objects.filter(target_type="Settings").exclude(action=A.SYSTEM_VIEW)
    history = LogEntry.objects.filter(content_type__app_label="core", content_type__model="settings")
    return (
        list(audit.order_by("timestamp").values_list("facility", "action", "target_id")),
        list(history.values_list("object_id", flat=True)),
    )


@pytest.fixture
def first(facility):
    _create_settings(facility, 0)
    return facility


@pytest.fixture
def second(second_facility):
    """Only this one has default document types.

    With types of the first facility the form would be refused for the second
    one, and the test would not see that the other values are written there.
    """
    _create_settings(second_facility, 1, document_types=True)
    return second_facility


@pytest.fixture
def third(organization):
    """A facility without settings."""
    return Facility.objects.create(organization=organization, name="Third facility")


@pytest.fixture
def system_browser(client, super_admin_user):
    client.force_login(super_admin_user)
    return client


@pytest.fixture
def facility_browser(client, admin_user):
    client.force_login(admin_user)
    return client


def test_the_facilities_differ_in_every_setting(first, second):
    """Otherwise a value written to the other facility could go unnoticed."""
    one, other = _stored(first), _stored(second)

    assert [name for name in one if one[name] == other[name]] == []


class TestChangingSettings:
    def test_another_facility_in_the_request_changes_neither_of_the_others_values(self, system_browser, first, second):
        before, untouched = _stored(first), _stored(second)
        data = form_data(system_browser.get(_change_path(first)))

        response = system_browser.post(
            _change_path(first), data | {"facility": str(second.pk), "session_timeout_minutes": 47}
        )

        assert _stored(second) == untouched
        after = _stored(first)
        assert after.pop("updated_at") > before.pop("updated_at")
        assert after == before | {"session_timeout_minutes": 47}
        entry = AuditLog.objects.get(action=A.SETTINGS_CHANGE)
        assert (entry.facility, entry.target_id) == (first, str(first.pk))
        assert entry.detail == {
            "changed_fields": ["session_timeout_minutes"],
            "changes": {"session_timeout_minutes": {"old": before["session_timeout_minutes"], "new": 47}},
        }
        assert _writes() == ([(first.pk, A.SETTINGS_CHANGE, str(first.pk))], [str(first.pk)])
        assert response.status_code == 302
        [message] = [str(message) for message in get_messages(response.wsgi_request)]
        assert first.name in message
        assert second.name not in message

    @pytest.mark.parametrize("kind", ["with settings", "without settings", "unknown", "no key", "empty"])
    def test_the_facility_alone_changes_nothing(self, system_browser, first, second, third, kind):
        value = {
            "with settings": second.pk,
            "without settings": third.pk,
            "unknown": uuid.uuid4(),
            "no key": "facility",
            "empty": "",
        }[kind]
        before = {place: _stored(place) for place in (first, second, third)}
        data = form_data(system_browser.get(_change_path(first)))

        response = system_browser.post(_change_path(first), data | {"facility": str(value)})

        assert response.status_code == 302
        after = {place: _stored(place) for place in (first, second, third)}
        # Saving stamps the settings of the page, and only those.
        assert after[first].pop("updated_at") > before[first].pop("updated_at")
        assert after == before
        assert not AuditLog.objects.filter(action__in=[A.SETTINGS_CHANGE, A.CONFIG_CREATE]).exists()

    @pytest.mark.parametrize("other_has_settings", [True, False])
    def test_saving_as_new_writes_no_existing_settings(self, system_browser, first, second, third, other_has_settings):
        """A hand-made request reaches Django's "save as new" although the page does not offer it."""
        target = second if other_has_settings else first
        before = {place: _stored(place) for place in (first, second, third)}
        data = form_data(system_browser.get(_change_path(first)))

        response = system_browser.post(_change_path(first), data | {"facility": str(target.pk), "_saveasnew": "1"})

        assert _facility_errors(response) == [TAKEN]
        assert {place: _stored(place) for place in (first, second, third)} == before
        assert _writes() == ([], [])

    def test_the_page_shows_the_facility_without_a_choice(self, system_browser, first, second):
        page = system_browser.get(_change_path(first))

        assert "facility" not in page.context["adminform"].form.fields
        assert 'name="facility"' not in page.content.decode()
        [shown] = [
            field
            for fieldset in page.context["adminform"]
            for line in fieldset
            for field in line
            if field.is_readonly and field.field["name"] == "facility"
        ]
        assert first.name in str(shown.contents())

    def test_the_own_settings_stay_the_only_ones_of_a_facility_administrator(self, facility_browser, first, second):
        untouched = _stored(second)
        data = form_data(facility_browser.get(_change_path(first)))

        own = facility_browser.post(_change_path(first), data | {"facility": str(second.pk), "client_trash_days": 12})
        foreign = facility_browser.post(_change_path(second), data | {"client_trash_days": 13})

        assert own.status_code == 302
        assert _stored(first)["client_trash_days"] == 12
        # The answer of the admin for an object that does not exist.
        assert foreign.status_code == 302
        assert foreign.url == reverse("admin:index")
        assert _stored(second) == untouched
        assert _writes() == ([(first.pk, A.SETTINGS_CHANGE, str(first.pk))], [str(first.pk)])


class TestAddingSettings:
    def test_only_facilities_without_settings_are_offered(self, system_browser, first, second, third):
        page = system_browser.get(reverse(ADD))

        assert list(page.context["adminform"].form.fields["facility"].queryset) == [third]

    def test_a_facility_without_settings_gets_them(self, system_browser, first, third):
        untouched = _stored(first)
        data = form_data(system_browser.get(reverse(ADD)))

        response = system_browser.post(reverse(ADD), data | {"facility": str(third.pk), "client_trash_days": 12})

        assert response.status_code == 302
        assert _stored(third)["client_trash_days"] == 12
        assert _stored(first) == untouched
        assert _writes() == ([(third.pk, A.CONFIG_CREATE, str(third.pk))], [str(third.pk)])

    @pytest.mark.parametrize("another_one_left", [True, False], ids=["another one left", "the last one"])
    @pytest.mark.parametrize(
        ("language", "answer"), [("de", TAKEN), ("en", TAKEN_IN_ENGLISH)], ids=["german", "english"]
    )
    def test_settings_created_since_the_page_was_opened_stay(
        self, client, super_admin_user, first, second_facility, organization, another_one_left, language, answer
    ):
        if another_one_left:
            Facility.objects.create(organization=organization, name="Another facility")
        super_admin_user.preferred_language = language
        super_admin_user.save(update_fields=["preferred_language"])
        client.force_login(super_admin_user)
        data = form_data(client.get(reverse(ADD)))
        _create_settings(second_facility, 1)
        before = {place: _stored(place) for place in (first, second_facility)}

        response = client.post(reverse(ADD), data | {"facility": str(second_facility.pk), "client_trash_days": 12})

        assert _facility_errors(response) == [answer]
        assert answer in response.content.decode()
        # The other entries of the page are not lost.
        assert response.context["adminform"].form["client_trash_days"].value() == "12"
        assert {place: _stored(place) for place in (first, second_facility)} == before
        assert _writes() == ([], [])

    def test_a_deleted_facility_is_an_error_of_the_form(self, system_browser, first, third):
        data = form_data(system_browser.get(reverse(ADD))) | {"facility": str(third.pk)}
        third.delete()

        assert _facility_errors(system_browser.post(reverse(ADD), data)) == [TAKEN]
        assert _writes() == ([], [])

    def test_the_page_is_not_offered_without_a_facility_to_choose(self, system_browser, first):
        assert system_browser.get(reverse(ADD)).status_code == 403


@pytest.mark.postgres
class TestAFacilityAdministratorAddsSettings:
    """The database role hides the settings of other facilities, so all of them seem to have none."""

    def test_the_own_facility_without_settings(self, facility_browser, facility, second, rls_test_role):  # noqa: F811
        untouched = _stored(second)
        with as_rls_role(rls_test_role):
            page = facility_browser.get(reverse(ADD))
            offered = list(page.context["adminform"].form.fields["facility"].queryset)
            data = form_data(page) | {"client_trash_days": 12}
            foreign = facility_browser.post(reverse(ADD), data | {"facility": str(second.pk)})
            errors = _facility_errors(foreign)
            own = facility_browser.post(reverse(ADD), data | {"facility": str(facility.pk)})

        assert offered == [facility]
        assert errors == [TAKEN]
        assert own.status_code == 302
        assert _stored(facility)["client_trash_days"] == 12
        assert _stored(second) == untouched

    def test_nothing_to_add_with_own_settings(
        self,
        facility_browser,
        first,
        third,
        rls_test_role,  # noqa: F811
    ):
        before = _stored(first)
        with as_rls_role(rls_test_role):
            page = facility_browser.get(reverse(ADD))
            answers = [
                _facility_errors(facility_browser.post(reverse(ADD), {"facility": str(place.pk)}))
                for place in (first, third)
            ]

        assert page.status_code == 403
        assert answers == [[TAKEN], [TAKEN]]
        assert _stored(first) == before
        assert _stored(third) is None


def test_new_settings_never_replace_existing_ones(second):
    before = _stored(second)

    with pytest.raises(IntegrityError), transaction.atomic():
        Settings(facility=second, client_trash_days=12).save()

    assert _stored(second) == before


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestTwoCreateSettingsAtOnce:
    """The add form was valid; the settings of another session arrive before its own are written."""

    @staticmethod
    def _adding(user, facility):
        browser = HttpClient(raise_request_exception=False)
        browser.force_login(user)
        data = form_data(browser.get(reverse(ADD))) | {"facility": str(facility.pk), "client_trash_days": 12}

        def add():
            response = browser.post(reverse(ADD), data)
            return response.status_code if response.status_code != 200 else _facility_errors(response)

        return add

    @staticmethod
    def _writes_settings(sql, params):
        return sql.startswith(('INSERT INTO "core_settings"', 'UPDATE "core_settings"'))

    def _check(self, results, facility):
        assert _stored(facility) == results["other"]
        assert _stored(facility)["client_trash_days"] != 12
        assert results["add"] == [TAKEN]
        assert _writes() == ([], [])

    def test_the_other_ones_are_stored_first(self, super_admin_user, second_facility):
        def create():
            _create_settings(second_facility, 1)
            return _stored(second_facility)

        results = run_sessions(
            Session("add", self._adding(super_admin_user, second_facility), park_before=self._writes_settings),
            Session("other", create),
        )

        self._check(results, second_facility)

    @pytest.mark.parametrize("document_types", [True, False], ids=["with document types", "without document types"])
    def test_the_other_ones_are_not_committed_yet(self, super_admin_user, second_facility, document_types):
        """With document types the page waits for the lock of the configuration, without them for the key."""

        def create():
            with transaction.atomic():
                _create_settings(second_facility, 1, document_types=document_types)
                return _stored(second_facility)

        results = run_sessions(
            Session("other", create, park_after=self._writes_settings),
            Session("add", self._adding(super_admin_user, second_facility)),
        )

        self._check(results, second_facility)

    def test_the_other_ones_are_withdrawn(self, super_admin_user, second_facility):
        def create():
            with transaction.atomic():
                _create_settings(second_facility, 1)
                transaction.set_rollback(True)

        results = run_sessions(
            Session("other", create, park_after=self._writes_settings),
            Session("add", self._adding(super_admin_user, second_facility)),
        )

        assert results["add"] == 302
        assert _stored(second_facility)["client_trash_days"] == 12
        assert _writes() == (
            [(second_facility.pk, A.CONFIG_CREATE, str(second_facility.pk))],
            [str(second_facility.pk)],
        )
