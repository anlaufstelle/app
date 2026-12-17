"""GDPR documents follow the time budget module of each facility (Refs #3317).

Three templates describe the time budget: the processing records, the DPIA and
the employee information. Each facility gets one of three variants: the module
is in effect, it is off and nothing from an earlier use is stored, or it is off
and case, goal or milestone budgets, billable flags or their history remain.
The other four templates are the same in every state.
"""

import re

import pytest
from django.test import Client as DjangoClient
from django.utils import timezone

from core.models import (
    Case,
    DocumentType,
    DocumentTypeField,
    Event,
    EventHistory,
    Facility,
    FieldTemplate,
    Milestone,
    OutcomeGoal,
    Settings,
)
from core.models.event import BILLABLE_HISTORY_KEY
from core.services.client import DOCUMENTS, dsgvo_package, render_document
from core.services.events.history_diff import build_anonymization_marker, build_field_redaction_marker

TIME_BUDGET_DOCUMENTS = ("processing-records", "dpia", "employee-information-obligations")
OTHER_DOCUMENTS = tuple(slug for slug in DOCUMENTS if slug not in TIME_BUDGET_DOCUMENTS)
FOOTER = re.compile(r"\n\n---\n\n<sub>Generiert: [^\n]*· Settings-Hash: (?P<hash>[0-9a-f]{8})</sub>\n\Z")
NOT_PREVENTED = "die Anwendung verhindert sie technisch nicht"
# A switched-on time budget does not take effect while the cases or people module is off.
RESTING = "Modul „Zeitbudget“ ist ausgeschaltet oder ruht, weil das Modul „Fälle“ oder „Personen“ ausgeschaltet ist"
# Words that only belong to the time budget module, never to the contact data recorded without it.
MODULE_WORDS = ("Zeitbudget", "Fallbudget", "abrechenbar", "Zeitauswertung")
# The goal link of a contact belongs to the goals module and is named in every state; new
# links need the goals module, stored ones stay when it is switched off.
GOALS_MODULE_ONLY = "nur mit dem Modul „Wirkungsziele“"
GOALS_STORED_STAY = "bereits gespeicherte bleiben beim Ausschalten dieses Moduls erhalten"
GOAL_LINK_ROW = (
    "Zielbezug (Zuordnung zu Wirkungszielen und Meilensteinen; neue Zuordnungen "
    f"{GOALS_MODULE_ONLY}, {GOALS_STORED_STAY})"
)
GOAL_LINK_SCOPE = (
    "- Zielbezug: Zuordnung einzelner Kontakte zu Wirkungszielen und Meilensteinen eines Falls; "
    f"neue Zuordnungen {GOALS_MODULE_ONLY}, {GOALS_STORED_STAY}\n"
)
# Goal and milestone budgets are written only while the goals module is on as well.
GOAL_BUDGETS = f"Budgets von Wirkungszielen und Meilensteinen {GOALS_MODULE_ONLY}; {GOALS_STORED_STAY}"
# The report "Zeitauswertung" needs more than the module: an active contact type with a duration
# field that is not excluded from reports.
REPORT_TYPE = "ein aktiver Dokumentationstyp für Kontakte"
REPORT_CONDITION = f"sofern {REPORT_TYPE} ein Dauerfeld führt und nicht von Berichten ausgenommen ist"
ACTIVE_CLAIMS = (
    REPORT_TYPE,
    "Planung der Fallarbeit",
    "Planung und\nAuswertung",
)
# Each kind of stored record and the record kind the documents name for it.
RECORD_KINDS = {
    "case budget": "case_budgets",
    "trashed case budget": "case_budgets",
    "goal budget": "goal_budgets",
    "milestone budget": "milestone_budgets",
    "billable contact": "billable_contacts",
    "deleted billable contact": "billable_contacts",
    "billable history before": "billable_history",
    "billable history after": "billable_history",
    "redacted billable history before": "redacted_billable_history",
    "redacted billable history after": "redacted_billable_history",
}
RECORD_NAMES = {
    "case_budgets": "Fallbudgets",
    "goal_budgets": "Budgets von Wirkungszielen",
    "milestone_budgets": "Budgets von Meilensteinen",
    "billable_contacts": "Kennzeichnungen von Kontakten als abrechenbar",
    "billable_history": "Einträge der Kontakthistorie zur Kennzeichnung als abrechenbar",
    "redacted_billable_history": (
        "Feldnamen der Kennzeichnung als abrechenbar ohne gespeicherten Wert "
        "in redigierten Einträgen der Kontakthistorie"
    ),
}
# History entries have periods of their own; the DPIA names them only for history entries it lists.
HISTORY_PERIODS = (
    "folgen den Löschregeln der Fälle und Kontakte, zu denen sie gehören; soweit hier Einträge der"
    " Kontakthistorie genannt sind, folgen diese zudem den Fristen für frühere Fassungen (§ 2.3);"
)
# The enumeration of stored record kinds in each retained passage.
NAMED_RECORDS = {
    "processing-records": re.compile(
        r"\| Zeitbudget \(Bestandsdaten\) \| (?P<records>[^|]+?), gespeichert aus einer früheren Nutzung"
    ),
    "dpia": re.compile(r"[:.] (?P<records>[^:.]+?) aus einer früheren Nutzung"),
    "employee-information-obligations": re.compile(r"[:.] (?P<records>[^:.]+?) aus einer früheren Nutzung"),
}


