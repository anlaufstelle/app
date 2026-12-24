"""E2E: Offline-Edit-Pfad über den Viewer — markEventModified (Refs #1111).

Verdrahtet die manuell-first-Beobachtung des in ADR-022 (Stage 3) zugesagten
Offline-Edit-/Sync-Verhaltens, das bisher keinen Aufrufer hatte:

* Happy Path: offline ein gecachtes Event bearbeiten → beim Reconnect spielt
  ``offline-edit.js`` den Edit gegen ``/events/<pk>/edit/`` ein → ``synced``
  (Unsynced-Badge verschwindet, Server trägt den neuen Wert).
* Konflikt (Tablet-Diebstahl-/Konkurrenz-Szenario der ADR): wird das Event
  serverseitig geändert, während der Offline-Edit noch in der Queue liegt, läuft
  der Replay in den 409-Konflikt-Pfad → Konflikt-Badge/-Link, Server-Wert bleibt
  unangetastet (kein stiller Last-Write-Wins).

Datenseed läuft über ``manage.py shell`` gegen die Worker-DB (``e2e_env``), die
eigentliche Interaktion über Playwright. Echtes Login (kein storage_state),
damit ``crypto_session`` einen Schlüssel ableitet — sonst scheitert
``offlineStore.saveClientBundle`` an ``EncryptionKeyMissing``.

WICHTIG: E2E seriell ausführen (RAM-Limit der Container) — nicht parallelisieren.
"""

from __future__ import annotations

import re
import time
import uuid
from contextlib import suppress

import pytest
from playwright.sync_api import expect

from ._helpers import SHELL_TIMEOUT_SECONDS, run_child, wait_until
from ._helpers import do_real_login as _do_real_login
from ._helpers import python_bin as _python
from ._helpers import track_console_errors as _track_console_errors
from ._helpers import wait_for_active_service_worker as _wait_for_active_service_worker
from .test_attachment_versioning_stage_b import _make_pdf_file

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# Server-seitiges Seed/Inspektion über manage.py shell (Worker-DB via e2e_env)


def _shell(e2e_env, script):
    out = run_child(
        [_python(), "src/manage.py", "shell", "--no-imports", "-c", script],
        env=e2e_env,
        check=True,
        timeout=SHELL_TIMEOUT_SECONDS,
    )
    return [ln for ln in out.stdout.strip().splitlines() if ln.strip()]


def _seed_client_with_event(e2e_env, notiz="Originalwert"):
    """Frischen Klient + ein NORMAL-„Kontakt"-Event (editierbares ``notiz``-Feld)
    in Hauptstelle anlegen — angelegt von ``miriam`` (Staff → ``can_edit`` True).

    Gibt ``(client_pk, event_pk)`` als Strings zurück.
    """
    suffix = uuid.uuid4().hex[:8]
    script = (
        "from core.models import Client, DocumentType, Event, Facility;"
        " from core.models.user import User;"
        " from django.utils import timezone;"
        " f = Facility.objects.get(name='Hauptstelle');"
        " u = User.objects.get(username='miriam');"
        " dt = DocumentType.objects.get(facility=f, name='Kontakt');"
        " c = Client.objects.create(facility=f, contact_stage='identified',"
        f"  pseudonym='E2E-Edit-{suffix}', created_by=u);"
        " e = Event.objects.create(facility=f, client=c, document_type=dt,"
        f"  occurred_at=timezone.now(), data_json={{'notiz': '{notiz}', 'dauer': 10}}, created_by=u);"
        " print(c.pk); print(e.pk)"
    )
    lines = _shell(e2e_env, script)
    return lines[-2], lines[-1]


def _server_notiz(e2e_env, event_pk):
    return _shell(
        e2e_env,
        f"from core.models import Event; print(Event.objects.get(pk='{event_pk}').data_json.get('notiz'))",
    )[-1]


def _bump_server_event(e2e_env, event_pk, notiz="Server-Aenderung"):
    """Server-seitige Konkurrenz-Änderung: ``.save()`` bumpt ``updated_at``
    (auto_now) und macht damit den Offline-Token veraltet → 409 beim Replay."""
    _shell(
        e2e_env,
        "from core.models import Event;"
        f" e = Event.objects.get(pk='{event_pk}');"
        f" e.data_json = dict(e.data_json or {{}}, notiz='{notiz}');"
        " e.save()",
    )


def _seed_task(e2e_env, client_pk):
    return _shell(
        e2e_env,
        "from core.models import Client, User, WorkItem;"
        f" c = Client.objects.get(pk='{client_pk}');"
        " u = User.objects.get(username='miriam');"
        " print(WorkItem.objects.create(facility=c.facility, client=c, created_by=u, title='Rückruf').pk)",
    )[-1]


def _seed_file_event(e2e_env, client_pk):
    """A contact whose own type has the ``notiz`` field and a file field; returns (event, file slug)."""
    suffix = uuid.uuid4().hex[:8]
    lines = _shell(
        e2e_env,
        "from core.models import Client, DocumentType, DocumentTypeField, Event, FieldTemplate, User;"
        " from django.utils import timezone;"
        f" c = Client.objects.get(pk='{client_pk}'); f = c.facility;"
        " u = User.objects.get(username='miriam');"
        f" dt = DocumentType.objects.create(facility=f, name='E2E-Merge-{suffix}', sensitivity='normal');"
        " note = FieldTemplate.objects.get(facility=f, slug='notiz');"
        f" scan = FieldTemplate.objects.create(facility=f, name='e2e-scan-{suffix}', field_type='file',"
        "  sensitivity='normal');"
        " DocumentTypeField.objects.create(document_type=dt, field_template=note, sort_order=0);"
        " DocumentTypeField.objects.create(document_type=dt, field_template=scan, sort_order=1);"
        " e = Event.objects.create(facility=f, client=c, document_type=dt, occurred_at=timezone.now(),"
        "  data_json={'notiz': 'Originalwert'}, created_by=u);"
        " print(e.pk); print(scan.slug)",
    )
    return lines[-2], lines[-1]


def _retire_type_of(e2e_env, event_pk):
    _shell(
        e2e_env,
        "from core.models import DocumentType;"
        f" DocumentType.objects.filter(events__pk='{event_pk}').update(is_active=False)",
    )


def _stored_file(e2e_env, event_pk, slug):
    """The file marker of the contact and the number of files that are not deleted."""
    return _shell(
        e2e_env,
        "from core.models import Event;"
        f" e = Event.objects.get(pk='{event_pk}');"
        f" print(e.data_json.get('{slug}')); print(e.attachments.filter(deleted_at__isnull=True).count())",
    )[-2:]


def _server_client_event_notes(e2e_env, client_pk):
    """Liste der ``notiz``-Werte aller (nicht geloeschten) Events eines Klienten."""
    return _shell(
        e2e_env,
        "from core.models import Event;"
        f" [print(e.data_json.get('notiz')) for e in Event.objects.filter(client_id='{client_pk}', is_deleted=False)]",
    )


# ---------------------------------------------------------------------------
# Browser-Helfer


def _cache_bundle(page, client_pk):
    """Bundle holen + verschlüsselt in IndexedDB ablegen (wie der Mitnehmen-Button)."""
    return page.evaluate(
        """async (pk) => {
            const resp = await fetch(`/api/v1/offline/bundle/client/${pk}/`, {
                headers: {Accept: 'application/json'},
            });
            if (!resp.ok) return {ok: false, status: resp.status};
            const bundle = await resp.json();
            await window.offlineStore.saveClientBundle(bundle);
            return {ok: true, events: (bundle.events || []).length};
        }""",
        client_pk,
    )


def _open_offline_detail(page, base_url, client_pk):
    page.goto(f"{base_url}/offline/clients/{client_pk}/", wait_until="domcontentloaded")
    page.locator("[data-testid='offline-event']").first.wait_for(state="visible", timeout=15000)


def _open_inplace_shell(page, base_url, client_pk):
    """Die kanonische URL ``/clients/<pk>/`` OFFLINE oeffnen — der Service Worker
    liefert die In-Place-Shell (Refs #1322), NICHT ``/offline/clients/<pk>/``.
    Voraussetzung: SW aktiv/kontrollierend + Bundle gecacht + offline.
    """
    page.goto(f"{base_url}/clients/{client_pk}/", wait_until="domcontentloaded")
    page.locator("[data-testid='offline-event']").first.wait_for(state="visible", timeout=15000)


