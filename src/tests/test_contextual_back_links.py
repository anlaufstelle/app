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
