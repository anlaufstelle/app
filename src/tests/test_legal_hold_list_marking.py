"""Legal hold marking in lists, trash and the privacy pages (Refs #3169).

Every place shows the shared text status for direct and inherited holds,
never the reason or the record the hold is inherited from, and offers no
action that the service refuses under the hold.
"""

import re
from datetime import timedelta
from html.parser import HTMLParser

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, Case, Client, Event, LegalHold, PersonalListColumns, WorkItem
from core.services.dashboard import log_activity

pytestmark = pytest.mark.django_db

EXPECTED = "Aufbewahrungssperre (Legal Hold) · Schreibgeschützt"
SECRET = "hold-reason-3169-secret"
MARKER = 'data-testid="legal-hold-status"'


def markers(content):
    """Text of every compact marker, whitespace normalised."""
    return [" ".join(text.split()) for text in re.findall(r'data-testid="legal-hold-status"[^>]*>([^<]*)<', content)]


def hold(facility, user, target, target_type=None):
    return LegalHold.objects.create(
        facility=facility,
        target_type=target_type or type(target).__name__,
        target_id=target.pk,
        created_by=user,
        reason=SECRET,
        expires_at=timezone.localdate(),
    )


def get(client, user, url, **extra):
    client.force_login(user)
    response = client.get(url, **extra)
    assert response.status_code == 200
    content = response.content.decode()
    assert SECRET not in content
    return content


@pytest.fixture
def other_client(facility, staff_user):
    return Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Ohne-Sperre-01",
        created_by=staff_user,
    )


def _target(kind, client_identified, case_event):
    return {"Client": client_identified, "Case": case_event.case, "Event": case_event}[kind]


# --- Personenliste ---------------------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
@pytest.mark.parametrize("customized", [False, True])
def test_client_list_marks_direct_and_inherited_holds(
    client, request, facility, admin_user, client_identified, case_event, other_client, kind, role, customized
):
    user = request.getfixturevalue(role)
    if customized:
        PersonalListColumns.objects.create(
            facility=facility, owner=user, list_kind="clients", columns=["own:base:pseudonym"]
        )
    url = reverse("core:client_list")
    assert markers(get(client, user, url)) == []

    held = hold(facility, admin_user, _target(kind, client_identified, case_event))
    content = get(client, user, url, HTTP_HX_REQUEST="true")
    assert markers(content) == [EXPECTED]
    assert other_client.pseudonym in content

    LegalHold.objects.filter(pk=held.pk).update(expires_at=timezone.localdate() - timedelta(days=1))
    assert markers(get(client, user, url)) == []


# --- Personen-Papierkorb ----------------------------------------------------


def _trash_actions(client_obj):
    return (
        reverse("core:client_restore", kwargs={"pk": client_obj.pk}),
        reverse("core:client_anonymize", kwargs={"pk": client_obj.pk}),
    )


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
def test_client_trash_marks_holds_and_hides_refused_actions(
    client, facility, admin_user, staff_user, client_trashed, doc_type_contact, kind
):
    unheld = Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Trash-02",
        created_by=staff_user,
        is_deleted=True,
        deleted_at=timezone.now(),
    )
    target = {
        "Client": client_trashed,
        "Case": Case.objects.create(facility=facility, client=client_trashed, title="F", created_by=staff_user),
        "Event": Event.objects.create(
            facility=facility, client=client_trashed, document_type=doc_type_contact, occurred_at=timezone.now()
        ),
    }[kind]
    url = reverse("core:client_trash")
    before = get(client, admin_user, url)
    assert markers(before) == []
    assert all(action in before for action in (*_trash_actions(client_trashed), *_trash_actions(unheld)))

    hold(facility, admin_user, target)
    content = get(client, admin_user, url)
    assert markers(content) == [EXPECTED]
    assert all(action not in content for action in _trash_actions(client_trashed))
    assert all(action in content for action in _trash_actions(unheld))


