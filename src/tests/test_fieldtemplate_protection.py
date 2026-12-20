"""Tests für FieldTemplate-Löschschutz (Issue #356).

Verhindert Datenverlust: Eine FieldTemplate darf nicht hart gelöscht werden,
solange Events im selben Facility-Scope Werte unter ihrem Slug enthalten.
Soft-Delete (is_active=False) bleibt als Alternative verfügbar.
"""

import uuid

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.db import transaction
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.services.case.episodes import episode_basis_token
from core.services.case.workitems import workitem_form_state_token
from core.services.file_vault import safe_decrypt
from tests.test_admin_deletion_lock_order import _PROOF_FIELD, _logged_deletions, _notices, _proof
from tests.test_episode_workitem_dynamic_data import carrier as carrier
from tests.test_episode_workitem_dynamic_data import make_record


@pytest.mark.django_db
class TestFieldTemplateDeleteProtection:
    """Schutz vor Hard-Delete einer FieldTemplate, die in Events referenziert ist."""

    def test_delete_fieldtemplate_with_data_raises_protected_error(self, facility, staff_user, doc_type_contact):
        """Event.data_json enthält den Slug → ProtectedError beim delete()."""
        ft = FieldTemplate.objects.get(facility=facility, slug="dauer")
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 15},
            is_anonymous=True,
            created_by=staff_user,
        )

        with pytest.raises(ProtectedError) as excinfo, transaction.atomic():
            ft.delete()

        assert "Dauer" in str(excinfo.value.args[0])
        assert "dauer" in str(excinfo.value.args[0])
        assert FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_delete_fieldtemplate_without_data_succeeds(self, facility):
        """Keine Events mit dem Slug → Hard-Delete funktioniert."""
        ft = FieldTemplate.objects.create(
            facility=facility,
            name="Ungenutzt",
            field_type=FieldTemplate.FieldType.TEXT,
        )

        ft.delete()

        assert not FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_delete_fieldtemplate_with_only_empty_events_succeeds(self, facility, staff_user):
        """Events ohne Wert unter dem Slug blockieren nicht."""
        doc_type = DocumentType.objects.create(
            facility=facility,
            name="Andere Doku",
        )
        ft_unused = FieldTemplate.objects.create(
            facility=facility,
            name="Unbenutztes Feld",
            field_type=FieldTemplate.FieldType.TEXT,
        )
        DocumentTypeField.objects.create(document_type=doc_type, field_template=ft_unused, sort_order=0)
        Event.objects.create(
            facility=facility,
            document_type=doc_type,
            occurred_at=timezone.now(),
            data_json={"andere-key": "wert"},
            is_anonymous=True,
            created_by=staff_user,
        )

        ft_unused.delete()

        assert not FieldTemplate.objects.filter(pk=ft_unused.pk).exists()

    def test_deactivate_fieldtemplate_succeeds_with_data(self, facility, staff_user, doc_type_contact):
        """Soft-Delete via is_active=False bleibt auch mit Event-Daten möglich."""
        ft = FieldTemplate.objects.get(facility=facility, slug="dauer")
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 15},
            is_anonymous=True,
            created_by=staff_user,
        )

        ft.is_active = False
        ft.save()

        ft.refresh_from_db()
        assert ft.is_active is False
        # Der Soft-Delete darf die Löschung NICHT auslösen.
        assert FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_queryset_delete_blocks_with_data(self, facility, staff_user, doc_type_contact):
        """Auch Bulk-Delete via QuerySet löst den Schutz aus."""
        ft = FieldTemplate.objects.get(facility=facility, slug="dauer")
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 42},
            is_anonymous=True,
            created_by=staff_user,
        )

        with pytest.raises(ProtectedError), transaction.atomic():
            FieldTemplate.objects.filter(pk=ft.pk).delete()

        assert FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_cross_facility_data_does_not_block(self, facility, other_facility, staff_user):
        """Events in einer anderen Facility dürfen das Löschen nicht blockieren."""
        ft_a = FieldTemplate.objects.create(
            facility=facility,
            name="Dauer",
            field_type=FieldTemplate.FieldType.NUMBER,
        )
        other_doc = DocumentType.objects.create(
            facility=other_facility,
            name="OtherKontakt",
        )
        other_ft = FieldTemplate.objects.create(
            facility=other_facility,
            name="Dauer",
            field_type=FieldTemplate.FieldType.NUMBER,
        )
        DocumentTypeField.objects.create(document_type=other_doc, field_template=other_ft, sort_order=0)

        other_user = staff_user
        Event.objects.create(
            facility=other_facility,
            document_type=other_doc,
            occurred_at=timezone.now(),
            data_json={"dauer": 5},
            is_anonymous=True,
            created_by=other_user,
        )

        # ft_a (im Hauptfacility) darf gelöscht werden — keine Events dort.
        ft_a.delete()
        assert not FieldTemplate.objects.filter(pk=ft_a.pk).exists()

    def test_facility_cascade_is_not_blocked_by_signal(self, facility, staff_user, doc_type_contact):
        """Facility-Cascade löst den FieldTemplate-Schutz nicht aus.

        Hintergrund: Beim Löschen einer Facility werden sowohl ihre FieldTemplates
        als auch ihre Events gelöscht. Unser Signal darf diesen Cascade nicht
        blockieren — Events werden in derselben Operation mitentfernt, es entsteht
        kein Datenverlust. (``origin`` ist die Facility, nicht die FieldTemplate.)
        """
        ft = FieldTemplate.objects.get(facility=facility, slug="dauer")
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 99},
            is_anonymous=True,
            created_by=staff_user,
        )

        # Events vorab entfernen (ungleicher on_delete-Typ: Event→DocumentType=PROTECT blockiert sonst
        # den Facility-Cascade — unabhängig von unserem FieldTemplate-Schutz).
        Event.objects.filter(facility=facility).delete()

        # Facility-Cascade darf jetzt NICHT durch unseren FieldTemplate-Schutz scheitern.
        # (Falls das Signal naiv prüfte, würde es den Slug zwar nicht mehr in Events finden —
        #  der wichtigere Test ist: Origin-Heuristik greift für nicht-direkte Cascades.)
        facility.delete()

        assert not FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_cascade_origin_heuristic_allows_non_fieldtemplate_delete(self, facility, staff_user, doc_type_contact):
        """Auch bei bestehenden Events im Facility-Scope blockiert ein nicht-direkter Delete nicht.

        Szenario: Ein Nicht-FieldTemplate-Origin (z.B. theoretischer Cascade oder manuelle
        Löschung eines Dokumenttyps) erreicht das FieldTemplate-pre_delete. Da ``origin``
        keine FieldTemplate ist, wird die Schutzprüfung übersprungen.
        """
        ft = FieldTemplate.objects.get(facility=facility, slug="dauer")
        Event.objects.create(
            facility=facility,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={"dauer": 77},
            is_anonymous=True,
            created_by=staff_user,
        )

        # Signal manuell mit Origin=DocumentType feuern — Schutz darf NICHT greifen.
        from django.db.models.signals import pre_delete

        # Sollte nicht werfen (kein direkter FieldTemplate-Delete).
        pre_delete.send(sender=FieldTemplate, instance=ft, origin=doc_type_contact, using="default")


