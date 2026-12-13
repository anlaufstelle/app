"""LegalHold-Lifecycle (#744).

Aus ``services/retention.py`` ausgekoppelt — eigenes Thema (Sperre
gegen Loeschung; orthogonal zu Vorschlaegen und Enforcement).
"""

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import (
    Activity,
    AuditLog,
    Case,
    Client,
    Event,
    EventHistory,
    KnowledgeArticle,
    LegalHold,
    RetentionProposal,
    Settings,
    WorkItem,
)
from core.models.settings import LEGAL_HOLD_SETTINGS
from core.services.audit import audit_retention_decision
from core.services.events.history_diff import is_redaction_marker
from core.services.facility import ensure_settings_for_facility
from core.services.knowledge_holds import ARTICLE_HOLD, capture_article_schema
from core.services.system.settings import lock_current_settings

#: Meldung, wenn die handelnde Person nicht zur Einrichtung des Holds gehoert
#: bzw. nicht zu der, in der er angelegt werden soll — Wortlaut wie in den
#: uebrigen Diensten mit Einrichtungsgrenze (Refs #2374).
LEGAL_HOLD_OTHER_FACILITY_MESSAGE = _("Aufbewahrungssperre gehört zu einer anderen Einrichtung.")

#: Meldung, wenn der Hold seit dem Laden der Uebersicht bereits aufgehoben
#: wurde (Stil ``PROPOSAL_ALREADY_DECIDED_MESSAGE``, Refs #2374).
LEGAL_HOLD_ALREADY_DISMISSED_MESSAGE = _(
    "Diese Aufbewahrungssperre wurde zwischenzeitlich bereits aufgehoben — bitte die Übersicht neu laden."
)

#: Meldung, wenn ein paralleler Vorgang den Fall waehrend der Sperrwartezeit an
#: eine andere Person gehaengt hat (Gegenstueck zu
#: ``TARGET_BINDING_CHANGED_MESSAGE`` fuer Ereignisse, Refs #2374).
CASE_BINDING_CHANGED_MESSAGE = _(
    "Die Personenzuordnung des Falls wurde zwischenzeitlich geändert — bitte die Ansicht neu laden."
)

#: Meldung, wenn fuer den Vorschlag bereits ein Hold besteht (Status
#: ``held``) — derselbe Wortlaut wie die Absage der Hold-View beim
#: Doppelklick, die die Vorschlagskarte an ihrer Stelle zeigt (Refs #2374).
PROPOSAL_ALREADY_HELD_MESSAGE = _("Für diesen Vorschlag existiert bereits ein aktiver Hold.")

#: Message when a hold is requested on an approved proposal while a newer
#: proposal of the same target is still open or deferred (Refs #2374). Only one
#: proposal per target may be active; the hold belongs on the open one.
PROPOSAL_OTHER_ACTIVE_MESSAGE = _(
    "Für dieses Ereignis liegt ein weiterer offener Löschvorschlag vor — "
    "bitte die Übersicht neu laden und den Hold dort anlegen."
)


def _row_content_is_gone(row) -> bool:
    """Hat DIESE Fassung ihre Werte verloren? (Finding B)

    ``redacted_at`` allein reicht nicht: die Art.-17-/K-Anon-Kaskade
    (``_redact_event_history``) ersetzt beide Payloads durch
    ``{"_redacted": True, "anonymized": True}``, **stempelt aber nichts** — den
    Zeitstempel gibt es erst seit ADR-050. Fuer solche Alt-Redaktionen lieferte
    die Pruefung ``false``, obwohl die Inhalte getilgt sind.

    Die Abgrenzung nach unten ist genauso wichtig wie die Erkennung: seit Refs
    #714 schreibt **jeder** Loeschpfad eine DELETE-Zeile, deren ``data_before``
    den Marker ``{"_redacted": True, "fields": [...]}`` traegt. Das ist der
    normale Loeschmarker und bedeutet gerade **nicht**, dass fruehere Fassungen
    fehlen — CREATE und UPDATE stehen dann noch vollstaendig da. Wuerde er als
    Redaktion zaehlen, truege jeder Hold auf ein frisch geloeschtes Ereignis
    faelschlich das Verspaetungsmerkmal, und die Aussage verloere ihren Wert.

    Unterschieden wird deshalb so:

    * ``redacted_at`` gesetzt — der Sweep war hier (eindeutig);
    * ``data_after`` traegt einen Marker — eine DELETE-Zeile hat gar kein
      ``data_after`` (``soft_delete_event`` schreibt nur ``data_before``), also
      ist das immer eine Redaktion;
    * ``data_before`` traegt einen Marker auf einer **Nicht**-DELETE-Zeile;
    * ``anonymized`` **im Marker** — das Merkmal der Art.-17-Kaskade, das der
      Loeschpfad nie schreibt; es entlarvt die Redaktion auch auf einer
      DELETE-Zeile. Es zaehlt nur zusammen mit dem Redaktionsflag: der Slug ist
      nicht reserviert, und ein gleichnamiges Nutzdatenfeld ist kein Beleg.
    """
    if row.redacted_at is not None:
        return True
    for payload in (row.data_before, row.data_after):
        # ``anonymized`` zaehlt NUR zusammen mit dem Redaktionsflag: der Slug ist
        # nicht reserviert, ein Dokumentationstyp darf ein gewoehnliches
        # Ja/Nein-Feld dieses Namens fuehren. Allein gewertet, machte ein
        # befuelltes Nutzdatenfeld jeden spaeteren Hold faelschlich „verspaetet".
        if is_redaction_marker(payload) and payload.get("anonymized"):
            return True
    if is_redaction_marker(row.data_after):
        return True
    return row.action != EventHistory.Action.DELETE and is_redaction_marker(row.data_before)


def _history_is_incomplete(event) -> bool:
    """Sind frühere Fassungen dieses Ereignisses nicht mehr vollstaendig verfuegbar?

    Das ist die Frage, die das Verspaetungsmerkmal beantworten muss (ADR-050 D2)
    — **nicht** „gibt es gerade eine redigierte Zeile". Der Unterschied wurde im
    Cross-Review sichtbar: Stufe 2 (D8/M-7) loescht genau die redigierten
    Zeilen. Haengt das Merkmal an ihnen, meldet ein danach angelegter Hold
    ``false``, obwohl die Inhalte laengst unwiederbringlich fort sind — der
    stille Hold, den D2 ausdruecklich verbietet.

    Vier Faelle, in dieser Reihenfolge:

    1. **Eine redigierte Zeile existiert** — Stufe 1 hat gegriffen, sichtbar.
    2. **Gar keine Fassung mehr, Ereignis geloescht** — Stufe 2 hat geraeumt.
       Die Einschraenkung auf geloeschte Ereignisse ist noetig, weil ein
       Ereignis auch ohne jede Historie entstehen kann (Seed-Daten schreiben
       keine ``EventHistory``); ein lebendes Ereignis ohne Fassungen hat nichts
       verloren.
    3. **Fassungen ohne CREATE-Zeile** — jedes ueber ``create_event`` angelegte
       Ereignis beginnt mit genau einer CREATE-Fassung. Fehlt sie, waehrend
       andere Fassungen stehen, hat Stufe 2 sie entfernt. Dieser Fall trifft
       das **lebende** Ereignis, dessen aeltere Fassungen nach D3 redigiert und
       spaeter geloescht wurden, waehrend der Schutzrand (D4) unredigiert
       stehen blieb — er faellt sonst durch alle anderen Bedingungen.
    4. Sonst: nichts fehlt, der Hold ist puenktlich.
    """
    rows = list(
        EventHistory.objects.filter(event_id=event.pk).only("action", "data_before", "data_after", "redacted_at")
    )
    if any(_row_content_is_gone(row) for row in rows):
        return True
    if not rows:
        return bool(event.is_deleted)
    return not any(row.action == EventHistory.Action.CREATE for row in rows)