def _force_stale_csrf_meta(page):
    """Einen veralteten CSRF-Token im Dokument erzwingen.

    Refs #1966: Die precachte Shell traegt seit dem Neutralitaets-Fix GAR KEIN
    ``<meta name="csrf-token">`` mehr — der maskierte Token unterschied sich
    schon zwischen zwei anonymen Abrufen und machte die Shell zwischen anonym
    und angemeldet verschieden. Der 403-Refresh-Pfad, den die Tests hier
    absichern, bleibt trotzdem erreichbar (jede lange offene Online-Seite kann
    einen rotierten Token tragen), deshalb wird das Meta hier angelegt, wenn es
    fehlt, statt nur ueberschrieben. Ohne das lief der fruehere Aufruf in einen
    ``TypeError`` auf ``null``.
    """
    page.evaluate(
        """() => {
            let meta = document.querySelector('meta[name="csrf-token"]');
            if (!meta) {
                meta = document.createElement('meta');
                meta.setAttribute('name', 'csrf-token');
                document.head.appendChild(meta);
            }
            meta.setAttribute('content', 'stale-precached-token-DEADBEEF');
        }"""
    )


def _observe_view_revalidation(page):
    """Observe complete revalidation promises, including work before fetch starts."""
    page.add_init_script("""(() => {
        const reads = window.__offlineReadState = {pending: 0, counts: new Set()};
        for (const name of ['offline-unsynced-count', 'offline-conflict-count']) {
            window.addEventListener(name, () => reads.counts.add(name));
        }
        let store;
        Object.defineProperty(window, 'offlineStore', {
            configurable: true,
            get: () => store,
            set(next) {
                store = next;
                const revalidate = next.revalidateCachedClient;
                next.revalidateCachedClient = async function(...args) {
                    reads.pending++;
                    try { return await revalidate.apply(this, args); }
                    finally { reads.pending--; }
                };
            },
        });
    })();""")


def _go_offline(page, *, wait_for_revalidation=False):
    if wait_for_revalidation:
        # Refs #2745: the later console assertion concerns the key-loss rebuild.
        # Finish boot revalidation before deliberately disconnecting its fetch.
        page.wait_for_function(
            """() => {
            const reads = window.__offlineReadState;
            const view = document.querySelector('[data-testid="offline-client-view"]');
            return reads.counts.size === 2 && reads.pending === 0 && !Alpine.$data(view).loading;
        }""",
            timeout=10000,
        )
    page.context.set_offline(True)
    page.evaluate("window.dispatchEvent(new Event('offline'))")


def _go_online(page):
    page.context.set_offline(False)
    page.evaluate("window.dispatchEvent(new Event('online'))")


def _wait_for_save_rebuild(page):
    """Wait until saving an edit has rebuilt the record and no other rebuild runs.

    The form hides before the save rebuilds the record from the device, and
    ``saving`` turns false only after that rebuild has returned. An edit opened
    earlier starts from the previous entry, and the finished rebuild closes it
    again because the stored entry changed under it (Refs #2688).
    """
    page.wait_for_function(
        """() => {
            const viewer = document.querySelector('[data-testid="offline-client-view"]');
            const state = viewer && window.Alpine.$data(viewer);
            return Boolean(state) && state.saving === false && state.loading === false;
        }""",
        timeout=10000,
    )


def _edit_notiz_offline(page, event_pk, value):
    """Wait for the edited note to be persisted and the save UI to finish."""
    page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
    page.locator("[data-testid='offline-edit-form']").wait_for(state="visible", timeout=10000)
    page.locator("[data-testid='offline-edit-input-notiz']").fill(value)
    page.locator("[data-testid='offline-edit-save']").click()
    assert wait_until(
        page,
        lambda: page.evaluate(
            """async ({pk, note}) => {
                const record = await window.offlineStore.getOfflineEvent(pk);
                return record?.data?.formData?.notiz === note;
            }""",
            {"pk": event_pk, "note": value},
        ),
        timeout_ms=10000,
    ), "The edited note was not persisted before reconnect"
    page.locator("[data-testid='offline-edit-form']").wait_for(state="hidden", timeout=10000)
    page.wait_for_function(
        """() => {
            const viewer = document.querySelector('[data-testid="offline-client-view"]');
            return viewer && window.Alpine.$data(viewer).saving === false;
        }""",
        timeout=10000,
    )
    # An existing unsynced badge alone does not prove that a re-edit finished.
    page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="visible", timeout=10000)


def _merge_conflict(page, base_url, pk, *, server_rows):
    """Choose "Server" in the named rows of the merge view, leave the others and send."""
    page.goto(f"{base_url}/offline/conflicts/{pk}/", wait_until="domcontentloaded")
    rows = page.get_by_test_id("conflict-row")
    expect(rows.first).to_be_visible(timeout=10000)
    for name in server_rows:
        row = rows.filter(has=page.get_by_role("cell", name=name, exact=True))
        row.get_by_test_id("conflict-choice").select_option("server")
    page.get_by_test_id("conflict-merge").click()
    expect(page.get_by_test_id("conflict-resolved")).to_be_visible(timeout=15000)


# ---------------------------------------------------------------------------


class TestOfflineCreate:
    """Refs #1323: offline NEU angelegte Ereignisse → Replay gegen /events/new/."""

    def test_offline_created_event_replays_to_server(self, browser, base_url, e2e_env):
        client_pk, _ = _seed_client_with_event(e2e_env, notiz="Bestandsereignis")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]

            # Auswahl per Name, nicht per Index: die Bundle-Query sortiert
            # documentTypes nicht, und frühere Suite-Tests (z. B.
            # test_attachment_versioning_stage_b) legen weitere Typen in der
            # geteilten Facility an — [0] wäre dann ein Typ ohne notiz-Feld.
            doc_type_pk = page.evaluate(
                """async (pk) => {
                    const c = await window.offlineStore.getOfflineClient(pk);
                    const dt = c.documentTypes.find((d) => d.name === 'Kontakt');
                    return dt ? dt.pk : null;
                }""",
                client_pk,
            )
            assert doc_type_pk, "Dokumenttyp 'Kontakt' fehlt im Offline-Bundle"

            # Offline neu erfassen + (online) direkt replizieren.
            result = page.evaluate(
                """async (args) => {
                    const rec = await window.offlineEdit.markEventNew(
                        args.clientPk, args.docTypePk,
                        { notiz: 'Offline neu erfasst', dauer: '5' },
                        { occurredAt: '2026-01-02T09:30', documentTypeName: 'Kontakt' }
                    );
                    return await replayInCheckedRun(() => window.offlineEdit.replayModifiedEvent(rec));
                }""",
                {"clientPk": client_pk, "docTypePk": doc_type_pk},
            )
            assert result["status"] == "synced", f"Replay nicht synced: {result!r}"

            page.wait_for_timeout(500)
            notes = _server_client_event_notes(e2e_env, client_pk)
            assert "Offline neu erfasst" in notes, f"neues Event fehlt serverseitig: {notes!r}"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_offline_create_via_viewer_ui_syncs_to_server(self, browser, base_url, e2e_env):
        """Refs #1323: „Neuer Kontakt" im Offline-Viewer — Dokumentationstyp
        waehlen, Felder aus dem Bundle ausfuellen, OFFLINE speichern → beim
        Reconnect gegen /events/new/ angelegt.
        """
        client_pk, _ = _seed_client_with_event(e2e_env, notiz="Bestand")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)

            _go_offline(page)
            page.locator("[data-testid='offline-new-event-btn']").click()
            page.locator("[data-testid='offline-create-form']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='offline-create-doctype']").select_option(label="Kontakt")
            notiz = page.locator("[data-testid='offline-create-input-notiz']")
            notiz.wait_for(state="visible", timeout=10000)
            notiz.fill("Offline neu (UI)")
            page.locator("[data-testid='offline-create-save']").click()

            # Neues Event erscheint als „nicht synchronisiert".
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="visible", timeout=10000)

            # Reconnect → Auto-Replay → serverseitig angelegt, Unsynced verschwindet.
            _go_online(page)
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)

            page.wait_for_timeout(500)
            assert "Offline neu (UI)" in _server_client_event_notes(e2e_env, client_pk)
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()


