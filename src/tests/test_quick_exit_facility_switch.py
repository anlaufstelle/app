"""Facility-wide switch of the shoulder-surfing protection (Refs #3098).

The facility turns quick exit, its shortcuts and the privacy screen on or off
for all its accounts. The personal switch of the profile (Refs #2971) stays and
only hides the button. The script side lives in ``tests/js/quick-exit.test.mjs``.
"""

from __future__ import annotations

import uuid
from html.parser import HTMLParser

import pytest
from django.db import connection
from django.urls import reverse

from core.admin.system import SettingsAdmin
from core.admin_site import anlaufstelle_admin_site
from core.forms.facility_settings import FacilitySettingsForm
from core.models import AuditLog, Settings
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

FIELD = "shoulder_surfing_protection_enabled"
BUTTON = 'data-testid="quick-exit-button"'


class _Body(HTMLParser):
    def __init__(self):
        super().__init__()
        self.attributes: dict[str, str | None] = {}

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.attributes = dict(attrs)


def _body(html):
    parser = _Body()
    parser.feed(html)
    return parser.attributes


class _Slots(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hidden: list[bool] = []

    def handle_starttag(self, tag, attrs):
        if "data-quick-exit-slot" in dict(attrs):
            self.hidden.append("hidden" in dict(attrs))


def _slot_hidden(html):
    """One entry per button slot of the page: whether it ships hidden."""
    parser = _Slots()
    parser.feed(html)
    return parser.hidden


def _page(client, user, url_name="core:zeitstrom"):
    client.force_login(user)
    response = client.get(reverse(url_name))
    assert response.status_code == 200
    return response.content.decode()


def _post_data(settings_obj, **overrides):
    """What the settings page submits for the stored values."""
    data = {"expected_updated_at": settings_obj.updated_at.isoformat()}
    for name in FacilitySettingsForm.Meta.fields:
        value = getattr(settings_obj, name)
        if isinstance(value, bool):
            if value:
                data[name] = "on"
            elif name == FIELD:
                data[name] = "false"
        elif value is None:
            data[name] = ""
        else:
            data[name] = str(getattr(value, "pk", value))
    for name, value in overrides.items():
        if value is False:
            if name == FIELD:
                data[name] = "false"
            else:
                data.pop(name, None)
        else:
            data[name] = "on" if value is True else value
    return data


def _disable(settings_obj):
    Settings.objects.filter(pk=settings_obj.pk).update(**{FIELD: False})


@pytest.fixture
def neighbour_settings(second_facility):
    return Settings.objects.create(facility=second_facility)


@pytest.mark.django_db
class TestStoredSwitch:
    def test_new_rows_are_protected(self, settings_obj):
        settings_obj.refresh_from_db()
        assert getattr(settings_obj, FIELD) is True

    def test_database_default_keeps_rows_written_without_the_column_protected(self, settings_obj):
        field = Settings._meta.get_field(FIELD)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'core_settings' AND column_name = %s",
                [field.column],
            )
            assert cursor.fetchone() == ("true",)

    def test_the_switch_is_listed_first_in_its_form_group(self, facility, settings_obj):
        form = FacilitySettingsForm(instance=settings_obj, facility=facility)
        groups = {str(title): [bound.name for bound in fields] for title, fields in form.grouped_fields}
        assert groups["Mitschauen-Schutz"] == [FIELD, "quick_exit_url", "privacy_screen_on_blur"]
        assert form.fields[FIELD].required is False
        assert "alle" in str(form.fields[FIELD].help_text)


