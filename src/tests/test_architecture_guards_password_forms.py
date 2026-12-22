"""Django's password forms save the whole account as it was read (Refs #3356).

``form.save()`` of such a form writes every column with the value from the
beginning of the request. An account that was deactivated in between is active
again, a new role or facility is lost. A new way to set a password therefore
has to go through ``set_own_password`` or lock the account before it is read.
"""

import ast
import inspect
from pathlib import Path

import pytest
import unfold.forms
from django.contrib.auth import forms as auth_forms
from django.contrib.auth import views as auth_views
from django.forms import ModelForm
from django.urls import URLResolver, get_resolver

from core.views.auth import CustomPasswordChangeView, CustomPasswordResetConfirmView

pytestmark = pytest.mark.architecture

SRC = Path(__file__).resolve().parents[1]

# Reviewed uses. A new one belongs here once a race like the ones named here covers it.
REVIEWED = {
    # ``form_valid`` stores the password with ``set_own_password``: test_own_password_races.py.
    "core/views/auth.py": {"PasswordChangeView", "PasswordResetConfirmView"},
    # The own password in the admin site, handed to ``CustomPasswordChangeView``: the same file.
    "core/admin_site.py": {"AdminOwnPasswordChangeForm"},
    # ``user_change_password`` locks the account before the form reads it: test_account_form_hidden_columns.py.
    "core/admin/users.py": {"AdminPasswordChangeForm"},
}


def _classes(module):
    return {name: cls for name, cls in vars(module).items() if inspect.isclass(cls)}


def _password_form_names():
    """Forms that set the password of a stored account, and the views built on them; not those that create one."""
    forms = {
        name: cls
        for module in (auth_forms, unfold.forms)
        for name, cls in _classes(module).items()
        if issubclass(cls, auth_forms.SetPasswordMixin) and not issubclass(cls, ModelForm)
    }
    views = {
        name: cls
        for name, cls in _classes(auth_views).items()
        if getattr(cls, "form_class", None) in set(forms.values())
    }
    return forms.keys() | views.keys()


def find_password_form_uses(root: Path) -> dict[str, set[str]]:
    names = _password_form_names()
    uses: dict[str, set[str]] = {}
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith("tests/"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            found = {
                getattr(node, "id", None),
                getattr(node, "attr", None),
                *(alias.name for alias in getattr(node, "names", ()) if isinstance(alias, ast.alias)),
            } & names
            if found:
                uses.setdefault(relative, set()).update(found)
    return uses


def _routed_views(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from _routed_views(pattern.url_patterns)
        else:
            yield pattern.name, getattr(pattern.callback, "view_class", None)


def test_the_forms_and_views_are_recognised():
    """The names come from the libraries, so an update that adds or renames one is noticed."""
    assert _password_form_names() == {
        "SetPasswordMixin",
        "SetPasswordForm",
        "PasswordChangeForm",
        "AdminPasswordChangeForm",
        "AdminOwnPasswordChangeForm",
        "BaseAdminPasswordChangeForm",
        "BaseAdminOwnPasswordChangeForm",
        "PasswordChangeView",
        "PasswordResetConfirmView",
    }


def test_every_use_is_reviewed():
    assert find_password_form_uses(SRC) == REVIEWED


def test_every_routed_view_stores_the_password_under_the_lock():
    built_on = (auth_views.PasswordChangeView, auth_views.PasswordResetConfirmView)
    views = {
        name: view for name, view in _routed_views(get_resolver().url_patterns) if view and issubclass(view, built_on)
    }

    assert views.keys() == {"password_change", "password_reset_confirm", "invite_confirm"}
    reviewed = {CustomPasswordChangeView.form_valid, CustomPasswordResetConfirmView.form_valid}
    assert [name for name, view in views.items() if view.form_valid not in reviewed] == []


@pytest.mark.parametrize(
    "source",
    [
        "from django.contrib.auth.forms import SetPasswordForm\n",
        "from django.contrib.auth import views\n\nclass New(views.PasswordResetConfirmView):\n    pass\n",
        "from unfold.forms import AdminOwnPasswordChangeForm as Form\n",
    ],
)
def test_a_new_use_is_found(tmp_path, source):
    (tmp_path / "offender.py").write_text(source)
    assert find_password_form_uses(tmp_path).keys() == {"offender.py"}


def test_the_forms_that_create_an_account_are_left_alone(tmp_path):
    (tmp_path / "creation.py").write_text("from django.contrib.auth.forms import UserCreationForm\n")
    assert find_password_form_uses(tmp_path) == {}
