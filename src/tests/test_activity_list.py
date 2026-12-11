from datetime import datetime, time, timedelta

import pytest
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone, translation

from core.models import Activity, Case, DocumentType, Event, TimeFilter
from core.services.dashboard import log_activity

pytestmark = pytest.mark.django_db


def test_activity_list_searches_all_visible_rows_before_paginating(
    client, facility, other_facility, staff_user, client_identified, sample_event
):
    staff_user.first_name = "SichtbarerName"
    staff_user.save(update_fields=["first_name"])
    target_type = ContentType.objects.get_for_model(client_identified)
    now = timezone.now()
    Activity.objects.bulk_create(
        [
            Activity(
                facility=facility,
                actor=staff_user,
                verb=Activity.Verb.QUALIFIED,
                target_type=target_type,
                target_id=client_identified.pk,
                occurred_at=now - timedelta(seconds=offset),
            )
            for offset in range(202)
        ]
    )
    Activity.objects.create(
        facility=other_facility,
        actor=staff_user,
        verb=Activity.Verb.QUALIFIED,
        target_type=target_type,
        target_id=client_identified.pk,
    )
    log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=sample_event,
        action=Activity.Action.EVENT_CREATED,
    )

    client.force_login(staff_user)
    url = reverse("core:activity_list")
    assert url == "/activities/"
    filters = {"q": "SichtbarerName", "verb": "qualified", "object_type": "client"}
    page = client.get(url, filters).context["page"]
    assert page.paginator.count == 202 and len(page.object_list) == 25
    response = client.get(
        url,
        {**filters, "q": client_identified.pseudonym, "page": 9},
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="activity-results",
    )
    assert response.context["page"].paginator.count == 202
    assert len(response.context["page"].object_list) == 2
    assert response.context["page"].object_list[-1].occurred_at == now - timedelta(seconds=201)
    assert b"<!DOCTYPE html>" not in response.content


def test_activity_list_keeps_shift_and_record_access(client, facility, staff_user, assistant_user, client_identified):
    night = TimeFilter.objects.create(facility=facility, label="Nacht", start_time=time(22), end_time=time(8))
    after_midnight = timezone.make_aware(datetime(2026, 2, 4, 2))
    case = Case.objects.create(facility=facility, client=client_identified, title="NurFachkraft")
    doc_type = DocumentType.objects.create(
        facility=facility, name="Vertraulicher Kontakt", slug="vertraulich", sensitivity=DocumentType.Sensitivity.HIGH
    )
    event = Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type,
        created_by=staff_user,
        occurred_at=after_midnight,
    )
    for target, action in (
        (client_identified, Activity.Action.CLIENT_CREATED),
        (case, Activity.Action.CASE_CREATED),
        (event, Activity.Action.EVENT_CREATED),
    ):
        activity = log_activity(
            facility=facility, actor=staff_user, verb=Activity.Verb.CREATED, target=target, action=action
        )
        Activity.objects.filter(pk=activity.pk).update(occurred_at=after_midnight)

    client.force_login(assistant_user)
    url = reverse("core:activity_list")
    params = {"date_from": "2026-02-03", "date_to": "2026-02-03", "time_filter": night.pk}
    response = client.get(url, params)
    assert response.context["page"].paginator.count == 1
    assert b"NurFachkraft" not in response.content
    assert response.content.count(b"data-activity-details") == 1
    assert response.content.count(b"data-activity-detail-row") == 1
    assert b'colspan="6"' in response.content
    assert b"<summary" in response.content
    assert client.get(url, {**params, "time_filter": ""}).context["page"].paginator.count == 0

    client.force_login(staff_user)
    with translation.override("de"):
        response = client.get(url, params)
    assert response.context["page"].paginator.count == 2
    assert reverse("core:case_detail", args=[case.pk]) in response.content.decode()