def test_client_trash_hides_unmerge_while_either_person_is_held(
    client, facility, admin_user, staff_user, client_identified
):
    tombstone = Client.objects.create(
        facility=facility,
        contact_stage=Client.ContactStage.IDENTIFIED,
        pseudonym="Zusammengefuehrt-01",
        created_by=staff_user,
        is_deleted=True,
        deleted_at=timezone.now(),
        merged_into=client_identified,
    )
    unmerge = reverse("core:client_unmerge", kwargs={"pk": tombstone.pk})
    anonymize = reverse("core:client_anonymize", kwargs={"pk": tombstone.pk})
    url = reverse("core:client_trash")
    before = get(client, admin_user, url)
    assert unmerge in before and anonymize in before

    held = hold(facility, admin_user, client_identified)
    content = get(client, admin_user, url)
    # The kept person named in the row carries the status; it explains the missing undo.
    assert markers(content) == [EXPECTED]
    assert unmerge not in content
    assert anonymize in content

    LegalHold.objects.filter(pk=held.pk).update(dismissed_at=timezone.now())
    assert markers(get(client, admin_user, url)) == []
    hold(facility, admin_user, tombstone)
    content = get(client, admin_user, url)
    assert markers(content) == [EXPECTED]
    assert unmerge not in content and anonymize not in content


@pytest.mark.parametrize("role", ["lead_user", "staff_user"])
def test_client_trash_stays_closed_to_other_roles(client, request, facility, admin_user, client_trashed, role):
    hold(facility, admin_user, client_trashed)
    client.force_login(request.getfixturevalue(role))
    assert client.get(reverse("core:client_trash")).status_code == 403


# --- Betroffenenrechte ------------------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["lead_user", "admin_user"])
def test_privacy_list_marks_holds(client, request, facility, admin_user, client_identified, case_event, kind, role):
    Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Test-Ohne", created_by=admin_user
    )
    user = request.getfixturevalue(role)
    url = reverse("core:privacy_clients") + "?q=Test"
    content = get(client, user, url)
    assert markers(content) == []
    assert "Test-Ohne" in content

    hold(facility, admin_user, _target(kind, client_identified, case_event))
    assert markers(get(client, user, url)) == [EXPECTED]


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["lead_user", "admin_user"])
def test_privacy_detail_marks_active_person(
    client, request, facility, admin_user, client_identified, case_event, kind, role
):
    user = request.getfixturevalue(role)
    url = reverse("core:privacy_client_detail", kwargs={"pk": client_identified.pk})
    assert MARKER not in get(client, user, url)

    held = hold(facility, admin_user, _target(kind, client_identified, case_event))
    content = get(client, user, url)
    assert MARKER in content
    assert "Aufbewahrungssperre (Legal Hold)" in content and "Schreibgeschützt" in content
    # Requests stay possible; their decision checks the hold (documented rule).
    assert reverse("core:client_delete_request", kwargs={"pk": client_identified.pk}) in content
    assert reverse("core:rectification_create", kwargs={"pk": client_identified.pk}) in content

    LegalHold.objects.filter(pk=held.pk).update(dismissed_at=timezone.now())
    assert MARKER not in get(client, user, url)


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
def test_privacy_detail_hides_trash_actions_under_hold(
    client, facility, admin_user, staff_user, client_trashed, doc_type_contact, kind
):
    url = reverse("core:privacy_client_detail", kwargs={"pk": client_trashed.pk})
    before = get(client, admin_user, url)
    assert all(action in before for action in _trash_actions(client_trashed))
    target = {
        "Client": client_trashed,
        "Case": Case.objects.create(facility=facility, client=client_trashed, title="F", created_by=staff_user),
        "Event": Event.objects.create(
            facility=facility, client=client_trashed, document_type=doc_type_contact, occurred_at=timezone.now()
        ),
    }[kind]
    hold(facility, admin_user, target)
    content = get(client, admin_user, url)
    assert MARKER in content
    assert all(action not in content for action in _trash_actions(client_trashed))


