"""The database aborts the deletion of an account while it takes its locks (Refs #3359).

An import that updates a configuration package writes the quick templates
first and rewrites the records of the changed document types at the end. The
deletion of an account locks the records it clears in the shared order, the
cases before the quick templates. The two close a cycle, and PostgreSQL aborts
one of them with ``40P01``.

An aborted deletion says that it was overtaken, like one that new entries
overtook. It deletes nothing and does not try again on its own.
"""

from unittest.mock import patch

import pytest
import yaml
from django.contrib import messages as message_levels
from django.contrib.admin.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import OperationalError
from django.test import Client as HttpClient
from django.urls import reverse

from core.models import AuditLog, Case, Client, DocumentType, FieldTemplate, QuickTemplate, User
from core.services.audit.chain import verify_chain
from tests._lock_cycle_helpers import Session, run_sessions
from tests.test_admin_deletion_lock_cycles import _account, _is_row_lock_on, _is_update_of, both_deletions
from tests.test_admin_deletion_lock_order import _delete_action, _notices

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

A = AuditLog.Action
IMPORT_PAGE = "core:config_package_import"
REFUSED = [
    (
        message_levels.ERROR,
        "Die Löschung wurde nicht ausgeführt: Während des Löschens kamen neue Einträge hinzu, die auf die "
        "Auswahl verweisen. Bitte versuchen Sie es erneut.",
    )
]


@pytest.fixture
def account(facility):
    return _account(facility, "deleted-account")


@pytest.fixture
def other_account(second_facility):
    return _account(second_facility, "deleted-account-elsewhere")


@pytest.fixture
def records(facility, account):
    """A case the account leads and a quick template it created, both of the type the package changes."""
    kind = DocumentType.objects.create(
        facility=facility, slug="support", name="Support", entity_type=DocumentType.EntityType.CASE
    )
    person = Client.objects.create(
        facility=facility, pseudonym="Led by the account", contact_stage=Client.ContactStage.IDENTIFIED
    )
    case = Case.objects.create(facility=facility, client=person, title="Support", document_type=kind, lead_user=account)
    template = QuickTemplate.objects.create(
        facility=facility, document_type=kind, name="First talk", sort_order=1, created_by=account
    )
    return case, template


@pytest.fixture
def package_import(admin_user, records):
    """The confirmed import as a job; it adds a field to the type and moves the quick template."""
    package = {
        "schema_version": 2,
        "field_templates": [{"slug": "topic", "name": "Topic", "field_type": "text"}],
        "document_types": [
            {
                "slug": "support",
                "name": "Support",
                "entity_type": "case",
                "field_refs": [{"template_slug": "topic"}],
            }
        ],
        "quick_templates": [{"document_type": "support", "name": "First talk", "sort_order": 2}],
    }
    browser = HttpClient(raise_request_exception=False)
    browser.force_login(admin_user)
    path = reverse(IMPORT_PAGE)
    file = SimpleUploadedFile("package.yaml", yaml.safe_dump(package).encode())
    draft = browser.post(path, {"action": "upload", "file": file}).context["draft_token"]
    selection = {"scope": "all", "on_existing": "update", "include_quick_templates": "on"}
    preview = browser.post(path, {"action": "preview", "draft": draft} | selection)
    assert preview.context["report"].quick_templates.updated == ["support/First talk"]

    def run():
        response = browser.post(path, {"action": "confirm", "draft": preview.context["draft_token"]})
        return response.status_code

    return run


@pytest.fixture
def deletion(super_admin_user, account, other_account):
    """The confirmed deletion as a job; it returns the status and the notices of the page."""

    def prepare(bulk):
        browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de", raise_request_exception=False)
        browser.force_login(super_admin_user)
        pks = [account.pk, other_account.pk]
        page = _delete_action(browser, pks) if bulk else None

        def run():
            if bulk:
                response = _delete_action(browser, pks, confirm=page)
            else:
                response = browser.post(reverse("admin:core_user_delete", args=[account.pk]), {"post": "yes"})
            return response.status_code, _notices(response) if response.status_code == 302 else None

        return run

    return prepare


@both_deletions
def test_the_aborted_deletion_answers_as_an_overtaken_one(
    facility, second_facility, account, other_account, records, package_import, deletion, bulk
):
    case, template = records
    attempts = []

    def locks_the_cases(sql, params):
        if _is_row_lock_on("core_case")(sql, params):
            attempts.append(sql)
        return False

    results = run_sessions(
        # The quick template is written, the cases of the type are next.
        Session("import", package_import, park_after=_is_update_of("core_quicktemplate"), deadlock_timeout="15s"),
        Session("deletion", deletion(bulk), park_after=locks_the_cases, deadlock_timeout="1s"),
    )

    assert results == {"import": 200, "deletion": (302, REFUSED)}
    assert len(attempts) == 1
    assert User.objects.filter(pk__in=[account.pk, other_account.pk]).count() == 2
    case.refresh_from_db()
    template.refresh_from_db()
    assert (case.lead_user, template.created_by) == (account, account)
    assert not AuditLog.objects.filter(action=A.CONFIG_DELETE).exists()
    assert not LogEntry.objects.exists()
    # The other side went through.
    assert template.sort_order == 2
    assert FieldTemplate.objects.filter(facility=facility, slug="topic").exists()
    for scope in (facility, second_facility):
        chain = verify_chain(scope)
        assert chain.ok, chain.breaks


def test_the_same_deletion_succeeds_afterwards(account, records, package_import, deletion):
    assert package_import() == 200

    status, notices = deletion(False)()

    assert (status, [level for level, _text in notices]) == (302, [message_levels.SUCCESS])
    assert not User.objects.filter(pk=account.pk).exists()


def test_any_other_database_error_surfaces(account, records, deletion):
    """Only the abort counts as overtaken; everything else stays a server error."""
    with patch("core.services.audit.chain.lock_chains", side_effect=OperationalError("connection lost")):
        assert deletion(False)() == (500, None)
    assert User.objects.filter(pk=account.pk).exists()