def test_deleted_contact_stays_searchable_without_a_detail_link(client, staff_user, sample_event):
    sample_event.is_deleted = True
    sample_event.save(update_fields=["is_deleted"])
    staff_user.last_name = "OnlyLastName"
    staff_user.save(update_fields=["last_name"])
    activity = log_activity(
        facility=sample_event.facility,
        actor=staff_user,
        verb=Activity.Verb.DELETED,
        target=sample_event,
        action=Activity.Action.EVENT_DELETED,
    )

    client.force_login(staff_user)
    url = reverse("core:activity_list")
    for term in (sample_event.client.pseudonym, staff_user.username):
        response = client.get(url, {"q": term})
        assert [record.pk for record in response.context["page"]] == [activity.pk]
        assert reverse("core:event_detail", args=[sample_event.pk]).encode() not in response.content


def test_assistants_cannot_infer_milestone_deletions(client, facility, case_open, staff_user, assistant_user):
    milestone_type = ContentType.objects.get_by_natural_key("core", "milestone")
    activity = Activity.objects.create(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.DELETED,
        target_type=milestone_type,
        target_id=case_open.pk,
        context={"schema": 1, "action": Activity.Action.MILESTONE_DELETED},
    )
    url = reverse("core:activity_list")
    client.force_login(staff_user)
    assert [item.pk for item in client.get(url, {"verb": "deleted"}).context["page"]] == [activity.pk]
    client.force_login(assistant_user)
    for params in ({}, {"object_type": "milestone"}, {"q": staff_user.username}, {"verb": "deleted"}):
        assert not client.get(url, params).context["page"]


def test_invalid_dates_filters_and_htmx_restore(client, staff_user, facility, client_identified):
    activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=client_identified,
        action=Activity.Action.CLIENT_CREATED,
    )
    client.force_login(staff_user)
    url = reverse("core:activity_list")
    response = client.get(
        url,
        {"verb": "bogus", "object_type": "bogus", "time_filter": "bogus", "date_from": "0001-01-01"},
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="activity-results",
    )
    assert response.context["filters"] == {}
    assert [item.pk for item in response.context["page"]] == [activity.pk]
    assert b"<!DOCTYPE html>" not in response.content
    assert b'hx-swap-oob="innerHTML"' in response.content
    assert {"HX-Request", "HX-Target", "HX-History-Restore-Request"} <= set(response["Vary"].split(", "))
    restored = client.get(
        url,
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="activity-results",
        HTTP_HX_HISTORY_RESTORE_REQUEST="true",
    )
    assert b"<!DOCTYPE html>" in restored.content
    inverted = client.get(url, {"date_from": "2026-04-20", "date_to": "2026-04-19"})
    assert inverted.context["invalid_dates"] and not inverted.context["page"]


def test_case_detail_targets_are_batched(facility, staff_user, case_open, case_closed):
    from django.db import connection
    from django.test import RequestFactory
    from django.test.utils import CaptureQueriesContext

    from core.views.activity_list import ActivityListView

    def request_for_list():
        request = RequestFactory().get("/activities/", HTTP_HX_REQUEST="true", HTTP_HX_TARGET="activity-results")
        request.user, request.current_facility = staff_user, facility
        return request

    # Prime the facility-settings and ContentType caches before measuring table queries.
    ActivityListView.as_view()(request_for_list())
    counts = []
    for case in (case_open, case_closed):
        log_activity(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.CREATED,
            target=case,
            action=Activity.Action.CASE_CREATED,
        )
        with CaptureQueriesContext(connection) as queries:
            response = ActivityListView.as_view()(request_for_list())
        assert response.status_code == 200
        assert reverse("core:case_detail", args=[case.pk]).encode() in response.content
        counts.append(len(queries))
    assert counts[0] == counts[1]


def test_zeitstrom_link_keeps_shift_on_partial_refresh(client, facility, staff_user):
    from urllib.parse import parse_qs, urlsplit

    shift = TimeFilter.objects.create(facility=facility, label="Nachtdienst", start_time=time(22), end_time=time(6))
    day = timezone.localdate().isoformat()
    params = {"type": "activities", "date": day, "time_filter": str(shift.pk)}
    client.force_login(staff_user)
    for route in ("zeitstrom", "zeitstrom_feed_partial"):
        response = client.get(reverse("core:" + route), params, HTTP_HX_REQUEST="true")
        link = response.context["activity_list_url"]
        path, query = urlsplit(link).path, parse_qs(urlsplit(link).query)
        assert path == "/activities/"
        assert query == {"date_from": [day], "date_to": [day], "time_filter": [str(shift.pk)]}
        assert b"zeitstrom-activity-list" in response.content


