import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Event, EventHistory, QuickTemplate
from core.services.events import create_event, update_event
from core.services.events.crud import event_form_state_token
from core.services.events.history_diff import compute_event_diff
from tests._tally_helpers import post_tally

pytestmark = pytest.mark.django_db


def test_contact_uses_the_current_type_default_unless_the_user_overrides_it(
    facility, staff_user, doc_type_contact, settings_obj
):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    doc_type_contact.default_billable = True
    doc_type_contact.save(update_fields=["default_billable"])

    arguments = (facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 35})
    inherited = create_event(*arguments)
    explicit = create_event(*arguments, is_billable=False)
    assert inherited.is_billable is True
    assert explicit.is_billable is False

    doc_type_contact.default_billable = False
    doc_type_contact.save(update_fields=["default_billable"])
    inherited.refresh_from_db()
    assert inherited.is_billable is True
    assert create_event(*arguments).is_billable is False


def test_billable_update_changes_the_form_state_and_audit_without_rewriting_contact_data(
    facility, staff_user, doc_type_contact, settings_obj
):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    event = create_event(facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 35})
    before = event_form_state_token(event)
    old_version = event.updated_at.isoformat()

    update_event(event, staff_user, {"dauer": 35}, is_billable=True)

    event.refresh_from_db()
    assert event.is_billable is True
    assert event.data_json == {"dauer": 35}
    assert event_form_state_token(event) != before
    change = AuditLog.objects.get(target_id=event.pk, action=AuditLog.Action.EVENT_UPDATE)
    assert change.detail["changed_fields"] == ["is_billable"]
    history = compute_event_diff(event.history.get(action=EventHistory.Action.UPDATE), staff_user)
    assert history["fields"] == [{"label": "Abrechenbar", "old_value": "Nein", "new_value": "Ja", "changed": True}]

    with pytest.raises(ValidationError) as conflict:
        update_event(event, staff_user, {"dauer": 35}, expected_updated_at=old_version, expected_form_state=before)
    assert conflict.value.code == "version_conflict"

    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])
    update_event(event, staff_user, {"dauer": 35}, is_billable=False)
    event.refresh_from_db()
    assert event.is_billable is True


def test_tally_and_quick_template_use_the_type_default(client, staff_user, doc_type_contact, settings_obj):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    doc_type_contact.default_billable = True
    doc_type_contact.save(update_fields=["default_billable"])
    client.force_login(staff_user)

    response = post_tally(client, {"document_type": str(doc_type_contact.pk)}, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert Event.objects.get(document_type=doc_type_contact, is_anonymous=True).is_billable

    template = QuickTemplate.objects.create(
        facility=doc_type_contact.facility, document_type=doc_type_contact, name="Vorlage", created_by=staff_user
    )
    response = client.get(reverse("core:event_create"), {"template": template.pk})
    assert response.status_code == 200
    assert b'name="_is_billable" value="true" aria-describedby="event-billable-help" checked' in response.content
