"""What refers to an account, as its deletion in the admin has to treat it (Refs #3331)."""

from collections import defaultdict

from django.db.models import CASCADE, SET_NULL, Count, Exists, OuterRef, Q, Value
from django.utils.translation import gettext as _

from core.admin.mixins import DeletionReferences
from core.models import (
    Activity,
    AuditLog,
    Case,
    Client,
    Event,
    EventHistory,
    ImportJob,
    KnowledgeArticle,
    KnowledgeArticleRevision,
    LegalHold,
    User,
)
from core.services.dynamic_records import DYNAMIC_DATA_MODELS
from core.services.knowledge_holds import ARTICLE_HOLD
from core.services.system import rls_bypass_for_read


def undeletable_accounts(pks, acting_pk):
    """Tell for each of the accounts *pks* that has to stay why, as a message by primary key.

    Audit and history rows are append-only, and an article under an active
    legal hold may not change, so the deletion cannot clear the account
    there. A legal hold keeps the account that created it. The database
    enforces all of this; asked in advance, the admin gets an answer and a
    way out instead of a failed request.

    The rows count in every facility and in the system chain: an account
    keeps the rows of a facility it has left, which the row level security
    hides from the facility administrator. The answer names none of them.
    The acting account has to stay as well, the audit row of its own deletion
    would name it.
    """
    account = OuterRef("pk")
    held_articles = LegalHold.objects.filter(target_type=ARTICLE_HOLD, dismissed_at__isnull=True).values("target_id")
    reasons = (
        (
            Exists(AuditLog.objects.filter(user=account))
            | Exists(AuditLog.objects.filter(actor=account))
            | Exists(EventHistory.objects.filter(changed_by=account))
            | Q(pk=acting_pk),
            _(
                "Dieses Konto lässt sich nicht löschen, weil Protokoll- oder Verlaufseinträge darauf verweisen. "
                "Deaktivieren Sie es stattdessen."
            ),
        ),
        (
            Exists(LegalHold.objects.filter(created_by=account)),
            _(
                "Dieses Konto lässt sich nicht löschen, weil es eine Aufbewahrungssperre angelegt hat. "
                "Deaktivieren Sie es stattdessen."
            ),
        ),
        (
            Exists(
                KnowledgeArticle._base_manager.filter(
                    Q(created_by=account) | Q(deleted_by=account), pk__in=held_articles
                )
            )
            | Exists(KnowledgeArticleRevision._base_manager.filter(created_by=account, article_id__in=held_articles)),
            _(
                "Dieses Konto lässt sich nicht löschen, weil für einen seiner Wissensartikel eine aktive "
                "Aufbewahrungssperre besteht. Deaktivieren Sie es stattdessen."
            ),
        ),
    )
    messages = {}
    with rls_bypass_for_read():
        for condition, message in reasons:
            remaining = User.objects.filter(pk__in=set(pks) - messages.keys())
            messages.update(dict.fromkeys(remaining.filter(condition).values_list("pk", flat=True), message))
    return messages


def accounts_named_out_of_sight(pks):
    """The accounts among *pks* that rows name which the session does not see (Refs #3331).

    Row level security hides the rows of a facility the account has left from
    the facility administrator. The deletion cannot clear the account there,
    and in the end the foreign key refuses it. Every kind of row counts, also
    those that would go with the account.

    The database counts the rows as the session sees them and then in every
    facility, each time in one statement.
    """
    visible = set(_row_counts(pks))
    with rls_bypass_for_read():
        return {account for _field, account, _rows in visible.symmetric_difference(_row_counts(pks))}


def _row_counts(pks):
    """The number of rows naming each of the accounts *pks*, by the position of the field that refers to accounts.

    One grouped count for each field, not a subquery for each account and
    field: PostgreSQL expected so much of those that it compiled them first,
    for seconds and behind the chain locks of the deletion (Refs #3356).
    """
    counts = []
    for relation in User._meta.get_fields(include_hidden=True):
        if relation.auto_created and not relation.concrete:
            account = relation.field.attname
            counts.append(
                relation.related_model._base_manager.filter(**{f"{account}__in": pks})
                .order_by()
                .values(account)
                .annotate(position=Value(len(counts)), rows=Count("pk"))
                .values_list("position", account, "rows")
            )
    return counts[0].union(*counts[1:], all=True).order_by()


