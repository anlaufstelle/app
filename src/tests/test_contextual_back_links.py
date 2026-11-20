import re
from html import unescape

import pytest
from django.urls import reverse

from tests.test_event_edit_parallel_case_link_view import _payload, _render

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
