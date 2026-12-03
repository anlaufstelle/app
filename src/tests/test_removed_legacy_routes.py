"""Former addresses are gone: no redirect, no file, just 404 (Refs #3030, #3194)."""

import pytest
from django.urls import Resolver404, resolve


@pytest.mark.django_db
@pytest.mark.parametrize(
    "path",
    [
        "/uebergabe/",
        "/aktivitaetslog/",
        "/statistics/external/",
        "/statistics/external/?format=json",
        "/wissen/",
        "/wissen/redaktion/?status=draft",
        "/wissen/b5adcbcc-1700-4502-ac9c-b4be43d3a577/",
    ],
)
def test_former_address_is_not_found(client, lead_user, path):
    client.force_login(lead_user)

    assert client.get(path).status_code == 404


@pytest.mark.django_db
def test_former_knowledge_edit_address_does_not_forward_a_post(client, lead_user):
    client.force_login(lead_user)

    response = client.post("/wissen/b5adcbcc-1700-4502-ac9c-b4be43d3a577/bearbeiten/", {"action": "draft"})

    assert response.status_code == 404


# Refs #3194: every URL path is English. Each German address is gone without a
# redirect, and its English successor resolves to the same named route.
_PK = "b5adcbcc-1700-4502-ac9c-b4be43d3a577"
_HOLD_PK = "0f1e2d3c-4b5a-4987-8a6b-5c4d3e2f1a0b"
GERMAN_TO_ENGLISH_PATHS = [
    ("/start/anpassen/", "/start/customize/", "core:dashboard_layout"),
    ("/datenschutz/", "/privacy/", "core:datenschutz_uebersicht"),
    ("/datenschutz/betroffenenrechte/", "/privacy/data-subject-rights/", "core:privacy_clients"),
    (f"/datenschutz/betroffenenrechte/{_PK}/", f"/privacy/data-subject-rights/{_PK}/", "core:privacy_client_detail"),
    ("/datenschutz/legal-holds/", "/privacy/legal-holds/", "core:facility_legal_hold_list"),
    ("/verwaltung/", "/administration/", "core:verwaltung_uebersicht"),
    ("/verwaltung/einstellungen/", "/administration/settings/", "core:facility_settings"),
    ("/verwaltung/zugaenge/", "/administration/access/", "core:user_access_list"),
    ("/verwaltung/zugaenge/neu/", "/administration/access/new/", "core:user_access_create"),
    ("/verwaltung/zugaenge/7/", "/administration/access/7/", "core:user_access_update"),
    ("/verwaltung/zugaenge/7/einladung/", "/administration/access/7/invite/", "core:user_access_invite"),
    ("/verwaltung/zugaenge/7/entsperren/", "/administration/access/7/unlock/", "core:user_access_unlock"),
    ("/verwaltung/zugaenge/7/zweiter-faktor/", "/administration/access/7/second-factor/", "core:user_access_mfa_reset"),
    ("/notizen/", "/notes/", "core:personal_note"),
    ("/dsgvo/", "/gdpr/", "core:dsgvo_package"),
    ("/dsgvo/toms/", "/gdpr/toms/", "core:dsgvo_document"),
    ("/import/neu/", "/import/new/", "core:import_create"),
    (f"/import/{_PK}/zuordnung/", f"/import/{_PK}/mapping/", "core:import_mapping"),
    (f"/import/{_PK}/probelauf/", f"/import/{_PK}/dry-run/", "core:import_preview"),
    (f"/import/{_PK}/uebernehmen/", f"/import/{_PK}/apply/", "core:import_commit"),
    (f"/import/{_PK}/abbrechen/", f"/import/{_PK}/cancel/", "core:import_abort"),
    ("/partials/zeitstrom/feed/", "/partials/timeline/feed/", "core:zeitstrom_feed_partial"),
    ("/partials/zeitstrom/tally-counts/", "/partials/timeline/tally-counts/", "core:zeitstrom_tally_counts_partial"),
    ("/partials/zeitstrom/kpi/", "/partials/timeline/kpi/", "core:zeitstrom_kpi_partial"),
    ("/partials/zeitstrom/focus-box/", "/partials/timeline/focus-box/", "core:zeitstrom_focus_box_partial"),
    ("/partials/zeitstrom/bans/", "/partials/timeline/bans/", "core:zeitstrom_bans_partial"),
    ("/zeitstrom/ban-details/", "/timeline/ban-details/", "core:zeitstrom_ban_details"),
    ("/api/v1/zeitstrom/watch/", "/api/v1/timeline/watch/", "core:zeitstrom_watch"),
    ("/offline/zeitstrom/", "/offline/timeline/", "core:offline_zeitstrom_shell"),
    ("/hilfe/", "/help/", "core:help_overview"),
    ("/hilfe/personen/", "/help/clients/", "core:help_page"),
    ("/system/vvt/", "/system/processing-records/", "core:system_vvt"),
    ("/knowledge/redaktion/", "/knowledge/editorial/", "core:knowledge_editorial"),
    ("/knowledge/redaktion/legal-holds/", "/knowledge/editorial/legal-holds/", "core:knowledge_hold_list"),
    ("/knowledge/neu/", "/knowledge/new/", "core:knowledge_create"),
    (f"/knowledge/{_PK}/bearbeiten/", f"/knowledge/{_PK}/edit/", "core:knowledge_edit"),
    (f"/knowledge/{_PK}/versionen/", f"/knowledge/{_PK}/versions/", "core:knowledge_history"),
    (f"/knowledge/{_PK}/archivieren/", f"/knowledge/{_PK}/archive/", "core:knowledge_archive"),
    (f"/knowledge/{_PK}/reaktivieren/", f"/knowledge/{_PK}/reactivate/", "core:knowledge_reactivate"),
    (f"/knowledge/{_PK}/loeschen/", f"/knowledge/{_PK}/delete/", "core:knowledge_delete"),
    (
        f"/knowledge/{_PK}/legal-hold/{_HOLD_PK}/aufheben/",
        f"/knowledge/{_PK}/legal-hold/{_HOLD_PK}/dismiss/",
        "core:knowledge_hold_dismiss",
    ),
    ("/knowledge/papierkorb/", "/knowledge/trash/", "core:knowledge_trash"),
    (f"/knowledge/papierkorb/{_PK}/wiederherstellen/", f"/knowledge/trash/{_PK}/restore/", "core:knowledge_restore"),
    (f"/knowledge/papierkorb/{_PK}/endgueltig-loeschen/", f"/knowledge/trash/{_PK}/purge/", "core:knowledge_purge"),
    ("/impressum/", "/imprint/", "demo_imprint"),
    ("/datenschutzerklaerung/", "/privacy-policy/", "demo_privacy"),
]


