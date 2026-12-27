"""Personal dashboard preferences are scoped and validated on every request."""

import re

import pytest
from django.db import DatabaseError, transaction
from django.urls import reverse

from core.models import PersonalDashboardLayout
from core.services.dashboard.layout import ROLE_DEFAULTS, dashboard_widgets, widget_catalogue
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db

# The start page opens with the figures, the tally and the feed (Refs #3684).
OPERATIONAL_DEFAULTS = {
    "staff_user": (
        "metrics",
        "tally",
        "feed",
        "my_tasks",
        "critical_events",
        "my_reminders",
        "quick_templates",
        "pinned_views",
        "recently_edited",
        "handover",
        "tasks",
    ),
    "assistant_user": (
        "metrics",
        "tally",
        "feed",
        "quick_templates",
        "critical_events",
        "my_reminders",
        "pinned_views",
        "recently_edited",
        "handover",
        "tasks",
    ),
    "admin_user": (
        "metrics",
        "tally",
        "feed",
        "critical_events",
        "my_reminders",
        "quick_templates",
        "pinned_views",
        "recently_edited",
        "handover",
        "tasks",
        "administration",
    ),
}


def editor_data(response, *, visible, operation="save"):
    return {
        "order": [row["key"] for row in response.context["rows"]],
        "visible": visible,
        "revision": response.context["layout_revision"],
        "operation": operation,
    }


def _rendered_widgets(client):
    return re.findall(r'data-dashboard-widget="(\w+)"', client.get(reverse("core:home")).content.decode())


@pytest.mark.parametrize("who", OPERATIONAL_DEFAULTS)
def test_operational_default_starts_with_figures_tally_and_feed(client, request, facility, who):
    user = request.getfixturevalue(who)
    client.force_login(user)

    assert dashboard_widgets(user, facility) == OPERATIONAL_DEFAULTS[who]
    assert _rendered_widgets(client) == list(OPERATIONAL_DEFAULTS[who])
    rows = {row["key"]: row["visible"] for row in client.get(reverse("core:dashboard_layout")).context["rows"]}
    assert rows["bans"] is False
    assert [key for key, visible in rows.items() if visible] == list(OPERATIONAL_DEFAULTS[who])


def test_lead_and_system_defaults_have_no_operational_widgets(lead_user, super_admin_user, facility):
    assert dashboard_widgets(lead_user, facility) == ("deletion_requests", "retention", "statistics", "storage")
    assert dashboard_widgets(super_admin_user, None) == (
        "system_health",
        "system_jobs",
        "system_organization",
        "critical_events",
        "system_audit",
        "system_counts",
        "system_roles",
        "system_facilities",
    )
    assert "bans" not in widget_catalogue(lead_user)
    assert "bans" not in widget_catalogue(super_admin_user)


@pytest.mark.parametrize("who", OPERATIONAL_DEFAULTS)
def test_saved_layout_with_bans_stays_until_the_role_default_is_restored(client, request, facility, who):
    user = request.getfixturevalue(who)
    stored = ["bans", "handover", "feed", "metrics", "tally"]
    preference = PersonalDashboardLayout.objects.create(owner=user, facility=facility, widgets=stored)
    client.force_login(user)

    assert _rendered_widgets(client) == stored
    preference.refresh_from_db()
    assert preference.widgets == stored

    url = reverse("core:dashboard_layout")
    assert client.post(url, editor_data(client.get(url), visible=stored, operation="reset")).status_code == 302
    assert _rendered_widgets(client) == list(OPERATIONAL_DEFAULTS[who])


@pytest.mark.parametrize("who", OPERATIONAL_DEFAULTS)
def test_default_order_without_people_and_without_tally_types(client, request, facility, settings_obj, who):
    """No tally type exists here, so the tally block states that instead of staying blank."""
    user = request.getfixturevalue(who)
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    client.force_login(user)

    response = client.get(reverse("core:home"))

    html = response.content.decode()
    assert not response.context["tally_summary"]["rows"]
    assert "Für dieses Zeitfenster sind keine Strichlistenaktionen verfügbar." in html
    assert _rendered_widgets(client) == list(OPERATIONAL_DEFAULTS[who])
    assert "dashboard-ban-kpi-toggle" not in html


