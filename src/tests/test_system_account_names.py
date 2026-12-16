"""Facility views name system accounts only by the shared visibility rule (Refs #3316).

Three variants of the same account: a system account with and without an
assigned facility, and a facility account whose role is changed to system
administration after its records exist.
"""

import json
import re
import uuid
from datetime import time

import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

from core.admin.mixins import AccountNameAdminMixin, AdminReadAuditMixin
from core.admin_site import anlaufstelle_admin_site
from core.models import (
    Activity,
    Attachment,
    AuditLog,
    Case,
    Client,
    DeletionRequest,
    Event,
    FieldTemplate,
    LegalHold,
    RetentionProposal,
    ShiftHandoverNote,
    TimeFilter,
    User,
    WorkItem,
)
from core.services.audit import audit_event
from core.services.case.handover_note import Shift, save_note
from core.services.case.workitems import apply_workitem_filters
from core.services.client.export import export_client_data, render_client_export_html
from core.services.dashboard.activity import log_activity
from core.services.deletion import eligible_deletion_confirmers
from core.services.list_columns import CREATOR_COLUMN
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
A = AuditLog.Action
HIDDEN = "private-hidden-name"
HIDDEN_DISPLAY = "Hidden Person"
HIDDEN_FIRST = "Privatefirstname"
HIDDEN_LAST = "Privatelastname"
ACTOR = "private-actor-name"
UNAVAILABLE = "Nicht verfügbar"


@pytest.fixture(params=["assigned", "unassigned", "promoted"])
def variant(request):
    return request.param


@pytest.fixture
def hidden(variant, facility):
    return User.objects.create_user(
        username=HIDDEN,
        display_name=HIDDEN_DISPLAY,
        first_name=HIDDEN_FIRST,
        last_name=HIDDEN_LAST,
        role=User.Role.STAFF if variant == "promoted" else User.Role.SUPER_ADMIN,
        facility=None if variant == "unassigned" else facility,
        can_confirm_deletion=True,
    )


@pytest.fixture
def role_actor(facility):
    return User.objects.create_user(username=ACTOR, role=User.Role.SUPER_ADMIN, facility=facility)


def finish(variant, account, actor):
    """Change the role through the model, as the account administration does."""
    if variant == "promoted":
        account = User.objects.get(pk=account.pk)
        account.role = User.Role.SUPER_ADMIN
        account._audit_actor = actor
        account.save()


def assert_hidden(response):
    assert response.status_code == 200, response.request["PATH_INFO"]
    html = response.content.decode()
    for name in (HIDDEN, HIDDEN_DISPLAY, HIDDEN_FIRST, HIDDEN_LAST, ACTOR):
        assert name not in html, (response.request["PATH_INFO"], name)
    return html


def history_accounts(html):
    """The user column of the object history table, without the rest of the page."""
    body = re.search(r"<tbody>(.*?)</tbody>", html, re.DOTALL).group(1)
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.DOTALL)
    return sorted(re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)[1].strip() for row in rows)


def ids(response):
    try:
        page = response.context["page_obj"]
    except KeyError:
        page = response.context["page"]
    return [item.pk for item in page]


