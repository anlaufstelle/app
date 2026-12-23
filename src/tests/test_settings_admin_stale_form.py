"""The settings page of the Django admin saves nothing over a change made meanwhile (Refs #3359).

The page sends every setting along. Two administrators open it, both change one
value: the second submission carried the old value of the first change and took
it back. The page is therefore bound to the settings it was opened with, like
the page of an account, and the settings are locked before the form reads them.

The second part is about a facility that is deleted while its settings are
saved. The administration refuses to delete a facility that has settings, so
for a change this needs another way, for example the shell; a facility without
settings can be deleted while somebody adds them.
"""

import pytest
from django.contrib.admin.models import LogEntry
from django.contrib.messages import get_messages
from django.db import transaction
from django.test import Client as HttpClient
from django.urls import reverse

from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, DocumentType, Facility, Settings
from core.models.settings import DEFAULT_DOCUMENT_TYPE_FIELDS
from core.services.system import update_settings
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_admin_audit_completeness import form_data
from tests.test_settings_admin_facility import ADD, TAKEN, _change_path, _create_settings, _stored

pytestmark = pytest.mark.django_db

A = AuditLog.Action
CHANGED = {
    "de": "Die Einstellungen wurden geändert, seit Sie diese Seite geöffnet haben, oder der Formularstand ist "
    "ungültig. Es wurde nichts gespeichert. Öffnen Sie die Einstellungen erneut und tragen Sie Ihre Änderung noch "
    "einmal ein.",
    "en": "The settings were changed since you opened this page, or the form state is invalid. Nothing was saved. "
    "Open the settings again and enter your change once more.",
}
DIFFERS = {
    "de": "Abweichend vom gespeicherten Stand: {}.",
    "en": "Different from what is stored: {}.",
}


def _errors(response):
    assert response.status_code == 200, response.status_code
    return response.context["adminform"].form.errors


def _entries():
    """The changed fields of every entry about settings, in the audit log and in Django's log."""
    audit = AuditLog.objects.filter(target_type="Settings").exclude(action=A.SYSTEM_VIEW).order_by("timestamp")
    return [entry.detail["changed_fields"] for entry in audit], LogEntry.objects.count()


@pytest.fixture
def opened(facility):
    _create_settings(facility, 0)
    return facility


@pytest.fixture
def system_browser(super_admin_user):
    browser = HttpClient()
    browser.force_login(super_admin_user)
    return browser


@pytest.fixture
def facility_browser(admin_user):
    browser = HttpClient()
    browser.force_login(admin_user)
    return browser


