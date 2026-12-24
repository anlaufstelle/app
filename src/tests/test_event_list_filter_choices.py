"""Person and case choices of the contacts filter: bounded search, resolution of direct links.

The filter page must not render every person and case of the facility. Both
choices are searched through their own endpoints (at most 30 hits); a direct
filter link resolves only the requested, readable record of the facility.
Refs #3343
"""

import re
from uuid import uuid4

import pytest
from django.urls import reverse
from django.utils.translation import gettext, override

from core.models import Case, Client, Event
from core.services.events.list_filters import event_filter_cases, event_filter_clients, event_list_options

pytestmark = pytest.mark.django_db

LIMIT = 30
MORE_HEADER = "X-More-Results"


def _people(facility, user, count, prefix="Wahl"):
    return Client.objects.bulk_create(
        [
            Client(
                facility=facility,
                pseudonym=f"{prefix}-{index:03d}",
                contact_stage=Client.ContactStage.IDENTIFIED,
                created_by=user,
            )
            for index in range(count)
        ]
    )


def _cases(facility, people, user, prefix="Akte"):
    return Case.objects.bulk_create(
        [
            Case(facility=facility, client=person, title=f"{prefix} {index:03d}", created_by=user)
            for index, person in enumerate(people)
        ]
    )


def _list(client, user, params=None):
    client.force_login(user)
    return client.get(reverse("core:event_list"), params or {})


def _search(client, user, kind, query=""):
    client.force_login(user)
    return client.get(reverse(f"core:event_filter_{kind}"), {"q": query})


def _labels(response):
    assert response.status_code == 200
    return [item["label"] for item in response.json()]


def _hidden_value(body, name):
    match = re.search(rf'<input[^>]*type="hidden"[^>]*name="{name}"[^>]*>', body)
    assert match, f"no hidden {name} input"
    value = re.search(r'\svalue="([^"]*)"', match.group(0))
    return value.group(1) if value else ""