def _client_history_is_incomplete(facility, client_id) -> bool:
    """Dasselbe fuer alle Ereignisse einer Person (ADR-050 D2, Cross-Review Finding 5).

    Ein Personen-Hold sichert die Historie **aller** ihrer Ereignisse; das
    Verspaetungsmerkmal muss deshalb auch dann stehen, wenn nur eines davon
    schon getilgt ist. ``any`` bricht beim ersten Treffer ab, und die
    Hold-Anlage ist eine seltene Verwaltungsaktion — die Schleife ueber die
    Ereignisse der Person ist hier die lesbarere Loesung als eine
    zusammengesetzte Mengenabfrage, die dieselbe Drei-Fall-Logik ein zweites
    Mal ausdruecken muesste.
    """
    events = Event.objects.filter(facility=facility, client_id=client_id).only("pk", "is_deleted")
    return any(_history_is_incomplete(event) for event in events.iterator())


def _assert_not_merge_tombstone(client):
    """Weist eine Aufbewahrungssperre auf einen Merge-Tombstone ab (Refs #2144).

    Auf der bereits gesperrten Personenzeile wurde
    ``merged_into_id`` nie gelesen. Ein Hold auf die **Quelle** einer
    vollzogenen Zusammenfuehrung war damit still zulaessig — und deckte nichts:
    die Ereignisse der Quelle tragen seit dem Merge ``client_id`` des Ziels
    (``merge.py``, ``update(client=target)``), waehrend alle Deckungsmengen
    (``collect_doomed_events``, :func:`exclude_clients_with_active_holds`) nur
    auf den Tombstone schauen. Das Verspaetungsmerkmal meldete zusaetzlich
    ``history_already_redacted=False``, weil die Quelle gar keine Ereigniszeile
    mehr hat (``any(()) == False``) — ein irrefuehrendes „puenktlich" auf einem
    Hold ohne Deckung.

    **Abweisen statt umlenken:** Die Gegenrichtung ist seit ADR-045 genauso
    hart (``_validate_merge`` verweigert den Merge unter Hold und die
    Zusammenfuehrung einer bereits gemergten Quelle). Ein Hold friert eine Akte
    als Beweismittel ein; wer ihn anordnet, soll die Kette selbst nachvollziehen
    und ihn bewusst auf die Zielperson setzen, statt ihn stillschweigend
    verschoben zu bekommen. Fail-loud wie ADR-050 D2 fordert.

    Bewusst NICHT abgewiesen wird ein Hold auf eine Person im **Papierkorb**
    (``is_deleted=True``) — genau das ist die Zusage „ein Hold haelt beide
    Stufen auf" (Papierkorb-Frist UND Tilgung, Refs #2123) — und auch keiner auf
    eine bereits **redigierte** Person (``anonymized_at``): der traegt das
    bestehende Verspaetungsmerkmal ``history_already_redacted=True`` und ist
    damit dokumentiert, nicht still.
    """
    if client.merged_into_id is None:
        return
    # ``facility_id`` mitgefiltert (Zweitgutachten zu #2144, Befund 5): ``merged_into`` wird zwar nur
    # innerhalb derselben Einrichtung gesetzt, aber jede Lesung in diesem Modul
    # traegt ihren Einrichtungs-Scope — Konvention statt Verlass auf eine
    # Invariante an anderer Stelle.
    ziel_pseudonym = (
        Client.objects.filter(pk=client.merged_into_id, facility_id=client.facility_id)
        .values_list("pseudonym", flat=True)
        .first()
    )
    raise ValidationError(
        _("Diese Person wurde mit %(pseudonym)s zusammengeführt – die Aufbewahrungssperre gehört auf die Zielperson.")
        % {"pseudonym": ziel_pseudonym or "?"}
    )


def _lock_client_and_check_history(facility, target_id):
    """Sperrt die Personenzeile — der Koordinationspunkt des Personen-Holds.

    Gegenstueck zu :func:`_lock_event_and_check_redaction`. Bis zum
    Cross-Review war der Personen-Hold nur best-effort: der Sweep pruefte ihn
    zwar, aber ohne gemeinsames Sperrobjekt konnte eine Hold-Transaktion nach
    der Pruefung committen und vom Sweep ueberholt werden. Die Zusage in
    Oberflaeche und Handbuch — „ein Hold auf Ereignis **oder Person** haelt
    beide Stufen auf" — traegt erst mit dieser Sperre.

    ``core_client`` ist zugleich die erste Stufe der kanonischen Ordnung
    ``Client -> Event -> EventHistory -> AuditLog``, die auch das Art.-18-Gate
    und der manuelle Loeschpfad nehmen.
    """
    client = Client.objects.filter(facility=facility, pk=target_id).select_for_update().first()
    if client is None:
        return False
    # Refs #2144: Der Zustand der Zeile wird jetzt auch GELESEN, nicht nur
    # gesperrt — auf der gesperrten Zeile, damit „ist ein Tombstone" eine
    # stabile Aussage ist und nicht der Stand von vorhin.
    _assert_not_merge_tombstone(client)
    return _client_history_is_incomplete(facility, target_id)


def _lock_case_and_check_history(facility, target_id):
    """Sperrt Person, Fall und Ereigniszeilen — der Anker des Fall-Holds (Refs #2122).

    Bis hierher nahm ``create_hold_for_target`` fuer ``target_type="Case"``
    **gar keine** Sperre (``else: already_redacted = False``). Ein Fall-Hold
    zaehlt aber in :func:`client_has_active_hold` mit und blockiert damit alle
    drei Anonymisierungs-Einstiege — ohne gemeinsames Sperrobjekt konnte er
    neben einer laufenden Anonymisierung her committen und kam zu spaet, genau
    die Luecke, die #2108 fuer Personen- und #2107 fuer Ereignis-Holds
    geschlossen hat (Befund im Docstring von ``_lock_client_event_rows``).

    **Kanonische Ordnung** ``core_client`` -> ``core_case`` -> ``core_event``:
    Die Personenzeile zuerst, weil sie die erste Stufe der repo-weiten Ordnung
    ist und weil genau sie der Sofortpfad, der Nacht-Batch, die K-Anon-Bridge
    und der Ereignis-Sweep als Erstes nehmen — sie ist der gemeinsame
    Koordinationspunkt. Der Fall danach (er haengt an der Person), die
    Ereigniszeilen zuletzt, in ``pk``-Ordnung wie in
    ``_lock_client_event_rows``. Die Gegenordnung waere der ABBA-Zyklus, den
    ADR-050 D5.5 ausschliesst.

    ``target_id`` ist ein freies Feld ohne Fremdschluessel: ein Fall, den diese
    Einrichtung nicht kennt, ist kein Fehler — es gibt dann nur nichts zu
    koordinieren (Muster :func:`_lock_event_and_check_redaction`).

    Rueckgabe: ob die Historie der Person schon unvollstaendig ist — dieselbe
    Aussage wie beim Personen-Hold, denn ein Fall-Hold sichert ueber
    ``_redact_cases_and_episodes``/``_delete_owned_attachments_for_client``
    genau das, was die Personen-Anonymisierung tilgt.
    """
    case = Case.objects.filter(facility=facility, pk=target_id).values("client_id").first()
    if case is None:
        return False
    client_id = case["client_id"]
    person = (
        Client.objects.filter(facility=facility, pk=client_id)
        .select_for_update()
        .only("pk", "facility", "merged_into")
        .first()
    )
    # Refs #2144: Faelle haben keinen eigenen Tombstone — sie wandern beim
    # Merge per ``update(client=target)`` mit. Ihre PERSON kann aber einer
    # sein; ein Fall, der noch auf den Tombstone zeigt, ist derselbe stille
    # Deckungsverlust wie beim Personen-Hold. Der Papierkorb-Zustand des Falls
    # (``is_deleted``/``anonymized_at``) bleibt bewusst zulaessig: der Fall-Hold
    # im Papierkorb ist genau der Halt, auf dem Refs #2123 aufbaut.
    if person is not None:
        _assert_not_merge_tombstone(person)
    # Refs #2374: Inversions-Schutz wie im Ereignis-Zweig — die Bindung wird
    # auf der gesperrten Fallzeile revalidiert. Haengt ein paralleler Vorgang
    # den Fall waehrend der Sperrwartezeit an eine ANDERE Person, waeren deren
    # Zeile und Ereignisse nie gesperrt worden; bewusst Abbruch statt
    # Nachsperren, die anordnende Person laedt neu.
    locked_case = Case.objects.filter(facility=facility, pk=target_id).select_for_update().only("pk", "client").first()
    if locked_case is not None and locked_case.client_id != client_id:
        raise ValidationError(CASE_BINDING_CHANGED_MESSAGE)
    # Die Ereigniszeilen der Person mit unter dieselbe Sperre: ein
    # Ereignis-Hold koordiniert ueber ``core_event``, und der Sofortpfad haelt
    # beide Stufen (``_lock_client_event_rows``).
    list(Event.objects.filter(facility=facility, client_id=client_id).order_by("pk").select_for_update().only("pk"))
    return _client_history_is_incomplete(facility, client_id)