def _fresh(facility):
    """A new instance per render, as each request resolves its own facility."""
    return Facility.objects.get(pk=facility.pk)


def _set_modules(facility, **flags):
    Settings.objects.update_or_create(facility=facility, defaults=flags)


def _render(slug, facility):
    """Return (body, settings hash) of a rendered document."""
    content = render_document(slug, _fresh(facility))[0]
    match = FOOTER.search(content)
    assert match, content[-300:]
    return content[: match.start()], match["hash"]


def _flat(text):
    return " ".join(text.split())


def _section(content, start, end):
    begin = content.index(start)
    return content[begin : content.index(end, begin + len(start))]


def _rows(content, start, end):
    return {
        row.split("|")[1].strip(): row for row in _section(content, start, end).splitlines() if row.startswith("| ")
    }


def _bodies(facility):
    return {slug: _render(slug, facility)[0] for slug in DOCUMENTS}


def _named_records(slug, body):
    """The record kinds a retained passage names; the passage occurs once."""
    matches = NAMED_RECORDS[slug].findall(_flat(body))
    assert len(matches) == 1, matches
    return matches[0]


def _store_case_budget(facility, client, user):
    Case.objects.create(
        facility=facility, client=client, title="Fall mit Budget", created_by=user, time_budget_minutes=90
    )


def _store_goal_budget(facility, client, user):
    case = Case.objects.create(facility=facility, client=client, title="Fall", created_by=user)
    OutcomeGoal.objects.create(case=case, title="Ziel", time_budget_minutes=60)


def _store_milestone_budget(facility, client, user):
    case = Case.objects.create(facility=facility, client=client, title="Fall", created_by=user)
    goal = OutcomeGoal.objects.create(case=case, title="Ziel")
    Milestone.objects.create(goal=goal, title="Schritt", time_budget_minutes=30)


def _contact(facility, client, user, document_type, *, billable=False):
    return Event.objects.create(
        facility=facility,
        client=client,
        document_type=document_type,
        occurred_at=timezone.now(),
        data_json={"dauer": 15},
        created_by=user,
        is_billable=billable,
    )


@pytest.fixture
def stores(facility, client_identified, staff_user, doc_type_contact):
    """Writers for each kind of time budget record a disabled module can leave behind."""

    def billable_contact():
        _contact(facility, client_identified, staff_user, doc_type_contact, billable=True)

    def trashed_case_budget():
        Case.objects.create(
            facility=facility,
            client=client_identified,
            title="Fall im Papierkorb",
            created_by=staff_user,
            time_budget_minutes=45,
            is_deleted=True,
        )

    def deleted_billable_contact():
        event = _contact(facility, client_identified, staff_user, doc_type_contact, billable=True)
        Event.objects.filter(pk=event.pk).update(is_deleted=True)

    def billable_history(data_before, data_after):
        """A history entry of a contact that is not billable (any more); the flag is on one side only."""
        event = _contact(facility, client_identified, staff_user, doc_type_contact)
        EventHistory.objects.create(
            event=event,
            changed_by=staff_user,
            action=EventHistory.Action.UPDATE,
            data_before=data_before,
            data_after=data_after,
        )

    return {
        "case budget": lambda: _store_case_budget(facility, client_identified, staff_user),
        "trashed case budget": trashed_case_budget,
        "goal budget": lambda: _store_goal_budget(facility, client_identified, staff_user),
        "milestone budget": lambda: _store_milestone_budget(facility, client_identified, staff_user),
        "billable contact": billable_contact,
        "deleted billable contact": deleted_billable_contact,
        "billable history before": lambda: billable_history({"dauer": 15, BILLABLE_HISTORY_KEY: True}, {"dauer": 20}),
        "billable history after": lambda: billable_history({"dauer": 15}, {"dauer": 15, BILLABLE_HISTORY_KEY: False}),
        # The retention sweep keeps only the field names of a column (``fields``), the flag's among them.
        "redacted billable history before": lambda: billable_history(
            build_field_redaction_marker(["dauer", BILLABLE_HISTORY_KEY]), build_field_redaction_marker(["dauer"])
        ),
        "redacted billable history after": lambda: billable_history(
            build_field_redaction_marker(["dauer"]), build_field_redaction_marker(["dauer", BILLABLE_HISTORY_KEY])
        ),
    }


