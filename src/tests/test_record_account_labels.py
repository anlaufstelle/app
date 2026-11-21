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
