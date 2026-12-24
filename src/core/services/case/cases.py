"""Service layer for Case CRUD and event assignment."""

import json
import logging
from time import monotonic

from django.core.exceptions import ValidationError
from django.db import OperationalError, connection, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _

from core.models import Activity, AuditLog, Case, DocumentType, Event, Settings, User
from core.modules import active_modules
from core.services.audit import apply_allowlisted_update, audit_event, check_update_allowlist
from core.services.case.state_contract import (
    CASE_CLOSED_MESSAGE,
    EVENT_WRITE_GONE_MESSAGE,
    _raise_if_clients_revoked,
    lock_case_for_status_change,
    lock_case_for_write,
    lock_event_for_case_link,
)
from core.services.compliance import user_can_see_event
from core.services.dashboard import log_activity
from core.services.dynamic_data import clean_dynamic_data, keep_hidden_stored_values, resolve_entity_document_type
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.entity_details import refuse_hidden_source_values
from core.services.security import check_version_conflict
from core.services.submitted_values import refuse_lost_values

logger = logging.getLogger(__name__)

_CASE_DOCUMENT_TYPE_ERROR = _("Der Dokumentationstyp ist nicht für Fälle vorgesehen.")
CLOSED_CASE_BUDGET_LOCKED = _("Das Zeitbudget eines geschlossenen Falls kann nicht geändert werden.")
_CASE_LEAD_UNAVAILABLE = _("Bitte eine verfügbare Fachkraft auswählen.")


def _time_budget_enabled(facility_id) -> bool:
    """Fresh read of the switch: a request's cached settings may predate a change (Refs #2807)."""
    return "time_budget" in active_modules(Settings.objects.filter(facility_id=facility_id).first())


def cases_with_live_client():
    """Lebende Faelle lebender Personen (Refs #1777, seit #1818 auch am Fall).

    **Die Loeschgrenze der Fall-Domaene verlief zunaechst nur ueber die
    Person.** ``Case`` erbte zwar ``SoftDeletableModel``, aber kein
    Produktionspfad setzte ``is_deleted`` je auf einem Fall — es gab keinen
    Fall-Loeschworkflow (ADR-039 §6). Seit dem Fall-Loeschpfad (#1818,
    [ADR-044]) gibt es ihn, und der Filter am Fall selbst ist nicht mehr
    wirkungslos, sondern die Papierkorb-Grenze:

    * ``is_deleted=True`` — Fall im Papierkorb (#1818); Detail, Bearbeiten,
      Episoden, Ziele und die Fallliste antworten damit wie bei einer
      widerrufenen Person,
    * ``client__is_deleted=True`` — Person im Papierkorb (#1737),
    * ``client__is_active=False`` — Person anonymisiert (#1771; muss NICHT im
      Papierkorb liegen, die K-Anon-Bridge laesst ``is_deleted=False``).

    Ohne diesen Filter bleibt der Fall der letzte offene Zugang zum Bestand
    einer widerrufenen Person — lesend (Titel, Beschreibung, ``data_json``,
    Anhaenge) und ueber Bearbeiten/Episoden/Ziele auch schreibend, waehrend
    Personen-Detail und -Bearbeiten laengst 404 antworten.

    Liefert ein ``FacilityScopedQuerySet``; ``.for_facility(...)`` und
    ``select_related(...)`` bleiben also anwendbar, und
    :func:`~core.services.scoping.get_scoped_object` nimmt es direkt entgegen.
    Beide Haelften der Grenze sind in ``tests/test_cases_trash_invariant.py``
    gepinnt. Der Papierkorb-Zugang selbst (Liste, Wiederherstellen) fragt
    bewusst **nicht** ueber diesen Helfer ab — er ist der eine Ort, an dem ein
    geloeschter Fall sichtbar sein muss.
    """
    return Case.objects.filter(is_deleted=False, client__is_deleted=False, client__is_active=True)


def get_case_or_none(facility, case_id):
    """Return a facility-scoped case for a valid ID, or None for an unavailable selection.

    Missing, invalid or foreign IDs and cases with deleted or inactive persons
    return None. The ``cases_with_live_client`` filter is deliberate (Refs
    #1777): deriving a person from ``?case=`` in ``EventCreateView`` must not
    reveal foreign or revoked cases through an existence oracle. GET prefill
    callers can thus ignore unavailable selections without raising a 404.
    """
    if not case_id:
        return None
    try:
        return cases_with_live_client().get(pk=case_id, facility=facility)
    except (Case.DoesNotExist, ValueError, ValidationError):
        # Django wirft bei ungültigen UUID-Strings ValidationError (nicht
        # ValueError) — beide Fälle werden als "not found" behandelt.
        return None


