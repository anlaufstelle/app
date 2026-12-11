"""Login form of the application (Refs #3232)."""

from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.signals import user_login_failed

from core.models.user import deferred_password_rehash


class DeferredRehashAuthenticationForm(AuthenticationForm):
    """Authenticate without upgrading the password hash yet.

    ``CustomLoginView.form_valid`` may still refuse the login (lock, archived
    facility); a hash upgrade at that point would end the account's sessions
    and reset links. The view finishes the held-back check once the login is
    allowed and refuses it if the password changed in between.
    """

    def clean(self):
        with deferred_password_rehash():
            return super().clean()


def record_stale_password_failure(request, username) -> None:
    """Leave the trail of a wrong password for a password changed mid-login.

    Sends the signal ``authenticate()`` sends for a wrong password, so the
    attempt writes the same ``LOGIN_FAILED`` row and counts like one.
    """
    user_login_failed.send(sender=__name__, credentials={"username": username or ""}, request=request)