class TestOfflineReeditOfNewEvent:
    """Refs #1351: Re-Edit eines offline neu angelegten (``localStatus="new"``)
    Events, BEVOR es je synchronisiert wurde.

    Der Offline-Viewer erlaubt das erneute Bearbeiten eines ``new``-Events (die
    Edit-Affordanz ``can_edit_ui`` behandelt ``new`` wie ``modified`` — beide
    sind ``is_unsynced``). ``markEventModified`` (aufgerufen von ``saveEdit``
    OHNE ``localStatus``-Option) darf dabei weder den ``new``-Status noch den
    zugehörigen ``idempotencyKey`` verlieren — sonst zielt jeder weitere
    Replay-Versuch dauerhaft auf ``/events/<lokale-uuid>/edit/`` (existiert
    serverseitig nie) statt auf ``/events/new/``: das Event wird nie angelegt
    (verletzt die S1-Kern-Invariante „unsynced stirbt nie still" — hier stirbt
    es funktional).
    """

    def test_reedit_of_unsynced_new_event_keeps_new_status_and_replays_via_create(self, browser, base_url, e2e_env):
        """Dieser Test ist gegen den heutigen Code ROT: ``markEventModified``
        (``offline-edit.js:174``) überschreibt ``localStatus`` immer mit dem
        Default ``"modified"``, sobald kein ``opts.localStatus`` übergeben
        wird — und genau das tut ``saveEdit`` (``offline-client-view.js``) bei
        jedem Re-Edit über den Offline-Viewer. Die erste Assertion unten
        (``localStatus == "new"`` direkt nach dem Re-Edit, VOR dem Replay)
        schlägt daher heute fehl. Refs #1351.
        """
        client_pk, _ = _seed_client_with_event(e2e_env, notiz="Bestandsereignis")
        # service_workers="block": /events/new/ und /events/<uuid>/edit/ stehen
        # in url-patterns.js QUEUE_PATTERNS — mit aktivem SW liefe der Replay-
        # POST durch dessen eigenen fetch()-Aufruf im SW-Kontext (transparenter
        # Online-Passthrough), den Playwright ueber page.route() NICHT sieht.
        # Der SW-Queue-Pfad ist ein eigenstaendiger, hier nicht relevanter
        # Mechanismus (Strang C) — dieser Test prueft ausschliesslich die
        # offline-edit.js-Replay-Logik, daher SW fuer verlaessliche
        # Request-Zaehlung deaktiviert.
        context = browser.new_context(locale="de-DE", service_workers="block")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)

            _go_offline(page)

            # 1) Offline ein NEUES Event anlegen (localStatus "new").
            page.locator("[data-testid='offline-new-event-btn']").click()
            page.locator("[data-testid='offline-create-form']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='offline-create-doctype']").select_option(label="Kontakt")
            notiz = page.locator("[data-testid='offline-create-input-notiz']")
            notiz.wait_for(state="visible", timeout=10000)
            notiz.fill("Neu offline vor Re-Edit")
            page.locator("[data-testid='offline-create-save']").click()
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="visible", timeout=10000)

            new_event = page.evaluate(
                """async () => {
                    const rows = await window.offlineStore.listModifiedEvents();
                    const row = rows.find((r) => r.localStatus === 'new');
                    return row ? {pk: row.pk, idempotencyKey: row.data.idempotencyKey} : null;
                }"""
            )
            assert new_event, "Neu angelegtes Offline-Event nicht in listModifiedEvents() gefunden"
            new_pk = new_event["pk"]
            original_idempotency_key = new_event["idempotencyKey"]
            assert original_idempotency_key, "markEventNew muss einen idempotencyKey vergeben"

            # 2) Dasselbe, noch ungesyncte Event erneut editieren — der Offline-
            #    Viewer zeigt die Edit-Affordanz auch fuer "new"-Events (can_edit_ui
            #    erlaubt jedes unsynced Event).
            _edit_notiz_offline(page, new_pk, "Geaendert vor Sync (Re-Edit)")

            # Assertion VOR dem Replay: der Re-Edit darf den "new"-Status und den
            # urspruenglichen idempotencyKey nicht verlieren.
            after_reedit = page.evaluate("async (pk) => window.offlineStore.getOfflineEvent(pk)", new_pk)
            assert after_reedit is not None
            assert after_reedit["data"]["formData"]["notiz"] == "Geaendert vor Sync (Re-Edit)"
            assert after_reedit["localStatus"] == "new", (
                "Re-Edit eines offline neu angelegten Events degradiert den Status zu "
                f"{after_reedit['localStatus']!r} statt 'new' zu bleiben (markEventModified "
                "defaultet ohne opts.localStatus auf 'modified'). Refs #1351."
            )
            assert after_reedit["data"]["idempotencyKey"] == original_idempotency_key, (
                "Re-Edit darf den urspruenglichen idempotencyKey nicht durch einen neuen "
                "ersetzen/verlieren (Doppel-Anlage-Schutz, Refs #1109/#1351)."
            )

            # 3) Reconnect via Standard-Helfer _go_online (set_offline(False) +
            #    manuelles dispatchEvent). Die Assertions darunter sind BEWUSST
            #    Fire-Count-agnostisch (Refs Review Task 1): wie oft dabei
            #    "online" feuert, variiert mit der Browser-Version (Chromium
            #    148.x feuert bei set_offline(False) bereits selbst ein natives
            #    Event — zusammen mit dem manuellen dispatch also 2x; aeltere/
            #    kuenftige Versionen ggf. 1x). Da replayAllModifiedEvents keinen
            #    Reentrancy-Guard hat, kann der Replay-POST auf /events/new/
            #    daher 1x ODER 2x rausgehen. Statt einer exakten Request-Zahl
            #    beweisen wir deshalb die Invarianten, die unter JEDEM
            #    Fire-Count gelten muessen:
            #      a) JEDER /events/new/-POST traegt den URSPRUENGLICHEN
            #         Idempotency-Key (genau EIN eindeutiger Key-Wert);
            #      b) KEIN POST auf /events/<uuid>/edit/;
            #      c) die lokale new-Row ist am Ende geloescht;
            #      d) serverseitig existiert das Event mit dem re-editierten
            #         Inhalt (Kern-Invariante: nie still verworfen).
            edit_counter = {"n": 0}
            sent_keys = []

            def _record_new(route):
                sent_keys.append(route.request.headers.get("x-idempotency-key"))
                route.continue_()

            def _count_edit(route):
                edit_counter["n"] += 1
                route.continue_()

            page.route(re.compile(r"/events/new/"), _record_new)
            page.route(
                re.compile(r"/events/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/edit/"),
                _count_edit,
            )

            _go_online(page)

            # Read the physical row: a decrypted null can also mean key loss.
            # Poll in Python so an unresolved JS promise cannot satisfy the wait.
            if not wait_until(
                page,
                lambda: page.evaluate("async (pk) => window.offlineStore.db.events.get(pk)", new_pk) is None,
                timeout_ms=20000,
            ):
                pytest.fail(
                    "Replay did not remove the local new row within 20 seconds. "
                    f"Create requests: {len(sent_keys)}, edit requests: {edit_counter['n']}."
                )

            assert edit_counter["n"] == 0, (
                "Der Replay eines re-editierten new-Events darf NIE auf /events/<uuid>/edit/ "
                f"POSTen (war {edit_counter['n']}x) — diese URL existiert serverseitig nie, das "
                "Event wuerde nie angelegt."
            )
            # Fire-Count-agnostisch: egal ob der Reconnect 1 oder 2 Replay-Laeufe
            # anstiess — jeder rausgegangene Create-POST muss denselben,
            # URSPRUENGLICHEN Idempotency-Key tragen.
            assert sent_keys, "Es ging ueberhaupt kein POST auf /events/new/ raus"
            assert set(sent_keys) == {original_idempotency_key}, (
                "Alle /events/new/-POSTs muessen den URSPRUENGLICHEN Idempotency-Key der "
                f"Neuanlage tragen (genau 1 eindeutiger Wert); gesendet wurden: {sent_keys!r}, "
                f"erwartet: {original_idempotency_key!r}."
            )

            # Kern-Invariante: das Event wurde serverseitig GENAU EINMAL angelegt
            # (mit dem finalen, re-editierten Wert) — nicht still verworfen und
            # nicht dupliziert.
            #
            # "== 1" (Refs #1351/#1383, M6-Sync-Orchestrierung): der frueher
            # dokumentierte Doppel-Fire-Trigger fuer ">= 1" ist mit dem
            # Sync-Orchestrator strukturell ausgeschlossen. Feuert der Reconnect
            # zweimal "online" (Chromium 148.x: natives Event aus set_offline(False)
            # + der manuelle dispatch), koalesziert requestSync PRO TAB (ein Lauf
            # + rerun-Flag) UND der origin-weite exklusive Web Lock serialisiert
            # jede Sync-Sequenz — der zweite Lauf findet die "new"-Row bereits
            # aufgeloest und schickt keinen zweiten POST. Genau EIN /events/new/-
            # POST ⇒ genau EIN Server-Event; die Cache-basierte Server-Idempotenz
            # (F-09/#1109, LocMem pro gunicorn-Worker) muss den Doppel-Submit gar
            # nicht mehr abfangen. Flaked dieser Test wieder auf 2, ist das ein
            # ECHTES Signal ueber den Sync-Orchestrator (Lock/Koaleszenz greift nicht)
            # — dann debuggen, nicht wieder lockern.
            assert wait_until(
                page,
                lambda: "Geaendert vor Sync (Re-Edit)" in _server_client_event_notes(e2e_env, client_pk),
                timeout_ms=20000,
            ), "The server did not persist the edited note after replay"
            notes = _server_client_event_notes(e2e_env, client_pk)
            created = notes.count("Geaendert vor Sync (Re-Edit)")
            assert created == 1, (
                "The server must create exactly one event with the edited note "
                f"(all notes: {notes!r}; idempotency keys: {sent_keys!r})."
            )
            assert notes.count("Neu offline vor Re-Edit") == 0, "Replay persisted the obsolete note"
            assert len(notes) == 2, f"Expected the existing event and exactly one new event: {notes!r}"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()


