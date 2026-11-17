"""Bulk controls survive default/custom rows and HTMX replacement without nested forms."""

from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core.models import PersonalListColumns

pytestmark = pytest.mark.django_db


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.form = None
        self.in_link = False
        self.items = []
        self.forms = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            assert self.form is None, "Bulk forms must be siblings of filtering and saved-selection forms"
            self.form = attrs
            self.forms.append(attrs)
        elif tag == "a":
            self.in_link = True
        elif tag == "input" and attrs.get("name") == "selected":
            assert not self.in_link, "Selecting a row must not navigate"
            self.items.append(attrs)

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        elif tag == "a":
            self.in_link = False


@pytest.mark.parametrize(
    "kind,route,fixture,key",
    [
        ("clients", "client_list", "client_identified", "pseudonym"),
        ("events", "event_list", "sample_event", "occurred_at"),
        ("cases", "case_list", "case_open", "title"),
    ],
)
@pytest.mark.parametrize("customized", [False, True])
@pytest.mark.parametrize("htmx", [False, True])
def test_visible_rows_have_external_post_selection_controls(
    client, request, staff_user, kind, route, fixture, key, customized, htmx
):
    target = request.getfixturevalue(fixture)
    if customized:
        PersonalListColumns.objects.create(
            facility=staff_user.facility, owner=staff_user, list_kind=kind, columns=["own:base:" + key]
        )
    client.force_login(staff_user)
    response = client.get(reverse("core:" + route), headers={"HX-Request": "true"} if htmx else {})
    assert response.status_code == 200
    controls = Controls(response.content.decode())
    form_id = "bulk-" + kind + "-form"
    bulk_form = next(form for form in controls.forms if form.get("id") == form_id)
    assert bulk_form["method"] == "post"
    assert bulk_form["action"] == reverse("core:list_bulk_review", kwargs={"list_kind": kind})
    assert controls.items and any(item["value"] == str(target.pk) for item in controls.items)
    assert all(item["form"] == form_id for item in controls.items)
    assert len({item["id"] for item in controls.items}) == len(controls.items)


def test_reason_field_uses_the_shared_full_width_input_style(staff_user):
    from core.forms.list_bulk import ListBulkConfirmForm
    from core.forms.widgets import INPUT_CSS

    form = ListBulkConfirmForm(facility=staff_user.facility, needs_reason=True)
    assert form.fields["reason"].widget.attrs["class"] == INPUT_CSS
    assert form.fields["reason"].widget.attrs["rows"] == 3
