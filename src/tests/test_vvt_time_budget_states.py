"""The processing records in the application and the downloaded ones agree on the time budget (Refs #3317).

The list under ``/system/processing-records/`` covers the whole installation
and cannot follow one facility. It therefore names each time budget statement
together with the state in which the download of a facility makes it: module
in effect, or switched off with records of an earlier use. The goal link
belongs to the goals module and is named apart from both.
"""

import pytest
from django.utils import translation

from core.services.client import dsgvo_package
from core.services.compliance import PROCESSING_ACTIVITIES
from tests.test_dsgvo_time_budget_state import (  # noqa: F401 - stores is a fixture
    GOAL_LINK_ROW,
    MODULE_WORDS,
    RECORD_KINDS,
    _flat,
    _fresh,
    _named_records,
    _render,
    _rows,
    _section,
    _set_modules,
    stores,
)

ACTIVE = "Bei aktivem Zeitbudget: "
RETAINED = (
    "Bei ausgeschaltetem Zeitbudget, auch wenn es ruht, weil das Modul „Fälle“ oder „Personen“ ausgeschaltet ist: "
)
RESTING_REASON = "weil das Modul „Fälle“ oder „Personen“ ausgeschaltet ist"
NOTHING_NEW = "neue Angaben speichert der Server nicht"
EARLIER_USE = "aus einer früheren Nutzung"


def _case_data():
    """Purpose and data categories of the case data activity, as the German page shows them."""
    activity = next(entry for entry in PROCESSING_ACTIVITIES if entry["id"] == "falldaten")
    with translation.override("de"):
        return _flat(str(activity["purpose"])), [str(category) for category in activity["data_categories"]]


def _statement(entries, condition):
    """The one entry made under ``condition``, without the condition."""
    matches = [entry for entry in entries if entry.startswith(condition)]
    assert len(matches) == 1, matches
    return matches[0].removeprefix(condition)


@pytest.mark.django_db
class TestActive:
    def test_the_category_reads_like_the_downloaded_row(self, facility):
        _set_modules(facility, feature_time_budget=True)
        body, _ = _render("processing-records", facility)
        _, categories = _case_data()

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "active"
        assert _rows(body, "### 1.3", "### 1.4")["Zeitbudget"] == (
            f"| Zeitbudget | {_statement(categories, ACTIVE)} | Nein |"
        )

    def test_the_purpose_reads_like_the_downloaded_purpose(self, facility):
        _set_modules(facility, feature_time_budget=True)
        body, _ = _render("processing-records", facility)
        purpose, _ = _case_data()
        downloaded = _flat(_section(body, "### 1.1", "### 1.2")).split("- Zeitbudget (Modul eingeschaltet): ")

        assert len(downloaded) == 2
        assert "Zeitauswertung" in downloaded[1]
        assert purpose.endswith(f" {ACTIVE}{downloaded[1]}.")


@pytest.mark.django_db
class TestRetained:
    @pytest.mark.parametrize("kind", RECORD_KINDS)
    def test_the_category_covers_the_kind_the_download_names(self, facility, stores, kind):  # noqa: F811
        _set_modules(facility, feature_time_budget=False)
        stores[kind]()
        body, _ = _render("processing-records", facility)
        row = _rows(body, "### 1.3", "### 1.4")["Zeitbudget (Bestandsdaten)"]
        _, categories = _case_data()
        retained = _statement(categories, RETAINED)

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "retained"
        assert _named_records("processing-records", body) in retained
        for clause in (EARLIER_USE, NOTHING_NEW):
            assert clause in row and clause in retained, clause
        assert RESTING_REASON in row and RESTING_REASON in RETAINED

    def test_the_category_lists_the_kinds_as_a_download_with_all_of_them(self, facility, stores):  # noqa: F811
        _set_modules(facility, feature_time_budget=False)
        for kind in RECORD_KINDS:
            stores[kind]()
        body, _ = _render("processing-records", facility)
        named = _named_records("processing-records", body)
        _, categories = _case_data()

        assert dsgvo_package._time_budget(_fresh(facility))[1] == tuple(dsgvo_package.TIME_BUDGET_RECORD_KINDS)
        assert _statement(categories, RETAINED) == (
            f"als Bestandsdaten, soweit {EARLIER_USE} gespeichert, {named}; {NOTHING_NEW}"
        )


@pytest.mark.django_db
class TestOff:
    def test_no_statement_about_the_module_stands_without_its_state(self, facility):
        _set_modules(facility, feature_time_budget=False)
        body, _ = _render("processing-records", facility)
        purpose, categories = _case_data()

        assert dsgvo_package._time_budget_state(_fresh(facility)) == "off"
        for word in MODULE_WORDS:
            assert word not in body, word
            assert word not in purpose.split(ACTIVE)[0], word
            for category in categories:
                assert word not in category or category.startswith((ACTIVE, RETAINED)), category
        assert purpose.count(ACTIVE) == 1


@pytest.mark.django_db
@pytest.mark.parametrize("goals", [True, False])
@pytest.mark.parametrize("state", ["active", "off", "retained"])
def test_the_goal_link_reads_the_same_in_every_state(facility, stores, state, goals):  # noqa: F811
    _set_modules(facility, feature_goals=goals, feature_time_budget=state == "active")
    if state == "retained":
        stores["case budget"]()
    body, _ = _render("processing-records", facility)
    _, categories = _case_data()

    assert dsgvo_package._time_budget_state(_fresh(facility)) == state
    assert GOAL_LINK_ROW in _rows(body, "### 1.3", "### 1.4")["Kontaktdaten"]
    assert [category for category in categories if "Zielbezug" in category] == [GOAL_LINK_ROW]


def test_the_purpose_follows_the_language_of_the_page():
    """Both sentences of the purpose are translated when the page renders, not when the list is imported."""
    activity = next(entry for entry in PROCESSING_ACTIVITIES if entry["id"] == "falldaten")
    with translation.override("de"):
        german = str(activity["purpose"])
    general, _, time_budget = german.partition(f" {ACTIVE}")
    time_budget_sentence = f"{ACTIVE}{time_budget}"
    with translation.override("en"):
        english = str(activity["purpose"])
        translated = (translation.gettext(general), translation.gettext(time_budget_sentence))

    assert time_budget
    assert translated[0] != general and translated[1] != time_budget_sentence
    assert english == " ".join(translated)
