"""The operational start page has one role-scoped ban list and a visible status."""

import re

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
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["bans", "metrics"])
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


def _ban_figure(content):
    """Return the ban figure's list item and its toggle, or ``None`` without a toggle."""
    item = re.search(r'<li id="dashboard-ban-kpi".*?</li>', content.decode(), re.S).group()
    return item, re.search(r'id="dashboard-ban-kpi-toggle".*?</button>', item, re.S)


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["staff_user", "assistant_user", "admin_user"])
def test_role_default_shows_active_bans_through_the_figure(client, request, facility, active_ban_event, who):
    """Refs #3684: without the ban widget the red figure is the notice and opens the details."""
    client.force_login(request.getfixturevalue(who))
    url = reverse("core:dashboard")

    response = client.get(url)

    html = response.content.decode()
    assert 'data-dashboard-widget="bans"' not in html
    item, toggle = _ban_figure(response.content)
    assert " hidden" not in item.split(">", 1)[0]
    assert 'value="show"' in toggle.group() and 'aria-expanded="false"' in toggle.group()
    assert "text-ban-deep" in toggle.group()
    assert "1 Hausverbot aktiv" in " ".join(re.sub(r"<[^>]+>", " ", toggle.group()).split())
    assert html.index('data-dashboard-widget="metrics"') < html.index('id="dashboard-ban-kpi"')
    assert html.index('id="dashboard-bans-panel"') < html.index('data-dashboard-widget="tally"')
    assert 'data-testid="zeitstrom-ban-row"' not in html

    opened = client.post(url, {"ban_details": "show"}, headers={"HX-Request": "true"})
    assert 'aria-expanded="true"' in _ban_figure(opened.content)[1].group()
    assert opened.content.count(b'data-testid="zeitstrom-ban-row"') == 1
    assert active_ban_event.client.pseudonym in opened.content.decode()


@pytest.mark.django_db
def test_role_default_figure_follows_bans_while_the_page_stays_open(client, staff_user, facility, active_ban_event):
    """Refs #3684: a ban that starts or ends behind the open page reaches the figure."""

    def switch(active):
        active_ban_event.data_json = {**active_ban_event.data_json, "aktiv": active}
        active_ban_event.save(update_fields=["data_json"])
        bump_ban_revision(facility, [1])

    client.force_login(staff_user)
    url = reverse("core:dashboard")
    switch(False)
    page = client.get(url)
    item, toggle = _ban_figure(page.content)
    assert toggle is None and " hidden" in item.split(">", 1)[0]

    def poll(revision):
        return client.get(
            url, {"partial": "bans"}, headers={"HX-Request": "true", "X-Dashboard-Bans-Revision": revision}
        )

    switch(True)
    started = poll(page.context["dashboard_bans_revision"])
    item, toggle = _ban_figure(started.content)
    assert 'hx-swap-oob="true"' in item and " hidden" not in item.split(">", 1)[0]
    assert toggle is not None

    # The feed refresh keeps the figure in the page instead of replacing it with an empty one.
    refreshed = client.get(url, {"partial": "feed"}, headers={"HX-Request": "true"})
    assert "hx-preserve" in _ban_figure(refreshed.content)[0].split(">", 1)[0]

    switch(False)
    ended = poll(started.context["dashboard_bans_revision"])
    item, toggle = _ban_figure(ended.content)
    assert toggle is None and " hidden" in item.split(">", 1)[0]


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
