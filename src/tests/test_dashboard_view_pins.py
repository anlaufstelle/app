"""Dashboard pins preserve the existing saved-view access and revision rules."""

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.services.saved_list_filters import make_definition, make_view_definition, mutate_saved_filter

pytestmark = pytest.mark.django_db


def save_filter(facility, user, kind="events", params=None):
    definition = make_definition(kind, params or {}, facility, user)
    return mutate_saved_filter(facility, user, kind, "create", definition=definition, name="Meine Auswahl")


def test_pin_and_unpin_through_saved_filter_detail(client, facility, staff_user, lead_user):
    saved = save_filter(facility, staff_user, params={"mine": "1"})
    kwargs = {"list_kind": saved.list_kind, "pk": saved.pk}
    detail = reverse("core:saved_filter_detail", kwargs=kwargs)
    client.force_login(staff_user)

    assert client.post(detail, {"operation": "pin_dashboard", "revision": 1}).url == detail
    from core.services.saved_list_filters import dashboard_pinned_views

    [pin] = dashboard_pinned_views(facility, staff_user)
    assert pin["name"] == "Meine Auswahl"
    assert pin["url"] == reverse("core:saved_filter_load", kwargs=kwargs)
    assert "mine=1" in client.get(pin["url"]).url
    saved.refresh_from_db()
    assert saved.is_dashboard_pinned
    assert saved.revision == 2
    assert not saved.is_default

    assert client.post(detail, {"operation": "unpin_dashboard", "revision": 1}).status_code == 409
    assert dashboard_pinned_views(facility, staff_user)
    assert client.post(detail, {"operation": "unpin_dashboard", "revision": 2}).url == detail
    assert not dashboard_pinned_views(facility, staff_user)
    client.force_login(lead_user)
    assert client.post(detail, {"operation": "pin_dashboard", "revision": 3}).status_code == 404


def test_named_view_pin_keeps_defaults_and_owner_and_facility_scope(facility, staff_user, lead_user, other_facility):
    from core.services.saved_list_filters import dashboard_pinned_views

    definition = make_view_definition("clients", {}, facility, staff_user, ["own:base:pseudonym"])
    saved = mutate_saved_filter(facility, staff_user, "clients", "create", name="Personen", definition=definition)
    saved = mutate_saved_filter(facility, staff_user, "clients", "set_default", pk=saved.pk, revision=saved.revision)
    pinned = mutate_saved_filter(facility, staff_user, "clients", "pin_dashboard", pk=saved.pk, revision=saved.revision)
    assert pinned.is_default and pinned.is_view
    assert pinned.definition_encrypted == saved.definition_encrypted
    assert len(dashboard_pinned_views(facility, staff_user)) == 1
    assert not dashboard_pinned_views(facility, lead_user)
    assert not dashboard_pinned_views(other_facility, staff_user)


def test_pins_revalidate_role_and_definition_and_allow_unpin_on_stale_filter(
    facility, staff_user, admin_user, doc_type_contact
):
    from core.services.saved_list_filters import dashboard_pinned_views

    saved = save_filter(facility, staff_user, params={"doc_type": str(doc_type_contact.pk)})
    pinned = mutate_saved_filter(facility, staff_user, "events", "pin_dashboard", pk=saved.pk, revision=1)
    case = save_filter(facility, staff_user, kind="cases")
    mutate_saved_filter(facility, staff_user, "cases", "pin_dashboard", pk=case.pk, revision=1)
    staff_user.role = staff_user.Role.ASSISTANT
    assert [pin["kind"] for pin in dashboard_pinned_views(facility, staff_user)] == ["events"]
    with pytest.raises(PermissionDenied):
        mutate_saved_filter(facility, staff_user, "cases", "unpin_dashboard", pk=case.pk, revision=2)

    doc_type_contact.is_active = False
    doc_type_contact.save(update_fields=["is_active"])
    # The definition is revalidated when the pin is opened, not while the start
    # page renders (one query for all pins): a stale pin stays listed and leads
    # to its detail page, where it can be unpinned.
    [stale] = dashboard_pinned_views(facility, staff_user)
    assert stale["kind"] == "events"
    with pytest.raises(ValidationError):
        mutate_saved_filter(facility, staff_user, "events", "pin_dashboard", pk=saved.pk, revision=pinned.revision)
    assert not mutate_saved_filter(
        facility, staff_user, "events", "unpin_dashboard", pk=saved.pk, revision=pinned.revision
    ).is_dashboard_pinned

    field_template_filter = save_filter(facility, admin_user, kind="field_templates")
    with pytest.raises(ValidationError):
        mutate_saved_filter(
            facility, admin_user, "field_templates", "pin_dashboard", pk=field_template_filter.pk, revision=1
        )


def _pin_events(facility, user, count, params=None):
    for index in range(count):
        saved = mutate_saved_filter(
            facility,
            user,
            "events",
            "create",
            definition=make_definition("events", params or {}, facility, user),
            name=f"View {index:02d}",
        )
        mutate_saved_filter(facility, user, "events", "pin_dashboard", pk=saved.pk, revision=saved.revision)


def test_dashboard_lists_at_most_the_pin_limit(facility, staff_user):
    from core.services.saved_list_filters import DASHBOARD_PINNED_VIEWS_LIMIT, dashboard_pinned_views

    _pin_events(facility, staff_user, DASHBOARD_PINNED_VIEWS_LIMIT + 2)

    names = [pin["name"] for pin in dashboard_pinned_views(facility, staff_user)]
    assert names == [f"View {index:02d}" for index in range(DASHBOARD_PINNED_VIEWS_LIMIT)]


def test_stale_pin_opens_its_detail_page(client, facility, staff_user, doc_type_contact):
    from core.services.saved_list_filters import dashboard_pinned_views

    saved = save_filter(facility, staff_user, params={"doc_type": str(doc_type_contact.pk)})
    mutate_saved_filter(facility, staff_user, "events", "pin_dashboard", pk=saved.pk, revision=1)
    doc_type_contact.is_active = False
    doc_type_contact.save(update_fields=["is_active"])
    client.force_login(staff_user)

    [pin] = dashboard_pinned_views(facility, staff_user)
    response = client.get(pin["url"])

    assert response.status_code == 302
    assert response.url == reverse("core:saved_filter_detail", kwargs={"list_kind": "events", "pk": saved.pk})


def test_start_page_query_count_does_not_grow_with_pins(client, facility, staff_user, doc_type_contact):
    from core.services.saved_list_filters import DASHBOARD_PINNED_VIEWS_LIMIT

    params = {"doc_type": str(doc_type_contact.pk)}
    client.force_login(staff_user)
    url = reverse("core:dashboard")
    _pin_events(facility, staff_user, 1, params)
    client.get(url)
    with CaptureQueriesContext(connection) as one_pin:
        response = client.get(url)
    assert response.content.count(b'data-testid="dashboard-pinned-view"') == 1

    _pin_events(facility, staff_user, DASHBOARD_PINNED_VIEWS_LIMIT + 4, params)
    with CaptureQueriesContext(connection) as many_pins:
        response = client.get(url)
    assert response.content.count(b'data-testid="dashboard-pinned-view"') == DASHBOARD_PINNED_VIEWS_LIMIT

    assert len(many_pins) == len(one_pin)