@pytest.mark.django_db
class TestWhoMaySwitch:
    def test_facility_admin_switches_off_for_the_own_facility_only(
        self, client, admin_user, settings_obj, neighbour_settings
    ):
        client.force_login(admin_user)

        response = client.post(reverse("core:facility_settings"), _post_data(settings_obj, **{FIELD: False}))

        assert response.status_code == 302
        settings_obj.refresh_from_db()
        neighbour_settings.refresh_from_db()
        assert getattr(settings_obj, FIELD) is False
        assert getattr(neighbour_settings, FIELD) is True
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.facility_id == settings_obj.facility_id
        assert entry.detail["changed_fields"] == [FIELD]
        assert entry.detail["changes"] == {FIELD: {"old": True, "new": False}}

    def test_switching_back_on_is_audited_and_keeps_target_and_privacy_screen(self, client, admin_user, settings_obj):
        settings_obj.quick_exit_url = "https://example.org/weather"
        settings_obj.privacy_screen_on_blur = True
        setattr(settings_obj, FIELD, False)
        settings_obj.save()
        client.force_login(admin_user)

        response = client.post(reverse("core:facility_settings"), _post_data(settings_obj, **{FIELD: True}))

        assert response.status_code == 302
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.detail["changes"] == {FIELD: {"old": False, "new": True}}
        body = _body(_page(client, admin_user))
        assert body["data-quick-exit-enabled"] == "1"
        assert body["data-quick-exit-url"] == "https://example.org/weather"
        assert body["data-privacy-screen"] == "1"

    @pytest.mark.parametrize("user_fixture", ["lead_user", "staff_user", "assistant_user", "super_admin_user"])
    def test_other_roles_cannot_switch(self, client, request, settings_obj, user_fixture):
        client.force_login(request.getfixturevalue(user_fixture))

        response = client.post(reverse("core:facility_settings"), _post_data(settings_obj, **{FIELD: False}))

        assert response.status_code == 403
        settings_obj.refresh_from_db()
        assert getattr(settings_obj, FIELD) is True
        assert not AuditLog.objects.filter(action=AuditLog.Action.SETTINGS_CHANGE).exists()


@pytest.mark.django_db
class TestEffectOnPages:
    @pytest.mark.parametrize("url_name", ["core:zeitstrom", "password_change", "mfa_setup", "core:account_profile"])
    def test_the_button_ships_hidden_in_the_switched_off_facility(self, client, staff_user, settings_obj, url_name):
        _disable(settings_obj)

        html = _page(client, staff_user, url_name)

        assert BUTTON in html
        assert _slot_hidden(html) == [True]
        assert _body(html)["data-quick-exit-enabled"] == "0"
        assert _body(html)["data-quick-exit-button"] == "0"

    def test_the_neighbour_facility_keeps_button_and_profile_section(
        self, client, second_facility_user, settings_obj, neighbour_settings
    ):
        _disable(settings_obj)

        html = _page(client, second_facility_user, "core:account_profile")

        assert BUTTON in html
        assert 'name="show_quick_exit_button"' in html
        assert _body(html)["data-quick-exit-enabled"] == "1"

    @pytest.mark.parametrize("personal", [True, False])
    def test_profile_section_is_gone_when_switched_off(self, client, staff_user, settings_obj, personal):
        staff_user.show_quick_exit_button = personal
        staff_user.save(update_fields=["show_quick_exit_button"])
        _disable(settings_obj)

        html = _page(client, staff_user, "core:account_profile")

        assert 'name="show_quick_exit_button"' not in html
        assert 'id="quick-exit-settings"' not in html

    @pytest.mark.parametrize("url_name", ["core:zeitstrom", "password_change"])
    def test_personal_switch_hides_only_the_button(self, client, staff_user, settings_obj, url_name):
        staff_user.show_quick_exit_button = False
        staff_user.save(update_fields=["show_quick_exit_button"])

        html = _page(client, staff_user, url_name)

        assert BUTTON in html
        assert _slot_hidden(html) == [True]
        assert _body(html)["data-quick-exit-enabled"] == "1"
        assert _body(html)["data-quick-exit-button"] == "0"

    def test_both_switches_on_show_the_button(self, client, staff_user, settings_obj):
        html = _page(client, staff_user)

        assert BUTTON in html
        assert _slot_hidden(html) == [False]
        assert _body(html)["data-quick-exit-enabled"] == "1"
        assert _body(html)["data-quick-exit-button"] == "1"

    def test_a_facility_without_settings_row_stays_protected(self, client, staff_user):
        assert not Settings.objects.filter(facility=staff_user.facility).exists()

        html = _page(client, staff_user)

        assert BUTTON in html
        assert _body(html)["data-quick-exit-enabled"] == "1"


