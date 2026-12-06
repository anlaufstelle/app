import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.constants import RATELIMIT_MUTATION
from core.models import DocumentTypeField, Facility, FieldTemplate
from core.reporting import registry
from core.utils.ratelimit import RateLimit
from core.views.config.reports import ConfigReportDetailView, ConfigReportReorderView
from tests._factories import make_document_type

pytestmark = pytest.mark.django_db


def make_source(facility, name="Local counseling", *, with_duration=True):
    document_type = make_document_type(facility=facility, name=name, report_key="counseling")
    if not with_duration:
        return document_type, None
    duration = FieldTemplate.objects.create(
        facility=facility,
        name=f"{name} duration",
        field_type=FieldTemplate.FieldType.NUMBER,
        report_key="dauer_minuten",
    )
    DocumentTypeField.objects.create(document_type=document_type, field_template=duration)
    return document_type, duration


def test_report_sources_match_existing_binding_descriptions(facility, second_facility):
    document_type, duration = make_source(facility)
    incomplete, _ = make_source(facility, "Historical counseling", with_duration=False)
    incomplete.is_active = False
    incomplete.save(update_fields=["is_active"])
    foreign_type, foreign_field = make_source(second_facility, "Foreign counseling")
    unused_field = FieldTemplate.objects.create(
        facility=facility,
        name="Unlinked duration",
        field_type=FieldTemplate.FieldType.NUMBER,
        report_key="dauer_minuten",
    )

    for report in registry.describe_report_sources(facility):
        name = str(report["backend"].name)
        for obj in (document_type, incomplete, foreign_type):
            descriptions = registry.describe_type_bindings(obj, facility)
            assert (obj in report["document_types"]) == any(
                text == name or text.startswith(f"{name} (") for text in descriptions
            )
        for obj in (duration, unused_field, foreign_field):
            descriptions = registry.describe_field_bindings(obj, facility)
            assert (obj in report["field_templates"]) == any(text.startswith(f"{name} (") for text in descriptions)


def test_inventory_query_count_does_not_grow_with_local_sources(facility):
    make_source(facility)
    registry.get_backends()
    # Use a fresh facility in both measurements because resolving modules caches its settings relation.
    small_facility = Facility.objects.get(pk=facility.pk)
    with CaptureQueriesContext(connection) as small:
        registry.describe_report_sources(small_facility)
    for number in range(12):
        make_source(facility, f"Counseling type {number}")
    large_facility = Facility.objects.get(pk=facility.pk)
    with CaptureQueriesContext(connection) as large:
        registry.describe_report_sources(large_facility)

    assert len(large) == len(small)


def test_report_page_explains_missing_bindings_and_displays_new_ones(client, admin_user, facility):
    client.force_login(admin_user)
    url = reverse("core:config_report_detail", args=["counseling-hours"])

    response = client.get(url)
    assert response.status_code == 200
    assert b"0 Bindungen" in response.content
    # Unavailable is not the visibility switch: the page must not say "hidden" (Refs #2886).
    page = response.content.decode()
    unavailable = (
        "Der Bericht ist für diese Einrichtung derzeit nicht verfügbar und erscheint nicht im Bereich Statistik."
    )
    assert unavailable in page
    assert "ausgeblendet" not in page
    assert b"dauer_minuten" in response.content

    document_type, duration = make_source(facility)
    response = client.get(url)
    assert b"0 Bindungen" not in response.content
    assert reverse("core:config_doctype_detail", args=[document_type.pk]).encode() in response.content
    assert reverse("core:config_fieldtemplate_update", args=[duration.pk]).encode() in response.content