def test_facility_audit_masks_rows_detail_search_filter_and_order(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    second_facility,
    admin_user,
    staff_user,
    rls_test_role,  # noqa: F811
):
    historical = audit_event(A.EXPORT, user=hidden, facility=facility)
    visible = audit_event(A.EXPORT, user=staff_user, facility=facility)
    finish(variant, hidden, role_actor)
    if variant != "promoted":
        audit_event(
            A.USER_ROLE_CHANGED,
            user=hidden,
            actor=role_actor,
            facility=facility,
            target_obj=hidden,
            detail={"old_role": "staff", "new_role": "super_admin", "username": HIDDEN, "actor_username": ACTOR},
        )
    changed = AuditLog.objects.get(action=A.USER_ROLE_CHANGED, user=hidden)
    assert changed.facility_id == facility.pk
    assert changed.detail["username"] == HIDDEN
    assert changed.detail["actor_username"] == ACTOR
    hidden_rows = {historical.pk, changed.pk}
    second_admin = User.objects.create_user(
        username="second-facility-admin", role=User.Role.FACILITY_ADMIN, facility=second_facility
    )

    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        html = assert_hidden(client.get(reverse("core:audit_log")))
        assert str(staff_user) in html
        assert UNAVAILABLE in html
        assert_hidden(client.get(reverse("core:audit_log"), HTTP_HX_REQUEST="true"))
        for entry in (historical, changed):
            detail = assert_hidden(client.get(reverse("core:audit_detail", args=[entry.pk])))
            assert UNAVAILABLE in detail
        visible_detail = client.get(reverse("core:audit_detail", args=[visible.pk])).content.decode()
        assert str(staff_user) in visible_detail

        unknown = ids(client.get(reverse("core:audit_log"), {"q": "no-such-account"}))
        assert ids(client.get(reverse("core:audit_log"), {"q": HIDDEN})) == unknown == []
        assert ids(client.get(reverse("core:audit_log"), {"q": staff_user.username})) == [visible.pk]
        assert ids(client.get(reverse("core:audit_log"), {"user": hidden.pk})) == []
        assert ids(client.get(reverse("core:audit_log"), {"user": staff_user.pk})) == [visible.pk]
        for direction in ("", "-"):
            response = client.get(reverse("core:audit_log"), {"sort": direction + "own:base:user"})
            assert response.wsgi_request.list_sort == direction + "own:base:user"
            order = ids(response)
            named = [pk for pk in order if AuditLog.objects.get(pk=pk).user_id in (staff_user.pk, admin_user.pk)]
            assert order[: len(named)] == named
            assert hidden_rows <= set(order[len(named) :])

    client.force_login(second_admin)
    with as_rls_role(rls_test_role):
        assert_hidden(client.get(reverse("core:audit_log")))
        assert client.get(reverse("core:audit_detail", args=[changed.pk])).status_code == 404


def test_activity_list_and_cards_hide_the_actor(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    admin_user,
    staff_user,
    client_identified,
    rls_test_role,  # noqa: F811
):
    hidden_activity, visible_activity = (
        log_activity(
            facility=facility,
            actor=actor,
            verb=Activity.Verb.UPDATED,
            target=client_identified,
            action=Activity.Action.CLIENT_UPDATED,
        )
        for actor in (hidden, staff_user)
    )
    finish(variant, hidden, role_actor)
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        assert_hidden(client.get(reverse("core:activity_list")))
        assert_hidden(client.get(reverse("core:zeitstrom"), {"type": "activities"}))
        for direction in ("", "-"):
            page = client.get(reverse("core:activity_list"), {"sort": direction + CREATOR_COLUMN})
            assert page.wsgi_request.list_sort == direction + CREATOR_COLUMN
            assert ids(page) == [visible_activity.pk, hidden_activity.pk]
        assert ids(client.get(reverse("core:activity_list"), {"q": HIDDEN})) == []
        assert ids(client.get(reverse("core:activity_list"), {"q": staff_user.username})) == [visible_activity.pk]


def test_workitem_detail_form_inbox_and_feed_hide_the_account(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    client_identified,
    rls_test_role,  # noqa: F811
):
    workitem = WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=hidden,
        assigned_to=hidden,
        item_type=WorkItem.ItemType.TASK,
        status=WorkItem.Status.OPEN,
        title="Task",
    )
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        assert UNAVAILABLE in assert_hidden(client.get(reverse("core:workitem_detail", args=[workitem.pk])))
        form = client.get(reverse("core:workitem_update", args=[workitem.pk]))
        offered = [user.pk for user in form.context["form"].fields["assigned_to"].queryset]
        if variant == "unassigned":
            # Only a current member of the facility is kept as an option.
            assert_hidden(form)
            assert workitem.assigned_to_id not in offered
        else:
            assert UNAVAILABLE in assert_hidden(form)
            # The current assignment stays selectable until someone changes it.
            assert workitem.assigned_to_id in offered
        assert_hidden(client.get(reverse("core:workitem_inbox")))
        assert_hidden(client.get(reverse("core:zeitstrom"), {"type": "workitems"}))