# The records that stay, in lock order; the models not named here follow by
# label. An import locks its job before the persons it names, an article comes
# before its revisions and its deletion request, and lifting a legal hold
# locks the hold before the retention proposals of its target.
_LOCK_ORDER = (ImportJob, *DYNAMIC_DATA_MODELS, KnowledgeArticle, KnowledgeArticleRevision, LegalHold)

# The records other writers lock before one that belongs to them.
_PARENTS = (Client, Case, Event, KnowledgeArticle)

# What ``target_type`` names on requests, proposals, holds and reviews.
_TARGETS = {model.__name__: model for model in (*DYNAMIC_DATA_MODELS, KnowledgeArticle)}

# Audit and history rows keep their account (``undeletable_accounts``).
# Activity entries are the documented rest: they point at any kind of record
# and their writers share no order for them, so the deletion clears the actor
# there without a lock in advance and can still meet another writer.
_NOT_LOCKED = (AuditLog, EventHistory, Activity)


def _fields_naming_accounts(on_delete):
    """The fields by model whose reference the deletion of an account treats by *on_delete*."""
    fields = defaultdict(list)
    for relation in User._meta.get_fields(include_hidden=True):
        if relation.concrete or not relation.auto_created or relation.related_model in _NOT_LOCKED:
            continue
        if relation.on_delete is on_delete:
            fields[relation.related_model].append(relation.field.name)
    return fields


class AccountReferences(DeletionReferences):
    """The rows the deletion of the accounts *pks* clears or removes, with the records above them.

    Clearing and removing happens after the chain locks, so every row is
    locked before them (Refs #3258, #3331). Records that stay come before the
    accounts, as in the writers that assign an account. The persons, cases
    and events above a record are locked as well: the anonymisation, a status
    change and the decision on a request lock the parent first and walk the
    records below it in an order of their own. Rows that go with the account
    (second factors, saved filters, visits) come after it, as in the sessions
    of the account, which lock the account first.

    Not the key lock: the deletion changes no key column of the records that
    stay. Tables without affected rows are left out, except the five kinds of
    records the audit prune locks.
    """

    def __init__(self, pks):
        self._pks = list(pks)
        self._cleared = _fields_naming_accounts(SET_NULL)
        self._removed = _fields_naming_accounts(CASCADE)
        self._rows = self._read()

    def _names_an_account(self, model):
        condition = Q()
        for name in (*self._cleared.get(model, ()), *self._removed.get(model, ())):
            condition |= Q(**{f"{name}__in": self._pks})
        return condition

    def _read(self):
        """The primary keys of the rows to lock by model."""
        rows = defaultdict(set)
        # Children before their parents, so one pass also finds the parents of parents.
        children = [
            model for model in (*self._cleared, *self._removed) if model not in (*DYNAMIC_DATA_MODELS, KnowledgeArticle)
        ]
        for model in (*children, *reversed(DYNAMIC_DATA_MODELS), KnowledgeArticle):
            parents = {
                field.attname: field.related_model
                for field in model._meta.concrete_fields
                if field.related_model in _PARENTS and field.related_model is not model
            }
            # An import job has a target type as well, but names no record.
            names_target = {"target_type", "target_id"} <= {field.name for field in model._meta.concrete_fields}
            columns = ("pk", *parents, *(("target_type", "target_id") if names_target else ()))
            condition = self._names_an_account(model) | Q(pk__in=rows[model])
            for row in model._base_manager.filter(condition).values(*columns):
                rows[model].add(row["pk"])
                for column, parent in parents.items():
                    if row[column] is not None:
                        rows[parent].add(row[column])
                if names_target and row["target_type"] in _TARGETS:
                    rows[_TARGETS[row["target_type"]]].add(row["target_id"])
        return rows

    def _lock(self, models):
        for model in models:
            if self._rows[model] or model in DYNAMIC_DATA_MODELS:
                self._rows[model].update(
                    model._base_manager.filter(self._names_an_account(model) | Q(pk__in=self._rows[model]))
                    .order_by("pk")
                    .select_for_update(no_key=True)
                    .values_list("pk", flat=True)
                )

    def lock_before_targets(self):
        others = sorted(self._cleared.keys() - set(_LOCK_ORDER), key=lambda model: model._meta.label)
        self._lock((*_LOCK_ORDER, *others))

    def lock_after_targets(self):
        self._lock(sorted(self._removed, key=lambda model: model._meta.label))

    def complete(self):
        return all(pks <= self._rows[model] for model, pks in self._read().items())