def test_report_behind_a_switched_off_module_names_the_module_instead_of_missing_bindings(
    client, admin_user, facility, settings_obj
):
    make_source(facility)
    client.force_login(admin_user)
    detail_url = reverse("core:config_report_detail", args=["contact-time"])
    unavailable = "Der Bericht ist für diese Einrichtung derzeit nicht verfügbar"
    module_off = "Das Modul „Zeitbudget“ ist ausgeschaltet."

    page = client.get(detail_url).content.decode()
    assert "0 Bindungen" not in page
    assert module_off in page and unavailable in page
    board = client.get(reverse("core:config_report_list")).content.decode()
    card = board[board.index('data-testid="config-report-contact-time"') :]
    card = card[: card.index("</li>")]
    assert "0 Bindungen" not in card
    assert module_off in card
    language = admin_user.preferred_language
    admin_user.preferred_language = "en"
    admin_user.save(update_fields=["preferred_language"])
    english = client.get(detail_url, HTTP_ACCEPT_LANGUAGE="en").content.decode()
    assert "The Time budget module is disabled." in english
    admin_user.preferred_language = language
    admin_user.save(update_fields=["preferred_language"])

    settings_obj.feature_time_budget = True
    settings_obj.save(update_fields=["feature_time_budget"])
    page = client.get(detail_url).content.decode()
    assert "0 Bindungen" not in page
    assert module_off not in page and unavailable not in page


def test_nonbinding_report_has_a_population_and_no_zero_warning(client, admin_user):
    client.force_login(admin_user)
    response = client.get(reverse("core:config_report_detail", args=["example"]))
    assert response.status_code == 200
    assert b"Grundgesamtheit" in response.content
    assert b"0 Bindungen" not in response.content


def test_all_backends_are_linked_and_detail_lists_only_local_active_unassigned_types(
    client, admin_user, facility, second_facility
):
    client.force_login(admin_user)
    foreign_type, foreign_field = make_source(second_facility, "Foreign private binding")
    unassigned = make_document_type(facility=facility, name="Local unassigned", report_key=None)
    make_document_type(facility=facility, name="Inactive unassigned", report_key=None, is_active=False)
    response = client.get(reverse("core:config_report_list"))
    assert response.status_code == 200
    for backend in registry.get_backends():
        assert reverse("core:config_report_detail", args=[backend.slug]).encode() in response.content

    detail = client.get(reverse("core:config_report_detail", args=["counseling-hours"]))
    assert unassigned.name.encode() in detail.content
    assert b"Inactive unassigned" not in detail.content
    for obj in (foreign_type, foreign_field):
        assert obj.name.encode() not in detail.content
        assert str(obj.pk).encode() not in detail.content


def test_report_configuration_requires_facility_admin(client, lead_user, admin_user):
    list_url = reverse("core:config_report_list")
    detail_url = reverse("core:config_report_detail", args=["example"])
    client.force_login(lead_user)
    assert client.get(list_url).status_code == 403
    assert client.get(detail_url).status_code == 403
    assert client.post(detail_url).status_code == 403

    client.force_login(admin_user)
    assert client.get(reverse("core:config_report_detail", args=["missing"])).status_code == 404
    assert client.post(detail_url).status_code == 400


def _declared_rate_limits(view_class):
    """The limits bound by ``method_decorator`` on ``post``, as the mutation guard reads them."""
    post = view_class.__dict__["post"]
    cells = dict(zip(post.__code__.co_freevars, post.__closure__ or (), strict=True))
    return [decorator for decorator in cells["decorators"].cell_contents if isinstance(decorator, RateLimit)]


@pytest.mark.parametrize("view_class", [ConfigReportDetailView, ConfigReportReorderView])
def test_report_configuration_posts_carry_a_verifiable_rate_limit(view_class):
    limits = _declared_rate_limits(view_class)
    assert [limit.covers("POST") for limit in limits] == [True]
    assert limits[0].rate == RATELIMIT_MUTATION


@pytest.mark.parametrize(
    ("route", "args"), [("core:config_report_detail", ["example"]), ("core:config_report_reorder", [])]
)
def test_report_configuration_posts_return_429_after_sixty_requests(client, admin_user, ratelimit_enabled, route, args):
    client.force_login(admin_user)
    url = reverse(route, args=args)
    # Invalid submissions exercise the real limiter without changing the configuration.
    for _ in range(60):
        assert client.post(url, {}).status_code == 400
    assert client.post(url, {}).status_code == 429
