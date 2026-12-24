"""List rows read their shared lookups once per page, not once per row (Refs #3367).

Each check renders a list with few rows and again with more rows and compares
the query counts: the count must not grow with the rows. Next to every count
check sit the visibility checks of the same surface (role without read right,
foreign facility, missing field template), which hold before and after the
lookups were bundled.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.template.loader import render_to_string
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import Activity, Case, DocumentType, DocumentTypeField, Episode, Event, FieldTemplate, User, WorkItem
from core.models import Client as ClientModel
from core.services.account_labels import ACCOUNT_STATE_TEXT
from core.services.case.episodes import episode_cards_context
from core.services.dashboard import log_activity
from core.services.dynamic_data import build_dynamic_data_context
from core.services.events import build_feed_items
from core.services.system.offline import _hidden_read_slugs, _visible_data_fields, build_client_offline_bundle
from tests._factories import make_event

pytestmark = pytest.mark.django_db

INBOX = "core:workitem_inbox"
INBOX_ALL = {"assigned_to": "all"}


def _count_queries(client, url, params):
    with CaptureQueriesContext(connection) as captured:
        response = client.get(url, params)
    assert response.status_code == 200
    return len(captured), response.content.decode()


@pytest.fixture
def task_type(facility):
    """Task type with one assigned field; the stored values add removed fields."""
    doc_type = DocumentType.objects.create(
        facility=facility, name="Task details", entity_type=DocumentType.EntityType.WORKITEM
    )
    assigned = FieldTemplate.objects.create(facility=facility, name="Current detail", slug="current", field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type, field_template=assigned, sort_order=0)
    return doc_type


@pytest.fixture
def removed_field(facility):
    """A field of this facility that is no longer assigned to the task type."""
    return FieldTemplate.objects.create(facility=facility, name="Former detail", slug="former", field_type="text")


def _make_tasks(facility, user, doc_type, count, data_json):
    return [
        WorkItem.objects.create(
            facility=facility,
            created_by=user,
            assigned_to=user,
            item_type=WorkItem.ItemType.TASK,
            status=WorkItem.Status.OPEN,
            title=f"Task {i}",
            document_type=doc_type,
            data_json=dict(data_json),
        )
        for i in range(count)
    ]


class TestTaskCardsRemovedFields:
    """Task cards resolve removed fields once per page (``resolve_orphan_field_templates``)."""

    def test_query_count_does_not_grow_with_the_cards(self, client, facility, staff_user, task_type, removed_field):
        data = {"current": "Now", removed_field.slug: "Before"}
        client.force_login(staff_user)
        _make_tasks(facility, staff_user, task_type, 2, data)
        _count_queries(client, reverse(INBOX), INBOX_ALL)
        few, _ = _count_queries(client, reverse(INBOX), INBOX_ALL)

        _make_tasks(facility, staff_user, task_type, 6, data)
        many, content = _count_queries(client, reverse(INBOX), INBOX_ALL)

        assert content.count("Former detail") == 8
        assert many == few

    def test_query_count_does_not_grow_with_cards_of_mixed_types(
        self, client, facility, staff_user, task_type, removed_field
    ):
        """The second type has no fields, so it names the field of the first type as removed."""
        bare_type = DocumentType.objects.create(
            facility=facility, name="Bare task", entity_type=DocumentType.EntityType.WORKITEM
        )
        data = {"current": "Now", removed_field.slug: "Before"}
        client.force_login(staff_user)
        _make_tasks(facility, staff_user, task_type, 2, data)
        _make_tasks(facility, staff_user, bare_type, 2, data)
        _count_queries(client, reverse(INBOX), INBOX_ALL)
        few, _ = _count_queries(client, reverse(INBOX), INBOX_ALL)

        _make_tasks(facility, staff_user, task_type, 4, data)
        _make_tasks(facility, staff_user, bare_type, 4, data)
        many, content = _count_queries(client, reverse(INBOX), INBOX_ALL)

        assert content.count("Current detail") == 12
        assert content.count("Former detail") == 12
        assert many == few

    def test_high_removed_field_stays_hidden_from_a_role_without_read_right(
        self, client, facility, staff_user, lead_user, task_type, removed_field
    ):
        removed_field.sensitivity = DocumentType.Sensitivity.HIGH
        removed_field.save()
        _make_tasks(facility, staff_user, task_type, 3, {removed_field.slug: "Sealed value"})

        client.force_login(staff_user)
        _, staff_content = _count_queries(client, reverse(INBOX), INBOX_ALL)
        client.force_login(lead_user)
        _, lead_content = _count_queries(client, reverse(INBOX), INBOX_ALL)

        assert "Former detail" in staff_content
        assert "Sealed value" not in staff_content
        assert lead_content.count("Sealed value") == 3

    def test_missing_template_counts_as_high_even_with_a_foreign_namesake(
        self, client, facility, second_facility, staff_user, lead_user, task_type
    ):
        """A slug without a template of this facility is gated as HIGH.

        The other facility's normal template under the same slug does not apply.
        """
        FieldTemplate.objects.create(facility=second_facility, name="Foreign detail", slug="gone", field_type="text")
        _make_tasks(facility, staff_user, task_type, 3, {"gone": "Unbound value"})

        client.force_login(staff_user)
        _, staff_content = _count_queries(client, reverse(INBOX), INBOX_ALL)
        client.force_login(lead_user)
        _, lead_content = _count_queries(client, reverse(INBOX), INBOX_ALL)

        assert "Foreign detail" not in staff_content + lead_content
        assert "Unbound value" not in staff_content
        assert lead_content.count("Unbound value") == 3


class TestCompactTaskCards:
    """The compact cards of dashboard, client page and focus box read nothing per card."""

    def _make_cards(self, facility, user, person, doc_type, count):
        today = timezone.localdate()
        for task in _make_tasks(facility, user, doc_type, count, {"current": "Now", "former": "Before"}):
            task.client = person
            task.due_date = today
            task.remind_at = today
            task.priority = WorkItem.Priority.URGENT
            task.recurrence = WorkItem.Recurrence.WEEKLY
            task.save()

    @pytest.mark.parametrize(
        ("url_name", "section", "few_cards", "many_cards"),
        [
            # The dashboard shows at most three own tasks, the focus box eight.
            pytest.param("core:dashboard", 'aria-labelledby="dashboard-my-tasks-heading"', 1, 3, id="my-tasks"),
            pytest.param("core:client_detail", None, 2, 8, id="client-page"),
            pytest.param("core:zeitstrom_focus_box_partial", None, 2, 8, id="focus-box"),
        ],
    )
    def test_query_count_does_not_grow_with_the_cards(
        self,
        client,
        facility,
        staff_user,
        client_identified,
        task_type,
        removed_field,
        url_name,
        section,
        few_cards,
        many_cards,
    ):
        url = reverse(url_name, args=[client_identified.pk] if url_name == "core:client_detail" else [])

        def shown_cards(content):
            if section is not None:
                content = content.split(section, 1)[1].split("</section>", 1)[0]
            return content.count('id="workitem-')

        client.force_login(staff_user)
        self._make_cards(facility, staff_user, client_identified, task_type, few_cards)
        _count_queries(client, url, {})
        few, few_content = _count_queries(client, url, {})

        self._make_cards(facility, staff_user, client_identified, task_type, many_cards - few_cards)
        many, many_content = _count_queries(client, url, {})

        assert (shown_cards(few_content), shown_cards(many_content)) == (few_cards, many_cards)
        assert many == few


SEARCH = "core:search"
CARD = 'data-testid="event-card-toggle"'


def _make_events(facility, user, doc_type, person, count, data_json=None):
    return [
        make_event(
            facility=facility,
            client=person,
            document_type=doc_type,
            occurred_at=timezone.now(),
            data_json=dict(data_json or {}),
            created_by=user,
        )
        for _ in range(count)
    ]


class TestSearchEventCards:
    """Event cards of the search page name their recording account without a read per card."""

    def test_query_count_does_not_grow_with_the_cards(
        self, client, facility, staff_user, doc_type_contact, client_identified
    ):
        params = {"q": client_identified.pseudonym, "type": "event"}
        client.force_login(staff_user)
        _make_events(facility, staff_user, doc_type_contact, client_identified, 2)
        _count_queries(client, reverse(SEARCH), params)
        few, _ = _count_queries(client, reverse(SEARCH), params)

        _make_events(facility, staff_user, doc_type_contact, client_identified, 6)
        many, content = _count_queries(client, reverse(SEARCH), params)

        assert content.count(CARD) == 8
        assert content.count(str(staff_user)) >= 8
        assert many == few

    def test_foreign_facility_and_role_without_read_right_stay_out(
        self, client, facility, second_facility, staff_user, lead_user, client_identified, doc_type_contact
    ):
        sealed_type = DocumentType.objects.create(
            facility=facility, name="Sealed contact", sensitivity=DocumentType.Sensitivity.HIGH
        )
        foreign_type = DocumentType.objects.create(facility=second_facility, name="Foreign contact")
        foreign_person = ClientModel.objects.create(facility=second_facility, pseudonym=client_identified.pseudonym)
        _make_events(facility, staff_user, doc_type_contact, client_identified, 1)
        _make_events(facility, lead_user, sealed_type, client_identified, 1)
        _make_events(second_facility, None, foreign_type, foreign_person, 1)
        params = {"q": client_identified.pseudonym, "type": "event"}

        client.force_login(staff_user)
        _, staff_content = _count_queries(client, reverse(SEARCH), params)
        client.force_login(lead_user)
        _, lead_content = _count_queries(client, reverse(SEARCH), params)

        assert staff_content.count(CARD) == 1
        assert "Sealed contact" not in staff_content
        assert lead_content.count(CARD) == 2
        assert "Sealed contact" in lead_content
        assert "Foreign contact" not in staff_content + lead_content

    def test_query_count_does_not_grow_with_cards_of_mixed_types(
        self, client, facility, staff_user, lead_user, doc_type_contact, client_identified
    ):
        """One of the types is sealed for the role; its events add neither a card nor a read."""
        other_type = DocumentType.objects.create(facility=facility, name="Other contact")
        sealed_type = DocumentType.objects.create(
            facility=facility, name="Sealed contact", sensitivity=DocumentType.Sensitivity.HIGH
        )

        def add_events(count):
            _make_events(facility, staff_user, doc_type_contact, client_identified, count)
            _make_events(facility, lead_user, other_type, client_identified, count)
            _make_events(facility, lead_user, sealed_type, client_identified, count)

        params = {"q": client_identified.pseudonym, "type": "event"}
        client.force_login(staff_user)
        add_events(1)
        _count_queries(client, reverse(SEARCH), params)
        few, _ = _count_queries(client, reverse(SEARCH), params)

        add_events(3)
        many, content = _count_queries(client, reverse(SEARCH), params)

        assert content.count(CARD) == 8
        assert "Sealed contact" not in content
        assert many == few

    def test_account_of_another_facility_is_not_named(
        self, client, facility, second_facility, staff_user, doc_type_contact, client_identified
    ):
        """An account that moved on stays the recorder, but the card no longer names it."""
        recorder = User.objects.create_user(
            username="moved-recorder", display_name="Moved Recorder", role=User.Role.STAFF, facility=facility
        )
        _make_events(facility, recorder, doc_type_contact, client_identified, 1)
        params = {"q": client_identified.pseudonym, "type": "event"}
        client.force_login(staff_user)
        _, before = _count_queries(client, reverse(SEARCH), params)

        User.objects.filter(pk=recorder.pk).update(facility=second_facility)
        _, after = _count_queries(client, reverse(SEARCH), params)

        assert before.count(CARD) == after.count(CARD) == 1
        assert "Moved Recorder" in before
        assert "Moved Recorder" not in after
        assert "moved-recorder" not in after
        assert str(ACCOUNT_STATE_TEXT["unavailable"]) in after


def _log_case_activities(facility, user, person, count):
    for i in range(count):
        case = Case.objects.create(facility=facility, client=person, title=f"Case {i}", created_by=user)
        log_activity(
            facility=facility,
            actor=user,
            verb=Activity.Verb.UPDATED,
            target=case,
            action=Activity.Action.CASE_CLOSED,
        )


def _render_activity_feed(facility, user):
    items = build_feed_items(facility, timezone.localdate(), "activities", user=user)
    with CaptureQueriesContext(connection) as captured:
        html = render_to_string("core/zeitstrom/partials/feed_list.html", {"feed_items": items})
    return len(captured), html


class TestTimelineActivityCards:
    """Activity cards of the timeline link their loaded target without reading it again."""

    def test_query_count_does_not_grow_with_the_cards(self, facility, staff_user, client_identified):
        _log_case_activities(facility, staff_user, client_identified, 2)
        _render_activity_feed(facility, staff_user)
        few, _ = _render_activity_feed(facility, staff_user)

        _log_case_activities(facility, staff_user, client_identified, 6)
        many, html = _render_activity_feed(facility, staff_user)

        assert html.count("/cases/") == 8
        assert many == few

    def test_query_count_does_not_grow_with_cards_of_mixed_types(
        self, facility, staff_user, client_identified, doc_type_contact, task_type
    ):
        def add_activities(count):
            _log_case_activities(facility, staff_user, client_identified, count)
            events = _make_events(facility, staff_user, doc_type_contact, client_identified, count)
            tasks = _make_tasks(facility, staff_user, task_type, count, {})
            for target, action in [
                *((client_identified, Activity.Action.CLIENT_UPDATED) for _ in range(count)),
                *((event, Activity.Action.EVENT_CREATED) for event in events),
                *((task, Activity.Action.WORKITEM_UPDATED) for task in tasks),
            ]:
                log_activity(
                    facility=facility, actor=staff_user, verb=Activity.Verb.UPDATED, target=target, action=action
                )

        def feed_queries():
            with CaptureQueriesContext(connection) as captured:
                _, html = _render_activity_feed(facility, staff_user)
            return len(captured), html

        add_activities(1)
        feed_queries()
        few, _ = feed_queries()

        add_activities(3)
        many, html = feed_queries()

        for path in ("/cases/", "/clients/", "/events/", "/workitems/"):
            assert html.count(f'href="{path}') == 4, path
        assert many == few

    @pytest.mark.parametrize("loaded_by", ["prefetched", "target_loaded"])
    def test_target_of_another_facility_gets_no_link(self, facility, second_facility, staff_user, loaded_by):
        """Both ways to read a loaded target compare its facility with that of the activity."""
        from core.templatetags.core_tags import activity_target_url

        def make_targets(owner):
            person = ClientModel.objects.create(facility=owner, pseudonym=f"Person {owner.name}")
            doc_type = DocumentType.objects.create(facility=owner, name=f"Contact {owner.name}")
            return [
                Case.objects.create(facility=owner, client=person, title=f"Case {owner.name}"),
                person,
                *_make_events(owner, None, doc_type, person, 1),
                WorkItem.objects.create(facility=owner, item_type=WorkItem.ItemType.TASK, title=f"Task {owner.name}"),
            ]

        def links(targets):
            return [
                activity_target_url(
                    log_activity(
                        facility=facility,
                        actor=staff_user,
                        verb=Activity.Verb.UPDATED,
                        target=target,
                        action=Activity.Action.LEGACY_REDACTED,
                    ),
                    **{loaded_by: True},
                )
                for target in targets
            ]

        own = make_targets(facility)

        assert links(make_targets(second_facility)) == ["", "", "", ""]
        assert links(own) == [
            reverse(f"core:{name}_detail", args=[target.pk])
            for name, target in zip(("case", "client", "event", "workitem"), own, strict=True)
        ]

    def test_trashed_event_keeps_its_link_on_a_loaded_target(
        self, facility, staff_user, client_identified, doc_type_contact
    ):
        """The timeline shows readable events from the trash with their link; the facility check keeps that."""
        (event,) = _make_events(facility, staff_user, doc_type_contact, client_identified, 1)
        log_activity(
            facility=facility,
            actor=staff_user,
            verb=Activity.Verb.UPDATED,
            target=event,
            action=Activity.Action.EVENT_CREATED,
        )
        Event.objects.filter(pk=event.pk).update(is_deleted=True)

        _, html = _render_activity_feed(facility, staff_user)

        assert reverse("core:event_detail", args=[event.pk]) in html

    def test_trashed_case_keeps_no_link_on_a_loaded_target(self, facility, staff_user, client_identified):
        from core.services.dashboard.activity import activity_target_prefetch
        from core.templatetags.core_tags import activity_target_url

        _log_case_activities(facility, staff_user, client_identified, 2)
        trashed = Case.objects.get(title="Case 0")
        Case.objects.filter(pk=trashed.pk).update(is_deleted=True)
        activities = list(
            Activity.objects.for_facility(facility)
            .select_related("target_type")
            .prefetch_related(activity_target_prefetch())
            .order_by("occurred_at")
        )

        urls = {activity.target_id: activity_target_url(activity, target_loaded=True) for activity in activities}

        assert urls[trashed.pk] == ""
        live = Case.objects.get(title="Case 1")
        assert urls[live.pk] == reverse("core:case_detail", args=[live.pk])

    def test_role_without_case_right_and_foreign_facility_see_no_case_card(
        self, facility, second_facility, staff_user, assistant_user, client_identified
    ):
        _log_case_activities(facility, staff_user, client_identified, 2)
        foreign_person = ClientModel.objects.create(facility=second_facility, pseudonym="Foreign-01")
        foreign_case = Case.objects.create(facility=second_facility, client=foreign_person, title="Foreign case")
        log_activity(
            facility=second_facility,
            actor=None,
            verb=Activity.Verb.UPDATED,
            target=foreign_case,
            action=Activity.Action.CASE_CLOSED,
        )

        _, assistant_html = _render_activity_feed(facility, assistant_user)
        _, staff_html = _render_activity_feed(facility, staff_user)

        assert "/cases/" not in assistant_html
        assert staff_html.count("/cases/") == 2
        assert str(foreign_case.pk) not in staff_html


@pytest.fixture
def episode_type(facility):
    """Episode type with one assigned field; the stored values add removed fields."""
    doc_type = DocumentType.objects.create(
        facility=facility, name="Episode details", entity_type=DocumentType.EntityType.EPISODE
    )
    assigned = FieldTemplate.objects.create(facility=facility, name="Current detail", slug="current", field_type="text")
    DocumentTypeField.objects.create(document_type=doc_type, field_template=assigned, sort_order=0)
    return doc_type


def _make_episodes(case, user, doc_type, count, data_json):
    for i in range(count):
        Episode.objects.create(
            case=case,
            title=f"Episode {i}",
            started_at=timezone.localdate(),
            created_by=user,
            document_type=doc_type,
            data_json=dict(data_json),
        )


class TestEpisodeCards:
    """Episode cards of the case file read type, assignments and removed fields once per page."""

    def _open_case_file(self, client, user, case):
        client.force_login(user)
        return _count_queries(client, reverse("core:case_detail", args=[case.pk]), {})

    def test_query_count_does_not_grow_with_the_cards(self, client, staff_user, case_open, episode_type, removed_field):
        data = {"current": "Now", removed_field.slug: "Before"}
        _make_episodes(case_open, staff_user, episode_type, 2, data)
        self._open_case_file(client, staff_user, case_open)
        few, _ = self._open_case_file(client, staff_user, case_open)

        _make_episodes(case_open, staff_user, episode_type, 6, data)
        many, content = self._open_case_file(client, staff_user, case_open)

        assert content.count("Current detail") == 8
        assert content.count("Former detail") == 8
        assert many == few

    def test_query_count_does_not_grow_with_cards_of_mixed_types(
        self, client, facility, staff_user, case_open, episode_type, removed_field
    ):
        """The second type has no fields, so it names the field of the first type as removed."""
        bare_type = DocumentType.objects.create(
            facility=facility, name="Bare episode", entity_type=DocumentType.EntityType.EPISODE
        )
        data = {"current": "Now", removed_field.slug: "Before"}
        _make_episodes(case_open, staff_user, episode_type, 2, data)
        _make_episodes(case_open, staff_user, bare_type, 2, data)
        self._open_case_file(client, staff_user, case_open)
        few, _ = self._open_case_file(client, staff_user, case_open)

        _make_episodes(case_open, staff_user, episode_type, 4, data)
        _make_episodes(case_open, staff_user, bare_type, 4, data)
        many, content = self._open_case_file(client, staff_user, case_open)

        assert content.count("Current detail") == 12
        assert content.count("Former detail") == 12
        assert many == few

    def test_high_removed_field_stays_hidden_from_a_role_without_read_right(
        self, client, staff_user, lead_user, case_open, episode_type, removed_field
    ):
        removed_field.sensitivity = DocumentType.Sensitivity.HIGH
        removed_field.save()
        _make_episodes(case_open, staff_user, episode_type, 3, {removed_field.slug: "Sealed value"})

        _, staff_content = self._open_case_file(client, staff_user, case_open)
        _, lead_content = self._open_case_file(client, lead_user, case_open)

        assert staff_content.count("Former detail") == 3
        assert "Sealed value" not in staff_content
        assert lead_content.count("Sealed value") == 3

    def test_missing_template_counts_as_high_even_with_a_foreign_namesake(
        self, client, second_facility, staff_user, lead_user, case_open, episode_type
    ):
        """The other facility's normal template under the same slug does not apply."""
        FieldTemplate.objects.create(facility=second_facility, name="Foreign detail", slug="gone", field_type="text")
        _make_episodes(case_open, staff_user, episode_type, 3, {"gone": "Unbound value"})

        _, staff_content = self._open_case_file(client, staff_user, case_open)
        _, lead_content = self._open_case_file(client, lead_user, case_open)

        assert "Foreign detail" not in staff_content + lead_content
        assert "Unbound value" not in staff_content
        assert lead_content.count("Unbound value") == 3

    @pytest.mark.parametrize("role_fixture", ["staff_user", "lead_user"])
    def test_card_details_match_the_single_episode_reading(
        self, request, facility, staff_user, case_open, episode_type, removed_field, role_fixture
    ):
        """Values, labels, restrictions and order equal those of an episode read on its own."""
        user = request.getfixturevalue(role_fixture)
        sealed = FieldTemplate.objects.create(
            facility=facility,
            name="Sealed detail",
            slug="sealed",
            field_type="text",
            sensitivity=DocumentType.Sensitivity.HIGH,
        )
        DocumentTypeField.objects.create(document_type=episode_type, field_template=sealed, sort_order=1)
        other_type = DocumentType.objects.create(
            facility=facility, name="Other episode details", entity_type=DocumentType.EntityType.EPISODE
        )
        data = {"sealed": "s", "current": "c", removed_field.slug: "f", "gone": "g"}
        _make_episodes(case_open, staff_user, episode_type, 2, data)
        _make_episodes(case_open, staff_user, other_type, 1, data)
        _make_episodes(case_open, staff_user, None, 1, {})

        episodes = episode_cards_context(case_open, user, [])["episodes"]

        assert len(episodes) == 4
        for episode in episodes:
            single = Episode.objects.get(pk=episode.pk)
            card = build_dynamic_data_context(episode.document_type, episode.data_json, user)
            assert card == build_dynamic_data_context(single.document_type, single.data_json, user)


