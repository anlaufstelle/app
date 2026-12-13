import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Event, LegalHold, Milestone, OutcomeGoal, PersonalListColumns

pytestmark = pytest.mark.django_db

MARKER = b'data-testid="legal-hold-status"'


@pytest.mark.parametrize(
    ("target_type", "target_fixture", "route", "record_fixture", "role"),
    (
        ("Client", "client_identified", "client_detail", "client_identified", "assistant_user"),
        ("Event", "case_event", "client_detail", "client_identified", "assistant_user"),
        ("Case", "case_open", "case_detail", "case_open", "staff_user"),
        ("Client", "client_identified", "case_detail", "case_open", "staff_user"),
        ("Event", "case_event", "case_detail", "case_open", "staff_user"),
        ("Event", "case_event", "event_detail", "case_event", "assistant_user"),
        ("Client", "client_identified", "event_detail", "case_event", "assistant_user"),
        ("Case", "case_open", "event_detail", "case_event", "assistant_user"),
    ),
)
def test_details_show_the_effective_hold_to_readers(
    client, request, facility, admin_user, target_type, target_fixture, route, record_fixture, role
):
    record = request.getfixturevalue(record_fixture)
    target = request.getfixturevalue(target_fixture)
    client.force_login(request.getfixturevalue(role))
    url = reverse(f"core:{route}", args=[record.pk])
    marker = b'data-testid="legal-hold-status"'
    assert marker not in client.get(url).content

    hold = LegalHold.objects.create(
        facility=facility,
        target_type=target_type,
        target_id=target.pk,
        created_by=admin_user,
        reason="Private reason X7",
        expires_at=timezone.localdate(),
    )
    response = client.get(url)
    assert response.status_code == 200
    assert marker in response.content
    assert b"Aufbewahrungssperre (Legal Hold)" in response.content
    assert "Schreibgeschützt" in response.content.decode()
    assert b"Private reason X7" not in response.content
    assert b"Legal Hold verwalten" not in response.content

    LegalHold.objects.filter(pk=hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert marker not in client.get(url).content
    LegalHold.objects.filter(pk=hold.pk).update(expires_at=None, dismissed_at=timezone.now())
    assert marker not in client.get(url).content


@pytest.mark.parametrize("target_type", ["Case", "Client", "Event"])
def test_held_case_renders_readable_sections_without_mutation_actions(
    client, facility, admin_user, case_open, case_event, episode, target_type
):
    client.force_login(admin_user)
    goal = OutcomeGoal.objects.create(case=case_open, title="Ziel bleibt sichtbar")
    milestone = Milestone.objects.create(goal=goal, title="Meilenstein bleibt sichtbar")
    Event.objects.create(
        facility=facility,
        client=case_open.client,
        document_type=case_event.document_type,
        occurred_at=timezone.now(),
    )
    url = reverse("core:case_detail", args=[case_open.pk])
    action_routes = {
        "case_update": [case_open.pk],
        "case_close": [case_open.pk],
        "case_assign_event": [case_open.pk],
        "case_remove_event": [case_open.pk, case_event.pk],
        "episode_create": [case_open.pk],
        "episode_close": [case_open.pk, episode.pk],
        "goal_create": [case_open.pk],
        "goal_toggle": [case_open.pk, goal.pk],
        "milestone_toggle": [case_open.pk, milestone.pk],
        "milestone_delete": [case_open.pk, milestone.pk],
    }
    paths = [reverse(f"core:{route}", args=args) for route, args in action_routes.items()]
    paths.append(f"{reverse('core:event_create')}?case={case_open.pk}")
    before = client.get(url).content.decode()
    assert all(path in before for path in paths), [path for path in paths if path not in before]
    target_id = {"Case": case_open.pk, "Client": case_open.client_id, "Event": case_event.pk}[target_type]
    hold = LegalHold.objects.create(
        facility=facility, target_type=target_type, target_id=target_id, created_by=admin_user, reason="Testgrund"
    )
    content = client.get(url).content.decode()
    assert content.index(f"{case_open.title}</h1>") < content.index('data-testid="legal-hold-status"')
    assert all(path not in content for path in paths), [path for path in paths if path in content]
    for label in (episode.title, goal.title, milestone.title):
        assert label in content
    # Refs #3203: under an active hold the route sits as "Verwalten" in the hold notice.
    hold_url = reverse("core:case_legal_hold", args=[case_open.pk])
    assert re.search(rf'href="{re.escape(hold_url)}"[^>]*>Verwalten</a>', content)
    assert "Legal Hold verwalten" not in content
    assert reverse("core:event_detail", args=[case_event.pk]) in content
    assert f"{reverse('core:attachment_list')}?case={case_open.pk}" in content
    LegalHold.objects.filter(pk=hold.pk).update(dismissed_at=timezone.now())
    assert all(path in client.get(url).content.decode() for path in paths)


def test_person_hold_hides_linked_writes_but_keeps_read_and_hold_actions(
    client, facility, admin_user, client_identified, case_event, sample_workitem
):
    client.force_login(admin_user)
    links = {
        "client": (
            client_identified.pk,
            ("client-action-edit", "client-action-task", "client-new-case-link"),
            # A new standalone contact stays allowed during a person hold (Refs #3123, 1db5cde21).
            ("client-action-contact", "client-export-pdf-link", "client-export-json-link"),
        ),
        "event": (
            case_event.pk,
            ("event-action-edit", "event-action-delete", "event-action-task"),
            ("event-action-to-case",),
        ),
        "workitem": (sample_workitem.pk, ("workitem-action-edit",), ("workitem-action-to-client",)),
    }
    workitem_status_url = reverse("core:workitem_status_update", args=[sample_workitem.pk])
    for entity, (pk, writes, reads) in links.items():
        response = client.get(reverse(f"core:{entity}_detail", args=[pk]))
        assert response.status_code == 200
        content = response.content.decode()
        assert all(f'data-testid="{name}"' in content for name in (*writes, *reads))
        if entity == "workitem":
            assert workitem_status_url in content

    LegalHold.objects.create(
        facility=facility,
        target_type="Client",
        target_id=client_identified.pk,
        created_by=admin_user,
        reason="Unveröffentlichter Grund",
    )
    for entity, (pk, writes, reads) in links.items():
        response = client.get(reverse(f"core:{entity}_detail", args=[pk]))
        assert response.status_code == 200
        content = response.content.decode()
        assert 'data-testid="legal-hold-status"' in content
        assert "Unveröffentlichter Grund" not in content
        assert all(f'data-testid="{name}"' not in content for name in writes)
        assert all(f'data-testid="{name}"' in content for name in reads)
        if entity == "workitem":
            assert workitem_status_url not in content
        else:
            assert "Legal Hold verwalten" in content
        if entity == "client":
            assert f"{reverse('core:event_create')}?client={client_identified.pk}" in content


@pytest.mark.parametrize(("customized", "target_type"), ((False, "Case"), (True, "Event")))
def test_case_list_marks_effective_holds(
    client, facility, staff_user, admin_user, case_open, case_event, customized, target_type
):
    if customized:
        PersonalListColumns.objects.create(
            facility=facility, owner=staff_user, list_kind="cases", columns=["own:base:status"]
        )
    target = case_open if target_type == "Case" else case_event
    client.force_login(staff_user)
    url = reverse("core:case_list")
    assert MARKER not in client.get(url).content

    hold = LegalHold.objects.create(
        facility=facility,
        target_type=target_type,
        target_id=target.pk,
        reason="Private reason X7",
        created_by=admin_user,
        expires_at=timezone.localdate(),
    )
    response = client.get(url, HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert MARKER in response.content
    assert "Aufbewahrungssperre (Legal Hold) · Schreibgeschützt".encode() in response.content
    assert b"Private reason X7" not in response.content
    assert b"Legal Hold verwalten" not in response.content

    LegalHold.objects.filter(pk=hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert MARKER not in client.get(url).content
