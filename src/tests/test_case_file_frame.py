"""Case file in one column: frame, header, case data, time budget and region heads (Refs #3203).

Rendering tests per module combination, per role and per case state. They read
the page through the public view and look at the rendered tree, not at the
template source.
"""

import hashlib
import re
import uuid
from html.parser import HTMLParser
from types import SimpleNamespace

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core.models import (
    Case,
    Client,
    DocumentType,
    DocumentTypeField,
    Episode,
    Event,
    FieldGroup,
    FieldTemplate,
    LegalHold,
    OutcomeGoal,
)
from core.services.case import create_or_get_case_deletion_request

pytestmark = pytest.mark.django_db

REGIONS = (
    ("contacts", "Kontakte"),
    ("episodes", "Episoden"),
    ("goals", "Wirkungsziele"),
)


class _Node:
    def __init__(self, tag, attrs, parent):
        self.tag = tag
        self.attrs = attrs
        self.parent = parent
        self.children = []
        self.parts = []

    @property
    def text(self):
        return re.sub(r"\s+", " ", "".join(self._texts())).strip()

    def _texts(self):
        for part in self.parts:
            yield part if isinstance(part, str) else "".join(part._texts())

    def iter(self):
        for child in self.children:
            yield child
            yield from child.iter()

    def find_all(self, tag=None, **attrs):
        wanted = {key.replace("_", "-"): value for key, value in attrs.items()}
        return [
            node
            for node in self.iter()
            if (tag is None or node.tag == tag) and all(node.attrs.get(key) == value for key, value in wanted.items())
        ]

    def find(self, tag=None, **attrs):
        found = self.find_all(tag, **attrs)
        return found[0] if found else None

    def ancestors(self):
        node = self.parent
        while node is not None:
            yield node
            node = node.parent


class _Tree(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {}, None)
        self._current = self.root
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {key: value or "" for key, value in attrs}, self._current)
        self._current.children.append(node)
        self._current.parts.append(node)
        if tag not in self.VOID:
            self._current = node

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag, {key: value or "" for key, value in attrs}, self._current)
        self._current.children.append(node)
        self._current.parts.append(node)

    def handle_endtag(self, tag):
        node = self._current
        while node is not None and node.tag != tag:
            node = node.parent
        if node is not None and node.parent is not None:
            self._current = node.parent

    def handle_data(self, data):
        self._current.parts.append(data)


def _tree(html):
    return _Tree(html).root


def _page(client, user, case, **extra):
    client.force_login(user)
    response = client.get(reverse("core:case_detail", args=[case.pk]), **extra)
    assert response.status_code == 200
    return response.content.decode()


def _set_modules(settings_obj, **switches):
    for module, enabled in switches.items():
        setattr(settings_obj, f"feature_{module}", enabled)
    settings_obj.save()


def _contact(case, document_type, user, minutes=None, **extra):
    return Event.objects.create(
        facility=case.facility,
        case=case,
        client=case.client,
        document_type=document_type,
        occurred_at=timezone.now(),
        data_json={} if minutes is None else {"dauer": minutes},
        created_by=user,
        **extra,
    )


def _region(root, key):
    return root.find(id=f"case-{key}")


def _toggle(region):
    return next(node for node in region.find_all("button") if "aria-controls" in node.attrs)


def _tally(root, key):
    return root.find(id=f"case-{key}-tally")


# --- frame and region heads per module combination --------------------------

MODULE_COMBINATIONS = {
    "all_on": {},
    "episodes_off": {"episodes": False},
    "goals_off": {"goals": False},
    "episodes_and_goals_off": {"episodes": False, "goals": False},
    "time_budget_off": {"time_budget": False},
    "workitems_off": {"workitems": False},
}


