"""E2E-Tests: Doku-Typ-Filter bleibt bei Zeitfilter-Wechsel erhalten (Refs #298, Refs #303)."""

import re
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect

from ._helpers import wait_until_htmx_bound

pytestmark = pytest.mark.e2e

FEED_PARTIAL = "/partials/timeline/feed/"


class _FeedTraffic:
    """Timestamped log of everything the page does with the feed partial."""

    def __init__(self):
        self._start = time.monotonic()
        self._events = []

    def _elapsed_ms(self):
        return round((time.monotonic() - self._start) * 1000)

    def add(self, kind, detail):
        self._events.append(f"+{self._elapsed_ms()}ms {kind} {detail}")

    def report(self):
        """Return the log as one text, ending with the time of the report itself."""
        events = self._events or ["no feed request seen"]
        return "; ".join([*events, f"reported at +{self._elapsed_ms()}ms"])


def _record_feed_responses(page):
    """Log request, answer and end of every feed partial exchange with a timestamp.

    A shift change that never gets a 200 answer is ambiguous without this: the server may have
    refused the transition (409), the answer may have been late, or the request may not have left.
    Never sent: no ``request`` line. Held or late: ``request`` without ``finished``/``response``,
    or an answer stamped after the wait ran out. Cancelled: ``failed`` with the browser's reason.
    Only the names of the ``x-zeitstrom*`` headers are logged, never their values.
    """
    traffic = _FeedTraffic()

    def describe(request):
        sent = sorted(name for name in request.headers if name.startswith("x-zeitstrom"))
        return f"{request.method} {request.resource_type} {request.url} sent={sent}"

    def on_request(request):
        if FEED_PARTIAL in request.url:
            traffic.add("request", describe(request))

    def on_response(response):
        if FEED_PARTIAL in response.url:
            traffic.add("response", f"{response.status} {describe(response.request)}")

    def on_finished(request):
        if FEED_PARTIAL in request.url:
            traffic.add("finished", request.url)

    def on_failed(request):
        if FEED_PARTIAL in request.url:
            traffic.add("failed", f"{request.failure} {request.url}")

    page.on("request", on_request)
    page.on("response", on_response)
    page.on("requestfinished", on_finished)
    page.on("requestfailed", on_failed)
    return traffic


def _track_feed_settles(page):
    # Programmatic watch swaps have no HTMX requestConfig. Only mark the
    # settled response from the control that issued the filter request.
    page.evaluate("""() => {
        document.addEventListener("htmx:afterSettle", ({detail}) => {
            const source = detail.requestConfig?.elt?.id;
            if (detail.target?.id === "feed-list" && source) {
                window.__zeitstromSettledFilter = source;
            }
        });
    }""")


def _select_and_wait_for_feed(page, control, value, feed_traffic, **expected_query):
    source = control.get_attribute("id")

    def is_expected_response(response):
        url = urlsplit(response.url)
        if response.request.resource_type != "xhr" or url.path != FEED_PARTIAL:
            return False
        query = parse_qs(url.query)
        return all(query.get(name) == [expected] for name, expected in expected_query.items())

    try:
        wait_until_htmx_bound(page, control)
        with page.expect_response(is_expected_response, timeout=5000) as exchange:
            control.select_option(value=value)
        assert exchange.value.status == 200, (
            f"Filter {source} got HTTP {exchange.value.status}. Feed traffic: {feed_traffic.report()}"
        )
        page.wait_for_function(
            "source => window.__zeitstromSettledFilter === source",
            arg=source,
            timeout=5000,
        )
    except PlaywrightTimeoutError as error:
        raise AssertionError(
            f"Filter {source} did not finish for {value!r}. Feed traffic: {feed_traffic.report()}"
        ) from error


@pytest.mark.usefixtures("steady_shift")
class TestDocTypeFilterPreservedOnTimeFilterSwitch:
    """Bug #298: Zeitfilter-Tabs verlieren den doc_type-Parameter."""

    def test_doc_type_preserved_when_switching_time_filter(self, staff_page, base_url):
        """Changing the shift preserves the document type without a page navigation."""
        page = staff_page
        feed_traffic = _record_feed_responses(page)

        page.goto(f"{base_url}/timeline/", wait_until="load")
        _track_feed_settles(page)
        doc_type_select = page.locator("#filter-doc-type")
        selected_value = (
            doc_type_select.locator("option").filter(has_text=re.compile("^Kontakt$")).get_attribute("value")
        )
        assert selected_value, "the seed must offer the Kontakt document type"
        _select_and_wait_for_feed(
            page, doc_type_select, selected_value, feed_traffic, feed_only="1", doc_type=selected_value
        )
        expect(doc_type_select).to_have_value(selected_value)
        page.wait_for_function("() => !!window.zeitstromWatch")
        page.evaluate("() => window.zeitstromWatch.checkNow()")

        # The single native shift control replaces the old row of buttons.
        shift = page.get_by_test_id("zeitstrom-shift-select")
        expect(shift).to_be_visible()
        options = shift.locator("option").evaluate_all("els => els.map(el => el.value)")
        assert len(options) >= 3
        target_filter = next(value for value in options if value != shift.input_value() and value != "all")

        page.evaluate("window.__zeitstromFilterNavigationMarker = 'alive'")
        _select_and_wait_for_feed(
            page, shift, target_filter, feed_traffic, time_filter=target_filter, doc_type=selected_value
        )
        page.evaluate("window.zeitstromWatch.checkNow()")
        assert page.evaluate("window.__zeitstromFilterNavigationMarker") == "alive"

        expect(shift).to_have_value(target_filter)
        expect(doc_type_select).to_have_value(selected_value)
        expect(page.get_by_test_id("zeitstrom-contacts-list")).to_have_attribute(
            "href",
            re.compile(
                rf"doc_type={selected_value}.*time_filter={target_filter}|time_filter={target_filter}.*doc_type={selected_value}"
            ),
        )
