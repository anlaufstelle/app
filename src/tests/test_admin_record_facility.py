"""The change forms of the Django admin do not move a record to another facility (Refs #3359).

A moved record is gone in the facility it was made for. Its audit log says
nothing about it, because the entry goes to the facility the record is saved
with, and rows that refer to the record then cross the facility boundary.
"""

import uuid

import pytest
from django.urls import reverse
from django.utils import timezone

from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, DocumentType, QuickTemplate, ShiftHandoverNote, TimeFilter, User
from tests.test_admin_audit_completeness import form_data

pytestmark = pytest.mark.django_db

A = AuditLog.Action


@pytest.fixture
def system_browser(client, super_admin_user):
    client.force_login(super_admin_user)
    return client


def _entries(record):
    entries = AuditLog.objects.filter(target_type=type(record).__name__, target_id=str(record.pk))
    return [
        (entry.facility, entry.action, entry.detail["changed_fields"])
        for entry in entries.exclude(action=A.SYSTEM_VIEW).order_by("timestamp")
    ]


class TestQuickTemplate:
    @pytest.fixture
    def template(self, facility, doc_type_contact):
        return QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Short contact")

    @pytest.fixture
    def foreign_type(self, second_facility):
        return DocumentType.objects.create(facility=second_facility, name="Foreign contact")

    def test_it_stays_in_its_facility(self, system_browser, facility, second_facility, template):
        path = reverse("admin:core_quicktemplate_change", args=[template.pk])
        page = system_browser.get(path)

        response = system_browser.post(
            path, form_data(page) | {"facility": str(second_facility.pk), "name": "Brief contact"}, follow=False
        )

        assert response.status_code == 302
        template.refresh_from_db()
        assert (template.facility, template.name) == (facility, "Brief contact")
        assert _entries(template) == [(facility, A.CONFIG_UPDATE, ["name"])]
        assert "facility" not in page.context["adminform"].form.fields
        assert second_facility.name not in page.content.decode()

    def test_a_document_type_of_the_other_facility_is_refused(
        self, system_browser, second_facility, template, foreign_type
    ):
        path = reverse("admin:core_quicktemplate_change", args=[template.pk])
        before = QuickTemplate.objects.filter(pk=template.pk).values().get()
        data = form_data(system_browser.get(path))

        response = system_browser.post(
            path, data | {"facility": str(second_facility.pk), "document_type": str(foreign_type.pk)}
        )

        assert response.status_code == 200
        assert response.context["adminform"].form.errors == {
            "document_type": ["Der Dokumentationstyp gehört nicht zu dieser Einrichtung."]
        }
        assert QuickTemplate.objects.filter(pk=template.pk).values().get() == before
        assert _entries(template) == []

    def test_the_facility_is_chosen_when_it_is_added(self, system_browser, facility, second_facility, foreign_type):
        path = reverse("admin:core_quicktemplate_add")
        page = system_browser.get(path)

        response = system_browser.post(
            path,
            form_data(page)
            | {"facility": str(second_facility.pk), "document_type": str(foreign_type.pk), "name": "Short contact"},
        )

        assert set(page.context["adminform"].form.fields["facility"].queryset) == {facility, second_facility}
        assert response.status_code == 302
        assert QuickTemplate.objects.get().facility == second_facility


class TestTimeFilter:
    @pytest.fixture
    def shift(self, facility):
        return TimeFilter.objects.create(facility=facility, label="Early", start_time="08:00", end_time="12:00")

    @pytest.mark.parametrize("target", ["other facility", "unknown"])
    def test_it_stays_in_its_facility(self, system_browser, facility, second_facility, staff_user, shift, target):
        now = timezone.now()
        note = ShiftHandoverNote.objects.create(
            facility=facility,
            shift_date=now.date(),
            time_filter=shift,
            author=staff_user,
            window_start=now,
            window_end=now,
            editable_until=now,
        )
        path = reverse("admin:core_timefilter_change", args=[shift.pk])
        page = system_browser.get(path)
        chosen = second_facility.pk if target == "other facility" else uuid.uuid4()

        response = system_browser.post(path, form_data(page) | {"facility": str(chosen), "label": "Morning"})

        assert response.status_code == 302
        shift.refresh_from_db()
        assert (shift.facility, shift.label) == (facility, "Morning")
        note.refresh_from_db()
        assert note.time_filter.facility == note.facility
        assert _entries(shift) == [(facility, A.CONFIG_UPDATE, ["label"])]
        assert "facility" not in page.context["adminform"].form.fields
        assert second_facility.name not in page.content.decode()

    def test_the_facility_is_chosen_when_it_is_added(self, system_browser, facility, second_facility):
        path = reverse("admin:core_timefilter_add")
        page = system_browser.get(path)

        response = system_browser.post(
            path,
            form_data(page)
            | {
                "facility": str(second_facility.pk),
                "label": "Late",
                "start_time": "12:00",
                "end_time": "16:00",
            },
        )

        assert set(page.context["adminform"].form.fields["facility"].queryset) == {facility, second_facility}
        assert response.status_code == 302
        assert TimeFilter.objects.get().facility == second_facility


_WITH_FACILITY = sorted(
    (model for model in anlaufstelle_admin_site._registry if any(f.name == "facility" for f in model._meta.fields)),
    key=lambda model: model.__name__,
)


@pytest.mark.architecture
@pytest.mark.parametrize("model", _WITH_FACILITY, ids=lambda model: model.__name__)
def test_a_change_form_offers_the_facility_only_for_accounts(rf, super_admin_user, facility, model):
    """An account may move; its form, locks and audit entries are made for that (Refs #3356)."""
    request = rf.get("/")
    request.user = super_admin_user
    record = model(facility=facility)

    form = anlaufstelle_admin_site._registry[model].get_form(request, record, change=True)

    assert ("facility" in form.base_fields) is (model is User)
