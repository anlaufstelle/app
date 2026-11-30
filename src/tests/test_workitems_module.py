import pytest
from django.urls import reverse

from core.context_processors import workitem_counts
from core.forms.config import DocumentTypeForm
from core.models import DocumentType
from core.services.client.export import export_client_data
from core.services.system.offline import build_client_offline_bundle, build_facility_offline_bundle
from core.services.zeitstrom_watch import build_zeitstrom_page_scope

pytestmark = pytest.mark.django_db


@pytest.fixture
def workitems_disabled(settings_obj):
    type(settings_obj).objects.filter(pk=settings_obj.pk).update(feature_workitems=False)
    settings_obj.refresh_from_db()
    return settings_obj


def test_disabled_workitems_routes_return_404_without_changing_saved_items(
    client, staff_user, workitems_disabled, sample_workitem
):
    client.force_login(staff_user)
    for name in (
        "workitem_inbox",
        "workitem_create",
        "workitem_fields_partial",
        "offline_workitem_shell",
        "offline_workitem_list_shell",
        "zeitstrom_focus_box_partial",
    ):
        assert client.get(reverse(f"core:{name}")).status_code == 404, name
    for name in ("workitem_detail", "workitem_update"):
        assert client.get(reverse(f"core:{name}", kwargs={"pk": sample_workitem.pk})).status_code == 404, name
    for name in ("workitem_create", "workitem_bulk_status", "workitem_bulk_priority", "workitem_bulk_assign"):
        assert client.post(reverse(f"core:{name}"), {}).status_code == 404, name
    assert client.post(reverse("core:workitem_status_update", kwargs={"pk": sample_workitem.pk}), {}).status_code == 404
    sample_workitem.refresh_from_db()
    assert not sample_workitem.is_deleted
    export = export_client_data(sample_workitem.client, sample_workitem.facility, staff_user)
    assert any(item["title"] == sample_workitem.title for item in export["work_items"])

    scope = build_zeitstrom_page_scope(staff_user, workitems_disabled.facility)
    workitems_disabled.feature_workitems = True
    workitems_disabled.save(update_fields=["feature_workitems"])
    assert client.get(reverse("core:workitem_detail", kwargs={"pk": sample_workitem.pk})).status_code == 200
    watch = client.get(reverse("core:zeitstrom_watch"), headers={"X-Zeitstrom-Page-Scope": scope})
    assert watch.status_code == 409


@pytest.mark.parametrize("name", ["offline_workitem_shell", "offline_workitem_list_shell"])
@pytest.mark.parametrize("query", ["", "?shell_language=de", "?shell_language=en"])
def test_disabled_workitems_keep_task_shells_precachable_without_cookies(client, workitems_disabled, name, query):
    # Refs #2789: the service worker precaches these shells without cookies;
    # a 404 here would make cache.addAll drop the whole install.
    response = client.get(reverse(f"core:{name}") + query)
    assert response.status_code == 200
    assert "Set-Cookie" not in response.headers


def test_disabled_workitems_navigation_cockpit_and_profile(client, staff_user, workitems_disabled, sample_workitem):
    client.force_login(staff_user)
    feed = client.get(reverse("core:zeitstrom", query={"type": "workitems"}))
    assert feed.status_code == 200
    assert feed.context["selected_type"] != "workitems"
    for marker in ("mobile-nav-workitems", "create-workitem", "zeitstrom-kpi-mine", "zeitstrom-focus-box"):
        assert marker not in feed.content.decode()
    assert sample_workitem.title not in feed.content.decode()
    assert sample_workitem.title not in client.get(reverse("core:dashboard")).content.decode()
    assert "Offene Aufgaben" not in client.get(reverse("core:account_profile")).content.decode()
    handover = client.get(reverse("core:handover"))
    assert "Neue Aufgaben" not in handover.content.decode()
    assert sample_workitem.title not in handover.content.decode()


def test_disabled_workitems_badge_watch_and_offline_bundles(
    client, rf, staff_user, facility, sample_workitem, client_identified, workitems_disabled, django_assert_num_queries
):
    request = rf.get("/")
    request.user = staff_user
    request.current_facility = facility
    _ = staff_user.facility_features
    with django_assert_num_queries(0):
        counts = workitem_counts(request)
    assert counts["open_workitems_count"] == counts["overdue_workitems_count"] == 0
    client.force_login(staff_user)
    scope = build_zeitstrom_page_scope(staff_user, facility)
    response = client.get(reverse("core:zeitstrom_watch"), headers={"X-Zeitstrom-Page-Scope": scope})
    assert response.status_code == 200
    assert "focus_box" not in response.json()["components"]
    assert build_client_offline_bundle(staff_user, facility, client_identified)["workitems"] == []
    bundle = build_facility_offline_bundle(staff_user, facility)
    assert "workitems" not in bundle["features"]
    assert bundle["assignable_users"] == []
    assert DocumentType.EntityType.WORKITEM not in dict(
        DocumentTypeForm(facility=facility).fields["entity_type"].choices
    )


def test_create_workitem_refuses_a_switched_off_task_module(facility, staff_user, settings_obj):
    """Refs #2792: the service closes the module itself, not only the views."""
    from django.core.exceptions import ValidationError

    from core.models import WorkItem
    from core.services.case.workitems import create_workitem

    settings_obj.feature_workitems = False
    settings_obj.save(update_fields=["feature_workitems"])
    with pytest.raises(ValidationError):
        create_workitem(facility, staff_user, title="Hidden task")
    assert not WorkItem.objects.filter(title="Hidden task").exists()

    settings_obj.feature_workitems = True
    settings_obj.save(update_fields=["feature_workitems"])
    assert create_workitem(facility, staff_user, title="Visible task").title == "Visible task"
