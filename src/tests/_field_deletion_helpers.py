"""Shared by the tests about protected field templates, admin deletions and dynamic fields.

``carrier`` is a pytest fixture: import it as ``carrier as carrier`` into the
test module that requests it.
"""

import html
import re

import pytest
from cryptography.fernet import Fernet
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import DELETION, LogEntry
from django.contrib.messages import get_messages
from django.utils import timezone

from core.models import AuditLog, DocumentType, DocumentTypeField, Episode, FieldTemplate, WorkItem

# The form field of the confirmation page that carries the signed listing.
PROOF_FIELD = "_confirmed_selection"
USER_CHANGELIST = "/admin-mgmt/core/user/"
DELETED = (message_levels.SUCCESS, "Erfolgreich 1 Benutzer gelöscht.")


def listing_proof(page):
    """The signed listing in the form of a confirmation page, as a browser posts it back; ``None`` without one."""
    found = re.search(rf'<input type="hidden" name="{PROOF_FIELD}" value="([^"]+)">', page.content.decode())
    return html.unescape(found.group(1)) if found else None


def response_notices(response):
    """Level and text of every message the response leaves for the next page."""
    return [(message.level, str(message.message)) for message in get_messages(response.wsgi_request)]


def logged_deletions(pk):
    """The accounts the admin history names for the deletion of this object."""
    return list(LogEntry.objects.filter(action_flag=DELETION, object_id=str(pk)).values_list("user_id", flat=True))


def deletion_rows(target):
    return list(
        AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(target)).values_list(
            "facility_id", "target_type"
        )
    )


def delete_action(client, pks, *, confirm=None):
    """Post the delete action; *confirm* is the confirmation page whose form confirms it, or a proof string."""
    data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(pk) for pk in pks]}
    if confirm is not None:
        data["post"] = "yes"
        proof = confirm if isinstance(confirm, str) else listing_proof(confirm)
        if proof is not None:
            data[PROOF_FIELD] = proof
    return client.post(USER_CHANGELIST, data, HTTP_ACCEPT_LANGUAGE="de")


def template_form(template, *, active):
    data = {
        "name": template.name,
        "document_type": template.document_type_id,
        "expected_type": template.document_type_id,
        "sort_order": 0,
    }
    if active:
        data["is_active"] = "on"
    return data


@pytest.fixture(params=["episode", "workitem"])
def carrier(request, facility, case_open, staff_user, settings):
    settings.ENCRYPTION_KEYS = Fernet.generate_key().decode()
    kind = request.param
    doc_type = DocumentType.objects.create(facility=facility, name=f"Dynamic {kind}", entity_type=kind)
    field = FieldTemplate.objects.create(
        facility=facility, name="Protected detail", slug="protected-detail", field_type="textarea", is_encrypted=True
    )
    assignment = DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
    model = Episode if kind == "episode" else WorkItem
    kwargs = {"case": case_open, "started_at": timezone.localdate()} if kind == "episode" else {"facility": facility}
    return kind, model, kwargs | {"created_by": staff_user, "title": "Dynamic record"}, doc_type, field, assignment


def make_record(carrier, **overrides):
    _kind, model, kwargs, doc_type, field, _assignment = carrier
    return model.objects.create(
        **(kwargs | {"document_type": doc_type, "data_json": {field.slug: "Secret detail"}} | overrides)
    )