def assignable_case_leads(facility):
    """Return the active members of the facility who may be responsible for a case."""
    return User.objects.filter(
        facility=facility,
        is_active=True,
        role__in=[User.Role.STAFF, User.Role.LEAD, User.Role.FACILITY_ADMIN],
    )


def _locked_case_lead(lead, facility):
    """Validate a new case lead after the person and case locks, before any write (Refs #3356)."""
    # FOR NO KEY UPDATE blocks account changes while permitting audit FK reads.
    lead = assignable_case_leads(facility).select_for_update(no_key=True).filter(pk=lead.pk).first()
    if lead is None:
        raise ValidationError({"lead_user": _CASE_LEAD_UNAVAILABLE})
    return lead


def lock_new_case_lead(case, lead):
    """Lock person, case and a newly chosen lead for a caller that audits before :func:`update_case`.

    An account change locks the account and then the audit chain. Taking the
    account behind the first audit entry would close a cycle (Refs #3359).
    """
    from core.services.attachments.crud import lock_owner_rows_in_facility_order

    lock_owner_rows_in_facility_order(case)
    stored_lead_id = (
        Case.objects.for_facility(case.facility_id).filter(pk=case.pk).values_list("lead_user_id", flat=True).first()
    )
    if lead is not None and lead.pk != stored_lead_id:
        _locked_case_lead(lead, case.facility_id)


def _lock_case_creation_protection(facility_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_setting('lock_timeout'), setting::integer, pg_backend_pid() "
            "FROM pg_settings WHERE name = 'lock_timeout'"
        )
        previous, previous_ms, backend_pid = cursor.fetchone()
        timeout_ms = min(previous_ms or 5000, 5000)
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [f"{timeout_ms}ms"])
        started = monotonic()
        try:
            lock_dynamic_protection(facility_id)
        except OperationalError as exc:
            if getattr(exc.__cause__, "sqlstate", None) != "55P03":
                raise
            logger.warning(
                "case creation protection lock timed out backend_pid=%s wait_ms=%d",
                backend_pid,
                (monotonic() - started) * 1000,
            )
            raise ValidationError(
                _("Die Fallanlage ist gerade blockiert. Bitte versuchen Sie es erneut."),
                code="case_creation_blocked",
            ) from exc
        # On failure the enclosing create_case transaction rolls SET LOCAL back.
        cursor.execute("SELECT set_config('lock_timeout', %s, true)", [previous])


@transaction.atomic
def create_case(
    facility,
    user,
    client,
    title,
    lead_user=None,
    document_type=None,
    data_json=None,
    *,
    time_budget_minutes=None,
    submitted=(),
):
    """Create a new Case with status OPEN.

    M2 P5 (Refs #1058): ``document_type``/``data_json`` laufen durch
    :func:`~core.services.dynamic_data.clean_dynamic_data` — Facility-Scope,
    ``entity_type=case`` und die Slug-Whitelist gelten schon beim Anlegen,
    nicht erst beim Update.
    Beide Parameter sind explizit benannt (kein ``**data``-Durchreichen an
    ``Case(...)``), daher gibt es hier — anders als bei ``create_client`` —
    keine ``document_type_id=<pk>``-Umgehung zu schliessen.
    """
    if client is None:
        # Refs #748: Fälle sind fachlich Vorgänge zu konkreten Personen.
        raise ValidationError(_("Fälle müssen einer Person zugeordnet sein."))
    if client.facility_id != facility.pk:
        raise ValueError(_("Person gehört nicht zur Einrichtung."))
    # Einrichtungsgrenze der handelnden Person vor jeder Sperre (Muster
    # :func:`assign_event_to_case`); fail-closed ohne Einrichtung.
    if getattr(user, "facility_id", None) != facility.pk:
        raise ValidationError(_("Fall gehört zu einer anderen Einrichtung."))
    from core.services.client.restriction import assert_processing_allowed

    # Art.-18-Gate (Refs #2045): ein neuer Fall ist neue inhaltliche
    # Verarbeitung, nicht Speicherung des Bestands.
    _lock_case_creation_protection(facility.pk)
    if Settings.objects.for_facility(facility).filter(Q(feature_clients=False) | Q(feature_cases=False)).exists():
        raise ValidationError(_("Das Modul „Fälle“ ist ausgeschaltet."))
    assert_processing_allowed(client, lock=True)
    # Widerruf der Person auf der eben gesperrten Zeile: die Instanz stammt
    # aus einem Lesevorgang vor der Sperre. Eine Person im Papierkorb (auch
    # die Quelle einer Zusammenfuehrung) oder eine anonymisierte Person
    # bekommt keinen neuen Fall. Gelesen, nicht erneut gesperrt — eine zweite
    # Sperrform daneben waere eine zweite Ordnung.
    _raise_if_clients_revoked([client.pk], facility.pk)
    if lead_user and lead_user.facility_id != facility.pk:
        raise ValueError(_("Fallverantwortlicher gehört nicht zur Einrichtung."))
    from core.retention.legal_holds import assert_linked_clients_unheld

    assert_linked_clients_unheld(facility.pk, [client.pk])
    # The lead the form accepted may be deactivated, moved or given another role by now.
    if lead_user is not None:
        lead_user = _locked_case_lead(lead_user, facility)

    document_type = resolve_entity_document_type(
        facility, document_type, entity_type=DocumentType.EntityType.CASE, use_default=True
    )
    refuse_lost_values(submitted, document_type, user)
    data_json = clean_dynamic_data(
        facility,
        document_type,
        data_json,
        entity_type=DocumentType.EntityType.CASE,
        entity_type_error=_CASE_DOCUMENT_TYPE_ERROR,
    )
    # Fail-closed: without the module a submitted budget is ignored (Refs #2807).
    if time_budget_minutes is not None and not _time_budget_enabled(facility.pk):
        time_budget_minutes = None
    case = Case(
        facility=facility,
        client=client,
        title=title,
        status=Case.Status.OPEN,
        created_by=user,
        lead_user=lead_user,
        document_type=document_type,
        data_json=data_json,
        time_budget_minutes=Case._meta.get_field("time_budget_minutes").clean(time_budget_minutes, None),
    )
    case.save()
    audit_event(
        AuditLog.Action.CASE_CREATE,
        user=user,
        facility=facility,
        target_obj=case,
    )
    log_activity(
        facility=facility,
        actor=user,
        verb=Activity.Verb.CREATED,
        target=case,
        action=Activity.Action.CASE_CREATED,
    )
    return case


