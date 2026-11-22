"""Pending counts shared by the navigation and overview pages."""

from functools import cached_property

from core.models import DeletionRequest, RectificationRequest


class PendingReviewCounts:
    def __init__(self, facility):
        self.facility = facility

    @classmethod
    def for_request(cls, request, facility):
        counts = getattr(request, "_pending_review_counts", None)
        if counts is None or counts.facility != facility:
            counts = cls(facility)
            request._pending_review_counts = counts
        return counts

    def _pending_deletions(self):
        return DeletionRequest.objects.for_facility(self.facility).filter(status=DeletionRequest.Status.PENDING)

    @cached_property
    def deletions(self):
        return self._pending_deletions().count()

    def own_deletions(self, user):
        return self._pending_deletions().filter(requested_by=user).count()

    @cached_property
    def rectifications(self):
        return (
            RectificationRequest.objects.for_facility(self.facility)
            .filter(
                status=RectificationRequest.Status.PENDING,
                target_client__is_deleted=False,
                target_client__is_active=True,
            )
            .count()
        )
