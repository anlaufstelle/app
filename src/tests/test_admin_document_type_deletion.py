"""An entry is saved while the admin deletes its document type (Refs #3360).

The confirmed deletion reads what refers to the type and then waits for the
protection gate, which every writer of such an entry holds. Behind the gate the
type has got its first entry, and Django refuses to delete it. That answer is
the one of every other overtaken deletion, not a server error.
"""

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import LogEntry
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import capfirst

from core.models import AuditLog, DocumentType, Event, KnowledgeArticle
from core.services.audit.chain import verify_chain
from core.services.events import create_event
from core.services.knowledge import save_article
from core.services.knowledge_schema import ensure_knowledge_schema
from tests._field_deletion_helpers import PROOF_FIELD, listing_proof, response_notices
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import _browser, _is_insert_into, _status
from tests.test_admin_bulk_deletion_without_rows import CONFIRM
from tests.test_facility_deletion_late_arrivals import REFUSED
from tests.test_knowledge_trash import VALUES

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]


def _article(facility, author):
    """The foreign key of an article restricts the deletion."""
    with transaction.atomic():
        document_type = ensure_knowledge_schema(facility)
    return document_type, KnowledgeArticle, lambda: save_article(facility, author, VALUES, document_type=document_type)


def _contact(facility, author):
    """The foreign key of a contact protects the type."""
    document_type = DocumentType.objects.create(facility=facility, name="Contact")
    return document_type, Event, lambda: create_event(facility, author, document_type, timezone.now(), {})


@pytest.fixture
def deletion(super_admin_user):
    """The confirmed deletion as a job; it returns the status and the notices of the page."""
    browser = _browser(super_admin_user)
    browser.defaults["HTTP_ACCEPT_LANGUAGE"] = "de"

    def prepare(document_type):
        def delete():
            response = browser.post(reverse("admin:core_documenttype_delete", args=[document_type.pk]), {"post": "yes"})
            return _status(response), response_notices(response)

        return delete

    return prepare


@pytest.fixture
def bulk_deletion(super_admin_user):
    """The same for the action of the list; its confirmation page is opened before the job starts."""
    browser = _browser(super_admin_user)
    changelist = reverse("admin:core_documenttype_changelist")

    def prepare(*document_types):
        data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(chosen.pk) for chosen in document_types]}
        page = browser.post(changelist, data)
        assert CONFIRM in page.content.decode()
        return lambda: browser.post(changelist, data | {"post": "yes", PROOF_FIELD: listing_proof(page)})

    return prepare


@pytest.mark.parametrize("entry", [_article, _contact], ids=["article", "contact"])
def test_the_first_entry_of_the_type_refuses_the_deletion(facility, lead_user, deletion, entry):
    document_type, model, save = entry(facility, lead_user)

    results = run_sessions(
        Session("entry", lambda: save()._meta.model, park_after=_is_insert_into(model._meta.db_table)),
        Session("deletion", deletion(document_type)),
    )

    assert results == {"entry": model, "deletion": REFUSED}
    assert model.objects.get().document_type == document_type
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()
    assert not LogEntry.objects.exists()
    for scope in (facility, None):
        chain = verify_chain(scope)
        assert chain.ok, chain.breaks
    # Another attempt shows the entry on the confirmation page and offers no deletion.
    status, _notices_of_the_first_attempt = deletion(document_type)()
    assert status == 200
    assert DocumentType.objects.filter(pk=document_type.pk).exists()


@pytest.mark.parametrize("entry", [_article, _contact], ids=["article", "contact"])
def test_a_type_without_entries_is_deleted(facility, lead_user, deletion, entry):
    document_type, _model, _save = entry(facility, lead_user)

    status, notices = deletion(document_type)()

    assert (status, [level for level, _text in notices]) == (302, [message_levels.SUCCESS])
    assert not DocumentType.objects.filter(pk=document_type.pk).exists()


@pytest.mark.parametrize("entry", [_article, _contact], ids=["article", "contact"])
def test_the_first_entry_of_one_type_keeps_the_whole_selection(facility, lead_user, bulk_deletion, entry):
    """The action counts behind the locks: it names the entry on the page and offers no confirmation any more."""
    document_type, model, save = entry(facility, lead_user)
    unused = DocumentType.objects.create(facility=facility, name="Unused")

    results = run_sessions(
        Session("entry", lambda: save()._meta.model, park_after=_is_insert_into(model._meta.db_table)),
        Session("deletion", bulk_deletion(document_type, unused)),
    )

    assert results["entry"] == model
    page = results["deletion"]
    assert (page.status_code, response_notices(page)) == (200, [])
    (obstacle,) = page.context["protected"]
    assert str(capfirst(model._meta.verbose_name)) in obstacle
    assert CONFIRM not in page.content.decode()
    assert model.objects.get().document_type == document_type
    assert DocumentType.objects.filter(pk__in=[document_type.pk, unused.pk]).count() == 2
    assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()
    assert not LogEntry.objects.exists()
    for scope in (facility, None):
        chain = verify_chain(scope)
        assert chain.ok, chain.breaks


@pytest.mark.parametrize("entry", [_article, _contact], ids=["article", "contact"])
def test_a_selection_without_entries_is_deleted(facility, lead_user, bulk_deletion, entry):
    document_type, _model, _save = entry(facility, lead_user)
    unused = DocumentType.objects.create(facility=facility, name="Unused")

    response = bulk_deletion(document_type, unused)()

    assert response.status_code == 302
    assert [level for level, _text in response_notices(response)] == [message_levels.SUCCESS]
    assert not DocumentType.objects.filter(pk__in=[document_type.pk, unused.pk]).exists()