# Spalten, die das Bearbeiten-Formular zeigt oder mitschickt (Refs #2359) —
# ``attname``-Form, damit Instanz und ``values()`` dieselben Werte liefern.
# ``status``/``closed_at`` stehen bewusst NICHT darin: sie aendern nur
# :func:`close_case`/:func:`reopen_case`, und ein paralleles Wiedereroeffnen ist
# kein Konflikt mit dem Formular. Ein paralleles Schliessen lehnt seit #3202
# der Zustandsvertrag ab, bevor der Fingerabdruck zaehlt.
CASE_FORM_STATE_FIELDS = (
    "title",
    "time_budget_minutes",
    "lead_user_id",
    "document_type_id",
    "data_json",
)


def _case_form_state_token_from_values(pk, values):
    payload = json.dumps(
        {field: values.get(field) for field in CASE_FORM_STATE_FIELDS},
        sort_keys=True,
        default=str,
    )
    return salted_hmac("core.case.form_state", f"{pk}|{payload}", algorithm="sha256").hexdigest()


def case_form_state_token(case):
    """Fingerabdruck der Formularfelder zum Renderzeitpunkt (Refs #2359).

    Das Bearbeiten-Formular traegt ihn versteckt mit (Muster
    ``workitem_form_state_token``). Ein HMAC statt der Klartextwerte: das
    Formular soll keinen zweiten, manipulierbaren Satz Feldwerte mitschicken,
    und der Wert verraet nichts ueber den Inhalt. Wer ihn faelscht, erreicht
    hoechstens, was ein Neuladen mit anschliessendem Speichern ohnehin
    erlaubt.
    """
    values = {field: getattr(case, field) for field in CASE_FORM_STATE_FIELDS}
    return _case_form_state_token_from_values(case.pk, values)


def _case_form_state_unchanged(case, expected_form_state):
    """``True``, wenn seit dem Rendern kein Formularfeld geaendert wurde.

    Liest die Zeile unter Row-Lock (``check_version_conflict`` haelt ihn in
    derselben Transaktion bereits; ``select_for_update`` ist dann ein No-op).
    """
    if not expected_form_state or not isinstance(expected_form_state, str):
        return False
    current = Case._base_manager.select_for_update().filter(pk=case.pk).values(*CASE_FORM_STATE_FIELDS).first()
    if current is None:
        return False
    return constant_time_compare(_case_form_state_token_from_values(case.pk, current), expected_form_state)