def test_personal_layout_order_visibility_and_reset(client, staff_user, assistant_user, facility):
    client.force_login(staff_user)
    url = reverse("core:dashboard_layout")
    opened = client.get(url)
    defaults = dashboard_widgets(staff_user, facility)
    assert defaults[:4] == ("metrics", "tally", "feed", "my_tasks")

    moved = client.post(url, editor_data(opened, visible=["metrics", "tally"], operation="down:metrics"))
    assert moved.status_code == 200
    assert dashboard_widgets(staff_user, facility) == defaults
    response = client.post(url, editor_data(moved, visible=["metrics", "tally"]))
    assert response.url == reverse("core:home")
    assert dashboard_widgets(staff_user, facility) == ("tally", "metrics")
    assert dashboard_widgets(assistant_user, facility)[:4] == ("metrics", "tally", "feed", "quick_templates")
    page = client.get(url)
    assert [row["key"] for row in page.context["rows"] if row["visible"]] == ["tally", "metrics"]

    assert client.post(url, editor_data(opened, visible=["feed"])).status_code == 409
    assert dashboard_widgets(staff_user, facility) == ("tally", "metrics")
    assert client.post(url, editor_data(page, visible=[], operation="reset")).status_code == 302
    assert dashboard_widgets(staff_user, facility) == defaults


def test_layout_scope_and_widget_allowlist(client, admin_user, facility, other_facility):
    client.force_login(admin_user)
    url = reverse("core:dashboard_layout")
    opened = client.get(url)
    assert client.post(url, editor_data(opened, visible=["administration", "system_audit"])).status_code == 400
    assert client.post(url, editor_data(opened, visible=["administration", "feed"])).status_code == 302
    assert dashboard_widgets(admin_user, facility) == ("feed", "administration")

    admin_user.role = admin_user.Role.ASSISTANT
    admin_user.save(update_fields=["role"])
    assert dashboard_widgets(admin_user, facility) == ("feed",)

    client.force_login(admin_user)
    old_editor = client.get(url)
    admin_user.facility = other_facility
    admin_user.save(update_fields=["facility"])
    client.force_login(admin_user)
    assert client.post(url, editor_data(old_editor, visible=[])).status_code == 409
    assert dashboard_widgets(admin_user, other_facility)[:4] == ("metrics", "tally", "feed", "quick_templates")
    assert PersonalDashboardLayout.objects.for_facility(facility).get(owner=admin_user).widgets == [
        "feed",
        "administration",
    ]
    assert not PersonalDashboardLayout.objects.for_facility(other_facility).filter(owner=admin_user).exists()


def test_role_change_without_remaining_widgets_falls_back_to_the_role_default(lead_user, facility):
    PersonalDashboardLayout.objects.create(owner=lead_user, facility=facility, widgets=["deletion_requests"])
    assert dashboard_widgets(lead_user, facility) == ("deletion_requests",)

    lead_user.role = lead_user.Role.STAFF
    lead_user.save(update_fields=["role"])

    assert dashboard_widgets(lead_user, facility) == ROLE_DEFAULTS[lead_user.Role.STAFF]


def test_deliberately_empty_layout_stays_empty(staff_user, facility):
    PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=[])

    assert dashboard_widgets(staff_user, facility) == ()


def test_system_admin_can_save_an_empty_global_layout(client, super_admin_user):
    client.force_login(super_admin_user)
    url = reverse("core:dashboard_layout")
    opened = client.get(url)
    assert len(dashboard_widgets(super_admin_user, None)) == 8
    assert client.post(url, editor_data(opened, visible=[])).url == reverse("core:system_dashboard")
    assert dashboard_widgets(super_admin_user, None) == ()
    preference = PersonalDashboardLayout.objects.get(owner=super_admin_user)
    assert preference.facility_id is None