@pytest.mark.django_db
class TestTimeBudgetState:
    def test_module_in_effect_is_active(self, facility):
        _set_modules(facility, feature_time_budget=True)

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "active"

    def test_default_settings_and_missing_settings_are_off(self, facility, second_facility):
        _set_modules(facility)

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "off"
        assert dsgvo_package._time_budget_state(_fresh(second_facility)) == "off"

    @pytest.mark.parametrize("kind", RECORD_KINDS)
    def test_stored_record_after_switching_off_is_retained(self, facility, stores, kind):
        _set_modules(facility, feature_time_budget=False)
        stores[kind]()

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "retained"
        assert dsgvo_package._time_budget(_fresh(facility)) == ("retained", (RECORD_KINDS[kind],))

    def test_stored_records_are_not_named_while_the_module_is_in_effect(self, facility, stores):
        _set_modules(facility, feature_time_budget=True)
        stores["case budget"]()

        assert dsgvo_package._time_budget(_fresh(facility)) == ("active", ())

    @pytest.mark.parametrize("parent", ["feature_cases", "feature_clients"])
    def test_disabled_parent_module_turns_the_time_budget_off(self, facility, stores, parent):
        _set_modules(facility, feature_time_budget=True, **{parent: False})

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "off"

        stores["case budget"]()

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "retained"

    def test_records_without_time_budget_values_do_not_count(
        self, facility, client_identified, staff_user, doc_type_contact
    ):
        _set_modules(facility, feature_time_budget=False)
        case = Case.objects.create(facility=facility, client=client_identified, title="Fall", created_by=staff_user)
        goal = OutcomeGoal.objects.create(case=case, title="Ziel")
        Milestone.objects.create(goal=goal, title="Schritt")
        event = _contact(facility, client_identified, staff_user, doc_type_contact)
        EventHistory.objects.create(
            event=event,
            changed_by=staff_user,
            action=EventHistory.Action.UPDATE,
            data_before={"dauer": 10},
            data_after={"dauer": 15},
        )
        doc_type_contact.default_billable = True
        doc_type_contact.save(update_fields=["default_billable"])

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "off"

    def test_redacted_history_without_the_billable_field_does_not_count(
        self, facility, client_identified, staff_user, doc_type_contact
    ):
        _set_modules(facility, feature_time_budget=False)
        event = _contact(facility, client_identified, staff_user, doc_type_contact)
        for before, after in (
            (build_field_redaction_marker(["dauer"]), build_field_redaction_marker(["dauer"])),
            (build_anonymization_marker(), build_anonymization_marker()),
        ):
            EventHistory.objects.create(
                event=event,
                changed_by=staff_user,
                action=EventHistory.Action.UPDATE,
                data_before=before,
                data_after=after,
            )

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "off"

    @pytest.mark.parametrize("kind", RECORD_KINDS)
    def test_records_of_another_facility_do_not_count(self, facility, second_facility, stores, kind):
        _set_modules(facility, feature_time_budget=False)
        _set_modules(second_facility, feature_time_budget=False)
        stores[kind]()

        assert dsgvo_package._time_budget_state(_fresh(second_facility)) == "off"
        assert dsgvo_package._time_budget_state(_fresh(facility)) == "retained"


@pytest.mark.django_db
class TestActiveDocuments:
    def test_processing_records_list_purpose_and_category(self, facility):
        _set_modules(facility, feature_time_budget=True)
        body, _ = _render("processing-records", facility)
        purposes = _flat(_section(body, "### 1.1", "### 1.2"))
        rows = _rows(body, "### 1.3", "### 1.4")

        assert "Auswertung dokumentierter Kontaktzeiten für die Fallarbeit" in purposes
        assert "Modul eingeschaltet" in purposes
        assert (
            rows["Zeitbudget"]
            == f"| Zeitbudget | Fallbudget und Kennzeichnung als abrechenbar; {GOAL_BUDGETS} | Nein |"
        )
        assert "Kontaktdauer" in rows["Kontaktdaten"]
        assert "Bestandsdaten" not in body

    def test_dpia_names_budget_flag_and_evaluation(self, facility):
        _set_modules(facility, feature_time_budget=True)
        body, _ = _render("dpia", facility)
        scope = _flat(_section(body, "### 1.2", "### 1.3"))
        necessity = _rows(body, "### 2.1", "### 2.2")["Kontaktdauer und erfassende Person"]

        assert "eingeschalteten Modul „Zeitbudget“" in scope
        assert (
            "zusätzlich Fallbudget und Kennzeichnung als abrechenbar sowie der Bericht „Zeitauswertung“ nach"
            f" Kontaktart und Fallbezug, {REPORT_CONDITION}; {GOAL_BUDGETS}" in scope
        )
        assert "Planung der Fallarbeit" in necessity
        assert NOT_PREVENTED in necessity
        assert "Bestandsdaten" not in body

    def test_employee_information_describes_the_evaluation(self, facility):
        _set_modules(facility, feature_time_budget=True)
        body = _flat(_render("employee-information-obligations", facility)[0])

        assert "zu jedem Kontakt die Dauer und die erfassende Person" in body
        assert "Das Modul „Zeitbudget“ ist eingeschaltet" in body
        assert "nach Kontaktart und Fallbezug zusammen, nicht nach Mitarbeitenden" in body
        assert NOT_PREVENTED in body
        assert "Bestandsdaten" not in body