def test_deletion_and_hold_views_hide_the_account(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    admin_user,
    client_identified,
    sample_event,
    rls_test_role,  # noqa: F811
):
    pending = DeletionRequest.objects.create(
        facility=facility, target_type="Event", target_id=sample_event.pk, reason="Test", requested_by=hidden
    )
    DeletionRequest.objects.create(
        facility=facility,
        target_type="Event",
        target_id=sample_event.pk,
        reason="Test",
        requested_by=lead_user,
        reviewed_by=hidden,
        reviewed_at=timezone.now(),
        status=DeletionRequest.Status.REJECTED,
    )
    hold = LegalHold.objects.create(
        facility=facility, target_type="Client", target_id=client_identified.pk, reason="Test", created_by=hidden
    )
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        requests = reverse("core:deletion_request_list")
        for status in ("pending", "rejected"):
            assert_hidden(client.get(requests, {"status": status}))
            for term in (HIDDEN, HIDDEN_DISPLAY):
                assert ids(client.get(requests, {"status": status, "q": term})) == []
        assert ids(client.get(requests, {"status": "rejected", "q": lead_user.username})) != []
        assert_hidden(client.get(reverse("core:deletion_review", args=[pending.pk])))
        confirm = assert_hidden(client.get(reverse("core:client_delete_request", args=[client_identified.pk])))
        if variant != "unassigned":
            # The account keeps its approval right; only its name stays hidden.
            assert UNAVAILABLE in confirm
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        holds = reverse("core:facility_legal_hold_list")
        assert UNAVAILABLE in assert_hidden(client.get(holds))
        assert ids(client.get(holds, {"q": HIDDEN})) == []
        assert ids(client.get(holds)) == [hold.pk]


def test_personal_data_export_names_accounts_like_the_facility_views(
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    staff_user,
    client_identified,
    sample_event,
):
    Event.objects.filter(pk=sample_event.pk).update(created_by=hidden)
    WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=staff_user,
        assigned_to=hidden,
        item_type=WorkItem.ItemType.TASK,
        status=WorkItem.Status.OPEN,
        title="Task",
    )
    finish(variant, hidden, role_actor)
    data = export_client_data(client_identified, facility, lead_user)
    serialized = json.dumps(data, default=str)
    for name in (HIDDEN, HIDDEN_DISPLAY):
        assert name not in serialized
    assert [event["created_by"] for event in data["events"]] == [UNAVAILABLE]
    assert [(item["created_by"], item["assigned_to"]) for item in data["work_items"]] == [
        (staff_user.username, UNAVAILABLE)
    ]
    html = render_client_export_html(client_identified, facility, lead_user)
    assert HIDDEN not in html
    assert HIDDEN_DISPLAY not in html
    assert UNAVAILABLE in html


def test_admin_names_accounts_like_the_facility_views(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    admin_user,
    client_identified,
    sample_event,
    rls_test_role,  # noqa: F811
):
    entry = audit_event(A.EXPORT, user=hidden, facility=facility)
    case = Case.objects.create(facility=facility, client=client_identified, title="Case", created_by=hidden)
    workitem = WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=hidden,
        assigned_to=hidden,
        item_type=WorkItem.ItemType.TASK,
        status=WorkItem.Status.OPEN,
        title="Task",
    )
    request = DeletionRequest.objects.create(
        facility=facility, target_type="Event", target_id=sample_event.pk, reason="Test", requested_by=hidden
    )
    Client.objects.filter(pk=client_identified.pk).update(
        created_by=hidden,
        processing_restricted_by=hidden,
        processing_restricted_at=timezone.now(),
        processing_restriction_reason=Client.RestrictionReason.ACCURACY_DISPUTED,
    )
    Event.objects.filter(pk=sample_event.pk).update(created_by=hidden, deleted_by=hidden)
    attachment = Attachment.objects.create(
        facility=facility,
        event=sample_event,
        field_template=FieldTemplate.objects.create(
            facility=facility, name="Attachment", field_type=FieldTemplate.FieldType.FILE
        ),
        storage_filename=f"{uuid.uuid4().hex}.enc",
        original_filename_encrypted={"v": 1, "data": "x"},
        file_size=1,
        mime_type="application/pdf",
        created_by=hidden,
    )
    finish(variant, hidden, role_actor)
    pages = [
        "/admin-mgmt/core/client/",
        f"/admin-mgmt/core/client/{client_identified.pk}/change/",
        "/admin-mgmt/core/event/",
        f"/admin-mgmt/core/event/{sample_event.pk}/change/",
        "/admin-mgmt/core/attachment/",
        f"/admin-mgmt/core/attachment/{attachment.pk}/change/",
        "/admin-mgmt/core/auditlog/",
        f"/admin-mgmt/core/auditlog/{entry.pk}/change/",
        "/admin-mgmt/core/case/",
        f"/admin-mgmt/core/case/{case.pk}/change/",
        "/admin-mgmt/core/workitem/",
        f"/admin-mgmt/core/workitem/{workitem.pk}/change/",
        "/admin-mgmt/core/deletionrequest/",
        f"/admin-mgmt/core/deletionrequest/{request.pk}/change/",
    ]
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        for page in pages:
            assert_hidden(client.get(page))
        found = client.get("/admin-mgmt/core/auditlog/", {"q": HIDDEN})
        assert found.status_code == 200
        assert found.context["cl"].result_count == 0
        template_form = client.get("/admin-mgmt/core/quicktemplate/add/")
        assert template_form.status_code == 200
        assert 'name="created_by"' not in template_form.content.decode()
    client.force_login(role_actor)
    with as_rls_role(rls_test_role):
        # System administrators keep every name, in the list and in the search.
        assert HIDDEN_DISPLAY in client.get("/admin-mgmt/core/auditlog/").content.decode()
        assert client.get("/admin-mgmt/core/auditlog/", {"q": HIDDEN}).context["cl"].result_count >= 1


