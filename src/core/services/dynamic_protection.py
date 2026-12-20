"""One transaction lock order for dynamic protection and persistence (Refs #2525)."""

from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass, field
from threading import get_ident
from time import monotonic
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _


@dataclass
class _ConfigurationBatch:
    facility_id: UUID
    db_connection: object
    atomic_block: object
    thread_id: int
    document_type_ids: set[UUID] = field(default_factory=set)
    flushing: bool = False


_configuration_batch: ContextVar[_ConfigurationBatch | None] = ContextVar("configuration_batch", default=None)
_interactive_rewrite_deadline: ContextVar[float | None] = ContextVar("interactive_rewrite_deadline", default=None)


class ConfigurationRewriteTimeoutError(ValidationError):
    def __init__(self):
        super().__init__(
            _(
                "Die Schutzänderung dauert für diesen Datenbestand zu lange. "
                "Bitte wenden Sie sich an die Betriebsbetreuung."
            )
        )


def _check_rewrite_deadline(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise ConfigurationRewriteTimeoutError()


@contextmanager
def interactive_configuration_rewrite():
    """Keep blocking SQL and cumulative rewrite time within the web request budget."""
    # The cumulative rewrite and its last blocked statement must both fit under
    # the worker timeout, so operators keep the budget at a third of it at most (Refs #3034).
    budget_ms = settings.DYNAMIC_PROTECTION_TIME_BUDGET_SECONDS * 1000
    deadline = monotonic() + budget_ms / 1000
    token = _interactive_rewrite_deadline.set(deadline)
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('statement_timeout'), setting::integer "
                "FROM pg_settings WHERE name = 'statement_timeout'"
            )
            previous, previous_ms = cursor.fetchone()
            timeout_ms = min(previous_ms or budget_ms, budget_ms)
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", [f"{timeout_ms}ms"])
            yield
            _check_rewrite_deadline(deadline)
            # Rolling the enclosing atomic block back also restores SET LOCAL.
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous])
    except OperationalError as exc:
        if getattr(exc.__cause__, "sqlstate", None) not in {"57014", "55P03"}:
            raise
        raise ConfigurationRewriteTimeoutError() from exc
    finally:
        _interactive_rewrite_deadline.reset(token)


def _batch_for(facility_id):
    """Only reuse a batch in its originating connection, atomic block and thread."""
    batch = _configuration_batch.get()
    if batch is None:
        return None
    if (
        batch.thread_id != get_ident()
        or not connection.in_atomic_block
        or connection.needs_rollback
        or batch.db_connection is not connection.connection
        or not any(block is batch.atomic_block for block in connection.atomic_blocks)
    ):
        raise transaction.TransactionManagementError(
            "Configuration batch has left its originating transaction or thread"
        )
    return batch if batch.facility_id == UUID(str(facility_id)) else None


def _has_exclusive_gate(facility_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
            "AND pid = pg_backend_pid() AND classid = 2525 "
            "AND objid = (hashtext(%s)::bigint & 4294967295) AND objsubid = 2 "
            "AND mode = 'ExclusiveLock' AND granted)",
            [str(facility_id)],
        )
        return cursor.fetchone()[0]


@contextmanager
def configuration_batch(facility_id, *, allow_rewrite=None):
    """Defer package rewrites only within the same facility and transaction under an already-held exclusive gate.

    The caller takes the exclusive gate before entering and retains it through
    commit. Nested batches are rejected. Standalone writes and other facilities
    keep their ordinary configuration_write contract. The context is cleared in
    finally, including failed rows, rewrite failures and dry-run rollbacks.
    """
    if _configuration_batch.get() is not None:
        raise transaction.TransactionManagementError("Cannot open a nested configuration batch")
    if not connection.in_atomic_block:
        raise transaction.TransactionManagementError("Configuration batch requires an enclosing transaction")
    facility_id = UUID(str(facility_id))
    # Refs #2598: verify the actual lock, never infer exclusivity from an atomic block.
    if not _has_exclusive_gate(facility_id):
        raise transaction.TransactionManagementError("Configuration batch requires an already-held exclusive gate")
    with transaction.atomic():
        batch = _ConfigurationBatch(facility_id, connection.connection, connection.atomic_blocks[-1], get_ident())
        token = _configuration_batch.set(batch)
        try:
            yield
            _batch_for(facility_id)
            if batch.document_type_ids:
                from core.models import DocumentType

                # Reload the final protection state; queued model instances can be stale.
                targets = (
                    DocumentType.objects.for_facility(facility_id).filter(pk__in=batch.document_type_ids).order_by("pk")
                )
                if allow_rewrite is None or allow_rewrite(targets):
                    batch.flushing = True
                    rewrite_dynamic_records(targets)
        finally:
            batch.document_type_ids.clear()
            _configuration_batch.reset(token)


