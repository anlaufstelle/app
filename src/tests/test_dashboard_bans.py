"""The operational start page has one role-scoped ban list and a visible status."""

import pytest
from django.urls import reverse

from core.models import PersonalDashboardLayout
from core.services.system import get_active_bans
from core.services.system.ban_details import ban_list_fingerprint
from core.services.system.ban_revision import bump_ban_revision
from tests import test_bans

active_ban_event = test_bans.active_ban_event
doc_type_hausverbot = test_bans.doc_type_hausverbot


@pytest.mark.django_db
def test_dashboard_ban_controls_and_live_refresh(client, staff_user, facility, active_ban_event):
    client.force_login(staff_user)
    url = reverse("core:dashboard")
    editor = client.get(reverse("core:dashboard_layout"))
    assert editor.context["rows"][0]["key"] == "bans"
    assert editor.context["rows"][0]["visible"]

    response = client.get(url)
    html = response.content.decode()
    assert html.index('data-dashboard-widget="bans"') < html.index('data-dashboard-widget="metrics"')
    assert html.index('id="dashboard-ban-kpi"') < html.index('data-testid="zeitstrom-contacts-list"')
    assert html.count('data-testid="zeitstrom-ban-row"') == 1
    assert response.context["dashboard_bans_open"]

    fingerprint = ban_list_fingerprint(staff_user, facility, get_active_bans(facility, user=staff_user))
    # Without HTMX the form returns to the home address (Refs #2991).
    assert client.post(url, {"ban_details": f"hide:{fingerprint}"}).url == reverse("core:home")
    assert not client.get(url).context["dashboard_bans_open"]
    assert staff_user.__class__.objects.get(pk=staff_user.pk).ban_details_fingerprint == ""

    request = {"HTTP_HX_REQUEST": "true", "HTTP_X_DASHBOARD_BANS_REVISION": response.context["dashboard_bans_revision"]}
    assert client.get(url, {"partial": "bans"}, **request).status_code == 204
    active_ban_event.data_json = {**active_ban_event.data_json, "grund": "Anderer sichtbarer Grund"}
    active_ban_event.save(update_fields=["data_json"])
    bump_ban_revision(facility, [1])
    changed = client.get(url, {"partial": "bans"}, **request)
    assert changed.context["dashboard_bans_open"]
    assert b"Anderer sichtbarer Grund" in changed.content
    assert client.post(url, {"ban_details": f"hide:{fingerprint}"}).status_code == 302
    assert client.get(url).context["dashboard_bans_open"]


@pytest.mark.django_db
@pytest.mark.parametrize("widgets", [[], ["metrics"], ["bans"]])
def test_dashboard_bans_follow_layout(client, assistant_user, facility, active_ban_event, widgets):
    client.force_login(assistant_user)
    PersonalDashboardLayout.objects.create(owner=assistant_user, facility=facility, widgets=widgets)
    url = reverse("core:dashboard")
    response = client.get(url)
    html = response.content.decode()
    assert ('data-dashboard-widget="bans"' in html) == ("bans" in widgets)
    assert ('id="dashboard-ban-kpi"' in html) == ("metrics" in widgets)
    assert response.context["dashboard_bans_open"] == ("bans" in widgets)
    assert html.count('id="dashboard-bans-panel"') == 1
    assert b"Bedrohung" not in response.content
    assert client.get(reverse("core:dashboard_layout")).context["rows"][0]["key"] == "bans"

    opened = client.post(url, {"ban_details": "show"}, HTTP_HX_REQUEST="true")
    assert opened.context["dashboard_bans_open"]
    assert opened.content.count(b'data-testid="zeitstrom-ban-row"') == 1
    assert b"Bedrohung" not in opened.content


@pytest.mark.django_db
def test_dashboard_ban_refresh_and_post_recheck_scope(client, staff_user, lead_user, facility_less_admin, facility):
    url = reverse("core:dashboard")
    client.force_login(lead_user)
    assert client.post(url, {"ban_details": "show"}).status_code == 403
    client.force_login(facility_less_admin)
    assert client.post(url, {"ban_details": "show"}).status_code == 403

    client.force_login(staff_user)
    revision = client.get(url).context["dashboard_layout_revision"]
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["metrics"])
    response = client.get(
        url, {"partial": "bans"}, headers={"HX-Request": "true", "X-Dashboard-Layout-Revision": revision}
    )
    assert response.status_code == 200
    assert response.headers["HX-Refresh"] == "true"
