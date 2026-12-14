import re

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.case.cases import case_form_state_token, close_case, create_case, reopen_case, update_case
from core.services.case.deletion import redact_case_content
from core.services.case.time_budget import case_time_budget
from core.services.client.export import export_client_data, render_client_export_html
from core.services.system.facility_export import build_facility_export


@pytest.fixture
def time_budget_on(settings_obj):
    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    return settings_obj


def _switch_time_budget(settings_obj, enabled):
    settings_obj.feature_time_budget = enabled
    settings_obj.save(update_fields=["feature_time_budget"])


@pytest.mark.django_db
def test_time_budget_counts_visible_live_contacts_in_two_queries(
    client, staff_user, facility, client_identified, doc_type_contact, django_assert_num_queries
):
    from core.services.case.time_budget import case_time_budget

    case = Case.objects.create(facility=facility, client=client_identified, title="Budget", time_budget_minutes=90)
    field = doc_type_contact.fields.get(field_template__report_key="dauer_minuten").field_template
    field.is_encrypted = True
    field.save(update_fields=["is_encrypted"])
    high = DocumentType.objects.create(facility=facility, name="Hoch", sensitivity=DocumentType.Sensitivity.HIGH)
    for kind, value, deleted in ((doc_type_contact, 20, False), (doc_type_contact, 10, True), (high, 99, False)):
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=kind,
            occurred_at=timezone.now(),
            data_json={field.slug: value},
            is_deleted=deleted,
        )
    Event.objects.create(
        facility=facility,
        case=case,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
    )

    with django_assert_num_queries(2):
        budget = case_time_budget(case, staff_user)
    assert (budget.used, budget.remaining, budget.contacts, budget.missing) == (20, 70, 2, 1)


@pytest.mark.django_db
def test_edit_time_budget_and_audit_uses_the_existing_update_path(
    client, staff_user, facility, client_identified, time_budget_on
):
    case = Case.objects.create(facility=facility, client=client_identified, title="Fall")
    client.force_login(staff_user)
    url = reverse("core:case_update", kwargs={"pk": case.pk})
    token = case_form_state_token(case)
    response = client.post(
        url,
        {
            "title": case.title,
            "expected_updated_at": case.updated_at.isoformat(),
            "expected_form_state": token,
            "time_budget_hours": "1",
            "time_budget_remainder": "15",
        },
    )
    assert response.status_code == 302
    case.refresh_from_db()
    assert case.time_budget_minutes == 75

    assert case_form_state_token(case) != token
    audit = AuditLog.objects.filter(action=AuditLog.Action.CASE_UPDATE).latest("timestamp")
    assert "time_budget_minutes" in audit.detail["changed_fields"]

    update_case(case, staff_user, title="Umbenannt")
    case.refresh_from_db()
    assert case.time_budget_minutes == 75


@pytest.mark.django_db
def test_budget_appears_in_both_access_exports_and_is_redacted(facility, admin_user, case_open):
    case_open.time_budget_minutes = 137
    case_open.save(update_fields=["time_budget_minutes"])
    assert export_client_data(case_open.client, facility, admin_user)["cases"][0]["time_budget_minutes"] == 137
    html = render_client_export_html(case_open.client, facility, admin_user)
    # Refs #2799: the access report shows the budget in hours and minutes like the case file.
    assert "<td>2 Std. 17 Min.</td>" in html and "<td>137</td>" not in html
    redact_case_content(case_open)
    case_open.refresh_from_db()
    assert case_open.time_budget_minutes is None


def _edit_post(case, **extra):
    return {
        "title": case.title,
        "expected_updated_at": case.updated_at.isoformat(),
        "expected_form_state": case_form_state_token(case),
        **extra,
    }