@pytest.mark.parametrize("combination", MODULE_COMBINATIONS)
def test_regions_and_cards_follow_the_modules(
    client, staff_user, settings_obj, case_open, doc_type_contact, combination
):
    switches = {"time_budget": True, **MODULE_COMBINATIONS[combination]}
    _set_modules(settings_obj, **switches)
    case_open.time_budget_minutes = 60
    case_open.save(update_fields=["time_budget_minutes"])
    _contact(case_open, doc_type_contact, staff_user, minutes=20)
    expected = [key for key, _ in REGIONS if switches.get(key, True)]

    html = _page(client, staff_user, case_open)
    root = _tree(html)

    # One column: the regions stand one below the other in a fixed order.
    assert "lg:grid-cols-3" not in html and "lg:col-span-2" not in html
    present = [key for key, _ in REGIONS if _region(root, key) is not None]
    assert present == expected
    positions = [html.index(f'id="case-{key}"') for key in expected]
    assert positions == sorted(positions)
    for key, label in REGIONS:
        region = _region(root, key)
        if region is None:
            assert f"{label} ein- oder ausklappen" not in html
            continue
        toggle = _toggle(region)
        assert toggle.attrs["type"] == "button"
        assert toggle.attrs["aria-label"] == f"{label} ein- oder ausklappen"
        assert toggle.attrs["aria-expanded"] == "true"
        body = root.find(id=toggle.attrs["aria-controls"])
        assert body is not None and region in body.ancestors()
        assert toggle not in body.iter()
        assert _tally(region, key).find("h2").text == label

    summary = _tally(root, "contacts").text
    assert ("· 20 Min. erfasst" in summary) is switches["time_budget"]
    assert (root.find(data_testid="case-time-budget") is not None) is switches["time_budget"]
    assert (root.find(data_testid="case-action-task") is not None) is switches.get("workitems", True)
    assert root.find("section", aria_label="Falldaten") is not None


# --- header per role and case state -----------------------------------------

CASE_STATES = ("open", "open_hold", "closed", "closed_hold")
ROLES = ("staff_user", "lead_user", "admin_user")


@pytest.mark.parametrize("state", CASE_STATES)
@pytest.mark.parametrize("role", ROLES)
def test_header_offers_only_what_the_service_accepts(
    client, request, facility, admin_user, settings_obj, case_open, case_closed, role, state
):
    case = case_open if state.startswith("open") else case_closed
    held = state.endswith("hold")
    if held:
        LegalHold.objects.create(
            facility=facility, target_type="Case", target_id=case.pk, created_by=admin_user, reason="AZ 1"
        )
    user = request.getfixturevalue(role)
    managing = role != "staff_user"
    hold_url = reverse("core:case_legal_hold", args=[case.pk])

    html = _page(client, user, case)
    root = _tree(html)
    desktop = root.find(data_testid="case-actions-desktop")
    writable = state == "open"

    assert (desktop.find(data_testid="case-action-contact") is not None) is writable
    assert (desktop.find(data_testid="case-action-edit") is not None) is writable
    assert desktop.find(data_testid="case-action-task") is not None
    menu = root.find(id="case-overflow-desktop")
    assert (menu is not None) is not held
    if menu is not None:
        labels = [node.text for node in menu.iter() if node.tag in ("a", "button", "span") and node.text]
        expected = []
        if managing:
            expected.append("Schließen" if case.status == Case.Status.OPEN else "Wiedereröffnen")
            expected.append("Legal Hold verwalten")
        expected.append("Löschen")
        assert labels == expected
        assert (menu.find("a", href=hold_url) is not None) is managing

    status = root.find(data_testid="legal-hold-status")
    assert (status is not None) is held
    if held:
        link = status.find("a", href=hold_url)
        assert (link is not None) is managing
        if link is not None:
            assert link.text == "Verwalten"
    # The separate button above the back link is gone: the route sits in the
    # menu (twice, desktop and mobile) or in the hold notice (once).
    assert html.count(f'href="{hold_url}"') == (0 if not managing else 1 if held else 2)
    if managing:
        assert html.index(f'href="{hold_url}"') > html.index("</h1>")
    assert "Legal Hold verwalten</a>" not in html.split("</h1>")[0]

    episodes = _region(root, "episodes")
    new_episode = episodes.find("a", href=reverse("core:episode_create", kwargs={"case_pk": case.pk}))
    assert (new_episode is not None) is writable
    for key, _ in REGIONS:
        assert _toggle(_region(root, key)).attrs["aria-expanded"] == "true"