class TestListPage:
    def test_page_renders_no_person_or_case_options(self, client, facility, staff_user, sample_event):
        people = _people(facility, staff_user, LIMIT + 5)
        cases = _cases(facility, people, staff_user)
        response = _list(client, staff_user)
        body = response.content.decode()
        assert response.status_code == 200
        assert not any(f'value="{person.pk}"' in body for person in people)
        assert not any(f'value="{case.pk}"' in body for case in cases)
        assert "Wahl-000" not in body
        assert "Akte 000" not in body
        assert response.context["clients"] == []
        assert response.context["cases"] == []
        assert reverse("core:event_filter_clients") in body
        assert reverse("core:event_filter_cases") in body

    def test_search_fields_are_keyboard_comboboxes_with_clear_buttons(self, client, staff_user, sample_event):
        body = _list(client, staff_user).content.decode()
        for name in ("client", "case"):
            field = re.search(rf'<input[^>]*id="event-{name}-search"[^>]*>', body, re.S)
            assert field, name
            for attribute in (
                'role="combobox"',
                'aria-autocomplete="list"',
                f'aria-controls="event-{name}-list"',
                "@keydown.arrow-down.prevent",
                "@keydown.arrow-up.prevent",
                "@keydown.enter.prevent",
                "@keydown.escape",
            ):
                assert attribute in field.group(0), (name, attribute)
            assert f'<label for="event-{name}-search"' in body
            assert f'data-filter-autocomplete-clear="{name}"' in body

    def test_assistant_gets_no_case_search(self, client, assistant_user, sample_event):
        body = _list(client, assistant_user).content.decode()
        assert 'id="event-client-search"' in body
        assert 'id="event-case-search"' not in body
        assert reverse("core:event_filter_cases") not in body

    def test_direct_link_shows_the_selected_names(self, client, facility, staff_user, sample_event):
        case = Case.objects.create(facility=facility, client=sample_event.client, title="Winterquartier")
        Event.objects.filter(pk=sample_event.pk).update(case=case)
        params = {"client": str(sample_event.client_id), "case": str(case.pk)}
        response = _list(client, staff_user, params)
        body = response.content.decode()
        assert {event.pk for event in response.context["events"]} == {sample_event.pk}
        assert response.context["filters"]["client"] == str(sample_event.client_id)
        assert response.context["filters"]["case"] == str(case.pk)
        assert _hidden_value(body, "client") == str(sample_event.client_id)
        assert _hidden_value(body, "case") == str(case.pk)
        assert f'data-initial-pseudonym="{sample_event.client.pseudonym}"' in body
        assert 'data-initial-pseudonym="Winterquartier"' in body
        assert [item.pk for item in response.context["clients"]] == [sample_event.client_id]
        assert [item.pk for item in response.context["cases"]] == [case.pk]

    @pytest.mark.parametrize("variant", ["unknown", "broken", "foreign", "trashed", "inactive"])
    def test_unreadable_client_in_direct_link_shows_no_name(
        self, client, facility, staff_user, sample_event, foreign_client, variant
    ):
        hidden = Client.objects.create(facility=facility, pseudonym="Verborgen-01", created_by=staff_user)
        if variant == "trashed":
            Client.objects.filter(pk=hidden.pk).update(is_deleted=True)
        elif variant == "inactive":
            Client.objects.filter(pk=hidden.pk).update(is_active=False)
        value = {
            "unknown": str(uuid4()),
            "broken": "not-a-uuid",
            "foreign": str(foreign_client.pk),
            "trashed": str(hidden.pk),
            "inactive": str(hidden.pk),
        }[variant]
        response = _list(client, staff_user, {"client": value})
        body = response.content.decode()
        assert response.status_code == 200
        assert "client" not in response.context["filters"]
        assert {event.pk for event in response.context["events"]} == {sample_event.pk}
        assert foreign_client.pseudonym not in body
        assert "Verborgen-01" not in body
        assert _hidden_value(body, "client") == ""

    @pytest.mark.parametrize("variant", ["unknown", "foreign", "trashed", "person_trashed"])
    def test_unreadable_case_in_direct_link_shows_no_name(
        self, client, facility, staff_user, sample_event, foreign_case, variant
    ):
        person = Client.objects.create(facility=facility, pseudonym="Fallperson-01", created_by=staff_user)
        hidden = Case.objects.create(facility=facility, client=person, title="Verborgene Akte")
        if variant == "trashed":
            Case.objects.filter(pk=hidden.pk).update(is_deleted=True)
        elif variant == "person_trashed":
            Client.objects.filter(pk=person.pk).update(is_deleted=True)
        value = {
            "unknown": str(uuid4()),
            "foreign": str(foreign_case.pk),
            "trashed": str(hidden.pk),
            "person_trashed": str(hidden.pk),
        }[variant]
        response = _list(client, staff_user, {"case": value})
        body = response.content.decode()
        assert response.status_code == 200
        assert "case" not in response.context["filters"]
        assert foreign_case.title not in body
        assert "Verborgene Akte" not in body
        assert _hidden_value(body, "case") == ""

    def test_assistant_direct_case_link_shows_no_title(self, client, facility, assistant_user, sample_event):
        case = Case.objects.create(facility=facility, client=sample_event.client, title="Nur Fachkraft")
        response = _list(client, assistant_user, {"case": str(case.pk)})
        assert response.status_code == 200
        assert "case" not in response.context["filters"]
        assert b"Nur Fachkraft" not in response.content
        assert response.context["cases"] == []

    @pytest.mark.parametrize("module", ["clients", "cases"])
    def test_direct_link_of_a_disabled_module_shows_no_name(
        self, client, facility, staff_user, sample_event, settings_obj, module
    ):
        case = Case.objects.create(facility=facility, client=sample_event.client, title="Winterquartier")
        params = {"clients": {"client": str(sample_event.client_id)}, "cases": {"case": str(case.pk)}}[module]
        name = next(iter(params))
        enabled = _list(client, staff_user, params)
        assert enabled.context["filters"][name] == params[name]
        assert len(enabled.context[module]) == 1

        setattr(settings_obj, f"feature_{module}", False)
        settings_obj.save(update_fields=[f"feature_{module}"])
        response = _list(client, staff_user, params)
        assert response.status_code == 200
        assert name not in response.context["filters"]
        assert response.context[module] == []
        body = response.content.decode()
        assert f'id="event-{name}-search"' not in body
        assert {"clients": sample_event.client.pseudonym, "cases": case.title}[module] not in body


class TestOptionResolution:
    def test_options_resolve_only_the_requested_person_and_case(self, facility, staff_user):
        people = _people(facility, staff_user, 3)
        cases = _cases(facility, people, staff_user)
        options = event_list_options(facility, staff_user, {"client": str(people[1].pk), "case": str(cases[2].pk)})
        assert [item.pk for item in options["clients"]] == [people[1].pk]
        assert [item.pk for item in options["cases"]] == [cases[2].pk]
        other = event_list_options(facility, staff_user, {"client": str(people[0].pk)})
        assert [item.pk for item in other["clients"]] == [people[0].pk]
        assert other["cases"] == []

    def test_options_without_params_run_no_person_or_case_query(self, facility, staff_user, django_assert_num_queries):
        _cases(facility, _people(facility, staff_user, 2), staff_user)
        options = event_list_options(facility, staff_user)
        with django_assert_num_queries(0):
            assert options["clients"] == []
            assert options["cases"] == []