@pytest.mark.parametrize(("former", "current", "view_name"), GERMAN_TO_ENGLISH_PATHS)
def test_english_path_resolves_to_the_route_of_the_former_german_path(former, current, view_name):
    assert resolve(current).view_name == view_name
    with pytest.raises(Resolver404):
        resolve(former)


@pytest.mark.django_db
@pytest.mark.parametrize(("former", "current", "view_name"), GERMAN_TO_ENGLISH_PATHS)
def test_former_german_path_is_not_found(client, lead_user, former, current, view_name):
    client.force_login(lead_user)

    assert client.get(former).status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("former", "current"),
    [("/impressum/", "/imprint/"), ("/datenschutzerklaerung/", "/privacy-policy/")],
)
def test_demo_legal_page_answers_only_at_its_english_path(client, settings, former, current):
    settings.DEMO_MODE = True

    assert client.get(current).status_code == 200
    assert client.get(former).status_code == 404


# Refs #3194: help page slugs are English as well. The former German slug is
# a value of the ``<slug:slug>`` converter, so it still resolves to the help
# view; the view answers 404 because the slug is no longer registered.
GERMAN_TO_ENGLISH_HELP_SLUGS = [
    ("startseite", "home"),
    ("arbeitszentrale", "work-center"),
    ("zeitstrom", "timeline"),
    ("aufgaben", "workitems"),
    ("personen", "clients"),
    ("faelle", "cases"),
    ("dateien", "attachments"),
    ("statistik", "statistics"),
    ("datenschutz", "privacy"),
    ("verwaltung", "administration"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("former", "current"), GERMAN_TO_ENGLISH_HELP_SLUGS)
def test_help_page_answers_only_at_its_english_slug(client, staff_user, former, current):
    client.force_login(staff_user)

    assert client.get(f"/help/{current}/").status_code == 200
    assert client.get(f"/help/{former}/").status_code == 404


# Refs #3194: the GDPR document keys are English as well. The download keeps
# its German file name; only the address changes, without a redirect.
GERMAN_TO_ENGLISH_GDPR_DOCUMENTS = [
    ("verarbeitungsverzeichnis", "processing-records"),
    ("dsfa", "dpia"),
    ("loeschkonzept", "deletion-concept"),
    ("av-vertrag", "dpa"),
    ("informationspflichten", "information-obligations"),
    ("mitarbeiter-informationspflichten", "employee-information-obligations"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("former", "current"), GERMAN_TO_ENGLISH_GDPR_DOCUMENTS)
def test_gdpr_document_answers_only_at_its_english_key(client, admin_user, former, current):
    client.force_login(admin_user)

    assert client.get(f"/gdpr/{current}/").status_code == 200
    assert client.get(f"/gdpr/{former}/").status_code == 404