@pytest.mark.django_db
class TestTimeBudgetModuleSwitch:
    """Decision 12 (Refs #2807): the time budget exists only with its module."""

    def test_switched_off_by_default_hides_every_budget_surface(
        self, client, staff_user, settings_obj, case_open, monkeypatch
    ):
        case_open.time_budget_minutes = 90
        case_open.save(update_fields=["time_budget_minutes"])
        assert settings_obj.feature_time_budget is False
        computed = []
        monkeypatch.setattr("core.views.cases.summarize_contact_time", lambda *args, **kwargs: computed.append(args))
        client.force_login(staff_user)

        detail = client.get(reverse("core:case_detail", args=[case_open.pk]))
        edit = client.get(reverse("core:case_update", args=[case_open.pk]))
        new = client.get(reverse("core:case_create"))

        assert detail.status_code == edit.status_code == new.status_code == 200
        assert b'data-testid="case-time-budget"' not in detail.content
        assert detail.context["time_budget"] is None
        assert computed == []
        for response in (edit, new):
            assert b'name="time_budget_hours"' not in response.content
            assert b'name="time_budget_remainder"' not in response.content
            assert "time_budget_hours" not in response.context["form"].fields

    def test_switched_on_shows_fields_and_case_file_section(self, client, staff_user, time_budget_on, case_open):
        case_open.time_budget_minutes = 90
        case_open.save(update_fields=["time_budget_minutes"])
        client.force_login(staff_user)

        detail = client.get(reverse("core:case_detail", args=[case_open.pk]))
        edit = client.get(reverse("core:case_update", args=[case_open.pk]))

        assert b'data-testid="case-time-budget"' in detail.content
        assert detail.context["time_budget"].planned == 90
        assert b'name="time_budget_hours"' in edit.content
        assert b'name="time_budget_remainder"' in edit.content
        assert b'name="time_budget_hours"' in client.get(reverse("core:case_create")).content

    def test_parent_module_off_also_hides_the_budget(self, client, staff_user, time_budget_on, case_open):
        # The case file itself is gone with the cases module; the form route answers 404.
        time_budget_on.feature_cases = False
        time_budget_on.save(update_fields=["feature_cases"])
        client.force_login(staff_user)

        assert "time_budget" not in staff_user.facility_features
        assert client.get(reverse("core:case_update", args=[case_open.pk])).status_code == 404

    @pytest.mark.parametrize("stored", [None, 90])
    def test_forged_edit_post_is_ignored_while_switched_off(self, client, staff_user, settings_obj, case_open, stored):
        case_open.time_budget_minutes = stored
        case_open.save(update_fields=["time_budget_minutes"])
        client.force_login(staff_user)

        response = client.post(
            reverse("core:case_update", args=[case_open.pk]),
            _edit_post(case_open, title="Neuer Titel", time_budget_hours="5", time_budget_remainder="30"),
        )

        assert response.status_code == 302
        case_open.refresh_from_db()
        assert (case_open.title, case_open.time_budget_minutes) == ("Neuer Titel", stored)
        audit = AuditLog.objects.filter(action=AuditLog.Action.CASE_UPDATE).latest("timestamp")
        assert audit.detail["changed_fields"] == ["title"]

    def test_forged_create_post_is_ignored_while_switched_off(
        self, client, staff_user, settings_obj, client_identified
    ):
        client.force_login(staff_user)

        response = client.post(
            reverse("core:case_create"),
            {"title": "Gefälscht", "client": str(client_identified.pk), "time_budget_hours": "2"},
        )

        assert response.status_code == 302
        assert Case.objects.get(title="Gefälscht").time_budget_minutes is None

    def test_services_ignore_the_budget_while_switched_off(self, staff_user, facility, settings_obj, case_open):
        case_open.time_budget_minutes = 45
        case_open.save(update_fields=["time_budget_minutes"])

        update_case(case_open, staff_user, time_budget_minutes=300)
        created = create_case(facility, staff_user, case_open.client, "Dienst", time_budget_minutes=300)

        case_open.refresh_from_db()
        assert case_open.time_budget_minutes == 45
        assert created.time_budget_minutes is None
        assert not AuditLog.objects.filter(action=AuditLog.Action.CASE_UPDATE).exists()

    def test_services_store_the_budget_while_switched_on(self, staff_user, facility, time_budget_on, case_open):
        update_case(case_open, staff_user, time_budget_minutes=300)
        created = create_case(facility, staff_user, case_open.client, "Dienst", time_budget_minutes=120)

        case_open.refresh_from_db()
        assert (case_open.time_budget_minutes, created.time_budget_minutes) == (300, 120)

    def test_switch_change_after_render_is_read_fresh_by_the_service(
        self, staff_user, facility, time_budget_on, case_open
    ):
        # The request's cached settings may predate the switch change.
        facility.settings  # noqa: B018 - cache the switched-on settings on the instance
        type(time_budget_on).objects.filter(pk=time_budget_on.pk).update(feature_time_budget=False)
        case_open.facility = facility

        update_case(case_open, staff_user, time_budget_minutes=300)

        case_open.refresh_from_db()
        assert case_open.time_budget_minutes is None

    def test_stored_budget_survives_off_and_on_and_stays_in_exports(
        self, client, staff_user, admin_user, facility, time_budget_on, case_open
    ):
        case_open.time_budget_minutes = 137
        case_open.save(update_fields=["time_budget_minutes"])
        _switch_time_budget(time_budget_on, False)
        client.force_login(staff_user)
        client.post(reverse("core:case_update", args=[case_open.pk]), _edit_post(case_open, title="Aus"))

        case_open.refresh_from_db()
        assert case_open.time_budget_minutes == 137
        assert export_client_data(case_open.client, facility, admin_user)["cases"][0]["time_budget_minutes"] == 137
        exported = build_facility_export(facility, with_file_hashes=False)["entities"]["cases"]
        assert [entry["time_budget_minutes"] for entry in exported if entry["id"] == str(case_open.pk)] == [137]

        _switch_time_budget(time_budget_on, True)
        detail = client.get(reverse("core:case_detail", args=[case_open.pk]))
        assert detail.context["time_budget"].planned == 137