class TestOfflineEditReplay:
    """Der bisher tote Pfad markEventModified → Replay, end-to-end im Browser."""

    def test_offline_edit_replays_to_synced(self, browser, base_url, e2e_env):
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            cached = _cache_bundle(page, client_pk)
            assert cached["ok"], f"Bundle wurde nicht gecacht: {cached!r}"
            assert cached["events"] >= 1

            _open_offline_detail(page, base_url, client_pk)

            _go_offline(page)
            _edit_notiz_offline(page, event_pk, "Geaenderter Wert offline")

            # Reconnect → Auto-Replay (offline-edit.js online-Listener).
            _go_online(page)

            # Unsynced-Badge verschwindet = synced.
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)
            # Kein Konflikt unterwegs.
            assert page.locator("[data-testid='event-conflict-badge']").count() == 0

            # Server hat den offline gesetzten Wert übernommen.
            page.wait_for_timeout(500)  # kleine Marge für die DB-Sicht des Subprozesses
            assert _server_notiz(e2e_env, event_pk) == "Geaenderter Wert offline"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_rejected_edit_is_corrected_on_the_person_view(self, browser, base_url, e2e_env):
        """Refs #2720: An edit the server rejects (422) during the background
        replay lands under "Nicht uebertragbar". The person opens the person's
        offline view, finds "Bearbeiten" with the stored value and the rejected
        field named, corrects the value and saves: the edit is sent and
        the server holds the corrected value."""
        client_pk, event_pk = _seed_client_with_event(e2e_env)
        limit_script = (
            "from core.models import FieldTemplate;"
            " FieldTemplate.objects.filter(facility__name='Hauptstelle', slug='dauer').update(max_value={limit})"
        )
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)

            _go_offline(page)
            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            page.locator("[data-testid='offline-edit-form']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='offline-edit-input-dauer']").fill("99")
            page.locator("[data-testid='offline-edit-save']").click()
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="visible", timeout=10000)

            # The server now refuses the stored value (maximum below it).
            _shell(e2e_env, limit_script.format(limit=20))
            _go_online(page)
            page.locator("[data-testid='event-dead-badge']").first.wait_for(state="visible", timeout=20000)
            assert page.locator("[data-testid='event-unsynced-badge']").count() == 0

            # Reopen the person: the rejected edit is editable and prefilled.
            _open_offline_detail(page, base_url, client_pk)
            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            page.locator("[data-testid='offline-edit-form']").wait_for(state="visible", timeout=10000)
            assert page.locator("[data-testid='offline-edit-input-dauer']").input_value() == "99"
            assert (
                "dauer"
                in page.locator("[data-testid='offline-edit-form'] [data-testid='offline-edit-error']").inner_text()
            )

            page.locator("[data-testid='offline-edit-input-dauer']").fill("15")
            page.locator("[data-testid='offline-edit-save']").click()
            page.locator("[data-testid='event-dead-badge']").first.wait_for(state="hidden", timeout=20000)
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)

            page.wait_for_timeout(500)
            stored = _shell(
                e2e_env,
                f"from core.models import Event; print(Event.objects.get(pk='{event_pk}').data_json.get('dauer'))",
            )[-1]
            assert stored == "15"
        finally:
            with suppress(Exception):
                _shell(e2e_env, limit_script.format(limit="None"))
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_correction_names_a_field_the_draft_never_had(self, browser, base_url, e2e_env):
        """Refs #3374: the edit is made while ``notiz`` is out of use and refused. The next copy
        offers the field again. The correction form shows it empty with a hint, and saving
        without an entry keeps the value the device does not know."""
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Synthetic value 4711")
        change_field = (
            "from core.models import FieldTemplate;"
            " FieldTemplate.objects.filter(facility__name='Hauptstelle', slug='{slug}').update({change})"
        )
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            _shell(e2e_env, change_field.format(slug="notiz", change="is_active=False"))
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)

            _go_offline(page)
            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            page.locator("[data-testid='offline-edit-input-dauer']").fill("99")
            assert page.locator("[data-testid='offline-edit-input-notiz']").count() == 0
            page.locator("[data-testid='offline-edit-save']").click()
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="visible", timeout=10000)

            _shell(e2e_env, change_field.format(slug="dauer", change="max_value=20"))
            _go_online(page)
            page.locator("[data-testid='event-dead-badge']").first.wait_for(state="visible", timeout=20000)

            _shell(e2e_env, change_field.format(slug="notiz", change="is_active=True"))
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            note = page.locator("[data-testid='offline-edit-input-notiz']")
            expect(note).to_have_value("")
            hint = page.locator("[data-testid='offline-edit-unknown-notiz']")
            expect(hint).to_contain_text("Der gespeicherte Wert ist auf diesem Gerät nicht bekannt.")
            expect(note).to_have_attribute("aria-describedby", hint.get_attribute("id"))
            assert page.locator("[data-testid='offline-edit-unknown-dauer']").count() == 0

            # Without a network the form opens a second time and a third time (Refs #3386): the
            # hint stays, the entry is shown, and the entry can be taken back.
            _go_offline(page)
            form = page.locator("[data-testid='offline-edit-form']")
            for before, entry in (("", "Synthetic entry 0815"), ("Synthetic entry 0815", "")):
                expect(note).to_have_value(before)
                note.fill(entry)
                page.locator("[data-testid='offline-edit-save']").click()
                form.wait_for(state="hidden", timeout=10000)
                _wait_for_save_rebuild(page)
                page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
                expect(note).to_have_value(entry)
                expect(hint).to_contain_text("Der gespeicherte Wert ist auf diesem Gerät nicht bekannt.")

            page.locator("[data-testid='offline-edit-input-dauer']").fill("15")
            page.locator("[data-testid='offline-edit-save']").click()
            form.wait_for(state="hidden", timeout=10000)
            _go_online(page)
            page.locator("[data-testid='event-dead-badge']").first.wait_for(state="hidden", timeout=20000)
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)

            page.wait_for_timeout(500)
            assert _server_notiz(e2e_env, event_pk) == "Synthetic value 4711"
        finally:
            with suppress(Exception):
                _shell(e2e_env, change_field.format(slug="notiz", change="is_active=True"))
            with suppress(Exception):
                _shell(e2e_env, change_field.format(slug="dauer", change="max_value=None"))
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_open_edit_form_survives_counter_rebuild(self, browser, base_url, e2e_env):
        """Refs #2688: a sync counter event rebuilds the offline view from
        IndexedDB; an inline edit form opened before must stay open with the
        typed value, and saving it must still persist and sync."""
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            _go_offline(page)

            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            page.locator("[data-testid='offline-edit-form']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='offline-edit-input-notiz']").fill("Eingabe vor dem Neuaufbau")

            rebuilt = page.evaluate(
                """async () => {
                    const viewer = document.querySelector('[data-testid="offline-client-view"]');
                    const state = window.Alpine.$data(viewer);
                    const idle = async () => {
                        const deadline = Date.now() + 10000;
                        while (state.loading && Date.now() < deadline) {
                            await new Promise((r) => setTimeout(r, 20));
                        }
                        return !state.loading;
                    };
                    if (!(await idle())) return {ok: false, reason: 'busy before'};
                    const before = state.data;
                    const formBefore = document.querySelector('[data-testid="offline-edit-form"]');
                    window.dispatchEvent(new CustomEvent('offline-unsynced-count', {detail: {count: 0}}));
                    const startedNow = state.loading;
                    if (!(await idle())) return {ok: false, reason: 'busy after'};
                    await window.Alpine.nextTick();
                    return {
                        ok: true, startedNow: startedNow, replaced: state.data !== before,
                        sameForm: formBefore === document.querySelector('[data-testid="offline-edit-form"]'),
                    };
                }"""
            )
            # Refs #2745: retaining values in a newly created form is not enough;
            # detaching the old form can drop a click already in progress.
            assert rebuilt == {"ok": True, "startedNow": True, "replaced": True, "sameForm": True}, rebuilt

            form = page.locator("[data-testid='offline-edit-form']")
            assert form.is_visible(), "The open edit form vanished after the counter rebuild"
            assert page.locator("[data-testid='offline-edit-input-notiz']").input_value() == "Eingabe vor dem Neuaufbau"

            page.locator("[data-testid='offline-edit-save']").click()
            form.wait_for(state="hidden", timeout=10000)
            assert wait_until(
                page,
                lambda: page.evaluate(
                    """async (pk) => {
                        const record = await window.offlineStore.getOfflineEvent(pk);
                        return record?.data?.formData?.notiz === 'Eingabe vor dem Neuaufbau';
                    }""",
                    event_pk,
                ),
                timeout_ms=10000,
            ), "The edited note was not persisted"
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="visible", timeout=10000)

            _go_online(page)
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)
            assert page.locator("[data-testid='event-conflict-badge']").count() == 0
            deadline = time.time() + 15
            val = None
            while time.time() < deadline:
                val = _server_notiz(e2e_env, event_pk)
                if val == "Eingabe vor dem Neuaufbau":
                    break
                time.sleep(0.5)
            assert val == "Eingabe vor dem Neuaufbau", f"The saved edit did not reach the server: {val!r}"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_open_edit_form_is_dropped_after_key_loss(self, browser, base_url, e2e_env):
        """Refs #2688: while the stored data cannot be read (key cleared by a
        logout, quick exit or idle wipe in another tab), the open inline form
        and its unsaved input are dropped. A later rebuild with readable data
        and an unchanged entry must not revive the previous session's draft.

        The key loss is simulated at the store boundary: without a session key
        ``getOfflineClient`` returns ``null``, so the view sees exactly that
        for one rebuild before the real store answers again."""
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        _observe_view_revalidation(page)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)

            # The page runs the delivered minified crypto session, and that
            # build carries the key epoch the open form is bound to.
            crypto_scripts = page.evaluate(
                "() => Array.from(document.scripts, (s) => s.src).filter((src) => /\\/js\\/crypto[.]/.test(src))"
            )
            assert len(crypto_scripts) == 1, crypto_scripts
            assert re.search(r"/js/crypto\.min(\.[0-9a-f]+)?\.js$", crypto_scripts[0]), crypto_scripts
            epoch = page.evaluate(
                """async () => typeof window.crypto_session.keyEpoch === 'function'
                    ? await window.crypto_session.keyEpoch()
                    : 'missing'"""
            )
            assert isinstance(epoch, str) and epoch and epoch != "missing", epoch

            _go_offline(page, wait_for_revalidation=True)

            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            page.locator("[data-testid='offline-edit-form']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='offline-edit-input-notiz']").fill("Entwurf der vorherigen Sitzung")

            # Switching to "not available" and back must not log errors
            # (e.g. template expressions reading the released data).
            errors = _track_console_errors(page)
            alpine_warnings = []

            def _on_console(msg):
                if msg.type == "warning" and "Alpine" in msg.text:
                    alpine_warnings.append(msg.text)

            page.on("console", _on_console)

            phases = page.evaluate(
                """async () => {
                    const viewer = document.querySelector('[data-testid="offline-client-view"]');
                    const state = window.Alpine.$data(viewer);
                    const idle = async () => {
                        const deadline = Date.now() + 10000;
                        while (state.loading && Date.now() < deadline) {
                            await new Promise((r) => setTimeout(r, 20));
                        }
                        await new Promise((r) => setTimeout(r, 50));
                        return !state.loading;
                    };
                    const rebuild = async () => {
                        window.dispatchEvent(new CustomEvent('offline-unsynced-count', {detail: {count: 0}}));
                        const startedNow = state.loading;
                        return (await idle()) && startedNow;
                    };
                    const snapshot = () => ({
                        available: state.available,
                        dataHeld: state.data !== null,
                        editing: ((state.data && state.data.events) || []).some((e) => e.editing),
                        editValues: Object.keys(state.editValues || {}).length,
                        unavailableShown: Boolean(document.querySelector('[data-testid="offline-not-available"]')),
                        formShown: Boolean(document.querySelector('[data-testid="offline-edit-form"]')),
                    });
                    if (!(await idle())) return {ok: false, reason: 'busy before'};
                    const store = window.offlineClient;
                    const realRead = store.getOfflineClient;
                    store.getOfflineClient = async () => null;
                    let lost;
                    try {
                        if (!(await rebuild())) return {ok: false, reason: 'no rebuild while key lost'};
                        lost = snapshot();
                    } finally {
                        store.getOfflineClient = realRead;
                    }
                    if (!(await rebuild())) return {ok: false, reason: 'no rebuild after key returned'};
                    return {ok: true, lost: lost, back: snapshot()};
                }"""
            )
            assert phases.get("ok"), phases
            assert phases["lost"] == {
                "available": False,
                "dataHeld": False,
                "editing": False,
                "editValues": 0,
                "unavailableShown": True,
                "formShown": False,
            }, phases
            assert phases["back"] == {
                "available": True,
                "dataHeld": True,
                "editing": False,
                "editValues": 0,
                "unavailableShown": False,
                "formShown": False,
            }, phases

            page.locator("[data-testid='offline-event']").first.wait_for(state="visible", timeout=10000)
            assert page.locator("[data-testid='offline-edit-form']").count() == 0
            assert errors == [], errors
            assert alpine_warnings == [], alpine_warnings

            # Reopening prefills from the stored entry, not from the old draft.
            page.locator(f"[data-testid='offline-edit-btn-{event_pk}']").click()
            page.locator("[data-testid='offline-edit-form']").wait_for(state="visible", timeout=10000)
            assert page.locator("[data-testid='offline-edit-input-notiz']").input_value() == "Originalwert"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_inplace_shell_offline_edit_syncs_despite_stale_csrf(self, browser, base_url, e2e_env):
        """Refs #1330: Offline-Edit auf der SW-servierten In-Place-Shell unter der
        kanonischen URL ``/clients/<pk>/`` (Refs #1322) muss beim Reconnect
        synchronisieren — auch wenn das Dokument einen veralteten
        ``<meta name="csrf-token">`` traegt. Der Replay darf am 403 nicht als
        „revoked" scheitern, sondern muss den Token auffrischen und erneut
        senden.

        Refs #1966: Die Shell selbst liefert kein CSRF-Meta mehr aus (das wird
        hier mitgeprueft); der veraltete Token wird deshalb explizit gesetzt,
        um den 403-Zweig deterministisch zu treffen.
        """
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _wait_for_active_service_worker(page)

            # Offline → kanonische URL: der SW liefert die In-Place-Shell.
            _go_offline(page)
            _open_inplace_shell(page, base_url, client_pk)
            assert page.url.rstrip("/").endswith(f"/clients/{client_pk}"), f"kein In-Place-Render, URL={page.url}"

            # Refs #1966: Die aus dem Precache gelieferte Shell traegt kein
            # Nutzer-Chrome — hier stellvertretend das CSRF-Meta, das der
            # Byte-Gleichheit als erstes im Weg stand.
            assert page.evaluate("() => document.querySelector('meta[name=\"csrf-token\"]') === null"), (
                "Die precachte Shell liefert wieder ein CSRF-Meta aus (Refs #1966)"
            )

            _edit_notiz_offline(page, event_pk, "Shell-Edit offline")

            # Die gecachte Shell traegt ein veraltetes CSRF-Meta — deterministisch
            # reproduzieren (in Produktion: Snapshot der Precache-Zeit vor der
            # Login-Token-Rotation), damit der Replay-POST erst einen 403 kassiert.
            _force_stale_csrf_meta(page)

            # Reconnect (auf der Shell-Seite bleibend) → Auto-Replay.
            _go_online(page)

            # Erfolg: Unsynced-Badge verschwindet (synced), kein Konflikt,
            # Server traegt den offline gesetzten Wert.
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)
            assert page.locator("[data-testid='event-conflict-badge']").count() == 0
            page.wait_for_timeout(500)
            assert _server_notiz(e2e_env, event_pk) == "Shell-Edit offline"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_csrf_403_refresh_uses_endpoint_not_login_scrape(self, browser, base_url, e2e_env):
        """Refs #1408: Der 403-Refresh-Pfad des Replays holt den frischen
        CSRF-Token vom dedizierten Endpoint ``/api/v1/offline/csrf/`` — es
        findet KEIN ``/login/``-HTML-Scrape mehr statt (das fragile Muster aus
        #1330/#1332). Gleiche Mechanik wie der Stale-CSRF-Regressionstest, hier
        aber mit Netz-Beobachtung ueber die Replay-Phase.
        """
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _wait_for_active_service_worker(page)

            _go_offline(page)
            _open_inplace_shell(page, base_url, client_pk)
            _edit_notiz_offline(page, event_pk, "Endpoint-Refresh offline")

            # Stale-CSRF deterministisch reproduzieren → der Replay-POST kassiert
            # erst einen 403 und muss den Token auffrischen.
            _force_stale_csrf_meta(page)

            # Ab hier die Requests mitschneiden — NACH dem Login, damit dessen
            # eigene /login/-Navigation nicht mitzaehlt.
            seen: list[str] = []
            page.on("request", lambda req: seen.append(req.url))

            _go_online(page)
            page.locator("[data-testid='event-unsynced-badge']").first.wait_for(state="hidden", timeout=20000)
            page.wait_for_timeout(500)
            assert _server_notiz(e2e_env, event_pk) == "Endpoint-Refresh offline"

            # Der Refresh lief ueber den Endpoint …
            assert any("/api/v1/offline/csrf/" in u for u in seen), (
                f"CSRF-Endpoint wurde im 403-Refresh-Pfad nicht aufgerufen: {seen}"
            )
            # … und NICHT ueber einen /login/-HTML-Fetch (Scrape).
            assert not any(re.search(r"/login/(\?|$)", u) for u in seen), (
                f"Unerwarteter /login/-Fetch im Replay (HTML-Scrape statt Endpoint): {seen}"
            )
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_offline_edit_conflict_when_server_changed(self, browser, base_url, e2e_env):
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]

            _open_offline_detail(page, base_url, client_pk)

            _go_offline(page)
            _edit_notiz_offline(page, event_pk, "Mein lokaler Wert")

            # Konkurrenz-Änderung am Server WÄHREND offline → Offline-Token veraltet.
            _bump_server_event(e2e_env, event_pk, "Server hat zuerst geaendert")

            # Reconnect → Replay erkennt den Konflikt (409), nicht stilles LWW.
            _go_online(page)

            conflict = page.locator("[data-testid='event-conflict-badge']").first
            conflict.wait_for(state="visible", timeout=20000)
            assert f"/offline/conflicts/{event_pk}/" in (conflict.get_attribute("href") or "")
            # Unsynced-Badge ist im Konfliktstatus weg (localStatus=conflict ≠ modified).
            assert page.locator("[data-testid='event-unsynced-badge']").count() == 0

            # Server-Wert bleibt der konkurrierende Stand — der lokale Edit hat NICHT
            # überschrieben (kein silent Last-Write-Wins).
            page.wait_for_timeout(500)
            assert _server_notiz(e2e_env, event_pk) == "Server hat zuerst geaendert"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_conflict_resolver_keep_server_resolves(self, browser, base_url, e2e_env):
        """Refs #1327: Der Konflikt-Resolver (/offline/conflicts/<pk>/) ist
        end-to-end verdrahtet — der 409-Konflikt liefert eine feldweise
        Gegenueberstellung mit keepLocal/keepServer/keepMerged; „Server-Version
        uebernehmen" loest den Konflikt auf und verwirft den lokalen Edit.
        """
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            _go_offline(page)
            _edit_notiz_offline(page, event_pk, "Mein lokaler Wert")
            _bump_server_event(e2e_env, event_pk, "Server hat zuerst geaendert")
            _go_online(page)
            page.locator("[data-testid='event-conflict-badge']").first.wait_for(state="visible", timeout=20000)

            # Resolver oeffnen — feldweiser Diff + alle drei Auswahl-Aktionen da.
            page.goto(f"{base_url}/offline/conflicts/{event_pk}/", wait_until="domcontentloaded")
            page.locator("[data-testid='conflict-resolver-view']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='conflict-diff-table']").wait_for(state="visible", timeout=10000)
            assert page.locator("[data-testid='conflict-keep-local']").count() == 1
            assert page.locator("[data-testid='conflict-keep-server']").count() == 1
            assert page.locator("[data-testid='conflict-merge']").count() == 1

            # „Server-Version uebernehmen" → aufgeloest, lokaler Edit verworfen.
            page.locator("[data-testid='conflict-keep-server']").click()
            page.locator("[data-testid='conflict-resolved']").wait_for(state="visible", timeout=15000)

            page.wait_for_timeout(500)
            assert _server_notiz(e2e_env, event_pk) == "Server hat zuerst geaendert"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_conflict_resolver_keep_local_resolves(self, browser, base_url, e2e_env):
        """#1426 (T21): „Meine Version behalten" (keepLocal) spielt den lokalen
        Wert mit frischem Token gegen den Server-Stand → der Server uebernimmt den
        lokalen Wert (Server-Round-Trip, anders als keepServer)."""
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            _go_offline(page)
            _edit_notiz_offline(page, event_pk, "Mein lokaler Wert")
            _bump_server_event(e2e_env, event_pk, "Server hat zuerst geaendert")
            _go_online(page)
            page.locator("[data-testid='event-conflict-badge']").first.wait_for(state="visible", timeout=20000)

            page.goto(f"{base_url}/offline/conflicts/{event_pk}/", wait_until="domcontentloaded")
            page.locator("[data-testid='conflict-resolver-view']").wait_for(state="visible", timeout=10000)
            page.locator("[data-testid='conflict-diff-table']").wait_for(state="visible", timeout=10000)

            page.locator("[data-testid='conflict-keep-local']").click()
            page.locator("[data-testid='conflict-resolved']").wait_for(state="visible", timeout=15000)

            import time as _t

            deadline = _t.time() + 15
            val = None
            while _t.time() < deadline:
                val = _server_notiz(e2e_env, event_pk)
                if val == "Mein lokaler Wert":
                    break
                _t.sleep(0.5)
            assert val == "Mein lokaler Wert", f"keepLocal muss den lokalen Wert durchsetzen: {val!r}"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_conflict_resolver_merge_resolves(self, browser, base_url, e2e_env):
        """#1426 (T21): „Manuell mergen" (keepMerged) uebernimmt pro Feld die
        gewaehlte Seite. Hier notiz=lokal, dauer=server → der Server traegt nach
        dem Merge eine MISCHUNG (weder rein-lokal noch rein-server) — genau das
        unterscheidet den Merge-Pfad von keepLocal/keepServer."""
        client_pk, event_pk = _seed_client_with_event(e2e_env, notiz="Originalwert")
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            _go_offline(page)
            _edit_notiz_offline(page, event_pk, "Lokaler Wert")
            # Server aendert BEIDE Felder (notiz UND dauer), damit die Feld-Wahl
            # ein von beiden Reinformen verschiedenes Ergebnis erzeugen kann.
            _shell(
                e2e_env,
                "from core.models import Event;"
                f" e = Event.objects.get(pk='{event_pk}');"
                " e.data_json = dict(e.data_json or {}, notiz='Server-Wert', dauer=99);"
                " e.save()",
            )
            _go_online(page)
            page.locator("[data-testid='event-conflict-badge']").first.wait_for(state="visible", timeout=20000)

            page.goto(f"{base_url}/offline/conflicts/{event_pk}/", wait_until="domcontentloaded")
            page.locator("[data-testid='conflict-diff-table']").wait_for(state="visible", timeout=10000)

            # Pro Feld waehlen: notiz → lokal, dauer → server.
            page.locator("[data-testid='conflict-row']").filter(has_text="notiz").locator(
                "[data-testid='conflict-choice']"
            ).select_option("local")
            page.locator("[data-testid='conflict-row']").filter(has_text="dauer").locator(
                "[data-testid='conflict-choice']"
            ).select_option("server")
            page.locator("[data-testid='conflict-merge']").click()
            page.locator("[data-testid='conflict-resolved']").wait_for(state="visible", timeout=15000)

            import time as _t

            deadline = _t.time() + 15
            notiz = dauer = None
            while _t.time() < deadline:
                notiz = _server_notiz(e2e_env, event_pk)
                dauer = _shell(
                    e2e_env,
                    f"from core.models import Event; print(Event.objects.get(pk='{event_pk}').data_json.get('dauer'))",
                )[-1]
                if notiz == "Lokaler Wert" and dauer == "99":
                    break
                _t.sleep(0.5)
            assert notiz == "Lokaler Wert", f"notiz muss die LOKALE Wahl tragen: {notiz!r}"
            assert dauer == "99", f"dauer muss die SERVER-Wahl (99) tragen: {dauer!r}"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_merge_of_a_task_accepts_the_server_status(self, browser, base_url, e2e_env):
        """Refs #3352: the merge view lists the status of a task, which its edit form cannot change."""
        client_pk, _ = _seed_client_with_event(e2e_env)
        task_pk = _seed_task(e2e_env, client_pk)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            _go_offline(page)
            page.get_by_test_id(f"offline-wi-edit-btn-{task_pk}").click()
            form = page.get_by_test_id("offline-wi-edit-form")
            form.get_by_test_id("offline-wi-input-title").fill("Eigener Titel")
            form.get_by_test_id("offline-wi-edit-save").click()
            expect(page.get_by_test_id("workitem-unsynced-badge")).to_be_visible(timeout=10000)
            _shell(
                e2e_env,
                "from core.models import WorkItem;"
                f" t = WorkItem.objects.get(pk='{task_pk}');"
                " t.status = 'in_progress'; t.priority = 'urgent'; t.save()",
            )
            _go_online(page)
            expect(page.get_by_test_id("workitem-conflict-badge")).to_be_visible(timeout=20000)

            _merge_conflict(page, base_url, task_pk, server_rows=["priority", "status"])

            task = _shell(
                e2e_env,
                "from core.models import WorkItem;"
                f" t = WorkItem.objects.get(pk='{task_pk}'); print(t.title); print(t.priority); print(t.status)",
            )[-3:]
            assert task == ["Eigener Titel", "urgent", "in_progress"]
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_merge_of_a_contact_keeps_its_file(self, browser, base_url, e2e_env, tmp_path):
        """Refs #3352: a stored file is part of the server version, but no text to send back."""
        client_pk, _ = _seed_client_with_event(e2e_env)
        event_pk, slug = _seed_file_event(e2e_env, client_pk)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)
        try:
            _do_real_login(page, base_url)
            page.goto(f"{base_url}/events/{event_pk}/edit/", wait_until="domcontentloaded")
            page.locator(f"input[name='{slug}']").set_input_files(_make_pdf_file(tmp_path, "scan.pdf"))
            page.get_by_role("button", name="Änderungen speichern").click()
            page.wait_for_url(f"{base_url}/events/{event_pk}/", timeout=15000)
            stored = _stored_file(e2e_env, event_pk, slug)
            assert "__files__" in stored[0] and stored[1] == "1", stored

            assert _cache_bundle(page, client_pk)["ok"]
            _open_offline_detail(page, base_url, client_pk)
            _go_offline(page)
            _edit_notiz_offline(page, event_pk, "Lokaler Wert")
            _bump_server_event(e2e_env, event_pk, "Server-Wert")
            _go_online(page)
            expect(page.get_by_test_id("event-conflict-badge").first).to_be_visible(timeout=20000)

            _merge_conflict(page, base_url, event_pk, server_rows=[slug])

            assert _server_notiz(e2e_env, event_pk) == "Lokaler Wert"
            assert _stored_file(e2e_env, event_pk, slug) == stored
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()
            _retire_type_of(e2e_env, event_pk)


