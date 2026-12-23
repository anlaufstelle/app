"""Field templates that still carry data cannot be deleted (Refs #356).

A hard delete is refused while a record of the same facility holds a value
under the slug of the template. Deactivating it (``is_active=False``) stays
possible.
"""

import re
import uuid

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.db import transaction
from django.db.models import ProtectedError
from django.urls import reverse
from django.utils import timezone, translation

from core.models import (
    AuditLog,
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    Episode,
    Event,
    FieldTemplate,
    KnowledgeArticleRevision,
    WorkItem,
)
from core.services.case.episodes import episode_basis_token
from core.services.case.workitems import workitem_form_state_token
from core.services.config.delete_blockers import field_template_delete_blockers
from core.services.file_vault import safe_decrypt
from tests._field_deletion_helpers import PROOF_FIELD, listing_proof, logged_deletions, make_record, response_notices
from tests._field_deletion_helpers import carrier as carrier
from tests.conftest import _published_knowledge_article


@pytest.mark.django_db
class TestFieldTemplateDeleteProtection:
    """A field template with values in events survives a hard delete."""

    def test_delete_fieldtemplate_with_data_raises_protected_error(self, facility, staff_user, doc_type_contact):
        """An event holds a value under the slug: ``delete()`` raises ``ProtectedError``."""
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
        """No event uses the slug: the hard delete works."""
        ft = FieldTemplate.objects.create(
            facility=facility,
            name="Ungenutzt",
            field_type=FieldTemplate.FieldType.TEXT,
        )

        ft.delete()

        assert not FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_delete_fieldtemplate_with_only_empty_events_succeeds(self, facility, staff_user):
        """Events without a value under the slug do not block."""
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
        """Deactivating stays possible while events hold values."""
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
        # Deactivating must not delete the template.
        assert FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_queryset_delete_blocks_with_data(self, facility, staff_user, doc_type_contact):
        """A bulk delete through the queryset is refused as well."""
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
        """Events of another facility do not block the deletion."""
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

        # ft_a belongs to the first facility, which has no events.
        ft_a.delete()
        assert not FieldTemplate.objects.filter(pk=ft_a.pk).exists()

    def test_facility_cascade_is_not_blocked_by_signal(self, facility, staff_user, doc_type_contact):
        """The cascade from a deleted facility passes the protection.

        It removes the events together with the templates, so no value is
        orphaned. ``origin`` is the facility, not the field template.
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

        # Remove the events first: Event.document_type is PROTECT and would stop the
        # cascade regardless of the protection tested here.
        Event.objects.filter(facility=facility).delete()

        # With the events gone this only shows that the cascade works; the next test
        # covers the check of the origin while an event still holds a value.
        facility.delete()

        assert not FieldTemplate.objects.filter(pk=ft.pk).exists()

    def test_cascade_origin_heuristic_allows_non_fieldtemplate_delete(self, facility, staff_user, doc_type_contact):
        """A deletion started elsewhere is not checked, even while an event holds a value.

        ``origin`` is not a field template here, for example the document type
        whose deletion reaches the template.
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

        # Send the signal by hand with a document type as its origin.
        from django.db.models.signals import pre_delete

        # Must not raise.
        pre_delete.send(sender=FieldTemplate, instance=ft, origin=doc_type_contact, using="default")


@pytest.mark.django_db
class TestFieldTemplateDeleteProtectionClientCase:
    """Refs #1058: persons and cases hold values under the slug like events do.

    Checking only ``Event.data_json`` would leave their values orphaned.
    """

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
    proof = listing_proof(page)
    assert proof
    return client.post(path, {**data, "post": "yes", PROOF_FIELD: proof}, HTTP_ACCEPT_LANGUAGE="de")


def _deletion_audits(pk):
    return AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(pk)).count()


def _assert_kept_without_trace(template):
    assert FieldTemplate.objects.filter(pk=template.pk).exists()
    assert logged_deletions(template.pk) == []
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

    def test_a_carrier_without_an_expected_entity_type_is_counted(self, carrier, monkeypatch):
        """Persons, cases and events declare none either; a new carrier that forgets it must not be skipped."""
        model, template = carrier[1], carrier[4]
        record = make_record(carrier)
        monkeypatch.delattr(model, "dynamic_entity_type")

        with pytest.raises(ProtectedError), transaction.atomic():
            template.delete()

        assert FieldTemplate.objects.filter(pk=template.pk).exists()
        assert model.objects.filter(pk=record.pk).exists()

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
        notices = response_notices(response)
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
        ((level, text),) = response_notices(response)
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
        assert [level for level, _text in response_notices(response)] == [message_levels.SUCCESS]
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


