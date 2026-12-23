"""The change forms of the Django admin do not move a record to another facility (Refs #3359).

A moved record is gone in the facility it was made for. Its audit log says
nothing about it, because the entry goes to the facility the record is saved
with, and rows that refer to the record then cross the facility boundary.
"""

import uuid

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.admin_site import anlaufstelle_admin_site
from core.models import AuditLog, DocumentType, QuickTemplate, ShiftHandoverNote, TimeFilter, User
from core.models.quick_template import DUPLICATE_NAME_ERROR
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


class TestTheNameOfAQuickTemplate:
    """A form that shows the facility read-only leaves it out of the validation (Refs #3359)."""

    @pytest.fixture
    def taken(self, facility, doc_type_contact):
        QuickTemplate.objects.create(facility=facility, document_type=doc_type_contact, name="Taken")
        return QuickTemplate(facility=facility, document_type=doc_type_contact, name="Taken")

    @pytest.mark.parametrize(
        "exclude",
        [None, {"facility"}, {"facility", "sort_order"}],
        ids=["nothing left out", "without the facility", "without the facility and the order"],
    )
    def test_a_taken_name_is_refused_at_the_name(self, taken, exclude):
        with pytest.raises(ValidationError) as refusal:
            taken.validate_constraints(exclude=exclude)

        assert refusal.value.message_dict == {"name": [str(DUPLICATE_NAME_ERROR)]}

    @pytest.mark.parametrize("missing", ["name", "document_type"])
    def test_a_form_without_a_part_of_the_rule_does_not_check_it(self, taken, missing):
        """The person could not correct a field the form does not have; saving still refuses the name."""
        taken.validate_constraints(exclude={missing})

        with pytest.raises(ValidationError):
            taken.save()

    def test_without_a_facility_there_is_nothing_to_compare(self, taken):
        """The missing facility is an error of its own field."""
        QuickTemplate(document_type=taken.document_type, name="Taken").validate_constraints()

    def test_the_same_name_elsewhere_and_the_own_name_are_free(self, facility, second_facility, taken):
        stored = QuickTemplate.objects.get()
        elsewhere = DocumentType.objects.create(facility=second_facility, name="Foreign contact")
        other_type = DocumentType.objects.create(facility=facility, name="Other contact")

        for record in (
            stored,
            QuickTemplate(facility=second_facility, document_type=elsewhere, name="Taken"),
            QuickTemplate(facility=facility, document_type=other_type, name="Taken"),
        ):
            record.validate_constraints(exclude={"facility"})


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


def _places_offering_the_facility(rf, user, facility, model):
    """Where the admin of *model* lets somebody choose the facility of an existing record."""
    request = rf.get("/")
    request.user = user
    model_admin = anlaufstelle_admin_site._registry[model]
    form = model_admin.get_form(request, model(facility=facility), change=True)
    places = {"change form": form.base_fields, "list": model_admin.list_editable}
    return {place for place, fields in places.items() if "facility" in fields}


@pytest.mark.architecture
@pytest.mark.parametrize("model", _WITH_FACILITY, ids=lambda model: model.__name__)
def test_a_change_form_offers_the_facility_only_for_accounts(rf, super_admin_user, facility, model):
    """An account may move; its form, locks and audit entries are made for that (Refs #3356)."""
    offered = _places_offering_the_facility(rf, super_admin_user, facility, model)

    assert offered == ({"change form"} if model is User else set())


@pytest.mark.parametrize("model", _WITH_FACILITY, ids=lambda model: model.__name__)
def test_the_guard_sees_a_facility_that_is_editable_in_the_list(rf, super_admin_user, facility, model, monkeypatch):
    """The list saves with a form of its own, which the change form tells nothing about."""
    monkeypatch.setattr(anlaufstelle_admin_site._registry[model], "list_editable", ("facility",))

    assert "list" in _places_offering_the_facility(rf, super_admin_user, facility, model)
