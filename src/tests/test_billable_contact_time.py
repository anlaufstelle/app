import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Event, EventHistory, QuickTemplate, Settings
from core.models.event import BILLABLE_HISTORY_KEY
from core.modules import module_enabled
from core.services.events import create_event, update_event
from core.services.events.crud import event_form_state_token
from core.services.events.history_diff import compute_event_diff
from core.services.submitted_values import SubmittedValue, ValuesNotStoredError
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


class TestChoiceAfterTheModuleWasSwitchedOff:
    """The mark has no place without the module, like a value whose field is gone (Refs #3386)."""

    INPUT = "_is_billable"

    @pytest.fixture(autouse=True)
    def module_off(self, doc_type_contact, settings_obj):
        _billable_by_default(doc_type_contact, settings_obj, module_on=False)

    @staticmethod
    def switch(settings_obj, on):
        settings_obj.feature_time_budget = on
        settings_obj.save(update_fields=["feature_time_budget"])

    @staticmethod
    def contact(doc_type_contact, *chosen, **details):
        moment = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        return {
            "document_type": str(doc_type_contact.pk),
            "occurred_at": moment,
            "dauer": "15",
            "_offered_fields": ["", "dauer", "notiz"],
            "_is_billable": list(chosen),
            **details,
        }

    def replay(self, client, payload):
        headers = {"HTTP_X_OFFLINE_REPLAY": OFFLINE_REPLAY_PROTOCOL_CONFIRMED, "HTTP_ACCEPT": "application/json"}
        return client.post(reverse("core:event_create"), payload, **headers)

    def test_device_is_told_which_input_has_no_place(self, client, staff_user, doc_type_contact):
        client.force_login(staff_user)
        response = self.replay(client, self.contact(doc_type_contact, "true"))
        assert response.status_code == 422
        errors = response.json()["errors"]
        assert {name: [item["code"] for item in items] for name, items in errors.items()} == {
            self.INPUT: ["field_unavailable"]
        }
        assert not Event.objects.exists()

    @pytest.mark.parametrize("chosen", [("false",), ()])
    def test_device_without_the_mark_is_saved(self, client, staff_user, doc_type_contact, chosen):
        client.force_login(staff_user)
        assert self.replay(client, self.contact(doc_type_contact, *chosen)).status_code == 200
        assert Event.objects.get().is_billable is False

    def test_service_decides_with_the_stored_switch(self, facility, staff_user, doc_type_contact, settings_obj):
        # The switch can change after the view was answered; the related object is older then.
        self.switch(settings_obj, True)
        assert module_enabled(staff_user.facility, "time_budget")
        Settings.objects.filter(facility=facility).update(feature_time_budget=False)
        submitted = [SubmittedValue(self.INPUT, self.INPUT, ("true",), True)]
        arguments = facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 15}
        with pytest.raises(ValuesNotStoredError) as refusal:
            create_event(*arguments, is_billable=True, submitted=submitted)
        assert refusal.value.names == (self.INPUT,)
        assert not Event.objects.exists()

    @pytest.mark.parametrize("headers", [{}, {"HTTP_HX_REQUEST": "true"}], ids=["html", "htmx"])
    def test_page_asks_before_it_saves(self, client, staff_user, doc_type_contact, headers):
        client.force_login(staff_user)
        payload = self.contact(doc_type_contact, "false", "true")
        page = client.post(reverse("core:event_create"), payload, **headers)
        assert page.status_code == 200
        assert not Event.objects.exists()
        content = page.content.decode()
        assert f'data-removed-field="{self.INPUT}" data-removed-label="Abrechenbar"' in content
        assert f'name="{self.INPUT}" value="true" data-removed-value' in content

        # As the page sends it: the value again, together with the question.
        asked = self.contact(doc_type_contact, "true", _removed_fields=[self.INPUT])
        assert client.post(reverse("core:event_create"), asked, **headers).status_code == 200
        assert not Event.objects.exists()
        agreed = client.post(reverse("core:event_create"), asked | {"_discarded_fields": [self.INPUT]}, **headers)
        assert agreed.status_code == 302
        assert Event.objects.get().is_billable is False

    def test_agreement_without_the_mark_is_no_error(self, client, staff_user, doc_type_contact):
        client.force_login(staff_user)
        agreement = {"_removed_fields": [self.INPUT], "_discarded_fields": [self.INPUT]}
        page = client.post(
            reverse("core:event_create"), self.contact(doc_type_contact, **agreement) | {"dauer": "keine Zahl"}
        )
        assert page.status_code == 200
        assert f'value="{self.INPUT}" aria-describedby="removed-field-{self.INPUT}" checked' in page.content.decode()

    def test_mark_is_saved_once_the_module_is_back(self, client, staff_user, doc_type_contact, settings_obj):
        client.force_login(staff_user)
        self.switch(settings_obj, True)
        asked = self.contact(doc_type_contact, "true", _removed_fields=[self.INPUT])
        assert client.post(reverse("core:event_create"), asked).status_code == 302
        assert Event.objects.get().is_billable is True

    @pytest.mark.parametrize(
        ("stored", "chosen", "asks"),
        [(True, True, False), (False, False, False), (False, True, True), (True, False, True)],
    )
    def test_edit_asks_only_about_a_change(
        self, client, staff_user, facility, doc_type_contact, settings_obj, stored, chosen, asks
    ):
        self.switch(settings_obj, True)
        event = create_event(facility, staff_user, doc_type_contact, timezone.now(), {"dauer": 35}, is_billable=stored)
        self.switch(settings_obj, False)
        client.force_login(staff_user)
        payload = {
            "dauer": "40",
            "notiz": "",
            "_offered_fields": ["", "dauer", "notiz"],
            self.INPUT: ["false", "true"] if chosen else ["false"],
            "expected_updated_at": event.updated_at.isoformat(),
        }
        url = reverse("core:event_update", kwargs={"pk": event.pk})

        page = client.post(url, payload)

        event.refresh_from_db()
        assert (page.status_code, event.data_json["dauer"]) == ((200, 35) if asks else (302, 40))
        if asks:
            agreement = {"_removed_fields": [self.INPUT], "_discarded_fields": [self.INPUT]}
            assert client.post(url, payload | agreement).status_code == 302
            event.refresh_from_db()
            assert event.data_json["dauer"] == 40
        assert event.is_billable is stored
