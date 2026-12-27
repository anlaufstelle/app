"""URL field entry, protected storage and detail views (#2856)."""

import csv
from html import escape
from html.parser import HTMLParser

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.forms.dynamic import DynamicDataForm
from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate
from core.packages.loader import load_package
from core.packages.schema import PackageValidationError, parse_package
from core.services.dynamic_data import validate_data_json
from core.services.events import create_event
from core.services.file_vault import is_encrypted_value
from core.services.system.export import export_events_csv

URL = 'https://external.example/a?x=1&y="quoted"'
LEGACY_VALUE = "javascript:legacy()"
MULTILINE = "Erste Zeile\n    eingerückte Zeile\n\nletzte Zeile"
LINK_HINT = " (öffnet in neuem Tab)"


class _ShownWhitespace(HTMLParser):
    """Text of each element that shows its whitespace, as the browser displays it.

    ``pair`` stands for the field of the offline view: the matching ``x-if``
    branch counts with its first element only, ``x-text`` yields the value.
    """

    def __init__(self, html, pair=None):
        super().__init__()
        self.pair = pair or {}
        self.texts = []
        self.open = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if not self.open:
            if "whitespace-pre" not in (attrs.get("class") or ""):
                return
            self.texts.append("")
        has_link = bool(self.pair.get("link_href"))
        inactive = {"pair.link_href": not has_link, "!pair.link_href": has_link}.get(attrs.get("x-if"), False)
        self.open.append((tag, inactive))
        if attrs.get("x-text") == "pair.value_fmt":
            self.handle_data(self.pair["value_fmt"])

    def handle_endtag(self, tag):
        if self.open:
            self.open.pop()

    def handle_data(self, data):
        if self.open and self.open[-1][0] != "template" and not any(inactive for _, inactive in self.open):
            self.texts[-1] += data


@pytest.fixture
def make_link_type(facility):
    def make(entity_type, field_type="link", **field_settings):
        document_type = DocumentType.objects.create(facility=facility, name="Externe Quelle", entity_type=entity_type)
        field = FieldTemplate.objects.create(
            facility=facility, name="Bezugsseite", field_type=field_type, **field_settings
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=field)
        return document_type, field

    return make


@pytest.fixture
def make_record(facility, admin_user, client_identified):
    def make(kind, document_type, data_json):
        params = {
            "facility": facility,
            "document_type": document_type,
            "data_json": data_json,
            "created_by": admin_user,
        }
        if kind == "client":
            return Client.objects.create(pseudonym="Link-Test", **params)
        if kind == "case":
            return Case.objects.create(client=client_identified, title="Link-Test", **params)
        return Event.objects.create(occurred_at=timezone.now(), **params)

    return make


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["client", "case", "event"])
def test_detail_links_valid_values_and_escapes_invalid_legacy_data(
    kind, client, admin_user, make_link_type, make_record
):
    document_type, field = make_link_type(kind)
    record = make_record(kind, document_type, {field.slug: URL})

    client.force_login(admin_user)
    detail_url = reverse(f"core:{kind}_detail", kwargs={"pk": record.pk})
    response = client.get(detail_url)
    assert response.status_code == 200
    html = response.content.decode()
    assert f'href="{escape(URL)}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer"' in html
    assert "öffnet in neuem Tab" in html

    record.data_json = {field.slug: LEGACY_VALUE}
    record.save(update_fields=["data_json"])
    html = client.get(detail_url).content.decode()
    assert LEGACY_VALUE in html
    assert f'href="{LEGACY_VALUE}"' not in html


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["client", "case", "event"])
@pytest.mark.parametrize(
    ("field_type", "value", "shown"),
    [("link", URL, URL + LINK_HINT), ("textarea", MULTILINE, MULTILINE)],
    ids=["link", "multiline"],
)
def test_detail_shows_values_without_surrounding_whitespace(
    kind, field_type, value, shown, client, admin_user, make_link_type, make_record
):
    document_type, field = make_link_type(kind, field_type=field_type)
    record = make_record(kind, document_type, {field.slug: value})
    client.force_login(admin_user)
    html = client.get(reverse(f"core:{kind}_detail", kwargs={"pk": record.pk})).content.decode()
    assert [text for text in _ShownWhitespace(html).texts if value in text] == [shown]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("pair", "shown"),
    [
        ({"value_fmt": URL, "link_href": URL}, URL + LINK_HINT),
        ({"value_fmt": MULTILINE, "link_href": ""}, MULTILINE),
    ],
    ids=["link", "multiline"],
)
def test_offline_view_shows_values_without_surrounding_whitespace(pair, shown, client, admin_user, client_identified):
    client.force_login(admin_user)
    response = client.get(reverse("core:offline_client_detail", kwargs={"pk": client_identified.pk}))
    assert response.status_code == 200
    texts = _ShownWhitespace(response.content.decode(), pair).texts
    assert [text for text in texts if pair["value_fmt"] in text] == [shown]


