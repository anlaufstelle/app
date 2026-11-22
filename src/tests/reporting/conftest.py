"""Gemeinsame Fixtures der reporting-Testfamilie."""

from datetime import timedelta

import pytest
from django.utils import timezone


@pytest.fixture
def date_range():
    today = timezone.localdate()
    return today - timedelta(days=1), today + timedelta(days=1)
