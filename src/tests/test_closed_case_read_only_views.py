"""The case file shows a closed case read-only and its views explain the refusal (Refs #3202).

The services refuse every write to a closed case (``test_closed_case_read_only``).
The views follow the legal hold pattern: a form refuses on opening with the
message, a submitted form is shown again with the reason and the input, an
HTMX action answers 409 without a swap. The case file offers no action the
service would refuse, for every role that may open it; reopening, deleting,
the legal hold and new tasks stay.
"""

from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Activity,
    AuditLog,
    Case,
    DocumentType,
    DocumentTypeField,
    Episode,
    Event,
    FieldTemplate,
    LegalHold,
)
from core.models.attachment import Attachment
from core.models.outcome import Milestone, OutcomeGoal
from core.services.case import close_case, reopen_case
from core.services.case.episodes import episode_basis_token
from core.services.case.goals import milestone_form_state_token
from core.services.file_vault import get_attachment_path
from tests.test_attachment_purge import _attach, _doc_type, _file_template

pytestmark = pytest.mark.django_db

CLOSED = "Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich."
HOLD = "Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."
EPISODE = "Episoden können nur für offene Fälle erstellt werden."
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


@pytest.fixture
def filled_case(case_open, staff_user):
    goal = OutcomeGoal.objects.create(case=case_open, title="Wohnung", created_by=staff_user)
    milestone = Milestone.objects.create(goal=goal, title="Erstgespräch")
    episode = Episode.objects.create(
        case=case_open, title="Aufnahme", started_at=timezone.localdate(), created_by=staff_user
    )
    return case_open, goal, milestone, episode


@pytest.fixture
def case_contacts(filled_case, doc_type_contact, staff_user):
    """A contact linked to the case, its episode and goal, and a free contact of the same person."""
    case, goal, milestone, episode = filled_case

    def contact(**links):
        return Event.objects.create(
            facility=case.facility,
            client=case.client,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
            data_json={},
            created_by=staff_user,
            **links,
        )

    return contact(case=case, episode=episode, goal=goal, milestone=milestone), contact()


def _set_status(case, user, status):
    fresh = Case.objects.get(pk=case.pk)
    if status == Case.Status.CLOSED:
        close_case(fresh, user)
    else:
        reopen_case(fresh, user)
    case.refresh_from_db()


def _messages(response):
    return [str(message) for message in response.context["messages"]]


@pytest.mark.parametrize("route", ["case_update", "episode_update"])
def test_closed_case_forms_refuse_on_opening(client, staff_user, lead_user, filled_case, route):
    case, _goal, _milestone, episode = filled_case
    url = (
        reverse("core:case_update", args=[case.pk])
        if route == "case_update"
        else reverse("core:episode_update", args=[case.pk, episode.pk])
    )
    detail = reverse("core:case_detail", args=[case.pk])
    client.force_login(staff_user)
    assert client.get(url).status_code == 200

    _set_status(case, lead_user, Case.Status.CLOSED)
    response = client.get(url, follow=True)

    assert response.redirect_chain == [(detail, 302)]
    assert _messages(response) == [CLOSED]

    _set_status(case, lead_user, Case.Status.OPEN)
    assert client.get(url).status_code == 200


def test_hold_message_wins_when_the_form_of_a_closed_case_opens(client, staff_user, admin_user, case_closed):
    LegalHold.objects.create(
        facility=case_closed.facility,
        target_type="Case",
        target_id=case_closed.pk,
        reason="Sichern",
        created_by=admin_user,
    )
    client.force_login(staff_user)

    for route in ("core:case_update", "core:episode_create"):
        response = client.get(reverse(route, args=[case_closed.pk]), follow=True)

        assert response.redirect_chain == [(reverse("core:case_detail", args=[case_closed.pk]), 302)]
        assert _messages(response) == [HOLD]


