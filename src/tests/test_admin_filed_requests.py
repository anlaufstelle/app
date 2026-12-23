"""A request that waits for a second person is shown in the Django admin and cannot be changed there (Refs #3359).

A request to lower the contact stage of a person is a ``DeletionRequest`` with
``stage_downgrade`` set. The change form offered that box: without it the same
request was one for the deletion of the person, and whoever approved it decided
about something nobody had asked for. Saving also wrote the whole row back, so
a decision made meanwhile was undone.
"""

import uuid
from datetime import timedelta

import pytest
from django.db import models
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import timezone

from core.admin.mixins import FacilityScopedAdminMixin
from core.admin.workflow import DeletionRequestAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, Client, DeletionRequest
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_admin_audit_completeness import form_data

pytestmark = pytest.mark.django_db

both_roles = pytest.mark.parametrize("role", ["admin_user", "super_admin_user"])


def _person(facility, created_by, pseudonym):
    return Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.QUALIFIED,
        pseudonym=pseudonym,
        created_by=created_by,
    )


@pytest.fixture
def downgrade(facility, staff_user):
    """A pending request as ``request_stage_downgrade`` stores it."""
    return DeletionRequest.objects.create(
        facility=facility,
        target_type=DeletionRequest.TargetType.CLIENT,
        target_id=_person(facility, staff_user, "Downgrade-01").pk,
        stage_downgrade=True,
        reason="No further data needed",
        requested_by=staff_user,
    )


@pytest.fixture
def signed_in(client, request, role):
    client.force_login(request.getfixturevalue(role))
    return client


def _path(filed):
    return reverse("admin:core_deletionrequest_change", args=[filed.pk])


def _stored(filed):
    return DeletionRequest.objects.filter(pk=filed.pk).values().get()


def _writes(filed):
    entries = AuditLog.objects.filter(target_type="DeletionRequest", target_id=str(filed.pk))
    return list(entries.exclude(action=AuditLog.Action.SYSTEM_VIEW).values_list("action", flat=True))


@both_roles
class TestTheFiledRequest:
    def test_the_page_shows_it_without_an_input(self, signed_in, downgrade):
        page = signed_in.get(_path(downgrade))

        assert page.status_code == 200
        assert dict(page.context["adminform"].form.fields) == {}
        content = page.content.decode()
        assert 'name="stage_downgrade"' not in content
        assert 'name="_save"' not in content
        shown = {
            field.field["name"]
            for fieldset in page.context["adminform"]
            for line in fieldset
            for field in line
            if field.is_readonly
        }
        assert {"stage_downgrade", "merge_into", "reason", "status"} <= shown

    def test_it_does_not_become_a_deletion_request(self, signed_in, downgrade):
        """The box is not checked, so the submission does not name it."""
        before = _stored(downgrade)
        data = form_data(signed_in.get(_path(downgrade)))
        data.pop("stage_downgrade", None)

        response = signed_in.post(_path(downgrade), data | {"_save": "Save"})

        assert _stored(downgrade) == before
        assert _writes(downgrade) == []
        assert response.status_code == 403

    def test_a_hand_made_request_changes_no_field(self, request, signed_in, downgrade, lead_user, second_facility):
        """Every column gets another value, a column added later as well."""
        target = _person(downgrade.facility, lead_user, "Downgrade-02")
        others = {"facility": second_facility, "merge_into": target, "requested_by": lead_user}
        data = {}
        for field in DeletionRequest._meta.concrete_fields:
            current = getattr(downgrade, field.attname)
            if field.choices:
                data[field.name] = next(value for value, _label in field.choices if value != current)
            elif field.is_relation:
                data[field.name] = str(others.get(field.name, lead_user).pk)
            elif isinstance(field, models.BooleanField):
                data[field.name] = "" if current else "on"
            elif isinstance(field, models.UUIDField):
                data[field.name] = str(uuid.uuid4())
            elif isinstance(field, models.DateTimeField):
                moment = timezone.localtime() - timedelta(days=3)
                data |= {field.name + "_0": f"{moment:%d.%m.%Y}", field.name + "_1": f"{moment:%H:%M}"}
            else:
                data[field.name] = "7"
        before = _stored(downgrade)

        response = signed_in.post(_path(downgrade), data | {"_save": "Save"})

        assert _stored(downgrade) == before
        assert _writes(downgrade) == []
        assert response.status_code == 403


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_a_decision_made_meanwhile_is_not_undone(super_admin_user, downgrade, lead_user):
    """The form wrote every column with the value it had read, the status among them."""
    browser = HttpClient(raise_request_exception=False)
    browser.force_login(super_admin_user)
    data = form_data(browser.get(_path(downgrade)))

    def decide():
        return DeletionRequest.objects.filter(pk=downgrade.pk).update(
            status=DeletionRequest.Status.REJECTED, reviewed_by=lead_user, reviewed_at=timezone.now()
        )

    results = run_sessions(
        Session(
            "form",
            lambda: browser.post(_path(downgrade), data).status_code,
            park_before=lambda sql, params: sql.startswith('UPDATE "core_deletionrequest"'),
        ),
        Session("decision", decide),
    )

    stored = _stored(downgrade)
    assert (stored["status"], stored["reviewed_by_id"]) == (DeletionRequest.Status.REJECTED, lead_user.pk)
    assert results == {"form": 403, "decision": 1}


