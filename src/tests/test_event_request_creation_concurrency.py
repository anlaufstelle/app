"""Concurrent callers share the one pending event request and its audit entry."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import connection, connections

from core.models import AuditLog, DeletionRequest
from core.services.events import create_or_get_event_deletion_request


@pytest.mark.django_db(transaction=True)
@pytest.mark.postgres
def test_concurrent_event_requests_retry_the_pending_unique_constraint(staff_user, sample_event):
    both_read = Barrier(2)

    def submit(_):
        paused = False

        def after_pending_read(execute, sql, params, many, context):
            nonlocal paused
            result = execute(sql, params, many, context)
            if not paused and sql.lstrip().startswith("SELECT") and '"core_deletionrequest"' in sql:
                paused = True
                both_read.wait(timeout=10)
            return result

        try:
            with connection.execute_wrapper(after_pending_read):
                deletion_request, created = create_or_get_event_deletion_request(sample_event, staff_user, "Antrag")
                return deletion_request.pk, created
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, range(2)))
    assert results[0][0] == results[1][0]
    assert sorted(created for _, created in results) == [False, True]
    assert DeletionRequest.objects.filter(target_id=sample_event.pk, status="pending").count() == 1
    assert AuditLog.objects.filter(action=AuditLog.Action.DELETION_REQUESTED).count() == 1
