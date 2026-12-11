"""Quick exit in the management interface and deployments below a URL prefix."""

import pytest
from django.test import override_settings
from django.urls import get_script_prefix, reverse, set_script_prefix

from tests.test_admin_site_permissions import _enter_sudo
from tests.test_quick_exit_facility_switch import _body


@pytest.mark.django_db
@override_settings(SUDO_MODE_ENABLED=True)
def test_admin_index_offers_the_enabled_quick_exit(client, admin_user, settings_obj):
    assert settings_obj.shoulder_surfing_protection_enabled
    assert admin_user.show_quick_exit_button
    client.force_login(admin_user)
    _enter_sudo(client)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-testid="quick-exit-button"' in html
    assert 'id="privacy-screen"' in html
    assert 'name="csrf-token"' in html
    assert 'data-quick-exit-logout-url="/logout/"' in html
    assert 'data-quick-exit-enabled="1"' in html
    assert 'data-quick-exit-button="1"' in html
    assert html.index("js/admin-quick-exit.js") < html.index("js/quick-exit.js")
    assert html.index("js/crypto.min.js") < html.index("js/quick-exit.js")
    assert html.index("js/sync-orchestrator.min.js") < html.index("js/quick-exit.js")
    assert "css/admin-quick-exit.css" in html


@pytest.mark.django_db
@pytest.mark.parametrize("facility_on, personal_on", [(False, True), (True, False)])
def test_admin_index_keeps_the_disabled_button_hidden(client, admin_user, settings_obj, facility_on, personal_on):
    settings_obj.shoulder_surfing_protection_enabled = facility_on
    settings_obj.save()
    admin_user.show_quick_exit_button = personal_on
    admin_user.save(update_fields=["show_quick_exit_button"])
    client.force_login(admin_user)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-testid="quick-exit-button"' in html
    assert "data-quick-exit-slot hidden" in html
    assert f'data-quick-exit-enabled="{int(facility_on)}"' in html
    assert 'data-quick-exit-button="0"' in html


@pytest.mark.django_db
@override_settings(SUDO_MODE_ENABLED=True)
def test_admin_index_without_a_facility_ships_a_hidden_button(client, super_admin_user):
    # Another account may sign in on the same browser later: the page must be able to show it.
    super_admin_user.show_quick_exit_button = False
    super_admin_user.save(update_fields=["show_quick_exit_button"])
    client.force_login(super_admin_user)
    _enter_sudo(client)

    response = client.get(reverse("admin:index"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'data-testid="quick-exit-button"' in html
    assert "data-quick-exit-slot hidden" in html
    assert 'data-quick-exit-button="0"' in html


@pytest.mark.django_db
@pytest.mark.parametrize("forced", [False, True], ids=["script-name", "force-script-name"])
def test_offline_layout_resolves_token_and_logout_urls_below_the_mount(client, forced):
    # WSGIHandler sets this from SCRIPT_NAME/FORCE_SCRIPT_NAME; ClientHandler does not.
    previous_prefix = get_script_prefix()
    try:
        set_script_prefix("/support")
        with override_settings(FORCE_SCRIPT_NAME="/support" if forced else None):
            response = client.get("/offline/clients/", SCRIPT_NAME="" if forced else "/support")
    finally:
        set_script_prefix(previous_prefix)

    assert response.status_code == 200
    body = _body(response.content.decode())
    assert body["data-csrf-url"] == "/support/api/v1/offline/csrf/"
    assert body["data-quick-exit-logout-url"] == "/support/logout/"
    assert body["data-quick-exit-state-url"] == "/support/api/v1/offline/quick-exit/"