def _lock_event_and_check_redaction(facility, target_id):
    """Sperrt die Ereigniszeile und meldet, ob ihre Historie schon leer ist (ADR-050 D2).

    Der **explizite Koordinationspunkt** zwischen Hold-Anlage und
    EventHistory-Sweep. Beide sperren dieselbe Zeile in ``core_event``, bevor
    sie handeln — ohne sie koordinierte die Datenbank hier gar nichts:
    ``LegalHold.target_id`` ist ein freies UUID-Feld ohne Fremdschluessel, und
    eine Hold-Pruefung im Sweep allein schloesse das Rennen nicht, weil unter
    ``READ COMMITTED`` ein Hold zwischen dessen ``SELECT`` und ``COMMIT``
    entstehen kann.

    **Die Personenzeile kommt zuerst** (Refs #2144/#2123). Die Ereigniszeile
    allein reicht nicht, weil ein Ereignis-Hold
    nicht nur ueber sein Ereignis wirkt: ``client_has_active_hold`` zaehlt ihn
    fuer die ganze **Person** mit, ``exclude_cases_with_active_holds`` fuer
    deren **Faelle**, und ``owner_has_active_hold`` prueft ihn deshalb auch beim
    Purge eines Personen- oder Fall-Anhangs. Jene Pfade sperren ``core_client``
    (und ggf. ``core_case``), nie die einzelne Ereigniszeile — ohne diesen
    Anker gab es fuer genau diese transitive Menge kein gemeinsames
    Sperrobjekt, und ein Ereignis-Hold konnte zwischen Hold-Lesung und Commit
    des Purge/der Tilgung dazwischenrutschen.

    Mit dieser Stufe hat **jede** Hold-Anlage (Ereignis, Person, Fall,
    Aktivitaet) ``core_client`` als erstes Glied und serialisiert damit ueber
    dieselbe Zeile wie Sofortpfad, Nacht-Batch, K-Anon-Bridge, Ereignis-Sweep,
    Approve und Anhang-Purge. Die Ordnung ``core_client`` -> ``core_event``
    bleibt die kanonische (ADR-050 D5.5) — dieselbe Richtung, die
    ``_lock_target_rows_for_approval`` (``proposals.py``),
    ``_lock_event_and_recheck_hold`` (``enforcement.py``) und
    ``purge_attachment_chain`` nehmen; ein ABBA-Zyklus entsteht nicht.

    **Inversions-Schutz:** die Bindung wird auf der gesperrten Ereigniszeile
    revalidiert. Haengt ein paralleler Merge das Ereignis waehrend der
    Sperrwartezeit an eine ANDERE Person, haetten wir deren Zeile nie gesperrt.
    Bewusst Abbruch statt Nachsperren (Muster
    ``_lock_target_rows_for_approval``, ``_lock_case_chain``); die anordnende
    Person laedt neu und legt den Hold auf dem frischen Stand an.

    Die Redaktions-Lesung liegt bewusst **nach** der Sperre: erst danach ist
    „bereits redigiert" eine stabile Aussage und nicht der Stand von vorhin.
    """
    # Bindung ungesperrt vorlesen: die Personenzeile steht in der kanonischen
    # Ordnung vor der Ereigniszeile, ihre pk steht aber nur am Ereignis.
    row = Event.objects.filter(facility=facility, pk=target_id).values("client_id").first()
    if row is None:
        # Kein Ereignis dieser Einrichtung — es gibt nichts zu koordinieren.
        # Der Hold bleibt trotzdem zulaessig: ``target_id`` ist ein freies Feld.
        return False
    client_id = row["client_id"]
    if client_id is not None:
        # ``client_id`` ist ``None`` bei anonymen Ereignissen — dort gibt es
        # keine Personenzeile und nichts zu koordinieren.
        Client.objects.filter(facility=facility, pk=client_id).select_for_update().only("pk").first()
    event = Event.objects.filter(facility=facility, pk=target_id).select_for_update().first()
    if event is None:
        return False
    if event.client_id != client_id:
        from core.retention.proposals import TARGET_BINDING_CHANGED_MESSAGE

        raise ValidationError(TARGET_BINDING_CHANGED_MESSAGE)
    return _history_is_incomplete(event)


def resolve_activity_client_id(facility, target_type_id, target_id):
    """Personenbezug des Ziels einer Aktivitaet — oder ``None`` (Refs #2124).

    ``Activity`` haengt nur generisch am Ziel (``target_type``/``target_id``,
    kein Fremdschluessel) und hat weder ``client_id`` noch ``case_id``. Fuer die
    kanonische Sperr-Reihenfolge braucht aber sowohl die Hold-Anlage als auch
    der Sweep dieselbe Antwort auf „welche Personenzeile gehoert dazu?" — sonst
    naehmen beide unterschiedliche Anker, und der gemeinsame Koordinationspunkt
    waere wieder weg. Deshalb hier, einmal, fuer beide Aufrufer.

    Client-Ziel: ``target_id`` **ist** die Personen-PK. Bei Ereignis, Fall
    und Aufgabe wird deren ``client_id`` gelesen. Ohne Person bleibt es bei
    der Sperre auf der Aktivitätszeile.
    """
    model = ContentType.objects.get_for_id(target_type_id).model_class()
    if model is None:
        return None
    if model is Client:
        return target_id
    if model in (Event, Case, WorkItem):
        return model.objects.filter(facility=facility, pk=target_id).values_list("client_id", flat=True).first()
    return None


def _lock_activity_and_check(facility, target_id):
    """Sperrt Personenzeile des Ziels und Aktivitaetszeile (Refs #2124).

    Bis hierher fiel ``target_type="Activity"`` in den ``else``-Zweig:
    ``already_redacted = False``, **keine** Sperre, kein Sperrobjekt. Der
    Aktivitaeten-Sweep loeschte gleichzeitig per Bulk-``DELETE`` ohne
    Zeilensperre — es gab also gar nichts, woran die beiden koordinieren
    konnten. Dieselbe Wurzel wie #2107 (Ereignis-Sweep) und #2122 (Fall-Hold),
    nur an der letzten offenen Stelle.

    **Kanonische Ordnung**: ``core_activity`` ist das **letzte** Glied
    (``core_client`` -> ``core_case`` -> ``core_event`` ->
    ``core_retentionproposal`` -> ``core_eventhistory`` -> ``core_auditlog`` ->
    ``core_activity``, ADR-050 D5.5 Nachtrag zu #2124). Aktivitaeten sind
    Protokollzeilen; kein Pfad sperrt nach einer Aktivitaetszeile noch eine
    andere Tabelle. Die Personenzeile des Ziels kommt deshalb zuerst — sie ist
    dieselbe erste Stufe, die alle uebrigen Hold-Zweige nehmen.

    ``already_redacted`` bleibt ``False``: Aktivitaeten haben keine
    Ereignis-Historie, es gibt kein Verspaetungsmerkmal zu melden. Und eine
    unbekannte ``target_id`` bleibt zulaessig — ``LegalHold.target_id`` ist ein
    freies Feld ohne Fremdschluessel, genau wie in den drei uebrigen Zweigen
    (Muster :func:`_lock_event_and_check_redaction`).
    """
    row = Activity.objects.filter(facility=facility, pk=target_id).values("target_type_id", "target_id").first()
    if row is None:
        # Keine Aktivitaet dieser Einrichtung — es gibt nichts zu koordinieren.
        return False
    client_id = resolve_activity_client_id(facility, row["target_type_id"], row["target_id"])
    if client_id is not None:
        Client.objects.filter(facility=facility, pk=client_id).select_for_update().only("pk").first()
    Activity.objects.filter(facility=facility, pk=target_id).select_for_update().only("pk").first()
    return False


