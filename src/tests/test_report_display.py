from datetime import date

import pytest
from django.urls import reverse

from core.models import AuditLog, ReportDisplaySetting
from core.reporting.registry import get_available_backends, get_backends
from core.services.system.facility_export import build_facility_export
from tests._residue_expectations import COLUMN_CLASSIFICATION
from tests.test_rls_functional import as_rls_role, rls_test_role  # noqa: F401

pytestmark = pytest.mark.django_db
HIDDEN_SLUG = "general-key-figures"


def _registered_slugs():
    return [backend.slug for backend in get_backends()]


def _statistics_slugs(client):
    response = client.get(reverse("core:statistics"), {"ansicht": "berichte"})
    assert response.status_code == 200
    return [backend.slug for backend in response.context["report_backends"]]


def _revision(client):
    response = client.get(reverse("core:config_report_list"))
    assert response.status_code == 200
    return response.context["report_display_revision"]


def _post_settings(client, *, order=None, visible=None, revision=None):
    slugs = _registered_slugs()
    return client.post(
        reverse("core:config_report_reorder"),
        {
            "order": order if order is not None else slugs,
            "visible": visible if visible is not None else slugs,
            "revision": revision if revision is not None else _revision(client),
        },
    )


@pytest.mark.django_db(transaction=True)
def test_report_display_settings_are_rls_scoped(rls_test_role, facility, second_facility):  # noqa: F811
    local = ReportDisplaySetting.objects.create(facility=facility, report_slug=HIDDEN_SLUG)
    ReportDisplaySetting.objects.create(facility=second_facility, report_slug=HIDDEN_SLUG)

    with as_rls_role(rls_test_role, facility.pk):
        assert list(ReportDisplaySetting.objects.values_list("pk", flat=True)) == [local.pk]
    with as_rls_role(rls_test_role, second_facility.pk):
        assert not ReportDisplaySetting.objects.filter(pk=local.pk).exists()


def test_report_slug_is_classified_as_configuration_metadata():
    assert any(
        rule.table == "core_reportdisplaysetting" and rule.column == "report_slug" and rule.kind == "non_pii"
        for rule in COLUMN_CLASSIFICATION
    )


def test_batch_reorders_and_hides_only_the_current_facility(client, admin_user, facility, second_facility):
    client.force_login(admin_user)
    defaults = [backend.slug for backend in get_available_backends(facility)]
    assert _statistics_slugs(client) == defaults
    assert not ReportDisplaySetting.objects.exists()

    reversed_slugs = _registered_slugs()[::-1]
    assert _post_settings(client, order=reversed_slugs, visible=set(reversed_slugs) - {HIDDEN_SLUG}).status_code == 302
    assert _statistics_slugs(client) == [slug for slug in reversed_slugs if slug in defaults and slug != HIDDEN_SLUG]
    assert not ReportDisplaySetting.objects.filter(facility=second_facility).exists()

    facility_revision = _revision(client)
    admin_user.facility = second_facility
    admin_user.save(update_fields=["facility"])
    client.force_login(admin_user)
    assert _statistics_slugs(client) == [backend.slug for backend in get_available_backends(second_facility)]
    assert _post_settings(client, order=reversed_slugs, revision=facility_revision).status_code == 409
    assert not ReportDisplaySetting.objects.filter(facility=second_facility).exists()


def test_configured_reports_precede_unset_available_reports(client, admin_user, facility):
    ReportDisplaySetting.objects.create(facility=facility, report_slug=HIDDEN_SLUG, sort_order=100)
    ReportDisplaySetting.objects.create(facility=facility, report_slug="removed-report", sort_order=0)
    client.force_login(admin_user)

    defaults = [backend.slug for backend in get_available_backends(facility)]
    assert _statistics_slugs(client) == [HIDDEN_SLUG, *[slug for slug in defaults if slug != HIDDEN_SLUG]]


