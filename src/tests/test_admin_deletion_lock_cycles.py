"""Lock cycles the admin deletion of accounts and configuration still closes (Refs #3331).

``test_admin_deletion_lock_order.py`` covers records that name the deleted
account directly and did so before the deletion started. Here the other side
of the race reaches the same rows in a different way:

* it walks the episodes of a person by case, while the deletion locks them by
  primary key, or it writes the cases of a person after the person's task;
* it names the account only after the deletion read the records to lock;
* it writes a rectification request, a quick template or a visit, rows the
  deletion clears or removes outside the five kinds of records;
* it removes the facility whose protection gate the deletion waits for.

The order all sides have to share: protection gates, persons, cases, events,
episodes, work items and further records, accounts, every chain lock in key
order, and only then the first audit row.

Every bulk deletion spans two facilities. No account in these tests has audit
rows: the append-only trigger rejects the deletion of an account that one
still names.
"""

from datetime import date, timedelta

import pytest
from django.contrib import messages as message_levels
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.models import LogEntry
from django.contrib.messages import get_messages
from django.db import connection
from django.db.models import Q
from django.test import Client as HttpClient
from django.urls import reverse
from django.utils import timezone

from core.admin.organization import FacilityAdmin
from core.admin.users import UserAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import (
    AuditLog,
    Case,
    Client,
    DocumentType,
    Episode,
    Facility,
    FieldTemplate,
    QuickTemplate,
    RecentClientVisit,
    RectificationRequest,
    User,
    WorkItem,
)
from core.retention.audit_pruning import prune_auditlog
from core.services.audit.chain import advisory_lock_name, verify_chain
from core.services.case.workitems import bulk_assign_workitems, update_workitem_status
from core.services.client import anonymize_client_now
from tests._field_deletion_helpers import PROOF_FIELD as _PROOF_FIELD
from tests._field_deletion_helpers import delete_action as _delete_action
from tests._field_deletion_helpers import listing_proof as _proof
from tests._field_deletion_helpers import response_notices as _notices
from tests._field_deletion_helpers import template_form as _template_form
from tests._lock_cycle_helpers import Session, run_in_another_session, run_sessions
from tests.test_audit_prune_lock_order_writers import _expired_rows

pytestmark = [pytest.mark.postgres, pytest.mark.django_db(transaction=True)]

DELETION = "deletion"
ANONYMISATION = "anonymisation"
STATUS_CHANGE = "status change"
TEMPLATE_CHANGE = "template change"
PRUNE = "prune"
FACILITY_DELETION = "facility deletion"

both_deletions = pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])


def _is_update_of(table):
    return lambda sql, params: sql.startswith(f'UPDATE "{table}"')


def _is_row_lock_on(table):
    return lambda sql, params: f' FROM "{table}"' in sql and " FOR " in sql and "UPDATE" in sql.rsplit(" FOR ", 1)[1]


def _account(facility, name):
    return User.objects.create_user(username=name, password="x" * 40, facility=facility, role=User.Role.STAFF)


@pytest.fixture
def account(facility):
    return _account(facility, "deleted-account")


@pytest.fixture
def other_account(second_facility):
    return _account(second_facility, "deleted-account-elsewhere")


@pytest.fixture
def delete_accounts(rf, super_admin_user, account, other_account):
    """The admin deletion of the account, or of one account in each of two facilities."""

    def run(bulk):
        assert not AuditLog.objects.filter(
            Q(user__in=[account, other_account]) | Q(actor__in=[account, other_account])
        ).exists()
        request = rf.post("/admin/")
        request.user = super_admin_user
        request.current_facility = None
        model_admin = UserAdmin(User, anlaufstelle_admin_site)
        if bulk:
            model_admin.delete_queryset(request, User.objects.filter(pk__in=[account.pk, other_account.pk]))
        else:
            model_admin.delete_model(request, User.objects.get(pk=account.pk))
        return "deleted"

    return run


