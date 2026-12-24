"""Shared plaintext index lifecycle for people, cases and contacts (Refs #2865)."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.db import transaction

from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["client", "case", "event"])
def indexed_record(request, facility, client_identified, case_open, sample_event):
    record = {"client": client_identified, "case": case_open, "event": sample_event}[request.param]
    doc_type = DocumentType.objects.create(
        facility=facility, name=f"Indexed {request.param}", entity_type=request.param
    )
    field = FieldTemplate.objects.create(facility=facility, name=f"Company {request.param}")
    DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
    record.document_type = doc_type
    record.data_json = {field.slug: "Needle Company"}
    record.save()
    return record, field


def test_save_indexes_entity_fields(indexed_record):
    record, _field = indexed_record
    record.refresh_from_db()
    assert record.search_text == "Needle Company"


def test_partial_payload_save_keeps_index_current(indexed_record):
    record, field = indexed_record
    record.data_json = {field.slug: "Changed"}
    record.save(update_fields=["data_json"])
    record.refresh_from_db()
    assert record.search_text == "Changed"


def test_index_only_save_uses_persisted_payload(indexed_record):
    record, field = indexed_record
    record.data_json = {field.slug: "Not saved"}
    record.save(update_fields=["search_text"])
    record.refresh_from_db()
    assert record.search_text == "Needle Company"


def test_restore_after_type_protection_drift_preserves_payload_and_excludes_index(indexed_record):
    from django.db import connection

    record, _field = indexed_record
    payload = record.data_json.copy()
    record.is_deleted = True
    record.save(update_fields=["is_deleted"])
    # Simulate inconsistent configuration outside the validated configuration writer.
    with connection.cursor() as cursor:
        cursor.execute("UPDATE core_documenttype SET sensitivity = %s WHERE id = %s", ["high", record.document_type_id])
    record.is_deleted = False
    record.save(update_fields=["is_deleted"])
    assert record.data_json == payload
    record.refresh_from_db()
    assert not record.is_deleted
    assert record.data_json == payload
    assert record.search_text == ""


def test_index_only_refresh_excludes_newly_encrypted_fields_without_rewriting_payload(indexed_record):
    from django.db import connection

    record, field = indexed_record
    payload = record.data_json.copy()
    with connection.cursor() as cursor:
        cursor.execute("UPDATE core_fieldtemplate SET is_encrypted = TRUE WHERE id = %s", [field.pk])
    record.save(update_fields=["search_text"])
    assert record.data_json == payload
    record.refresh_from_db()
    assert record.data_json == payload
    assert record.search_text == ""


def test_bulk_update_keeps_index_current(indexed_record):
    record, field = indexed_record
    record.data_json = {field.slug: "Batch"}
    type(record).objects.bulk_update([record], ["data_json"])
    record.refresh_from_db()
    assert record.search_text == "Batch"


def test_bulk_index_only_update_uses_persisted_payload(indexed_record):
    record, field = indexed_record
    record.data_json = {field.slug: "Not persisted"}
    type(record).objects.bulk_update([record], ["search_text"])
    record.refresh_from_db()
    assert record.search_text == "Needle Company"


def test_soft_delete_blanks_and_restore_rebuilds_index(indexed_record):
    record, _field = indexed_record
    record.is_deleted = True
    record.save(update_fields=["is_deleted"])
    record.refresh_from_db()
    assert record.search_text == ""
    record.is_deleted = False
    record.save(update_fields=["is_deleted"])
    record.refresh_from_db()
    assert record.search_text == "Needle Company"


@pytest.mark.parametrize(
    "indexed_record,flag,value",
    [
        ("client", "is_deleted", True),
        ("case", "is_deleted", True),
        ("event", "is_deleted", True),
        ("client", "is_active", False),
    ],
    indirect=["indexed_record"],
)
def test_explicit_index_clearing_flag_needs_no_second_row_lock(indexed_record, flag, value):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    record, _field = indexed_record
    stored_type, stored_data = record.document_type_id, record.data_json.copy()
    record.document_type = None
    record.data_json = {"unsaved": "Do not persist"}
    setattr(record, flag, value)
    with CaptureQueriesContext(connection) as captured:
        record.save(update_fields=[flag])
    record.refresh_from_db()
    assert not any("FOR UPDATE" in query["sql"] for query in captured)
    assert record.search_text == ""
    assert record.document_type_id == stored_type
    assert record.data_json == stored_data


def test_unsaved_deleted_flag_does_not_clear_index_only_save(indexed_record):
    record, _field = indexed_record
    record.is_deleted = True
    record.save(update_fields=["search_text"])
    record.refresh_from_db()
    assert not record.is_deleted
    assert record.search_text == "Needle Company"


@pytest.mark.parametrize("indexed_record", ["client"], indirect=True)
def test_stale_inactive_person_updates_keep_index_blank_until_restore(indexed_record):
    record, field = indexed_record
    fresh = Client.objects.get(pk=record.pk)
    fresh.is_active = False
    fresh.save(update_fields=["is_active"])
    record.data_json = {field.slug: "Changed while inactive"}
    record.save(update_fields=["data_json"])
    record.refresh_from_db()
    assert not record.is_active
    assert record.search_text == ""
    record.is_active = True
    record.save(update_fields=["is_active"])
    record.refresh_from_db()
    assert record.search_text == "Changed while inactive"


@pytest.mark.parametrize("indexed_record", ["client"], indirect=True)
def test_merge_and_unmerge_refresh_source_and_target_indexes(indexed_record, lead_user):
    from core.services.client import merge_clients, unmerge_client

    source, field = indexed_record
    target = Client.objects.create(facility=source.facility, pseudonym="Merge target")
    merge_clients(source, target, lead_user)
    source.refresh_from_db()
    target.refresh_from_db()
    assert source.is_deleted
    assert source.search_text == ""
    assert target.data_json[field.slug] == "Needle Company"
    assert target.search_text == "Needle Company"

    unmerge_client(source, lead_user)
    source.refresh_from_db()
    target.refresh_from_db()
    assert not source.is_deleted
    assert source.search_text == "Needle Company"
    assert target.document_type_id is None
    assert target.data_json == {}
    assert target.search_text == ""


def test_stale_partial_save_cannot_repopulate_deleted_index(indexed_record):
    record, field = indexed_record
    fresh = type(record).objects.get(pk=record.pk)
    fresh.is_deleted = True
    fresh.save(update_fields=["is_deleted"])
    record.data_json = {field.slug: "Changed while stale"}
    record.save(update_fields=["data_json"])
    record.refresh_from_db()
    assert record.is_deleted
    assert record.search_text == ""


def test_field_switch_reindexes_all_carriers_atomically(indexed_record):
    record, field = indexed_record
    source = record.data_json.copy()
    field.is_searchable = False
    field.save(update_fields=["is_searchable"])
    record.refresh_from_db()
    assert record.search_text == ""
    assert record.data_json == source
    with pytest.raises(RuntimeError), transaction.atomic():
        field.is_searchable = True
        field.save(update_fields=["is_searchable"])
        raise RuntimeError("rollback")
    record.refresh_from_db()
    assert record.search_text == ""


def test_type_protection_changes_reindex_all_carriers(indexed_record):
    record, _field = indexed_record
    doc_type = record.document_type
    doc_type.sensitivity = "elevated"
    doc_type.save(update_fields=["sensitivity"])
    record.refresh_from_db()
    assert record.search_text == ""
    doc_type.sensitivity = "normal"
    doc_type.save(update_fields=["sensitivity"])
    record.refresh_from_db()
    assert record.search_text == "Needle Company"


def test_rebuild_includes_all_models_without_source_changes(indexed_record):
    record, _field = indexed_record
    type(record).objects.filter(pk=record.pk).update(search_text="Stale")
    before = record.data_json.copy()
    output = StringIO()
    call_command("rebuild_search_text", facility=str(record.facility_id), stdout=output)
    record.refresh_from_db()
    assert record.search_text == "Needle Company"
    assert record.data_json == before


def test_rebuild_with_a_type_selection_counts_and_writes_only_those_types(
    facility, client_identified, case_open, sample_event
):
    """The selection holds across all three models and within one of them (Refs #3100)."""
    from core.services.search_index import rebuild_search_indexes

    other_person = Client.objects.create(facility=facility, pseudonym="Other person")
    records = {"person": client_identified, "other": other_person, "case": case_open, "event": sample_event}
    for name, record in records.items():
        doc_type = DocumentType.objects.create(
            facility=facility, name=f"Selected {name}", entity_type=record._meta.model_name
        )
        field = FieldTemplate.objects.create(facility=facility, name=f"Company {name}")
        DocumentTypeField.objects.create(document_type=doc_type, field_template=field)
        record.document_type = doc_type
        record.data_json = {field.slug: "Needle Company"}
        record.save()
        type(record).objects.filter(pk=record.pk).update(search_text="Stale")
    selection = [records["person"].document_type_id, records["event"].document_type_id]

    def stored():
        return {name: type(record).objects.get(pk=record.pk).search_text for name, record in records.items()}

    assert rebuild_search_indexes(facility, dry_run=True, document_type_ids=selection) == (2, 2)
    assert stored() == dict.fromkeys(records, "Stale")
    assert rebuild_search_indexes(facility, document_type_ids=selection) == (2, 2)
    assert stored() == {"person": "Needle Company", "other": "Stale", "case": "Stale", "event": "Needle Company"}


def test_queryset_payload_update_recomputes_index(indexed_record):
    record, field = indexed_record
    type(record).objects.filter(pk=record.pk).update(data_json={field.slug: "Direct update"})
    record.refresh_from_db()
    assert record.search_text == "Direct update"


def test_bulk_create_computes_index(indexed_record):
    record, field = indexed_record
    values = dict(facility=record.facility, document_type=record.document_type, data_json={field.slug: "Bulk created"})
    if isinstance(record, Client):
        values["pseudonym"] = "Bulk person"
    elif isinstance(record, Case):
        values.update(client=record.client, title="Bulk case")
    else:
        values["occurred_at"] = record.occurred_at
    created = type(record)(**values)
    type(record).objects.bulk_create([created])
    created.refresh_from_db()
    assert created.search_text == "Bulk created"


@pytest.mark.parametrize(
    "sensitivity,encrypted,searchable", [("elevated", False, True), ("", True, True), ("", False, False)]
)
def test_unsafe_fields_never_enter_index(indexed_record, sensitivity, encrypted, searchable):
    record, field = indexed_record
    field.sensitivity, field.is_encrypted, field.is_searchable = sensitivity, encrypted, searchable
    field.save()
    record.refresh_from_db()
    assert record.search_text == ""


def test_rebuild_skips_ciphertext_and_unassigned_slugs(indexed_record, monkeypatch):
    from core.services.file_vault import encrypt_field
    from core.services.search_index import rebuild_search_indexes

    record, field = indexed_record
    ciphertext = encrypt_field("Never index this")
    record.data_json = {field.slug: ciphertext, "unknown": "Excluded"}
    record.save()
    source = record.data_json.copy()

    def forbidden(*args, **kwargs):
        raise AssertionError("Index rebuild must not decrypt source data")

    monkeypatch.setattr("core.services.file_vault.safe_decrypt", forbidden)
    rebuild_search_indexes(record.facility)
    record.refresh_from_db()
    assert record.search_text == ""
    assert record.data_json == source


@pytest.mark.parametrize("indexed_record", ["client", "case"], indirect=True)
def test_migration_backfill_uses_historical_models_and_keeps_source(indexed_record):
    from importlib import import_module

    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    record, _field = indexed_record
    type(record).objects.filter(pk=record.pk).update(search_text="")
    old_source = record.data_json.copy()
    historical_apps = MigrationExecutor(connection).loader.project_state([("core", "0203_entity_search_indexes")]).apps
    migration = import_module("core.migrations.0203_entity_search_indexes")
    with connection.schema_editor() as editor:
        migration.backfill_search_indexes(historical_apps, editor)
    record.refresh_from_db()
    assert record.search_text == "Needle Company"
    assert record.data_json == old_source


def test_rebuild_clears_index_only_residue_from_deleted_or_anonymized_rows(indexed_record):
    from django.utils import timezone

    record, _field = indexed_record
    if isinstance(record, Event):
        record.is_deleted = True
        record.save(update_fields=["is_deleted"])
    else:
        record.anonymized_at = timezone.now()
        record.save(update_fields=["anonymized_at"])
    record.data_json = {}
    record.save(update_fields=["data_json"])
    type(record).objects.filter(pk=record.pk).update(search_text="Residual plaintext")

    call_command("rebuild_search_text", facility=str(record.facility_id), stdout=StringIO())
    record.refresh_from_db()
    assert record.search_text == ""
    assert record.data_json == {}


@pytest.mark.parametrize("indexed_record", ["case"], indirect=True)
def test_case_restore_takes_configuration_gate_before_row_locks(indexed_record, staff_user):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.services.case.deletion import restore_case

    record, _field = indexed_record
    record.is_deleted = True
    record.save(update_fields=["is_deleted"])
    with CaptureQueriesContext(connection) as captured:
        restore_case(record, staff_user)
    sql = [query["sql"] for query in captured.captured_queries]
    gate = next(i for i, query in enumerate(sql) if "pg_advisory_xact_lock" in query)
    row_lock = next(i for i, query in enumerate(sql) if "FOR UPDATE" in query or "FOR NO KEY UPDATE" in query)
    assert gate < row_lock
    record.refresh_from_db()
    assert record.search_text == "Needle Company"


def test_bulk_type_change_uses_stored_payload_when_data_is_not_written(indexed_record):
    record, field = indexed_record
    target = DocumentType.objects.create(
        facility=record.facility, name="New index type", entity_type=record._meta.model_name
    )
    DocumentTypeField.objects.create(document_type=target, field_template=field)
    record.document_type = target
    record.data_json = {field.slug: "Unsubmitted change"}
    type(record).objects.bulk_update([record], ["document_type"])
    record.refresh_from_db()
    assert record.data_json == {field.slug: "Needle Company"}
    assert record.search_text == "Needle Company"


@pytest.mark.parametrize("indexed_record", ["client"], indirect=True)
def test_person_restore_refreshes_the_callers_index(indexed_record, staff_user):
    from core.services.client.main import restore_client

    record, _field = indexed_record
    record.soft_delete()
    restore_client(record, staff_user)
    assert record.search_text == "Needle Company"


@pytest.mark.parametrize("indexed_record", ["case"], indirect=True)
def test_case_approval_takes_configuration_gate_before_row_locks(indexed_record, staff_user, lead_user):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.services.case.deletion import approve_case_deletion, create_or_get_case_deletion_request

    record, _field = indexed_record
    deletion, _created = create_or_get_case_deletion_request(record, staff_user, "Requested deletion")
    with CaptureQueriesContext(connection) as captured:
        approve_case_deletion(deletion, lead_user)
    sql = [query["sql"] for query in captured.captured_queries]
    gate = next(i for i, query in enumerate(sql) if "pg_advisory_xact_lock" in query)
    row_lock = next(i for i, query in enumerate(sql) if "FOR UPDATE" in query or "FOR NO KEY UPDATE" in query)
    assert gate < row_lock
    record.refresh_from_db()
    assert record.search_text == ""


@pytest.mark.parametrize("indexed_record", ["client", "case"], indirect=True)
def test_shared_redactors_clear_source_and_derived_index(indexed_record):
    from core.services.case.deletion import redact_case_content
    from core.services.client.main import _redact_client_identity

    record, _field = indexed_record
    redactor = _redact_client_identity if isinstance(record, Client) else redact_case_content
    redactor(record)
    record.refresh_from_db()
    assert record.data_json == {}
    assert record.search_text == ""
    assert record.document_type_id is None


@pytest.mark.parametrize("indexed_record", ["client"], indirect=True)
def test_k_anonymization_clears_derived_index(indexed_record):
    from core.services.compliance.k_anonymization import k_anonymize_client

    record, _field = indexed_record
    k_anonymize_client(record)
    record.refresh_from_db()
    assert record.search_text == ""
    assert record.data_json == {}


def test_queryset_expression_updates_reindex_final_stored_values(indexed_record):
    from django.db.models import Value
    from django.db.models.fields.json import JSONField

    record, field = indexed_record
    type(record).objects.filter(pk=record.pk).update(
        data_json=Value({field.slug: "SQL value"}, output_field=JSONField())
    )
    record.refresh_from_db()
    assert record.search_text == "SQL value"


def test_bulk_delete_flag_blanks_search_index(indexed_record):
    record, _field = indexed_record
    record.is_deleted = True
    type(record).objects.bulk_update([record], ["is_deleted"])
    record.refresh_from_db()
    assert record.search_text == ""


@pytest.mark.parametrize("indexed_record", ["client", "case"], indirect=True)
def test_foreign_document_type_is_not_indexed_by_raw_update(indexed_record, second_facility):
    record, field = indexed_record
    foreign_type = DocumentType.objects.create(
        facility=second_facility, name="Other facility", entity_type=record._meta.model_name
    )
    foreign_field = FieldTemplate.objects.create(facility=second_facility, name=field.name, slug=field.slug)
    DocumentTypeField.objects.create(document_type=foreign_type, field_template=foreign_field)
    type(record).objects.filter(pk=record.pk).update(document_type=foreign_type)
    record.refresh_from_db()
    assert record.search_text == ""


def test_update_or_create_locks_configuration_before_indexed_row(indexed_record):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    record, field = indexed_record
    with CaptureQueriesContext(connection) as captured:
        updated, created = type(record).objects.update_or_create(
            pk=record.pk, defaults={"data_json": {field.slug: "Upsert"}}
        )
    sql = [query["sql"] for query in captured.captured_queries]
    gate = next(i for i, query in enumerate(sql) if "pg_advisory_xact_lock" in query)
    row_lock = next(i for i, query in enumerate(sql) if "FOR UPDATE" in query or "FOR NO KEY UPDATE" in query)
    assert gate < row_lock
    assert not created
    assert updated.search_text == "Upsert"


def test_queryset_update_does_not_leave_newly_matching_rows_with_stale_index(indexed_record, monkeypatch):
    from copy import copy
    from uuid import uuid4

    from django.db.models import QuerySet

    from core.services.search_index import compute_record_search_text

    record, field = indexed_record
    late_record = copy(record)
    late_record.pk = uuid4()
    if isinstance(late_record, Client):
        late_record.pseudonym = "Late matching person"
    late_record._state = copy(record._state)
    late_record._state.adding = True
    original_update = QuerySet.update
    inserted = False

    def insert_after_locking(queryset, **kwargs):
        nonlocal inserted
        if queryset.model is type(record) and "data_json" in kwargs and not inserted:
            inserted = True
            late_record.save(force_insert=True)
        return original_update(queryset, **kwargs)

    monkeypatch.setattr(QuerySet, "update", insert_after_locking)
    type(record).objects.filter(document_type=record.document_type).update(data_json={field.slug: "New value"})
    late_record.refresh_from_db()
    assert late_record.search_text == compute_record_search_text(late_record)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("indexed_record", ["client"], indirect=True)
def test_0203_maintenance_upgrade_backfills_and_requires_new_workers(indexed_record):
    from django.db import IntegrityError, connection
    from django.db.migrations.executor import MigrationExecutor

    record, _ = indexed_record
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        old = MigrationExecutor(connection).migrate([("core", "0202_saved_list_filters")])
        old_client = old.apps.get_model("core", "Client")
        old_client.objects.create(facility_id=record.facility_id, pseudonym="Before migration")
        new = MigrationExecutor(connection).migrate([("core", "0203_entity_search_indexes")])
        client_model = new.apps.get_model("core", "Client")
        assert client_model.objects.get(pk=record.pk).search_text == "Needle Company"
        with pytest.raises(IntegrityError, match="search_text"), transaction.atomic():
            old_client.objects.create(facility_id=record.facility_id, pseudonym="Obsolete worker")
        client_model.objects.create(facility_id=record.facility_id, pseudonym="New worker")
    finally:
        MigrationExecutor(connection).migrate(leaves)
