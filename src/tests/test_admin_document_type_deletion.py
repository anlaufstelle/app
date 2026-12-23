"""An entry is saved while the admin deletes its document type (Refs #3360).

The confirmed deletion reads what refers to the type and then waits for the
protection gate, which every writer of such an entry holds. Behind the gate the
type has got its first entry, and Django refuses to delete it. That answer is
the one of every other overtaken deletion, not a server error.
"""

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.models import LogEntry
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog, DocumentType, Event, KnowledgeArticle
from core.services.audit.chain import verify_chain
from core.services.events import create_event
from core.services.knowledge import save_article
from core.services.knowledge_schema import ensure_knowledge_schema
from tests._field_deletion_helpers import response_notices
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_account_change_lock_cycles import _browser, _is_insert_into, _status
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