CLOSED_BUDGET_MESSAGE = "Das Zeitbudget eines geschlossenen Falls kann nicht geändert werden."
CLOSED_CASE_MESSAGE = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."


@pytest.mark.django_db
class TestClosedCaseLocksTheBudget:
    """Decision 13 (#2799): a closed case file locks the budget."""

    @pytest.mark.parametrize("new_budget", [None, 30, 91])
    def test_service_rejects_a_changed_budget_on_a_closed_case(
        self, lead_user, time_budget_on, case_closed, new_budget
    ):
        case_closed.time_budget_minutes = 90
        case_closed.save(update_fields=["time_budget_minutes"])

        with pytest.raises(ValidationError) as exc:
            update_case(case_closed, lead_user, time_budget_minutes=new_budget)

        assert exc.value.messages == [CLOSED_BUDGET_MESSAGE]
        case_closed.refresh_from_db()
        assert case_closed.time_budget_minutes == 90

    def test_service_refuses_other_fields_on_a_closed_case(self, lead_user, time_budget_on, case_closed):
        # Refs #3202: the whole case file is read-only; an unchanged budget names the closed case, not the budget.
        case_closed.time_budget_minutes = 90
        case_closed.save(update_fields=["time_budget_minutes"])

        with pytest.raises(ValidationError) as exc:
            update_case(case_closed, lead_user, title="Nachgetragen", time_budget_minutes=90)

        assert exc.value.messages == [CLOSED_CASE_MESSAGE]
        case_closed.refresh_from_db()
        assert (case_closed.title, case_closed.time_budget_minutes) == ("Geschlossener Fall", 90)

    def test_reopened_case_accepts_a_budget_again(self, lead_user, time_budget_on, case_closed):
        reopen_case(case_closed, lead_user)

        update_case(case_closed, lead_user, time_budget_minutes=30)

        case_closed.refresh_from_db()
        assert case_closed.time_budget_minutes == 30

    def test_open_case_budget_stays_editable(self, lead_user, time_budget_on, case_open):
        update_case(case_open, lead_user, time_budget_minutes=30)

        case_open.refresh_from_db()
        assert case_open.time_budget_minutes == 30

    def test_edit_form_of_a_closed_case_shows_the_lock(self, client, lead_user, time_budget_on, case_closed, case_open):
        # Refs #3202: the form no longer opens on a closed case; its redisplay after a refused save keeps the lock.
        client.force_login(lead_user)

        closed = client.post(reverse("core:case_update", args=[case_closed.pk]), _edit_post(case_closed, title="Neu"))
        opened = client.get(reverse("core:case_update", args=[case_open.pk]))

        html = closed.content.decode()
        for name in ("time_budget_hours", "time_budget_remainder"):
            assert re.search(rf'<input[^>]*name="{name}"[^>]*disabled', html), name
            assert not re.search(rf'<input[^>]*name="{name}"[^>]*disabled', opened.content.decode()), name
        assert CLOSED_BUDGET_MESSAGE in html
        assert CLOSED_BUDGET_MESSAGE not in opened.content.decode()

    def test_closed_case_form_without_budget_inputs_is_refused(self, client, lead_user, time_budget_on, case_closed):
        # Disabled inputs are not submitted by the browser; the closed case refuses the title too (Refs #3202).
        case_closed.time_budget_minutes = 90
        case_closed.save(update_fields=["time_budget_minutes"])
        client.force_login(lead_user)

        response = client.post(reverse("core:case_update", args=[case_closed.pk]), _edit_post(case_closed, title="Neu"))

        assert response.status_code == 200
        assert CLOSED_CASE_MESSAGE in response.content.decode()
        case_closed.refresh_from_db()
        assert (case_closed.title, case_closed.time_budget_minutes) == ("Geschlossener Fall", 90)

    def test_forged_budget_on_a_closed_case_is_rejected(self, client, lead_user, time_budget_on, case_closed):
        case_closed.time_budget_minutes = 90
        case_closed.save(update_fields=["time_budget_minutes"])
        client.force_login(lead_user)

        response = client.post(
            reverse("core:case_update", args=[case_closed.pk]),
            _edit_post(case_closed, title="Neu", time_budget_hours="9", time_budget_remainder="0"),
        )

        assert response.status_code == 200
        assert CLOSED_BUDGET_MESSAGE in response.content.decode()
        case_closed.refresh_from_db()
        assert (case_closed.title, case_closed.time_budget_minutes) == ("Geschlossener Fall", 90)

    def test_case_closed_after_rendering_rejects_the_budget_change(self, client, lead_user, time_budget_on, case_open):
        client.force_login(lead_user)
        data = _edit_post(case_open, time_budget_hours="2", time_budget_remainder="0")
        close_case(case_open, lead_user)

        response = client.post(reverse("core:case_update", args=[case_open.pk]), data)

        assert response.status_code == 200
        assert CLOSED_BUDGET_MESSAGE in response.content.decode()
        case_open.refresh_from_db()
        assert case_open.time_budget_minutes is None