def _assert_deleted(bulk, account, other_account):
    """The deletion happened once, with one audit row per account, and no chain broke."""
    targets = [account, other_account] if bulk else [account]
    assert not User.objects.filter(pk__in=[target.pk for target in targets]).exists()
    for target in targets:
        rows = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(target.pk))
        assert list(rows.values_list("facility_id", "target_type")) == [(target.facility_id, "User")]
    assert User.objects.filter(pk=other_account.pk).exists() is not bulk
    for facility in (account.facility, other_account.facility):
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks


def _person_in_trash(facility, pseudonym):
    return Client.objects.create(
        facility=facility,
        pseudonym=pseudonym,
        contact_stage=Client.ContactStage.IDENTIFIED,
        is_deleted=True,
        deleted_at=timezone.now(),
    )


class TestIndirectReferences:
    """Finding 1: the other side holds the person, which the deletion never asks for."""

    @both_deletions
    def test_anonymising_a_person_whose_episodes_the_account_created(
        self, facility, admin_user, account, other_account, delete_accounts, bulk
    ):
        """The anonymisation clears the newer case first; its episode has the higher key."""
        person = _person_in_trash(facility, "Episodes of one creator")
        newer, older = (Case.objects.create(facility=facility, client=person, title="Support") for _ in range(2))
        now = timezone.now()
        Case.objects.filter(pk=newer.pk).update(created_at=now)
        Case.objects.filter(pk=older.pk).update(created_at=now - timedelta(days=30))
        low, high = (
            Episode(case=older, title="Earlier", started_at=date(2026, 1, 5), created_by=account),
            Episode(case=newer, title="Later", started_at=date(2026, 2, 5), created_by=account),
        )
        low.pk, high.pk = sorted((low.pk, high.pk))
        low.save()
        high.save()

        results = run_sessions(
            Session(
                ANONYMISATION,
                lambda: anonymize_client_now(person, admin_user) and "anonymised",
                # The episode of the newer case is written, the one of the older case is next.
                park_after=_is_update_of("core_episode"),
            ),
            Session(DELETION, lambda: delete_accounts(bulk)),
        )

        assert results == {ANONYMISATION: "anonymised", DELETION: "deleted"}
        assert (
            list(Episode.objects.order_by("pk").values_list("title", "created_by_id"))
            == [("Episode (anonymisiert)", None)] * 2
        )
        person.refresh_from_db()
        assert person.anonymized_at is not None
        assert AuditLog.objects.filter(action=AuditLog.Action.CLIENT_ANONYMIZED, target_id=str(person.pk)).count() == 1
        _assert_deleted(bulk, account, other_account)

    @both_deletions
    def test_changing_the_status_of_a_task_of_the_account(
        self, facility, admin_user, account, other_account, delete_accounts, bulk
    ):
        """The status change holds the person and the task and then advances the person's open case."""
        person = Client.objects.create(
            facility=facility, pseudonym="Task and case", contact_stage=Client.ContactStage.IDENTIFIED
        )
        case = Case.objects.create(facility=facility, client=person, title="Support", lead_user=account)
        task = WorkItem.objects.create(
            facility=facility, client=person, title="Call back", created_by=admin_user, assigned_to=account
        )

        results = run_sessions(
            Session(
                STATUS_CHANGE,
                lambda: update_workitem_status(task, WorkItem.Status.DISMISSED, admin_user).status,
                park_after=_is_update_of("core_workitem"),
            ),
            Session(DELETION, lambda: delete_accounts(bulk)),
        )

        assert results == {STATUS_CHANGE: WorkItem.Status.DISMISSED, DELETION: "deleted"}
        task.refresh_from_db()
        case.refresh_from_db()
        assert (task.status, task.assigned_to_id, case.lead_user_id) == (WorkItem.Status.DISMISSED, None, None)
        assert AuditLog.objects.filter(action=AuditLog.Action.WORKITEM_UPDATE, target_id=str(task.pk)).count() == 1
        _assert_deleted(bulk, account, other_account)