def _writable(model_admin, request, record):
    """The model fields a submitted change form of the admin writes."""
    if not model_admin.has_change_permission(request, record):
        return set()
    return set(model_admin.get_form(request, record, change=True).base_fields)


@pytest.mark.architecture
@both_roles
class TestTheGuard:
    #: Accounts and configuration. A request, a record of a person and an entry of the log are not among them.
    CHANGEABLE = {
        "admin_user": {"DocumentType", "FieldTemplate", "QuickTemplate", "Settings", "TimeFilter", "User"},
        "super_admin_user": {
            "DocumentType",
            "Facility",
            "FieldTemplate",
            "Organization",
            "QuickTemplate",
            "Settings",
            "TimeFilter",
            "User",
        },
    }

    @pytest.fixture
    def admin_request(self, rf, request, role, facility):
        admin_request = rf.get("/")
        admin_request.user = request.getfixturevalue(role)
        admin_request.current_facility = facility
        return admin_request

    def test_no_field_of_a_filed_request_is_writable(self, admin_request, downgrade):
        assert _writable(anlaufstelle_admin_site.get_model_admin(DeletionRequest), admin_request, downgrade) == set()

    def test_the_guard_sees_a_field_that_was_forgotten(self, admin_request, downgrade):
        """As for a new column of the model once the change form is open again: nobody has listed it."""

        class Reopened(DeletionRequestAdmin):
            has_change_permission = FacilityScopedAdminMixin.has_change_permission
            readonly_fields = tuple(name for name in DeletionRequestAdmin.readonly_fields if name != "reason")

        model_admin = Reopened(DeletionRequest, anlaufstelle_admin_site)

        assert _writable(model_admin, admin_request, downgrade) == {"reason"}

    def test_only_accounts_and_configuration_have_a_change_form(self, admin_request, role):
        """A model with an approval or a fixed course that gets one has to be judged here first."""
        changeable = {
            model.__name__
            for model, model_admin in anlaufstelle_admin_site._registry.items()
            if model_admin.has_change_permission(admin_request)
        }

        assert changeable == self.CHANGEABLE[role]

    def test_no_model_with_a_reviewer_or_a_course_is_among_them(self, role):
        """The list above names no model that a second person decides about or that has a status."""

        registered = {
            model.__name__
            for model in anlaufstelle_admin_site._registry
            if {"status", "reviewed_by", "approved_by"} & {field.name for field in model._meta.concrete_fields}
        }

        assert "DeletionRequest" in registered
        assert registered.isdisjoint(self.CHANGEABLE[role])