@pytest.mark.django_db
class TestRefusalNamesTheKindsOfRecords:
    """Refs #3357: the refusal says where and how many values remain, without details of the records."""

    @pytest.fixture
    def template(self, facility):
        return FieldTemplate.objects.create(facility=facility, name="Shoe size", slug="shoe-size")

    @pytest.fixture
    def add_value(self, facility, staff_user, lead_user, client_identified, case_open, doc_type_contact, template):
        data = {template.slug: "Value-4711"}
        shared = {"facility": facility, "created_by": staff_user, "data_json": data}

        def add(kind):
            if kind == "person":
                return Client.objects.create(pseudonym=f"Person-4711-{Client.objects.count()}", **shared)
            if kind == "case":
                return Case.objects.create(client=client_identified, title="Case-4711", **shared)
            if kind == "event":
                return Event.objects.create(
                    client=client_identified, document_type=doc_type_contact, occurred_at=timezone.now(), **shared
                )
            if kind == "episode":
                return Episode.objects.create(
                    case=case_open,
                    title="Episode-4711",
                    started_at=timezone.localdate(),
                    created_by=staff_user,
                    data_json=data,
                )
            if kind == "workitem":
                return WorkItem.objects.create(title="Task-4711", **shared)
            article = _published_knowledge_article(lead_user, "Article-4711")
            return KnowledgeArticleRevision.objects.create(article=article, facility=facility, data_json=data)

        return add

    @staticmethod
    def _refusal(template):
        with pytest.raises(ProtectedError) as excinfo, transaction.atomic():
            template.delete()
        return str(excinfo.value.args[0])

    KINDS = {
        "person": ("1 Person enthält {data}.", "1 person contains {data}."),
        "case": ("1 Fall enthält {data}.", "1 case contains {data}."),
        "event": ("1 Ereignis(se) enthalten {data}.", "1 event(s) contain {data}."),
        "episode": ("Episoden: 1 Datensatz/Datensätze enthalten {data}.", "Episodes: 1 record(s) contain {data}."),
        "workitem": (
            "Arbeitsaufträge: 1 Datensatz/Datensätze enthalten {data}.",
            "Work items: 1 record(s) contain {data}.",
        ),
        "article": (
            "1 Wissensartikel enthält in mindestens einer Fassung {data}.",
            "1 knowledge article contains {data} in at least one version.",
        ),
    }

    @pytest.mark.parametrize("language", ["de", "en"])
    @pytest.mark.parametrize("kind", KINDS)
    def test_only_the_kind_that_holds_a_value_is_named(self, template, add_value, kind, language):
        add_value(kind)
        german, english = self.KINDS[kind]
        reason = {
            "de": german.format(data="Daten unter dem Slug „shoe-size“"),
            "en": english.format(data='data under the slug "shoe-size"'),
        }[language]

        with translation.override(language):
            assert field_template_delete_blockers(template) == [reason]
            assert (
                self._refusal(template)
                == {
                    "de": f"Feldvorlage „Shoe size“ kann nicht gelöscht werden. {reason} Stattdessen können Sie die "
                    "Feldvorlage deaktivieren.",
                    "en": f'Field template "Shoe size" cannot be deleted. {reason} You can deactivate the field '
                    "template instead.",
                }[language]
            )

    def test_every_kind_is_counted_without_details(self, template, add_value):
        """The administration says the same as the configuration page."""
        kinds = ("person", "person", "case", "event", "event", "event", "episode", "workitem", "article", "article")
        records = [add_value(kind) for kind in kinds]
        KnowledgeArticleRevision.objects.create(
            article=records[-1].article, facility=template.facility, data_json={template.slug: "Value-4711"}
        )

        with translation.override("de"):
            message = self._refusal(template)
            reasons = field_template_delete_blockers(template)

        assert [re.findall(r"\d+", reason) for reason in reasons] == [["2"], ["3"], ["2"], ["1"], ["1"], ["1"]]
        # An article counts once, however many of its versions hold a value.
        assert reasons[0] == "2 Wissensartikel enthalten in mindestens einer Fassung Daten unter dem Slug „shoe-size“."
        assert " ".join(reasons) in message
        assert "is_active" not in message and "False" not in message
        assert "4711" not in message
        assert not any(str(record.pk) in message for record in records)

    def test_records_in_the_trash_are_mentioned(self, template, add_value):
        client = add_value("person")
        Client.objects.filter(pk=client.pk).update(is_deleted=True)

        with translation.override("de"):
            message = self._refusal(template)

        assert "1 Person enthält Daten unter dem Slug „shoe-size“. Davon liegt 1 Person im Papierkorb." in message