def lock_dynamic_protection(facility_id, *, exclusive=False):
    """Keep protection stable through commit without reordering data row locks.

    Shared writers take only the facility advisory gate before person, case or
    event locks. Configuration writers take the exclusive gate before their
    target rows, then affected records in person, case, event order. The
    conflicting gates serialize these paths before either side holds rows, so
    configuration row scans would add cost without additional safety and can
    conflict with deferred FK checks under an audit lock.

    The gate also stabilizes assignments and newly created configuration rows.
    Its separate namespace avoids the facility FK/audit-chain inversion.
    Acquire gates before any data, quota or audit lock; never upgrade a shared
    gate to exclusive after locking records. Do not use this in autocommit.
    """
    lock_dynamic_protection_many([facility_id], exclusive=exclusive)


def lock_dynamic_protection_many(facility_ids, *, exclusive=False, skip_missing=False):
    """Acquire all gates by actual advisory key without locking FK target rows.

    A facility deleted before its gate was free raises ``ValidationError``.
    With *skip_missing* it is passed over instead, for callers that read their
    rows again behind the gates and find them gone with it (Refs #3331).
    """
    if not connection.in_atomic_block:
        raise transaction.TransactionManagementError("Dynamic protection requires an enclosing transaction")
    facility_ids = sorted({UUID(str(value)) for value in facility_ids})
    if len(facility_ids) == 1 and _batch_for(facility_ids[0]) is not None:
        return
    with connection.cursor() as cursor:
        gate_query = "SELECT pg_advisory_xact_lock_shared(2525, hashtext(%s))"
        if exclusive:
            gate_query = "SELECT pg_advisory_xact_lock(2525, hashtext(%s))"
        keys = []
        for facility_id in facility_ids:
            cursor.execute("SELECT hashtext(%s)", [str(facility_id)])
            keys.append((cursor.fetchone()[0], facility_id))
        for _key, facility_id in sorted(keys):
            cursor.execute(gate_query, [str(facility_id)])
            cursor.execute("SELECT id FROM core_facility WHERE id = %s", [facility_id])
            if cursor.fetchone() is None and not skip_missing:
                raise ValidationError(_("Die Einrichtung ist nicht mehr vorhanden."))


def lock_dynamic_protection_gate(facility_id, *, exclusive=False):
    """Take a gate before ancillary writes, including new facility setup.

    Setup can reserve a facility UUID before its first insert. Choose exclusive
    from the start when configuration will be written; never upgrade shared.
    Data writers need no additional configuration row locks.
    """
    if not connection.in_atomic_block:
        raise transaction.TransactionManagementError("Dynamic protection requires an enclosing transaction")
    with connection.cursor() as cursor:
        gate_query = "SELECT pg_advisory_xact_lock_shared(2525, hashtext(%s))"
        if exclusive:
            gate_query = "SELECT pg_advisory_xact_lock(2525, hashtext(%s))"
        cursor.execute(gate_query, [str(UUID(str(facility_id)))])


@contextmanager
def configuration_write(facility_id):
    """Hold exclusive configuration locks through the change and its rewrite."""
    if _batch_for(facility_id) is not None:
        yield
        return
    with transaction.atomic():
        lock_dynamic_protection(facility_id, exclusive=True)
        yield


def validate_configuration_facility(record, facility_id, *, facility_lookup="facility_id"):
    """Reject moves before acquiring a gate for the wrong facility (Refs #2525)."""
    previous = type(record)._default_manager.filter(pk=record.pk).values_list(facility_lookup, flat=True).first()
    if previous is not None and (facility_id is None or previous != UUID(str(facility_id))):
        raise ValidationError(_("Die Einrichtung kann nach der Erstellung nicht geändert werden."))