def test_admin_object_history_names_accounts_like_the_facility_views(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    second_facility,
    admin_user,
    staff_user,
    client_identified,
    rls_test_role,  # noqa: F811
):
    """The Django admin history hides system and foreign accounts (Refs #3316)."""
    other = User.objects.create_user(
        username="private-other-facility-name", role=User.Role.FACILITY_ADMIN, facility=second_facility
    )
    # A visible colleague besides the signed-in account, so masking everyone else fails.
    staff_user.first_name, staff_user.last_name = "Visiblefirstname", "Visiblelastname"
    staff_user.save(update_fields=["first_name", "last_name"])
    colleague = f"{staff_user.username} (Visiblefirstname Visiblelastname)"
    targets = [(staff_user, User), (client_identified, Client)]
    for target, model in targets:
        for actor in (hidden, role_actor, other, admin_user, staff_user):
            LogEntry.objects.create(
                user=actor,
                content_type=ContentType.objects.get_for_model(model),
                object_id=str(target.pk),
                object_repr=str(target)[:200],
                action_flag=CHANGE,
                change_message="[]",
            )
    finish(variant, hidden, role_actor)
    pages = [f"/admin-mgmt/core/{model._meta.model_name}/{target.pk}/history/" for target, model in targets]
    client.force_login(admin_user)
    with as_rls_role(rls_test_role):
        for page in pages:
            html = assert_hidden(client.get(page))
            assert other.username not in html
            assert html.count(UNAVAILABLE) == 3
            assert history_accounts(html) == sorted([UNAVAILABLE] * 3 + [admin_user.username, colleague])
    client.force_login(role_actor)
    with as_rls_role(rls_test_role):
        # System administrators keep every name.
        named = [f"{HIDDEN} ({HIDDEN_FIRST} {HIDDEN_LAST})", ACTOR, other.username, admin_user.username, colleague]
        for page in pages:
            response = client.get(page)
            assert response.status_code == 200
            assert history_accounts(response.content.decode()) == sorted(named)


def test_every_admin_history_names_accounts_by_the_shared_rule():
    """No admin bypasses the masked object history (Refs #3316)."""
    unguarded = [
        model.__name__
        for model, model_admin in anlaufstelle_admin_site._registry.items()
        if type(model_admin).history_view is not AdminReadAuditMixin.history_view
    ]
    assert unguarded == []


def test_admin_with_an_account_field_names_it_by_the_shared_rule():
    """Every admin that can show an account uses the shared rule (Refs #3316)."""
    unguarded = []
    for model, model_admin in anlaufstelle_admin_site._registry.items():
        accounts = {
            field.name
            for field in model._meta.get_fields()
            if field.many_to_one and field.concrete and field.related_model is User
        }
        shown = accounts - set(model_admin.exclude or ())
        if shown and not isinstance(model_admin, AccountNameAdminMixin):
            unguarded.append((model.__name__, sorted(shown)))
    assert unguarded == []


