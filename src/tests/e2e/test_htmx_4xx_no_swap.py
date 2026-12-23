"""E2E: 4xx-Klartextantworten ersetzen den Arbeitsbereich nicht mehr (Refs #2385).

Nachtrag zu #2358/#2232: ``StatisticsView.get`` wechselte einen ungültigen
eigenen Zeitraum als Klartext in ``#statistics-content`` ein (das ganze
Dashboard verschwand bis zum Neuladen), ``RetentionHoldView.post`` dieselbe
Formularvalidierung in ``#proposal-<pk>`` (``hx-swap="outerHTML"`` — die ganze
Vorschlagskarte). Beide Antworten tragen jetzt ``HX-Reswap: none``
(``htmx_absage``, ``core/views/mixins.py``): der Arbeitsbereich bleibt stehen,
der globale Fehler-Toast (``#htmx-error-toast``, ``static/js/htmx-errors.js``)
zeigt die Meldung — Muster ``test_goals_htmx_art18_rejection.py``.
"""

from __future__ import annotations

import sys
import uuid

import pytest
from playwright.sync_api import expect

from ._date_helpers import expect_date_value, fill_date
from ._helpers import SHELL_TIMEOUT_SECONDS, run_child

pytestmark = pytest.mark.e2e

_TOAST = "#htmx-error-toast"


def _ist_zeitraum_wechsel(response):
    """GET auf ``/statistics/`` selbst — NICHT ``/statistics/chart-data/``.

    ``statisticsCharts`` (x-init) laedt seine Daten unabhaengig per fetch();
    ohne den Ausschluss koennte ``page.expect_response`` dessen Antwort statt
    der des "Anwenden"-Klicks einfangen (beide enthalten "/statistics/").
    """
    return response.request.method == "GET" and "/statistics/" in response.url and "chart-data" not in response.url