@pytest.mark.django_db
class TestOfflineShellStaysNeutral:
    """The precached shells render the same bytes whatever the switches say."""

    def test_shell_markup_ignores_both_switches_and_marks_the_button_slot(self, client, staff_user, settings_obj):
        url = reverse("core:offline_client_shell")
        client.force_login(staff_user)
        before = client.get(url).content
        _disable(settings_obj)
        staff_user.show_quick_exit_button = False
        staff_user.save(update_fields=["show_quick_exit_button"])

        after = client.get(url).content

        assert after == before
        assert b"data-quick-exit-slot" in after


class _SwitchInputs(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inputs: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "input" and attributes.get("name") == FIELD:
            self.inputs.append((attributes.get("type") or "", attributes.get("value") or ""))


def _switch_inputs(html):
    parser = _SwitchInputs()
    parser.feed(html)
    return parser.inputs


@pytest.mark.django_db
class TestFormsWithoutTheSwitch:
    """A form opened before the field existed must not turn the protection off."""

    @pytest.mark.parametrize("stored", [True, False])
    def test_settings_page_keeps_the_stored_switch(self, client, admin_user, settings_obj, stored):
        Settings.objects.filter(pk=settings_obj.pk).update(**{FIELD: stored})
        settings_obj.refresh_from_db()
        data = _post_data(settings_obj, quick_exit_url="https://example.org/weather")
        data.pop(FIELD, None)
        client.force_login(admin_user)

        response = client.post(reverse("core:facility_settings"), data)

        assert response.status_code == 302
        settings_obj.refresh_from_db()
        assert settings_obj.quick_exit_url == "https://example.org/weather"
        assert getattr(settings_obj, FIELD) is stored
        entry = AuditLog.objects.get(action=AuditLog.Action.SETTINGS_CHANGE)
        assert entry.detail["changed_fields"] == ["quick_exit_url"]

    def test_the_page_posts_a_value_for_the_unchecked_box(self, client, admin_user, settings_obj):
        client.force_login(admin_user)

        html = client.get(reverse("core:facility_settings")).content.decode()

        assert _switch_inputs(html) == [("hidden", "false"), ("checkbox", "")]

    @pytest.mark.parametrize("stored", [True, False])
    def test_admin_site_form_tells_absent_from_unchecked(self, rf, super_admin_user, settings_obj, stored):
        Settings.objects.filter(pk=settings_obj.pk).update(**{FIELD: stored})
        settings_obj.refresh_from_db()
        request = rf.get("/")
        request.user = super_admin_user
        form_class = SettingsAdmin(Settings, anlaufstelle_admin_site).get_form(request, settings_obj, change=True)
        unbound = form_class(instance=settings_obj)
        data = {}
        for name in unbound.fields:
            value = unbound[name].value()
            if value is True:
                data[name] = "on"
            elif value is not False and value is not None:
                data[name] = value

        data.pop(FIELD, None)
        old_page = form_class(data, instance=Settings.objects.get(pk=settings_obj.pk))
        assert old_page.is_valid(), old_page.errors
        assert old_page.cleaned_data[FIELD] is stored

        unchecked = form_class(data | {FIELD: "false"}, instance=Settings.objects.get(pk=settings_obj.pk))
        assert unchecked.is_valid(), unchecked.errors
        assert unchecked.cleaned_data[FIELD] is False
        assert _switch_inputs(str(unbound[FIELD]))[0] == ("hidden", "false")


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:offline_client_shell", "offline_fallback"])
def test_session_less_documents_ship_the_button_hidden(client, url_name):
    html = client.get(reverse(url_name)).content.decode()

    assert "data-quick-exit-slot hidden" in html
    assert BUTTON in html


STATE = (
    "data-quick-exit-enabled",
    "data-quick-exit-button",
    "data-quick-exit-url",
    "data-privacy-screen",
)


@pytest.fixture
def imprint(settings, tmp_path):
    path = tmp_path / "imprint.md"
    path.write_text("# Impressum", encoding="utf-8")
    settings.DEMO_MODE = False
    settings.LEGAL_IMPRINT_FILE = str(path)


def _assert_says_nothing_about_the_state(html):
    body = _body(html)
    assert body, "the page has no body tag"
    assert not [name for name in STATE if name in body]


@pytest.mark.django_db
class TestPagesWithoutAFacility:
    """They must not replace what the device has taken over from a facility."""

    def test_block_page_for_an_account_without_facility(self, client, facility_less_admin):
        client.force_login(facility_less_admin)

        response = client.get(reverse("core:zeitstrom"))

        assert response.status_code == 403
        _assert_says_nothing_about_the_state(response.content.decode())

    def test_anonymous_legal_page(self, client, imprint):
        response = client.get(reverse("demo_imprint"))

        assert response.status_code == 200
        _assert_says_nothing_about_the_state(response.content.decode())
        assert "data-quick-exit-slot hidden" in response.content.decode()

    def test_system_administration_page(self, client, super_admin_user, settings_obj):
        _disable(settings_obj)

        html = _page(client, super_admin_user, "core:system_dashboard")

        assert BUTTON in html
        # Only the personal switch of the account, nothing of a facility.
        body = _body(html)
        assert body["data-quick-exit-button"] == "1"
        assert not [name for name in STATE if name in body and name != "data-quick-exit-button"]
        assert "data-quick-exit-slot hidden" in html

    def test_facility_page_shows_the_button_without_waiting_for_the_script(self, client, staff_user, settings_obj):
        assert _slot_hidden(_page(client, staff_user)) == [False]


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:offline_client_detail", "core:offline_conflict_review"])
class TestOfflinePagesServedOnline:
    """Signed-in pages on the offline layout hand the current state to the device."""

    def _html(self, client, user, url_name):
        client.force_login(user)
        response = client.get(reverse(url_name, args=[uuid.uuid4()]))
        assert response.status_code == 200
        return response.content.decode()

    def test_switched_off_facility(self, client, staff_user, settings_obj, url_name):
        settings_obj.quick_exit_url = "https://example.org/weather"
        settings_obj.privacy_screen_on_blur = True
        setattr(settings_obj, FIELD, False)
        settings_obj.save()

        body = _body(self._html(client, staff_user, url_name))

        assert body["data-quick-exit-enabled"] == "0"
        assert body["data-quick-exit-button"] == "0"
        assert body["data-quick-exit-url"] == "https://example.org/weather"
        assert body["data-privacy-screen"] == "1"
        assert body["data-quick-exit-scope"] == str(staff_user.facility_id)

    def test_personal_switch(self, client, staff_user, settings_obj, url_name):
        staff_user.show_quick_exit_button = False
        staff_user.save(update_fields=["show_quick_exit_button"])

        body = _body(self._html(client, staff_user, url_name))

        assert body["data-quick-exit-enabled"] == "1"
        assert body["data-quick-exit-button"] == "0"


@pytest.mark.django_db
def test_admin_site_adds_settings_from_a_page_without_the_field(rf, super_admin_user, second_facility):
    request = rf.get("/")
    request.user = super_admin_user
    form_class = SettingsAdmin(Settings, anlaufstelle_admin_site).get_form(request, None, change=False)
    unbound = form_class()
    data = {}
    for name in unbound.fields:
        value = unbound[name].value()
        if value is True:
            data[name] = "on"
        elif value is not False and value is not None:
            data[name] = value
    data["facility"] = str(second_facility.pk)
    data.pop(FIELD)

    old_page = form_class(data)

    assert old_page.is_valid(), old_page.errors
    assert getattr(old_page.save(), FIELD) is True


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:zeitstrom", "password_change"])
def test_pages_carry_the_server_order_of_their_state(client, staff_user, settings_obj, url_name):
    first = int(_body(_page(client, staff_user, url_name))["data-quick-exit-revision"])
    second = int(_body(_page(client, staff_user, url_name))["data-quick-exit-revision"])

    # Reading an unchanged persisted state must not invent a newer revision.
    assert 0 < first == second


@pytest.mark.django_db
class TestBlockPageOfAnArchivedFacility:
    """The response empties the browser storage, so the page carries the switches itself."""

    def _archive(self, client, user, facility):
        facility.is_active = False
        facility.save()
        client.force_login(user)

    def _blocked_body(self, client):
        response = client.get(reverse("core:zeitstrom"))
        assert response.status_code == 403
        assert '"storage"' in response["Clear-Site-Data"]
        return _body(response.content.decode())

    @pytest.mark.parametrize("enabled", [True, False])
    def test_it_renders_the_switches_of_that_facility(self, client, staff_user, settings_obj, facility, enabled):
        Settings.objects.filter(pk=settings_obj.pk).update(**{FIELD: enabled, "privacy_screen_on_blur": True})
        self._archive(client, staff_user, facility)

        body = self._blocked_body(client)

        assert body["data-quick-exit-enabled"] == ("1" if enabled else "0")
        assert body["data-quick-exit-button"] == ("1" if enabled else "0")
        assert body["data-privacy-screen"] == "1"
        assert int(body["data-quick-exit-revision"]) > 0
        assert "data-quick-exit-url" not in body
        assert "data-quick-exit-scope" not in body

    def test_it_names_the_account_but_not_the_facility(self, client, staff_user, settings_obj, facility):
        client.force_login(staff_user)
        account = client.get(reverse("core:offline_quick_exit_state")).json()["account"]
        self._archive(client, staff_user, facility)

        body = self._blocked_body(client)

        assert body["data-quick-exit-account"] == account
        assert str(facility.pk) not in account

    def test_two_archives_of_one_account_are_told_apart(
        self, client, staff_user, settings_obj, facility, second_facility, neighbour_settings
    ):
        self._archive(client, staff_user, facility)
        first = self._blocked_body(client)
        staff_user.facility = second_facility
        staff_user.save(update_fields=["facility"])
        self._archive(client, staff_user, second_facility)
        second = self._blocked_body(client)

        assert first["data-quick-exit-account"] == second["data-quick-exit-account"]
        assert first["data-quick-exit-archive"] and second["data-quick-exit-archive"]
        assert first["data-quick-exit-archive"] != second["data-quick-exit-archive"]
        assert str(facility.pk) != first["data-quick-exit-archive"]

    def test_personal_switch(self, client, staff_user, settings_obj, facility):
        staff_user.show_quick_exit_button = False
        staff_user.save(update_fields=["show_quick_exit_button"])
        self._archive(client, staff_user, facility)

        body = self._blocked_body(client)

        assert body["data-quick-exit-enabled"] == "1"
        assert body["data-quick-exit-button"] == "0"

    def test_the_switches_are_read_under_row_level_security(
        self,
        client,
        staff_user,
        settings_obj,
        facility,
        rls_test_role,  # noqa: F811
    ):
        _disable(settings_obj)
        self._archive(client, staff_user, facility)

        with as_rls_role(rls_test_role):
            body = self._blocked_body(client)
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_setting('app.current_facility_id', true)")
                scope_afterwards = cursor.fetchone()[0]

        assert body["data-quick-exit-enabled"] == "0"
        assert scope_afterwards == "", "the facility scope must be closed again"


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["/invite/aaaa/bbbb-cccc/", "/settings/facility/"])
def test_a_refusal_inside_a_facility_hands_over_that_facility(
    client, staff_user, settings_obj, neighbour_settings, url
):
    _disable(settings_obj)
    client.force_login(staff_user)
    if url == "/settings/facility/":
        url = reverse("core:facility_settings")

    response = client.get(url)

    assert response.status_code == 403
    body = _body(response.content.decode())
    assert body["data-quick-exit-scope"] == str(staff_user.facility_id)
    assert body["data-quick-exit-enabled"] == "0"


