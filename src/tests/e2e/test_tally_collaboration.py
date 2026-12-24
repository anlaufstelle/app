"""Playwright checks for collaborative and progressively enhanced tallies.

The scenarios in this file were derived from the manual browser check for
#1911/#1913/#1916.  They deliberately use two independent staff contexts for
the live-update path and a JavaScript-disabled context for the POST/Redirect
fallbacks.
"""

from urllib.parse import urljoin

import pytest
from playwright.sync_api import expect

from ._helpers import SEED_PASSWORD, django_shell, tally_tile, wait_until, wait_until_htmx_bound

pytestmark = pytest.mark.e2e


def _row(page, document_type):
    """Return the live tally row for a seeded document type."""
    return tally_tile(page, document_type)


def _count(row):
    return row.locator('[data-testid^="tally-count-"]')


def _tally_feed_total(page):
    """Sum the entries of every hourly tally group currently in the feed.

    Tally entries never get their own event card; the feed folds them into
    one group row per hour (``data-total``).  Summing over all groups keeps
    the check independent of the hour in which a click happens to land.
    """
    return page.locator('#feed-list [data-testid="tally-group"]').evaluate_all(
        "els => els.reduce((sum, el) => sum + Number(el.dataset.total), 0)"
    )


def _wait_for_tally_feed_total(page, expected, timeout_ms=22000):
    """Wait for the live refresh to bring the feed's tally total to ``expected``."""
    assert wait_until(page, lambda: _tally_feed_total(page) == expected, timeout_ms=timeout_ms), (
        f"feed tally total is {_tally_feed_total(page)}, expected {expected}"
    )


@pytest.mark.usefixtures("steady_shift")
class TestCollaborativeTally:
    def test_second_staff_page_updates_without_losing_number_form(self, staff_page, browser, base_url):
        """A's tally changes reach B while B's open 17/4 form stays intact."""
        page_a = staff_page
        page_a.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")

        # Use a different seeded staff account and a real login so the test
        # exercises two independent authenticated sessions, not two pages
        # sharing miriam's storage state.
        context_b = browser.new_context(locale="de-DE")
        page_b = context_b.new_page()
        page_b.set_default_timeout(30000)
        page_b.set_default_navigation_timeout(30000)
        try:
            page_b.goto(f"{base_url}/login/", wait_until="domcontentloaded")
            page_b.locator('input[name="username"]').fill("markus")
            page_b.locator('input[name="password"]').fill(SEED_PASSWORD)
            page_b.locator('#login-form button[type="submit"]').click()
            page_b.wait_for_url(lambda url: "/login/" not in url, timeout=10000)
            page_b.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")

            syringe_row_b = _row(page_b, "Spritzentausch")
            syringe_button_b = syringe_row_b.locator('[data-testid^="tally-increment-"]')
            with page_b.expect_response(
                lambda response: response.request.method == "GET" and "/partials/tally/increment/" in response.url
            ):
                syringe_button_b.click()

            # The number form lives in the panel-level slot (popover on desktop),
            # not inside the tile; the live refresh must leave it untouched.
            syringe_form_b = page_b.locator('#tally-number-form-slot [data-testid^="tally-inline-form-"]')
            expect(syringe_form_b).to_be_visible()
            wait_until_htmx_bound(page_b, syringe_form_b)
            syringe_form_b.locator('input[name="ausgabe"]').fill("17")
            syringe_form_b.locator('input[name="rueckgabe"]').fill("4")

            contact_row_a = _row(page_a, "Kontakt")
            contact_button_a = contact_row_a.locator('[data-testid^="tally-increment-"]')
            contact_count_a = _count(contact_row_a)
            count_before = int(contact_count_a.inner_text().strip())
            feed_total_before = _tally_feed_total(page_b)

            with page_a.expect_response(
                lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
            ):
                contact_button_a.click()

            expect(contact_count_a).to_have_text(str(count_before + 1), timeout=5000)

            contact_row_b = _row(page_b, "Kontakt")
            expect(_count(contact_row_b)).to_have_text(str(count_before + 1), timeout=22000)
            _wait_for_tally_feed_total(page_b, feed_total_before + 1)
            expect(syringe_form_b.locator('input[name="ausgabe"]')).to_have_value("17")
            expect(syringe_form_b.locator('input[name="rueckgabe"]')).to_have_value("4")

            # Undo exactly the first +1 after B observed it.  B must naturally
            # converge to baseline; the feed's tally total must drop again.
            # The undo bar sits in the fixed slot outside the tile grid.
            undo_a = page_a.locator('#tally-undo-slot [data-testid="tally-undo"]')
            expect(undo_a).to_be_visible()
            with page_a.expect_response(
                lambda response: response.request.method == "POST" and "/partials/tally/undo/" in response.url
            ):
                undo_a.click()
            expect(contact_count_a).to_have_text(str(count_before), timeout=5000)

            expect(_count(_row(page_b, "Kontakt"))).to_have_text(str(count_before), timeout=22000)
            _wait_for_tally_feed_total(page_b, feed_total_before)
            expect(syringe_form_b.locator('input[name="ausgabe"]')).to_have_value("17")
            expect(syringe_form_b.locator('input[name="rueckgabe"]')).to_have_value("4")
        finally:
            context_b.close()