class TestAssignmentDuringTheDeletion:
    """Finding 2: the account gets a task after the deletion read the records to lock."""

    @both_deletions
    def test_the_audit_prune_of_the_newly_assigned_task(
        self, facility, admin_user, account, other_account, delete_accounts, bulk
    ):
        task = WorkItem(facility=facility, title="Call back", created_by=admin_user)
        # The expired entries come first: the chain keeps timestamps increasing.
        policy = _expired_rows(facility, 3, target_ids=[task.pk], target_type="WorkItem")
        task.save()
        chain_key = [advisory_lock_name(facility.pk)]
        assigned = []

        def assign_before_the_account_lock(execute, sql, params, many, context):
            if not assigned and _is_row_lock_on("core_user")(sql, params):
                assigned.append(run_in_another_session(lambda: bulk_assign_workitems([task], admin_user, account)))
            return execute(sql, params, many, context)

        def delete():
            with connection.execute_wrapper(assign_before_the_account_lock):
                return delete_accounts(bulk)

        results = run_sessions(
            Session(
                DELETION,
                delete,
                park_after=lambda sql, params: "pg_advisory_xact_lock(hashtext(" in sql and list(params) == chain_key,
            ),
            # Locks the task an expired entry names and then asks for the chain lock.
            Session(PRUNE, lambda: prune_auditlog(facility, policy)),
        )

        assert assigned == [1]
        assert results == {DELETION: "deleted", PRUNE: {"count": 3}}
        task.refresh_from_db()
        assert task.assigned_to_id is None
        assert AuditLog.objects.filter(facility=facility, action=AuditLog.Action.AUDIT_PRUNE_CHECKPOINT).count() == 1
        _assert_deleted(bulk, account, other_account)


class TestRectificationRequests:
    """Finding 3: the anonymisation clears the person's requests before its audit row."""

    @both_deletions
    @pytest.mark.parametrize("reference", ["requested_by", "reviewed_by"])
    def test_anonymising_a_person_with_a_request_of_the_account(
        self, facility, admin_user, account, other_account, delete_accounts, reference, bulk
    ):
        person = _person_in_trash(facility, "Rectification")
        rectification = RectificationRequest.objects.create(
            facility=facility,
            target_client=person,
            field_path="pseudonym",
            status=RectificationRequest.Status.REJECTED,
            **{reference: account},
        )

        results = run_sessions(
            Session(
                ANONYMISATION,
                lambda: anonymize_client_now(person, admin_user) and "anonymised",
                park_after=_is_update_of("core_rectificationrequest"),
            ),
            Session(DELETION, lambda: delete_accounts(bulk)),
        )

        assert results == {ANONYMISATION: "anonymised", DELETION: "deleted"}
        rectification.refresh_from_db()
        assert getattr(rectification, f"{reference}_id") is None
        person.refresh_from_db()
        assert person.anonymized_at is not None
        _assert_deleted(bulk, account, other_account)


class TestRecordsOutsideThePersonHierarchy:
    """Finding 6: rows the deletion clears or removes in tables it did not lock in advance."""

    @both_deletions
    def test_saving_a_quick_template_the_account_created(
        self, facility, admin_user, account, other_account, delete_accounts, bulk
    ):
        document_type = DocumentType.objects.create(facility=facility, name="Contact")
        template = QuickTemplate.objects.create(
            facility=facility, document_type=document_type, name="Before", created_by=account
        )
        browser = HttpClient()
        browser.force_login(admin_user)
        form = _template_form(template, active=True) | {"name": "After"}
        path = reverse("core:config_quick_template_update", args=[template.pk])

        results = run_sessions(
            Session(
                TEMPLATE_CHANGE,
                lambda: browser.post(path, form).status_code,
                park_after=_is_update_of("core_quicktemplate"),
            ),
            Session(DELETION, lambda: delete_accounts(bulk)),
        )

        assert results == {TEMPLATE_CHANGE: 302, DELETION: "deleted"}
        template.refresh_from_db()
        assert (template.name, template.created_by_id) == ("After", None)
        assert AuditLog.objects.filter(action=AuditLog.Action.CONFIG_UPDATE, target_id=str(template.pk)).count() == 1
        _assert_deleted(bulk, account, other_account)

    @both_deletions
    def test_anonymising_a_person_the_account_visited(
        self, facility, admin_user, account, other_account, delete_accounts, bulk
    ):
        """The visit goes with the account; the anonymisation removes it before its audit row."""
        person = _person_in_trash(facility, "Visited")
        RecentClientVisit.objects.create(user=account, client=person, facility=facility)

        results = run_sessions(
            Session(
                ANONYMISATION,
                lambda: anonymize_client_now(person, admin_user) and "anonymised",
                park_after=lambda sql, params: sql.startswith('DELETE FROM "core_recentclientvisit"'),
            ),
            Session(DELETION, lambda: delete_accounts(bulk)),
        )

        assert results == {ANONYMISATION: "anonymised", DELETION: "deleted"}
        assert not RecentClientVisit.objects.exists()
        person.refresh_from_db()
        assert person.anonymized_at is not None
        _assert_deleted(bulk, account, other_account)


