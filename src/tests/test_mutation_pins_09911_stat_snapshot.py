"""Delta STAT pins for reading the persisted monthly statistics payload."""

from datetime import date

import pytest

from core.models import Facility, StatisticsSnapshot
from core.services.dashboard.snapshot import get_statistics_hybrid

pytestmark = pytest.mark.django_db


def test_existing_snapshot_returns_the_requested_facility_and_month_payload(facility):
    """The hybrid reader loads the standard payload for the requested facility and month."""
    other_facility = Facility.objects.create(organization=facility.organization, name="Other facility")
    expected = {"total_contacts": 7, "by_document_type": [{"name": "Contact", "count": 7}]}
    StatisticsSnapshot.objects.create(facility=facility, year=2024, month=6, data=expected)
    StatisticsSnapshot.objects.create(facility=facility, year=2024, month=5, data={"total_contacts": 3})
    StatisticsSnapshot.objects.create(facility=facility, year=2023, month=6, data={"total_contacts": 4})
    StatisticsSnapshot.objects.create(facility=other_facility, year=2024, month=6, data={"total_contacts": 99})

    result = get_statistics_hybrid(facility, date(2024, 6, 1), date(2024, 6, 30))
    assert result["total_contacts"] == expected["total_contacts"]
    assert [(row["name"], row["count"]) for row in result["by_document_type"]] == [("Contact", 7)]