class TestAnotherChangeSinceThePageWasOpened:
    def test_the_second_submission_keeps_the_first_change(self, system_browser, facility_browser, opened):
        path = _change_path(opened)
        first, second = (form_data(browser.get(path)) for browser in (system_browser, facility_browser))
        assert system_browser.post(path, first | {"retention_anonymous_days": 30}).status_code == 302
        before = _stored(opened)
        assert before["retention_anonymous_days"] == 30

        for _attempt in range(2):
            # Sending the refused page again does not help either.
            response = facility_browser.post(path, second | {"client_trash_days": 12})

            assert _errors(response)["__all__"][0] == CHANGED["de"]
            assert _stored(opened) == before
            form = response.context["adminform"].form
            assert form["client_trash_days"].value() == "12"
            assert [
                name
                for name, value in second.items()
                if name != "client_trash_days"
                if form[name].value() != str(value) and form[name].value() != value
            ] == []
        assert _entries() == ([["retention_anonymous_days"]], 1)

        reopened = form_data(facility_browser.get(path))
        assert facility_browser.post(path, reopened | {"client_trash_days": 12}).status_code == 302
        assert (_stored(opened)["retention_anonymous_days"], _stored(opened)["client_trash_days"]) == (30, 12)

    @pytest.mark.parametrize("language", ["de", "en"])
    def test_the_message_names_what_differs(self, client, super_admin_user, admin_user, opened, language):
        super_admin_user.preferred_language = language
        super_admin_user.save(update_fields=["preferred_language"])
        client.force_login(super_admin_user)
        page = client.get(_change_path(opened))
        labels = {name: str(field.label) for name, field in page.context["adminform"].form.fields.items()}
        update_settings(Settings.objects.get(pk=opened.pk), admin_user, retention_anonymous_days=30)

        response = client.post(_change_path(opened), form_data(page) | {"client_trash_days": 12})

        # In the order of the page: the own entry and the value the other change replaced.
        names = ", ".join(labels[name] for name in ("retention_anonymous_days", "client_trash_days"))
        assert _errors(response) == {"__all__": [CHANGED[language], DIFFERS[language].format(names)]}
        assert CHANGED[language] in response.content.decode()

    def test_a_default_document_type_deleted_since(self, system_browser, opened):
        """Deleting the type clears the setting; the open page still names it."""
        kind = DocumentType.objects.create(facility=opened, name="Contact")
        Settings.objects.filter(pk=opened.pk).update(default_document_type=kind)
        data = form_data(system_browser.get(_change_path(opened)))
        kind.delete()

        response = system_browser.post(_change_path(opened), data | {"default_document_type": ""})

        assert _errors(response)["__all__"] == [CHANGED["de"]]

    def test_saving_without_a_change_is_none(self, system_browser, facility_browser, opened):
        path = _change_path(opened)
        first, second = (form_data(browser.get(path)) for browser in (system_browser, facility_browser))

        assert system_browser.post(path, first).status_code == 302
        assert facility_browser.post(path, second | {"client_trash_days": 12}).status_code == 302

        assert _stored(opened)["client_trash_days"] == 12
        assert _entries()[0] == [["client_trash_days"]]

    @pytest.mark.parametrize("kind", ["missing", "empty", "made up", "of another facility", "of an account"])
    def test_a_page_without_a_valid_state_saves_nothing(
        self, system_browser, super_admin_user, opened, second_facility, kind
    ):
        _create_settings(second_facility, 0)
        Settings.objects.filter(pk=second_facility.pk).update(facility_full_name="First facility")
        data = form_data(system_browser.get(_change_path(opened)))
        assert data["basis_token"]
        data["basis_token"] = {
            "missing": None,
            "empty": "",
            "made up": "x" + data["basis_token"],
            "of another facility": form_data(system_browser.get(_change_path(second_facility)))["basis_token"],
            "of an account": form_data(
                system_browser.get(reverse("admin:core_user_change", args=[super_admin_user.pk]))
            )["basis_token"],
        }[kind]
        if kind == "missing":
            del data["basis_token"]
        before = _stored(opened)

        response = system_browser.post(_change_path(opened), data | {"client_trash_days": 12})

        assert _errors(response)["__all__"][0] == CHANGED["de"]
        assert _stored(opened) == before
        assert _entries() == ([], 0)

    def test_the_page_carries_its_state_once_and_hidden(self, system_browser, opened, second_facility):
        page = system_browser.get(_change_path(opened)).content.decode()
        assert page.count('name="basis_token"') == 1
        assert '<input type="hidden" name="basis_token"' in page

        # New settings have no earlier state.
        assert 'name="basis_token"' not in system_browser.get(reverse(ADD)).content.decode()

    def test_every_setting_is_part_of_the_state(self, rf, super_admin_user, opened):
        """A new setting is covered as soon as the page shows it, and none is left out."""
        request = rf.get("/")
        request.user = super_admin_user
        form_class = anlaufstelle_admin_site.get_model_admin(Settings).get_form(
            request, Settings.objects.get(pk=opened.pk), change=True
        )
        before = _stored(opened)
        shown = form_class(instance=Settings.objects.get(pk=opened.pk))
        data = {name: shown[name].value() for name in shown.fields if shown[name].value() not in (None, False)}
        assert form_class(data, instance=Settings.objects.get(pk=opened.pk)).is_valid()
        kinds = {
            name: DocumentType.objects.create(facility=opened, name=name, entity_type=entity_type).pk
            for entity_type, name in DEFAULT_DOCUMENT_TYPE_FIELDS.items()
        }

        unnoticed = []
        for field in Settings._meta.concrete_fields:
            if field.name in ("facility", "updated_at"):
                continue
            value = before[field.attname]
            if field.is_relation:
                other = kinds[field.name]
            elif isinstance(value, bool):
                other = not value
            elif isinstance(value, str):
                other = value + "x"
            else:
                other = value + type(value)(1) / 8 if isinstance(value, float) else value + 1
            instance = Settings.objects.get(pk=opened.pk)
            setattr(instance, field.attname, other)
            if form_class(data, instance=instance).is_valid():
                unnoticed.append(field.name)
        assert unnoticed == []