def test_unknown_shift_preserves_unbounded_contact_service_behavior(facility, staff_user, sample_event):
    from core.services.events.list_filters import event_list_queryset

    assert (
        event_list_queryset(
            facility, staff_user, {"time_filter": "unknown", "date_from": "2010-01-01", "date_to": "2010-01-01"}
        )
        .filter(pk=sample_event.pk)
        .exists()
    )


def test_existing_activities_without_action_are_visible_to_assistants(
    client, facility, assistant_user, client_identified
):
    legacy = Activity.objects.create(
        facility=facility, actor=assistant_user, verb=Activity.Verb.CREATED, target=client_identified, context={}
    )
    client.force_login(assistant_user)
    response = client.get(reverse("core:activity_list"))
    assert [item.pk for item in response.context["page"]] == [legacy.pk]


def test_object_type_filter_and_row_details_name_each_type_alike(client, staff_user, sample_event):
    import re
    from types import SimpleNamespace

    from core.templatetags.core_tags import target_type_label

    log_activity(
        facility=sample_event.facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=sample_event,
        action=Activity.Action.EVENT_CREATED,
    )
    client.force_login(staff_user)
    with translation.override("de"):
        response = client.get(reverse("core:activity_list"), {"object_type": "event"})
        object_types = {key: str(label) for key, label in response.context["object_types"].items()}
        row_labels = {
            key: target_type_label(SimpleNamespace(target_type=SimpleNamespace(model=key))) for key in object_types
        }
    html = response.content.decode()

    assert object_types == row_labels
    assert f'<option value="event" selected>{object_types["event"]}</option>' in html
    assert re.search(r"Objekttyp:</span>\s*" + re.escape(object_types["event"]) + r"\s*<", html)


@pytest.mark.parametrize("shift", [None, "all"], ids=["no-shift", "whole-day"])
def test_zeitstrom_link_without_a_shift_carries_only_the_day(client, staff_user, shift):
    from urllib.parse import parse_qs, urlsplit

    day = timezone.localdate().isoformat()
    params = {"type": "activities", "date": day, **({"time_filter": shift} if shift else {})}
    client.force_login(staff_user)
    for route in ("zeitstrom", "zeitstrom_feed_partial"):
        link = client.get(reverse("core:" + route), params, HTTP_HX_REQUEST="true").context["activity_list_url"]
        assert urlsplit(link).path == "/activities/"
        assert parse_qs(urlsplit(link).query) == {"date_from": [day], "date_to": [day]}


def test_activity_list_is_its_own_home_without_a_back_link(client, staff_user):
    from core import nav

    assert "activity_list" in nav.BACKLINK_EXEMPT
    assert "activity_list" not in nav.VIEW_PROVIDED_BACKLINK
    client.force_login(staff_user)
    zeitstrom = "http://testserver" + reverse("core:zeitstrom") + "?type=activities"
    for referer in ("", zeitstrom):
        response = client.get(reverse("core:activity_list"), HTTP_REFERER=referer)
        assert response.status_code == 200
        assert b'data-testid="back-link"' not in response.content


def test_activity_filter_chips_keep_the_other_conditions(client, staff_user):
    client.force_login(staff_user)
    url = reverse("core:activity_list")
    response = client.get(
        url,
        {"q": "Person", "verb": "qualified", "object_type": "client"},
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="activity-results",
    )
    html = response.content.decode()
    assert 'data-filter-chip="verb"' in html
    assert f"{url}?object_type=client&amp;q=Person" in html
    assert 'id="activity-filters"' in html
    assert 'hx-swap-oob="outerHTML"' in html