def test_demo_does_not_change_shared_account_layout(client, staff_user, settings):
    settings.DEMO_MODE = True
    client.force_login(staff_user)
    url = reverse("core:dashboard_layout")
    opened = client.get(url)
    assert opened.status_code == 200
    assert client.post(url, editor_data(opened, visible=["feed"])).status_code == 302
    assert not PersonalDashboardLayout.objects.filter(owner=staff_user).exists()


def test_editor_needs_login_and_non_system_accounts_need_a_facility(client, facility_less_admin):
    url = reverse("core:dashboard_layout")
    assert client.get(url).url.startswith(reverse("login"))
    client.force_login(facility_less_admin)
    assert client.get(url).status_code == 403
    assert client.post(url).status_code == 403


@pytest.mark.django_db(transaction=True)
def test_dashboard_layout_database_scope(request, staff_user, admin_user, super_admin_user, facility, other_facility):
    own = PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=["feed"])
    foreign = PersonalDashboardLayout.objects.create(owner=admin_user, facility=other_facility, widgets=["feed"])
    PersonalDashboardLayout.objects.create(owner=super_admin_user, widgets=["system_audit"])
    role = request.getfixturevalue("rls_test_role")

    with as_rls_role(role, facility.pk):
        assert list(PersonalDashboardLayout.objects.values_list("pk", flat=True)) == [own.pk]
        assert PersonalDashboardLayout.objects.filter(pk=foreign.pk).update(widgets=["tally"]) == 0
        with pytest.raises(DatabaseError), transaction.atomic():
            PersonalDashboardLayout.objects.filter(pk=own.pk).update(facility=other_facility)
    with as_rls_role(role, other_facility.pk):
        assert list(PersonalDashboardLayout.objects.values_list("pk", flat=True)) == [foreign.pk]
        assert PersonalDashboardLayout.objects.filter(pk=own.pk).update(widgets=["tally"]) == 0


def test_existing_template_widgets_survive_saving_their_displayed_order(client, admin_user, facility):
    stored = ["quick_templates_articles", "metrics", "quick_templates_clients"]
    preference = PersonalDashboardLayout.objects.create(owner=admin_user, facility=facility, widgets=stored)
    client.force_login(admin_user)
    editor_url = reverse("core:dashboard_layout")
    editor = client.get(editor_url)
    visible = [row["key"] for row in editor.context["rows"] if row["visible"]]

    assert visible == stored
    assert client.post(editor_url, editor_data(editor, visible=visible)).status_code == 302
    preference.refresh_from_db()
    assert preference.widgets == stored

    body = client.get(reverse("core:home")).content
    assert body.index(b'data-testid="dashboard-quick-templates-articles"') < body.index(
        b'data-testid="dashboard-quick-templates-clients"'
    )


def test_saving_while_people_are_off_preserves_their_template_widget_positions(
    client, admin_user, facility, settings_obj
):
    stored = ["quick_templates_episodes", "metrics", "quick_templates_clients", "quick_templates_cases"]
    preference = PersonalDashboardLayout.objects.create(owner=admin_user, facility=facility, widgets=stored)
    client.force_login(admin_user)
    editor_url = reverse("core:dashboard_layout")

    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    editor = client.get(editor_url)
    keys = [row["key"] for row in editor.context["rows"]]
    assert set(stored).intersection(keys) == {"metrics"}
    assert client.post(editor_url, editor_data(editor, visible=["metrics"])).status_code == 302
    preference.refresh_from_db()
    assert preference.widgets == stored

    settings_obj.feature_clients = True
    settings_obj.save(update_fields=["feature_clients"])
    editor = client.get(editor_url)
    assert [row["key"] for row in editor.context["rows"] if row["visible"]] == stored


@pytest.mark.parametrize("role", ["staff_user", "assistant_user", "admin_user"])
def test_ban_widget_follows_the_person_module(request, role, facility, settings_obj):
    """Refs #2796: without the person module the ban widget would stay an empty box."""
    user = request.getfixturevalue(role)
    PersonalDashboardLayout.objects.create(owner=user, facility=facility, widgets=["bans", "metrics", "tally"])
    assert "bans" in widget_catalogue(user)
    assert "bans" in dashboard_widgets(user, facility)
    settings_obj.feature_clients = False
    settings_obj.save(update_fields=["feature_clients"])
    user = type(user).objects.get(pk=user.pk)
    assert "bans" not in widget_catalogue(user)
    assert "bans" not in dashboard_widgets(user, facility)
    assert dashboard_widgets(user, facility) == ("metrics", "tally")