def _closed_case_message(case, fields):
    """The refusal on a closed case; a refused budget change keeps its own message (Refs #2799, #3202)."""

    def message(locked):
        if "time_budget_minutes" not in fields or not _time_budget_enabled(case.facility_id):
            return CASE_CLOSED_MESSAGE
        try:
            requested = Case._meta.get_field("time_budget_minutes").clean(fields["time_budget_minutes"], case)
        except ValidationError:
            return CASE_CLOSED_MESSAGE
        return CLOSED_CASE_BUDGET_LOCKED if requested != locked.time_budget_minutes else CASE_CLOSED_MESSAGE

    return message


@transaction.atomic
def update_case(case, user, *, expected_updated_at=None, expected_form_state=None, submitted=(), **fields):
    """Update mutable fields on a case (title, lead_user,
    document_type, data_json).

    Writes an AuditLog entry with the names of changed fields (no PII values).

    ``expected_updated_at`` enables optimistic locking (Refs #531) — when the
    DB-side ``updated_at`` differs, a ``ValidationError`` is raised.

    ``expected_form_state`` (Refs #2359): Fingerabdruck der Formularfelder zum
    Renderzeitpunkt (:func:`case_form_state_token`). Weicht nur
    ``updated_at`` ab, die Formularfelder in der Datenbank aber nicht — weil
    parallel nur geschlossen oder wiedereroeffnet wurde —, ist das kein
    Konflikt mit dem Formular: die Eingabe wird gespeichert, der parallele
    Status bleibt. Jede parallele Aenderung eines Formularfelds bleibt ein
    Konflikt. Ohne Fingerabdruck (Default) gilt der Versionsvertrag
    unveraendert.

    Die Rettung gilt nur fuer eine lebende, offene Akte: VOR der
    Versionspruefung laeuft der Zustandsvertrag
    (:func:`~core.services.case.state_contract.lock_case_for_write`) auf der
    frisch gesperrten Zeile. Eine Akte im Papierkorb, eine getilgte Akte, die
    Akte einer Person im Papierkorb und seit #3202 ein geschlossener Fall
    lehnt er mit seiner Meldung ab — der Papierkorb aendert keine
    Formularspalte, nach „schliessen, dann in den Papierkorb" passte der
    Fingerabdruck sonst weiterhin. Gerettet wird damit nur noch eine Eingabe
    nach parallelem Wiedereroeffnen.

    Ursprungs-Pinning (Refs #1786): ``client`` ist **kein** Update-Feld mehr.
    Die Personenzuordnung eines Falls entsteht beim Anlegen und ist danach
    unveränderlich — ein nachträglicher Wechsel würde den kompletten
    Fallverlauf (Titel, Beschreibung, ``data_json``, Anhänge, zugeordnete
    Ereignisse) einer anderen Person zuschlagen, ohne dass eine der
    bestehenden Grenzen (Facility-Scope, Widerrufsstatus) das bemerkt.
    Strikt: JEDER ``client``-Kwarg fliegt raus, auch der unveränderte Wert —
    die Mass-Assignment-Prüfung darf nicht vom Diff abhängen.
    """
    # Einrichtungsgrenze der handelnden Person zuerst (Muster
    # :func:`assign_event_to_case`): die Einrichtung einer Akte ist
    # unveraenderlich, die Pruefung braucht keinen frischen Stand und sperrt
    # nichts ueber die Mandantengrenze hinweg. Fail-closed: ohne Einrichtung
    # keine Bearbeitung.
    if getattr(user, "facility_id", None) != case.facility_id:
        raise ValidationError(_("Fall gehört zu einer anderen Einrichtung."))
    # Zustandsvertrag VOR dem Versions-Guard: Sperrfolge Person -> Fall, darin
    # das Art.-18-Gate (Refs #2045 — die Rechtslage gilt unabhaengig davon, ob
    # das Formular aktuell war, Muster ``update_client``), der Widerruf der
    # Person und der Loesch-/Tilgungszustand des Falls auf der frisch
    # gesperrten Zeile. Die Instanz stammt aus einem Lesevorgang vor der
    # Sperre; ohne diese Pruefung schriebe die Fingerabdruck-Rettung unten
    # neuen Inhalt in eine Akte, die parallel geschlossen und in den
    # Papierkorb gelegt wurde (der Papierkorb hebt ``updated_at`` nicht an und
    # aendert keine Formularspalte).
    lock_dynamic_protection(case.facility_id)
    locked = lock_case_for_write(case, closed_message=_closed_case_message(case, fields))
    try:
        check_version_conflict(case, expected_updated_at)
    except ValidationError as exc:
        # Nur der echte Versions-Mismatch darf per Fingerabdruck aufgeloest
        # werden — ein ungueltiger Token bleibt ein Fehler.
        if exc.code != "version_conflict" or not _case_form_state_unchanged(case, expected_form_state):
            raise
    # Allowlist (Refs #734, #1786): Verhindert Mass-Assignment durch
    # versehentlich durchgereichte Felder. Läuft ZUERST — die
    # Mass-Assignment-Prüfung darf nicht vom Diff abhängen (Muster
    # ``update_client``, P4b).
    allowed = {"title", "lead_user", "document_type", "data_json", "time_budget_minutes"}
    check_update_allowlist(fields, allowed)
    # Fail-closed: without the module a submitted budget is ignored and the stored one stays (Refs #2807).
    if "time_budget_minutes" in fields and not _time_budget_enabled(case.facility_id):
        del fields["time_budget_minutes"]
    if "time_budget_minutes" in fields:
        fields["time_budget_minutes"] = Case._meta.get_field("time_budget_minutes").clean(
            fields["time_budget_minutes"], case
        )

    # M2 P5 (Refs #1058): Dynamikdaten gegen den *effektiven* Typ pruefen —
    # also gegen den neu uebergebenen, sonst gegen den bestehenden. Wird nur
    # der Typ gewechselt, laeuft das bestehende ``data_json`` erneut durch die
    # Whitelist des NEUEN Typs: Slugs des alten Typs fallen weg (E11-Merge-
    # Policy), statt als unsichtbarer Ballast im JSONB liegenzubleiben.
    effective_type = resolve_entity_document_type(
        case.facility,
        fields.get("document_type", locked.document_type),
        entity_type=DocumentType.EntityType.CASE,
        use_default="document_type" not in fields,
    )
    refuse_lost_values(submitted, effective_type, user, stored_record=locked)
    if effective_type != locked.document_type:
        fields["document_type"] = effective_type
    if "document_type" in fields or "data_json" in fields:
        # ``.get(key, default)`` liefert bei vorhandenem Key auch ein explizites
        # ``None`` zurueck — ein bewusstes Leeren des Typs bleibt also erhalten.
        raw_data = fields.get("data_json", case.data_json)
        if effective_type == locked.document_type:
            # A field restricted since the form was checked keeps its value (Refs #3386).
            raw_data = keep_hidden_stored_values(effective_type, user, raw_data, locked.data_json)
        else:
            # Like the form, refuse a type change that would drop a value the person may not read.
            refuse_hidden_source_values(locked, effective_type, user)
        fields["data_json"] = clean_dynamic_data(
            case.facility,
            effective_type,
            raw_data,
            entity_type=DocumentType.EntityType.CASE,
            entity_type_error=_CASE_DOCUMENT_TYPE_ERROR,
            old_data=locked.data_json,
            keep_unassigned=effective_type == locked.document_type,
        )

    # The stored lead stays, also after a deactivation or a role change. Compare
    # with the locked row: the form has already put its choice on the instance.
    lead = fields.get("lead_user")
    if lead is not None and lead.pk != locked.lead_user_id:
        fields["lead_user"] = _locked_case_lead(lead, case.facility_id)

    # Refs #1613 (M2 P8 nachgezogen): Diff gegen den DB-Stand, NICHT gegen die
    # uebergebene Instanz. Seit P8 baut ``CaseUpdateView`` das Formular mit
    # ``CaseForm(instance=case)`` (noetig fuer die Inaktiv-Ausnahme des
    # ``document_type``-Querysets) — ``_post_clean()`` hat die Instanz dann
    # bereits mutiert, ein ``getattr(case, key) != value`` saehe hier
    # ``neu == neu`` und schriebe nie ``CASE_UPDATE`` (Threat-Model TB6,
    # Repudiation). Gleiches Muster wie ``update_client``/``update_workitem``.
    # Nur Feldnamen ins Audit, keine PII-Werte.
    # Nur die uebergebenen Spalten schreiben (Refs #1789-Folge): ein voller
    # Save wuerde die parallel laufende Redaktions-Kaskade (Queryset-Update
    # ohne ``updated_at``-Bump) mit dem stalen Klartext ueberschreiben.
    changed_fields = apply_allowlisted_update(case, fields, allowed_fields=allowed)

    if changed_fields:
        audit_event(
            AuditLog.Action.CASE_UPDATE,
            user=user,
            facility=case.facility,
            target_obj=case,
            detail={"changed_fields": changed_fields},
        )
    return case