# ── Edit-Replay-Robustheit: 429-Batch-Abbruch, dead-Letter, Token-Fallback ──
# Refs #1351/#1384. Diese Tests treiben offline-edit.js ausschliesslich gegen
# Playwright-Route-Mocks (nie gegen den echten Server-Contract, der teils
# noch anders antwortet — die Server-Seite entsteht parallel in Strang B).


def _bootstrap_store(page, base_url):
    """Crypto-Session direkt ableiten (kein Passwort-Formular) — analog
    ``test_offline_store.py::_bootstrap``, fuer Tests, die nur die
    offline-store/offline-edit-Schicht isoliert (mit Route-Mocks statt
    echtem Server-Contract) treiben und daher ohne den ``manage.py
    shell``-Seed/echten Login auskommen."""
    page.goto(base_url, wait_until="domcontentloaded")
    page.wait_for_function("window.crypto_session && window.offlineStore && window.offlineEdit")
    page.evaluate(
        """async () => {
            await window.crypto_session.clearSessionKey();
            await window.offlineStore.purgeAll();
            await window.crypto_session.deriveSessionKey('pw', 'YWJjZGVmZ2hpamtsbW5vcA');
        }"""
    )


def test_cached_updated_at_fallback_reads_real_token_from_clean_event(authenticated_page, base_url):
    """Dieser Test ist gegen den heutigen Code ROT: ``_cachedUpdatedAt``
    (offline-edit.js:140-150) liest ``cached.updated_at`` /
    ``cached.expectedUpdatedAt`` — ``cached`` ist aber die Store-ROW
    (``{pk, clientPk, ..., data}``), das Envelope mit dem echten Token liegt
    in ``cached.data``. Der Fallback liefert daher IMMER ``""`` statt des
    echten Server-``updated_at`` (F-07/#1109 war dadurch nie funktionsfaehig),
    sobald ``markEventModified`` ohne explizites ``opts.expectedUpdatedAt``
    aufgerufen wird — ein leerer Token loest serverseitig den
    ``missing-token``-409-Fall aus und taeuscht einen Konflikt vor, wo keiner
    existiert. Refs #1384."""
    page = authenticated_page
    _bootstrap_store(page, base_url)
    result = page.evaluate(
        """async () => {
            const s = window.offlineStore;
            const future = new Date(Date.now() + 3600e3).toISOString();
            const PK = 'ffffffff-0000-4000-8000-000000000001';
            await s.saveClientBundle({
                client: {pk: 'client-1384-fallback', pseudonym: 'FALLBACK'},
                expires_at: future, ttl: 3600,
                events: [{
                    pk: PK, occurred_at: future, updated_at: '2026-05-01T12:00:00Z',
                    data_fields: {notiz: 'a'},
                }],
            });
            const record = await window.offlineEdit.markEventModified(
                PK, {notiz: 'b'}, {clientPk: 'client-1384-fallback'}
            );
            return record.data.expectedUpdatedAt;
        }"""
    )
    assert result == "2026-05-01T12:00:00Z", (
        f"Token-Fallback muss den echten updated_at aus dem gecachten Event liefern, war {result!r}"
    )