class TestDisabledModule:
    """The choices themselves are empty, whichever view or link asks for them."""

    @pytest.mark.parametrize("disabled", ["feature_clients", "feature_cases"])
    def test_choices_of_a_disabled_module_are_empty(self, facility, staff_user, settings_obj, disabled):
        person = _people(facility, staff_user, 1)[0]
        case = _cases(facility, [person], staff_user)[0]
        assert list(event_filter_clients(facility)) == [person]
        assert list(event_filter_cases(facility, staff_user)) == [case]

        setattr(settings_obj, disabled, False)
        settings_obj.save(update_fields=[disabled])
        facility.refresh_from_db()
        # Cases belong to people: without the person module there is no case choice either.
        assert list(event_filter_clients(facility)) == ([] if disabled == "feature_clients" else [person])
        assert list(event_filter_cases(facility, staff_user)) == []


class TestTruncatedHits:
    """Beyond the limit the answer says that there are more hits, without a number (Refs #3343)."""

    @pytest.mark.parametrize(("count", "more"), [(LIMIT, False), (LIMIT + 1, True)])
    @pytest.mark.parametrize("kind", ["clients", "cases"])
    @pytest.mark.parametrize("query", ["", "wahl"], ids=["all", "searched"])
    def test_more_hits_than_the_limit_are_announced(self, client, facility, staff_user, kind, count, more, query):
        people = _people(facility, staff_user, count)
        if kind == "cases":
            _cases(facility, people, staff_user, prefix="Wahl")
        response = _search(client, staff_user, kind, query)
        assert len(_labels(response)) == LIMIT
        assert response.headers.get(MORE_HEADER) == ("1" if more else None)

    @pytest.mark.parametrize("kind", ["clients", "cases"])
    def test_hidden_records_do_not_announce_more_hits(self, client, facility, staff_user, second_facility, kind):
        people = _people(facility, staff_user, LIMIT + 1)
        foreign = _people(second_facility, staff_user, 2)
        if kind == "cases":
            cases = _cases(facility, people, staff_user, prefix="Wahl")
            _cases(second_facility, foreign, staff_user, prefix="Wahl")
            Case.objects.filter(pk=cases[0].pk).update(is_deleted=True)
        else:
            Client.objects.filter(pk=people[0].pk).update(is_deleted=True)
        response = _search(client, staff_user, kind, "Wahl")
        assert len(_labels(response)) == LIMIT
        assert MORE_HEADER not in response.headers

    def test_hint_is_an_announced_text_outside_the_hit_list(self, client, staff_user, sample_event):
        body = _list(client, staff_user).content.decode()
        for name in ("client", "case"):
            field = body[body.index(f'data-field-id="event-{name}"') :]
            hint = re.search(r'<div role="status"[^>]*>\s*<p x-show="showsMoreHint"[^>]*>([^<]*)</p>\s*</div>', field)
            assert hint, name
            assert hint.group(1).strip() == "Weitere Treffer vorhanden, bitte die Suche verfeinern."
            # Placed before the list: the hint is no option and never inside the listbox.
            assert hint.end() < field.index('role="listbox"')
        with override("en"):
            assert gettext("Weitere Treffer vorhanden, bitte die Suche verfeinern.") == (
                "More matches available, please refine the search."
            )


@pytest.mark.parametrize("query", ["\x00", "Wahl\x00", "\x00Wahl"], ids=["only", "after", "before"])
@pytest.mark.parametrize("kind", ["clients", "cases"])
def test_nul_in_the_search_finds_nothing(client, facility, staff_user, kind, query):
    """PostgreSQL text holds no NUL, so the search has no hit instead of a server error (Refs #3343)."""
    _cases(facility, _people(facility, staff_user, 2), staff_user, prefix="Wahl")
    response = _search(client, staff_user, kind, query)
    assert _labels(response) == []