def test_upload_on_a_closed_case_is_refused_and_leaves_no_file(
    client, staff_user, lead_user, facility, client_identified, settings, tmp_path
):
    settings.MEDIA_ROOT = str(tmp_path)
    doc_type = DocumentType.objects.create(facility=facility, name="Fallakte", entity_type=DocumentType.EntityType.CASE)
    file_field = FieldTemplate.objects.create(
        facility=facility, name="Bescheid", field_type=FieldTemplate.FieldType.FILE
    )
    DocumentTypeField.objects.create(document_type=doc_type, field_template=file_field, sort_order=0)
    case = Case.objects.create(
        facility=facility, client=client_identified, title="Fall", document_type=doc_type, created_by=staff_user
    )
    client.force_login(staff_user)
    url = reverse("core:case_update", args=[case.pk])
    assert client.get(url).status_code == 200
    _set_status(case, lead_user, Case.Status.CLOSED)
    audit, activity = AuditLog.objects.count(), Activity.objects.count()

    response = client.post(
        url,
        {
            "client": str(client_identified.pk),
            "title": "Nicht speichern",
            "lead_user": "",
            "document_type": str(doc_type.pk),
            "expected_updated_at": "",
            file_field.slug: SimpleUploadedFile("bescheid.pdf", PDF, content_type="application/pdf"),
        },
    )

    assert response.status_code == 200
    assert CLOSED in response.content.decode()
    assert "Nicht speichern" in response.content.decode()
    case.refresh_from_db()
    assert case.title == "Fall"
    assert not Attachment.objects.filter(case=case).exists()
    assert sorted(Path(tmp_path).rglob("*.enc")) == []
    assert (AuditLog.objects.count(), Activity.objects.count()) == (audit, activity)


def _goal_actions(case, goal, milestone):
    token = milestone_form_state_token(milestone)
    return {
        "goal_create": (reverse("core:goal_create", args=[case.pk]), {"title": "Neues Ziel"}),
        "goal_update": (reverse("core:goal_update", args=[case.pk, goal.pk]), {"title": "Neuer Titel"}),
        "goal_achieve": (reverse("core:goal_toggle", args=[case.pk, goal.pk]), {"action": "achieve"}),
        "milestone_create": (
            reverse("core:milestone_create", args=[case.pk, goal.pk]),
            {"title": "Neuer Meilenstein"},
        ),
        "milestone_update": (
            reverse("core:milestone_update", args=[case.pk, milestone.pk]),
            {"title": "Neuer Meilensteintitel", "expected_form_state": token},
        ),
        "milestone_toggle": (reverse("core:milestone_toggle", args=[case.pk, milestone.pk]), {}),
        "milestone_delete": (reverse("core:milestone_delete", args=[case.pk, milestone.pk]), {}),
    }


@pytest.mark.parametrize(
    "action",
    [
        "goal_create",
        "goal_update",
        "goal_achieve",
        "milestone_create",
        "milestone_update",
        "milestone_toggle",
        "milestone_delete",
    ],
)
def test_goal_actions_on_a_closed_case_answer_409_without_swap(client, staff_user, lead_user, filled_case, action):
    case, goal, milestone, _episode = filled_case
    url, data = _goal_actions(case, goal, milestone)[action]
    _set_status(case, lead_user, Case.Status.CLOSED)
    client.force_login(staff_user)
    audit, activity = AuditLog.objects.count(), Activity.objects.count()

    response = client.post(url, data, HTTP_HX_REQUEST="true")

    assert (AuditLog.objects.count(), Activity.objects.count()) == (audit, activity)
    assert response.status_code == 409
    assert response["HX-Reswap"] == "none"
    assert response.content.decode() == CLOSED
    goal.refresh_from_db()
    assert (goal.title, goal.is_achieved) == ("Wohnung", False)
    assert list(Milestone.objects.filter(goal__case=case).values_list("title", "is_completed")) == [
        ("Erstgespräch", False)
    ]
    assert OutcomeGoal.objects.filter(case=case).count() == 1


def _trace(case):
    """The rows a refused form could have written, plus the audit and timeline counts."""
    return {
        "case": Case.objects.filter(pk=case.pk).values().get(),
        "episodes": list(Episode.objects.filter(case=case).order_by("pk").values()),
        "audit": AuditLog.objects.count(),
        "activity": Activity.objects.count(),
    }


def _episode_forms(case, episode):
    return {
        "episode_update": (
            reverse("core:episode_update", args=[case.pk, episode.pk]),
            {
                "basis_token": episode_basis_token(episode),
                "title": "Nicht speichern",
                "started_at": episode.started_at.isoformat(),
            },
            CLOSED,
        ),
        "episode_create": (
            reverse("core:episode_create", args=[case.pk]),
            {"title": "Nicht speichern", "started_at": episode.started_at.isoformat()},
            EPISODE,
        ),
    }