def _ensure_pending_proposal(e2e_env):
    """Legt EINE pending-RetentionProposal über eigene Wegwerf-Daten an.

    Reduzierte Fassung von ``test_retention_dashboard.py::_ensure_proposals``
    (dort ``count=3``, hier reicht eine Karte) — bewusst nicht importiert,
    damit diese Datei unabhängig von einer fremden Testdatei bleibt. Gründe
    für eigenen Wegwerf-Klient/-Events statt Bestandsdaten: siehe dort.
    """
    kennung = uuid.uuid4().hex[:8]
    code = (
        "from core.models import Client, DocumentType, Event, Facility, RetentionProposal; "
        "from datetime import date, timedelta; "
        "from django.utils import timezone; "
        "f = Facility.objects.get(name='Hauptstelle'); "
        "dt = DocumentType.objects.filter(facility=f, entity_type='event').first(); "
        f"c = Client.objects.create(facility=f, contact_stage='identified', pseudonym='HTMX4XX-{kennung}'); "
        "e = Event.objects.create(facility=f, client=c, document_type=dt, occurred_at=timezone.now(), data_json={}); "
        "p = RetentionProposal.objects.create(facility=f, target_type='Event', target_id=e.pk, "
        "  deletion_due_at=date.today() + timedelta(days=5), status='pending', retention_category='identified', "
        "  details={'pseudonym': c.pseudonym, 'document_type': dt.name if dt else None, "
        "           'occurred_at': str(e.occurred_at)}); "
        "print('proposal=' + str(p.pk))"
    )
    result = run_child(
        [sys.executable, "src/manage.py", "shell", "--no-imports", "-c", code],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    pks = [ln.removeprefix("proposal=") for ln in result.stdout.splitlines() if ln.startswith("proposal=")]
    assert len(pks) == 1, f"Seed failed: {result.stderr}\n{result.stdout}"
    return pks[0]


def _ensure_number_tally_type(e2e_env):
    """Creates ONE document type with a required number field for the tally.

    Own throwaway data (a marker in the name) instead of existing types, so
    the card on the Zeitstrom page is found unambiguously by testid — the
    same pattern as ``_ensure_pending_proposal`` above.
    """
    suffix = uuid.uuid4().hex[:8]
    code = (
        "from core.models import DocumentType, DocumentTypeField, Facility, FieldTemplate; "
        "f = Facility.objects.get(name='Hauptstelle'); "
        f"dt = DocumentType.objects.create(facility=f, name='HTMX4XX-Number-{suffix}', tally_enabled=True); "
        f"ft = FieldTemplate.objects.create(facility=f, name='Output-{suffix}', "
        "  field_type=FieldTemplate.FieldType.NUMBER, is_required=True); "
        "DocumentTypeField.objects.create(document_type=dt, field_template=ft); "
        "print('doc_type=' + str(dt.pk))"
    )
    result = run_child(
        [sys.executable, "src/manage.py", "shell", "--no-imports", "-c", code],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    pks = [ln.removeprefix("doc_type=") for ln in result.stdout.splitlines() if ln.startswith("doc_type=")]
    assert len(pks) == 1, f"Seed failed: {result.stderr}\n{result.stdout}"
    return pks[0]


def _disable_tally_opt_in(e2e_env, document_type_pk):
    """Simulates a configuration change in a parallel tab/window."""
    code = (
        "from core.models import DocumentType; "
        f"DocumentType.objects.filter(pk='{document_type_pk}').update(tally_enabled=False)"
    )
    result = run_child(
        [sys.executable, "src/manage.py", "shell", "--no-imports", "-c", code],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"Seed mutation failed: {result.stderr}\n{result.stdout}"


def _retire_document_type(e2e_env, document_type_pk):
    """Removes a throwaway document type created for this file's own tests.

    Refs #2385: an ACTIVE event-entity-type document type is part of the
    shared per-facility catalogue that other offline-create tests read (e.g.
    ``test_offline_auth_redirect_replay.py`` picks an option by position).
    Leaving it active after this test would reorder that catalogue for every
    later test sharing the same E2E database — the same isolation duty
    ``_cleanup_user`` covers there for a mutated user, just for a document
    type here.
    """
    code = f"from core.models import DocumentType; DocumentType.objects.filter(pk='{document_type_pk}').delete()"
    result = run_child(
        [sys.executable, "src/manage.py", "shell", "--no-imports", "-c", code],
        env=e2e_env,
        check=False,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    assert result.returncode == 0, f"Cleanup failed: {result.stderr}\n{result.stdout}"


@pytest.mark.usefixtures("steady_shift")
class TestTallyCancelForDisabledTypeStaysInPlace:
    """Cancelling the number entry is client-side; the server route stays safe.

    The cancel link of the popover/bottom sheet closes the dialog in the
    browser (no request). The legacy ``cancel=1`` route is still served and
    must reject a disabled type without swapping anything.
    """

    def test_client_side_cancel_closes_the_dialog_without_a_request(self, lead_page, base_url, e2e_env):
        document_type_pk = _ensure_number_tally_type(e2e_env)
        try:
            page = lead_page
            page.goto(f"{base_url}/timeline/", wait_until="domcontentloaded")

            tile = page.locator(f"#tally-row-{document_type_pk}")
            expect(tile).to_be_visible(timeout=5000)
            tile.locator(f"[data-testid='tally-increment-{document_type_pk}']").click()
            dialog = page.locator(f"#tally-number-form-slot [data-testid='tally-inline-row-{document_type_pk}']")
            cancel_link = dialog.locator(f"[data-testid='tally-cancel-{document_type_pk}']")
            expect(cancel_link).to_be_visible(timeout=5000)

            # Another tab disables the type while the value form stays open.
            _disable_tally_opt_in(e2e_env, document_type_pk)

            requests = []
            page.on("request", lambda request: requests.append(request.url))
            cancel_link.click()

            expect(dialog).to_have_count(0, timeout=5000)
            expect(tile).to_be_visible()
            assert not [url for url in requests if "/partials/tally/increment/" in url], requests
            expect(page.locator(_TOAST)).to_have_count(0)
        finally:
            _retire_document_type(e2e_env, document_type_pk)

    def test_cancel_route_rejects_a_disabled_type_without_swapping(self, lead_page, base_url, e2e_env):
        document_type_pk = _ensure_number_tally_type(e2e_env)
        try:
            _disable_tally_opt_in(e2e_env, document_type_pk)

            response = lead_page.request.get(
                f"{base_url}/partials/tally/increment/",
                params={"document_type": document_type_pk, "cancel": "1"},
                headers={"HX-Request": "true"},
            )

            assert response.status == 400, response.status
            assert response.headers.get("hx-reswap") == "none"
        finally:
            _retire_document_type(e2e_env, document_type_pk)


class TestStatisticsUngueltigerZeitraumBleibtStehen:
    def test_absage_laesst_dashboard_stehen_und_zeigt_hinweis(self, lead_page, base_url):
        page = lead_page
        page.goto(f"{base_url}/statistics/", wait_until="domcontentloaded")

        kpi_vorher = page.locator("[data-testid='kpi-total-contacts']").inner_text()

        fill_date(page, "#statistics-date-from", "2026-09-20")
        fill_date(page, "#statistics-date-to", "2026-09-01")
        with page.expect_response(_ist_zeitraum_wechsel) as info:
            page.locator("form[aria-label='Eigener Zeitraum'] button[type='submit']").click()
        response = info.value

        assert response.status == 400, response.status
        assert response.headers.get("hx-reswap") == "none"

        # Das Dashboard ist nicht durch den Meldungstext ersetzt worden.
        content = page.locator("#statistics-content")
        expect(content).to_be_visible(timeout=5000)
        expect(page.locator("[data-testid='kpi-total-contacts']")).to_have_text(kpi_vorher)
        assert "darf nicht nach" not in content.inner_text()

        toast = page.locator(_TOAST)
        expect(toast).to_be_visible(timeout=5000)
        expect(toast).to_contain_text("darf nicht nach")

    def test_gegenprobe_gueltiger_zeitraum_wird_eingewechselt(self, lead_page, base_url):
        page = lead_page
        page.goto(f"{base_url}/statistics/", wait_until="domcontentloaded")

        fill_date(page, "#statistics-date-from", "2026-01-01")
        fill_date(page, "#statistics-date-to", "2026-01-31")
        with page.expect_response(_ist_zeitraum_wechsel) as info:
            page.locator("form[aria-label='Eigener Zeitraum'] button[type='submit']").click()
        response = info.value

        assert response.status == 200, response.status
        # ``[data-testid='statistics-period-range']`` steht nur auf dem
        # Berichte-Reiter (``{% if view_mode %}`` in full_content.html) — auf
        # der Übersicht selbst zeigen die neu gesetzten Eigener-Zeitraum-Felder
        # den übernommenen Zeitraum.
        expect_date_value(page, "#statistics-date-from", "2026-01-01")
        expect_date_value(page, "#statistics-date-to", "2026-01-31")
        assert page.locator(_TOAST).count() == 0


class TestRetentionHoldLeereBegruendungBleibtStehen:
    def test_absage_laesst_vorschlagskarte_stehen_und_zeigt_hinweis(self, lead_page, base_url, e2e_env):
        pk = _ensure_pending_proposal(e2e_env)
        page = lead_page
        page.goto(f"{base_url}/retention/", wait_until="domcontentloaded")

        karte = page.locator(f"#proposal-{pk}")
        expect(karte).to_be_visible(timeout=5000)
        karte.locator("button:has-text('Hold setzen')").click()
        reason_feld = karte.locator("textarea[name='reason']")
        expect(reason_feld).to_be_visible(timeout=5000)
        reason_feld.fill("   ")  # nur Leerraum: besteht die native required-Prüfung, scheitert serverseitig

        with page.expect_response(lambda r: "/hold/" in r.url) as info:
            karte.locator("button:has-text('Hold erstellen')").click()
        response = info.value

        assert response.status == 400, response.status
        assert response.headers.get("hx-reswap") == "none"

        # Die Karte ist nicht durch den Meldungstext ersetzt worden — Formular,
        # Badge und Aktionen sind weiterhin da.
        expect(karte).to_be_visible(timeout=5000)
        expect(karte.locator("textarea[name='reason']")).to_be_visible()
        expect(karte.locator("input[data-bulk-proposal]")).to_be_visible()
        assert "Begründung ist erforderlich" not in karte.inner_text()

        toast = page.locator(_TOAST)
        expect(toast).to_be_visible(timeout=5000)
        expect(toast).to_contain_text("Begründung ist erforderlich")

    def test_gegenprobe_gueltige_begruendung_wird_eingewechselt(self, lead_page, base_url, e2e_env):
        pk = _ensure_pending_proposal(e2e_env)
        page = lead_page
        page.goto(f"{base_url}/retention/", wait_until="domcontentloaded")

        karte = page.locator(f"#proposal-{pk}")
        karte.locator("button:has-text('Hold setzen')").click()
        karte.locator("textarea[name='reason']").fill("Gerichtsverfahren")

        with page.expect_response(lambda r: "/hold/" in r.url) as info:
            karte.locator("button:has-text('Hold erstellen')").click()
        response = info.value

        assert response.status == 200, response.status
        expect(page.locator(f"#proposal-{pk}")).to_contain_text("Legal Hold")
        assert page.locator(_TOAST).count() == 0