@pytest.mark.django_db
class TestDisabledWithoutRecords:
    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_no_module_passage_remains(self, facility, slug):
        _set_modules(facility, feature_time_budget=False)
        body, _ = _render(slug, facility)

        for word in MODULE_WORDS:
            assert word not in body, word
        assert "Bestandsdaten" not in body

    def test_processing_records_keep_contact_duration_without_budget_row(self, facility):
        _set_modules(facility, feature_time_budget=False)
        body, _ = _render("processing-records", facility)
        rows = _rows(body, "### 1.3", "### 1.4")

        assert "Zeitbudget" not in rows
        assert "Kontaktdauer gemäß Feldkonfiguration" in rows["Kontaktdaten"]
        assert list(rows)[:5] == ["Kategorie", "Pseudonym", "Altersgruppe", "Kontaktstufe", "Kontaktdaten"]
        assert list(rows)[5] == "Sensible Felder"

    def test_dpia_keeps_duration_and_recorder(self, facility):
        _set_modules(facility, feature_time_budget=False)
        body, _ = _render("dpia", facility)
        scope = _section(body, "### 1.2", "### 1.3")
        necessity = _rows(body, "### 2.1", "### 2.2")["Kontaktdauer und erfassende Person"]

        assert "- Kontaktdauer, sofern der Dokumentationstyp sie erfasst, und erfassende Person je Kontakt\n" in scope
        assert necessity.startswith(
            "| Kontaktdauer und erfassende Person | Nachvollziehbarkeit der Dokumentation; berechtigte Rollen sehen"
        )
        assert NOT_PREVENTED in necessity

    def test_employee_information_keeps_duration_and_recorder(self, facility):
        _set_modules(facility, feature_time_budget=False)
        body = _flat(_render("employee-information-obligations", facility)[0])

        assert (
            "speichert die Anwendung zu jedem Kontakt die Dauer und die erfassende Person. Berechtigte Rollen können"
            in body
        )
        assert NOT_PREVENTED in body