@pytest.mark.django_db
@pytest.mark.parametrize("personal", [True, False])
def test_without_a_facility_the_button_is_shipped_with_the_personal_switch(client, super_admin_user, personal):
    # Another account may sign in on the same browser later: the page must be able to show it.
    super_admin_user.show_quick_exit_button = personal
    super_admin_user.save(update_fields=["show_quick_exit_button"])

    html = _page(client, super_admin_user, "core:system_dashboard")

    assert BUTTON in html
    assert _slot_hidden(html) == [True]
    body = _body(html)
    assert body["data-quick-exit-button"] == ("1" if personal else "0")
    assert not [name for name in STATE if name in body and name != "data-quick-exit-button"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("url_name", "args"),
    [
        ("core:offline_client_detail", [uuid.UUID(int=1)]),
        ("core:offline_conflict_review", [uuid.UUID(int=1)]),
        ("core:offline_conflict_list", []),
        ("core:offline_client_shell", []),
    ],
)
def test_the_offline_layout_names_the_sign_out_address(client, staff_user, url_name, args):
    client.force_login(staff_user)

    body = _body(client.get(reverse(url_name, args=args)).content.decode())

    assert body["data-quick-exit-logout-url"] == reverse("logout")


@pytest.mark.django_db
class TestStateForOfflineViews:
    """The offline shells render no switches; online they ask for the current ones."""

    def _get(self, client):
        return client.get(reverse("core:offline_quick_exit_state"))

    def test_signed_in_account_gets_the_current_switches(self, client, staff_user, settings_obj):
        Settings.objects.filter(pk=settings_obj.pk).update(
            **{FIELD: False, "privacy_screen_on_blur": True, "quick_exit_url": "https://example.org/weather"}
        )
        client.force_login(staff_user)

        response = self._get(client)

        assert response.status_code == 200
        assert response["Cache-Control"] == "no-store"
        state = response.json()
        assert state.pop("revision") > 0
        assert state.pop("account")
        assert state == {
            "scope": str(staff_user.facility_id),
            "url": "https://example.org/weather",
            "privacyScreen": True,
            "enabled": False,
            "button": False,
        }

    def test_personal_switch(self, client, staff_user, settings_obj):
        staff_user.show_quick_exit_button = False
        staff_user.save(update_fields=["show_quick_exit_button"])
        client.force_login(staff_user)

        state = self._get(client).json()

        assert (state["enabled"], state["button"]) == (True, False)

    def test_nothing_without_a_session(self, client):
        assert self._get(client).json() == {}

    def test_nothing_without_a_facility(self, client, facility_less_admin):
        client.force_login(facility_less_admin)

        assert self._get(client).json() == {}

    def test_the_shells_name_the_address_for_everybody(self, client):
        body = _body(client.get(reverse("core:offline_conflict_list")).content.decode())

        assert body["data-quick-exit-state-url"] == reverse("core:offline_quick_exit_state")