def test_activity_link_preserves_disclosure_and_falls_back_for_an_empty_person(
    client, facility, staff_user, client_identified
):
    from core.models import PersonalListColumns
    from tests.test_a11y_board_navigation import TreeParser

    person_activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=client_identified,
        action=Activity.Action.CLIENT_CREATED,
    )
    case = Case.objects.create(facility=facility, client=client_identified, title="Beratung")
    case_activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=case,
        action=Activity.Action.CASE_CREATED,
    )
    PersonalListColumns.objects.create(
        facility=facility,
        owner=staff_user,
        list_kind="activities",
        columns=["own:base:person", "own:base:description"],
        layout={"linked_columns": ["own:base:person"]},
    )
    client.force_login(staff_user)
    response = client.get(reverse("core:activity_list"))
    table = TreeParser(response.content.decode()).root.find('.//table[@aria-label="Aktivitäten"]')
    for activity, target, route, location in (
        (person_activity, client_identified, "core:client_detail", "Person"),
        (case_activity, case, "core:case_detail", "Aktionen"),
    ):
        row = next(
            row
            for row in table.findall("tbody/tr[@data-activity-row]")
            if row.find(f'.//summary[@aria-controls="activity-detail-{activity.pk}"]') is not None
        )
        url = reverse(route, args=[target.pk])
        assert row.find(f'td[@data-label="{location}"]//a[@href="{url}"]') is not None
        assert len(row.findall(f'.//a[@href="{url}"]')) == 1
    assert b'colspan="3"' in response.content


def test_activity_saved_view_keeps_expansion_and_orders_visible_activities(
    client, facility, staff_user, client_identified
):
    from core.services.saved_list_filters import make_view_definition, mutate_saved_filter

    for verb in (Activity.Verb.CREATED, Activity.Verb.QUALIFIED):
        log_activity(
            facility=facility,
            actor=staff_user,
            verb=verb,
            target=client_identified,
            action=Activity.Action.CLIENT_CREATED,
        )
    saved = mutate_saved_filter(
        facility,
        staff_user,
        "activities",
        "create",
        name="Neu zuerst",
        definition=make_view_definition(
            "activities",
            {"object_type": "client", "sort": "own:base:occurred_at"},
            facility,
            staff_user,
            ["own:base:verb"],
        ),
    )
    client.force_login(staff_user)
    response = client.get(
        reverse("core:saved_filter_load", kwargs={"list_kind": "activities", "pk": saved.pk}),
        follow=True,
    )
    assert response.status_code == 200
    assert [row.verb for row in response.context["page"]] == [Activity.Verb.CREATED, Activity.Verb.QUALIFIED]
    assert [col["base"] for col in response.context["list_columns"]["columns"]] == ["verb"]
    assert response.content.count(b"data-activity-details") == 2
    assert b'colspan="2"' in response.content
    assert b'data-testid="saved-active-name"' in response.content


def test_activity_filters_reject_unavailable_object_types_shifts_and_dates(facility, other_facility, assistant_user):
    from django.core.exceptions import ValidationError

    from core.services.saved_list_filters import make_definition

    other_shift = TimeFilter.objects.create(
        facility=other_facility, label="Andere Einrichtung", start_time=time(22), end_time=time(8)
    )
    for params in (
        {"object_type": "case"},
        {"time_filter": str(other_shift.pk)},
        {"date_from": "0001-01-01"},
        {"date_from": "2026-02-02", "date_to": "2026-02-01"},
    ):
        with pytest.raises(ValidationError):
            make_definition("activities", params, facility, assistant_user)


def test_unconfigured_activity_list_keeps_its_columns_and_the_object_link_in_the_details(
    client, staff_user, client_identified
):
    """Refs #2973: the default columns, with the object reachable from the details of the row."""
    from tests.test_a11y_board_navigation import TreeParser

    log_activity(
        facility=client_identified.facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=client_identified,
        action=Activity.Action.CLIENT_CREATED,
    )
    client.force_login(staff_user)

    response = client.get(reverse("core:activity_list"))

    assert [column["base"] for column in response.context["list_columns"]["columns"]] == [
        "occurred_at",
        "verb",
        "person",
        "description",
        "created_by",
    ]
    table = TreeParser(response.content.decode()).root.find('.//table[@aria-label="Aktivitäten"]')
    assert [link.get("href") for link in table.findall(".//tr[@data-activity-detail-row]//a[@href]")] == [
        reverse("core:client_detail", args=[client_identified.pk])
    ]