def _lock_hold_proposals(facility, target_type, target_id):
    """Lock every proposal affected by the hold under its target anchors."""
    if target_type == "Event":
        event_ids = [target_id]
    elif target_type in ("Client", "Case"):
        events = Event.objects.filter(facility=facility)
        events = events.filter(client_id=target_id) if target_type == "Client" else events.filter(case_id=target_id)
        # All events precede all proposals, including for a person hold.
        event_ids = list(events.order_by("pk").select_for_update().values_list("pk", flat=True))
    else:
        return []
    return list(
        RetentionProposal.objects.filter(facility=facility, target_type="Event", target_id__in=event_ids)
        .order_by("pk")
        .select_for_update()
    )


def _reopen_approved_hold_proposals(proposals):
    """Allow a new two-person decision after a record hold is released.

    Reopen only the latest approved proposal per target without an existing
    active proposal. Historical decisions are never made active (Refs #2590).
    The final approval is discarded here and the first one by the caller,
    with its audit row: neither covers the deadline after the hold (Refs #2714).
    """
    targets = {}
    for proposal in proposals:
        targets.setdefault(proposal.target_id, []).append(proposal)
    for rows in targets.values():
        if any(
            row.status
            in (RetentionProposal.Status.PENDING, RetentionProposal.Status.DEFERRED, RetentionProposal.Status.HELD)
            for row in rows
        ):
            continue
        latest = max(rows, key=lambda row: (row.proposed_at, row.pk))
        if latest.status != RetentionProposal.Status.APPROVED:
            continue
        latest.status = RetentionProposal.Status.PENDING
        latest.approved_by = None
        latest.approved_at = None
        latest.auto_approved_at = None
        try:
            with transaction.atomic():
                latest.save(update_fields=["status", "approved_by", "approved_at", "auto_approved_at"])
        except IntegrityError as exc:
            diagnostics = getattr(exc.__cause__, "diag", None)
            if getattr(diagnostics, "constraint_name", None) != "unique_active_retention_proposal":
                raise
            raise ValidationError(PROPOSAL_OTHER_ACTIVE_MESSAGE) from exc


def legal_hold_enabled(facility, target_type, *, settings=None):
    """Whether the facility allows new holds for ``target_type`` (Refs #3169).

    The single rule for the release of new holds: views, templates (filter
    ``legal_hold_enabled`` in ``core_tags``) and :func:`create_hold_for_target`
    ask this function. It reads the existing ``legal_hold_*_enabled`` setting of
    the target type; an unknown target type is never released, a facility
    without a settings row gets the model default. Existing holds stay in force
    regardless of the release.
    """
    field = LEGAL_HOLD_SETTINGS.get(target_type)
    if field is None:
        return False
    if settings is None:
        settings = getattr(facility, "settings", None)
    return getattr(settings, field, Settings._meta.get_field(field).default)


def legal_hold_entry_visible(user, facility, target_type, target_id):
    """Whether a record offers its "Legal Hold verwalten" entry (Refs #3169).

    Only lead and admin roles manage holds of person, case and event records.
    The entry follows the release of :func:`legal_hold_enabled`; without it, it
    stays only while the record itself carries an active hold, as the route to
    view and dismiss that hold. An inherited hold (for example the person's hold
    on an event page) does not keep the entry of the other record.
    """
    if not user.is_lead_or_admin:
        return False
    return legal_hold_enabled(facility, target_type) or has_active_hold(facility, target_type, target_id)


def create_hold_for_target(
    facility, *, target_type, target_id, user, reason, expires_at=None, before_write=None, review_on=None
):
    """Create a hold and discard affected first approvals through every entry point.

    Target anchors, all affected event rows, proposals and optional status
    changes precede every audit write. The callback receives the already
    locked proposals; a failure rolls back the hold and all approval clears.
    """
    actor_facility_id = getattr(user, "facility_id", None)
    if actor_facility_id is None or actor_facility_id != facility.pk:
        raise ValidationError(LEGAL_HOLD_OTHER_FACILITY_MESSAGE)
    with transaction.atomic():
        settings = lock_current_settings(facility)
        if settings is None:
            ensure_settings_for_facility(facility)
            settings = lock_current_settings(facility)
        if not legal_hold_enabled(facility, target_type, settings=settings):
            raise ValidationError(_("Neue Legal Holds für diesen Zieltyp sind deaktiviert."))
        article_schema = None
        if target_type == ARTICLE_HOLD:
            if not user.is_active or not user.is_facility_admin:
                raise ValidationError(_("Nur die Anwendungsbetreuung kann Artikel sichern."))
            if (
                expires_at
                or review_on is None
                or review_on < timezone.localdate()
                or not 0 < len(reason.strip()) <= 4000
            ):
                raise ValidationError(_("Geben Sie eine Begründung und einen gültigen Wiedervorlagetermin an."))
            article = KnowledgeArticle.objects.for_facility(facility).select_for_update().filter(pk=target_id).first()
            if article is None:
                raise ValidationError(_("Der Artikel ist nicht mehr verfügbar."))
            article_schema = capture_article_schema(article)
        # Alle Hold-Ziele mit Historien-Bezug bekommen denselben
        # Koordinationspunkt und dasselbe Verspaetungsmerkmal (Cross-Review
        # Finding 5). Refs #2122: ``Case`` gehoert dazu — der Fall-Hold
        # blockiert ueber ``exclude_clients_with_active_holds`` dieselbe
        # Personen-Anonymisierung wie ein Personen-Hold und braucht deshalb
        # denselben Anker. Refs #2124: ``Activity`` hat seither ebenfalls einen
        # Anker (Personenzeile des Ziels -> Aktivitaetszeile), traegt aber
        # weiterhin KEIN Verspaetungsmerkmal — Aktivitaeten haben keine
        # Ereignis-Historie, ueber deren Vollstaendigkeit etwas zu sagen waere.
        if target_type == "Event":
            already_redacted = _lock_event_and_check_redaction(facility, target_id)
        elif target_type == "Client":
            already_redacted = _lock_client_and_check_history(facility, target_id)
        elif target_type == "Case":
            already_redacted = _lock_case_and_check_history(facility, target_id)
        elif target_type == "Activity":
            # Refs #2124: auch die Aktivitaet bekommt ihren Anker — bis dahin
            # der einzige Zweig ohne Sperre.
            already_redacted = _lock_activity_and_check(facility, target_id)
        else:
            already_redacted = False
        target_proposals = _lock_hold_proposals(facility, target_type, target_id)
        if before_write is not None:
            before_write(target_proposals)
        else:
            _reopen_approved_hold_proposals(target_proposals)
        hold = LegalHold.objects.create(
            facility=facility,
            target_type=target_type,
            target_id=target_id,
            reason=reason,
            expires_at=expires_at,
            created_by=user,
            review_on=review_on,
            article_schema=article_schema,
        )
        from core.retention.proposals import _clear_first_approval

        for proposal in target_proposals:
            _clear_first_approval(proposal, user, reason="legal_hold")
        detail = {
            "reason": reason,
            "expires_at": str(expires_at) if expires_at else None,
            "hold_id": str(hold.pk),
        }
        if target_type in ("Event", "Client", "Case"):
            # Immer gesetzt, nicht nur im Verspaetungsfall: die Abwesenheit
            # eines Schluessels waere mehrdeutig — „nicht redigiert" oder „nicht
            # geprueft"? Fuer die Spoliationsfrage ist das der Unterschied.
            detail["history_already_redacted"] = already_redacted
        audit_retention_decision(
            facility,
            target_type=target_type,
            target_id=target_id,
            action=AuditLog.Action.LEGAL_HOLD,
            category="legal_hold_created",
            user=user,
            **detail,
        )
    hold.history_already_redacted = already_redacted
    return hold