@pytest.mark.parametrize("route", ["episode_update", "episode_create"])
def test_submitted_episode_form_on_a_closed_case_is_shown_again(client, staff_user, lead_user, filled_case, route):
    """A normal submit keeps the bound input and names the reason; nothing is written."""
    case, _goal, _milestone, episode = filled_case
    url, data, message = _episode_forms(case, episode)[route]
    _set_status(case, lead_user, Case.Status.CLOSED)
    client.force_login(staff_user)
    before = _trace(case)

    response = client.post(url, data)

    assert response.status_code == 200
    assert response.context["form"].non_field_errors() == [message]
    assert response.context["form"]["title"].value() == "Nicht speichern"
    assert 'value="Nicht speichern"' in response.content.decode()
    assert _trace(case) == before


@pytest.mark.parametrize("route", ["episode_update", "episode_create"])
def test_htmx_episode_form_on_a_closed_case_answers_409_without_swap(client, staff_user, lead_user, filled_case, route):
    case, _goal, _milestone, episode = filled_case
    url, data, message = _episode_forms(case, episode)[route]
    _set_status(case, lead_user, Case.Status.CLOSED)
    client.force_login(staff_user)
    before = _trace(case)

    response = client.post(url, data, HTTP_HX_REQUEST="true")

    assert response.status_code == 409
    assert response["HX-Reswap"] == "none"
    assert response.content.decode() == message
    assert _trace(case) == before


@pytest.mark.parametrize("htmx", [False, True])
def test_closing_an_episode_of_a_closed_case_is_refused(client, staff_user, lead_user, filled_case, htmx):
    """The close button carries no input: a normal submit returns to the case with the message."""
    case, _goal, _milestone, episode = filled_case
    _set_status(case, lead_user, Case.Status.CLOSED)
    client.force_login(staff_user)
    headers = {"HTTP_HX_REQUEST": "true"} if htmx else {}
    before = _trace(case)

    response = client.post(reverse("core:episode_close", args=[case.pk, episode.pk]), follow=not htmx, **headers)

    if htmx:
        assert (response.status_code, response["HX-Reswap"], response.content.decode()) == (409, "none", CLOSED)
    else:
        assert response.redirect_chain == [(reverse("core:case_detail", args=[case.pk]), 302)]
        assert _messages(response) == [CLOSED]
    assert _trace(case) == before


def test_htmx_case_form_on_a_closed_case_answers_409_without_swap(client, staff_user, lead_user, filled_case):
    case, *_rest = filled_case
    client.force_login(staff_user)
    _set_status(case, lead_user, Case.Status.CLOSED)
    before = _trace(case)

    response = client.post(
        reverse("core:case_update", args=[case.pk]),
        {"client": str(case.client_id), "title": "Nicht speichern", "lead_user": "", "expected_updated_at": ""},
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 409
    assert response["HX-Reswap"] == "none"
    assert response.content.decode() == CLOSED
    assert _trace(case) == before


def test_submitted_case_form_on_a_closed_case_keeps_input_and_trace(client, staff_user, lead_user, filled_case):
    case, *_rest = filled_case
    client.force_login(staff_user)
    _set_status(case, lead_user, Case.Status.CLOSED)
    before = _trace(case)

    response = client.post(
        reverse("core:case_update", args=[case.pk]),
        {"client": str(case.client_id), "title": "Nicht speichern", "lead_user": "", "expected_updated_at": ""},
    )

    assert response.status_code == 200
    assert response.context["form"]["title"].value() == "Nicht speichern"
    assert CLOSED in response.content.decode()
    assert _trace(case) == before


@pytest.mark.parametrize("role", ["staff_user", "lead_user", "admin_user"])
def test_attachment_purge_stays_possible_on_a_closed_case(
    request, client, role, facility, staff_user, lead_user, client_identified, django_capture_on_commit_callbacks
):
    """Destroying a file is lifecycle, like deleting the case: leads and admins keep it."""
    file_field = _file_template(facility, "Fall-Datei")
    doc_type = _doc_type(facility, "Falltyp mit Datei", DocumentType.EntityType.CASE, file_field=file_field)
    case = Case.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type,
        title="Fall mit Datei",
        data_json={},
        created_by=staff_user,
    )
    attachment = _attach(facility, case, file_field, staff_user, "fall.pdf")
    path = get_attachment_path(attachment)
    _set_status(case, lead_user, Case.Status.CLOSED)
    client.force_login(request.getfixturevalue(role))

    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("core:attachment_delete", kwargs={"pk": attachment.pk}))

    if role == "staff_user":
        # The role gate is unchanged: staff may not destroy files at all.
        assert response.status_code in (403, 404)
        assert path.exists()
    else:
        assert response.status_code == 302
        assert not path.exists()