def test_pending_requests_restriction_and_first_approval_hide_the_account(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    client_identified,
    case_open,
    retention_proposal,
    rls_test_role,  # noqa: F811
):
    merge_target = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Merge-Target"
    )
    deleted_person = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Pending-Delete"
    )
    Client.objects.filter(pk=client_identified.pk).update(
        processing_restricted_by=hidden,
        processing_restricted_at=timezone.now(),
        processing_restriction_reason=Client.RestrictionReason.ACCURACY_DISPUTED,
    )
    for target_type, target, merge_into in (
        ("Client", client_identified, merge_target),
        ("Client", deleted_person, None),
        ("Case", case_open, None),
    ):
        DeletionRequest.objects.create(
            facility=facility,
            target_type=target_type,
            target_id=target.pk,
            merge_into=merge_into,
            reason="Test",
            requested_by=hidden,
        )
    RetentionProposal.objects.filter(pk=retention_proposal.pk).update(
        first_approved_by=hidden, first_approved_at=timezone.now()
    )
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        pages = (
            (reverse("core:client_detail", args=[client_identified.pk]), {}),
            (reverse("core:client_delete_request", args=[client_identified.pk]), {}),
            (reverse("core:client_merge", args=[client_identified.pk]), {}),
            (reverse("core:client_merge", args=[deleted_person.pk]), {}),
            (reverse("core:case_detail", args=[case_open.pk]), {}),
            (reverse("core:case_delete_request", args=[case_open.pk]), {}),
            (reverse("core:retention_dashboard"), {}),
            (reverse("core:retention_dashboard"), {"HTTP_HX_REQUEST": "true"}),
        )
        for url, headers in pages:
            assert UNAVAILABLE in assert_hidden(client.get(url, **headers)), url


def test_handover_conflict_names_the_stored_version_by_the_shared_rule(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    staff_user,
    midday_clock,
    rls_test_role,  # noqa: F811
):
    day = TimeFilter.objects.create(
        facility=facility, label="Day", start_time=time(0, 0), end_time=time(23, 59), sort_order=0
    )
    today = timezone.localdate()
    save_note(facility, Shift(today, day), staff_user, "STORED-VERSION")
    ShiftHandoverNote.objects.filter(facility=facility).update(author=hidden, updated_by=hidden)
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        response = client.post(
            reverse("core:handover_note"),
            {"shift_date": today.isoformat(), "time_filter": str(day.pk), "note": "MINE", "base_revision": "stale"},
        )
        html = assert_hidden(response)
    assert "handover-note-conflict" in html
    assert "STORED-VERSION" in html


def test_deletion_confirmers_order_hidden_accounts_last_whatever_their_name(
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
):
    named = [
        User.objects.create_user(
            username=f"confirmer-{name.lower()}",
            display_name=name,
            role=User.Role.LEAD,
            facility=facility,
            can_confirm_deletion=True,
        )
        for name in ("Dora", "Berta")
    ]
    finish(variant, hidden, role_actor)
    orders = []
    for name in ("Aaron", "Zora"):
        User.objects.filter(pk=hidden.pk).update(display_name=name, username=name.lower())
        orders.append([user.pk for user in eligible_deletion_confirmers(facility, exclude_user=lead_user)])
    # The account keeps its approval right; its name does not move it.
    expected = [named[1].pk, named[0].pk] + ([] if variant == "unassigned" else [hidden.pk])
    assert orders == [expected, expected]


