"""Legal hold entries follow the per-facility, per-target-type release (Refs #3169).

The release for new holds comes from the existing ``legal_hold_*_enabled``
settings through one service function. Object actions offer "Legal Hold
verwalten" (person, case, event, data subject rights) only to lead and admin
roles and only while the release is on, or while the record itself carries an
active hold that still needs its management route. Setting a hold is refused
on the server when the release is off; dismissing stays possible.
"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Case, Client, DocumentType, Event, LegalHold, RetentionProposal, Settings, User
from core.models.settings import LEGAL_HOLD_SETTINGS
from core.retention.legal_holds import legal_hold_enabled, legal_hold_entry_visible
from core.services.knowledge import save_article
from core.templatetags.core_tags import legal_hold_enabled as legal_hold_enabled_filter

pytestmark = pytest.mark.django_db

RECORD_TYPES = ("Client", "Case", "Event")
ROLE_FIXTURES = ("assistant_user", "staff_user", "lead_user", "admin_user")
MANAGING_ROLES = {"lead_user", "admin_user"}
# The case page itself is closed to the assistant role.
NO_PAGE_ACCESS = {("Case", "assistant_user")}

ARTICLE_VALUES = {
    "artikel-titel": "Freigabe-Artikel",
    "artikel-kategorie": "ablaeufe",
    "artikel-inhalt": "Inhalt",
}


def _release(facility, target_type, enabled):
    Settings.objects.filter(facility=facility).update(**{LEGAL_HOLD_SETTINGS[target_type]: enabled})


def _hold(facility, target_type, target_id, user, **extra):
    return LegalHold.objects.create(
        facility=facility, target_type=target_type, target_id=target_id, created_by=user, reason="AZ 7", **extra
    )


@pytest.fixture
def records(client_identified, case_open, case_event):
    return {"Client": client_identified, "Case": case_open, "Event": case_event}


def _entry_urls(records):
    """Detail page and its "Legal Hold verwalten" target per record type."""
    return {
        "Client": (
            reverse("core:client_detail", args=[records["Client"].pk]),
            reverse("core:client_legal_hold", args=[records["Client"].pk]),
        ),
        "Case": (
            reverse("core:case_detail", args=[records["Case"].pk]),
            reverse("core:case_legal_hold", args=[records["Case"].pk]),
        ),
        "Event": (
            reverse("core:event_detail", args=[records["Event"].pk]),
            reverse("core:event_legal_hold", args=[records["Event"].pk]),
        ),
    }


def _shows_entry(client, page_url, hold_url):
    response = client.get(page_url)
    assert response.status_code == 200
    return f'href="{hold_url}"' in response.content.decode()


@pytest.fixture
def second_site(second_facility):
    """A second facility with its own lead, admin, person, case, event and settings."""
    Settings.objects.create(facility=second_facility)
    staff = User.objects.create_user(
        username="entry-second-staff", role=User.Role.STAFF, facility=second_facility, is_staff=True
    )
    lead = User.objects.create_user(username="entry-second-lead", role=User.Role.LEAD, facility=second_facility)
    admin = User.objects.create_user(
        username="entry-second-admin", role=User.Role.FACILITY_ADMIN, facility=second_facility, is_staff=True
    )
    person = Client.objects.create(
        facility=second_facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Zweit-01",
        created_by=staff,
    )
    case = Case.objects.create(
        facility=second_facility, client=person, title="Zweiter Fall", status=Case.Status.OPEN, created_by=staff
    )
    document_type = DocumentType.objects.create(facility=second_facility, name="Kontakt (zweite Stelle)")
    event = Event.objects.create(
        facility=second_facility,
        client=person,
        case=case,
        document_type=document_type,
        occurred_at=timezone.now(),
        created_by=staff,
    )
    return SimpleNamespace(
        facility=second_facility,
        lead=lead,
        admin=admin,
        records={"Client": person, "Case": case, "Event": event},
    )


# --- service function and template filter ---------------------------------


def test_release_reads_each_target_type_from_its_own_setting():
    settings = SimpleNamespace(**{field: target != "Case" for target, field in LEGAL_HOLD_SETTINGS.items()})
    facility = SimpleNamespace(settings=settings)
    assert [legal_hold_enabled(facility, target) for target in LEGAL_HOLD_SETTINGS] == [
        target != "Case" for target in LEGAL_HOLD_SETTINGS
    ]
    assert legal_hold_enabled(facility, "WorkItem") is False


def test_release_without_settings_row_uses_the_model_defaults():
    facility = SimpleNamespace()
    assert legal_hold_enabled(facility, "KnowledgeArticle") is False
    assert all(legal_hold_enabled(facility, target) is True for target in ("Client", "Case", "Event", "Activity"))


def test_template_filter_asks_the_service_function():
    facility = SimpleNamespace(settings=SimpleNamespace(legal_hold_event_enabled=False, legal_hold_case_enabled=True))
    assert legal_hold_enabled_filter(facility, "Event") is False
    assert legal_hold_enabled_filter(facility, "Case") is True
    assert legal_hold_enabled_filter(facility, "Unbekannt") is False
    assert legal_hold_enabled_filter(None, "Event") is False


@pytest.mark.parametrize("role", ROLE_FIXTURES)
@pytest.mark.parametrize("target_type", RECORD_TYPES)
@pytest.mark.parametrize("enabled", (True, False))
def test_entry_visibility_follows_role_and_release(
    request, facility, settings_obj, records, role, target_type, enabled
):
    _release(facility, target_type, enabled)
    facility.refresh_from_db()
    user = request.getfixturevalue(role)
    expected = enabled and role in MANAGING_ROLES
    assert legal_hold_entry_visible(user, facility, target_type, records[target_type].pk) is expected


# --- object actions: role x release ----------------------------------------


@pytest.mark.parametrize("role", ROLE_FIXTURES)
@pytest.mark.parametrize("target_type", RECORD_TYPES)
@pytest.mark.parametrize("enabled", (True, False))
def test_record_detail_offers_the_entry_only_with_release(
    client, request, facility, settings_obj, records, role, target_type, enabled
):
    _release(facility, target_type, enabled)
    client.force_login(request.getfixturevalue(role))
    page_url, hold_url = _entry_urls(records)[target_type]
    if (target_type, role) in NO_PAGE_ACCESS:
        assert client.get(page_url).status_code == 403
        assert client.get(hold_url).status_code == 403
        return
    assert _shows_entry(client, page_url, hold_url) is (enabled and role in MANAGING_ROLES)


@pytest.mark.parametrize("disabled_type", RECORD_TYPES)
def test_target_types_are_released_separately(client, facility, settings_obj, lead_user, records, disabled_type):
    _release(facility, disabled_type, False)
    client.force_login(lead_user)
    for target_type, (page_url, hold_url) in _entry_urls(records).items():
        assert _shows_entry(client, page_url, hold_url) is (target_type != disabled_type), target_type


@pytest.mark.parametrize("role", ("lead_user", "admin_user"))
@pytest.mark.parametrize("enabled", (True, False))
def test_privacy_detail_offers_the_entry_only_with_release(
    client, request, facility, settings_obj, records, role, enabled
):
    _release(facility, "Client", enabled)
    client.force_login(request.getfixturevalue(role))
    page_url = reverse("core:privacy_client_detail", args=[records["Client"].pk])
    hold_url = reverse("core:client_legal_hold", args=[records["Client"].pk])
    assert _shows_entry(client, page_url, hold_url) is enabled


def test_privacy_detail_follows_the_person_release_only(client, facility, settings_obj, lead_user, records):
    _release(facility, "Case", False)
    _release(facility, "Event", False)
    client.force_login(lead_user)
    page_url = reverse("core:privacy_client_detail", args=[records["Client"].pk])
    hold_url = reverse("core:client_legal_hold", args=[records["Client"].pk])
    assert _shows_entry(client, page_url, hold_url)


def test_privacy_detail_stays_closed_to_staff(client, settings_obj, staff_user, records):
    client.force_login(staff_user)
    assert client.get(reverse("core:privacy_client_detail", args=[records["Client"].pk])).status_code == 403


@pytest.mark.parametrize("disabled_site", ("first", "second"))
@pytest.mark.parametrize("role", ("lead", "admin"))
def test_release_of_one_facility_does_not_apply_in_the_other(
    client, facility, settings_obj, lead_user, admin_user, records, second_site, disabled_site, role
):
    first = SimpleNamespace(facility=facility, lead=lead_user, admin=admin_user, records=records)
    sites = {"first": first, "second": second_site}
    for target_type in RECORD_TYPES:
        _release(sites[disabled_site].facility, target_type, False)
    for name, site in sites.items():
        client.force_login(getattr(site, role))
        for target_type, (page_url, hold_url) in _entry_urls(site.records).items():
            assert _shows_entry(client, page_url, hold_url) is (name != disabled_site), (name, target_type)
        privacy_url = reverse("core:privacy_client_detail", args=[site.records["Client"].pk])
        client_hold_url = reverse("core:client_legal_hold", args=[site.records["Client"].pk])
        assert _shows_entry(client, privacy_url, client_hold_url) is (name != disabled_site), name


# --- active hold while the release is off -----------------------------------


@pytest.mark.parametrize("role", ROLE_FIXTURES)
@pytest.mark.parametrize("target_type", RECORD_TYPES)
def test_active_hold_keeps_marker_and_management_route_without_release(
    client, request, facility, settings_obj, admin_user, records, role, target_type
):
    _release(facility, target_type, False)
    hold = _hold(facility, target_type, records[target_type].pk, admin_user)
    client.force_login(request.getfixturevalue(role))
    page_url, hold_url = _entry_urls(records)[target_type]
    if (target_type, role) in NO_PAGE_ACCESS:
        assert client.get(page_url).status_code == 403
        assert client.get(hold_url).status_code == 403
        return
    response = client.get(page_url)
    content = response.content.decode()
    assert 'data-testid="legal-hold-status"' in content
    assert "Schreibgeschützt" in content
    assert (f'href="{hold_url}"' in content) is (role in MANAGING_ROLES)
    if role not in MANAGING_ROLES:
        assert client.get(hold_url).status_code == 403
        return

    page = client.get(hold_url).content.decode()
    assert "Neue Legal Holds für diesen Zieltyp sind deaktiviert." in page
    assert 'name="reason"' not in page
    dismiss_url = reverse(f"core:{target_type.lower()}_legal_hold_dismiss", args=[records[target_type].pk, hold.pk])
    assert f'action="{dismiss_url}"' in page

    refused = client.post(hold_url, {"reason": "Zweiter Hold"})
    assert refused.status_code == 409
    assert LegalHold.objects.filter(target_id=records[target_type].pk).count() == 1

    assert client.post(dismiss_url).status_code == 302
    hold.refresh_from_db()
    assert hold.dismissed_at is not None
    content = client.get(page_url).content.decode()
    assert 'data-testid="legal-hold-status"' not in content
    assert f'href="{hold_url}"' not in content


def test_privacy_detail_keeps_the_route_to_an_active_person_hold(client, facility, settings_obj, lead_user, records):
    _release(facility, "Client", False)
    page_url = reverse("core:privacy_client_detail", args=[records["Client"].pk])
    hold_url = reverse("core:client_legal_hold", args=[records["Client"].pk])
    client.force_login(lead_user)
    assert not _shows_entry(client, page_url, hold_url)
    _hold(facility, "Client", records["Client"].pk, lead_user)
    assert _shows_entry(client, page_url, hold_url)


def test_inherited_hold_does_not_keep_the_entry_of_another_record(client, facility, settings_obj, lead_user, records):
    """A person hold keeps the person's route; the event entry stays off without release."""
    _release(facility, "Event", False)
    _release(facility, "Client", False)
    _hold(facility, "Client", records["Client"].pk, lead_user)
    client.force_login(lead_user)
    urls = _entry_urls(records)
    assert _shows_entry(client, *urls["Client"])
    response = client.get(urls["Event"][0])
    assert 'data-testid="legal-hold-status"' in response.content.decode()
    assert f'href="{urls["Event"][1]}"' not in response.content.decode()


