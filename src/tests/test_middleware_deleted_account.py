"""Only a deleted account turns a failed commit into "no permission" (Refs #3356).

The races themselves are in ``test_upload_account_change_locks``.
"""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.db import DataError, IntegrityError, transaction

from core.middleware.deleted_account import DeletedAccountMiddleware
from core.models import User

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def answer(rf):
    """What the middleware does with an error the view of *user* ended with."""

    def process(user, error):
        request = rf.post("/")
        request.user = user
        return DeletedAccountMiddleware(lambda _request: None).process_exception(request, error)

    return process


@pytest.fixture
def deleted_user(staff_user):
    User.objects.filter(pk=staff_user.pk).delete()
    return staff_user


def test_the_deleted_account_is_refused(answer, deleted_user):
    with pytest.raises(PermissionDenied):
        answer(deleted_user, IntegrityError("foreign key"))


def test_the_refusal_carries_no_analytics_of_the_demo(rf, deleted_user):
    """Raising skips the middleware that says so for every other error."""
    request = rf.post("/")
    request.user = deleted_user
    with pytest.raises(PermissionDenied):
        DeletedAccountMiddleware(lambda _request: None).process_exception(request, IntegrityError("foreign key"))
    assert request.suppress_demo_analytics


def test_the_violated_constraint_of_an_existing_account_surfaces(answer, staff_user):
    assert answer(staff_user, IntegrityError("another constraint")) is None


@pytest.mark.parametrize("error", [DataError("value too long"), ValueError("bug")])
def test_any_other_error_surfaces(answer, deleted_user, error):
    assert answer(deleted_user, error) is None


def test_an_anonymous_request_has_no_account_to_look_at(answer, django_assert_num_queries):
    with django_assert_num_queries(0):
        assert answer(AnonymousUser(), IntegrityError("foreign key")) is None


def test_no_query_runs_in_a_transaction_that_is_still_open(answer, deleted_user, django_assert_num_queries):
    """It may be broken; a query would then hide the error."""
    with transaction.atomic(), django_assert_num_queries(0):
        assert answer(deleted_user, IntegrityError("foreign key")) is None