# --- Fallliste und Fall-Papierkorb ------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["staff_user", "lead_user"])
@pytest.mark.parametrize("customized", [False, True])
def test_case_list_shows_the_shared_text_status(
    client, request, facility, admin_user, staff_user, client_identified, case_event, kind, role, customized
):
    user = request.getfixturevalue(role)
    other = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Andere-01", created_by=staff_user
    )
    Case.objects.create(facility=facility, client=other, title="Fall ohne Sperre", created_by=staff_user)
    if customized:
        PersonalListColumns.objects.create(
            facility=facility, owner=user, list_kind="cases", columns=["own:base:status"]
        )
    url = reverse("core:case_list")
    assert markers(get(client, user, url)) == []

    hold(facility, admin_user, _target(kind, client_identified, case_event))
    content = get(client, user, url, HTTP_HX_REQUEST="true")
    # Desktop row and mobile card of the held case; the other case stays unmarked.
    assert markers(content) == [EXPECTED] * (1 if customized else 2)
    assert ">Legal Hold</span>" not in content
    assert "Fall ohne Sperre" in content


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
def test_case_trash_marks_holds_and_hides_refused_actions(
    client, facility, admin_user, staff_user, case_trashed, doc_type_contact, kind
):
    other = Client.objects.create(
        facility=facility, contact_stage=Client.ContactStage.IDENTIFIED, pseudonym="Andere-02", created_by=staff_user
    )
    unheld = Case.objects.create(
        facility=facility,
        client=other,
        title="Anderer Fall",
        created_by=staff_user,
        is_deleted=True,
        deleted_at=timezone.now(),
    )

    def actions(case):
        return (
            reverse("core:case_restore", kwargs={"pk": case.pk}),
            reverse("core:case_anonymize", kwargs={"pk": case.pk}),
        )

    url = reverse("core:case_trash")
    before = get(client, admin_user, url)
    assert markers(before) == []
    assert all(action in before for action in (*actions(case_trashed), *actions(unheld)))
    target = {
        "Client": case_trashed.client,
        "Case": case_trashed,
        "Event": Event.objects.create(
            facility=facility,
            client=case_trashed.client,
            case=case_trashed,
            document_type=doc_type_contact,
            occurred_at=timezone.now(),
        ),
    }[kind]
    hold(facility, admin_user, target)
    content = get(client, admin_user, url)
    assert markers(content) == [EXPECTED]
    assert all(action not in content for action in actions(case_trashed))
    assert all(action in content for action in actions(unheld))