def test_new_episode_and_all_files_sit_in_the_region_heads(client, staff_user, case_open):
    root = _tree(_page(client, staff_user, case_open))

    for key, href in (
        ("contacts", f"{reverse('core:attachment_list')}?case={case_open.pk}"),
        ("episodes", reverse("core:episode_create", kwargs={"case_pk": case_open.pk})),
    ):
        region = _region(root, key)
        toggle = _toggle(region)
        body = root.find(id=toggle.attrs["aria-controls"])
        link = region.find("a", href=href)
        assert link is not None
        # Beside the toggle, never inside the collapsible body or the toggle itself.
        assert body not in link.ancestors() and toggle not in link.ancestors()
        assert toggle.parent is link.parent


def test_pending_deletion_request_keeps_badge_banner_and_menu_state(client, staff_user, facility):
    person = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.QUALIFIED, pseudonym="Q-1", created_by=staff_user
    )
    case = Case.objects.create(facility=facility, client=person, title="Fall Q", created_by=staff_user)
    create_or_get_case_deletion_request(case, staff_user, "Grund")
    html = _page(client, staff_user, case)
    root = _tree(html)

    assert root.find(data_testid="case-deletion-pending-badge").text == "Löschung beantragt"
    assert root.find(id="case-overflow-desktop").find(data_testid="case-delete-request-pending") is not None
    banner = html.index('data-testid="case-deletion-pending-banner"')
    assert html.index("</h1>") < banner < html.index('aria-label="Falldaten"')


# --- counts and short summaries ----------------------------------------------


@pytest.fixture
def time_budget_on(settings_obj):
    _set_modules(settings_obj, time_budget=True)
    return settings_obj


def test_contact_head_counts_and_sums_only_visible_contacts(
    client, staff_user, lead_user, facility, case_open, doc_type_contact, time_budget_on
):
    high = DocumentType.objects.create(facility=facility, name="Hoch", sensitivity=DocumentType.Sensitivity.HIGH)
    template = FieldTemplate.objects.create(
        facility=facility,
        name="Dauer hoch",
        field_type=FieldTemplate.FieldType.NUMBER,
        report_key="dauer_minuten",
        sensitivity="high",
    )
    DocumentTypeField.objects.create(document_type=high, field_template=template, sort_order=1)
    _contact(case_open, doc_type_contact, staff_user, minutes=20)
    Event.objects.create(
        facility=facility,
        case=case_open,
        client=case_open.client,
        document_type=high,
        occurred_at=timezone.now(),
        data_json={template.slug: 45},
        created_by=lead_user,
    )
    # A contact of the same person outside the case does not count.
    Event.objects.create(
        facility=facility,
        client=case_open.client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"dauer": 99},
    )

    staff = _tally(_tree(_page(client, staff_user, case_open)), "contacts")
    lead = _tally(_tree(_page(client, lead_user, case_open)), "contacts")

    assert staff.text == "Kontakte 1 · 20 Min. erfasst"
    assert lead.text == "Kontakte 2 · 1 Std. 5 Min. erfasst"


def test_contact_head_without_duration_field_shows_no_sum(client, staff_user, facility, case_open, time_budget_on):
    plain = DocumentType.objects.create(facility=facility, name="Notiz")
    _contact(case_open, plain, staff_user)

    assert _tally(_tree(_page(client, staff_user, case_open)), "contacts").text == "Kontakte 1"


def test_episode_head_counts_running_episodes(client, staff_user, case_open):
    today = timezone.localdate()
    Episode.objects.create(case=case_open, title="Läuft", started_at=today, created_by=staff_user)
    Episode.objects.create(case=case_open, title="Vorbei", started_at=today, ended_at=today, created_by=staff_user)
    Episode.objects.create(case=case_open, title="Gelöscht", started_at=today, created_by=staff_user, is_deleted=True)

    assert _tally(_tree(_page(client, staff_user, case_open)), "episodes").text == "Episoden 2 · 1 aktiv"