_SHORTEN_SHIFT = """
from datetime import date, datetime, timedelta
from core.models import TimeFilter
shift = TimeFilter.objects.get(pk={pk!r})
shift.end_time = (datetime.combine(date(2026, 1, 2), shift.end_time) - timedelta(hours=1)).time()
shift.save(update_fields=["end_time"])
print("END|" + shift.end_time.strftime("%H:%M"))
"""


@pytest.mark.timeout(240)  # waits for four live refreshes, 12 s apart
@pytest.mark.parametrize("viewport", [(1280, 800), (390, 844)], ids=["desktop", "narrow"])
class TestShiftChangesWhileNumbersAreEntered:
    """The form keeps its numbers, counts for the shift it names, and only then the page loads anew (Refs #3355)."""

    def test_numbers_survive_two_changes_and_count_once(self, staff_page, base_url, e2e_env, steady_shift, viewport):
        page = staff_page
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        page.goto(f"{base_url}/timeline/", wait_until="load")
        refreshes = []
        page.on("response", lambda response: refreshes.append(1) if "/timeline/watch/" in response.url else None)
        loads = []
        page.on("load", lambda _page: loads.append(1))

        def wait_for_refresh():
            seen = len(refreshes)
            assert wait_until(page, lambda: len(refreshes) > seen, timeout_ms=25000), "the page did not refresh"

        def shorten_shift():
            """Another person moves the end of the running shift; returns the new end."""
            lines = django_shell(e2e_env, _SHORTEN_SHIFT.format(pk=steady_shift))
            return next(line.removeprefix("END|") for line in lines if line.startswith("END|"))

        def submit():
            with page.expect_response(
                lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
            ):
                form.locator('[data-testid^="tally-submit-"]').click()

        row = _row(page, "Spritzentausch")
        before = int(_count(row).inner_text().strip())
        row.locator('[data-testid^="tally-increment-"]').click()
        form = page.locator('#tally-number-form-slot [data-testid^="tally-inline-form-"]')
        expect(form).to_be_visible()
        wait_until_htmx_bound(page, form)
        outgoing, returned = form.locator('input[name="ausgabe"]'), form.locator('input[name="rueckgabe"]')
        outgoing.fill("17")
        returned.fill("4")
        loads.clear()

        for _change in range(2):
            end = shorten_shift()
            wait_for_refresh()
            expect(outgoing).to_have_value("17")
            expect(returned).to_have_value("4")
            expect(returned).to_be_focused()
        assert loads == []

        submit()

        changed = page.locator('#tally-number-form-slot [data-testid^="tally-shift-changed-"]')
        expect(changed).to_contain_text("noch nichts gezählt")
        expect(page.locator('#tally-number-form-slot [data-testid^="tally-form-shift-"]')).to_contain_text(f"–{end}")
        expect(outgoing).to_have_value("17")
        expect(returned).to_have_value("4")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        assert loads == []

        wait_until_htmx_bound(page, form)
        submit()

        expect(form).to_have_count(0)
        assert wait_until(page, lambda: len(loads) == 1, timeout_ms=25000), "the page did not load anew after counting"
        expect(_count(_row(page, "Spritzentausch"))).to_have_text(str(before + 1))
        wait_for_refresh()
        assert loads == [1]

    def test_a_waiting_reload_is_named_and_offered(self, staff_page, base_url, e2e_env, steady_shift, viewport):
        """Text in the search field holds the reload back; the notice says so and brings the new times on demand."""
        page = staff_page
        page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        page.goto(f"{base_url}/timeline/", wait_until="load")
        search = page.locator('#application-header-search input[name="q"]')
        # Set directly: typing would open the suggestions above the page.
        search.evaluate("field => { field.value = 'Birke' }")
        notice = page.locator('[role="status"] [data-testid="timeline-reload-notice"]')
        expect(notice).to_have_count(0)

        lines = django_shell(e2e_env, _SHORTEN_SHIFT.format(pk=steady_shift))
        end = next(line.removeprefix("END|") for line in lines if line.startswith("END|"))

        expect(notice).to_be_visible(timeout=25000)
        expect(search).to_have_value("Birke")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")

        with page.expect_navigation(wait_until="load"):
            notice.locator("button").click()

        expect(page.locator(f'#zeitstrom-shift-select option[value="{steady_shift}"]')).to_contain_text(f"–{end}")
        expect(notice).to_have_count(0)


