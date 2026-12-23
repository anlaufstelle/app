"""A GDPR download takes the time budget state and the stored records from one read (Refs #3317).

The retention sweep replaces the values of a contact history entry with a
marker that keeps only the field names, in a transaction of its own. A
download that is being rendered while the sweep commits must describe the
entry either as it was before or as it is afterwards, never as both.

The same holds for the module switch: a facility that switches the time
budget on and stores a budget in one transaction never was "switched off
with records of an earlier use", so no download may describe it that way.
Nor was a facility whose settings form switched the module off and shortened
a retention period in one save ever "off" with the old period.
"""

import re
import threading

import pytest
from django.db import connection, connections, transaction
from django.test import Client as DjangoClient
from django.utils import timezone

from core.models import Case, DocumentType, Event, EventHistory, Facility, Settings
from core.models.event import BILLABLE_HISTORY_KEY
from core.retention.eventhistory import redact_event_history_rows
from core.services.client import DOCUMENTS, dsgvo_package
from core.services.system.settings import update_settings

pytestmark = pytest.mark.postgres

FOOTER = re.compile(r"\n\n---\n\n<sub>Generiert: [^\n]*· Settings-Hash: (?P<hash>[0-9a-f]{8})</sub>\n\Z")
UNREDACTED = "Einträge der Kontakthistorie zur Kennzeichnung als abrechenbar"
REDACTED = (
    "Feldnamen der Kennzeichnung als abrechenbar ohne gespeicherten Wert in redigierten Einträgen der Kontakthistorie"
)
# Each retained passage says where its records come from; no other state carries it.
EARLIER_USE = "aus einer früheren Nutzung"
TIME_BUDGET_DOCUMENTS = ("processing-records", "dpia", "employee-information-obligations")
# The row of the contact history period in the two documents that list the retention periods.
HISTORY_PERIOD_DOCUMENTS = ("dpia", "deletion-concept")
HISTORY_PERIOD = "| Inhalte früherer Fassungen eines Ereignisses | {months} Monate |"
JOIN_TIMEOUT = 30


def _download(browser, slug):
    """Body and footer hash of a successful download."""
    response = browser.get(f"/gdpr/{slug}/")
    assert response.status_code == 200
    content = response.content.decode()
    match = FOOTER.search(content)
    assert match, content[-300:]
    return " ".join(content[: match.start()].split()), match["hash"]


def _redact_in_a_second_transaction(facility, history_pk):
    """Run the retention writer in a session of its own and wait for its commit."""
    outcome = []

    def redact():
        try:
            outcome.append(redact_event_history_rows(facility, [history_pk], category="test").redacted)
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            outcome.append(exc)
        finally:
            connections.close_all()

    session = threading.Thread(target=redact)
    session.start()
    session.join(JOIN_TIMEOUT)
    assert not session.is_alive()
    assert outcome == [1], outcome


def _switch_on_with_a_budget_in_a_second_transaction(facility, case_pk):
    """Switch the module on and budget a case in one committed transaction, as the time budget demo seed does."""
    outcome = []

    def switch_on():
        try:
            with transaction.atomic():
                Settings.objects.filter(facility=facility).update(feature_time_budget=True)
                outcome.append(Case.objects.filter(pk=case_pk).update(time_budget_minutes=90))
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            outcome.append(exc)
        finally:
            connections.close_all()

    session = threading.Thread(target=switch_on)
    session.start()
    session.join(JOIN_TIMEOUT)
    assert not session.is_alive()
    assert outcome == [1], outcome


def _save_the_settings_in_a_second_transaction(facility, user, **fields):
    """Save switches, periods and name in one transaction of the settings service, as the settings form does."""
    outcome = []

    def save():
        try:
            update_settings(Settings.objects.get(facility=facility), user, **fields)
            outcome.append(sorted(fields))
        except BaseException as exc:  # noqa: BLE001 - handed to the test thread
            outcome.append(exc)
        finally:
            connections.close_all()

    session = threading.Thread(target=save)
    session.start()
    session.join(JOIN_TIMEOUT)
    assert not session.is_alive()
    assert outcome == [sorted(fields)], outcome


@pytest.fixture
def unbudgeted_case(facility, case_open):
    """Module off and nothing stored from an earlier use: the documents are in the state "off"."""
    Settings.objects.update_or_create(facility=facility, defaults={"feature_time_budget": False})
    return case_open


