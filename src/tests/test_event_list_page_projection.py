"""Keep expensive display joins behind the already bounded contacts page."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.views import event_list


@pytest.mark.django_db
def test_contacts_page_selects_only_ids_before_loading_visible_contents(client, staff_user, sample_event, monkeypatch):
    load_contents = event_list.event_list_page_contents
    projections = []

    def bounded_contents(facility, user, page_events):
        with CaptureQueriesContext(connection) as queries:
            page = list(page_events)
        assert len(queries) == 1
        sql = queries[0]["sql"]
        projections.append(sql)
        assert 'JOIN "core_user"' not in sql
        assert 'JOIN "core_case"' not in sql
        assert sql.split(" FROM ", 1)[0] == 'SELECT "core_event"."id"'
        return load_contents(facility, user, page)

    monkeypatch.setattr(event_list, "event_list_page_contents", bounded_contents)
    client.force_login(staff_user)
    response = client.get(reverse("core:event_list"), {"doc_type": str(sample_event.document_type_id)})
    assert response.status_code == 200
    assert projections
    assert [event.pk for event in response.context["events"]] == [sample_event.pk]
    event = response.context["events"][0]
    assert "data_json" not in event.get_deferred_fields()
    assert event.document_type.name == sample_event.document_type.name