@pytest.mark.parametrize(
    "field,widget,kept",
    [
        ("feature_workitems", "quick_templates_tasks", "quick_templates_cases"),
        ("feature_cases", "quick_templates_cases", "quick_templates_clients"),
        ("feature_episodes", "quick_templates_episodes", "quick_templates_cases"),
    ],
)
def test_template_widgets_follow_their_module(admin_user, facility, settings_obj, field, widget, kept):
    """Refs #2789: a template widget of a switched-off module is not rendered as an empty box."""
    stored = [widget, kept, "metrics"]
    PersonalDashboardLayout.objects.create(owner=admin_user, facility=facility, widgets=stored)
    assert dashboard_widgets(admin_user, facility) == tuple(stored)
    setattr(settings_obj, field, False)
    settings_obj.save(update_fields=[field])
    user = type(admin_user).objects.get(pk=admin_user.pk)
    assert dashboard_widgets(user, facility) == (kept, "metrics")


def _switch_module(settings_obj, field, enabled):
    setattr(settings_obj, field, enabled)
    settings_obj.save(update_fields=[field])


def test_first_save_while_tasks_are_off_keeps_their_default_widgets(client, staff_user, facility, settings_obj):
    _switch_module(settings_obj, "feature_workitems", False)
    client.force_login(staff_user)
    editor_url = reverse("core:dashboard_layout")
    editor = client.get(editor_url)
    visible = [row["key"] for row in editor.context["rows"] if row["visible"]]
    assert visible[:2] == ["metrics", "tally"]
    assert not {"my_tasks", "my_reminders", "tasks"}.intersection(visible)

    data = editor_data(editor, visible=visible)
    first = data["order"].index("metrics")
    data["order"][first : first + 2] = ["tally", "metrics"]
    assert client.post(editor_url, data).status_code == 302

    _switch_module(settings_obj, "feature_workitems", True)
    defaults = list(ROLE_DEFAULTS[staff_user.Role.STAFF])
    defaults[:2] = ["tally", "metrics"]
    assert dashboard_widgets(type(staff_user).objects.get(pk=staff_user.pk), facility) == tuple(defaults)


@pytest.mark.parametrize("stored", [None, ["metrics", "my_tasks", "tally"]])
def test_empty_selection_saved_while_tasks_are_off_stays_empty(client, staff_user, facility, settings_obj, stored):
    if stored is not None:
        PersonalDashboardLayout.objects.create(owner=staff_user, facility=facility, widgets=stored)
    _switch_module(settings_obj, "feature_workitems", False)
    client.force_login(staff_user)
    editor_url = reverse("core:dashboard_layout")
    editor = client.get(editor_url)

    assert client.post(editor_url, editor_data(editor, visible=[])).status_code == 302

    assert dashboard_widgets(type(staff_user).objects.get(pk=staff_user.pk), facility) == ()


@pytest.mark.parametrize(
    ("previous_role", "stored"),
    [
        ("lead_user", ["deletion_requests", "my_reminders"]),
        ("admin_user", ["quick_templates_articles", "my_tasks"]),
    ],
)
def test_role_change_falls_back_even_when_a_hidden_module_widget_fits_the_new_role(
    request, facility, settings_obj, previous_role, stored
):
    user = request.getfixturevalue(previous_role)
    PersonalDashboardLayout.objects.create(owner=user, facility=facility, widgets=stored)
    _switch_module(settings_obj, "feature_workitems", False)
    user.role = user.Role.STAFF
    user.save(update_fields=["role"])

    widgets = dashboard_widgets(type(user).objects.get(pk=user.pk), facility)

    tasks = {"my_tasks", "my_reminders", "tasks"}
    assert widgets == tuple(key for key in ROLE_DEFAULTS[user.Role.STAFF] if key not in tasks)