def test_transient_key_loss_during_replay_skips_without_tokenless_post(authenticated_page, base_url):
    """Dieser Test ist gegen den heutigen Code ROT: ``_cachedUpdatedAt``
    faengt JEDEN Fehler (inkl. ``NoSessionKeyError``) ab und degradiert zu
    ``""`` — ein tokenloser POST wuerde serverseitig als ``missing-token``
    (409) einen Konflikt vortaeuschen, wo in Wahrheit nur der Schluessel
    gerade (Idle-Lock #1324) transient gesperrt ist. Simuliert die enge Race
    zwischen dem ``hasSessionKey()``-Gate am Anfang von
    ``replayModifiedEvent`` (muss ``true`` liefern) und dem spaeteren
    ``_cachedUpdatedAt()``-Aufruf (muss in dieser Race ``false`` sehen), indem
    ``hasSessionKey()`` beim ZWEITEN Aufruf ``false`` liefert. Refs #1384."""
    page = authenticated_page
    _bootstrap_store(page, base_url)
    result = page.evaluate(
        """async () => {
            const s = window.offlineStore;
            const future = new Date(Date.now() + 3600e3).toISOString();
            const PK = 'ffffffff-0000-4000-8000-000000000002';
            await s.saveClientBundle({
                client: {pk: 'client-1384-locked', pseudonym: 'LOCKED'},
                expires_at: future, ttl: 3600,
                events: [{pk: PK, occurred_at: future, updated_at: '2026-05-01T12:00:00Z'}],
            });
            await s.saveOfflineEdit({
                pk: PK, clientPk: 'client-1384-locked', occurredAt: future,
                localStatus: 'modified',
                data: {formData: {notiz: 'ohne expliziten Token'}, expectedUpdatedAt: ''},
            });

            let postWentOut = false;
            const origFetch = window.fetch;
            window.fetch = (url, opts) => {
                if (String(url || '').includes('/edit/')) {
                    postWentOut = true;
                    return Promise.resolve(new Response('{}', {status: 200}));
                }
                return origFetch(url, opts);
            };
            // Record noch mit dem ECHTEN Schluessel lesen (getOfflineEvent
            // entschluesselt).
            const record = await s.getOfflineEvent(PK);

            // Refs #1476 (R8): window.crypto_session ist eingefroren — eine
            // Methode laesst sich nicht mehr austauschen. Die Bindung bleibt
            // aber configurable; die transiente Key-Verlust-Race (erster
            // hasSessionKey()-Aufruf true, zweiter false) wird daher ueber das
            // UNTERSTUETZTE Ersetzen der ganzen Bindung per defineProperty
            // simuliert (genau der Weg, den auch der Modul-Reload nimmt).
            // Only the replay's own gates (offline-edit.js) take part in the
            // race; other page code asking for the key meanwhile gets the
            // real answer and is counted separately.
            const orig = window.crypto_session;
            let calls = 0;
            let foreignCalls = 0;
            const fake = {
                ready: () => (orig.ready ? orig.ready() : Promise.resolve()),
                hasSessionKey: () => {
                    if (!String(new Error().stack).includes('/offline-edit.min.js')) {
                        foreignCalls += 1;
                        return orig.hasSessionKey();
                    }
                    calls += 1;
                    return calls === 1;
                },
            };
            Object.defineProperty(window, 'crypto_session', {
                value: fake, configurable: true, writable: false, enumerable: true,
            });
            // Page code outside the replay (autosave runs its key check after
            // every HTMX swap since #2561) may ask for the key in this window;
            // a lazy dashboard swap does exactly that.
            document.dispatchEvent(new CustomEvent('htmx:afterSwap'));
            let replayResult;
            try {
                replayResult = await replayInCheckedRun(() => window.offlineEdit.replayModifiedEvent(record));
            } finally {
                Object.defineProperty(window, 'crypto_session', {
                    value: orig, configurable: true, writable: false, enumerable: true,
                });
                window.fetch = origFetch;
            }
            return { replayResult, postWentOut, calls, foreignCalls };
        }"""
    )
    assert result["foreignCalls"] >= 1, f"The dispatched swap must reach the key check: {result!r}"
    assert result["calls"] == 2, f"Erwartete Gate-Aufrufe (top-level + _cachedUpdatedAt): {result!r}"
    assert result["replayResult"]["status"] == "locked", f"Erwarteter Status 'locked': {result!r}"
    assert result["postWentOut"] is False, "Kein tokenloser POST — das Event darf gar nicht erst gesendet werden"