def _is_change_of_settings(sql, params):
    return sql.startswith('UPDATE "core_settings"')


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
class TestAtTheSameTime:
    @staticmethod
    def _submission(user, path, **values):
        browser = HttpClient(raise_request_exception=False)
        browser.force_login(user)
        data = form_data(browser.get(path)) | values

        def submit():
            response = browser.post(path, data)
            if response.status_code == 200:
                # A refused form does not claim to have saved anything.
                assert [str(message) for message in response.context["messages"]] == []
                return dict(_errors(response))
            if response.status_code != 302:
                return response.status_code
            return [str(message) for message in get_messages(response.wsgi_request)]

        return submit

    def test_only_one_of_two_submissions_is_saved(self, super_admin_user, admin_user, opened):
        path = _change_path(opened)
        results = run_sessions(
            Session(
                "first",
                self._submission(super_admin_user, path, retention_anonymous_days=30),
                park_after=_is_change_of_settings,
            ),
            Session("second", self._submission(admin_user, path, client_trash_days=12)),
        )

        assert results["second"]["__all__"][0] == CHANGED["de"], results
        stored = _stored(opened)
        assert stored["retention_anonymous_days"] == 30
        assert stored["client_trash_days"] != 12
        assert _entries() == ([["retention_anonymous_days"]], 1)

    @pytest.mark.parametrize("with_gate", [True, False], ids=["with the gate", "without the gate"])
    def test_the_facility_is_deleted_while_its_settings_are_changed(self, super_admin_user, rf, opened, with_gate):
        """The deletion of the administration takes the gate of the facility first, another one does not."""
        request = rf.post("/admin/")
        request.user = super_admin_user
        request.current_facility = None
        model_admin = anlaufstelle_admin_site.get_model_admin(Facility)

        def delete():
            if with_gate:
                model_admin.delete_model(request, Facility.objects.get(pk=opened.pk))
            else:
                with transaction.atomic():
                    Facility.objects.get(pk=opened.pk).delete()
            return "deleted"

        results = run_sessions(
            Session("deletion", delete, park_after=lambda sql, params: sql.startswith('DELETE FROM "core_settings"')),
            Session("form", self._submission(super_admin_user, _change_path(opened), client_trash_days=12)),
        )

        assert results["deletion"] == "deleted", results
        [message] = results["form"]
        assert message == f"Einstellungen mit ID „{opened.pk}“ existiert nicht. Eventuell gelöscht?"
        assert not Settings.objects.filter(pk=opened.pk).exists()
        assert _entries() == ([], 0)

    @pytest.mark.parametrize(
        ("through_the_admin", "parked_after"),
        [
            (True, "SELECT pg_advisory_xact_lock(2525"),
            (True, 'DELETE FROM "core_facility"'),
            (False, 'DELETE FROM "core_facility"'),
        ],
        ids=["the form waits for the gate", "the form waits before its validation", "the form waits for the row"],
    )
    def test_the_facility_is_deleted_while_settings_are_added(
        self, super_admin_user, rf, second_facility, through_the_admin, parked_after
    ):
        request = rf.post("/admin/")
        request.user = super_admin_user
        request.current_facility = None
        model_admin = anlaufstelle_admin_site.get_model_admin(Facility)

        def delete():
            # Without settings and entries the administration deletes it.
            facility = Facility.objects.get(pk=second_facility.pk)
            if through_the_admin:
                model_admin.delete_model(request, facility)
            else:
                with transaction.atomic():
                    facility.delete()
            return "deleted"

        results = run_sessions(
            Session("deletion", delete, park_after=lambda sql, params: sql.startswith(parked_after)),
            Session(
                "form",
                self._submission(
                    super_admin_user, reverse(ADD), facility=str(second_facility.pk), client_trash_days=12
                ),
            ),
        )

        assert results == {"deletion": "deleted", "form": {"facility": [TAKEN]}}
        assert not Settings.objects.exists()
        assert _entries() == ([], 0)

    def test_the_facility_is_deleted_while_settings_with_default_types_are_added(
        self, super_admin_user, second_facility
    ):
        """The deletion outside the administration removes the types before the facility and takes no gate."""
        kinds = {
            name: str(DocumentType.objects.create(facility=second_facility, name=name, entity_type=entity_type).pk)
            for entity_type, name in DEFAULT_DOCUMENT_TYPE_FIELDS.items()
        }

        def delete():
            with transaction.atomic():
                Facility.objects.get(pk=second_facility.pk).delete()
            return "deleted"

        results = run_sessions(
            Session(
                "deletion", delete, park_after=lambda sql, params: sql.startswith('DELETE FROM "core_documenttype"')
            ),
            Session(
                "form", self._submission(super_admin_user, reverse(ADD), facility=str(second_facility.pk), **kinds)
            ),
        )

        assert results["deletion"] == "deleted", results
        assert isinstance(results["form"], dict), results
        assert results["form"]["facility"] == [TAKEN]
        assert not Settings.objects.exists()
        assert _entries() == ([], 0)