def create_legal_hold(proposal, user, reason, expires_at=None):
    """Places a legal hold on the target of a proposal and sets the proposal to ``HELD``.

    Refs #2374: The facility boundary of the acting person is checked before
    any lock (fail-closed without a facility, the same helper as for
    approving). Target anchor, proposal status, hold row and audit row share
    ONE transaction: if a write fails, no hold remains without a held proposal.

    Lock order: target anchor (person -> event) -> every proposal of the
    target -> audit chain, the order of approving, deferring and rejecting.
    Everything that concerns the proposals happens under the target anchor but
    BEFORE the hold row and the audit row (``before_write`` of
    :func:`create_hold_for_target`): every proposal of the target is locked in
    primary-key order, re-read and checked, and the status write — including
    the uniqueness check of ``unique_active_retention_proposal`` — is done.
    That check can wait for a transaction that is deciding a newer proposal of
    the same target. Behind the audit row the hold would wait while holding
    the audit chain, and that decision waits for the audit chain before it
    commits: a deadlock.

    A hold may stop a deletion that is still possible (``pending``,
    ``deferred`` and also ``approved`` before the next deletion run). It is
    refused on a proposal that is already held or rejected — there is nothing
    to stop — and on an approved proposal while a newer proposal of the same
    target is still active: only one proposal per target may be active, so the
    hold belongs on that one (an existing hold is named as such). Every refusal
    happens at the locked rows, before any row is written. The status changes
    on the locked row; the caller's instance is updated afterwards.

    The lock cannot see a proposal that a proposal run inserts for the same
    target and has not committed yet. The status write then waits for it and
    fails on ``unique_active_retention_proposal``; exactly that conflict is
    answered like a visible competing proposal (``ValidationError`` with
    ``PROPOSAL_OTHER_ACTIVE_MESSAGE``), and the whole creation rolls back. Any
    other integrity error propagates unchanged.
    """
    from core.retention.proposals import (
        PROPOSAL_ALREADY_DECIDED_MESSAGE,
        _assert_actor_facility,
    )

    _assert_actor_facility(proposal, user)
    holdable_statuses = (
        RetentionProposal.Status.PENDING,
        RetentionProposal.Status.APPROVED,
        RetentionProposal.Status.DEFERRED,
    )
    #: The statuses of ``unique_active_retention_proposal``.
    active_statuses = (
        RetentionProposal.Status.PENDING,
        RetentionProposal.Status.HELD,
        RetentionProposal.Status.DEFERRED,
    )
    active_proposal_constraint = "unique_active_retention_proposal"
    locked = None

    def _lock_target_proposals_and_mark_held(target_proposals):
        nonlocal locked
        locked = next((row for row in target_proposals if row.pk == proposal.pk), None)
        if locked is None:
            # The row is gone (or no longer matches the instance) since the
            # facility check above -- the answer of the other proposal
            # decisions for a proposal that is no longer open.
            raise ValidationError(PROPOSAL_ALREADY_DECIDED_MESSAGE)
        if locked.status == RetentionProposal.Status.HELD:
            raise ValidationError(PROPOSAL_ALREADY_HELD_MESSAGE)
        if locked.status not in holdable_statuses:
            raise ValidationError(PROPOSAL_ALREADY_DECIDED_MESSAGE)
        competing = [row for row in target_proposals if row.pk != locked.pk and row.status in active_statuses]
        if any(row.status == RetentionProposal.Status.HELD for row in competing):
            raise ValidationError(PROPOSAL_ALREADY_HELD_MESSAGE)
        if competing:
            raise ValidationError(PROPOSAL_OTHER_ACTIVE_MESSAGE)
        # A hold voids a final approval as well (Refs #2714); the first one is
        # cleared with its audit row by ``create_hold_for_target``.
        locked.status = RetentionProposal.Status.HELD
        locked.approved_by = None
        locked.approved_at = None
        locked.auto_approved_at = None
        try:
            with transaction.atomic():
                locked.save(update_fields=["status", "approved_by", "approved_at", "auto_approved_at"])
        except IntegrityError as exc:
            # A proposal run inserted a new active proposal of the target after
            # the lock above; the database waited for it and refuses a second
            # active proposal. That is the competition refused above, only not
            # visible yet — same answer, and the caller's transaction rolls
            # back without a hold or an audit row. The cause is the database's
            # own verdict on this write, not a second read.
            diagnostics = getattr(exc.__cause__, "diag", None)
            if getattr(diagnostics, "constraint_name", None) != active_proposal_constraint:
                raise
            raise ValidationError(PROPOSAL_OTHER_ACTIVE_MESSAGE) from exc

    with transaction.atomic():
        hold = create_hold_for_target(
            proposal.facility,
            target_type=proposal.target_type,
            target_id=proposal.target_id,
            user=user,
            reason=reason,
            expires_at=expires_at,
            before_write=_lock_target_proposals_and_mark_held,
        )
    proposal.status = locked.status
    proposal.first_approved_by = locked.first_approved_by
    proposal.first_approved_at = locked.first_approved_at
    proposal.approved_by = locked.approved_by
    proposal.approved_at = locked.approved_at
    proposal.auto_approved_at = locked.auto_approved_at
    return hold


@transaction.atomic
def dismiss_legal_hold(hold, user, *, reason=""):
    """Dismiss a hold once and reactivate its held proposal, with an audit proof.

    Facility actors must belong to the hold's facility. An active installation
    administrator may dismiss the explicitly selected hold across facilities.
    Re-read the hold under its row lock; repeated dismissal preserves the first
    actor and timestamp and creates no second decision audit row.
    """
    actor_facility_id = hold.facility_id if user.is_super_admin else getattr(user, "facility_id", None)
    if not user.is_active or actor_facility_id is None or actor_facility_id != hold.facility_id:
        raise ValidationError(LEGAL_HOLD_OTHER_FACILITY_MESSAGE)
    is_article_hold = hold.target_type == ARTICLE_HOLD
    if is_article_hold:
        if not (user.is_facility_admin or user.is_super_admin):
            raise ValidationError(_("Nur die Anwendungsbetreuung kann den Artikel-Hold aufheben."))
        reason = reason.strip()
        if not reason or len(reason) > 4000:
            raise ValidationError(_("Bitte eine Begründung mit höchstens 4000 Zeichen angeben."))
        KnowledgeArticle.objects.for_facility(actor_facility_id).select_for_update().get(pk=hold.target_id)
    locked = LegalHold.objects.select_for_update().filter(pk=hold.pk, facility_id=actor_facility_id).first()
    if locked is None:
        # Die Zeile liegt in der Datenbank nicht (mehr) in der Einrichtung der
        # handelnden Person — entschieden wird an der Zeile, nicht am Speicher.
        raise ValidationError(LEGAL_HOLD_OTHER_FACILITY_MESSAGE)
    if locked.dismissed_at is not None:
        raise ValidationError(LEGAL_HOLD_ALREADY_DISMISSED_MESSAGE)
    locked.dismissed_at = timezone.now()
    locked.dismissed_by = user
    locked.save(update_fields=["dismissed_at", "dismissed_by"])
    # Die Instanz des Aufrufers mitziehen: die View arbeitet danach mit ihr weiter.
    hold.dismissed_at = locked.dismissed_at
    hold.dismissed_by = locked.dismissed_by

    # Revert associated proposal to pending. A held proposal carries no valid
    # approval; clearing here also covers rows held with stale approval fields.
    RetentionProposal.objects.filter(
        facility_id=locked.facility_id,
        target_type=locked.target_type,
        target_id=locked.target_id,
        status=RetentionProposal.Status.HELD,
    ).update(status=RetentionProposal.Status.PENDING, approved_by=None, approved_at=None, auto_approved_at=None)

    audit_retention_decision(
        hold.facility,
        target_type=locked.target_type,
        target_id=locked.target_id,
        action=AuditLog.Action.LEGAL_HOLD,
        category="legal_hold_dismissed",
        user=user,
        hold_id=str(locked.pk),
        reason=reason if is_article_hold else locked.reason,
    )