@transaction.atomic
def close_case(case, user):
    """Close a case + AuditLog + Activity.

    Art.-18-Gate (Refs #2045): Fall-Operationen sind fachliche Nutzung der
    Personendaten, nicht blosse Speicherung. Das Gate liegt seit Refs #2288 im
    Zustandsvertrag (:mod:`core.services.case.state_contract`) — zusammen mit
    der Personensperre, die es ohnehin nimmt.

    Refs #2288: Geschrieben wird die FRISCH unter Sperre gelesene Zeile, und
    von ihr nur der Status samt Zeitspalte. Die uebergebene Instanz stammt aus
    einem Lesevorgang von vor dem Klick; ein voller ``save()`` auf ihr schrieb
    Titel, Beschreibung, ``data_json`` und die Loeschmerkmale einer
    zwischenzeitlichen Tilgung zurueck. Sie bekommt am Ende den neuen Stand
    und bleibt das zurueckgegebene Objekt (Muster ``anonymize_case_now``).

    Davor die Einrichtungsgrenze der handelnden Person — vor jeder Sperre,
    fail-closed (Muster :func:`assign_event_to_case`).
    """
    if getattr(user, "facility_id", None) != case.facility_id:
        raise ValidationError(_("Fall gehört zu einer anderen Einrichtung."))
    locked = lock_case_for_status_change(case)
    if locked.status == Case.Status.CLOSED:
        case.refresh_from_db()
        return case
    locked.status = Case.Status.CLOSED
    locked.closed_at = timezone.now()
    locked.save(update_fields=["status", "closed_at", "updated_at"])
    audit_event(
        AuditLog.Action.CASE_CLOSE,
        user=user,
        facility=locked.facility,
        target_obj=locked,
    )
    log_activity(
        facility=locked.facility,
        actor=user,
        verb=Activity.Verb.UPDATED,
        target=locked,
        action=Activity.Action.CASE_CLOSED,
    )
    case.refresh_from_db()
    return case


