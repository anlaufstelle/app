"""The admin refuses to delete an account that protected records name (Refs #3331).

Audit rows and the event history are append-only, an article under an active
legal hold may not change, and a legal hold keeps the account that created
it. The deletion of such an account used to end in the error of the database.
Now the admin gets an answer that points at the deactivation: one message for
a single account, one counting warning for a bulk deletion, which goes on with
the other accounts.
"""

import pytest
from django.contrib import messages as message_levels
from django.db import connection
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import timezone

from core.admin.mixins import DeletionRefusedError
from core.admin.users import UserAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import (
    AuditLog,
    Client,
    DocumentType,
    Event,
    EventHistory,
    KnowledgeArticle,
    KnowledgeArticleRevision,
    LegalHold,
    Settings,
    User,
)
from core.services.knowledge_holds import ARTICLE_HOLD
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.conftest import _published_knowledge_article
from tests.test_admin_deletion_lock_order import (
    _DELETED,
    _USER_CHANGELIST,
    _delete_action,
    _deletion_rows,
    _logged_deletions,
    _notices,
)
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.postgres

_RECORDED = (
    "Dieses Konto lässt sich nicht löschen, weil Protokoll- oder Verlaufseinträge darauf verweisen. "
    "Deaktivieren Sie es stattdessen."
)
_HOLD_CREATOR = (
    "Dieses Konto lässt sich nicht löschen, weil es eine Aufbewahrungssperre angelegt hat. "
    "Deaktivieren Sie es stattdessen."
)
_HELD_ARTICLE = (
    "Dieses Konto lässt sich nicht löschen, weil für einen seiner Wissensartikel eine aktive "
    "Aufbewahrungssperre besteht. Deaktivieren Sie es stattdessen."
)


def _passed_over(count):
    return (
        message_levels.WARNING,
        f"{count} Benutzer nicht gelöscht: Geschützte Einträge verweisen darauf (Protokoll, Verlauf oder "
        "Aufbewahrungssperre). Deaktivieren Sie solche Konten stattdessen.",
    )


def _account(facility, name):
    return User.objects.create_user(username=name, password="x" * 40, facility=facility, role=User.Role.STAFF)


def _audit_row(facility, **accounts):
    return AuditLog.objects.create(
        action=AuditLog.Action.EXPORT, facility=facility, target_type="Client", target_id="1", detail={}, **accounts
    )


def _history_row(facility, account):
    document_type = DocumentType.objects.create(facility=facility, name="Contact")
    event = Event.objects.create(facility=facility, document_type=document_type, occurred_at=timezone.now())
    EventHistory.objects.create(event=event, changed_by=account, action=EventHistory.Action.CREATE)


def _hold(facility, created_by, **values):
    return LegalHold.objects.create(facility=facility, reason="Dispute", created_by=created_by, **values)


def _held_article(facility, writer, **accounts):
    """An article under an active hold that names the accounts instead of its *writer*."""
    article = _published_knowledge_article(writer)
    KnowledgeArticleRevision.objects.filter(article=article).update(created_by=accounts.pop("revision_by", writer))
    KnowledgeArticle.objects.filter(pk=article.pk).update(**{"created_by": writer, **accounts})
    Settings.objects.update_or_create(facility=facility, defaults={"legal_hold_article_enabled": True})
    return _hold(
        facility,
        writer,
        target_type=ARTICLE_HOLD,
        target_id=article.pk,
        review_on=timezone.localdate(),
        article_schema={},
    )


