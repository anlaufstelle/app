import re
from html import unescape

import pytest
from django.urls import reverse

from tests._standard_text import job_text_target
from tests.test_event_edit_parallel_case_link_view import _payload, _render
from tests.test_import_views import media_root, uploaded_job  # noqa: F401 (fixtures)

pytestmark = pytest.mark.django_db


def _link(response):
    assert response.status_code == 200
    match = re.search(r'<a\b[^>]*data-testid="back-link"[^>]*>.*?</a>', response.content.decode(), re.DOTALL)
    assert match is not None
    return match[0]


def test_event_back_link_preserves_the_filter_query_of_its_origin(client, staff_user, sample_event):
    list_url = reverse("core:event_list") + "?mine=1&page=2"
    detail = reverse("core:event_detail", args=[sample_event.pk])
    client.force_login(staff_user)

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver{list_url}"))

    assert f'href="{list_url}"' in unescape(link)
    assert 'rel="noreferrer"' in link
    assert "data-contextual-back" in link


@pytest.mark.parametrize(
    "referer",
    [
        "",
        "http://example.org/events/",
        "https://testserver/events/",
        "http://testserver/no-such-page/",
        "http://testserver{detail}",
        "http://testserver{edit}",
    ],
)
def test_event_back_link_falls_back_without_a_read_only_origin(client, staff_user, sample_event, referer):
    detail = reverse("core:event_detail", args=[sample_event.pk])
    edit = reverse("core:event_update", args=[sample_event.pk])
    client.force_login(staff_user)

    link = _link(client.get(detail, HTTP_REFERER=referer.format(detail=detail, edit=edit)))

    assert f'href="{reverse("core:zeitstrom")}"' in link
    assert "data-contextual-back" not in link


def test_event_update_redirect_never_points_back_into_the_edit_form(client, staff_user, sample_event):
    client.force_login(staff_user)
    edit = reverse("core:event_update", args=[sample_event.pk])
    detail = reverse("core:event_detail", args=[sample_event.pk])
    response = client.post(edit, _payload(_render(client, sample_event)), HTTP_REFERER=f"http://testserver{edit}")
    assert response.status_code == 302 and response.url == detail

    link = _link(client.get(response.url, HTTP_REFERER=f"http://testserver{edit}"))

    assert f'href="{reverse("core:zeitstrom")}"' in link
    assert edit not in link


@pytest.mark.parametrize(
    ("route", "query"),
    [
        ("core:quick_template_episode_case", "?template=1"),
        ("core:statistics_csv_export", "?date_from=2026-01-01"),
    ],
)
def test_event_back_link_ignores_work_steps_and_downloads_as_origin(client, staff_user, sample_event, route, query):
    """GET-only steps of a write flow and downloads are not pages to return to."""
    detail = reverse("core:event_detail", args=[sample_event.pk])
    client.force_login(staff_user)

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver{reverse(route)}{query}"))

    assert f'href="{reverse("core:zeitstrom")}"' in link
    assert "data-contextual-back" not in link


@pytest.mark.parametrize("step", ["core:import_commit", "core:import_abort"])
def test_import_detail_after_the_dry_run_never_points_back_into_it(client, admin_user, uploaded_job, step):  # noqa: F811
    """After commit or abort the dry run is gone; the detail page must not return to it."""
    client.force_login(admin_user)
    client.post(
        reverse("core:import_mapping", kwargs={"pk": uploaded_job.pk}),
        {"column-0": "pseudonym", "column-1": "contact_stage", "column-2": job_text_target(uploaded_job)},
    )
    preview = reverse("core:import_preview", kwargs={"pk": uploaded_job.pk})
    assert client.get(preview).status_code == 200
    uploaded_job.refresh_from_db()
    response = client.post(
        reverse(step, kwargs={"pk": uploaded_job.pk}),
        {"preview_version": uploaded_job.updated_at.isoformat()},
        HTTP_REFERER=f"http://testserver{preview}",
    )
    assert response.status_code == 302
    assert response.url == reverse("core:import_detail", kwargs={"pk": uploaded_job.pk})

    link = _link(client.get(response.url, HTTP_REFERER=f"http://testserver{preview}"))

    assert f'href="{reverse("core:import_list")}"' in link
    assert preview not in link
    assert "data-contextual-back" not in link


def test_import_list_stays_an_accepted_origin_of_the_import_detail(client, admin_user, import_job):
    list_url = reverse("core:import_list") + "?page=2"
    client.force_login(admin_user)

    link = _link(
        client.get(reverse("core:import_detail", args=[import_job.pk]), HTTP_REFERER=f"http://testserver{list_url}")
    )

    assert f'href="{list_url}"' in unescape(link)
    assert "data-contextual-back" in link


def test_event_back_link_returns_to_the_handover_with_day_and_shift(client, staff_user, sample_event):
    """A crisis opened from the handover leads back to the same day and shift (Refs #2791)."""
    handover_url = reverse("core:handover") + "?date=2026-04-15&time_filter=all"
    detail = reverse("core:event_detail", args=[sample_event.pk])
    client.force_login(staff_user)

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver{handover_url}"))

    assert f'href="{handover_url}"' in unescape(link)
    assert "Übergabe" in unescape(link)
    assert "data-contextual-back" in link