def has_active_hold(facility, target_type, target_id):
    """Check if a target has an active (not dismissed, not expired) legal hold.

    Uses ``timezone.localdate()`` (Europe/Berlin) rather than the naive,
    server-local ``date.today()`` so the active/expired boundary stays in
    lockstep with ``LegalHold.is_active`` and the dashboard SQL filter near
    midnight (UTC vs. Berlin); see #1191 (Refs #1192).
    """
    return _active_hold_ids(LegalHold.objects.filter(facility=facility, target_id=target_id), target_type).exists()


def event_has_active_hold(event: Event, *, client_id, case_id) -> bool:
    return any(
        has_active_hold(event.facility_id, target_type, target_id)
        for target_type, target_id in (("Event", event.pk), ("Client", client_id), ("Case", case_id))
        if target_id is not None
    )


class ActiveLegalHoldError(ValidationError):
    def __init__(self):
        super().__init__(_("Für diesen Datensatz besteht eine aktive Aufbewahrungssperre."), code="active_legal_hold")


def assert_record_unheld(record):
    """Reject mutations after the caller locks the current record and its parent rows."""
    if isinstance(record, Client):
        held = client_has_active_hold(record)
    elif isinstance(record, Case):
        held = case_has_active_hold(record)
    elif isinstance(record, Event):
        held = event_has_active_hold(record, client_id=record.client_id, case_id=record.case_id)
    else:
        raise ValueError(f"Unsupported Legal Hold record: {type(record).__name__}")
    if held:
        raise ActiveLegalHoldError()


def _active_hold_ids(queryset, target_type):
    """Das Aktiv-Praedikat — die EINE Stelle, an der es steht.

    „Nicht aufgehoben, nicht abgelaufen", mit ``timezone.localdate()``
    (Europe/Berlin) statt des naiven UTC-Datums, im Gleichschritt mit
    ``LegalHold.is_active`` und dem Dashboard-Filter (Refs #1192). Beide
    oeffentlichen Einstiege unten setzen darauf auf, statt das Praedikat zu
    wiederholen — eine zweite Kopie liefe auseinander, wie #1756 es fuer die
    Anonymisierungs-Einstiege gezeigt hat.
    """
    return active_legal_holds(queryset.filter(target_type=target_type)).values_list("target_id", flat=True)


def active_legal_holds(queryset):
    return queryset.filter(dismissed_at__isnull=True).exclude(expires_at__lt=timezone.localdate())


def assert_linked_clients_unheld(facility_id, client_ids):
    """Check direct holds on people already locked for a linked mutation."""
    client_ids = {client_id for client_id in client_ids if client_id is not None}
    if (
        client_ids
        and _active_hold_ids(
            LegalHold.objects.filter(facility_id=facility_id, target_id__in=client_ids), "Client"
        ).exists()
    ):
        raise ActiveLegalHoldError()


def redact_unheld_activity_context(activities, facility_id):
    """Keep directly held activities intact during an otherwise permitted redaction."""
    activity_ids = list(activities.select_for_update().order_by("pk").values_list("pk", flat=True))
    if activity_ids:
        held_ids = _active_hold_ids(LegalHold.objects.filter(facility_id=facility_id), "Activity")
        activities.filter(pk__in=activity_ids).exclude(pk__in=held_ids).update(
            context={"schema": 1, "action": Activity.Action.REDACTED.value}
        )


def get_active_hold_target_ids(facility, target_type="Event"):
    """Return set of target_ids with active legal holds for a facility."""
    return set(_active_hold_ids(LegalHold.objects.filter(facility=facility), target_type))


def get_active_hold_target_ids_for_facilities(facility_ids, target_type="Event"):
    """Wie oben, aber ueber mehrere Einrichtungen (Refs #2065).

    Gebraucht von Pfaden, die nicht je Einrichtung laufen: der
    EventHistory-Sweep partitioniert seine Chargen facility-agnostisch, und die
    Bestandsmigration laeuft installationsweit. Dasselbe Aktiv-Praedikat.
    """
    if not facility_ids:
        return set()
    return set(_active_hold_ids(LegalHold.objects.filter(facility_id__in=facility_ids), target_type))


def exclude_clients_with_active_holds(queryset, facility):
    """Nimmt Klienten mit aktivem Legal Hold aus *queryset* (Refs #1066, #1756, #1818).

    Ausgeschlossen wird, wer selbst unter einem Hold steht
    (``target_type="Client"``), mindestens ein Event unter Hold hat
    (``target_type="Event"``) **oder** mindestens einen **Fall** unter Hold hat
    (``target_type="Case"``) — sonst risse die Loeschung des Eltern-Klienten
    das gehaltene Kind mit (Spoliation). Nicht aufgehobene, nicht
    abgelaufene Holds zaehlen; die Aktiv-Grenze zieht
    :func:`get_active_hold_target_ids` (``timezone.localdate``).

    Der **Fall**-Zweig kam mit ADR-044 (Refs #1818, P4) dazu und ist die
    Gegenrichtung zu :func:`exclude_cases_with_active_holds`: seit dort ein
    Personen-Hold den Fall sperrt, muss hier ein Fall-Hold die Person sperren.
    Die Personen-Anonymisierung redigiert ueber
    ``_redact_cases_and_episodes``/``_redact_case_goals`` genau die
    Fall-Inhalte, die der Hold sichern soll, und loescht ueber
    ``_delete_owned_attachments_for_client`` die fall-eigenen Anhaenge
    physisch (nicht rollback-bar). Ohne diesen Zweig waere der Personen-Weg
    die Hintertuer um den Fall-Hold — an allen drei Einstiegen
    (Papierkorb-Frist, Admin-Sofort-Tilgung, K-Anon-Bridge), weil alle drei
    ueber diesen Helfer laufen.

    Die Anonymisierung wird damit nur **aufgeschoben**: ein spaeterer
    Retention-Lauf holt sie nach, sobald der Hold aufgehoben oder abgelaufen
    ist. Die Zeile bleibt bis dahin unveraendert — sie zaehlt insbesondere
    weiter zu ihrer k-Anonymitaets-Aequivalenzklasse, weil sie mit echten
    Quasi-Identifikatoren real existiert (siehe ``count_clients_in_bucket``).

    Gemeinsamer Helfer statt Kopie: der Trash-Expiry-Pfad
    (:func:`core.services.client.anonymize_eligible_soft_deleted_clients`) und
    die K-Anon-Bridge (:func:`core.retention.anonymization.anonymize_clients`)
    muessen exakt dieselbe Menge ausnehmen — #1756 war genau die Drift
    zwischen beiden.
    """
    return (
        queryset.exclude(pk__in=get_active_hold_target_ids(facility, "Client"))
        .exclude(events__pk__in=get_active_hold_target_ids(facility, "Event"))
        .exclude(cases__pk__in=get_active_hold_target_ids(facility, "Case"))
    )