_EVIDENCE = {
    "audit subject": (lambda facility, writer, account: _audit_row(facility, user=account), _RECORDED),
    "audit actor": (lambda facility, writer, account: _audit_row(facility, actor=account), _RECORDED),
    "event history": (lambda facility, writer, account: _history_row(facility, account), _RECORDED),
    "hold creator": (
        lambda facility, writer, account: _hold(facility, account, target_type="Client", target_id=account.pk),
        _HOLD_CREATOR,
    ),
    "held article, author": (
        lambda facility, writer, account: _held_article(facility, writer, created_by=account),
        _HELD_ARTICLE,
    ),
    "held article, trashed by": (
        lambda facility, writer, account: _held_article(
            facility, writer, deleted_by=account, deleted_at=timezone.now(), archived_at=timezone.now()
        ),
        _HELD_ARTICLE,
    ),
    "held article, revision": (
        lambda facility, writer, account: _held_article(facility, writer, revision_by=account),
        _HELD_ARTICLE,
    ),
}


def _delete_path(account):
    return reverse("admin:core_user_delete", args=[account.pk])


def _assert_kept(account):
    assert User.objects.filter(pk=account.pk).exists()
    assert _logged_deletions(account.pk) == []
    assert _deletion_rows(account.pk) == []


@pytest.mark.django_db
@pytest.mark.parametrize("evidence", _EVIDENCE)
class TestProtectedRecordsKeepTheAccount:
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_a_single_deletion_is_refused_with_the_reason(
        self, client, facility, admin_user, lead_user, evidence, method
    ):
        account = _account(facility, "named-account")
        name_account, reason = _EVIDENCE[evidence]
        name_account(facility, lead_user, account)
        client.force_login(admin_user)

        response = getattr(client, method)(_delete_path(account), {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")

        assert response.status_code == 302
        assert response["Location"] == reverse("admin:core_user_change", args=[account.pk])
        assert _notices(response) == [(message_levels.ERROR, reason)]
        _assert_kept(account)

    def test_a_bulk_deletion_passes_over_the_account_and_deletes_the_other(
        self, client, facility, admin_user, lead_user, evidence
    ):
        account, other = _account(facility, "named-account"), _account(facility, "other-account")
        _EVIDENCE[evidence][0](facility, lead_user, account)
        client.force_login(admin_user)
        page = _delete_action(client, [account.pk, other.pk])
        # The page lists what the deletion removes and can be confirmed.
        listed = str(page.context["deletable_objects"])
        assert "other-account" in listed and "named-account" not in listed

        response = _delete_action(client, [account.pk, other.pk], confirm=page)

        assert response.status_code == 302 and response["Location"] == _USER_CHANGELIST
        assert _notices(response) == [_passed_over(1), _DELETED]
        _assert_kept(account)
        assert not User.objects.filter(pk=other.pk).exists()
        assert _logged_deletions(other.pk) == [admin_user.pk]
        assert _deletion_rows(other.pk) == [(facility.pk, "User")]


@pytest.mark.django_db
class TestWhatDoesNotKeepAnAccount:
    def test_a_lifted_hold_frees_the_author_of_the_article(self, client, facility, admin_user, lead_user):
        account = _account(facility, "author")
        hold = _held_article(facility, lead_user, created_by=account)
        LegalHold.objects.filter(pk=hold.pk).update(dismissed_at=timezone.now(), dismissed_by=lead_user)
        client.force_login(admin_user)

        response = client.post(_delete_path(account), {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")

        assert [level for level, _text in _notices(response)] == [message_levels.SUCCESS]
        assert not User.objects.filter(pk=account.pk).exists()
        assert KnowledgeArticle.objects.get(pk=hold.target_id).created_by_id is None

    def test_a_selection_of_nothing_but_kept_accounts_only_warns(self, client, facility, admin_user):
        accounts = [_account(facility, f"named-account-{number}") for number in range(2)]
        for account in accounts:
            _audit_row(facility, user=account)
        client.force_login(admin_user)
        pks = [account.pk for account in accounts]
        page = _delete_action(client, pks)

        response = _delete_action(client, pks, confirm=page)

        assert response.status_code == 302
        assert _notices(response) == [_passed_over(2)]
        for account in accounts:
            _assert_kept(account)

    def test_refusing_the_whole_selection_takes_one_method(self, client, facility, admin_user, monkeypatch):
        """``report_undeletable`` alone decides between passing over and refusing everything."""
        account, other = _account(facility, "named-account"), _account(facility, "other-account")
        _audit_row(facility, user=account)
        client.force_login(admin_user)
        pks = [account.pk, other.pk]
        page = _delete_action(client, pks)

        def refuse(model_admin, request, undeletable):
            raise DeletionRefusedError(f"{len(undeletable)} of the accounts has to stay")

        monkeypatch.setattr(UserAdmin, "report_undeletable", refuse)
        response = _delete_action(client, pks, confirm=page)

        assert response.status_code == 302
        assert _notices(response) == [(message_levels.ERROR, "1 of the accounts has to stay")]
        _assert_kept(account)
        _assert_kept(other)

    def test_the_acting_account_stays_without_any_row_naming_it(self, rf, facility):
        """The audit row of the deletion itself would name the account."""
        own = _account(facility, "own-account")
        User.objects.filter(pk=own.pk).update(role=User.Role.FACILITY_ADMIN)
        own.refresh_from_db()
        assert not AuditLog.objects.filter(user=own).exists() and not AuditLog.objects.filter(actor=own).exists()
        request = rf.post("/admin/")
        request.user, request.current_facility = own, facility

        with pytest.raises(DeletionRefusedError, match=_RECORDED):
            UserAdmin(User, anlaufstelle_admin_site).delete_model(request, own)

        _assert_kept(own)


@pytest.mark.django_db(transaction=True)
class TestRowsTheFacilityCannotSee:
    """Row level security hides the audit rows of another facility and of the system chain."""

    @pytest.mark.parametrize("chain", ["former facility", "system"])
    def test_hidden_audit_rows_keep_the_account_as_well(
        self,
        client,
        facility,
        second_facility,
        admin_user,
        rls_test_role,  # noqa: F811
        chain,
    ):
        account, other = _account(facility, "moved-account"), _account(facility, "other-account")
        _audit_row(second_facility if chain == "former facility" else None, user=account)
        client.force_login(admin_user)

        with as_rls_role(rls_test_role):
            single = client.post(_delete_path(account), {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")
            page = _delete_action(client, [account.pk, other.pk])
            bulk = _delete_action(client, [account.pk, other.pk], confirm=page)

        assert _notices(single) == [(message_levels.ERROR, _RECORDED)]
        assert _notices(bulk)[-2:] == [_passed_over(1), _DELETED]
        _assert_kept(account)
        assert not User.objects.filter(pk=other.pk).exists()


@pytest.mark.django_db(transaction=True)
class TestAnAuditRowWrittenWhileTheDeletionTakesItsLocks:
    """The account was free at the first look; its session writes an audit row before the account is locked."""

    @pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
    def test_the_second_look_keeps_the_account(self, facility, admin_user, bulk):
        account, other = _account(facility, "active-account"), _account(facility, "other-account")
        person = Client.objects.create(facility=facility, pseudonym="Created by the account", created_by=account)
        browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de")
        browser.force_login(admin_user)
        pks = [account.pk, other.pk]
        page = _delete_action(browser, pks) if bulk else None
        written = []

        def write_before_the_account_lock(execute, sql, params, many, context):
            if not written and ' FROM "core_user"' in sql and sql.endswith("FOR NO KEY UPDATE"):
                written.append(run_in_another_session(lambda: _audit_row(facility, user=account).user_id))
            return execute(sql, params, many, context)

        def delete():
            with connection.execute_wrapper(write_before_the_account_lock):
                if bulk:
                    return _notices(_delete_action(browser, pks, confirm=page))
                return _notices(browser.post(_delete_path(account), {"post": "yes"}))

        results = run_sessions(Session("deletion", delete))

        assert written == [account.pk]
        assert results == {"deletion": [_passed_over(1), _DELETED] if bulk else [(message_levels.ERROR, _RECORDED)]}
        _assert_kept(account)
        assert User.objects.filter(pk=other.pk).exists() is not bulk
        person.refresh_from_db()
        assert person.created_by_id == account.pk