class TestOfflineEditReplayRobustness:
    """Refs #1351/#1384: 429-Batch-Abbruch und dead-Letter fuer den
    dedizierten Edit-Replay (offline-edit.js) — Pendant zur generischen
    Queue-Klassifikation (offline-queue.js, siehe
    ``test_offline_store.py::TestQueueReplayClassification``), hier aber
    ueber ``replayModifiedEvent``/``replayAllModifiedEvents``.
    ``service_workers="block"``: die Mock-URLs treffen QUEUE_PATTERNS (Refs
    Task 1, #1351)."""

    def test_429_aborts_batch_after_first_event(self, browser, base_url, _login_storage_state):
        """Dieser Test ist gegen den heutigen Code ROT:
        ``replayAllModifiedEvents`` bricht die Schleife heute NUR bei
        network-error/offline ab (offline-edit.js:436-441) — ein 429 auf dem
        ersten Event laesst die Schleife ungebremst zum zweiten Event
        weiterlaufen und verbrennt das Ratelimit-Budget des Nutzers weiter.
        Refs #1384."""
        context = browser.new_context(storage_state=_login_storage_state, locale="de-DE", service_workers="block")
        page = context.new_page()
        try:
            _bootstrap_store(page, base_url)
            hits = {"n": 0}

            def _handler(route):
                hits["n"] += 1
                route.fulfill(status=429, content_type="application/json", body="{}")

            page.route(re.compile(r"/events/(11111111|22222222)"), _handler)

            result = page.evaluate(
                """async () => {
                    const s = window.offlineStore;
                    await s.saveOfflineEdit({
                        pk: '11111111-1111-4111-8111-111111111111', clientPk: 'c1',
                        occurredAt: '2026-01-01T00:00:00Z', localStatus: 'modified',
                        data: {formData: {notiz: 'a'}, expectedUpdatedAt: 'etag-1'},
                    });
                    await s.saveOfflineEdit({
                        pk: '22222222-2222-4222-8222-222222222222', clientPk: 'c1',
                        occurredAt: '2026-01-01T00:00:00Z', localStatus: 'modified',
                        data: {formData: {notiz: 'b'}, expectedUpdatedAt: 'etag-2'},
                    });
                    await replayInCheckedRun(() => window.offlineEdit.replayAllModifiedEvents());
                    return {
                        first: await s.getOfflineEvent('11111111-1111-4111-8111-111111111111'),
                        second: await s.getOfflineEvent('22222222-2222-4222-8222-222222222222'),
                    };
                }"""
            )
            assert hits["n"] == 1, "429 muss den Batch NACH dem ersten Event abbrechen"
            assert result["first"]["localStatus"] == "modified", "Record bleibt unveraendert (kein Datenverlust)"
            assert result["second"]["localStatus"] == "modified", "Zweites Event darf gar nicht erst versucht werden"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()

    def test_404_marks_event_dead_and_stops_auto_retry(self, browser, base_url, _login_storage_state):
        """Dieser Test ist gegen den heutigen Code ROT: ein 404 beim
        Edit-Replay liefert heute ``{status: "revoked"}``, der Record bleibt
        aber ``localStatus: "modified"`` (offline-edit.js:400-407) — jeder
        weitere Reconnect versucht denselben, serverseitig geloeschten Edit
        ENDLOS erneut zu POSTen. Refs #1384."""
        context = browser.new_context(storage_state=_login_storage_state, locale="de-DE", service_workers="block")
        page = context.new_page()
        try:
            _bootstrap_store(page, base_url)
            hits = {"n": 0}

            def _handler(route):
                hits["n"] += 1
                route.fulfill(status=404, content_type="text/html", body="Not Found")

            page.route(re.compile(r"/events/33333333"), _handler)

            result = page.evaluate(
                """async () => {
                    const s = window.offlineStore;
                    await s.saveOfflineEdit({
                        pk: '33333333-3333-4333-8333-333333333333', clientPk: 'c1',
                        occurredAt: '2026-01-01T00:00:00Z', localStatus: 'modified',
                        data: {formData: {notiz: 'weg'}, expectedUpdatedAt: 'etag-3'},
                    });
                    await replayInCheckedRun(() => window.offlineEdit.replayAllModifiedEvents());
                    const afterFirst = await s.getOfflineEvent('33333333-3333-4333-8333-333333333333');
                    // Zweiter Lauf: darf NICHT erneut senden (kein Auto-Retry fuer dead).
                    await replayInCheckedRun(() => window.offlineEdit.replayAllModifiedEvents());
                    return { afterFirst };
                }"""
            )
            assert result["afterFirst"]["localStatus"] == "dead"
            assert result["afterFirst"]["data"]["deadReason"] == "not-found"
            assert hits["n"] == 1, "Ein dead Event darf im naechsten Replay-Lauf NICHT erneut gesendet werden"
        finally:
            with suppress(Exception):
                page.evaluate("async () => { if (window.offlineStore) await window.offlineStore.purgeAll(); }")
            context.close()
