import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Event, EventHistory, QuickTemplate
from core.models.event import BILLABLE_HISTORY_KEY
from core.services.events import create_event, update_event
from core.services.events.crud import event_form_state_token
from core.services.events.history_diff import compute_event_diff
from core.views._offline_replay import OFFLINE_REPLAY_PROTOCOL_CONFIRMED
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


def _billable_by_default(doc_type_contact, settings_obj, *, module_on):
    settings_obj.feature_time_budget = module_on
    settings_obj.save(update_fields=["feature_time_budget"])
    doc_type_contact.default_billable = True
    doc_type_contact.save(update_fields=["default_billable"])


@pytest.mark.parametrize(
    ("module_on", "selection", "expected"),
    [
        (False, None, False),
        (False, True, False),
        (False, False, False),
        (True, None, True),
        (True, True, True),
        (True, False, False),
    ],
)
def test_new_contact_takes_the_type_default_only_while_the_module_is_on(
    facility, staff_user, doc_type_contact, settings_obj, module_on, selection, expected
):
    _billable_by_default(doc_type_contact, settings_obj, module_on=module_on)

    event = create_event(facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 35}, is_billable=selection)

    assert event.is_billable is expected
    created = event.history.get(action=EventHistory.Action.CREATE)
    assert (BILLABLE_HISTORY_KEY in created.data_after) is expected


@pytest.mark.parametrize("replay", [False, True])
def test_form_quick_template_and_offline_replay_save_no_flag_while_the_module_is_off(
    client, staff_user, doc_type_contact, settings_obj, replay
):
    _billable_by_default(doc_type_contact, settings_obj, module_on=False)
    template = QuickTemplate.objects.create(
        facility=doc_type_contact.facility, document_type=doc_type_contact, name="Vorlage", created_by=staff_user
    )
    client.force_login(staff_user)
    form = client.get(reverse("core:event_create"), {"template": template.pk})
    assert b'name="_is_billable"' not in form.content

    payload = {
        "document_type": str(doc_type_contact.pk),
        "occurred_at": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        "dauer": "15",
    }
    # Offline capture sends no flag while the module is off (offline-create.js).
    headers = {"HTTP_X_OFFLINE_REPLAY": OFFLINE_REPLAY_PROTOCOL_CONFIRMED, "HTTP_ACCEPT": "application/json"}
    response = client.post(reverse("core:event_create"), payload, **(headers if replay else {}))

    assert response.status_code == (200 if replay else 302)
    assert Event.objects.get(document_type=doc_type_contact).is_billable is False


def test_tally_saves_no_flag_while_the_module_is_off(client, staff_user, doc_type_contact, settings_obj):
    _billable_by_default(doc_type_contact, settings_obj, module_on=False)
    client.force_login(staff_user)

    response = post_tally(client, {"document_type": str(doc_type_contact.pk)}, HTTP_HX_REQUEST="true")

    assert response.status_code == 200
    assert Event.objects.get(document_type=doc_type_contact, is_anonymous=True).is_billable is False


def test_import_saves_no_flag_while_the_module_is_off(
    settings, tmp_path, facility, admin_user, doc_type_contact, client_identified, settings_obj
):
    from django.core.files.uploadedfile import SimpleUploadedFile

    from core.models import ImportJob
    from core.services import import_engine

    settings.MEDIA_ROOT = str(tmp_path)
    _billable_by_default(doc_type_contact, settings_obj, module_on=False)
    upload = SimpleUploadedFile(
        "import.csv", b"Datum;Person;Dauer\n01.03.2026 09:30;Test-ID-01;45\n", content_type="text/csv"
    )
    job = import_engine.store_import_upload(
        facility, admin_user, upload, target_type=ImportJob.TargetType.EVENT, document_type=doc_type_contact
    )
    import_engine.apply_mapping(job, {"Datum": "occurred_at", "Person": "client_pseudonym", "Dauer": "data_json.dauer"})
    import_engine.run_import(job, admin_user, commit=True)

    assert Event.objects.get(client=client_identified, document_type=doc_type_contact).is_billable is False


def test_editing_a_billable_contact_while_the_module_is_off_keeps_its_flag(
    facility, staff_user, doc_type_contact, settings_obj
):
    _billable_by_default(doc_type_contact, settings_obj, module_on=True)
    event = create_event(facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 35})
    assert event.is_billable is True
    settings_obj.feature_time_budget = False
    settings_obj.save(update_fields=["feature_time_budget"])

    update_event(event, staff_user, {"dauer": 40})

    event.refresh_from_db()
    assert event.is_billable is True
