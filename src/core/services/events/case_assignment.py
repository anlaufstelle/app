"""Shared case assignment boundary for event creation, redisplay and pickers."""

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from core.models import Case
from core.modules import module_enabled
from core.retention.legal_holds import exclude_cases_with_active_holds
from core.services.case import cases_with_live_client
from core.services.compliance import allowed_sensitivities_for_user


class CaseAssignmentError(ValidationError):
    """Keep assignment failures distinct from dynamic fields named case."""


#: The case is out of reach for this role, gone with its person or anonymised.
CASE_UNAVAILABLE_MESSAGE = _("Der Fall ist nicht mehr verfügbar oder nicht zugänglich.")


def accessible_cases(facility, user):
    """Live cases this role may link contacts to, whatever their status (role and sensitivity policy)."""
    cases = cases_with_live_client().for_facility(facility).filter(anonymized_at__isnull=True)
    if (
        user is None
        or not user.is_staff_or_above
        or user.facility_id != facility.pk
        or not module_enabled(facility, "cases")
    ):
        return cases.none()
    return cases.filter(
        Q(document_type__isnull=True) | Q(document_type__sensitivity__in=allowed_sensitivities_for_user(user))
    )


def assignable_cases(facility, user, *, for_choices=False):
    """Offer live open cases using the existing role and sensitivity policy."""
    visible = accessible_cases(facility, user).filter(status=Case.Status.OPEN)
    return exclude_cases_with_active_holds(visible, facility) if for_choices else visible


def assert_case_accessible(case, user):
    """Check a locked case before changing either end of an event link.

    Only the access boundary: the legal hold and the closed case follow in
    this order (Refs #3202), so a role without access learns neither.
    """
    if not accessible_cases(case.facility, user).filter(pk=case.pk).exists():
        raise ValidationError(CASE_UNAVAILABLE_MESSAGE)