@pytest.fixture
def offline_event_type(facility, second_facility):
    """Event type with a normal, a high and a hidden-in-read-views field.

    Stored values add a removed high field and a slug without a template of
    this facility; another facility owns a normal template under that slug.
    """
    doc_type = DocumentType.objects.create(facility=facility, name="Offline contact")
    for order, (slug, sensitivity, shown) in enumerate(
        (("plain", "", True), ("sealed", DocumentType.Sensitivity.HIGH, True), ("quiet", "", False))
    ):
        field = FieldTemplate.objects.create(
            facility=facility,
            name=f"Field {slug}",
            slug=slug,
            field_type="text",
            sensitivity=sensitivity,
            show_in_read_views=shown,
        )
        DocumentTypeField.objects.create(document_type=doc_type, field_template=field, sort_order=order)
    FieldTemplate.objects.create(
        facility=facility,
        name="Field former",
        slug="former",
        field_type="text",
        sensitivity=DocumentType.Sensitivity.HIGH,
    )
    FieldTemplate.objects.create(facility=second_facility, name="Foreign gone", slug="gone", field_type="text")
    return doc_type


OFFLINE_DATA = {"plain": "p", "sealed": "s", "quiet": "q", "former": "f", "gone": "g"}


def _bundle_queries(user, facility, person):
    with CaptureQueriesContext(connection) as captured:
        bundle = build_client_offline_bundle(user, facility, person)
    return len(captured), bundle