@transaction.atomic
def reopen_case(case, user):
    """Reopen a previously closed case + AuditLog + Activity.

    Spiegel von :func:`close_case` — einschliesslich des Zustandsvertrags
    (Refs #2288). Ein Statuswechsel ist kein Wiederherstellen: eine Akte im
    Papierkorb kommt ueber :func:`~core.services.case.deletion.restore_case`
    zurueck, mit eigener Pruefung und eigener Audit-Zeile, nicht ueber das
    Nullen von ``is_deleted`` durch einen vollen Save.

    Davor die Einrichtungsgrenze der handelnden Person — vor jeder Sperre,
    fail-closed (Muster :func:`assign_event_to_case`).
    """
    if getattr(user, "facility_id", None) != case.facility_id:
        raise ValidationError(_("Fall gehört zu einer anderen Einrichtung."))
    locked = lock_case_for_status_change(case)
    if locked.status == Case.Status.OPEN:
        case.refresh_from_db()
        return case
    locked.status = Case.Status.OPEN
    locked.closed_at = None
    locked.save(update_fields=["status", "closed_at", "updated_at"])
    audit_event(
        AuditLog.Action.CASE_REOPEN,
        user=user,
        facility=locked.facility,
        target_obj=locked,
    )
    log_activity(
        facility=locked.facility,
        actor=user,
        verb=Activity.Verb.REOPENED,
        target=locked,
        action=Activity.Action.CASE_REOPENED,
    )
    case.refresh_from_db()
    return case


def _save_event_case_link(event: Event, case: Case | None) -> None:
    event.case = case
    fields = ["case", "updated_at"]
    for field in ("goal", "milestone", "episode"):
        if getattr(event, f"{field}_id") is not None:
            setattr(event, f"{field}_id", None)
            fields.append(field)
    event.save(update_fields=fields)