@pytest.mark.parametrize(
    ("minutes", "german", "english"),
    [
        (0, "0 Min.", "0 min"),
        (45, "45 Min.", "45 min"),
        (59, "59 Min.", "59 min"),
        (60, "1 Std. 0 Min.", "1 h 0 min"),
        (75, "1 Std. 15 Min.", "1 h 15 min"),
        (4500, "75 Std. 0 Min.", "75 h 0 min"),
        (30.5, "30,5 Min.", "30.5 min"),
        (119.999, "2 Std. 0 Min.", "2 h 0 min"),
        (-15, "-15 Min.", "-15 min"),
        (-75, "-1 Std. 15 Min.", "-1 h 15 min"),
    ],
)
def test_budget_duration_shows_hours_and_minutes(minutes, german, english):
    from django.utils import translation

    from core.templatetags.core_tags import budget_duration

    with translation.override("de"):
        assert budget_duration(minutes) == german
    with translation.override("en"):
        assert budget_duration(minutes) == english


def _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, planned, durations):
    case = Case.objects.create(
        facility=facility, client=client_identified, title="Budget", time_budget_minutes=planned, created_by=staff_user
    )
    for minutes in durations:
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={} if minutes is None else {"dauer": minutes},
            created_by=staff_user,
        )
    return case


