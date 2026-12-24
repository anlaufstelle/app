"""The database aborts the deletion of an account, or the import it meets (Refs #3359).

An import that updates a configuration package writes the quick templates
first and rewrites the records of the changed document types at the end. The
deletion of an account locks the records it clears in the shared order, the
cases before the quick templates. The two close a cycle, and PostgreSQL aborts
one of them with ``40P01``.

An aborted deletion says that it was overtaken, like one that new entries
overtook. It deletes nothing and does not try again on its own.

An aborted import says that something else was changed at the same time. It
applies nothing, leaves one entry about the refused attempt and does not try
again on its own either. The copy of a documentation type answers alike.
"""

from io import StringIO
from unittest.mock import patch

import pytest
import yaml
from django.contrib import messages as message_levels
from django.contrib.admin.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import CommandError, call_command
from django.db import OperationalError, transaction
from django.test import Client as HttpClient
from django.urls import reverse

from core.models import AuditLog, Case, Client, DocumentType, FieldTemplate, QuickTemplate, User
from core.services.audit import audit_event
from core.services.audit.chain import lock_chains, verify_chain
from core.services.dynamic_protection import lock_dynamic_protection
from tests._lock_cycle_helpers import DEADLOCK, Session, run_sessions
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

IMPORT_REFUSED = (
    "Es wurde nichts übernommen: Gleichzeitig wurde etwas anderes in der Einrichtung geändert. "
    "Bitte versuchen Sie es erneut."
)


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
def package():
    """It adds a field to the type and moves the quick template."""
    return {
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


@pytest.fixture
def import_page(admin_user, records, package):
    """Send one step of the import, with the draft of the uploaded package."""
    browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de", raise_request_exception=False)
    browser.force_login(admin_user)
    path = reverse(IMPORT_PAGE)
    file = SimpleUploadedFile("package.yaml", yaml.safe_dump(package).encode())
    draft = browser.post(path, {"action": "upload", "file": file}).context["draft_token"]
    selection = {"scope": "all", "on_existing": "update", "include_quick_templates": "on"}

    def send(action, draft=draft):
        return browser.post(path, {"action": action, "draft": draft} | (selection if action == "preview" else {}))

    send.reopen = lambda: browser.get(path)
    return send


@pytest.fixture
def package_import(import_page):
    """The confirmed import as a job."""
    preview = import_page("preview")
    assert preview.context["report"].quick_templates.updated == ["support/First talk"]
    return lambda: import_page("confirm", preview.context["draft_token"]).status_code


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


def _nth_write_of_the_quick_template(position):
    """Select the write of the quick template by *position*: each preview of a package writes it as well."""
    writes = []

    def matches(sql, params):
        if _is_update_of("core_quicktemplate")(sql, params):
            writes.append(sql)
            return len(writes) == position
        return False

    return matches


def _run_against_the_deletion(job, deletion, position=1):
    """*job* holds the quick template, the deletion the cases; the database aborts *job*."""
    results = run_sessions(
        Session("import", job, park_after=_nth_write_of_the_quick_template(position), deadlock_timeout="1s"),
        Session("deletion", deletion(False), deadlock_timeout="15s"),
    )
    status, notices = results["deletion"]
    assert (status, [level for level, _text in notices]) == (302, [message_levels.SUCCESS])
    return results["import"]


def _assert_nothing_imported(facility, template, *, entries):
    template.refresh_from_db()
    assert template.sort_order == 1
    assert not FieldTemplate.objects.filter(facility=facility).exists()
    rows = AuditLog.objects.filter(action=A.CONFIG_IMPORT)
    assert [(row.facility_id, row.detail["operation"], row.detail["on_existing"]) for row in rows] == (
        [(facility.pk, "rejected", "update")] * entries
    )
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


@pytest.mark.parametrize("position", [1, 2], ids=["while it compares", "while it writes"])
def test_the_aborted_import_can_be_repeated(facility, account, records, import_page, deletion, position):
    """The confirmed import first compares the package with the configuration again, then it writes."""
    _case, template = records
    token = import_page("preview").context["draft_token"]

    def confirm():
        response = import_page("confirm", token)
        return (
            response.status_code,
            response.get("Location"),
            _notices(response) if response.status_code < 500 else None,
        )

    result = _run_against_the_deletion(confirm, deletion, position)

    assert result == (302, reverse(IMPORT_PAGE), [(message_levels.ERROR, IMPORT_REFUSED)])
    _assert_nothing_imported(facility, template, entries=1)
    assert not User.objects.filter(pk=account.pk).exists()

    # The page the answer leads to shows the preview again, and the import goes through.
    page = import_page.reopen()
    assert IMPORT_REFUSED in page.content.decode()
    assert page.context["can_confirm"]
    assert import_page("confirm", page.context["draft_token"]).status_code == 200
    template.refresh_from_db()
    assert template.sort_order == 2
    assert [
        row.detail["operation"] for row in AuditLog.objects.filter(action=A.CONFIG_IMPORT).order_by("timestamp")
    ] == [
        "rejected",
        "applied",
    ]


def test_the_aborted_preview_says_so(facility, account, records, import_page, deletion):
    _case, template = records

    def preview():
        response = import_page("preview")
        if response.status_code != 200:
            return response.status_code
        return response.context["preview_error"], response.context["can_confirm"]

    assert _run_against_the_deletion(preview, deletion) == (IMPORT_REFUSED, False)
    # A preview is no attempt to import.
    _assert_nothing_imported(facility, template, entries=0)
    assert import_page("preview").context["can_confirm"]


@pytest.mark.parametrize("dry_run", [False, True])
def test_the_aborted_command_ends_with_a_message(facility, account, records, package, deletion, tmp_path, dry_run):
    _case, template = records
    path = tmp_path / "package.yaml"
    path.write_text(yaml.safe_dump(package), encoding="utf-8")

    def load():
        try:
            call_command("load_package", file=str(path), facility=str(facility.pk), dry_run=dry_run, stdout=StringIO())
        except CommandError as error:
            return error.returncode, str(error)

    result = _run_against_the_deletion(load, deletion)

    assert isinstance(result, tuple), result
    assert result[0] != 0
    assert "Gleichzeitig wurde etwas anderes in der Einrichtung geändert" in result[1]
    _assert_nothing_imported(facility, template, entries=0 if dry_run else 1)


def test_the_command_aborted_at_its_own_entry_leaves_a_rejected_one(facility, records, package, tmp_path):
    """Everything is imported already when the entry waits for the chain and closes the cycle."""
    _case, template = records
    path = tmp_path / "package.yaml"
    path.write_text(yaml.safe_dump(package), encoding="utf-8")

    def load():
        call_command("load_package", file=str(path), facility=str(facility.pk), stdout=StringIO())

    def writer():
        """Its entry holds the chain; then it waits for the quick template of the import."""
        with transaction.atomic():
            audit_event(A.SETTINGS_CHANGE, user=None, facility=facility)
            QuickTemplate.objects.filter(pk=template.pk).update(is_active=True)

    results = run_sessions(
        Session("import", load, park_after=_nth_write_of_the_quick_template(1), deadlock_timeout="1s"),
        Session("writer", writer, deadlock_timeout="15s"),
    )

    assert results == {"import": DEADLOCK, "writer": None}
    _assert_nothing_imported(facility, template, entries=1)
    entry = AuditLog.objects.get(action=A.CONFIG_IMPORT)
    assert (entry.user_id, entry.detail["command"]) == (None, "load_package")


@pytest.mark.parametrize("dry_run", [False, True])
def test_any_other_database_error_of_the_import_is_no_abort(records, import_page, dry_run):
    """The preview passes the error on; the import answers as for every unexpected error."""
    from core.services.packages import apply

    original = apply.load_package
    token = import_page("preview").context["draft_token"]

    def fails(*args, **kwargs):
        if kwargs["dry_run"] is dry_run:
            raise OperationalError("connection lost")
        return original(*args, **kwargs)

    with patch.object(apply, "load_package", fails):
        response = import_page("confirm", token)

    if dry_run:
        assert response.status_code == 500
    else:
        assert response.context["preview_error"] == "Die Übernahme ist fehlgeschlagen. Es wurde nichts geändert."


@pytest.fixture
def type_copy(admin_user, records):
    """The copy of the documentation type as a job; it returns the status and the errors of the form."""
    case, _template = records
    browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de", raise_request_exception=False)
    browser.force_login(admin_user)
    path = reverse("core:config_doctype_copy", args=[case.document_type_id])

    def copy():
        response = browser.post(path, {"name": "Support, second version", "include_fields": "on"})
        return response.status_code, response.context[
            "form"
        ].non_field_errors() if response.status_code == 200 else None

    return copy


def test_the_aborted_copy_of_a_type_can_be_repeated(facility, type_copy):
    """The other session holds the chain lock the copy needs and waits for the gate the copy holds."""

    def close_the_cycle():
        with transaction.atomic():
            lock_chains([facility.pk])
            lock_dynamic_protection(facility.pk, exclusive=True)
        return "done"

    results = run_sessions(
        Session("copy", type_copy, park_after=lambda sql, params: "lock(2525" in sql, deadlock_timeout="1s"),
        Session("other", close_the_cycle, deadlock_timeout="15s"),
    )

    assert results == {"copy": (200, [IMPORT_REFUSED]), "other": "done"}
    assert DocumentType.objects.filter(facility=facility).count() == 1
    assert not AuditLog.objects.filter(action=A.CONFIG_CREATE).exists()

    assert type_copy() == (302, None)
    assert DocumentType.objects.filter(facility=facility).count() == 2
    chain = verify_chain(facility)
    assert chain.ok, chain.breaks


def test_any_other_database_error_of_the_copy_surfaces(facility, type_copy):
    with patch("core.services.packages.copy.load_package", side_effect=OperationalError("connection lost")):
        assert type_copy() == (500, None)
    assert DocumentType.objects.filter(facility=facility).count() == 1