def test_goal_head_counts_reached_goals(client, staff_user, case_open):
    OutcomeGoal.objects.create(case=case_open, title="Erreicht", is_achieved=True, created_by=staff_user)
    OutcomeGoal.objects.create(case=case_open, title="Offen", created_by=staff_user)

    assert _tally(_tree(_page(client, staff_user, case_open)), "goals").text == "Wirkungsziele 2 · 1 von 2 erreicht"


def test_empty_heads_count_zero(client, staff_user, case_open, doc_type_contact, time_budget_on):
    root = _tree(_page(client, staff_user, case_open))

    assert _tally(root, "contacts").text == "Kontakte 0 · 0 Min. erfasst"
    assert _tally(root, "episodes").text == "Episoden 0 · 0 aktiv"
    assert _tally(root, "goals").text == "Wirkungsziele 0 · 0 von 0 erreicht"


def _oob(html, key):
    root = _tree(html)
    tally = _tally(root, key)
    assert tally is not None and tally.attrs.get("hx-swap-oob") == "true"
    assert len(root.find_all(id=f"case-{key}-tally")) == 1
    return tally


def test_contact_head_follows_an_assignment_and_a_removal(
    client, staff_user, case_open, doc_type_contact, time_budget_on
):
    case_open.time_budget_minutes = 20
    case_open.save(update_fields=["time_budget_minutes"])
    event = Event.objects.create(
        facility=case_open.facility,
        client=case_open.client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"dauer": 25},
        is_billable=True,
        created_by=staff_user,
    )
    client.force_login(staff_user)

    assigned = client.post(
        reverse("core:case_assign_event", args=[case_open.pk]), {"event_id": event.pk}, HTTP_HX_REQUEST="true"
    )
    assert assigned.status_code == 200
    assert _oob(assigned.content.decode(), "contacts").text == "Kontakte 1 · 25 Min. erfasst"

    removed = client.post(reverse("core:case_remove_event", args=[case_open.pk, event.pk]), HTTP_HX_REQUEST="true")
    assert removed.status_code == 200
    assert _oob(removed.content.decode(), "contacts").text == "Kontakte 0 · 0 Min. erfasst"
    for response, level, used in ((assigned, "over", "25 Min."), (removed, "under", "0 Min.")):
        card = _tree(response.content.decode()).find(id="case-time-budget")
        assert card is not None and card.attrs["hx-swap-oob"] == "true"
        assert card.find(data_budget_level=level)
        assert [node.text for node in card.find_all("dd")][1:3] == [used, used]


def test_contact_actions_refresh_the_goal_choices_without_a_reload(
    client, staff_user, case_open, outcome_goal, sample_event
):
    client.force_login(staff_user)
    assigned = client.post(
        reverse("core:case_assign_event", args=[case_open.pk]), {"event_id": sample_event.pk}, HTTP_HX_REQUEST="true"
    )
    assert assigned.status_code == 200
    root = _tree(assigned.content.decode())
    assert root.find(id="case-time-budget") is None
    goals = root.find(id="goals-section")
    assert goals is not None and goals.attrs["hx-swap-oob"] == "true"
    assert goals.find(id=f"goal-{outcome_goal.pk}-contact-form").find("option", value=str(sample_event.pk))
    Event.objects.filter(pk=sample_event.pk).update(goal=outcome_goal)
    removed = client.post(
        reverse("core:case_remove_event", args=[case_open.pk, sample_event.pk]), HTTP_HX_REQUEST="true"
    )
    assert removed.status_code == 200 and "HX-Refresh" not in removed
    goals = _tree(removed.content.decode()).find(id="goals-section")
    assert goals.attrs["hx-swap-oob"] == "true"
    assert goals.find(id=f"goal-{outcome_goal.pk}-contact-form") is None
    assert goals.find(id=f"goal-contact-{sample_event.pk}") is None