def test_workitem_filter_by_a_hidden_account_finds_nothing(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    staff_user,
    client_identified,
    rls_test_role,  # noqa: F811
):
    hidden_item, visible_item = (
        WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=staff_user,
            assigned_to=account,
            item_type=WorkItem.ItemType.TASK,
            status=WorkItem.Status.OPEN,
            title=title,
        )
        for account, title in ((hidden, "Hidden-Assignee-Task"), (staff_user, "Visible-Assignee-Task"))
    )
    finish(variant, hidden, role_actor)
    items = WorkItem.objects.filter(facility=facility)
    assert list(apply_workitem_filters(items, assigned_to=str(hidden.pk), user=lead_user)) == []
    assert list(apply_workitem_filters(items, assigned_to=str(staff_user.pk), user=lead_user)) == [visible_item]
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        for headers in ({}, {"HTTP_HX_REQUEST": "true"}):
            found = client.get(reverse("core:workitem_inbox"), {"assigned_to": hidden.pk}, **headers)
            assert hidden_item.title not in assert_hidden(found)
            shown = client.get(reverse("core:workitem_inbox"), {"assigned_to": staff_user.pk}, **headers)
            assert visible_item.title in shown.content.decode()


def test_workitem_form_lists_a_hidden_assignee_last_whatever_its_name(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    staff_user,
    client_identified,
    rls_test_role,  # noqa: F811
):
    members = [
        User.objects.create_user(username=f"member-{name}", last_name=name, role=User.Role.STAFF, facility=facility)
        for name in ("Alpha", "Zulu")
    ]
    workitem = WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=lead_user,
        assigned_to=hidden,
        item_type=WorkItem.ItemType.TASK,
        status=WorkItem.Status.OPEN,
        title="Task",
    )
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    orders = []
    labels = []
    # The stored name sorts before every member, then between the two named ones.
    for name in ("", "Mike"):
        User.objects.filter(pk=hidden.pk).update(last_name=name, first_name=name, username=name or HIDDEN)
        with as_rls_role(rls_test_role):
            form = client.get(reverse("core:workitem_update", args=[workitem.pk])).context["form"]
            field = form.fields["assigned_to"]
            orders.append([user.pk for user in field.queryset])
            labels.append([str(label) for _value, label in field.choices][-1])
    kept = [] if variant == "unassigned" else [hidden.pk]
    # Members without a stored name sort by username, ahead of the named ones.
    expected = [lead_user.pk, staff_user.pk, members[0].pk, members[1].pk] + kept
    assert orders == [expected, expected]
    assert labels == [f"{UNAVAILABLE} (aktuell)" if kept else str(members[1])] * 2


def test_offline_bundle_marks_whether_the_assignee_may_be_named(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    staff_user,
    client_identified,
    rls_test_role,  # noqa: F811
):
    hidden_item, visible_item, open_item = (
        WorkItem.objects.create(
            facility=facility,
            client=client_identified,
            created_by=staff_user,
            assigned_to=account,
            item_type=WorkItem.ItemType.TASK,
            status=WorkItem.Status.OPEN,
            title="Bundled task",
        )
        for account in (hidden, staff_user, None)
    )
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        response = client.get(reverse("core:offline_bundle", args=[client_identified.pk]))
    assert response.status_code == 200
    tasks = {task["pk"]: task for task in response.json()["workitems"]}
    # The assignment and the right to edit stay; only the filter by account needs the marker.
    assert {
        pk: (task["assigned_to_pk"], task["assigned_to_visible"], task["can_edit"]) for pk, task in tasks.items()
    } == {
        str(hidden_item.pk): (str(hidden.pk), False, True),
        str(visible_item.pk): (str(staff_user.pk), True, True),
        str(open_item.pk): (None, False, True),
    }


def test_handover_highlights_hide_a_later_hidden_assignee_on_load(
    client,
    variant,
    hidden,
    role_actor,
    facility,
    lead_user,
    client_identified,
    midday_clock,
    rls_test_role,  # noqa: F811
):
    day = TimeFilter.objects.create(
        facility=facility, label="Day", start_time=time(0, 0), end_time=time(23, 59), sort_order=0
    )
    task = WorkItem.objects.create(
        facility=facility,
        client=client_identified,
        created_by=lead_user,
        assigned_to=hidden,
        item_type=WorkItem.ItemType.TASK,
        status=WorkItem.Status.OPEN,
        priority=WorkItem.Priority.URGENT,
        title="Urgent-Handover-Task",
    )
    finish(variant, hidden, role_actor)
    client.force_login(lead_user)
    with as_rls_role(rls_test_role):
        html = assert_hidden(client.get(reverse("core:handover"), {"time_filter": day.pk}))
    assert task.title in html
    assert UNAVAILABLE in html