@pytest.mark.django_db
class TestDisabledWithRecords:
    @pytest.fixture
    def retained(self, facility, stores):
        _set_modules(facility, feature_time_budget=False)
        stores["case budget"]()
        return facility

    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_records_are_described_as_retained_without_ongoing_use(self, retained, slug):
        body, _ = _render(slug, retained)
        flat = _flat(body)

        assert "Bestandsdaten" in flat
        assert "Modul „Zeitbudget“ ist ausgeschaltet" in flat or "Modul ausgeschaltet" in flat
        for claim in ACTIVE_CLAIMS:
            assert _flat(claim) not in flat, claim
        assert "eingeschaltet" not in flat

    def test_processing_records_mark_the_category_as_retained(self, retained):
        body, _ = _render("processing-records", retained)
        rows = _rows(body, "### 1.3", "### 1.4")

        assert "Zeitbudget" not in rows
        row = rows["Zeitbudget (Bestandsdaten)"]
        assert _named_records("processing-records", body) == "Fallbudgets"
        for word in ("Wirkungszielen", "Meilensteinen", "abrechenbar", "Kontakthistorie"):
            assert word not in row, word
        assert "neue Angaben speichert der Server nicht" in row
        assert row.endswith("| Nein |")
        assert "Auswertung dokumentierter Kontaktzeiten" not in _section(body, "### 1.1", "### 1.2")

    @pytest.mark.parametrize("kind", RECORD_KINDS)
    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_documents_name_only_the_stored_kind(self, facility, stores, kind, slug):
        _set_modules(facility, feature_time_budget=False)
        stores[kind]()
        body, _ = _render(slug, facility)

        assert _named_records(slug, body) == RECORD_NAMES[RECORD_KINDS[kind]]

    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_documents_name_every_stored_kind_in_order(self, facility, stores, slug):
        _set_modules(facility, feature_time_budget=False)
        for store in (
            "redacted billable history after",
            "billable history after",
            "milestone budget",
            "billable contact",
            "goal budget",
            "case budget",
        ):
            stores[store]()
        body, _ = _render(slug, facility)

        assert _named_records(slug, body) == (
            "Fallbudgets, Budgets von Wirkungszielen, Budgets von Meilensteinen, "
            "Kennzeichnungen von Kontakten als abrechenbar, "
            "Einträge der Kontakthistorie zur Kennzeichnung als abrechenbar und "
            "Feldnamen der Kennzeichnung als abrechenbar ohne gespeicherten Wert "
            "in redigierten Einträgen der Kontakthistorie"
        )

    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_two_kinds_are_joined_with_und(self, facility, stores, slug):
        _set_modules(facility, feature_time_budget=False)
        stores["goal budget"]()
        stores["billable contact"]()
        body, _ = _render(slug, facility)

        assert _named_records(slug, body) == (
            "Budgets von Wirkungszielen und Kennzeichnungen von Kontakten als abrechenbar"
        )

    @pytest.mark.parametrize("kind", ["redacted billable history before", "redacted billable history after"])
    def test_redacted_billable_history_alone_is_retained_without_a_value(self, facility, stores, kind):
        """Only field names remain, as the access report shows them ("Abrechenbar" without a value)."""
        _set_modules(facility, feature_time_budget=False)
        off = {slug: _render(slug, facility) for slug in DOCUMENTS}
        stores[kind]()

        assert not Event.objects.filter(facility=facility, is_billable=True).exists()
        assert not EventHistory.objects.filter(data_before__has_key=BILLABLE_HISTORY_KEY).exists()
        assert not EventHistory.objects.filter(data_after__has_key=BILLABLE_HISTORY_KEY).exists()
        assert dsgvo_package._time_budget(_fresh(facility)) == ("retained", ("redacted_billable_history",))
        for slug in DOCUMENTS:
            body, digest = _render(slug, facility)
            assert digest != off[slug][1], slug
            if slug in TIME_BUDGET_DOCUMENTS:
                assert "Zeitbudget" in body and "Bestandsdaten" in body, slug
                assert "ohne gespeicherten Wert in redigierten Einträgen der Kontakthistorie" in _flat(body), slug

    def test_stored_kinds_are_part_of_the_hash(self, facility, stores, midday_clock):
        _set_modules(facility, feature_time_budget=False)
        stores["case budget"]()
        case_only = {slug: _render(slug, facility) for slug in OTHER_DOCUMENTS}
        stores["billable history before"]()
        both = {slug: _render(slug, facility) for slug in OTHER_DOCUMENTS}

        # Same settings, same state, unchanged text: only the stored kinds tell the hashes apart.
        for slug in OTHER_DOCUMENTS:
            assert case_only[slug][0] == both[slug][0], slug
            assert case_only[slug][1] != both[slug][1], slug

    @pytest.mark.parametrize("kind", ["redacted billable history before", "redacted billable history after"])
    def test_redacted_history_next_to_a_case_budget_changes_every_hash(self, retained, stores, kind, midday_clock):
        """The state stays ``retained``: only the redacted history kind tells the hashes apart."""
        case_only = {slug: _render(slug, retained) for slug in DOCUMENTS}
        assert dsgvo_package._time_budget(_fresh(retained)) == ("retained", ("case_budgets",))
        stores[kind]()

        assert not EventHistory.objects.filter(data_before__has_key=BILLABLE_HISTORY_KEY).exists()
        assert not EventHistory.objects.filter(data_after__has_key=BILLABLE_HISTORY_KEY).exists()
        assert dsgvo_package._time_budget(_fresh(retained)) == (
            "retained",
            ("case_budgets", "redacted_billable_history"),
        )
        with_redacted = {slug: _render(slug, retained) for slug in DOCUMENTS}
        assert len(with_redacted) == 7
        for slug in DOCUMENTS:
            assert with_redacted[slug][1] != case_only[slug][1], slug
        assert len({digest for _, digest in with_redacted.values()}) == 1
        for slug in OTHER_DOCUMENTS:
            assert with_redacted[slug][0] == case_only[slug][0], slug

    @pytest.mark.parametrize("parent", ["feature_cases", "feature_clients"])
    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_switch_on_under_a_disabled_parent_reads_as_resting(self, facility, stores, parent, slug):
        _set_modules(facility, feature_time_budget=True, **{parent: False})
        stores["case budget"]()
        flat = _flat(_render(slug, facility)[0])

        assert RESTING in flat
        assert "eingeschaltet" not in flat

    @pytest.mark.parametrize("kind", ["billable history before", "redacted billable history after"])
    def test_dpia_names_the_periods_of_earlier_versions_for_history_entries(self, facility, stores, kind):
        """History entries are redacted and deleted after periods of their own, not only with cases and contacts."""
        _set_modules(facility, feature_time_budget=False)
        stores[kind]()
        body, _ = _render("dpia", facility)
        scope = _flat(_section(body, "### 1.2", "### 1.3"))
        periods = _section(body, "### 2.3", "### 2.4")

        assert HISTORY_PERIODS in scope
        assert "Kontakthistorie" in _named_records("dpia", body)
        assert "| Inhalte früherer Fassungen eines Ereignisses |" in periods
        assert "| Chronologie früherer Fassungen (nach ihrer Redaktion) |" in periods

    @pytest.mark.parametrize("kind", ["case budget", "goal budget", "milestone budget", "billable contact"])
    def test_dpia_ties_the_history_periods_to_named_history_entries(self, facility, stores, kind):
        """Without a history entry among the stored kinds, no sentence speaks of one as stored."""
        _set_modules(facility, feature_time_budget=False)
        stores[kind]()
        body, _ = _render("dpia", facility)
        scope = _flat(_section(body, "### 1.2", "### 1.3"))

        assert "Kontakthistorie" not in _named_records("dpia", body)
        assert HISTORY_PERIODS in scope
        assert scope.count("Kontakthistorie") == 1
        assert "gehören, Einträge der Kontakthistorie zudem" not in scope

    def test_dpia_keeps_the_neutral_necessity(self, retained):
        body, _ = _render("dpia", retained)
        necessity = _rows(body, "### 2.1", "### 2.2")["Kontaktdauer und erfassende Person"]

        assert "Planung der Fallarbeit" not in necessity
        assert NOT_PREVENTED in necessity

    def test_rendering_changes_no_stored_record(self, retained, stores):
        for kind in (
            "goal budget",
            "milestone budget",
            "billable contact",
            "billable history before",
            "billable history after",
            "redacted billable history before",
        ):
            stores[kind]()

        def snapshot():
            """Every stored value by primary key, so that no record can swap its value with another."""
            history = EventHistory.objects.filter(event__facility=retained)
            return {
                "cases": dict(Case.objects.filter(facility=retained).values_list("pk", "time_budget_minutes")),
                "goals": dict(
                    OutcomeGoal.objects.filter(case__facility=retained).values_list("pk", "time_budget_minutes")
                ),
                "milestones": dict(
                    Milestone.objects.filter(goal__case__facility=retained).values_list("pk", "time_budget_minutes")
                ),
                "contacts": dict(Event.objects.filter(facility=retained).values_list("pk", "is_billable")),
                "history": {
                    pk: (before, after) for pk, before, after in history.values_list("pk", "data_before", "data_after")
                },
                "settings": {row["facility_id"]: row for row in Settings.objects.filter(facility=retained).values()},
            }

        before = snapshot()
        # The stores hold a set budget of each kind, a billable contact and both history forms.
        assert 90 in before["cases"].values()
        assert 60 in before["goals"].values()
        assert 30 in before["milestones"].values()
        assert True in before["contacts"].values()
        assert len(before["history"]) == 3
        _bodies(retained)
        state = dsgvo_package.package_state(_fresh(retained))
        for slug in DOCUMENTS:
            render_document(slug, _fresh(retained), state)

        assert snapshot() == before


