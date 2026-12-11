"""The mail cooldown holds with Django's Redis cache backend (Refs #3232).

Production uses ``django.core.cache.backends.redis.RedisCache`` when
``REDIS_URL`` is set. No Redis server runs in the test suite, so these tests
put the real backend in front of a stand-in client that implements the
documented Redis ``SET`` options (``NX``: write only if the key is absent;
``EX``: expiry in seconds). They pin that a cooldown claim reaches Redis as
one conditional ``SET … EX … NX`` command, which Redis executes atomically,
and that no read-before-write in Python could let two workers both claim.
"""

from __future__ import annotations

import pytest
from django.core import mail
from django.core.cache import caches
from django.core.cache.backends.redis import RedisCacheClient
from django.test import override_settings

from core.services.security.recovery_mail import RESET_FLOW, UNLOCK_FLOW, claim_mail, release_mail

pytestmark = pytest.mark.django_db

COOLDOWN = 15 * 60
REDIS_CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": "redis://cooldown-test.invalid:6379/0",
    }
}


class StandInRedis:
    """In-memory stand-in for the commands the cooldown sends to Redis."""

    def __init__(self):
        self.now = 0
        self.store = {}
        self.calls = []

    def _alive(self, key):
        entry = self.store.get(key)
        if entry is not None and entry[1] is not None and entry[1] <= self.now:
            del self.store[key]
            entry = None
        return entry

    def set(self, key, value, ex=None, nx=False):
        self.calls.append(("set", ex, nx))
        if nx and self._alive(key) is not None:
            return None
        self.store[key] = (value, None if ex is None else self.now + ex)
        return True

    def get(self, key):
        self.calls.append(("get",))
        entry = self._alive(key)
        return None if entry is None else entry[0]

    def delete(self, *keys):
        self.calls.append(("delete",))
        return sum(self.store.pop(key, None) is not None for key in keys)


@pytest.fixture
def redis_server(monkeypatch):
    server = StandInRedis()
    monkeypatch.setattr(RedisCacheClient, "get_client", lambda self, key=None, *, write=False: server)
    with override_settings(CACHES=REDIS_CACHES, RATELIMIT_ENABLE=False):
        yield server


def test_backend_under_test_is_django_redis_cache(redis_server):
    assert type(caches["default"]).__name__ == "RedisCache"


@pytest.mark.parametrize("flow", [RESET_FLOW, UNLOCK_FLOW])
def test_claim_is_one_conditional_set_with_the_cooldown_as_expiry(redis_server, staff_user, flow):
    assert claim_mail(flow, staff_user) is True
    assert redis_server.calls == [("set", COOLDOWN, True)]

    assert claim_mail(flow, staff_user) is False
    assert redis_server.calls == [("set", COOLDOWN, True)] * 2


def test_cooldown_holds_until_the_last_second_and_ends_on_expiry(redis_server, staff_user):
    assert claim_mail(RESET_FLOW, staff_user) is True

    redis_server.now = COOLDOWN - 1
    assert claim_mail(RESET_FLOW, staff_user) is False
    redis_server.now = COOLDOWN
    assert claim_mail(RESET_FLOW, staff_user) is True


def test_claims_are_kept_apart_per_account_and_flow(redis_server, staff_user, lead_user):
    assert claim_mail(RESET_FLOW, staff_user) is True
    assert claim_mail(UNLOCK_FLOW, staff_user) is True
    assert claim_mail(RESET_FLOW, lead_user) is True
    assert claim_mail(RESET_FLOW, staff_user) is False


def test_failed_delivery_releases_the_claim(redis_server, staff_user):
    assert claim_mail(RESET_FLOW, staff_user) is True
    release_mail(RESET_FLOW, staff_user)
    assert claim_mail(RESET_FLOW, staff_user) is True


def test_second_reset_request_sends_no_mail_with_redis(redis_server, client, staff_user):
    staff_user.email = "redis-cooldown@example.org"
    staff_user.save(update_fields=["email"])

    for ip in ("10.63.0.1", "10.63.0.2"):
        client.post("/password-reset/", {"email": staff_user.email}, REMOTE_ADDR=ip)

    assert len(mail.outbox) == 1
    assert ("set", COOLDOWN, True) in redis_server.calls
