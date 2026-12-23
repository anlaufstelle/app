"""The admin refuses to delete an account that protected records name (Refs #3331).

Audit rows and the event history are append-only, an article under an active
legal hold may not change, and a legal hold keeps the account that created
it. The deletion of such an account used to end in the error of the database.
Now the admin gets an answer that points at the deactivation: one message for
a single account, one counting warning for a bulk deletion, which goes on with
the other accounts.

Only the system administration, which sees every facility, learns the reason.
A facility admin gets one answer for every reason: the entries may be those
of a facility the account has left, and row level security hides them.
"""

import html
import re
import uuid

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
    Activity,
    AuditLog,
    Case,
    Client,
    DocumentType,
    Episode,
    Event,
    EventHistory,
    KnowledgeArticle,
    KnowledgeArticleRevision,
    LegalHold,
    PersonalNote,
    Settings,
    User,
)
from core.services.knowledge_holds import ARTICLE_HOLD
from tests._field_deletion_helpers import DELETED as _DELETED
from tests._field_deletion_helpers import USER_CHANGELIST as _USER_CHANGELIST
from tests._field_deletion_helpers import delete_action as _delete_action
from tests._field_deletion_helpers import deletion_rows as _deletion_rows
from tests._field_deletion_helpers import listing_proof as _proof
from tests._field_deletion_helpers import logged_deletions as _logged_deletions
from tests._field_deletion_helpers import response_notices as _notices
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.conftest import _published_knowledge_article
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
_NO_REASON = "Dieses Konto lässt sich nicht löschen. Deaktivieren Sie es stattdessen."


def _passed_over(count):
    return (
        message_levels.WARNING,
        f"{count} Benutzer nicht gelöscht: Geschützte Einträge verweisen darauf (Protokoll, Verlauf oder "
        "Aufbewahrungssperre). Deaktivieren Sie solche Konten stattdessen.",
    )