def test_goal_head_follows_a_status_change(client, staff_user, case_open):
    goal = OutcomeGoal.objects.create(case=case_open, title="Ziel", created_by=staff_user)
    OutcomeGoal.objects.create(case=case_open, title="Zweites Ziel", created_by=staff_user)
    client.force_login(staff_user)

    response = client.post(
        reverse("core:goal_toggle", kwargs={"case_pk": case_open.pk, "pk": goal.pk}),
        {"action": "achieve"},
        HTTP_HX_REQUEST="true",
    )

    assert response.status_code == 200
    html = response.content.decode()
    assert _oob(html, "goals").text == "Wirkungsziele 2 · 1 von 2 erreicht"
    # The swapped region keeps its name: the heading travels with the head.
    assert _tree(html).find(id="goals-section").attrs["aria-labelledby"] == "goals-section-heading"


def test_full_page_carries_no_out_of_band_heads(client, staff_user, case_open):
    assert "hx-swap-oob" not in _page(client, staff_user, case_open)


# --- card "Falldaten" -------------------------------------------------------


@pytest.fixture
def grouped_case(facility, client_identified, staff_user):
    doc = DocumentType.objects.create(facility=facility, name="Allgemeiner Fall", entity_type="case")
    fixed = FieldGroup.objects.create(document_type=doc, name="Gruppe A", sort_order=1, is_collapsible=False)
    collapsible = FieldGroup.objects.create(document_type=doc, name="Gruppe B", sort_order=2, is_collapsible=True)
    data = {}
    for slug, label, group, position, value in (
        ("kontaktart", "Kontaktart", None, 0, "Erstansprache"),
        ("fest", "Festes Feld", fixed, 0, "Wert fest"),
        ("klapp", "Klappfeld", collapsible, 0, "Wert klapp"),
    ):
        field = FieldTemplate.objects.create(
            facility=facility, name=label, slug=slug, field_type=FieldTemplate.FieldType.TEXT
        )
        DocumentTypeField.objects.create(
            document_type=doc, field_template=field, field_group=group, sort_order=position
        )
        data[slug] = value
    data["verwaist"] = "Altwert"
    FieldTemplate.objects.create(facility=facility, name="Verwaist", slug="verwaist", field_type="text")
    return Case.objects.create(
        facility=facility,
        client=client_identified,
        title="Fall mit Feldern",
        created_by=staff_user,
        lead_user=staff_user,
        document_type=doc,
        data_json=data,
    )


def _row_labels(card):
    return [
        node.text for node in card.iter() if node.tag in ("h2", "h3") and "basis-[150px]" in node.attrs.get("class", "")
    ]


def test_case_data_card_has_rows_for_master_data_fields_and_groups(client, admin_user, grouped_case):
    html = _page(client, admin_user, grouped_case)
    root = _tree(html)
    card = root.find("section", aria_label="Falldaten")

    assert _row_labels(card) == ["Stammdaten", "Zusatzfelder Allgemeiner Fall", "Gruppe A", "Gruppe B"]
    master = card.find("h2").parent.find("dl")
    assert [node.text for node in master.find_all("dt")] == ["Fallverantwortlich", "Erstellt am", "Erstellt von"]
    type_name = card.find_all("h2")[1].find("span")
    assert type_name.text == "Allgemeiner Fall" and "(Allgemeiner Fall)" not in card.text
    # Fixed group: plain heading. Collapsible group: its own button, open on load.
    fixed = next(node for node in card.find_all("h3") if node.text == "Gruppe A")
    assert fixed.find("button") is None
    toggle = next(node for node in card.find_all("h3") if node.text == "Gruppe B").find("button")
    assert toggle.attrs["type"] == "button" and toggle.attrs["aria-expanded"] == "true"
    values = card.find(id=toggle.attrs["aria-controls"])
    assert "Wert klapp" in values.text
    orphans = card.find(data_testid="dynamic-orphan-section")
    assert orphans is not None and "Altwert" in orphans.text
    positions = [html.index(value) for value in ("Erstansprache", "Wert fest", "Wert klapp", "Altwert")]
    assert positions == sorted(positions)
    # The existing test id stays on the case page: it now marks the additional
    # fields part of the card, with type name, groups and orphaned fields.
    sections = root.find_all(data_testid="dynamic-data-section")
    assert len(sections) == 1 and card in sections[0].ancestors()
    assert all(value in sections[0].text for value in ("Allgemeiner Fall", "Erstansprache", "Wert klapp", "Altwert"))
    assert "Stammdaten" not in sections[0].text


