"""Shared read boundary for tasks belonging to live people or no person."""

from django.db.models import Q, QuerySet

from core.models import WorkItem
from core.modules import module_enabled


def readable_person_filter() -> Q:
    """Allow no person or an active person outside the trash."""
    return Q(client__isnull=True) | Q(client__is_deleted=False, client__is_active=True)


def workitems_for_read(facility) -> QuerySet[WorkItem]:
    """Keep personless tasks and tasks whose person is active and outside the trash."""
    scoped = WorkItem.objects.for_facility(facility)
    return scoped.filter(readable_person_filter()) if module_enabled(facility, "workitems") else scoped.none()