@transaction.atomic
def assign_event_to_case(case, event, user):
    """Assign an event to a case + AuditLog. Both must belong to the same facility.

    Additional invariants:
    - Anonymous events may only be attached to cases without a client.
    - Clientel of the event must match the case's clientel when both are set.
    - The user must be permitted to see the event (service-layer fallback for
      callers that bypass the view-level :func:`get_visible_event_or_404`).

    Refs #1959: ``user`` trug bis hierher den Vermerk „reserved for future
    audit trail" — die Luecke ist geschlossen. Die Zuordnung entscheidet, in
    welchem Fallzusammenhang ein Kontakt steht; ohne Eintrag war sie
    nachtraeglich niemandem zuzuordnen (Threat-Model TB6, Repudiation).

    ``target_obj`` ist das **Ereignis**: die Zeile beschreibt, was mit dem
    Ereignis geschah, und bleibt so auch nach einem spaeteren Loesen
    zuordenbar. Ein erneutes Zuordnen desselben Falls ist ein No-Op und
    schreibt keine zweite Zeile.
    """
    # Einrichtung zuerst: sie ist an Fall und Ereignis unveraenderlich, die
    # Pruefung braucht also keinen frischen Stand — und kein Sperren ueber die
    # Mandantengrenze hinweg.
    if event.facility_id != case.facility_id:
        raise ValueError(_("Ereignis gehört nicht zur selben Einrichtung wie der Fall."))
    # Refs #2364: und die aufrufende Person gehoert zu genau dieser
    # Einrichtung. Die Views scopen Fall und Ereignis bereits, in Produktion
    # traegt RLS mit — der Service ist aber die Single Source of Truth und
    # zieht die Grenze selbst, wie die Vier-Augen-Services (Refs #2338).
    # Fail-closed: ohne Einrichtung keine Zuordnung. Vor jeder Sperre, damit
    # nichts ueber die Mandantengrenze hinweg gesperrt wird.
    if getattr(user, "facility_id", None) != case.facility_id:
        raise ValidationError(_("Fall gehört zu einer anderen Einrichtung."))
    # Art.-18-Gate (Refs #2045) und Zustandsvertrag (Refs #2329) in EINEM
    # Schritt: geprueft werden ALLE Personenbezuege — der des Ereignisses und
    # der beider Faelle —, in EINER PK-geordneten Sperre (Refs #2268: zwei
    # Einzelsperren in fachlicher Reihenfolge waren ein Sperrzyklus mit einem
    # gleichzeitigen Zusammenfuehren). Danach die Faelle, zuletzt das Ereignis
    # selbst, jeweils frisch gelesen (:func:`lock_event_for_case_link`).
    #
    # Entschieden und geschrieben wird auf der FRISCHEN Zeile: die
    # uebergebene Instanz stammt aus einem Lesevorgang von vor dem Klick. Ein
    # voller ``save()`` auf ihr schrieb ``data_json`` und ``search_text`` von
    # damals zurueck — ueber eine zwischenzeitliche Tilgung, einen
    # Papierkorb-Schritt oder eine regulaere Bearbeitung hinweg.
    # Die Pruefungen „anonymes Ereignis" und „andere Person" laufen im
    # Vertrag selbst, direkt nach den Personensperren.
    locked, target, previous = lock_event_for_case_link(event, case)
    # Refs #2533: apply the creation boundary to the freshly locked case.
    # Refs #3202: access first, then the legal hold, then the closed case —
    # the order of the write contract; the deleted state is refused above.
    from core.retention.legal_holds import assert_record_unheld
    from core.services.case.state_contract import assert_case_open
    from core.services.events.case_assignment import assert_case_accessible

    if user is not None and not user_can_see_event(user, locked):
        raise ValidationError(_("Ereignis ist für diese Rolle nicht sichtbar."))
    assert_case_accessible(target, user)
    if previous is not None and previous.pk != target.pk:
        assert_case_accessible(previous, user)
    previous_case_id = locked.case_id
    if previous_case_id == target.pk and target.status == Case.Status.OPEN:
        event.refresh_from_db()
        return event
    assert_record_unheld(locked)
    assert_record_unheld(target)
    if previous is not None:
        assert_record_unheld(previous)
    assert_case_open(target)
    if previous is not None:
        assert_case_open(previous)
    # Nur die Zuordnung (und ihr Zeitstempel): die uebrigen Spalten gehoeren
    # der Bearbeitung und der Tilgung, nicht der Zuordnung.
    _save_event_case_link(locked, target)
    audit_event(
        AuditLog.Action.CASE_EVENT_ASSIGNED,
        user=user,
        facility=target.facility,
        target_obj=locked,
        # Nur UUIDs ins detail (Refs #1751): der Falltitel ist Freitext, den die
        # Anonymisierung ueberschreibt — im append-only Log ueberlebte er sie.
        # ``previous_case_id`` steht nur beim Umhaengen: das loest das Ereignis
        # aus dem alten Fall, ohne dass eine CASE_EVENT_REMOVED-Zeile
        # entstuende — ohne den Schluessel bliebe der Abgang unbelegt. Beide
        # Zweige sind literale Dicts, damit der statische Schluessel-Guard
        # (``TestAuditDetailKeyInventory``, Refs #1944) sie sieht.
        detail={"case_id": str(target.pk), "previous_case_id": str(previous_case_id)}
        if previous_case_id is not None
        else {"case_id": str(target.pk)},
    )
    event.refresh_from_db()
    return event