@pytest.mark.django_db
def test_online_fallback_names_the_state_endpoint(client, staff_user, settings_obj):
    _disable(settings_obj)
    client.force_login(staff_user)
    response = client.get("/offline/")
    assert response.status_code == 200
    assert _body(response.content.decode())["data-quick-exit-state-url"] == reverse("core:offline_quick_exit_state")


class _ButtonTitle(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title: str | None = None

    def handle_starttag(self, tag, attrs):
        if dict(attrs).get("id") == "quick-exit-button":
            self.title = dict(attrs).get("title")


@pytest.mark.django_db
def test_offline_notice_page_does_not_promise_a_sign_out(client):
    """The notice page has no sign-out address, so its tooltip must not claim one."""
    parser = _ButtonTitle()
    parser.feed(client.get("/offline/").content.decode())

    assert parser.title is not None
    assert "neutrale Seite" in parser.title
    assert "Sitzung" not in parser.title


@pytest.mark.django_db
@pytest.mark.parametrize("gate", ["password", "mfa"])
def test_facilityless_state_endpoint_keeps_authentication_redirects(client, facility_less_admin, gate):
    from django_otp.plugins.otp_totp.models import TOTPDevice

    if gate == "password":
        facility_less_admin.must_change_password = True
        facility_less_admin.save(update_fields=["must_change_password"])
    else:
        TOTPDevice.objects.create(user=facility_less_admin, name="active", confirmed=True)
    client.force_login(facility_less_admin)
    response = client.get(reverse("core:offline_quick_exit_state"))
    assert response.status_code == 302
    assert response.url.startswith(reverse("password_change" if gate == "password" else "mfa_verify"))


@pytest.mark.django_db
class TestStateNamesItsAccount:
    """A stored state belongs to a facility and an account: the account decides the button."""

    def test_two_accounts_of_one_facility_are_told_apart(self, client, staff_user, assistant_user, settings_obj):
        url = reverse("core:offline_quick_exit_state")
        client.force_login(staff_user)
        first, again = client.get(url).json(), client.get(url).json()
        client.force_login(assistant_user)
        other = client.get(url).json()

        assert (first["scope"], first["revision"]) == (other["scope"], other["revision"])
        assert first["account"] == again["account"]
        assert first["account"] != other["account"]
        assert first["account"] not in {str(staff_user.pk), staff_user.username}

    def test_a_page_renders_the_account_of_its_state(self, client, staff_user, settings_obj):
        client.force_login(staff_user)
        account = client.get(reverse("core:offline_quick_exit_state")).json()["account"]

        body = _body(_page(client, staff_user))

        assert body["data-quick-exit-account"] == account