def test_premise_only_the_time_report_needs_the_time_budget_module():
    """The counseling hours report sums contact minutes without the module, so no document may deny it."""
    from django.utils import translation

    from core.reporting.registry import get_backends

    with translation.override("de"):
        names = {backend.slug: (backend.required_module, str(backend.name)) for backend in get_backends()}

    assert {slug: name for slug, (module, name) in names.items() if module == "time_budget"} == {
        "contact-time": "Zeitauswertung"
    }
    assert names["counseling-hours"][0] != "time_budget"


@pytest.mark.django_db
class TestModuleReportOnly:
    """Without the module only the report "Zeitauswertung" is unavailable (Refs #3317)."""

    def test_dpia_names_only_the_module_report_unavailable(self, facility, stores):
        _set_modules(facility, feature_time_budget=False)
        stores["case budget"]()
        scope = _flat(_section(_render("dpia", facility)[0], "### 1.2", "### 1.3"))

        assert "der Bericht „Zeitauswertung“ nach Kontaktart und Fallbezug steht nicht zur Verfügung" in scope
        assert "eine Zeitauswertung steht nicht zur Verfügung" not in scope

    def test_employee_information_names_only_the_module_report(self, facility, stores):
        _set_modules(facility, feature_time_budget=False)
        stores["case budget"]()
        body = _flat(_render("employee-information-obligations", facility)[0])

        assert (
            "Die Dauer dient weder Fallbudgets noch dem Bericht „Zeitauswertung“ nach Kontaktart und Fallbezug." in body
        )
        assert "noch einer Zeitauswertung" not in body


def _contact_type(facility, *, duration_field=True, **attributes):
    """A document type for contacts, by default with the duration field the time report reads."""
    document_type = DocumentType.objects.create(facility=facility, name="Kontakt mit Dauer", **attributes)
    if duration_field:
        template = FieldTemplate.objects.create(
            facility=facility,
            name="Dauer",
            field_type=FieldTemplate.FieldType.NUMBER,
            report_key="dauer_minuten",
        )
        DocumentTypeField.objects.create(document_type=document_type, field_template=template, sort_order=5)
    return document_type


def _time_report_available(facility):
    from core.reporting.registry import backend_is_available, get_backend

    return backend_is_available(get_backend("contact-time"), _fresh(facility))


@pytest.mark.django_db
class TestTimeReportNeedsAContactTypeWithDuration:
    """A switched-on time budget does not make the report "Zeitauswertung" available (Refs #3317)."""

    # Each facility has the time budget on and records contact time for case budgets.
    WITHOUT_A_SUITABLE_TYPE = {
        "no contact type": None,
        "excluded from reports": {"report_key": "excluded"},
        "inactive type": {"report_key": "contact", "is_active": False},
        "no duration field": {"report_key": "contact", "duration_field": False},
    }
    CONDITIONED = {
        "processing-records": (
            "der Bericht „Zeitauswertung“ fasst sie nach Kontaktart und Fallbezug zusammen, " + REPORT_CONDITION
        ),
        "dpia": f"der Bericht „Zeitauswertung“ nach Kontaktart und Fallbezug, {REPORT_CONDITION};",
        "employee-information-obligations": (
            "Führt ein aktiver Dokumentationstyp für Kontakte ein Dauerfeld und ist er nicht von Berichten"
            " ausgenommen, fasst der Bericht „Zeitauswertung“ Kontaktzeiten nach Kontaktart und Fallbezug"
            " zusammen, nicht nach Mitarbeitenden."
        ),
    }

    def test_premise_a_reported_contact_type_with_duration_makes_the_report_available(self, facility):
        _set_modules(facility, feature_time_budget=True)
        assert not _time_report_available(facility)

        _contact_type(facility, report_key="contact")

        assert _time_report_available(facility)
        _set_modules(facility, feature_time_budget=False)
        assert not _time_report_available(facility)

    @pytest.mark.parametrize("missing", WITHOUT_A_SUITABLE_TYPE)
    @pytest.mark.parametrize("slug", TIME_BUDGET_DOCUMENTS)
    def test_active_documents_name_the_report_only_with_its_condition(self, facility, slug, missing):
        _set_modules(facility, feature_time_budget=True)
        attributes = self.WITHOUT_A_SUITABLE_TYPE[missing]
        if attributes is not None:
            _contact_type(facility, **attributes)
        assert dsgvo_package._time_budget_state(_fresh(facility)) == "active"
        assert not _time_report_available(facility)

        flat = _flat(_render(slug, facility)[0])

        # The report is named once, and only in the sentence that carries its condition.
        assert self.CONDITIONED[slug] in flat
        assert flat.count("Zeitauswertung") == 1
        assert "eine Zeitauswertung nach Kontaktart und Fallbezug" not in flat
        assert "die Zeitauswertung fasst Kontaktzeiten" not in flat

    def test_the_documents_do_not_depend_on_the_report_being_available(self, facility, midday_clock):
        """The condition is part of the wording, so text and hash stay with the module state."""
        _set_modules(facility, feature_time_budget=True)
        without = {slug: _render(slug, facility) for slug in DOCUMENTS}
        _contact_type(facility, report_key="contact")
        assert _time_report_available(facility)

        assert {slug: _render(slug, facility) for slug in DOCUMENTS} == without

    def test_every_current_active_claim_occurs_in_an_active_document(self, facility):
        """Keeps the claims that retained documents must not carry from going stale."""
        _set_modules(facility, feature_time_budget=True)
        active = {slug: _flat(_render(slug, facility)[0]) for slug in TIME_BUDGET_DOCUMENTS}

        for slug, flat in active.items():
            assert REPORT_TYPE in flat, slug
        for claim in ACTIVE_CLAIMS:
            assert any(_flat(claim) in flat for flat in active.values()), claim


