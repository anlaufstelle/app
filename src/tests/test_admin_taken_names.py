"""A name another record of the facility has is an error at the name in the Django admin (Refs #3359).

Document types and field templates have one name per facility. The change form
shows the facility read-only, so Django left it out of the validation, and with
it the check for a taken name. The database refused the ``UPDATE`` and the
administrator got HTTP 500.
"""

import pytest
from django.contrib.admin.models import LogEntry
from django.db import transaction
from django.test import Client as HttpClient
from django.urls import reverse

from core.models import AuditLog, DocumentType, FieldTemplate
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_admin_audit_completeness import form_data

pytestmark = pytest.mark.django_db

models = pytest.mark.parametrize("model", [DocumentType, FieldTemplate], ids=lambda model: model.__name__)
TAKEN = {
    (DocumentType, "de"): "Ein Dokumentationstyp mit diesem Namen existiert in dieser Einrichtung bereits.",
    (DocumentType, "en"): "A document type with this name already exists in this facility.",
    (FieldTemplate, "de"): "Eine Feldvorlage mit diesem Namen existiert in dieser Einrichtung bereits.",
    (FieldTemplate, "en"): "A field template with this name already exists in this facility.",
}


def _record(model, facility, name, **values):
    if model is FieldTemplate:
        values |= {"field_type": FieldTemplate.FieldType.TEXT}
    return model.objects.create(facility=facility, name=name, **values)


def _path(model, record=None):
    name = model._meta.model_name
    if record is None:
        return reverse(f"admin:core_{name}_add")
    return reverse(f"admin:core_{name}_change", args=[record.pk])


def _submission(browser, path, model, **values):
    data = form_data(browser.get(path)) | values
    if model is DocumentType:
        data |= {"fields-TOTAL_FORMS": 0, "fields-INITIAL_FORMS": 0}
    return data


def _errors(response):
    assert response.status_code == 200, response.status_code
    return response.context["adminform"].form.errors


def _rows(model):
    return list(model.objects.order_by("pk").values())


def _written(model):
    entries = AuditLog.objects.filter(target_type=model.__name__).exclude(action=AuditLog.Action.SYSTEM_VIEW)
    return entries.count() + LogEntry.objects.count()


@pytest.fixture(params=["admin_user", "super_admin_user"])
def account(request):
    return request.getfixturevalue(request.param)


@pytest.fixture
def signed_in(client, account):
    client.raise_request_exception = False
    client.force_login(account)
    return client


@models
class TestATakenName:
    @pytest.mark.parametrize("language", ["de", "en"])
    @pytest.mark.parametrize("is_active", [True, False], ids=["active", "inactive"])
    def test_of_a_changed_record(self, signed_in, account, facility, model, language, is_active):
        account.preferred_language = language
        account.save(update_fields=["preferred_language"])
        signed_in.force_login(account)
        _record(model, facility, "Taken", is_active=is_active)
        record = _record(model, facility, "Own")
        before = _rows(model)

        response = signed_in.post(
            _path(model, record), _submission(signed_in, _path(model, record), model, name="Taken")
        )

        assert _errors(response) == {"name": [TAKEN[model, language]]}
        assert response.context["adminform"].form["name"].value() == "Taken"
        assert _rows(model) == before
        assert _written(model) == 0

    def test_of_a_new_record(self, signed_in, facility, model):
        _record(model, facility, "Taken")
        before = _rows(model)
        values = {"facility": str(facility.pk), "name": "Taken"}
        if model is FieldTemplate:
            values |= {"slug": "another-slug", "field_type": FieldTemplate.FieldType.TEXT}

        response = signed_in.post(_path(model), _submission(signed_in, _path(model), model, **values))

        assert _errors(response) == {"name": [TAKEN[model, "de"]]}
        assert _rows(model) == before
        assert _written(model) == 0

    def test_of_another_facility_is_free(self, signed_in, facility, second_facility, model):
        _record(model, second_facility, "Taken")
        record = _record(model, facility, "Own")

        response = signed_in.post(
            _path(model, record), _submission(signed_in, _path(model, record), model, name="Taken")
        )

        assert response.status_code == 302
        record.refresh_from_db()
        assert record.name == "Taken"

    def test_the_own_name_can_be_saved_again(self, signed_in, facility, model):
        _record(model, facility, "Taken")
        record = _record(model, facility, "Own")

        response = signed_in.post(
            _path(model, record), _submission(signed_in, _path(model, record), model, is_active="")
        )

        assert response.status_code == 302
        record.refresh_from_db()
        assert (record.name, record.is_active) == ("Own", False)


@models
@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_a_name_that_is_taken_while_the_form_is_saved(super_admin_user, facility, model):
    """The form waits for the other change of the configuration before it looks for the name."""
    record = _record(model, facility, "Own")
    browser = HttpClient(raise_request_exception=False)
    browser.force_login(super_admin_user)
    data = _submission(browser, _path(model, record), model, name="Taken")

    def take():
        with transaction.atomic():
            _record(model, facility, "Taken")
        return "taken"

    results = run_sessions(
        Session("other", take, park_after=lambda sql, params: sql.startswith(f'INSERT INTO "{model._meta.db_table}"')),
        Session("form", lambda: _errors(browser.post(_path(model, record), data))),
    )

    assert results == {"other": "taken", "form": {"name": [TAKEN[model, "de"]]}}
    record.refresh_from_db()
    assert record.name == "Own"