def validate_configuration_save(record, update_fields=None):
    """Reject implicit deferred writes before configuration hooks reload fields (Refs #2525)."""
    if update_fields is None and record.get_deferred_fields():
        raise ValueError("Saving deferred configuration requires explicit update_fields or fully loaded fields")


@contextmanager
def dynamic_data_write(record, update_fields=None):
    """Reject incomplete type changes and keep protection stable until persistence."""
    # Refs #2525: Django otherwise derives a partial write from loaded fields.
    if update_fields is None and record.get_deferred_fields():
        raise ValueError("Saving deferred dynamic records requires explicit update_fields or fully loaded fields")
    if update_fields is not None and {"document_type", "document_type_id"}.intersection(update_fields):
        required_fields = {"data_json"}
        if hasattr(record, "search_text"):
            required_fields.add("search_text")
        if not required_fields.issubset(update_fields):
            raise ValueError(
                "Saving document_type or document_type_id requires "
                + ", ".join(sorted(required_fields))
                + " in update_fields"
            )
    writes_data = update_fields is None or "data_json" in update_fields
    writes_index = update_fields is None or "search_text" in update_fields
    from core.services.search_index import clears_search_index

    if not writes_data and writes_index and clears_search_index(record, update_fields):
        yield
        return
    # Empty data and unrelated updates need no protection decision or savepoint.
    if (not record.data_json and (writes_data or record._state.adding or not hasattr(record, "search_text"))) or not (
        writes_data or writes_index
    ):
        yield
        return
    with transaction.atomic():
        lock_dynamic_protection(record.facility_id)
        from core.models import DocumentType

        # Read the stored state under the gate: type reconciliation and the
        # option re-check both need the committed values (Refs #2519).
        current = None
        from core.services.search_index import SEARCH_STATE_FIELDS

        state_fields = (
            [name for name in SEARCH_STATE_FIELDS if hasattr(record, name)] if hasattr(record, "search_text") else []
        )
        if not record._state.adding:
            current = (
                type(record)
                .objects.for_facility(record.facility_id)
                .filter(pk=record.pk)
                .select_for_update(of=("self",))
                .values("document_type_id", "data_json", *state_fields)
                .first()
            )
        if (
            not record._state.adding
            and update_fields is not None
            and "document_type" not in update_fields
            and "document_type_id" not in update_fields
        ):
            if current is None:
                raise ValidationError(_("Der Datensatz ist nicht mehr vorhanden."))
            record.document_type_id = current["document_type_id"]
        if current is not None and update_fields is not None:
            if not writes_data:
                record.data_json = current["data_json"]
            for name in state_fields:
                if name not in update_fields:
                    setattr(record, name, current[name])
        if (
            record.document_type_id is not None
            and not DocumentType.objects.for_facility(record.facility_id).filter(pk=record.document_type_id).exists()
        ):
            raise ValidationError(_("Dynamische Daten benötigen einen Dokumentationstyp derselben Einrichtung."))
        if writes_data:
            from core.services.option_usage import validate_option_references

            validate_option_references(
                record.facility_id,
                record.data_json,
                previous_data=current["data_json"] if current else None,
            )
        yield


def remove_encrypted_field_reviews(document_types):
    """Clear field metadata inside the caller's protected write transaction."""
    from core.models import FieldTemplate
    from core.services.free_text_review import remove_target_reviews

    deadline = _interactive_rewrite_deadline.get()
    for document_type in document_types:
        _check_rewrite_deadline(deadline)
        fields = FieldTemplate.objects.for_facility(document_type.facility_id).filter(
            document_type_fields__document_type=document_type, is_encrypted=True
        )
        for field_template in fields:
            _check_rewrite_deadline(deadline)
            remove_target_reviews(field_template)