def _budget_section(response):
    html = response.content.decode()
    match = re.search(r'<section[^>]*data-testid="case-time-budget".*?</section>', html, re.S)
    assert match, "time budget section missing"
    return re.sub(r"\s+", " ", match.group(0))


@pytest.mark.django_db
class TestCaseFileRendersTheBudget:
    def test_remaining_time_in_hours_and_minutes(
        self, client, staff_user, facility, client_identified, doc_type_contact, time_budget_on
    ):
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 135, [45, None])
        client.force_login(staff_user)

        section = _budget_section(client.get(reverse("core:case_detail", args=[case.pk])))

        assert "<dd>2 Std. 15 Min.</dd>" in section
        assert "<dd>45 Min.</dd>" in section
        assert "<dd>1 Std. 30 Min.</dd>" in section
        assert 'value="45" max="135"' in section
        assert "1 Kontakt ohne Dauer" in section
        assert "überschritten" not in section

    def test_overrun_is_spelled_out_and_the_bar_is_capped(
        self, client, staff_user, facility, client_identified, doc_type_contact, time_budget_on
    ):
        case = _budget_case_with_contacts(
            facility, client_identified, doc_type_contact, staff_user, 60, [45, 30.5, None, None]
        )
        client.force_login(staff_user)

        section = _budget_section(client.get(reverse("core:case_detail", args=[case.pk])))

        assert "<dd>1 Std. 15,5 Min.</dd>" in section
        assert "<dd>-15,5 Min.</dd>" in section
        assert 'value="60" max="60"' in section
        assert "Das Zeitbudget ist überschritten." in section
        assert "2 Kontakte ohne Dauer" in section

    def test_exactly_used_up_is_not_an_overrun(
        self, client, staff_user, facility, client_identified, doc_type_contact, time_budget_on
    ):
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 60, [60])
        client.force_login(staff_user)

        section = _budget_section(client.get(reverse("core:case_detail", args=[case.pk])))

        assert "<dd>0 Min.</dd>" in section
        assert "überschritten" not in section
        assert "ohne Dauer" not in section

    def test_absurd_stored_duration_counts_as_missing(
        self, client, staff_user, facility, client_identified, doc_type_contact, time_budget_on
    ):
        """A huge stored value next to a decimal one must not break the case file."""
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 1, [10**400, 1.5])
        client.force_login(staff_user)

        section = _budget_section(client.get(reverse("core:case_detail", args=[case.pk])))

        assert "<dd>1,5 Min.</dd>" in section
        assert "1 Kontakt ohne Dauer" in section
        assert "Das Zeitbudget ist überschritten." in section

    def test_english_case_file(self, client, staff_user, facility, client_identified, doc_type_contact, time_budget_on):
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 90, [30.5])
        staff_user.preferred_language = "en"
        staff_user.save(update_fields=["preferred_language"])
        client.force_login(staff_user)

        section = _budget_section(client.get(reverse("core:case_detail", args=[case.pk]), HTTP_ACCEPT_LANGUAGE="en"))

        assert "<dd>1 h 30 min</dd>" in section
        assert "<dd>59.5 min</dd>" in section
        assert 'value="30.5" max="90"' in section


