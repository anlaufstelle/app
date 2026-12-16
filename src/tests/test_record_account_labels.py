"""One rule for naming the account behind a record outside the column service (Refs #2997)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Case, Client, ImportJob, User
from core.services.list_columns import save_columns

pytestmark = pytest.mark.django_db

CREATOR = "own:base:created_by"
TOGGLE_LISTS = [
    ("attachments", "attachment_list", "authz_client_attachment"),
    ("imports", "import_list", "import_job"),
    ("clients_trash", "client_trash", "client_trashed"),
    ("cases_trash", "case_trash", "case_trashed"),
]


def account(facility, username, **names):
    return User.objects.create_user(username=username, role=User.Role.STAFF, facility=facility, **names)


def test_account_rule_names_only_accounts_of_the_record_facility(facility, staff_user, super_admin_user, foreign_staff):
    from core.services.account_labels import account_label

    assert account_label(staff_user, facility.pk) == ("value", str(staff_user))
    assert account_label(None, facility.pk) == ("missing", None)
    assert account_label(foreign_staff, facility.pk) == ("unavailable", None)
    assert account_label(super_admin_user, facility.pk) == ("unavailable", None)


@pytest.mark.parametrize(("kind", "route", "record_fixture"), TOGGLE_LISTS)
def test_toggle_lists_name_creators_by_the_shared_rule(
    client, request, facility, admin_user, foreign_staff, kind, route, record_fixture
):
    record = request.getfixturevalue(record_fixture)
    model = type(record)
    colleague = account(facility, "colleague-account", display_name="Kollegin Beispiel")
    save_columns(facility, admin_user, kind, [CREATOR], preference_id=None, revision=0)
    client.force_login(admin_user)
    url = reverse("core:" + route)

    model.objects.filter(pk=record.pk).update(created_by=colleague)
    html = client.get(url).content.decode()
    assert "Kollegin Beispiel" in html
    assert "colleague-account" not in html

    model.objects.filter(pk=record.pk).update(created_by=foreign_staff)
    html = client.get(url).content.decode()
    assert foreign_staff.username not in html
    assert '<span class="text-ink-muted">Nicht verfügbar</span>' in html

    model.objects.filter(pk=record.pk).update(created_by=None)
    html = client.get(url).content.decode()
    assert '<span class="text-ink-muted">Nicht angegeben</span>' in html


def test_import_detail_names_its_creator_like_the_list(client, facility, admin_user, import_job, foreign_staff):
    client.force_login(admin_user)
    url = reverse("core:import_detail", kwargs={"pk": import_job.pk})
    html = client.get(url).content.decode()
    assert "Erstellt von" in html
    assert str(admin_user) in html
    ImportJob.objects.filter(pk=import_job.pk).update(created_by=foreign_staff)
    html = client.get(url).content.decode()
    assert foreign_staff.username not in html
    assert '<span class="text-ink-muted">Nicht verfügbar</span>' in html


@pytest.mark.parametrize(
    ("model", "route", "record_fixture"),
    [(Client, "client_trash", "client_trashed"), (Case, "case_trash", "case_trashed")],
)
def test_trash_names_the_deleting_account_by_the_shared_rule(
    client, request, facility, admin_user, foreign_staff, model, route, record_fixture
):
    record = request.getfixturevalue(record_fixture)
    colleague = account(facility, "deleting-colleague", display_name="Löschende Kollegin")
    client.force_login(admin_user)
    url = reverse("core:" + route)

    model.objects.filter(pk=record.pk).update(deleted_by=colleague, deleted_at=timezone.now())
    html = client.get(url).content.decode()
    assert "Löschende Kollegin" in html

    model.objects.filter(pk=record.pk).update(deleted_by=foreign_staff)
    html = client.get(url).content.decode()
    assert foreign_staff.username not in html
    assert str(foreign_staff) not in html
    assert '<span class="text-ink-muted">Nicht verfügbar</span>' in html


@pytest.mark.parametrize("direction", ["", "-"])
def test_import_order_ignores_hidden_creators(client, facility, admin_user, import_job, foreign_staff, direction):
    system = User.objects.create_user(username="aa-system", role=User.Role.SUPER_ADMIN, facility=facility)
    hidden = [
        ImportJob.objects.create(facility=facility, target_type=import_job.target_type, created_by=account)
        for account in (system, foreign_staff)
    ]
    client.force_login(admin_user)
    page = client.get(reverse("core:import_list"), {"sort": direction + CREATOR})
    assert page.status_code == 200
    assert list(page.context["page_obj"]) == [import_job, *sorted(hidden, key=lambda job: job.pk)]
    assert system.username not in page.content.decode()
    assert foreign_staff.username not in page.content.decode()


def test_system_accounts_are_not_facility_filter_choices(facility, admin_user, staff_user, foreign_staff):
    from django.http import QueryDict

    from core.forms.free_text_review import ReviewFilterForm
    from core.services.case.workitems import build_inbox_sections
    from core.services.dashboard.main import facility_admin_dashboard_context

    system = User.objects.create_user(username="system-filter", role=User.Role.SUPER_ADMIN, facility=facility)
    ids = [system.pk, staff_user.pk, foreign_staff.pk]
    form = ReviewFilterForm(facility=facility, user=admin_user, editor_ids=ids)
    assert list(form.fields["editor"].choices)[1:] == [(str(staff_user.pk), str(staff_user))]
    inbox = build_inbox_sections(facility, admin_user, QueryDict())
    assert set(inbox["facility_users"]) == {admin_user, staff_user}
    assert facility_admin_dashboard_context(admin_user, facility)["users_without_mfa"] == 2


def test_contact_creator_stays_hidden_in_detail_and_offline(client, facility, sample_event, staff_user):
    from core.services.system import _serialize_event

    system = User.objects.create_user(username="hidden-contact-creator", role=User.Role.SUPER_ADMIN, facility=facility)
    sample_event.created_by = system
    sample_event.save(update_fields=["created_by"])
    client.force_login(staff_user)
    details = client.get(reverse("core:event_detail", args=[sample_event.pk]))
    assert details.status_code == 200
    assert system.username not in details.content.decode()
    assert _serialize_event(staff_user, sample_event)["created_by_display"] == ""


def test_case_and_article_details_do_not_name_system_accounts(
    client, facility, lead_user, case_open, authz_knowledge_article
):
    from core.services.system import _serialize_case

    system = User.objects.create_user(username="hidden-record-owner", role=User.Role.SUPER_ADMIN, facility=facility)
    Case.objects.filter(pk=case_open.pk).update(lead_user=system, created_by=system)
    case_open.refresh_from_db()
    authz_knowledge_article.revisions.update(created_by=system)
    client.force_login(lead_user)
    for route, record in (("case_detail", case_open), ("knowledge_history", authz_knowledge_article)):
        page = client.get(reverse("core:" + route, args=[record.pk]))
        assert page.status_code == 200
        assert system.username not in page.content.decode()
        assert "Nicht verfügbar" in page.content.decode()
    assert _serialize_case(lead_user, case_open, held=False)["lead_user_display"] == ""