@pytest.mark.django_db
class TestGoalLink:
    """The goal link is recorded with the goals module, not with the time budget (Refs #3317)."""

    @pytest.mark.parametrize("goals", [True, False])
    @pytest.mark.parametrize("state", ["active", "off", "retained"])
    def test_goal_link_is_named_outside_the_time_budget_passages(self, facility, stores, state, goals):
        _set_modules(facility, feature_goals=goals, feature_time_budget=state == "active")
        if state == "retained":
            stores["case budget"]()
        assert dsgvo_package._time_budget_state(_fresh(facility)) == state

        records, _ = _render("processing-records", facility)
        dpia, _ = _render("dpia", facility)

        assert GOAL_LINK_ROW in _rows(records, "### 1.3", "### 1.4")["Kontaktdaten"]
        assert records.count("Zielbezug") == 1
        assert GOAL_LINK_SCOPE in _section(dpia, "### 1.2", "### 1.3")
        assert dpia.count("Zielbezug") == 1


@pytest.mark.django_db
class TestGoalBudgetsFollowTheGoalsModule:
    """Goal and milestone budgets need the goals module next to the time budget (Refs #3317)."""

    @pytest.mark.parametrize("stored", [(), ("goal budget",), ("goal budget", "milestone budget")])
    @pytest.mark.parametrize("goals", [True, False])
    def test_active_passages_tie_goal_budgets_to_the_goals_module(self, facility, stores, goals, stored):
        _set_modules(facility, feature_time_budget=True, feature_goals=goals)
        for kind in stored:
            stores[kind]()
        assert dsgvo_package._time_budget(_fresh(facility)) == ("active", ())

        records, _ = _render("processing-records", facility)
        dpia, _ = _render("dpia", facility)
        row = _rows(records, "### 1.3", "### 1.4")["Zeitbudget"]
        scope = _flat(_section(dpia, "### 1.2", "### 1.3"))

        assert GOAL_BUDGETS in row
        assert GOAL_BUDGETS in scope
        # No other passage names goal or milestone budgets without the module condition.
        for body in (records, dpia):
            assert _flat(body).count("Budgets von Wirkungszielen") == 1
        assert "Fallbudget, Budgets" not in row + scope

    @pytest.mark.parametrize("goals", [True, False])
    def test_stored_goal_budgets_do_not_change_the_active_documents(self, facility, stores, goals, midday_clock):
        _set_modules(facility, feature_time_budget=True, feature_goals=goals)
        without = {slug: _render(slug, facility) for slug in DOCUMENTS}
        stores["goal budget"]()
        stores["milestone budget"]()

        assert {slug: _render(slug, facility) for slug in DOCUMENTS} == without


@pytest.mark.django_db
class TestModuleSwitch:
    def test_switching_changes_the_three_documents_and_the_hash(self, facility, stores, midday_clock):
        _set_modules(facility, feature_time_budget=True)
        active = {slug: _render(slug, facility) for slug in DOCUMENTS}
        _set_modules(facility, feature_time_budget=False)
        off = {slug: _render(slug, facility) for slug in DOCUMENTS}
        stores["billable contact"]()
        retained = {slug: _render(slug, facility) for slug in DOCUMENTS}

        for slug in TIME_BUDGET_DOCUMENTS:
            assert len({active[slug][0], off[slug][0], retained[slug][0]}) == 3, slug
        hashes = {state[slug][1] for state in (active, off, retained) for slug in DOCUMENTS}
        assert len(hashes) == 3
        for state in (active, off, retained):
            assert len({state[slug][1] for slug in DOCUMENTS}) == 1

    def test_switching_back_on_restores_documents_and_hash(self, facility, stores, midday_clock):
        _set_modules(facility, feature_time_budget=True)
        stores["case budget"]()
        before = {slug: _render(slug, facility) for slug in DOCUMENTS}
        _set_modules(facility, feature_time_budget=False)
        assert _render("dpia", facility) != before["dpia"]

        _set_modules(facility, feature_time_budget=True)

        assert {slug: _render(slug, facility) for slug in DOCUMENTS} == before

    def test_other_four_documents_stay_the_same_in_every_state(self, facility, stores, midday_clock):
        _set_modules(facility, feature_time_budget=True)
        active = _bodies(facility)
        _set_modules(facility, feature_time_budget=False)
        off = _bodies(facility)
        stores["goal budget"]()
        retained = _bodies(facility)

        for slug in OTHER_DOCUMENTS:
            assert active[slug] == off[slug] == retained[slug], slug
        assert len(OTHER_DOCUMENTS) == 4

    def test_other_four_templates_carry_no_time_budget_block(self):
        for slug in OTHER_DOCUMENTS:
            template = dsgvo_package.TEMPLATE_DIR / DOCUMENTS[slug]["filename"]
            assert "{%" not in template.read_text(encoding="utf-8"), slug

    @pytest.mark.parametrize("modules", [{"feature_time_budget": True}, {"feature_time_budget": False}])
    def test_no_block_marker_reaches_a_document(self, facility, stores, modules):
        _set_modules(facility, **modules)
        stores["milestone budget"]()

        for slug, body in _bodies(facility).items():
            assert "{%" not in body and "%}" not in body, slug

    def test_facilities_get_their_own_variant(self, facility, second_facility, stores, midday_clock):
        _set_modules(facility, feature_time_budget=True)
        _set_modules(second_facility, feature_time_budget=False)
        stores["case budget"]()

        first, first_hash = _render("processing-records", facility)
        second, second_hash = _render("processing-records", second_facility)

        assert "Zeitbudget" in _rows(first, "### 1.3", "### 1.4")
        assert "Zeitbudget" not in second
        assert first_hash != second_hash

        _set_modules(facility, feature_time_budget=False)

        assert "Zeitbudget (Bestandsdaten)" in _rows(_render("processing-records", facility)[0], "### 1.3", "### 1.4")
        assert _render("processing-records", second_facility) == (second, second_hash)