@pytest.mark.usefixtures("steady_shift")
class TestTallyWithoutJavaScript:
    def test_contact_increment_is_real_post_redirect(self, browser, base_url, _staff_storage_state):
        """The direct +1 remains usable when the browser executes no JavaScript."""
        context = browser.new_context(storage_state=_staff_storage_state, locale="de-DE", java_script_enabled=False)
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
            contact_row = _row(page, "Kontakt")
            contact_button = contact_row.locator('[data-testid^="tally-increment-"]')
            before = int(_count(contact_row).inner_text().strip())
            tally_form = contact_button.locator("xpath=ancestor::form")
            expected_return_url = urljoin(base_url, tally_form.locator('input[name="next"]').input_value())

            with (
                page.expect_request(
                    lambda request: request.method == "POST" and "/partials/tally/increment/" in request.url
                ) as request_info,
                page.expect_response(
                    lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
                ) as response_info,
            ):
                contact_button.click()

            assert request_info.value.method == "POST"
            assert 300 <= response_info.value.status < 400
            expect(page).to_have_url(expected_return_url)
            expect(_count(_row(page, "Kontakt"))).to_have_text(str(before + 1))
        finally:
            context.close()

    def test_number_tally_is_full_page_post_redirect(self, browser, base_url, _staff_storage_state):
        """The Spritzentausch number form works as a normal HTML form without JS."""
        context = browser.new_context(storage_state=_staff_storage_state, locale="de-DE", java_script_enabled=False)
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")
            syringe_row = _row(page, "Spritzentausch")
            before = int(_count(syringe_row).inner_text().strip())

            syringe_row.locator('[data-testid^="tally-increment-"]').click()
            form = page.locator('[data-testid^="tally-inline-form-"]')
            expect(form).to_be_visible()
            form.locator('input[name="ausgabe"]').fill("17")
            form.locator('input[name="rueckgabe"]').fill("4")
            expected_return_url = urljoin(base_url, form.locator('input[name="next"]').input_value())

            with (
                page.expect_request(
                    lambda request: request.method == "POST" and "/partials/tally/increment/" in request.url
                ) as request_info,
                page.expect_response(
                    lambda response: response.request.method == "POST" and "/partials/tally/increment/" in response.url
                ) as response_info,
            ):
                form.locator('[data-testid^="tally-submit-"]').click()

            assert request_info.value.method == "POST"
            assert 300 <= response_info.value.status < 400
            expect(page).to_have_url(expected_return_url)
            expect(_count(_row(page, "Spritzentausch"))).to_have_text(str(before + 1))
        finally:
            context.close()