class EventNotOnExpectedCaseError(ValidationError):
    """Das Ereignis haengt (unter der Sperre gelesen) nicht am erwarteten Fall.

    Refs #2364: eigene Klasse, damit die View daraus dieselbe 404 macht wie
    bei ihrer ungesperrten Vorpruefung — alle uebrigen Absagen des
    Zustandsvertrags bleiben 409.
    """


def lock_case_contact_for_link(case, event, user, *, feature):
    """Verify the fixed case boundary and check both records under the write locks."""
    from core.modules import module_enabled
    from core.retention.legal_holds import assert_record_unheld
    from core.services.case.goals import _assert_actor_facility
    from core.services.case.state_contract import assert_case_open
    from core.services.compliance import user_can_see_event
    from core.services.events.case_assignment import assert_case_accessible

    _assert_actor_facility(user, case.facility_id)
    if event.facility_id != case.facility_id:
        raise ValidationError(EVENT_WRITE_GONE_MESSAGE)
    locked, _target, current_case = lock_event_for_case_link(event)
    if current_case is None or current_case.pk != case.pk:
        raise EventNotOnExpectedCaseError(EVENT_WRITE_GONE_MESSAGE)
    if not user_can_see_event(user, locked) or not module_enabled(current_case.facility, feature):
        raise ValidationError(EVENT_WRITE_GONE_MESSAGE)
    # Access, legal hold, closed case: the order of the write contract (Refs #3202).
    assert_case_accessible(current_case, user)
    assert_record_unheld(current_case)
    assert_record_unheld(locked)
    assert_case_open(current_case)
    return locked, current_case


@transaction.atomic
def remove_event_from_case(event, user, *, expected_case=None):
    """Remove an event from its case + AuditLog.

    ``expected_case`` (Refs #2364) bindet das Loesen an einen bestimmten Fall
    — die View reicht den Fall aus der URL durch. Verglichen wird mit der
    FRISCH GESPERRTEN Zeile: haengt das Ereignis inzwischen an einem anderen
    oder an keinem Fall, bricht der Service vor jedem Schreiben mit
    :class:`EventNotOnExpectedCaseError` ab. Die ungesperrte Pruefung der View
    allein liess ein Umhaengen zwischen Pruefung und Sperre durch — der POST
    fuer Fall A loeste das Ereignis dann aus Fall B. Ohne ``expected_case``
    bleibt das bisherige Verhalten (Loesen vom jeweils zugeordneten Fall).

    Refs #1959: ``user`` ist neu — der Service hatte ihn gar nicht, eine
    Audit-Zeile ohne Akteur waere als Nachweis wertlos. Ein Ereignis ohne Fall
    zu loesen ist ein No-Op und schreibt nichts. ``case_id`` benennt den Fall,
    aus dem das Ereignis geloest wurde; ohne ihn waere nach dem Schreiben nicht
    mehr feststellbar, welche Akte betroffen war.
    """
    # Art.-18-Gate (Refs #2045) und Zustandsvertrag (Refs #2329): das Loesen
    # aendert den Fallzusammenhang eines Kontakts — inhaltliche Aenderung,
    # nicht Speicherung — und die Akte, aus der es geloest wird. Sperrfolge,
    # frische Zeile und spaltengenaues Schreiben wie in
    # :func:`assign_event_to_case`.
    #
    # Refs #2364: Einrichtungsgrenze der aufrufenden Person zuerst — die
    # Einrichtung des Ereignisses ist unveraenderlich, die Pruefung braucht
    # also keinen frischen Stand und sperrt nichts ueber die Grenze hinweg.
    if getattr(user, "facility_id", None) != event.facility_id:
        raise ValidationError(_("Ereignis gehört zu einer anderen Einrichtung."))
    locked, _target, previous_case = lock_event_for_case_link(event)
    if expected_case is not None and locked.case_id != expected_case.pk:
        raise EventNotOnExpectedCaseError(EVENT_WRITE_GONE_MESSAGE)
    if previous_case is None:
        event.refresh_from_db()
        return event
    from core.retention.legal_holds import assert_record_unheld
    from core.services.case.state_contract import assert_case_open
    from core.services.events.case_assignment import assert_case_accessible

    # Access, legal hold, closed case: the order of the write contract (Refs #3202).
    assert_case_accessible(previous_case, user)
    assert_record_unheld(locked)
    assert_record_unheld(previous_case)
    assert_case_open(previous_case)
    _save_event_case_link(locked, None)
    audit_event(
        AuditLog.Action.CASE_EVENT_REMOVED,
        user=user,
        facility=previous_case.facility,
        target_obj=locked,
        detail={"case_id": str(previous_case.pk)},
    )
    event.refresh_from_db()
    return event