class TestReferencesThatKeepComing:
    """The account gets one more task in every attempt, always after the deletion read what to lock."""

    @pytest.mark.parametrize("additions", [2, 3], ids=["third attempt succeeds", "third attempt fails"])
    @both_deletions
    def test_the_deletion_starts_over_at_most_three_times(
        self, facility, admin_user, super_admin_user, account, other_account, additions, bulk
    ):
        tasks = [
            WorkItem.objects.create(facility=facility, title=f"Task {number}", created_by=admin_user)
            for number in range(additions)
        ]
        browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de")
        browser.force_login(super_admin_user)
        pks = [account.pk, other_account.pk]
        page = _delete_action(browser, pks) if bulk else None
        remaining, attempts = list(tasks), []

        def assign_before_the_account_lock(execute, sql, params, many, context):
            if _is_row_lock_on("core_user")(sql, params) and "NO KEY" in sql:
                attempts.append("attempt")
                if remaining:
                    task = remaining.pop()
                    assert run_in_another_session(lambda: bulk_assign_workitems([task], admin_user, account)) == 1
            return execute(sql, params, many, context)

        def delete():
            with connection.execute_wrapper(assign_before_the_account_lock):
                if bulk:
                    return _notices(_delete_action(browser, pks, confirm=page))
                path = reverse("admin:core_user_delete", args=[account.pk])
                return _notices(browser.post(path, {"post": "yes"}))

        results = run_sessions(Session(DELETION, delete))

        assert len(attempts) == 3 and not remaining
        if additions == 2:
            assert [level for level, _text in results[DELETION]] == [message_levels.SUCCESS]
            assert set(WorkItem.objects.values_list("assigned_to_id", flat=True)) == {None}
            _assert_deleted(bulk, account, other_account)
        else:
            refusal = (
                "Die Löschung wurde nicht ausgeführt: Während des Löschens kamen neue Einträge hinzu, die auf die "
                "Auswahl verweisen. Bitte versuchen Sie es erneut."
            )
            assert results == {DELETION: [(message_levels.ERROR, refusal)]}
            assert User.objects.filter(pk__in=pks).count() == 2
            assert set(WorkItem.objects.values_list("assigned_to_id", flat=True)) == {account.pk}
            assert not AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE).exists()
            assert not LogEntry.objects.exists()


