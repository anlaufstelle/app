"""The pinned rate-limit window must not depend on how long a counting loop runs (Refs #3341).

``ratelimit_enabled`` pins the counting window, but the counter lives in the
LocMem cache, which expires entries on the real clock. On a slow host a loop
of 121 probes took 99 s and the counter expired before the last request, so
the expected 429 turned into a regular answer.
"""

import time

import pytest
from django.core.cache.backends import locmem


class _ShiftedTime:
    """Stands in for the ``time`` module of the LocMem backend, shifted by ``offset`` seconds."""

    def __init__(self) -> None:
        self.offset = 0.0

    def time(self) -> float:
        return time.time() + self.offset


@pytest.mark.django_db
def test_the_counter_outlives_a_slow_counting_loop(client, ratelimit_enabled, monkeypatch):
    shifted = _ShiftedTime()
    monkeypatch.setattr(locmem, "time", shifted)
    for _ in range(120):
        assert client.get("/health/").status_code == 200

    shifted.offset = 120.0  # the loop took two minutes of real time

    assert client.get("/health/").status_code == 429
