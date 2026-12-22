"""The account forms of the admin leave the columns they do not show alone (Refs #3356).

Saving an account in the admin writes the whole row. A column the form does
not show, such as the salt of the offline access, is written with the value
the form read. If somebody else changes it in between, for example by
revoking the offline access, the change must not be taken back. The admin
therefore locks the account before the form reads it.

The races run real transactions on two PostgreSQL connections and change all
these columns at once. ``HIDDEN_COLUMNS`` has to name every column the form
does not show, so a new column of the account is covered as soon as it exists.
"""

from datetime import UTC, datetime

import pytest
from django.contrib.auth.hashers import make_password
from django.urls import reverse

from core.admin_site import anlaufstelle_admin_site
from core.models import User
from tests.test_account_change_lock_cycles import NEW_PASSWORD, _browser
from tests.test_account_permission_races import (  # noqa: F401 - account is a fixture
    DONE,
    Way,
    _admin_form,
    _post,
    account,
    both_races,
)

pytestmark = pytest.mark.postgres

MOMENT = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)

# What the account holds when the form is opened, and what somebody else stores meanwhile.
HIDDEN_COLUMNS = {
    "password": ("!before", make_password("Chosen-Meanwhile-3356", hasher="md5")),
    "last_login": (None, MOMENT),
    "is_staff": (False, True),
    "is_superuser": (False, True),
    "mfa_setup_deadline": (None, MOMENT),
    "mfa_backup_recovery_digest": ("a" * 64, ""),
    "mfa_backup_recovery_expires_at": (MOMENT, None),
    "show_quick_exit_button": (True, False),
    "offline_key_salt": ("salt-before", ""),
    "ban_details_fingerprint": ("b" * 64, ""),
}


def _change_form(user, account):  # noqa: F811
    return _admin_form(user, account, display_name="Edited")


def _password_form(user, account):  # noqa: F811
    data = {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD, "usable_password": "true"}
    return _post(_browser(user), reverse("admin:auth_user_password_change", args=[account.pk]), data)


@pytest.mark.django_db(transaction=True)
@both_races
@pytest.mark.parametrize("form", [_change_form, _password_form], ids=["change form", "password form"])
def test_a_change_of_a_hidden_column_is_not_taken_back(admin_user, account, form, race):  # noqa: F811
    User.objects.filter(pk=account.pk).update(**{name: before for name, (before, _after) in HIDDEN_COLUMNS.items()})
    meanwhile = {name: after for name, (_before, after) in HIDDEN_COLUMNS.items()}

    assert race(Way(form, None), admin_user, account, **meanwhile) == DONE

    account.refresh_from_db()
    if form is _password_form:
        assert account.check_password(NEW_PASSWORD)
        del meanwhile["password"]
    else:
        assert account.display_name == "Edited"
    assert [name for name, value in meanwhile.items() if getattr(account, name) != value] == []


@pytest.mark.django_db
class TestEveryColumnIsAccountedFor:
    def test_the_form_state_or_this_file_names_every_column(self, rf, admin_user, facility, account):  # noqa: F811
        """A shown column is part of the signed form state; a hidden one belongs into ``HIDDEN_COLUMNS``."""
        request = rf.get("/")
        request.user, request.current_facility = admin_user, facility
        model_admin = anlaufstelle_admin_site.get_model_admin(User)
        form = model_admin.get_form(request, account, change=True)(instance=account)
        shown = set(form._form_state()["fields"]) | {"facility"}
        columns = {field.name for field in User._meta.concrete_fields if not field.primary_key}

        assert "facility" in form.fields
        assert shown.isdisjoint(HIDDEN_COLUMNS)
        assert columns - shown == HIDDEN_COLUMNS.keys()

    def test_the_list_offers_no_editing(self):
        """Django saves editable lists without the lock that the forms take before they read the account."""
        assert anlaufstelle_admin_site.get_model_admin(User).list_editable == ()