def test_case_data_card_names_the_closing_date_only_when_closed(client, staff_user, case_open, case_closed):
    open_card = _tree(_page(client, staff_user, case_open)).find("section", aria_label="Falldaten")
    closed_card = _tree(_page(client, staff_user, case_closed)).find("section", aria_label="Falldaten")

    assert "Geschlossen am" not in open_card.text
    assert [node.text for node in closed_card.find("dl").find_all("dt")][-1] == "Geschlossen am"


def test_case_data_card_without_values_says_so(client, staff_user, grouped_case):
    grouped_case.data_json = {}
    grouped_case.save(update_fields=["data_json"])
    card = _tree(_page(client, staff_user, grouped_case)).find("section", aria_label="Falldaten")

    assert "Keine Angaben erfasst." in card.text
    assert _row_labels(card) == ["Stammdaten", "Zusatzfelder Allgemeiner Fall"]


def test_case_data_card_hides_a_type_the_role_may_not_see(client, staff_user, grouped_case):
    DocumentType.objects.filter(pk=grouped_case.document_type_id).update(sensitivity=DocumentType.Sensitivity.HIGH)
    card = _tree(_page(client, staff_user, grouped_case)).find("section", aria_label="Falldaten")

    assert _row_labels(card) == ["Stammdaten"]
    assert "Allgemeiner Fall" not in card.text and "Erstansprache" not in card.text


def _stub_context(display=None):
    attachment = uuid.UUID("00000000-0000-0000-0000-000000000001")
    entry = {
        "attachment_id": attachment,
        "original_filename": "bescheid.pdf",
        "file_size_display": "1 KB",
        "download_url": "/download/1/",
        "prior_versions": [{"original_filename": "alt.pdf", "file_size_display": "1 KB", "download_url": "/d/0/"}],
    }

    def field(label, value, **extra):
        return {"label": label, "value": value, "restricted": False, "is_sensitive": False, **extra}

    free = [
        field("Kontaktart", "Erstansprache"),
        field("Leer", None),
        field("Datei", None, is_file=True, entries=[entry]),
    ]
    fixed = [field("Fest", "Wert fest", is_sensitive=True)]
    folded = [field("Klapp", "[Eingeschränkt]", restricted=True)]
    blocks = [
        {"group": None, "fields": free},
        {"group": SimpleNamespace(pk=1, name="Gruppe A", is_collapsible=False), "fields": fixed},
        {"group": SimpleNamespace(pk=2, name="Gruppe B", is_collapsible=True), "fields": folded},
    ]
    context = {
        "dynamic_document_type": SimpleNamespace(name="Allgemeiner Fall"),
        "dynamic_fields": free + fixed + folded,
        "dynamic_field_blocks": blocks,
        "dynamic_orphan_fields": [field("Alt", "Altwert"), field("Altdatei", None, is_file=True, entries=[entry])],
        "user": SimpleNamespace(is_lead_or_admin=True),
    }
    if display:
        context["dynamic_display"] = display
    return context


# Rendered output of the shared partial without the display parameter, as its
# other users get it. Refs #3680: each value directly follows the opening tag
# of its element; before that, the whitespace of the template was displayed.
_SHARED_PARTIAL_SHA256 = "2236b7c356219eb0e406be64862dfb454904a290a6cd7f204212f7de7a1b3959"