class TestClientSearch:
    def test_returns_at_most_thirty_matches_in_name_order(self, client, facility, staff_user):
        _people(facility, staff_user, LIMIT + 5)
        _people(facility, staff_user, 2, prefix="Anders")
        labels = _labels(_search(client, staff_user, "clients", "wahl"))
        assert len(labels) == LIMIT
        assert labels == [f"Wahl-{index:03d}" for index in range(LIMIT)]
        assert len(_labels(_search(client, staff_user, "clients", ""))) == LIMIT
        assert _labels(_search(client, staff_user, "clients", "Anders")) == ["Anders-000", "Anders-001"]

    def test_answer_carries_id_and_label_only(self, client, facility, staff_user):
        person = _people(facility, staff_user, 1)[0]
        assert _search(client, staff_user, "clients", "Wahl").json() == [{"id": str(person.pk), "label": "Wahl-000"}]

    def test_only_active_people_of_the_facility(self, client, facility, staff_user, foreign_client):
        visible, trashed, inactive = _people(facility, staff_user, 3)
        Client.objects.filter(pk=trashed.pk).update(is_deleted=True)
        Client.objects.filter(pk=inactive.pk).update(is_active=False)
        Client.objects.filter(pk=foreign_client.pk).update(pseudonym="Wahl-fremd")
        assert _labels(_search(client, staff_user, "clients", "Wahl")) == [visible.pseudonym]

    def test_assistant_may_search_people(self, client, facility, assistant_user, staff_user):
        _people(facility, staff_user, 1)
        assert _labels(_search(client, assistant_user, "clients", "Wahl")) == ["Wahl-000"]

    def test_account_without_facility_role_is_refused(self, client, facility, staff_user, super_admin_user):
        _people(facility, staff_user, 1)
        response = _search(client, super_admin_user, "clients", "Wahl")
        assert response.status_code == 403
        assert b"Wahl-000" not in response.content

    def test_anonymous_request_redirects_to_login(self, client, facility, staff_user):
        _people(facility, staff_user, 1)
        response = client.get(reverse("core:event_filter_clients"), {"q": "Wahl"})
        assert response.status_code == 302
        assert b"Wahl-000" not in response.content

    def test_disabled_person_module_answers_not_found(self, client, facility, staff_user, settings_obj):
        _people(facility, staff_user, 1)
        settings_obj.feature_clients = False
        settings_obj.save(update_fields=["feature_clients"])
        response = _search(client, staff_user, "clients", "Wahl")
        assert response.status_code == 404


class TestCaseSearch:
    def test_returns_at_most_thirty_matches_in_title_order(self, client, facility, staff_user):
        _cases(facility, _people(facility, staff_user, LIMIT + 5), staff_user)
        labels = _labels(_search(client, staff_user, "cases", "akte"))
        assert len(labels) == LIMIT
        assert labels == [f"Akte {index:03d}" for index in range(LIMIT)]
        assert len(_labels(_search(client, staff_user, "cases", ""))) == LIMIT

    def test_only_live_cases_of_the_facility(self, client, facility, staff_user, foreign_case):
        people = _people(facility, staff_user, 4)
        visible, trashed, person_trashed, person_inactive = _cases(facility, people, staff_user)
        Case.objects.filter(pk=trashed.pk).update(is_deleted=True)
        Client.objects.filter(pk=people[2].pk).update(is_deleted=True)
        Client.objects.filter(pk=people[3].pk).update(is_active=False)
        Case.objects.filter(pk=foreign_case.pk).update(title="Akte fremd")
        assert _search(client, staff_user, "cases", "Akte").json() == [{"id": str(visible.pk), "label": visible.title}]

    def test_assistant_is_refused(self, client, facility, assistant_user, staff_user):
        _cases(facility, _people(facility, staff_user, 1), staff_user)
        response = _search(client, assistant_user, "cases", "Akte")
        assert response.status_code == 403
        assert b"Akte 000" not in response.content

    def test_disabled_case_module_answers_not_found(self, client, facility, staff_user, settings_obj):
        _cases(facility, _people(facility, staff_user, 1), staff_user)
        settings_obj.feature_cases = False
        settings_obj.save(update_fields=["feature_cases"])
        response = _search(client, staff_user, "cases", "Akte")
        assert response.status_code == 404


def test_saved_filter_chip_names_the_selected_person(facility, staff_user, sample_event):
    from core.services.saved_list_filters import saved_filter_preview

    chips = saved_filter_preview("events", {"client": str(sample_event.client_id)}, facility, staff_user)
    assert f"Person: {sample_event.client.pseudonym}" in [chip["label"] for chip in chips]


@pytest.mark.parametrize("kind", ["clients", "cases"])
def test_search_is_limited_to_thirty_requests_per_minute(client, facility, staff_user, ratelimit_enabled, kind):
    """The search must not serve as a fast way to read out every name (30 per minute and account)."""
    client.force_login(staff_user)
    url = reverse(f"core:event_filter_{kind}")
    assert [client.get(url, {"q": "W"}).status_code for _ in range(31)] == [200] * 30 + [429]
