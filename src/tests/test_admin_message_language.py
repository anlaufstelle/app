"""Adding an account, switching field templates and the titles speak the administrator's language (Refs #3359)."""

import re
from unittest.mock import patch

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.messages import constants as levels
from django.contrib.messages import get_messages
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils.translation import override

from core.admin.users import UserAdmin
from core.admin_site import anlaufstelle_admin_site
from core.models import FieldTemplate, User

pytestmark = pytest.mark.django_db

languages = pytest.mark.parametrize("language", ["de", "en"])


@pytest.fixture
def signed_in(client, super_admin_user, language):
    super_admin_user.preferred_language = language
    super_admin_user.save(update_fields=["preferred_language"])
    client.force_login(super_admin_user)
    return client


def _notices(response):
    assert response.status_code == 302
    return [(message.level, str(message)) for message in get_messages(response.wsgi_request)]


def _added(browser, **values):
    """What the administrator is told, without Django's own sentence about the new record."""
    data = {"username": "new-account", "email": "new@example.invalid", "role": User.Role.STAFF, "display_name": "New"}
    return _notices(browser.post(reverse("admin:core_user_add"), data | values))[:-1]


@languages
class TestAddingAnAccount:
    def test_the_invitation_is_sent(self, signed_in, facility, language):
        assert _added(signed_in, facility=str(facility.pk)) == [
            (
                levels.SUCCESS,
                {
                    "de": "Einladungslink wurde an new@example.invalid gesendet.",
                    "en": "The invitation link was sent to new@example.invalid.",
                }[language],
            )
        ]

    @pytest.mark.parametrize("role", [User.Role.STAFF, User.Role.SUPER_ADMIN])
    def test_the_invitation_does_not_leave(self, signed_in, facility, language, role):
        """Only the Django admin sends the invitation of a system account again."""
        with patch("core.admin.users.send_invite_email", side_effect=RuntimeError("relay")):
            notices = _added(signed_in, role=role, facility="" if role == User.Role.SUPER_ADMIN else str(facility.pk))

        assert notices == [
            (
                levels.ERROR,
                {
                    ("de", User.Role.STAFF): "Einladungs-E-Mail konnte nicht versendet werden. Einladung unter "
                    "Verwaltung → Zugänge per „Einladung erneut senden“ auslösen.",
                    ("de", User.Role.SUPER_ADMIN): "Einladungs-E-Mail konnte nicht versendet werden. Einladung im "
                    "Django-Admin über die Aktion „Einladung erneut senden“ auslösen.",
                    ("en", User.Role.STAFF): "The invitation email could not be sent. Send it from Management → "
                    "Access with “Resend invitation”.",
                    ("en", User.Role.SUPER_ADMIN): "The invitation email could not be sent. Send it from the Django "
                    "admin with the action “Resend invitation”.",
                }[language, role],
            )
        ]

    def test_an_initial_password_is_shown(self, signed_in, facility, language):
        [(warning_level, warning), (level, shown)] = _added(signed_in, facility=str(facility.pk), email="")

        assert (warning_level, level) == (levels.WARNING, levels.SUCCESS)
        assert (
            warning
            == {
                "de": "Keine E-Mail-Adresse hinterlegt — Fallback auf Klartext-Initialpasswort. Sicherer Weg: E-Mail "
                "nachtragen und Einladung erneut versenden.",
                "en": "No email address on file — an initial password in plain text is used instead. The safer way: "
                "add an email address and resend the invitation.",
            }[language]
        )
        pattern = {
            "de": r"Initialpasswort für new-account: (\S{12}) — Bitte notieren, es wird nicht erneut angezeigt!",
            "en": r"Initial password for new-account: (\S{12}) — Please write it down, it will not be shown again!",
        }[language]
        password = re.fullmatch(pattern, shown)
        assert password, shown
        assert User.objects.get(username="new-account").check_password(password[1])


@languages
class TestSwitchingFieldTemplates:
    NAMES = {
        "de": {
            "deactivate_selected": "Ausgewählte Feldvorlagen deaktivieren",
            "activate_selected": "Ausgewählte Feldvorlagen aktivieren",
        },
        "en": {
            "deactivate_selected": "Deactivate selected field templates",
            "activate_selected": "Activate selected field templates",
        },
    }

    def test_the_names_of_the_actions(self, signed_in, facility, language):
        FieldTemplate.objects.create(facility=facility, name="Remark", field_type=FieldTemplate.FieldType.TEXT)

        page = signed_in.get(reverse("admin:core_fieldtemplate_changelist"))

        choices = dict(page.context["action_form"].fields["action"].choices)
        assert {name: str(choices[name]) for name in self.NAMES["de"]} == self.NAMES[language]

    @pytest.mark.parametrize("activate", [True, False], ids=["activate", "deactivate"])
    def test_the_message(self, signed_in, facility, language, activate):
        rows = [
            FieldTemplate.objects.create(
                facility=facility, name=name, field_type=FieldTemplate.FieldType.TEXT, is_active=not activate
            )
            for name in ("Remark", "Note")
        ]
        action = "activate_selected" if activate else "deactivate_selected"

        notices = _notices(
            signed_in.post(
                reverse("admin:core_fieldtemplate_changelist"),
                {"action": action, ACTION_CHECKBOX_NAME: [str(row.pk) for row in rows]},
            )
        )

        assert notices == [
            (
                levels.SUCCESS,
                {
                    ("de", True): "2 Feldvorlage(n) aktiviert.",
                    ("de", False): "2 Feldvorlage(n) deaktiviert.",
                    ("en", True): "2 field template(s) activated.",
                    ("en", False): "2 field template(s) deactivated.",
                }[language, activate],
            )
        ]


@languages
class TestTheTitles:
    def test_the_start_page(self, signed_in, language):
        page = signed_in.get(reverse("admin:index"))

        title = {"de": "Datenverwaltung", "en": "Data administration"}[language]
        assert str(page.context["title"]) == title
        assert f"{title} | Anlaufstelle" in " ".join(page.content.decode().split())

    def test_the_header(self, language):
        header = {"de": "Anlaufstelle Verwaltung", "en": "Anlaufstelle administration"}[language]

        with override(language):
            assert str(anlaufstelle_admin_site.site_header) == header


@languages
def test_the_refusal_of_the_system_role(rf, admin_user, staff_user, language):
    """The form refuses the role before; the error page does not show this reason."""
    request = rf.post("/")
    request.user = admin_user
    request.current_facility = admin_user.facility
    staff_user.role = User.Role.SUPER_ADMIN

    with override(language), pytest.raises(PermissionDenied) as refusal:
        UserAdmin(User, anlaufstelle_admin_site).save_model(request, staff_user, form=None, change=True)

    assert (
        str(refusal.value)
        == {
            "de": "Nur super_admin darf die Rolle „Systemadministration“ vergeben.",
            "en": 'Only super_admin may assign the role "System administration".',
        }[language]
    )