class TestTheFacilityDisappears:
    """Finding 5: another super admin deletes the facility while the deletion waits for its gate."""

    @pytest.fixture
    def vanishing(self, organization):
        return Facility.objects.create(organization=organization, name="Closed facility")

    @pytest.fixture
    def facility_deletion(self, rf, super_admin_user, vanishing):
        request = rf.post("/admin/")
        request.user = super_admin_user
        request.current_facility = None

        def run():
            FacilityAdmin(Facility, anlaufstelle_admin_site).delete_model(
                request, Facility.objects.get(pk=vanishing.pk)
            )
            return "deleted"

        return Session(
            FACILITY_DELETION,
            run,
            park_after=lambda sql, params: "pg_advisory_xact_lock(2525" in sql,
        )

    @staticmethod
    def _answer(response):
        return (
            response.status_code,
            response.get("Location"),
            [(message.level, str(message.message)) for message in get_messages(response.wsgi_request)],
        )

    @pytest.mark.parametrize("target", ["document type", "facility"])
    def test_a_single_deletion_answers_as_for_a_missing_object(
        self, super_admin_user, vanishing, facility_deletion, target
    ):
        if target == "facility":
            route, obj = "admin:core_facility_delete", vanishing
        else:
            obj = DocumentType.objects.create(facility=vanishing, name="Contact")
            route = "admin:core_documenttype_delete"
        path = reverse(route, args=[obj.pk])
        browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de")
        browser.force_login(super_admin_user)

        results = run_sessions(
            facility_deletion, Session(DELETION, lambda: self._answer(browser.post(path, {"post": "yes"})))
        )

        # The row is gone now, so the same request gets the answer for a missing object.
        missing = HttpClient(HTTP_ACCEPT_LANGUAGE="de")
        missing.force_login(super_admin_user)
        expected = self._answer(missing.post(path, {"post": "yes"}))
        assert expected[0] == 302 and len(expected[2]) == 1
        assert results == {FACILITY_DELETION: "deleted", DELETION: expected}
        expected_rows = 1 if target == "facility" else 0
        assert (
            AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_id=str(obj.pk)).count()
            == expected_rows
        )
        assert not LogEntry.objects.filter(object_id=str(obj.pk)).exists()

    def test_a_bulk_deletion_removes_the_rows_of_the_remaining_facility(
        self, facility, super_admin_user, vanishing, facility_deletion
    ):
        remaining = DocumentType.objects.create(facility=facility, name="Contact")
        gone = DocumentType.objects.create(facility=vanishing, name="Contact")
        browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de")
        browser.force_login(super_admin_user)
        path = reverse("admin:core_documenttype_changelist")
        data = {"action": "delete_selected", ACTION_CHECKBOX_NAME: [str(remaining.pk), str(gone.pk)]}
        page = browser.post(path, data)
        assert page.status_code == 200
        data |= {"post": "yes", _PROOF_FIELD: _proof(page)}

        results = run_sessions(facility_deletion, Session(DELETION, lambda: self._answer(browser.post(path, data))))

        # One row deleted, one reported and one logged: the other one fell with its facility.
        assert results == {
            FACILITY_DELETION: "deleted",
            DELETION: (302, path, [(message_levels.SUCCESS, "Erfolgreich 1 Dokumentationstyp gelöscht.")]),
        }
        assert not DocumentType.objects.filter(pk__in=[remaining.pk, gone.pk]).exists()
        deletions = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_DELETE, target_type="DocumentType")
        assert list(deletions.values_list("target_id", "facility_id")) == [(str(remaining.pk), facility.pk)]
        assert list(LogEntry.objects.values_list("object_id", flat=True)) == [str(remaining.pk)]
        chain = verify_chain(facility)
        assert chain.ok, chain.breaks

    @pytest.mark.parametrize("activate", [False, True], ids=["deactivate", "activate"])
    def test_a_bulk_switch_of_field_templates_changes_the_one_of_the_remaining_facility(
        self, facility, super_admin_user, vanishing, facility_deletion, activate
    ):
        remaining, gone = (
            FieldTemplate.objects.create(
                facility=scope, name="Remark", field_type=FieldTemplate.FieldType.TEXT, is_active=not activate
            )
            for scope in (facility, vanishing)
        )
        browser = HttpClient(HTTP_ACCEPT_LANGUAGE="de", raise_request_exception=False)
        browser.force_login(super_admin_user)
        path = reverse("admin:core_fieldtemplate_changelist")
        action = "activate_selected" if activate else "deactivate_selected"
        data = {"action": action, ACTION_CHECKBOX_NAME: [str(remaining.pk), str(gone.pk)]}

        results = run_sessions(facility_deletion, Session("switch", lambda: self._answer(browser.post(path, data))))

        text = "1 Feldvorlage(n) aktiviert." if activate else "1 Feldvorlage(n) deaktiviert."
        assert results == {
            FACILITY_DELETION: "deleted",
            "switch": (302, path, [(message_levels.SUCCESS, text)]),
        }
        remaining.refresh_from_db()
        assert remaining.is_active is activate
        switched = AuditLog.objects.filter(action=AuditLog.Action.CONFIG_UPDATE, target_type="FieldTemplate")
        assert list(switched.values_list("target_id", "facility_id")) == [(str(remaining.pk), facility.pk)]