# --- Kontaktliste -----------------------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
def test_event_list_marks_direct_and_inherited_holds(
    client,
    request,
    facility,
    admin_user,
    staff_user,
    client_identified,
    case_event,
    other_client,
    doc_type_contact,
    kind,
    role,
):
    Event.objects.create(
        facility=facility,
        client=other_client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    user = request.getfixturevalue(role)
    url = reverse("core:event_list")
    assert markers(get(client, user, url)) == []

    hold(facility, admin_user, _target(kind, client_identified, case_event))
    assert markers(get(client, user, url, HTTP_HX_REQUEST="true")) == [EXPECTED]


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
@pytest.mark.parametrize("linked", [["own:base:id"], []], ids=["linked-id", "open-action"])
def test_event_list_custom_columns_mark_holds_whatever_the_links(
    client,
    request,
    facility,
    admin_user,
    staff_user,
    client_identified,
    case_event,
    other_client,
    doc_type_contact,
    kind,
    role,
    linked,
):
    """Refs #3318: a linked ID drops the open action, never the hold status of the row."""
    free = Event.objects.create(
        facility=facility,
        client=other_client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    user = request.getfixturevalue(role)
    PersonalListColumns.objects.create(
        facility=facility,
        owner=user,
        list_kind="events",
        columns=["own:base:id", "own:base:document_type"],
        layout={"linked_columns": linked},
    )
    url = reverse("core:event_list")
    assert markers(get(client, user, url)) == []

    hold(facility, admin_user, _target(kind, client_identified, case_event))
    for extra in ({}, {"HTTP_HX_REQUEST": "true"}):
        content = get(client, user, url, **extra)
        assert markers(content) == [EXPECTED]
        rows = re.findall(r'<tr\b[^>]*data-pk="([^"]+)"[^>]*>(.*?)</tr>', content, re.S)
        assert {pk for pk, row in rows if MARKER in row} == {str(case_event.pk)}
        assert str(free.pk) in {pk for pk, _ in rows}


class _BulkSelection(HTMLParser):
    """``(type, name, value)`` of the bulk selection inputs (``input[data-list-bulk-item]``) per data row and cell.

    Every ``<td>`` start tag of a ``tr[data-pk]`` opens a cell, closed or not, just as the label
    comparison counts cells; an input belongs to the cell opened last. Inputs outside such a cell
    are kept in ``stray``.
    """

    def __init__(self, markup):
        super().__init__()
        self.rows, self.stray = {}, []
        self.row = self.cell = None
        self.feed(markup)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "tr":
            self.row = self.cell = None
            if "data-pk" in attributes:
                assert attributes["data-pk"] not in self.rows, attributes["data-pk"]
                self.row = self.rows[attributes["data-pk"]] = []
        elif tag in ("td", "th"):
            self.cell = None
            if tag == "td" and self.row is not None:
                self.cell = []
                self.row.append(self.cell)
        elif tag == "input" and "data-list-bulk-item" in attributes:
            selection = tuple(attributes.get(key) for key in ("type", "name", "value"))
            (self.stray if self.cell is None else self.cell).append(selection)

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "tr":
            self.row = self.cell = None


def _table_heads_and_rows(content):
    """Header labels and, per data row, two lists with one entry per ``<td>`` start tag.

    The first holds the cell's ``data-label`` (``None`` without one), the second the ``(type, name,
    value)`` of the bulk selection inputs inside the cell.
    """
    (table,) = re.findall(r'<table aria-label="[^"]*" class="[^"]*event-feed-table[^"]*">(.*?)</table>', content, re.S)
    head, body = table.split("</thead>")
    heads = [" ".join(re.sub(r"<[^>]+>", " ", th).split()) for th in re.findall(r"<th\b.*?</th>", head, re.S)]
    labels = {
        pk: [
            (re.findall(r'\bdata-label="([^"]*)"', attributes) or [None])[0]
            for attributes in re.findall(r"<td\b([^>]*)>", row)
        ]
        for pk, row in re.findall(r'<tr\b[^>]*data-pk="([^"]+)"[^>]*>(.*?)</tr>', body, re.S)
    }
    selection = _BulkSelection(body)
    assert selection.stray == [], f"bulk selection outside a data cell: {selection.stray}"
    assert set(selection.rows) == set(labels)
    return heads, {pk: (cells, selection.rows[pk]) for pk, cells in labels.items()}


CHECKBOX = '<input id="bulk-events-7-row" type="checkbox" name="selected" value="7" form="f" data-list-bulk-item>'


def _one_row_table(select_cell):
    """An event feed table whose single data row, event 7, starts with ``select_cell``."""
    return (
        '<table aria-label="Ereignisse" class="w-full event-feed-table"><thead><tr><th scope="col">Auswahl</th>'
        '<th scope="col">ID</th><th scope="col">Dokumentationstyp</th></tr></thead><tbody><tr data-pk="7">'
        f'{select_cell}<td data-label="ID">7</td><td data-label="Dokumentationstyp">Kontakt</td></tr></tbody></table>'
    )


@pytest.mark.parametrize(
    ("select_cell", "expected"),
    [
        pytest.param(
            f'<td class="block"><label for="bulk-events-7-row">{CHECKBOX}</label></td>',
            ([None, "ID", "Dokumentationstyp"], [[("checkbox", "selected", "7")], [], []]),
            id="selection-cell",
        ),
        # A second start tag adds a column, so every later cell sits under the wrong heading.
        pytest.param(
            f"<td><td>{CHECKBOX}</td>",
            ([None, None, "ID", "Dokumentationstyp"], [[], [("checkbox", "selected", "7")], [], []]),
            id="two-start-tags",
        ),
    ],
)
def test_table_rows_have_one_cell_per_start_tag(select_cell, expected):
    """Refs #3318: the column check sees every ``<td>`` start tag, even one that is never closed."""
    heads, rows = _table_heads_and_rows(_one_row_table(select_cell))
    assert heads == ["Auswahl", "ID", "Dokumentationstyp"]
    assert rows == {"7": expected}


@pytest.mark.parametrize(
    ("attribute", "replacement", "reading"),
    [
        ('type="checkbox"', 'type="hidden"', ("hidden", "selected", "7")),
        (' type="checkbox"', "", (None, "selected", "7")),
        ('name="selected"', 'name="other"', ("checkbox", "other", "7")),
        (' name="selected"', "", ("checkbox", None, "7")),
    ],
)
def test_table_rows_read_type_and_name_of_the_selection(attribute, replacement, reading):
    """Refs #3318: a selection input reads like the row checkbox only as a checkbox named ``selected``."""
    _, rows = _table_heads_and_rows(_one_row_table(f"<td>{CHECKBOX.replace(attribute, replacement)}</td>"))
    assert rows == {"7": ([None, "ID", "Dokumentationstyp"], [[reading], [], []])}


def test_table_rows_reject_a_selection_outside_the_cells():
    with pytest.raises(AssertionError, match="bulk selection outside a data cell"):
        _table_heads_and_rows(_one_row_table(f"{CHECKBOX}<td></td>"))


@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
@pytest.mark.parametrize("held", [False, True], ids=["free", "held"])
def test_event_list_linked_id_columns_keep_head_and_data_cells_paired(
    client, request, facility, admin_user, staff_user, case_event, other_client, doc_type_contact, role, held
):
    """Refs #3318: with a linked ID every data cell, the hold column included, sits under its own heading.

    Only staff and above select events for bulk actions; their selection column comes first.
    """
    free = Event.objects.create(
        facility=facility,
        client=other_client,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        created_by=staff_user,
    )
    user = request.getfixturevalue(role)
    PersonalListColumns.objects.create(
        facility=facility,
        owner=user,
        list_kind="events",
        columns=["own:base:id", "own:base:document_type"],
        layout={"linked_columns": ["own:base:id"]},
    )
    if held:
        hold(facility, admin_user, case_event)
    for extra in ({}, {"HTTP_HX_REQUEST": "true"}):
        heads, rows = _table_heads_and_rows(get(client, user, reverse("core:event_list"), **extra))
        assert set(rows) == {str(case_event.pk), str(free.pk)}
        selects = role == "staff_user"
        columns = ["ID", "Dokumentationstyp", *(["Aktionen"] if held else [])]
        assert heads == [*(["Auswahl"] if selects else []), *columns]
        for pk, (labels, checkboxes) in rows.items():
            assert labels == [*([None] if selects else []), *columns], pk
            # The unlabelled cell holds the row's own selection checkbox; no other cell or role gets one.
            own = [("checkbox", "selected", pk)]
            assert checkboxes == [*([own] if selects else []), *([] for _ in columns)], pk


# --- Aufgaben-Eingang -------------------------------------------------------


@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
def test_inbox_marks_person_holds_and_hides_status_buttons(
    client, request, facility, admin_user, staff_user, client_identified, sample_workitem, other_client, role
):
    user = request.getfixturevalue(role)
    unheld = WorkItem.objects.create(
        facility=facility, client=other_client, created_by=staff_user, item_type=WorkItem.ItemType.TASK, title="Frei"
    )
    url = reverse("core:workitem_inbox")
    held_status = reverse("core:workitem_status_update", kwargs={"pk": sample_workitem.pk})
    free_status = reverse("core:workitem_status_update", kwargs={"pk": unheld.pk})
    before = get(client, user, url)
    assert markers(before) == []
    assert held_status in before and free_status in before

    hold(facility, admin_user, client_identified)
    content = get(client, user, url)
    assert markers(content) == [EXPECTED]
    assert held_status not in content
    assert free_status in content


def test_inbox_follows_the_task_rule_for_holds_on_other_records(
    client, facility, admin_user, staff_user, sample_workitem, case_event
):
    # Tasks hang at the person; the status service checks only the person hold.
    hold(facility, admin_user, case_event)
    hold(facility, admin_user, case_event.case)
    content = get(client, staff_user, reverse("core:workitem_inbox"))
    assert markers(content) == []
    assert reverse("core:workitem_status_update", kwargs={"pk": sample_workitem.pk}) in content


# --- Dateien ----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["Client", "Case", "Event"])
@pytest.mark.parametrize("role", ["staff_user", "lead_user"])
def test_attachment_list_marks_holds_for_every_reader(
    client, request, facility, admin_user, client_identified, case_event, authz_attachment, kind, role
):
    user = request.getfixturevalue(role)
    url = reverse("core:attachment_list")
    delete_url = reverse("core:attachment_delete", kwargs={"pk": authz_attachment.pk})
    before = get(client, user, url)
    assert markers(before) == []
    assert (delete_url in before) is (role == "lead_user")

    hold(facility, admin_user, _target(kind, client_identified, case_event))
    content = get(client, user, url)
    assert markers(content) == [EXPECTED]
    assert delete_url not in content


# --- Aktivitätsprotokoll -----------------------------------------------------


@pytest.mark.parametrize("kind", ["Activity", "Event", "Client", "Case"])
@pytest.mark.parametrize("role", ["assistant_user", "staff_user"])
def test_activity_list_marks_direct_and_inherited_holds(
    client, request, facility, admin_user, staff_user, client_identified, case_event, other_client, kind, role
):
    activity = log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=case_event,
        action=Activity.Action.EVENT_CREATED,
    )
    log_activity(
        facility=facility,
        actor=staff_user,
        verb=Activity.Verb.CREATED,
        target=other_client,
        action=Activity.Action.CLIENT_CREATED,
    )
    user = request.getfixturevalue(role)
    url = reverse("core:activity_list")
    assert markers(get(client, user, url)) == []

    target = {"Activity": activity, "Event": case_event, "Client": client_identified, "Case": case_event.case}[kind]
    hold(facility, admin_user, target)
    assert markers(get(client, user, url)) == [EXPECTED]


@pytest.mark.parametrize(
    ("kind", "held"),
    (
        ("Client", "client"),
        ("Case", "case_event"),
        ("Event", "case"),
        ("merge", "merge_target"),
        ("downgrade", "client"),
    ),
)
def test_deletion_review_marks_the_hold_and_offers_only_rejection(
    client, facility, admin_user, staff_user, client_identified, case_open, case_event, kind, held
):
    from core.models import DeletionRequest

    merge_target = Client.objects.create(
        facility=facility, contact_stage="identified", pseudonym="Ziel-3169", created_by=staff_user
    )
    target = {"Client": client_identified, "Case": case_open, "Event": case_event}.get(kind, client_identified)
    request = DeletionRequest.objects.create(
        facility=facility,
        target_type=type(target).__name__,
        target_id=target.pk,
        reason="Antrag",
        requested_by=staff_user,
        merge_into=merge_target if kind == "merge" else None,
        stage_downgrade=kind == "downgrade",
    )
    client.force_login(admin_user)
    url = reverse("core:deletion_review", args=[request.pk])
    before = client.get(url).content.decode()
    assert MARKER not in before
    assert 'value="approve"' in before

    held_record = {"client": client_identified, "case": case_open, "case_event": case_event}.get(held, merge_target)
    hold(facility, admin_user, held_record)
    response = client.get(url)
    assert response.status_code == 200
    content = response.content.decode()
    assert MARKER in content
    assert "Aufbewahrungssperre (Legal Hold)" in content and "Schreibgeschützt" in content
    assert SECRET not in content
    assert 'value="approve"' not in content
    assert 'value="reject"' in content