@pytest.mark.django_db
class TestFieldTemplateDeleteProtectionClientCase:
    """M2/Final-Review B (Refs #1058): Personen und Fälle tragen seit den
    entitätsübergreifenden dynamischen Feldern dieselben (auch verschlüsselten)
    Werte unter dem Slug wie Ereignisse. Der Löschschutz kannte nur
    ``Event.data_json`` — Client-/Case-Werte wären verwaist zurückgeblieben."""

    def test_delete_with_client_data_raises_protected_error(self, facility, staff_user):
        ft = FieldTemplate.objects.create(facility=facility, name="Diagnose", field_type=FieldTemplate.FieldType.TEXT)
        Client.objects.create(
            facility=facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym="Schutz-P-01",
            data_json={ft.slug: "wert"},
            created_by=staff_user,
        )

        with pytest.raises(ProtectedError) as excinfo, transaction.atomic():
            ft.delete()

        assert ft.slug in str(excinfo.value.args[0])
        assert FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_delete_with_case_data_raises_protected_error(self, facility, staff_user, client_identified):
        ft = FieldTemplate.objects.create(facility=facility, name="Verlauf", field_type=FieldTemplate.FieldType.TEXT)
        Case.objects.create(
            facility=facility,
            client=client_identified,
            title="Schutz-Fall",
            status=Case.Status.OPEN,
            data_json={ft.slug: "wert"},
            created_by=staff_user,
        )

        with pytest.raises(ProtectedError) as excinfo, transaction.atomic():
            ft.delete()

        assert ft.slug in str(excinfo.value.args[0])
        assert FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_client_data_in_other_facility_does_not_block(self, facility, other_facility, staff_user):
        ft = FieldTemplate.objects.create(facility=facility, name="Nur hier", field_type=FieldTemplate.FieldType.TEXT)
        Client.objects.create(
            facility=other_facility,
            contact_stage=Client.ContactStage.IDENTIFIED,
            pseudonym="Fremd-P-01",
            data_json={ft.slug: "wert"},
            created_by=staff_user,
        )

        ft.delete()

        assert not FieldTemplate.objects.filter(pk=ft.pk).exists()