def _passed_over_without_reason(count):
    return (
        message_levels.WARNING,
        f"{count} Benutzer nicht gelöscht. Deaktivieren Sie solche Konten stattdessen.",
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


@pytest.fixture(params=["admin_user", "super_admin_user"])
def administrator(request):
    return request.getfixturevalue(request.param)


@pytest.mark.django_db
@pytest.mark.parametrize("evidence", _EVIDENCE)
class TestProtectedRecordsKeepTheAccount:
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_a_single_deletion_is_refused_and_the_system_administration_learns_why(
        self, client, facility, administrator, lead_user, evidence, method
    ):
        account = _account(facility, "named-account")
        name_account, reason = _EVIDENCE[evidence]
        name_account(facility, lead_user, account)
        client.force_login(administrator)

        response = getattr(client, method)(_delete_path(account), {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")

        assert response.status_code == 302
        assert response["Location"] == reverse("admin:core_user_change", args=[account.pk])
        expected = reason if administrator.is_super_admin else _NO_REASON
        assert _notices(response) == [(message_levels.ERROR, expected)]
        _assert_kept(account)

    def test_a_bulk_deletion_passes_over_the_account_and_deletes_the_other(
        self, client, facility, administrator, lead_user, evidence
    ):
        account, other = _account(facility, "named-account"), _account(facility, "other-account")
        _EVIDENCE[evidence][0](facility, lead_user, account)
        client.force_login(administrator)
        page = _delete_action(client, [account.pk, other.pk])
        # The page lists what the deletion removes and can be confirmed.
        listed = str(page.context["deletable_objects"])
        assert "other-account" in listed and "named-account" not in listed

        response = _delete_action(client, [account.pk, other.pk], confirm=page)

        assert response.status_code == 302 and response["Location"] == _USER_CHANGELIST
        passed_over = _passed_over if administrator.is_super_admin else _passed_over_without_reason
        assert _notices(response) == [passed_over(1), _DELETED]
        _assert_kept(account)
        assert not User.objects.filter(pk=other.pk).exists()
        assert _logged_deletions(other.pk) == [administrator.pk]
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

    def test_a_selection_named_after_the_confirmation_page_only_warns(self, client, facility, admin_user):
        """Accounts that have to stay from the start are not up for confirmation, see below."""
        accounts = [_account(facility, f"named-account-{number}") for number in range(2)]
        client.force_login(admin_user)
        pks = [account.pk for account in accounts]
        page = _delete_action(client, pks)
        for account in accounts:
            _audit_row(facility, user=account)

        response = _delete_action(client, pks, confirm=page)

        assert response.status_code == 302
        assert _notices(response) == [_passed_over_without_reason(2)]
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

        with pytest.raises(DeletionRefusedError, match=_NO_REASON):
            UserAdmin(User, anlaufstelle_admin_site).delete_model(request, own)

        _assert_kept(own)


@pytest.mark.django_db
class TestTheConfirmationPageNamesWhatStays:
    """Before the confirmation the person learns which chosen accounts stay, and why."""

    _CONFIRMED = '<input type="hidden" name="post" value="yes">'

    @pytest.fixture
    def signed_in(self, client, super_admin_user):
        client.force_login(super_admin_user)
        return client

    @staticmethod
    def _kept(page):
        """The text of the notice, line by line; empty without one."""
        found = re.search(r'<section id="kept-rows".*?</section>', page.content.decode(), re.DOTALL)
        text = html.unescape(re.sub(r"<[^>]*>", "", found.group())) if found else ""
        return [line.strip() for line in text.splitlines() if line.strip()]

    def test_the_accounts_that_stay_are_named_with_their_reasons(self, signed_in, facility, lead_user):
        recorded, holder, other = (_account(facility, name) for name in ("<recorded>", "holder", "other-account"))
        _EVIDENCE["audit actor"][0](facility, lead_user, recorded)
        _EVIDENCE["hold creator"][0](facility, lead_user, holder)

        page = _delete_action(signed_in, [recorded.pk, holder.pk, other.pk])

        kept = self._kept(page)
        assert kept[0] == "Folgende Objekte werden nicht gelöscht:"
        assert sorted(kept[1:]) == [f"<recorded>: {_RECORDED}", f"holder: {_HOLD_CREATOR}"]
        assert reverse("admin:core_user_change", args=[holder.pk]) in page.content.decode()
        assert self._CONFIRMED in page.content.decode()

    def test_without_an_account_to_delete_there_is_nothing_to_confirm(self, signed_in, facility):
        accounts = [_account(facility, f"named-account-{number}") for number in range(2)]
        for account in accounts:
            _audit_row(facility, user=account)

        page = _delete_action(signed_in, [account.pk for account in accounts])

        kept = self._kept(page)
        assert kept[0] == "Keines der ausgewählten Objekte lässt sich löschen."
        assert sorted(kept[1:]) == [f"named-account-{number}: {_RECORDED}" for number in range(2)]
        assert self._CONFIRMED not in page.content.decode()
        assert _proof(page) is None

    def test_a_selection_without_such_an_account_shows_no_notice(self, signed_in, facility):
        page = _delete_action(signed_in, [_account(facility, "other-account").pk])

        assert self._kept(page) == []
        assert self._CONFIRMED in page.content.decode()

    def test_a_selection_that_is_gone_offers_nothing_to_confirm(self, signed_in, facility):
        """Somebody else deleted the chosen account while the list was open: no row is left, so none is named."""
        account = _account(facility, "gone-account")
        chosen = account.pk
        account.delete()

        page = _delete_action(signed_in, [chosen])

        assert page.status_code == 200
        assert self._kept(page) == ["Keines der ausgewählten Objekte lässt sich löschen."]
        assert self._CONFIRMED not in page.content.decode()
        assert _proof(page) is None

    def test_without_a_choice_the_list_answers_itself(self, signed_in, facility):
        account = _account(facility, "other-account")

        data = {"action": "delete_selected", "index": "0"}  # the browser sends the number of the action form
        response = signed_in.post(reverse("admin:core_user_changelist"), data)

        assert response.status_code == 302
        assert [level for level, _text in _notices(response)] == [message_levels.WARNING]
        assert User.objects.filter(pk=account.pk).exists()


def _hidden_client(facility, account):
    return Client.objects.create(facility=facility, pseudonym="Former facility", created_by=account)


def _hidden_episode(facility, account):
    person = Client.objects.create(facility=facility, pseudonym="Former facility")
    case = Case.objects.create(facility=facility, client=person, title="Counselling")
    return Episode.objects.create(case=case, title="First weeks", started_at=timezone.localdate(), created_by=account)


def _hidden_activity(facility, account):
    target = Client.objects.create(facility=facility, pseudonym="Former facility")
    return Activity.objects.create(facility=facility, actor=account, verb=Activity.Verb.CREATED, target=target)


_HIDDEN = {
    "person": _hidden_client,
    "episode, a record without a facility of its own": _hidden_episode,
    "activity": _hidden_activity,
    "personal note, which would go with the account": lambda facility, account: PersonalNote.objects.create(
        facility=facility, owner=account, body=[]
    ),
    "audit row": lambda facility, account: _audit_row(facility, user=account),
    "audit row of the system chain": lambda facility, account: _audit_row(None, user=account),
    "legal hold": lambda facility, account: _hold(
        facility, account, target_type="Client", target_id=uuid.UUID(int=account.pk)
    ),
}


@pytest.mark.django_db(transaction=True)
class TestRowsTheFacilityCannotSee:
    """Row level security hides the rows of a facility the account has left, and those of the system chain.

    The deletion cannot clear the account there, and the foreign key kept the
    account with an error 500. The answer of the facility admin does not tell
    that such rows exist: it is the same as for a row of the own facility.
    """

    @pytest.mark.parametrize("kind", _HIDDEN)
    def test_a_hidden_row_keeps_the_account_without_a_reason(
        self,
        client,
        facility,
        second_facility,
        admin_user,
        rls_test_role,  # noqa: F811
        kind,
    ):
        account, other = _account(facility, "moved-account"), _account(facility, "other-account")
        hidden = _HIDDEN[kind](second_facility, account)
        own_record = Client.objects.create(facility=facility, pseudonym="Own facility", created_by=other)
        client.force_login(admin_user)

        with as_rls_role(rls_test_role):
            question = client.get(_delete_path(account), HTTP_ACCEPT_LANGUAGE="de")
            single = client.post(_delete_path(account), {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")
            page = _delete_action(client, [account.pk, other.pk])
            bulk = _delete_action(client, [account.pk, other.pk], confirm=page)

        for response in (question, single):
            assert response.status_code == 302
            assert _notices(response)[-1] == (message_levels.ERROR, _NO_REASON)
        assert f">moved-account</a>: {_NO_REASON}<" in page.content.decode()
        assert _notices(bulk)[-2:] == [_passed_over_without_reason(1), _DELETED]
        _assert_kept(account)
        assert type(hidden).objects.filter(pk=hidden.pk).exists()
        # A row of the own facility does not keep the other account.
        assert not User.objects.filter(pk=other.pk).exists()
        own_record.refresh_from_db()
        assert own_record.created_by_id is None

    def test_one_number_counts_every_account_that_stays(
        self,
        client,
        facility,
        second_facility,
        admin_user,
        rls_test_role,  # noqa: F811
    ):
        """The number does not tell hidden rows from visible ones, or one kind of row from another."""
        accounts = [_account(facility, f"account-{number}") for number in range(4)]
        _audit_row(facility, user=accounts[0])
        _audit_row(second_facility, user=accounts[1])
        _hidden_client(second_facility, accounts[2])
        client.force_login(admin_user)
        pks = [account.pk for account in accounts]

        with as_rls_role(rls_test_role):
            page = _delete_action(client, pks)
            response = _delete_action(client, pks, confirm=page)

        assert page.content.decode().count(_NO_REASON) == 3
        assert _notices(response) == [_passed_over_without_reason(3), _DELETED]
        assert set(User.objects.filter(pk__in=pks)) == set(accounts[:3])

    def test_the_system_administration_deletes_the_account_with_its_records_everywhere(
        self,
        client,
        facility,
        second_facility,
        super_admin_user,
        rls_test_role,  # noqa: F811
    ):
        account = _account(facility, "moved-account")
        hidden = _hidden_client(second_facility, account)
        client.force_login(super_admin_user)

        with as_rls_role(rls_test_role):
            response = client.post(_delete_path(account), {"post": "yes"}, HTTP_ACCEPT_LANGUAGE="de")

        assert [level for level, _text in _notices(response)] == [message_levels.SUCCESS]
        assert not User.objects.filter(pk=account.pk).exists()
        hidden.refresh_from_db()
        assert hidden.created_by_id is None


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
        kept = [_passed_over_without_reason(1), _DELETED] if bulk else [(message_levels.ERROR, _NO_REASON)]
        assert results == {"deletion": kept}
        _assert_kept(account)
        assert User.objects.filter(pk=other.pk).exists() is not bulk
        person.refresh_from_db()
        assert person.created_by_id == account.pk