class TestSourceBackLinkBelowAScriptPrefix:
    """The origin is resolved by its routed path when the app runs below a prefix (Refs #2036)."""

    PREFIX = "/sub"

    @pytest.fixture(autouse=True)
    def _prefix(self):
        from django.test.utils import override_script_prefix

        with override_script_prefix(self.PREFIX + "/"):
            yield

    def _back_link(self, referer, *, script_name=PREFIX):
        from django.test import RequestFactory

        from core.templatetags.nav_tags import _source_back_link

        request = RequestFactory().get("/events/00000000-0000-0000-0000-000000000001/", SCRIPT_NAME=script_name)
        request.META["HTTP_REFERER"] = referer
        return _source_back_link(request, reverse("core:zeitstrom"), "Zeitstrom")

    def test_origin_below_the_prefix_gives_the_prefixed_back_link(self):
        link = self._back_link(f"http://testserver{self.PREFIX}/events/?mine=1&page=2")

        assert link is not None
        assert link["url"] == f"{self.PREFIX}/events/?mine=1&page=2"
        assert link["contextual"] is True

    def test_fallback_origin_below_the_prefix_keeps_the_fallback_label(self):
        link = self._back_link(f"http://testserver{self.PREFIX}/timeline/")

        assert link == {
            "url": f"{self.PREFIX}/timeline/",
            "label": "Zeitstrom",
            "contextual": True,
            "suppress_referrer": True,
        }

    @pytest.mark.parametrize(
        "referer",
        [
            # Outside the mount point: not a page of this installation.
            "http://testserver/events/",
            # A sibling path that only starts with the prefix text.
            "http://testserver/subway/events/",
            # The prefix twice: the routed path /sub/events/ is no page.
            "http://testserver/sub/sub/events/",
            # Another host keeps being refused.
            "http://example.org/sub/events/",
            # A write step below the prefix stays no origin.
            "http://testserver/sub/events/00000000-0000-0000-0000-000000000001/edit/",
        ],
    )
    def test_origins_outside_the_installation_stay_refused(self, referer):
        assert self._back_link(referer) is None

    def test_without_a_prefix_the_routed_origin_is_unchanged(self):
        from django.test.utils import override_script_prefix

        with override_script_prefix("/"):
            assert self._back_link("http://testserver/events/?mine=1", script_name="")["url"] == "/events/?mine=1"
            assert self._back_link("http://testserver/sub/events/", script_name="") is None


# Refs #2991: the start page is an origin at both addresses, "/" and "/start/".
# The label is what the navigation calls the page for the signed-in role.
def _text(link):
    return unescape(re.sub(r"<[^>]+>", "", link)).strip()


@pytest.mark.parametrize(
    ("role", "label"),
    [
        ("assistant_user", "Startseite"),
        ("staff_user", "Startseite"),
        ("admin_user", "Startseite"),
        ("lead_user", "Arbeitszentrale"),
    ],
)
@pytest.mark.parametrize("start_url", ["/", "/start/"])
def test_detail_opened_from_the_start_page_returns_to_it(client, request, sample_event, role, label, start_url):
    client.force_login(request.getfixturevalue(role))
    assert client.get(start_url).status_code == 200
    detail = reverse("core:event_detail", args=[sample_event.pk])

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver{start_url}"))

    assert f'href="{start_url}"' in link
    assert _text(link) == label
    assert "data-contextual-back" in link


def test_start_page_origin_keeps_its_day_and_shift(client, staff_user, sample_event):
    start_url = reverse("core:dashboard") + "?date=2026-04-15"
    detail = reverse("core:event_detail", args=[sample_event.pk])
    client.force_login(staff_user)

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver{start_url}"))

    assert f'href="{start_url}"' in unescape(link)
    assert _text(link) == "Startseite"


def test_timeline_reached_through_the_home_redirect_is_the_origin(client, staff_user, sample_event):
    """``/`` with timeline parameters redirects; the browser then reports the timeline as origin."""
    client.force_login(staff_user)
    response = client.get("/?date=2026-04-15")
    assert response.status_code == 302
    detail = reverse("core:event_detail", args=[sample_event.pk])

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver{response.url}"))

    assert f'href="{response.url}"' in unescape(link)
    assert _text(link) == "Zeitstrom"


@pytest.mark.parametrize("query", ["?date=2026-04-15", "?time_filter=all", "?view=uebergabe"])
def test_home_with_timeline_parameters_is_no_origin(client, staff_user, sample_event, query):
    """Such an address never renders the start page, so it cannot be where the user came from."""
    detail = reverse("core:event_detail", args=[sample_event.pk])
    client.force_login(staff_user)

    link = _link(client.get(detail, HTTP_REFERER=f"http://testserver/{query}"))

    assert f'href="{reverse("core:zeitstrom")}"' in link
    assert "data-contextual-back" not in link


def test_without_a_start_page_referer_the_back_link_keeps_the_area_home(client, lead_user, sample_event):
    detail = reverse("core:event_detail", args=[sample_event.pk])
    client.force_login(lead_user)

    link = _link(client.get(detail))

    assert f'href="{reverse("core:zeitstrom")}"' in link
    assert _text(link) == "Zeitstrom"
    assert "data-contextual-back" not in link


def test_start_page_origin_label_is_translated(client, staff_user, sample_event):
    client.force_login(staff_user)
    detail = reverse("core:event_detail", args=[sample_event.pk])

    link = _link(client.get(detail, {"lang": "en"}, HTTP_REFERER="http://testserver/start/"))

    assert 'href="/start/"' in link
    assert _text(link) == "Home"