class TestOfflineBundleFieldDescriptions:
    """The offline bundle reads field descriptions per documentation type, not per event."""

    def test_query_count_does_not_grow_with_the_events(
        self, facility, staff_user, client_identified, offline_event_type
    ):
        _make_events(facility, staff_user, offline_event_type, client_identified, 2, OFFLINE_DATA)
        _bundle_queries(staff_user, facility, client_identified)
        few, _ = _bundle_queries(staff_user, facility, client_identified)

        _make_events(facility, staff_user, offline_event_type, client_identified, 6, OFFLINE_DATA)
        many, bundle = _bundle_queries(staff_user, facility, client_identified)

        assert len(bundle["events"]) == 8
        assert many == few

    def test_query_count_does_not_grow_with_events_of_mixed_types(
        self, facility, staff_user, lead_user, client_identified, offline_event_type
    ):
        """A type without fields and a type sealed for the role stand next to the described one."""
        bare_type = DocumentType.objects.create(facility=facility, name="Bare contact")
        sealed_type = DocumentType.objects.create(
            facility=facility, name="Sealed contact", sensitivity=DocumentType.Sensitivity.HIGH
        )

        def add_events(count):
            _make_events(facility, staff_user, offline_event_type, client_identified, count, OFFLINE_DATA)
            _make_events(facility, staff_user, bare_type, client_identified, count, OFFLINE_DATA)
            _make_events(facility, lead_user, sealed_type, client_identified, count, OFFLINE_DATA)

        add_events(1)
        _bundle_queries(staff_user, facility, client_identified)
        few, _ = _bundle_queries(staff_user, facility, client_identified)

        add_events(3)
        many, bundle = _bundle_queries(staff_user, facility, client_identified)

        assert len(bundle["events"]) == 8
        assert many == few

    @pytest.mark.parametrize(
        ("role_fixture", "visible", "hidden_read"),
        [
            ("staff_user", {"plain": "p", "quiet": "q"}, ["quiet"]),
            ("lead_user", OFFLINE_DATA, ["quiet"]),
        ],
    )
    def test_event_fields_match_the_single_event_reading(
        self, request, facility, staff_user, client_identified, offline_event_type, role_fixture, visible, hidden_read
    ):
        """Removed high fields and slugs without a template of this facility stay with lead and admin."""
        user = request.getfixturevalue(role_fixture)
        events = _make_events(facility, staff_user, offline_event_type, client_identified, 3, OFFLINE_DATA)

        _, bundle = _bundle_queries(user, facility, client_identified)

        assert len(bundle["events"]) == 3
        for entry in bundle["events"]:
            event = next(e for e in events if str(e.pk) == entry["pk"])
            event = Event.objects.select_related("document_type").get(pk=event.pk)
            assert entry["data_fields"] == visible
            assert entry["data_fields"] == _visible_data_fields(user, event)
            assert entry["hidden_read_slugs"] == hidden_read
            assert entry["hidden_read_slugs"] == _hidden_read_slugs(user, event)


class TestOfflineBundleCases:
    """The offline bundle reads field descriptions per documentation type, not per case."""

    def test_query_count_does_not_grow_with_the_cases(
        self, facility, staff_user, client_identified, offline_event_type
    ):
        case_type = DocumentType.objects.create(
            facility=facility, name="Offline case", entity_type=DocumentType.EntityType.CASE
        )
        for assignment in offline_event_type.fields.all():
            DocumentTypeField.objects.create(
                document_type=case_type, field_template=assignment.field_template, sort_order=assignment.sort_order
            )

        def add_cases(count):
            for i in range(count):
                Case.objects.create(
                    facility=facility,
                    client=client_identified,
                    title=f"Case {i}",
                    created_by=staff_user,
                    document_type=case_type,
                    data_json=dict(OFFLINE_DATA),
                )

        add_cases(2)
        _bundle_queries(staff_user, facility, client_identified)
        few, _ = _bundle_queries(staff_user, facility, client_identified)

        add_cases(6)
        many, bundle = _bundle_queries(staff_user, facility, client_identified)

        assert [entry["data_fields"] for entry in bundle["cases"]] == [{"plain": "p", "quiet": "q"}] * 8
        assert many == few