ROUTES = ["admin-single", "admin-bulk", "configuration"]


def _delete_over_http(client, route, *templates):
    """Post the confirmed deletion of *templates* the way a browser does."""
    if route == "configuration":
        (template,) = templates
        return client.post(reverse("core:config_fieldtemplate_delete", args=[template.pk]), HTTP_ACCEPT_LANGUAGE="de")
    if route == "admin-single":
        (template,) = templates
        path = reverse("admin:core_fieldtemplate_delete", args=[template.pk])
        return client.post(path, {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")
    path = reverse("admin:core_fieldtemplate_changelist")
    data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(template.pk) for template in templates]}
    page = client.post(path, data, HTTP_ACCEPT_LANGUAGE="de")
    assert page.status_code == 200
    proof = _proof(page)
    assert proof
    return client.post(path, {**data, "post": "yes", _PROOF_FIELD: proof}, HTTP_ACCEPT_LANGUAGE="de")


def _deletion_audits(pk):
    return AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(pk)).count()


def _assert_kept_without_trace(template):
    assert FieldTemplate.objects.filter(pk=template.pk).exists()
    assert _logged_deletions(template.pk) == []
    assert _deletion_audits(template.pk) == 0


@pytest.mark.django_db
class TestFieldTemplateDeleteProtectionEpisodeWorkItem:
    """Refs #3357: a value only an episode or only a work item holds blocks the deletion as well."""

    @pytest.mark.parametrize("trashed", [False, True], ids=["live", "trashed"])
    @pytest.mark.parametrize("bulk", [False, True], ids=["instance", "queryset"])
    def test_delete_with_carrier_data_raises_protected_error(self, carrier, bulk, trashed):
        template = carrier[4]
        make_record(carrier, is_deleted=trashed)

        with pytest.raises(ProtectedError) as excinfo, transaction.atomic():
            (FieldTemplate.objects.filter(pk=template.pk) if bulk else template).delete()

        assert template.slug in str(excinfo.value.args[0])
        assert FieldTemplate.objects.filter(pk=template.pk).exists()

    def test_cascade_from_the_facility_stays_unchecked(self, carrier, facility):
        from django.db.models.signals import pre_delete

        make_record(carrier)

        pre_delete.send(sender=FieldTemplate, instance=carrier[4], origin=facility, using="default")

    @pytest.mark.parametrize("route", ROUTES)
    def test_refused_deletion_reports_reason_and_deactivation(self, client, admin_user, carrier, route):
        template = carrier[4]
        make_record(carrier)
        client.force_login(admin_user)

        response = _delete_over_http(client, route, template)

        assert response.status_code == 302
        notices = _notices(response)
        assert {level for level, _text in notices} == {message_levels.ERROR}
        assert any(f"Daten unter dem Slug „{template.slug}“" in text for _level, text in notices)
        if route == "configuration":
            page = client.get(response.url, HTTP_ACCEPT_LANGUAGE="de").content.decode()
            assert 'data-testid="fieldtemplate-deactivate-btn"' in page
        else:
            assert "Feldvorlage deaktivieren" in notices[0][1]
        _assert_kept_without_trace(template)

    def test_mixed_bulk_deletion_keeps_the_unused_template_too(self, client, admin_user, carrier, facility):
        """The unused row sorts first, so its deletion and log entries have to be rolled back."""
        used = carrier[4]
        unused = FieldTemplate.objects.create(pk=uuid.UUID(int=1), facility=facility, name="Unused")
        assert str(unused.pk) < str(used.pk)
        make_record(carrier)
        client.force_login(admin_user)

        response = _delete_over_http(client, "admin-bulk", used, unused)

        assert response.status_code == 302
        ((level, text),) = _notices(response)
        assert level == message_levels.ERROR
        assert used.name in text and "Feldvorlage deaktivieren" in text
        _assert_kept_without_trace(used)
        _assert_kept_without_trace(unused)

    @pytest.mark.parametrize("route", ROUTES)
    def test_same_slug_in_another_facility_does_not_block(self, client, admin_user, carrier, second_facility, route):
        """Values of the first facility protect its template, not the namesake of the second one."""
        own = carrier[4]
        make_record(carrier)
        namesake = FieldTemplate.objects.create(facility=second_facility, name=own.name, slug=own.slug)
        admin_user.facility = second_facility
        admin_user.save()
        client.force_login(admin_user)

        response = _delete_over_http(client, route, namesake)

        assert response.status_code == 302
        assert [level for level, _text in _notices(response)] == [message_levels.SUCCESS]
        assert not FieldTemplate.objects.filter(pk=namesake.pk).exists()
        assert _deletion_audits(namesake.pk) == 1
        with pytest.raises(ProtectedError), transaction.atomic():
            own.delete()

    @pytest.mark.parametrize("route", ROUTES)
    def test_value_survives_editing_after_a_refused_deletion(
        self, client, admin_user, staff_user, case_open, carrier, route
    ):
        kind, _model, _kwargs, doc_type, template, _assignment = carrier
        record = make_record(carrier)
        client.force_login(admin_user)
        _delete_over_http(client, route, template)

        client.force_login(staff_user)
        record.refresh_from_db()
        url_kwargs = {"pk": record.pk} | ({"case_pk": case_open.pk} if kind == "episode" else {})
        url = reverse(f"core:{kind}_update", kwargs=url_kwargs)
        assert "Secret detail" in client.get(url).content.decode()
        payload = {"title": "Edited title", "document_type": str(doc_type.pk), template.slug: "Secret detail"}
        if kind == "episode":
            payload |= {"basis_token": episode_basis_token(record), "started_at": record.started_at.isoformat()}
        else:
            payload |= {
                "item_type": record.item_type,
                "priority": record.priority,
                "expected_updated_at": record.updated_at.isoformat(),
                "expected_form_state": workitem_form_state_token(record),
            }
        response = client.post(url, payload)

        assert response.status_code == 302
        record.refresh_from_db()
        assert record.title == "Edited title"
        assert safe_decrypt(record.data_json[template.slug]) == "Secret detail"
        assert FieldTemplate.objects.filter(pk=template.pk).exists()