def rewrite_dynamic_records(document_types):
    """Rewrite scoped live and deleted carriers in the registry's lock order.

    Historical snapshots keep their separate rotation contract; no append-only
    trigger is bypassed by normal configuration writes.
    """
    from core.models import Client, DocumentTypeField, Episode, Event
    from core.services.dynamic_records import DYNAMIC_DATA_MODELS
    from core.services.free_text_review import remove_unavailable_rewrite_reviews
    from core.services.search_index import compute_record_search_text

    deadline = _interactive_rewrite_deadline.get()
    _check_rewrite_deadline(deadline)
    document_types = list(document_types)
    if not document_types:
        return
    facility_id = document_types[0].facility_id
    if any(doc_type.facility_id != facility_id for doc_type in document_types):
        raise ValueError("Cannot rewrite dynamic records across facilities")
    type_ids = [doc_type.pk for doc_type in document_types]
    batch = _batch_for(facility_id)
    if batch is not None and not batch.flushing:
        batch.document_type_ids.update(type_ids)
        return
    if batch is None and (not connection.in_atomic_block or not _has_exclusive_gate(facility_id)):
        raise transaction.TransactionManagementError("Protection rewrite requires an already-held exclusive gate")

    assignments = defaultdict(list)
    search_fields = defaultdict(dict)
    for assignment in DocumentTypeField.objects.filter(
        document_type_id__in=type_ids,
        document_type__facility_id=facility_id,
        field_template__facility_id=facility_id,
    ).select_related("document_type", "field_template"):
        _check_rewrite_deadline(deadline)
        field = assignment.field_template
        level = assignment.document_type.sensitivity
        assignments[assignment.document_type_id].append(
            (field.slug, field.is_encrypted, field.sensitivity, field.name, level)
        )
        search_fields[assignment.document_type_id][field.slug] = (level, field)

    for model in DYNAMIC_DATA_MODELS:
        _check_rewrite_deadline(deadline)
        scoped = model.objects.for_facility(facility_id).filter(document_type_id__in=type_ids)
        records = scoped.order_by("pk").select_related("document_type").select_for_update(of=("self",))
        if model is Episode:
            records = records.select_related("case")
        for record in records.iterator(chunk_size=500):
            _check_rewrite_deadline(deadline)
            previous_data = copy(record.data_json)
            record._encrypt_sensitive_fields(assignments=assignments[record.document_type_id])
            updates = {}
            if previous_data != record.data_json:
                updates["data_json"] = record.data_json
            if hasattr(record, "search_text"):
                index = compute_record_search_text(record, field_meta=search_fields[record.document_type_id])
                if index != record.search_text:
                    updates["search_text"] = index
            if updates:
                # Preserve the case's activity clock during protection maintenance.
                QuerySet.update(scoped.filter(pk=record.pk), **updates)
        if model in (Client, Event):
            remove_unavailable_rewrite_reviews(scoped, facility_id)
    from core.models import DocumentType

    article_type_ids = [
        doc_type.pk for doc_type in document_types if doc_type.entity_type == DocumentType.EntityType.KNOWLEDGE
    ]
    if article_type_ids:
        _rewrite_article_revisions(facility_id, article_type_ids, assignments, deadline)
    remove_encrypted_field_reviews(document_types)


def _rewrite_article_revisions(facility_id, article_type_ids, assignments, deadline):
    """Lock each article first, as hold creation and revision writes do."""
    from core.models import KnowledgeArticleRevision
    from core.services.file_vault.encryption import encrypt_dynamic_fields
    from core.services.knowledge_holds import article_holds, articles_without_hold

    encrypted = {
        type_id: {slug for slug, encrypted, *_ in assignments[type_id] if encrypted} for type_id in article_type_ids
    }
    articles = articles_without_hold(facility_id).filter(
        document_type_id__in=[pk for pk, slugs in encrypted.items() if slugs]
    )
    for article in articles.select_for_update().order_by("pk").iterator(chunk_size=500):
        _check_rewrite_deadline(deadline)
        if article_holds(facility_id).filter(target_id=article.pk).exists():
            continue
        slugs = encrypted[article.document_type_id]
        revisions = KnowledgeArticleRevision.objects.for_facility(facility_id).filter(
            article=article, data_json__has_any_keys=list(slugs)
        )
        for revision in revisions.iterator(chunk_size=500):
            _check_rewrite_deadline(deadline)
            values = encrypt_dynamic_fields(revision.data_json, slugs)
            if values != revision.data_json:
                revisions.filter(pk=revision.pk).update(data_json=values)