@pytest.mark.django_db
class TestPlaceholdersAreReplacedOnce:
    """A value put into a document is never read as a placeholder again (Refs #3317)."""

    @pytest.mark.parametrize("name", ["{{ time_budget_records }}", "{{ date }}", "{{ retention_anonymous_days }}"])
    def test_a_facility_name_that_looks_like_a_placeholder_stays_as_written(self, facility, stores, name, midday_clock):
        _set_modules(facility, feature_time_budget=False, facility_full_name=name)
        off = _bodies(facility)
        stores["case budget"]()
        retained = _bodies(facility)

        for slug in DOCUMENTS:
            template = (dsgvo_package.TEMPLATE_DIR / DOCUMENTS[slug]["filename"]).read_text(encoding="utf-8")
            expected = template.count("{{ facility_name }}")
            assert expected, slug
            assert off[slug].count(name) == expected, slug
            assert retained[slug].count(name) == expected, slug
        for slug in OTHER_DOCUMENTS:
            assert off[slug] == retained[slug], slug


@pytest.mark.django_db
def test_download_follows_the_current_module_state(admin_user, facility, stores, midday_clock):
    browser = DjangoClient()
    browser.force_login(admin_user)

    def download():
        """Body and footer hash of a successful download; they must match the rendered document."""
        response = browser.get("/gdpr/processing-records/")
        assert response.status_code == 200
        content = response.content.decode()
        match = FOOTER.search(content)
        assert match, content[-300:]
        delivered = (content[: match.start()], match["hash"])
        assert delivered == _render("processing-records", facility)
        return delivered

    _set_modules(facility, feature_time_budget=True)
    active = download()
    assert "| Zeitbudget |" in active[0]

    _set_modules(facility, feature_time_budget=False)
    off = download()
    assert "Zeitbudget" not in off[0]
    assert "| Kontaktdaten |" in off[0]

    stores["case budget"]()
    budget = Case.objects.get(facility=facility, time_budget_minutes__isnull=False)
    assert budget.time_budget_minutes == 90
    retained = download()
    assert "| Zeitbudget (Bestandsdaten) | Fallbudgets, gespeichert aus einer früheren Nutzung" in retained[0]

    _set_modules(facility, feature_time_budget=True)
    assert download() == active
    assert len({active[1], off[1], retained[1]}) == 3
    # The active documents do not depend on stored budgets: read the budget itself again.
    assert list(Case.objects.filter(facility=facility).values_list("pk", "time_budget_minutes")) == [(budget.pk, 90)]


class TestBlockSelection:
    TEXT = (
        "a\n{% time_budget active %}\nb\n{% end time_budget %}\n"
        "{% time_budget off retained %}\nc\n{% end time_budget %}\nd\n"
    )

    @pytest.mark.parametrize(
        ("state", "expected"), [("active", "a\nb\nd\n"), ("off", "a\nc\nd\n"), ("retained", "a\nc\nd\n")]
    )
    def test_keeps_only_the_lines_of_the_state(self, state, expected):
        assert dsgvo_package._select_time_budget_blocks(self.TEXT, state) == expected

    def test_text_without_blocks_is_unchanged(self):
        assert dsgvo_package._select_time_budget_blocks("a\n{{ facility_name }}\n", "off") == "a\n{{ facility_name }}\n"

    @pytest.mark.parametrize(
        "text",
        [
            "{% time_budget unknown %}\nb\n{% end time_budget %}\n",
            "{% time_budget active %}\nb\n",
            "b\n{% end time_budget %}\n",
            "{% time_budget active %}\n{% time_budget off %}\nb\n{% end time_budget %}\n{% end time_budget %}\n",
            "{% time_budget  active %}\nb\n{% end time_budget %}\n",
            "{% end time_budget%}\n",
        ],
    )
    def test_malformed_blocks_fail_loudly(self, text):
        with pytest.raises(ValueError):
            dsgvo_package._select_time_budget_blocks(text, "active")

    def test_unknown_state_fails_loudly(self):
        with pytest.raises(ValueError):
            dsgvo_package._select_time_budget_blocks("a\n", "paused")