def _add_duration_field(document_type, field_type, *, name, sensitivity=""):
    template = FieldTemplate.objects.create(
        facility=document_type.facility,
        name=name,
        field_type=field_type,
        report_key="dauer_minuten",
        sensitivity=sensitivity,
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=template, sort_order=5)
    return template


@pytest.mark.django_db
class TestDurationBindingFollowsTheReport:
    """F5: the budget resolves the duration field by the reporting rule (Refs #2515)."""

    def test_second_binding_of_another_field_type_counts_nothing(
        self, staff_user, facility, client_identified, doc_type_contact
    ):
        _add_duration_field(doc_type_contact, FieldTemplate.FieldType.TEXT, name="Dauer als Text")
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 60, [45])

        budget = case_time_budget(case, staff_user)

        assert (budget.used, budget.contacts, budget.missing, budget.has_duration_field) == (0, 1, 1, False)

    def test_inactive_second_binding_does_not_block_the_field(
        self, staff_user, facility, client_identified, doc_type_contact
    ):
        template = _add_duration_field(doc_type_contact, FieldTemplate.FieldType.TEXT, name="Dauer alt")
        template.is_active = False
        template.save(update_fields=["is_active"])
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 60, [45])

        budget = case_time_budget(case, staff_user)

        assert (budget.used, budget.missing, budget.has_duration_field) == (45, 0, True)

    def test_text_field_alone_is_no_duration_field(self, staff_user, facility, client_identified):
        notes = DocumentType.objects.create(facility=facility, name="Notiz")
        _add_duration_field(notes, FieldTemplate.FieldType.TEXT, name="Dauer frei")
        case = Case.objects.create(facility=facility, client=client_identified, title="B", time_budget_minutes=30)
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=notes,
            occurred_at=timezone.now(),
            data_json={"dauer-frei": "20"},
        )

        budget = case_time_budget(case, staff_user)

        assert (budget.used, budget.contacts, budget.missing, budget.has_duration_field) == (0, 1, 1, False)

    def test_types_excluded_from_reports_still_count_for_the_case(self, staff_user, facility, client_identified):
        internal = DocumentType.objects.create(facility=facility, name="Intern", report_key="excluded")
        _add_duration_field(internal, FieldTemplate.FieldType.NUMBER, name="Dauer intern")
        case = _budget_case_with_contacts(facility, client_identified, internal, staff_user, 60, [])
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=internal,
            occurred_at=timezone.now(),
            data_json={"dauer-intern": 45},
        )

        assert case_time_budget(case, staff_user).used == 45


MIN_BUDGET_MESSAGE = "Das Zeitbudget muss mindestens eine Minute betragen."
MAX_BUDGET_MESSAGE = "Das Zeitbudget darf höchstens 10.000 Stunden betragen."