def exclude_cases_with_active_holds(queryset, facility):
    """Nimmt Faelle mit aktivem Legal Hold aus *queryset* (Refs #1818, P4).

    Gegenstueck zu :func:`exclude_clients_with_active_holds`, mit **drei**
    Ausschluss-Zweigen statt zwei:

    * der Fall selbst steht unter Hold (``target_type="Case"`` — seit ADR-044
      zulaessig),
    * mindestens ein **Ereignis des Falls** steht unter Hold. Die Tilgung
      loest die Zuordnung (P5); welcher Fall ein gehaltenes Ereignis
      einrahmte, ist selbst Beweismittel — der Hold darf sich nicht dadurch
      aushebeln lassen, dass man den Rahmen entfernt (Spoliation, Muster
      #1066),
    * die **Person** des Falls steht unter Hold. Ohne diesen Zweig waere der
      Fall-Loeschweg die Hintertuer um genau die Sperre, die
      ``exclude_clients_with_active_holds`` zieht: die Personen-Anonymisierung
      redigiert dieselben Fall-Inhalte (``_redact_cases_and_episodes``) und ist
      bei einem Personen-Hold blockiert. ADR-039 §6 sagt dasselbe von der
      Datei-Seite her („der Client-Legal-Hold schuetzt transitiv").

    Bewusst NICHT ueber :func:`client_has_active_hold` gebaut: der Helfer
    schliesst zusaetzlich Personen aus, von denen **irgendein** Ereignis unter
    Hold steht — auch eines, das mit diesem Fall nichts zu tun hat. Fuer die
    Personen-Anonymisierung ist das richtig (sie fasst alle Ereignisse an), fuer
    die Fall-Redaktion waere es Ueberdeckung: sie laesst Ereignisse unberuehrt.

    Wie beim Personen-Pfad wird nur **aufgeschoben** — ein spaeterer
    Retention-Lauf holt die Tilgung nach, sobald der Hold aufgehoben oder
    abgelaufen ist.
    """
    holds = LegalHold.objects.filter(facility=facility)
    return (
        queryset.exclude(pk__in=_active_hold_ids(holds, "Case"))
        .exclude(events__pk__in=_active_hold_ids(holds, "Event"))
        .exclude(client_id__in=_active_hold_ids(holds, "Client"))
    )


def active_hold_case_ids(facility, cases):
    """Return the effective holds for cases already paginated for the list."""
    return _effective_case_holds(facility, [case.pk for case in cases])


def _effective_case_holds(facility, case_ids):
    """Cases among *case_ids* under an effective hold, the rule of :func:`case_has_active_hold`."""
    page_cases = Case.objects.for_facility(facility).filter(pk__in=list(case_ids))
    without_hold = exclude_cases_with_active_holds(page_cases, facility)
    return set(page_cases.exclude(pk__in=without_hold).values_list("pk", flat=True))


def _held_targets(facility, targets):
    """Return the ``(target_type, target_id)`` pairs among *targets* under an active hold, in one query."""
    target_ids = {target_id for _target_type, target_id in targets if target_id is not None}
    if not target_ids:
        return set()
    holds = active_legal_holds(LegalHold.objects.filter(facility=facility, target_id__in=target_ids))
    return set(holds.values_list("target_type", "target_id")) & set(targets)


def _held_by_targets(facility, targets_by_row):
    held = _held_targets(facility, set().union(*targets_by_row.values()))
    return {pk for pk, targets in targets_by_row.items() if targets & held}


def _effective_client_holds(facility, client_ids):
    """People among *client_ids* under an effective hold, in one query.

    The three branches of :func:`exclude_clients_with_active_holds` (the
    person, one of its events, one of its cases), as subqueries on the one
    active predicate, so a list page pays a single read.
    """
    client_ids = {client_id for client_id in client_ids if client_id is not None}
    if not client_ids:
        return set()
    holds = LegalHold.objects.filter(facility=facility)
    people = Client.objects.for_facility(facility).filter(pk__in=client_ids)
    held = people.filter(
        Q(pk__in=_active_hold_ids(holds, "Client"))
        | Q(events__pk__in=_active_hold_ids(holds, "Event"))
        | Q(cases__pk__in=_active_hold_ids(holds, "Case"))
    )
    return set(held.values_list("pk", flat=True).distinct())


def active_hold_client_ids(facility, clients):
    """Return the effective holds for people already paginated for a list.

    The same set as :func:`client_has_active_hold` (a hold on the person, one
    of its cases or one of its events), with a fixed number of queries per page.
    """
    return _effective_client_holds(facility, [client.pk for client in clients])


def active_hold_event_ids(facility, events):
    """Return the effective holds for events of a list page.

    The same rule as :func:`event_has_active_hold`: a hold on the event, its
    case or its person.
    """
    return _effective_event_holds(facility, [event.pk for event in events])


def _effective_event_holds(facility, event_ids):
    """Events among *event_ids* under an effective hold, in one query; rows may carry only their key."""
    event_ids = list(event_ids)
    if not event_ids:
        return set()
    held = Event.objects.filter(facility=facility, pk__in=event_ids).filter(event_hold_condition(facility))
    return set(held.values_list("pk", flat=True))


def event_hold_condition(facility):
    """The effective event hold as a condition on event rows (Refs #3169).

    The rule of :func:`event_has_active_hold`: a hold on the event, its case or
    its person, each scoped to *facility*. Pages filter on it; read paths that
    already query the rows annotate it instead of adding a read.
    """
    holds = LegalHold.objects.filter(facility=facility)
    return (
        Q(pk__in=_active_hold_ids(holds, "Event"))
        | Q(case_id__in=_active_hold_ids(holds, "Case"))
        | Q(client_id__in=_active_hold_ids(holds, "Client"))
    )


def workitem_hold_condition(facility):
    """The person hold of a task as a condition on task rows (Refs #3169).

    Tasks hang at the person; their services check the person hold only
    (:func:`assert_linked_clients_unheld`).
    """
    return Q(client_id__in=_active_hold_ids(LegalHold.objects.filter(facility=facility), "Client"))


def active_hold_targets(facility, targets):
    """Return the ``(target_type, target_id)`` pairs among *targets* under an effective hold.

    For pages that know only the type and key of what they show (requests,
    recent edits). Person, case and event follow :func:`client_has_active_hold`,
    :func:`case_has_active_hold` and :func:`event_has_active_hold`, with one
    query per type instead of one per row.
    """
    rules = {"Client": _effective_client_holds, "Case": _effective_case_holds, "Event": _effective_event_holds}
    wanted = {}
    for target_type, target_id in targets:
        if target_id is not None:
            wanted.setdefault(target_type, set()).add(target_id)
    return {
        (target_type, target_id)
        for target_type, ids in wanted.items()
        for target_id in rules[target_type](facility, ids)
    }


def active_hold_workitem_ids(facility, workitems):
    """Return the tasks of a list page whose person is held.

    Tasks hang at the person; their services check the person hold only
    (:func:`assert_linked_clients_unheld`).
    """
    pks = [item.pk for item in workitems]
    if not pks:
        return set()
    held = WorkItem.objects.filter(facility=facility, pk__in=pks).filter(workitem_hold_condition(facility))
    return set(held.values_list("pk", flat=True))


def active_hold_attachment_ids(facility, attachments):
    """Return the attachments of a list page whose owner is protected.

    The same rule as :func:`owner_has_active_hold`: the person branch of the
    owner, the event and the case of an event owner, the case of a case owner.
    """
    attachments = list(attachments)

    def owner_client_id(item):
        owner = item.owner
        return owner.pk if isinstance(owner, Client) else getattr(owner, "client_id", None)

    held_clients = _effective_client_holds(facility, {owner_client_id(item) for item in attachments})
    targets = {}
    for item in attachments:
        pairs = set()
        if item.event_id:
            pairs |= {("Event", item.event_id), ("Case", item.event.case_id)}
        if item.case_id:
            pairs.add(("Case", item.case_id))
        targets[item.pk] = pairs
    held = _held_by_targets(facility, targets)
    return held | {item.pk for item in attachments if owner_client_id(item) in held_clients}


def held_prior_version_attachment_ids(facility, attachments):
    """Return the shown chain heads whose purge a prior version of another record refuses.

    The purge service also checks the owner of every version that points into
    the chain from another record (``_lock_foreign_attachment_owners`` in
    :mod:`core.services.attachments.crud`): after an undone merge such a
    version can belong to the other person. Those owners follow the owner rule
    of :func:`active_hold_attachment_ids`. One read for the references of the
    page, scoped to the facility on both sides, plus the hold reads only when
    a foreign reference exists. The result names only the shown chain, never
    the other record.
    """
    from core.models import Attachment  # noqa: PLC0415 - keep the module import graph flat

    heads = {}
    for item in attachments:
        heads.setdefault((item.owner_type, item.owner_id, item.entry_id), set()).add(item.pk)
    if not heads:
        return set()
    facility_id = getattr(facility, "pk", facility)
    references = Attachment.objects.filter(
        facility_id=facility_id,
        superseded_by__facility_id=facility_id,
        superseded_by__entry_id__in={entry_id for _type, _id, entry_id in heads},
    ).select_related("superseded_by", "client", "case", "event")
    foreign = {}
    for reference in references:
        chain = reference.superseded_by
        key = (chain.owner_type, chain.owner_id, chain.entry_id)
        if key in heads and (reference.owner_type, reference.owner_id) != key[:2]:
            foreign[reference.pk] = (reference, key)
    if not foreign:
        return set()
    held = active_hold_attachment_ids(facility_id, [reference for reference, _key in foreign.values()])
    return {pk for reference_pk in held for pk in heads[foreign[reference_pk][1]]}