def _detail(client, case):
    return client.get(reverse("core:case_detail", args=[case.pk])).content.decode()


def _write_controls(case, goal, milestone, episode, linked):
    """Markers of the actions the service refuses on a closed case."""
    return {
        "contact_assign": reverse("core:case_assign_event", args=[case.pk]),
        "contact_remove": reverse("core:case_remove_event", args=[case.pk, linked.pk]),
        "contact_episode": reverse("core:episode_contact_link", args=[case.pk]),
        "contact_goal": reverse("core:goal_contact_link", args=[case.pk]),
        "contact": 'data-testid="case-action-contact"',
        "edit": 'data-testid="case-action-edit"',
        "goal_create": reverse("core:goal_create", args=[case.pk]),
        "goal_update": reverse("core:goal_update", args=[case.pk, goal.pk]),
        "goal_toggle": reverse("core:goal_toggle", args=[case.pk, goal.pk]),
        "milestone_create": reverse("core:milestone_create", args=[case.pk, goal.pk]),
        "milestone_update": reverse("core:milestone_update", args=[case.pk, milestone.pk]),
        "milestone_toggle": reverse("core:milestone_toggle", args=[case.pk, milestone.pk]),
        "milestone_delete": reverse("core:milestone_delete", args=[case.pk, milestone.pk]),
        "episode_create": reverse("core:episode_create", args=[case.pk]),
        "episode_update": reverse("core:episode_update", args=[case.pk, episode.pk]),
        "episode_close": reverse("core:episode_close", args=[case.pk, episode.pk]),
    }


@pytest.mark.parametrize("role", ["staff_user", "lead_user", "admin_user"])
def test_case_file_offers_no_refused_action_on_a_closed_case(
    request, client, lead_user, filled_case, case_contacts, role
):
    case, goal, milestone, episode = filled_case
    linked, _free = case_contacts
    user = request.getfixturevalue(role)
    client.force_login(user)
    controls = _write_controls(case, goal, milestone, episode, linked)
    open_html = _detail(client, case)
    # Positive control: the same role sees every one of them on the open case.
    assert [name for name, marker in controls.items() if marker not in open_html] == []

    _set_status(case, lead_user, Case.Status.CLOSED)
    html = _detail(client, case)

    assert [name for name, marker in controls.items() if marker in html] == []
    # The contacts themselves stay in the case file; they document the person.
    assert reverse("core:event_detail", args=[linked.pk]) in html
    # Achieved state and milestone check stay visible as text.
    assert "Erstgespräch · offen" in html
    # What stays: the task, the menu with deleting, and for leads and admins reopening and the legal hold.
    assert 'data-testid="case-action-task"' in html
    assert 'data-testid="case-delete-request-btn"' in html
    lead_or_admin = role != "staff_user"
    assert (reverse("core:case_reopen", args=[case.pk]) in html) is lead_or_admin
    assert (reverse("core:case_legal_hold", args=[case.pk]) in html) is lead_or_admin
    assert reverse("core:case_close", args=[case.pk]) not in html


def test_menu_shows_the_pending_deletion_request_on_a_closed_case(client, staff_user, lead_user, filled_case):
    from core.services.case import create_or_get_case_deletion_request

    case, *_rest = filled_case
    case.client.contact_stage = case.client.ContactStage.QUALIFIED
    case.client.save(update_fields=["contact_stage"])
    _set_status(case, lead_user, Case.Status.CLOSED)
    create_or_get_case_deletion_request(Case.objects.get(pk=case.pk), staff_user, reason="Abschluss")
    client.force_login(lead_user)

    html = _detail(client, case)

    assert 'data-testid="case-delete-request-pending"' in html
    assert reverse("core:case_reopen", args=[case.pk]) in html