@pytest.mark.django_db
class TestBudgetFormInput:
    def _post(self, client, case, **budget):
        return client.post(reverse("core:case_update", args=[case.pk]), _edit_post(case, **budget))

    @pytest.mark.parametrize(
        ("hours", "minutes", "stored"),
        [("1", "0", 60), ("0", "1", 1), ("", "45", 45), ("2", "", 120), ("10000", "0", 600_000)],
    )
    def test_valid_hours_and_minutes(self, client, staff_user, time_budget_on, case_open, hours, minutes, stored):
        client.force_login(staff_user)

        response = self._post(client, case_open, time_budget_hours=hours, time_budget_remainder=minutes)

        assert response.status_code == 302
        case_open.refresh_from_db()
        assert case_open.time_budget_minutes == stored

    def test_both_fields_empty_removes_the_budget(self, client, staff_user, time_budget_on, case_open):
        case_open.time_budget_minutes = 90
        case_open.save(update_fields=["time_budget_minutes"])
        client.force_login(staff_user)

        assert self._post(client, case_open, time_budget_hours="", time_budget_remainder="").status_code == 302

        case_open.refresh_from_db()
        assert case_open.time_budget_minutes is None

    @pytest.mark.parametrize(
        ("hours", "minutes", "field", "message"),
        [
            ("0", "0", "time_budget_hours", MIN_BUDGET_MESSAGE),
            ("10000", "1", "time_budget_hours", MAX_BUDGET_MESSAGE),
            ("40000000", "0", "time_budget_hours", MAX_BUDGET_MESSAGE),
            ("1", "60", "time_budget_remainder", None),
            ("-1", "0", "time_budget_hours", None),
            ("0", "-1", "time_budget_remainder", None),
        ],
    )
    def test_invalid_input_keeps_the_stored_budget(
        self, client, staff_user, time_budget_on, case_open, hours, minutes, field, message
    ):
        case_open.time_budget_minutes = 90
        case_open.save(update_fields=["time_budget_minutes"])
        client.force_login(staff_user)

        response = self._post(client, case_open, time_budget_hours=hours, time_budget_remainder=minutes)

        assert response.status_code == 200
        errors = response.context["form"].errors
        assert set(errors) == {field}
        if message:
            assert errors[field] == [message]
        case_open.refresh_from_db()
        assert case_open.time_budget_minutes == 90

    def test_concurrent_budget_change_is_a_conflict(self, client, staff_user, lead_user, time_budget_on, case_open):
        client.force_login(staff_user)
        stale = _edit_post(case_open, time_budget_hours="1", time_budget_remainder="0")
        update_case(case_open, lead_user, time_budget_minutes=30)

        response = client.post(reverse("core:case_update", args=[case_open.pk]), stale)

        assert response.status_code == 200
        assert response.context["has_edit_conflict"]
        case_open.refresh_from_db()
        assert case_open.time_budget_minutes == 30

    def test_case_form_keeps_browser_validation(self, client, staff_user, time_budget_on, case_open):
        client.force_login(staff_user)

        for url in (reverse("core:case_create"), reverse("core:case_update", args=[case_open.pk])):
            html = client.get(url).content.decode()
            form_tag = re.search(r"<form[^>]*data-quick-template-form[^>]*>", html).group(0)
            assert "novalidate" not in form_tag


ROLE_NOTE = "Ist und Rest beruhen auf den Kontakten, die Ihre Rolle sehen darf."


@pytest.mark.django_db
class TestBudgetPerRole:
    """#2799: each role sums the contacts and duration fields it may see."""

    @pytest.fixture
    def case_with_high_contact(self, facility, client_identified, doc_type_contact, staff_user):
        high = DocumentType.objects.create(facility=facility, name="Hoch", sensitivity=DocumentType.Sensitivity.HIGH)
        _add_duration_field(high, FieldTemplate.FieldType.NUMBER, name="Dauer hoch", sensitivity="high")
        case = _budget_case_with_contacts(facility, client_identified, doc_type_contact, staff_user, 60, [30])
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=high,
            occurred_at=timezone.now(),
            data_json={"dauer-hoch": 45},
            created_by=staff_user,
        )
        return case

    def test_staff_and_lead_see_their_own_sum(self, staff_user, lead_user, case_with_high_contact):
        staff = case_time_budget(case_with_high_contact, staff_user)
        lead = case_time_budget(case_with_high_contact, lead_user)

        assert (staff.used, staff.remaining, staff.contacts, staff.missing) == (30, 30, 1, 0)
        assert (lead.used, lead.remaining, lead.contacts, lead.missing) == (75, -15, 2, 0)

    def test_case_file_names_the_role_basis_without_hinting_at_hidden_contacts(
        self, client, staff_user, time_budget_on, case_with_high_contact
    ):
        client.force_login(staff_user)

        section = _budget_section(client.get(reverse("core:case_detail", args=[case_with_high_contact.pk])))

        assert ROLE_NOTE in section
        assert "<dd>30 Min.</dd>" in section
        assert "überschritten" not in section
        assert "ohne Dauer" not in section

    def test_assistant_has_no_case_file(self, client, assistant_user, time_budget_on, case_with_high_contact):
        client.force_login(assistant_user)

        assert client.get(reverse("core:case_detail", args=[case_with_high_contact.pk])).status_code == 403

    def test_restricted_duration_field_counts_as_missing(self, staff_user, lead_user, facility, client_identified):
        elevated = DocumentType.objects.create(
            facility=facility, name="Erhöht", sensitivity=DocumentType.Sensitivity.ELEVATED
        )
        _add_duration_field(elevated, FieldTemplate.FieldType.NUMBER, name="Dauer geheim", sensitivity="high")
        case = Case.objects.create(facility=facility, client=client_identified, title="B", time_budget_minutes=60)
        Event.objects.create(
            facility=facility,
            case=case,
            client=client_identified,
            document_type=elevated,
            occurred_at=timezone.now(),
            data_json={"dauer-geheim": 20},
            created_by=lead_user,
        )

        staff = case_time_budget(case, staff_user)
        lead = case_time_budget(case, lead_user)

        assert (staff.used, staff.contacts, staff.missing, staff.has_duration_field) == (0, 1, 1, False)
        assert (lead.used, lead.contacts, lead.missing, lead.has_duration_field) == (20, 1, 0, True)