def held_prior_version_chain_ids(owner, attachment_ids):
    """Keys of the shown chain heads of *owner* under :func:`held_prior_version_attachment_ids`.

    For record views that render file entries by their string key; one read
    for the shown heads of this owner and facility, none without a shown file.
    """
    attachment_ids = {str(pk) for pk in attachment_ids if pk}
    if owner is None or not attachment_ids:
        return set()
    heads = owner.attachments.filter(facility_id=owner.facility_id, pk__in=attachment_ids).only(
        "pk", "entry_id", "event_id", "client_id", "case_id"
    )
    return {str(pk) for pk in held_prior_version_attachment_ids(owner.facility_id, heads)}


def active_hold_activity_ids(facility, activities):
    """Return the activities of a list page under an effective hold.

    The rule of the retention run (``_lock_activity_and_recheck_hold`` in
    :mod:`core.retention.enforcement`): the activity's own hold, or the hold of
    its target, that is an event with its case and person, a case with its
    person, a task or a person through the person.
    """
    activities = list(activities)
    models = {
        type_id: ContentType.objects.get_for_id(type_id).model_class()
        for type_id in {activity.target_type_id for activity in activities}
    }
    wanted = {}
    for activity in activities:
        wanted.setdefault(models[activity.target_type_id], set()).add(activity.target_id)
    links = {}
    for model, fields in ((Event, ("client_id", "case_id")), (Case, ("client_id",)), (WorkItem, ("client_id",))):
        if wanted.get(model):
            for pk, *values in model.objects.filter(facility=facility, pk__in=wanted[model]).values_list("pk", *fields):
                links[model, pk] = values
    targets = {}
    for activity in activities:
        model = models[activity.target_type_id]
        pairs = {("Activity", activity.pk)}
        if model is Client:
            pairs.add(("Client", activity.target_id))
        elif model is Event:
            client_id, case_id = links.get((Event, activity.target_id), (None, None))
            pairs |= {("Event", activity.target_id), ("Client", client_id), ("Case", case_id)}
        elif model is Case:
            (client_id,) = links.get((Case, activity.target_id), (None,))
            pairs |= {("Case", activity.target_id), ("Client", client_id)}
        elif model is WorkItem:
            (client_id,) = links.get((WorkItem, activity.target_id), (None,))
            pairs.add(("Client", client_id))
        targets[activity.pk] = pairs
    return _held_by_targets(facility, targets)


def page_hold_context(facility, *, clients=(), cases=(), events=(), workitems=(), activities=()):
    """Template keys for the effective holds of everything one page shows (Refs #3169).

    Each kind follows its single-record rule through the page functions above,
    with one read per kind that has rows, whatever the number of rows. The keys
    are the ones list rows and the compact status read.
    """
    kinds = {
        "active_legal_hold_client_ids": (active_hold_client_ids, clients),
        "active_legal_hold_case_ids": (active_hold_case_ids, cases),
        "active_legal_hold_event_ids": (active_hold_event_ids, events),
        "active_legal_hold_workitem_ids": (active_hold_workitem_ids, workitems),
        "active_legal_hold_activity_ids": (active_hold_activity_ids, activities),
    }
    context = {}
    for key, (page_function, rows) in kinds.items():
        rows = list(rows)
        context[key] = page_function(facility, rows) if rows else set()
    return context


def case_has_active_hold(case):
    """Einzel-Pruefung derselben Regel wie :func:`exclude_cases_with_active_holds`.

    Fuer die manuelle Sofort-Tilgung
    (:func:`core.services.case.deletion.anonymize_case_now`), die den Ausschluss
    als Meldung statt als Mengen-Filter braucht. Bewusst **auf** dem
    Mengen-Filter aufgesetzt statt daneben nachgebaut — dieselbe Lehre wie
    #1756 beim Personen-Pfad.
    """
    return not exclude_cases_with_active_holds(
        Case.objects.filter(pk=case.pk),
        case.facility_id,
    ).exists()


def owner_has_active_hold(owner):
    """Aktiver Legal Hold, der die Anhaenge eines Owners schuetzt (Refs #1874).

    Anhaenge und ihre Versionsketten bleiben unter einem Hold unveraendert.

    ``LegalHold.target_type`` ist ein freies ``CharField`` ohne ``choices``
    (ADR-044 §4); als Werte vergeben ``create_hold_for_target`` und die
    Aufrufer heute ``Event``/``Client``/``Case``/``Activity``. Ein Anhang ist
    nie selbst Hold-Ziel. Die Sperre wird deshalb ueber den Owner
    aufgeloest:

    * **Ereignis** — eigener Event-Hold, Hold des aktuellen Falls ODER
      (ueber die Person) der Personen-Zweig unten,
    * **Person** — der Personen-Zweig,
    * **Fall** — eigener Case-Hold ODER der Personen-Zweig ueber ``case.client``.
      Bis #1818 gab es nur die zweite Haelfte, weil ``Case`` kein Hold-Ziel sein
      konnte; seit ADR-044 kann er es (P4), und ein Hold auf genau diesem Fall
      muss dann auch seine Anhaenge schuetzen — sonst waere der Purge-Weg die
      Luecke im frisch eingefuehrten Hold. Der Personen-Zweig bleibt bewusst
      **zusaetzlich** stehen (rein additive Erweiterung): er sperrt schon heute
      breiter, naemlich auch bei einem gehaltenen Ereignis derselben Person.

    Der Personen-Zweig ist bewusst :func:`client_has_active_hold` und kein
    Eigenbau: dieselbe Menge, die schon Anonymisierung und Trash-Ablauf
    zurueckhaelt (Refs #1756) — inklusive „mindestens ein Ereignis der Person
    steht unter Hold". Ein personen-eigener Anhang mit gehaltenem Ereignis
    waere sonst loeschbar, waehrend die Anonymisierung derselben Person
    blockiert ist.

    Ein personenloses Ereignis (``client`` ist ``NULL``) hat keinen
    Personen-Zweig — dort zaehlt nur der eigene Event-Hold.
    """
    model_name = owner._meta.model_name
    if model_name == "event":
        case_id = (
            Event.objects.for_facility(owner.facility_id).filter(pk=owner.pk).values_list("case_id", flat=True).first()
        )
        if event_has_active_hold(owner, client_id=None, case_id=case_id):
            return True
        client = owner.client
    elif model_name == "client":
        client = owner
    elif model_name == "case":
        if has_active_hold(owner.facility, "Case", owner.pk):
            return True
        client = owner.client
    else:
        raise ValueError(f"Kein zulaessiger Attachment-Owner: {owner._meta.label}")
    return client is not None and client_has_active_hold(client)


def assert_attachment_owner_unheld(owner):
    """Keep the same coverage for attachment changes and permanent deletion."""
    if owner_has_active_hold(owner):
        raise ActiveLegalHoldError()


def client_has_active_hold(client):
    """Einzel-Pruefung derselben Regel wie :func:`exclude_clients_with_active_holds`.

    Fuer die manuelle Sofort-Anonymisierung
    (:func:`core.services.client.anonymize_client_now`), die den Ausschluss als
    Meldung statt als Mengen-Filter braucht. Bewusst **auf** dem Mengen-Filter
    aufgesetzt statt daneben nachgebaut: die drei Anonymisierungs-Einstiege
    (Trash-Ablauf, Retention-Bridge, manuelle Aktion) duerfen nicht erneut
    auseinanderlaufen (Refs #1756).
    """
    return not exclude_clients_with_active_holds(
        Client.objects.filter(pk=client.pk),
        client.facility,
    ).exists()