@pytest.mark.parametrize("invalid", ["foreign", "missing", "duplicate", "unknown_visibility", "duplicate_visibility"])
def test_batch_rejects_invalid_slug_sets(client, admin_user, invalid):
    client.force_login(admin_user)
    order, visible = _registered_slugs(), _registered_slugs()
    if invalid == "foreign":
        order[-1] = "unknown-slug"
    elif invalid == "missing":
        order.pop()
    elif invalid == "duplicate":
        order[-1] = order[0]
    elif invalid == "unknown_visibility":
        visible.append("unknown-slug")
    else:
        visible.append(visible[0])

    assert _post_settings(client, order=order, visible=visible).status_code == 400
    assert not ReportDisplaySetting.objects.exists()


def test_update_audits_changes_including_reshowing_and_exports_settings(client, admin_user, facility, second_facility):
    client.force_login(admin_user)
    rows = AuditLog.objects.filter(facility=facility, action=AuditLog.Action.CONFIG_UPDATE)
    slugs = _registered_slugs()

    assert _post_settings(client).status_code == 302
    assert not rows.exists()
    assert not ReportDisplaySetting.objects.exists()

    revision = _revision(client)
    assert (
        _post_settings(client, visible=[slug for slug in slugs if slug != HIDDEN_SLUG], revision=revision).status_code
        == 302
    )
    assert rows.filter(detail__changed_fields=["is_visible"]).exists()
    assert _post_settings(client, revision=revision).status_code == 409
    assert not rows.filter(detail__report_card_reshown=HIDDEN_SLUG).exists()

    ReportDisplaySetting.objects.create(facility=second_facility, report_slug="foreign-setting")
    payload = build_facility_export(facility)
    assert payload["schema_version"] == 2
    assert {
        "report_slug": HIDDEN_SLUG,
        "is_visible": False,
        "sort_order": slugs.index(HIDDEN_SLUG),
        "columns": [],
        "presentation": "table",
    } in payload["configuration"]["report_display_settings"]
    assert "foreign-setting" not in str(payload["configuration"])

    assert _post_settings(client, order=slugs[::-1]).status_code == 302
    assert rows.filter(detail__report_card_reshown=HIDDEN_SLUG).count() == 1
    assert rows.filter(detail__operation="report_card_order").count() == 1


def test_hidden_reports_keep_deep_links_preview_export_and_release_history(client, admin_user, facility):
    ReportDisplaySetting.objects.bulk_create(
        ReportDisplaySetting(facility=facility, report_slug=slug, is_visible=False) for slug in _registered_slugs()
    )
    client.force_login(admin_user)
    assert _statistics_slugs(client) == []

    params = {"ansicht": "berichte", "bericht": HIDDEN_SLUG}
    dashboard = client.get(reverse("core:statistics"), params)
    assert dashboard.status_code == 200
    assert dashboard.context["selected_backend"].slug == HIDDEN_SLUG
    assert b'id="report-panel"' in dashboard.content
    assert reverse("core:statistics_report_export").encode() in dashboard.content

    preview = client.get(reverse("core:statistics_report_panel"), {"backend": HIDDEN_SLUG})
    assert preview.status_code == 200
    assert preview.context["backend"].slug == HIDDEN_SLUG

    export = client.get(
        reverse("core:statistics_report_export"),
        {
            "backend": HIDDEN_SLUG,
            "format": "csv",
            "date_from": date(2026, 1, 1),
            "date_to": date(2026, 1, 31),
            "recipient": "Stadt",
        },
    )
    assert export.status_code == 200
    assert "attachment" in export["Content-Disposition"]
    releases = client.get(reverse("core:statistics_report_releases"))
    assert releases.status_code == 200
    assert b"Allgemeine Kennzahlen" in releases.content


def test_only_facility_admin_can_save_report_cards(client, lead_user):
    client.force_login(lead_user)

    assert _post_settings(client, revision="irrelevant").status_code == 403
    assert not ReportDisplaySetting.objects.exists()