@pytest.fixture
def billable_history_entry(facility, client_identified, staff_user, doc_type_contact):
    """The only time budget record of the facility: one history entry with the flag, module off."""
    Settings.objects.update_or_create(facility=facility, defaults={"feature_time_budget": False})
    event = Event.objects.create(
        facility=facility,
        client=client_identified,
        document_type=doc_type_contact,
        occurred_at=timezone.now(),
        data_json={"dauer": 20},
        created_by=staff_user,
    )
    return EventHistory.objects.create(
        event=event,
        changed_by=staff_user,
        action=EventHistory.Action.UPDATE,
        data_before={"dauer": 15, BILLABLE_HISTORY_KEY: True},
        data_after={"dauer": 20},
    )


@pytest.fixture
def active_with_billable_history(facility, billable_history_entry):
    """Module on with a 24-month history period; a billable history entry stays when it is switched off."""
    Settings.objects.filter(facility=facility).update(
        feature_time_budget=True, eventhistory_detail_months=24, facility_full_name="Anlaufstelle vorher"
    )
    return billable_history_entry


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("slug", ["processing-records", "dpia", "employee-information-obligations"])
def test_a_redaction_committed_during_the_download_does_not_split_the_entry(
    admin_user, facility, billable_history_entry, midday_clock, slug
):
    assert slug in DOCUMENTS
    browser = DjangoClient()
    browser.force_login(admin_user)
    before = _download(browser, slug)
    assert UNREDACTED in before[0] and REDACTED not in before[0]

    committed = []

    def redact_after_the_first_history_read(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "core_eventhistory" in sql and not committed:
            committed.append(billable_history_entry.pk)
            _redact_in_a_second_transaction(facility, billable_history_entry.pk)
        return result

    assert not connection.in_atomic_block
    with connection.execute_wrapper(redact_after_the_first_history_read):
        during = _download(browser, slug)

    # The sweep committed while this download was rendered.
    assert committed == [billable_history_entry.pk]
    billable_history_entry.refresh_from_db()
    assert billable_history_entry.redacted_at is not None
    assert BILLABLE_HISTORY_KEY in billable_history_entry.data_before["fields"]

    after = _download(browser, slug)
    assert REDACTED in after[0] and UNREDACTED not in after[0]
    assert after[1] != before[1]
    # One entry, read before the sweep committed: never both forms, content and hash of that state.
    assert not (UNREDACTED in during[0] and REDACTED in during[0])
    assert during == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("slug", ["processing-records", "dpia", "employee-information-obligations"])
def test_switching_on_during_the_download_never_reads_as_retained(
    admin_user, facility, unbudgeted_case, midday_clock, slug
):
    """The request has read the settings when the switch commits; the documents still show one real state."""
    browser = DjangoClient()
    browser.force_login(admin_user)
    before = _download(browser, slug)
    assert EARLIER_USE not in before[0]

    committed = []

    def switch_on_after_the_first_settings_read(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        if "core_settings" in sql and not committed:
            committed.append(unbudgeted_case.pk)
            _switch_on_with_a_budget_in_a_second_transaction(facility, unbudgeted_case.pk)
        return result

    assert not connection.in_atomic_block
    with connection.execute_wrapper(switch_on_after_the_first_settings_read):
        during = _download(browser, slug)

    # The switch and the budget committed while this download was rendered.
    assert committed == [unbudgeted_case.pk]
    unbudgeted_case.refresh_from_db()
    assert unbudgeted_case.time_budget_minutes == 90
    assert Settings.objects.get(facility=facility).feature_time_budget is True

    after = _download(browser, slug)
    assert EARLIER_USE not in after[0]
    assert after[1] != before[1]
    # Off without records, then active with a budget: never off with the new budget as a record of an earlier use.
    # The request reads the settings before the document, so the one statement already sees the switch.
    assert EARLIER_USE not in during[0]
    assert during == after


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("slug", list(DOCUMENTS))
def test_a_settings_save_during_the_download_gives_one_saved_state(
    admin_user, facility, active_with_billable_history, midday_clock, slug
):
    """Switch, period and name are saved together; a download shows all of them from one saved state."""
    browser = DjangoClient()
    browser.force_login(admin_user)
    before = _download(browser, slug)
    assert "Anlaufstelle vorher" in before[0]
    assert EARLIER_USE not in before[0]
    if slug in HISTORY_PERIOD_DOCUMENTS:
        assert HISTORY_PERIOD.format(months=24) in before[0]
        assert HISTORY_PERIOD.format(months=12) not in before[0]

    committed = []

    def save_before_the_record_kinds_are_read(execute, sql, params, many, context):
        if "EXISTS" in sql and "core_settings" in sql and not committed:
            committed.append(slug)
            _save_the_settings_in_a_second_transaction(
                facility,
                admin_user,
                feature_time_budget=False,
                eventhistory_detail_months=12,
                facility_full_name="Anlaufstelle nachher",
            )
        return execute(sql, params, many, context)

    assert not connection.in_atomic_block
    with connection.execute_wrapper(save_before_the_record_kinds_are_read):
        during = _download(browser, slug)

    # The form save committed while this download was rendered.
    assert committed == [slug]
    saved = Settings.objects.get(facility=facility)
    assert (saved.feature_time_budget, saved.eventhistory_detail_months, saved.facility_full_name) == (
        False,
        12,
        "Anlaufstelle nachher",
    )

    after = _download(browser, slug)
    assert "Anlaufstelle nachher" in after[0]
    assert after[1] != before[1]
    if slug in TIME_BUDGET_DOCUMENTS:
        assert EARLIER_USE in after[0]
    if slug in HISTORY_PERIOD_DOCUMENTS:
        assert HISTORY_PERIOD.format(months=12) in after[0]
        assert HISTORY_PERIOD.format(months=24) not in after[0]
    # Body and hash of one saved state: never the new switch with the old period or name.
    assert during in (before, after)
    # The one statement reads after the save committed.
    assert during == after


@pytest.mark.django_db
def test_the_package_state_comes_from_one_statement(facility, active_with_billable_history, django_assert_num_queries):
    """Settings, facility name, record kinds and document type periods: one statement, no second settings read."""
    fresh = Facility.objects.get(pk=facility.pk)
    assert not Facility.settings.is_cached(fresh)

    with django_assert_num_queries(1) as queries:
        state = dsgvo_package.package_state(fresh)
    assert "core_settings" in queries.captured_queries[0]["sql"]
    assert (state.time_budget_state, state.time_budget_records) == ("active", ())
    assert state.settings.eventhistory_detail_months == 24
    assert state.facility_name == "Anlaufstelle vorher"

    # The documents are rendered from that state alone.
    with django_assert_num_queries(0):
        for slug in DOCUMENTS:
            dsgvo_package.render_document(slug, fresh, state)


@pytest.mark.django_db
def test_the_one_statement_reads_the_document_type_periods_like_the_retention_job(facility, second_facility):
    """Same filter and model order as the helper the DPIA row is defined by (Refs #1762, #3317)."""
    # A period of another facility is never one of this facility's periods.
    DocumentType.objects.create(
        facility=second_facility, name="Fremde Frist", retention_days=45, entity_type=DocumentType.EntityType.EVENT
    )
    # The retention job still deletes the events of an inactive type, so its period is listed as well (Refs #3345).
    for name, days, order, entity, active in (
        ("Beratung", 180, 2, DocumentType.EntityType.EVENT, True),
        ("Vermittlung", 90, 1, DocumentType.EntityType.EVENT, True),
        ("Anamnese", 60, 2, DocumentType.EntityType.EVENT, True),
        ("Stillgelegt", 120, 1, DocumentType.EntityType.EVENT, False),
        ("Ohne eigene Frist", None, 0, DocumentType.EntityType.EVENT, True),
        ("Personenblatt", 30, 0, DocumentType.EntityType.CLIENT, True),
    ):
        DocumentType.objects.create(
            facility=facility,
            name=name,
            retention_days=days,
            sort_order=order,
            entity_type=entity,
            is_active=active,
        )
    fresh = Facility.objects.get(pk=facility.pk)
    expected = (("Stillgelegt", 120), ("Vermittlung", 90), ("Anamnese", 60), ("Beratung", 180))

    assert tuple(dsgvo_package._document_type_retention_overrides(fresh)) == expected
    assert dsgvo_package.package_state(fresh).document_type_overrides == expected


@pytest.mark.django_db
def test_the_stored_record_kinds_come_from_one_statement(facility, billable_history_entry, django_assert_num_queries):
    """One statement sees one state of the database; six of them could each see another."""
    fresh = Facility.objects.select_related("settings").get(pk=facility.pk)

    with django_assert_num_queries(1):
        assert dsgvo_package._time_budget(fresh) == ("retained", ("billable_history",))


@pytest.mark.django_db
@pytest.mark.parametrize("settings_row", [True, False])
def test_the_module_state_comes_from_the_same_statement(
    facility, billable_history_entry, django_assert_num_queries, settings_row
):
    """Neither the switches nor their absence are read apart from the records."""
    if not settings_row:
        Settings.objects.filter(facility=facility).delete()
    fresh = Facility.objects.get(pk=facility.pk)

    with django_assert_num_queries(1):
        assert dsgvo_package._time_budget(fresh) == ("retained", ("billable_history",))