def test_hold_with_the_same_id_in_another_facility_keeps_no_entry(
    client, facility, settings_obj, lead_user, records, second_site
):
    _release(facility, "Client", False)
    _hold(second_site.facility, "Client", records["Client"].pk, second_site.lead)
    client.force_login(lead_user)
    assert not _shows_entry(client, *_entry_urls(records)["Client"])


def test_management_route_ends_with_the_last_day_of_the_hold(client, facility, settings_obj, lead_user, records):
    _release(facility, "Case", False)
    hold = _hold(facility, "Case", records["Case"].pk, lead_user, expires_at=timezone.localdate())
    client.force_login(lead_user)
    urls = _entry_urls(records)["Case"]
    assert _shows_entry(client, *urls)
    LegalHold.objects.filter(pk=hold.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert not _shows_entry(client, *urls)


# --- direct attempts to set a hold ------------------------------------------


@pytest.mark.parametrize("role", ("lead_user", "admin_user"))
@pytest.mark.parametrize("target_type", RECORD_TYPES)
def test_direct_set_is_refused_without_release(client, request, facility, settings_obj, records, role, target_type):
    _release(facility, target_type, False)
    client.force_login(request.getfixturevalue(role))
    hold_url = _entry_urls(records)[target_type][1]
    response = client.post(hold_url, {"reason": "Direkter Versuch"})
    assert response.status_code == 409
    assert "Neue Legal Holds für diesen Zieltyp sind deaktiviert." in response.content.decode()
    assert not LegalHold.objects.exists()

    _release(facility, target_type, True)
    assert client.post(hold_url, {"reason": "Mit Freigabe"}).status_code == 302
    assert LegalHold.objects.filter(target_type=target_type, target_id=records[target_type].pk).count() == 1


@pytest.mark.parametrize("role", ("lead_user", "admin_user"))
@pytest.mark.parametrize("target_type", RECORD_TYPES)
def test_management_page_without_release_and_hold_shows_history_but_no_set_form(
    client, request, facility, settings_obj, admin_user, records, role, target_type
):
    """Release off, no active hold: the page stays readable but cannot set a hold."""
    _release(facility, target_type, False)
    client.force_login(request.getfixturevalue(role))
    hold_url = _entry_urls(records)[target_type][1]
    # A dismissed hold is history only: it must show, and it must not count as active.
    past = _hold(facility, target_type, records[target_type].pk, admin_user, dismissed_at=timezone.now())
    before = list(LegalHold.objects.order_by("pk").values_list("pk", flat=True))

    response = client.get(hold_url)

    assert response.status_code == 200
    content = response.content.decode()
    assert "Neue Legal Holds für diesen Zieltyp sind deaktiviert." in content
    assert 'name="reason"' not in content
    assert "Legal Hold setzen" not in content
    assert "AZ 7" in content
    assert list(LegalHold.objects.order_by("pk").values_list("pk", flat=True)) == before == [past.pk]


@pytest.mark.parametrize("role", ("lead_user", "admin_user"))
@pytest.mark.parametrize("target_type", RECORD_TYPES)
def test_management_page_with_release_offers_the_set_form(
    client, request, facility, settings_obj, records, role, target_type
):
    _release(facility, target_type, True)
    client.force_login(request.getfixturevalue(role))
    response = client.get(_entry_urls(records)[target_type][1])
    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="reason"' in content
    assert "Legal Hold setzen" in content
    assert "Neue Legal Holds für diesen Zieltyp sind deaktiviert." not in content
    assert not LegalHold.objects.exists()


@pytest.mark.parametrize("enabled", (True, False))
@pytest.mark.parametrize("role", ("assistant_user", "staff_user"))
@pytest.mark.parametrize("target_type", RECORD_TYPES)
def test_valid_set_attempt_of_assistant_and_staff_is_refused_and_changes_nothing(
    client, request, facility, settings_obj, records, target_type, role, enabled
):
    _release(facility, target_type, enabled)
    client.force_login(request.getfixturevalue(role))
    valid = {"reason": "Gültiger Versuch", "expires_at": (timezone.localdate() + timedelta(days=30)).isoformat()}
    assert client.post(_entry_urls(records)[target_type][1], valid).status_code == 403
    assert not LegalHold.objects.exists()


@pytest.mark.parametrize("target_type", RECORD_TYPES)
def test_direct_set_stays_closed_to_staff(client, facility, settings_obj, staff_user, records, target_type):
    client.force_login(staff_user)
    assert client.post(_entry_urls(records)[target_type][1], {"reason": "Fachkraft"}).status_code == 403
    assert not LegalHold.objects.exists()


def test_direct_set_follows_the_release_of_the_own_facility(
    client, facility, settings_obj, lead_user, records, second_site
):
    _release(facility, "Client", False)
    client.force_login(second_site.lead)
    second_url = reverse("core:client_legal_hold", args=[second_site.records["Client"].pk])
    assert client.post(second_url, {"reason": "Zweite Stelle"}).status_code == 302
    client.force_login(lead_user)
    assert client.post(_entry_urls(records)["Client"][1], {"reason": "Erste Stelle"}).status_code == 409
    assert list(LegalHold.objects.values_list("facility_id", flat=True)) == [second_site.facility.pk]


# --- retention proposals -----------------------------------------------------


@pytest.mark.parametrize("role", ("lead_user", "admin_user"))
@pytest.mark.parametrize("enabled", (True, False))
def test_proposal_card_offers_hold_only_with_event_release(
    client, request, facility, settings_obj, retention_proposal, role, enabled
):
    _release(facility, "Event", enabled)
    client.force_login(request.getfixturevalue(role))
    content = client.get(reverse("core:retention_dashboard")).content.decode()
    assert f'id="proposal-{retention_proposal.pk}"' in content
    hold_url = reverse("core:retention_hold", kwargs={"pk": retention_proposal.pk})
    assert (hold_url in content) is enabled
    assert ("Hold setzen" in content) is enabled


def test_proposal_card_ignores_the_release_of_other_target_types(
    client, facility, settings_obj, lead_user, retention_proposal
):
    for target_type in ("Client", "Case", "Activity"):
        _release(facility, target_type, False)
    client.force_login(lead_user)
    content = client.get(reverse("core:retention_dashboard")).content.decode()
    assert reverse("core:retention_hold", kwargs={"pk": retention_proposal.pk}) in content


def test_retention_dashboard_stays_closed_to_staff(client, settings_obj, staff_user):
    client.force_login(staff_user)
    assert client.get(reverse("core:retention_dashboard")).status_code == 403


@pytest.mark.parametrize("role", ("lead_user", "admin_user"))
def test_proposal_hold_is_refused_without_release(client, request, facility, settings_obj, retention_proposal, role):
    _release(facility, "Event", False)
    client.force_login(request.getfixturevalue(role))
    response = client.post(reverse("core:retention_hold", kwargs={"pk": retention_proposal.pk}), {"reason": "AZ"})
    assert response.status_code == 409
    assert not LegalHold.objects.exists()
    retention_proposal.refresh_from_db()
    assert retention_proposal.status == RetentionProposal.Status.PENDING


def test_proposal_card_follows_the_release_of_its_own_facility(
    client, facility, settings_obj, lead_user, retention_proposal, second_site
):
    _release(second_site.facility, "Event", False)
    client.force_login(lead_user)
    content = client.get(reverse("core:retention_dashboard")).content.decode()
    assert reverse("core:retention_hold", kwargs={"pk": retention_proposal.pk}) in content


# --- knowledge base and its trash --------------------------------------------


@pytest.fixture
def articles(facility, admin_user, lead_user):
    published = save_article(facility, lead_user, ARTICLE_VALUES, publish=True)
    archived = save_article(facility, lead_user, {**ARTICLE_VALUES, "artikel-titel": "Archiv"}, publish=True)
    archived.archived_at = timezone.now()
    archived.save(update_fields=["archived_at"])
    draft = save_article(facility, lead_user, {**ARTICLE_VALUES, "artikel-titel": "Entwurf"})
    trashed = save_article(facility, lead_user, {**ARTICLE_VALUES, "artikel-titel": "Papierkorb"})
    trashed.deleted_at = timezone.now()
    trashed.deleted_by = lead_user
    trashed.save(update_fields=["deleted_at", "deleted_by"])
    return {
        "knowledge_detail": published,
        "knowledge_detail_archived": archived,
        "knowledge_edit": draft,
        "knowledge_trash": trashed,
    }


def _article_page(key, article):
    if key == "knowledge_trash":
        return reverse("core:knowledge_trash")
    route = "knowledge_detail" if key.startswith("knowledge_detail") else key
    return reverse(f"core:{route}", args=[article.pk])


@pytest.mark.parametrize("page", ("knowledge_detail", "knowledge_detail_archived", "knowledge_edit", "knowledge_trash"))
@pytest.mark.parametrize("enabled", (True, False))
def test_article_entries_follow_the_article_release(
    client, facility, settings_obj, admin_user, articles, page, enabled
):
    _release(facility, "KnowledgeArticle", enabled)
    client.force_login(admin_user)
    article = articles[page]
    hold_url = reverse("core:knowledge_hold", args=[article.pk])
    assert _shows_entry(client, _article_page(page, article), hold_url) is enabled
    response = client.get(hold_url)
    assert response.status_code == (200 if enabled else 404)


@pytest.mark.parametrize("page", ("knowledge_detail", "knowledge_edit"))
def test_article_entries_stay_with_the_administration(client, facility, settings_obj, lead_user, articles, page):
    _release(facility, "KnowledgeArticle", True)
    client.force_login(lead_user)
    article = articles[page]
    assert not _shows_entry(client, _article_page(page, article), reverse("core:knowledge_hold", args=[article.pk]))


def test_article_release_of_one_facility_does_not_apply_in_the_other(
    client, facility, settings_obj, admin_user, articles, second_site
):
    Settings.objects.filter(facility=second_site.facility).update(legal_hold_article_enabled=True)
    _release(facility, "KnowledgeArticle", False)
    client.force_login(admin_user)
    article = articles["knowledge_detail"]
    assert not _shows_entry(
        client, _article_page("knowledge_detail", article), reverse("core:knowledge_hold", args=[article.pk])
    )
    response = client.post(
        reverse("core:knowledge_hold", args=[article.pk]), {"reason": "AZ", "review_on": timezone.localdate()}
    )
    assert response.status_code == 404
    assert not LegalHold.objects.exists()


def test_release_switches_leave_other_types_alone(facility, settings_obj):
    _release(facility, "Event", False)
    facility.refresh_from_db()
    assert legal_hold_enabled(facility, "Event") is False
    assert all(legal_hold_enabled(facility, target) for target in ("Client", "Case", "Activity"))
