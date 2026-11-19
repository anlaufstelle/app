"""Filter waiters must reject stale automatic responses, including cleared values."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.e2e.test_event_list import filter_by


@pytest.mark.parametrize(
    "entity,expected,stale,current",
    [
        ("event", {"created_by": ["7"]}, "created_by=8", "created_by=7"),
        ("case", {"e.doc_type": []}, "e.doc_type=old", "e.doc_type="),
        ("client", {"f.choice": ["a", "b"]}, "f.choice=a", "f.choice=a&f.choice=b"),
    ],
)
def test_filter_waiter_matches_response_and_pushed_url(entity, expected, stale, current):
    page = Mock()
    info = SimpleNamespace(value=SimpleNamespace(status=200))
    response_context = page.expect_response.return_value
    response_context.__enter__ = Mock(return_value=info)
    response_context.__exit__ = Mock(return_value=False)
    action = Mock()

    filter_by(page, action, entity=entity, expected=expected)

    action.assert_called_once_with()
    accepts_response = page.expect_response.call_args.args[0]
    accepts_url = page.wait_for_url.call_args.args[0]
    for query, accepted in [(stale, False), (current, True)]:
        url = f"https://example.test/{entity}s/?{query}"
        response = SimpleNamespace(url=url, request=SimpleNamespace(resource_type="xhr"))
        assert accepts_response(response) is accepted
        assert accepts_url(url) is accepted
    assert not accepts_url(f"https://example.test/search/?{current}")