@pytest.mark.django_db
def test_facility_without_duration_field_shows_only_the_plan(
    client, staff_user, facility, client_identified, time_budget_on
):
    plain = DocumentType.objects.create(facility=facility, name="Notiz")
    case = _budget_case_with_contacts(facility, client_identified, plain, staff_user, 90, [None])
    client.force_login(staff_user)

    budget = case_time_budget(case, staff_user)
    section = _budget_section(client.get(reverse("core:case_detail", args=[case.pk])))

    assert (budget.has_duration_field, budget.contacts, budget.missing) == (False, 1, 1)
    assert "<dd>1 Std. 30 Min.</dd>" in section
    assert "Für die sichtbaren Kontakttypen ist kein Zeitdauerfeld verfügbar." in section
    assert "Rest" not in section and "<progress" not in section
    assert ROLE_NOTE not in section


@pytest.mark.django_db
def test_case_without_budget_shows_no_section_and_skips_the_sum(
    client, staff_user, time_budget_on, case_open, django_assert_num_queries
):
    with django_assert_num_queries(0):
        assert case_time_budget(case_open, staff_user) is None
    client.force_login(staff_user)

    assert b'data-testid="case-time-budget"' not in client.get(reverse("core:case_detail", args=[case_open.pk])).content


@pytest.mark.django_db
def test_facility_export_carries_the_budget(facility, case_open):
    case_open.time_budget_minutes = 45
    case_open.save(update_fields=["time_budget_minutes"])

    entries = build_facility_export(facility, with_file_hashes=False)["entities"]["cases"]

    assert [entry["time_budget_minutes"] for entry in entries if entry["id"] == str(case_open.pk)] == [45]


@pytest.mark.parametrize(
    ("stored", "minutes"),
    [
        (2**53 - 1, 2**53 - 1),
        (2**53, None),
        (-(2**53), None),
        (1e300, None),
        ("1" + "0" * 400, None),
        (45, 45),
        (30.5, 30.5),
    ],
)
def test_contact_duration_treats_values_beyond_the_limit_as_missing(stored, minutes):
    from core.services.case.time_budget import contact_duration

    assert contact_duration({"dauer": stored}, "dauer") == minutes


def test_summary_of_a_huge_and_a_decimal_duration_does_not_overflow():
    from core.services.case.time_budget import contact_duration, summarize_contact_time

    durations = [(contact_duration({"dauer": 10**400}, "dauer"), False), (1.5, True)]
    budget = summarize_contact_time(1, durations, has_duration_field=True)

    assert (budget.used, budget.billable, budget.missing, budget.level) == (1.5, 1.5, 1, "over")
