"""Every navigation entry of the precached offline shells carries its address.

``offline-shell.js`` reveals the entries the facility snapshot lists and takes
the link target from ``data-offline-nav-url``. An entry rendered without that
attribute would turn into a link to the relative address ``undefined``.
"""

from __future__ import annotations

from html.parser import HTMLParser

import pytest
from django.urls import reverse

from core import nav


class _NavEntryParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[dict[str, str | None]] = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if "data-offline-nav-key" in attributes:
            self.entries.append(attributes)


def _expected_urls() -> dict[str, str]:
    items = (item for item in nav.all_items() if not item.external and item is not nav.HANDOVER)
    return {item.key: reverse(item.url_name) if item.url_name else item.url for item in items}


@pytest.mark.django_db
@pytest.mark.parametrize("url_name", ["core:offline_client_list_shell", "core:offline_workitem_list_shell"])
def test_every_offline_navigation_entry_carries_its_address(client, url_name):
    response = client.get(reverse(url_name), headers={"accept-language": "de"})
    assert response.status_code == 200
    parser = _NavEntryParser()
    parser.feed(response.content.decode())

    keys = {entry["data-offline-nav-key"] for entry in parser.entries}
    assert {"zeitstrom", "clients", "workitems", "cases", "statistics"} <= keys
    expected = _expected_urls()
    missing = sorted(
        entry["data-offline-nav-key"]
        for entry in parser.entries
        if entry.get("data-offline-nav-url") != expected[entry["data-offline-nav-key"]]
    )
    assert not missing, f"Navigation entries without their address in the offline shell: {missing}"