def test_shared_partial_renders_byte_equal_without_the_parameter():
    html = render_to_string("core/partials/dynamic_data_display.html", _stub_context())

    assert 'data-testid="dynamic-data-section"' in html and "(Allgemeiner Fall)" in html
    assert hashlib.sha256(html.encode()).hexdigest() == _SHARED_PARTIAL_SHA256, (
        "The output of the shared partial without the display parameter differs from the pinned one."
    )


def test_row_display_keeps_file_fields_orphans_and_restricted_values():
    html = render_to_string("core/partials/dynamic_data_display.html", _stub_context(display="rows"))
    root = _tree(html)

    assert len(root.find_all(data_testid="dynamic-data-section")) == 1
    assert "(Allgemeiner Fall)" not in html
    assert len(root.find_all(data_testid="dynamic-attachment-list")) == 1
    assert root.find(data_testid="dynamic-attachment-prior-versions") is not None
    assert root.find(data_testid="dynamic-orphan-attachment-list") is not None
    assert len(root.find_all(data_testid="owner-attachment-purge-link")) == 2
    assert "[Eingeschränkt]" in html and "Altwert" in html


def test_person_file_keeps_its_own_card(client, admin_user, facility, staff_user):
    doc = DocumentType.objects.create(facility=facility, name="Personentyp", entity_type="client")
    field = FieldTemplate.objects.create(facility=facility, name="Merkmal", slug="merkmal", field_type="text")
    DocumentTypeField.objects.create(document_type=doc, field_template=field, sort_order=0)
    person = Client.objects.create(
        facility=facility, pseudonym="P-1", document_type=doc, data_json={"merkmal": "X"}, created_by=staff_user
    )
    client.force_login(admin_user)
    html = client.get(reverse("core:client_detail", args=[person.pk])).content.decode()
    root = _tree(html)

    section = root.find(data_testid="dynamic-data-section")
    assert section is not None and "(Personentyp)" in section.text
    assert root.find("section", aria_label="Falldaten") is None


# --- time budget card -------------------------------------------------------


@pytest.mark.parametrize(
    ("used", "level", "label", "bar"),
    (
        (79, "under", "Budget verfügbar", "accent-accent"),
        (80, "near", "Fast aufgebraucht", "accent-amber-600"),
        (100, "near", "Fast aufgebraucht", "accent-amber-600"),
        (101, "over", "Überschritten", "accent-ban"),
    ),
)
def test_budget_card_names_the_same_level_as_the_case_list(
    client, staff_user, case_open, doc_type_contact, time_budget_on, used, level, label, bar
):
    case_open.time_budget_minutes = 100
    case_open.save(update_fields=["time_budget_minutes"])
    _contact(case_open, doc_type_contact, staff_user, minutes=used)

    card = _tree(_page(client, staff_user, case_open)).find(data_testid="case-time-budget")
    listing = client.get(reverse("core:case_list")).content.decode()

    pill = card.find(data_budget_level=level)
    assert pill is not None and pill.text == label
    assert len([node for node in card.iter() if "data-budget-level" in node.attrs]) == 1
    assert f'data-budget-level="{level}"' in listing
    # The pill stands first in the card body, above the values.
    assert card.find("dl") not in pill.ancestors()
    assert list(card.iter()).index(pill) < list(card.iter()).index(card.find("dl"))
    assert bar in card.find("progress").attrs["class"]
    assert ("Das Zeitbudget ist überschritten." in card.text) is (level == "over")


def test_budget_card_without_duration_field_names_no_level(client, staff_user, facility, case_open, time_budget_on):
    case_open.time_budget_minutes = 30
    case_open.save(update_fields=["time_budget_minutes"])
    _contact(case_open, DocumentType.objects.create(facility=facility, name="Notiz"), staff_user)

    card = _tree(_page(client, staff_user, case_open)).find(data_testid="case-time-budget")

    assert "Für die sichtbaren Kontakttypen ist kein Zeitdauerfeld verfügbar." in card.text
    assert not [node for node in card.iter() if "data-budget-level" in node.attrs]