@pytest.mark.django_db
def test_link_form_required_and_service_validates_value_type(facility, make_link_type):
    document_type, field = make_link_type("event", is_required=True, default_value=URL)
    form = DynamicDataForm(document_type=document_type, facility=facility)
    assert form.fields[field.slug].initial == URL
    assert 'type="url"' in str(form[field.slug])
    assert not DynamicDataForm({}, document_type=document_type, facility=facility).is_valid()
    submitted = DynamicDataForm({field.slug: URL}, document_type=document_type, facility=facility)
    assert submitted.is_valid(), submitted.errors
    assert submitted.cleaned_data[field.slug] == URL
    assert validate_data_json(document_type, {field.slug: URL}) == {field.slug: URL}
    for bad_value in (LEGACY_VALUE, ["https://example.org"], {"__encrypted__": True, "value": "fake"}):
        with pytest.raises(ValidationError) as error:
            validate_data_json(document_type, {field.slug: bad_value})
        assert list(error.value.message_dict) == [field.slug]


@pytest.mark.django_db
def test_encrypted_link_is_visible_only_to_authorized_role(
    client, admin_user, staff_user, client_identified, facility, make_link_type
):
    document_type, field = make_link_type("event", is_encrypted=True, sensitivity=DocumentType.Sensitivity.HIGH)
    event = create_event(
        facility=facility,
        user=admin_user,
        client=client_identified,
        document_type=document_type,
        occurred_at=timezone.now(),
        data_json={field.slug: URL},
    )
    event.refresh_from_db()
    assert is_encrypted_value(event.data_json[field.slug])
    assert validate_data_json(document_type, event.data_json, old_data=event.data_json) == event.data_json
    with pytest.raises(ValidationError):
        validate_data_json(document_type, event.data_json)
    detail_url = reverse("core:event_detail", kwargs={"pk": event.pk})
    client.force_login(staff_user)
    assert "external.example" not in client.get(detail_url).content.decode()
    client.force_login(admin_user)
    assert f'href="{escape(URL)}"' in client.get(detail_url).content.decode()


@pytest.mark.django_db
def test_link_package_defaults_and_csv_round_trip(facility, admin_user, client_identified):
    template = {"slug": "website", "name": "Webseite", "field_type": "link", "default_value": LEGACY_VALUE}
    payload = {
        "schema_version": 1,
        "field_templates": [template],
        "document_types": [{"slug": "verweise", "name": "Verweise", "field_refs": [{"template_slug": "website"}]}],
    }
    with pytest.raises(PackageValidationError, match=r"field_templates\[0\]\.default_value"):
        parse_package(payload)
    template["default_value"] = URL
    report = load_package(facility, parse_package(payload))
    assert report.errors == []
    document_type = DocumentType.objects.get(facility=facility, slug="verweise")
    field = FieldTemplate.objects.get(facility=facility, slug="website")
    assert field.get_default_initial() == URL
    now = timezone.now()
    create_event(
        facility=facility,
        user=admin_user,
        client=client_identified,
        document_type=document_type,
        occurred_at=now,
        data_json={field.slug: URL},
    )
    date = timezone.localdate(now)
    rows = list(csv.reader(export_events_csv(facility, date, date, user=admin_user)))
    assert rows[2][rows[1].index("Webseite")] == URL
