"""Event-CRUD-Pfade (Refs #777).

``create_event``, ``update_event``, ``soft_delete_event`` und die
Event-spezifische Update-Payload-Ergaenzung ``merge_update_payload``.

Aufgeteilt aus dem alten ``services/event.py`` (#777).

M24/AP2 (Refs #1738, ADR-039): Die Attachment-Schreiber
``finalize_staged_files`` (Refs #1345) und ``apply_attachment_changes`` sind
nach :mod:`core.services.attachments.crud` umgezogen — sie waren nie
event-spezifisch, seit ADR-039 haengen Anhaenge auch an Person und Fall. Hier
bleiben nur duenne, delegierende Aliasse mit dem alten ``event``-Parameter,
damit ``core.services.events``-Importe und die Event-Views unveraendert
gueltig bleiben.
"""

from __future__ import annotations

import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.translation import gettext_lazy as _

from core.models import Activity, AuditLog, Case, Client, DocumentType, Event, EventHistory, FieldTemplate, Settings
from core.models.event import BILLABLE_HISTORY_KEY, is_ban_person_violation
from core.modules import active_modules, module_enabled
from core.services.attachments import crud as attachments_crud
from core.services.audit import audit_event, changed_data_json_slugs
from core.services.compliance import user_can_see_document_type
from core.services.dashboard import log_activity
from core.services.dynamic_data import check_document_type, is_file_marker, keep_hidden_stored_values
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.events.fields import (
    _snapshot_field_metadata,
    _validate_data_json,
    build_field_template_lookup,
    build_redacted_delete_history,
    compute_event_search_text,
    stage_index,
)
from core.services.file_vault import delete_attachments_for
from core.services.submitted_values import refuse_lost_values


def finalize_staged_files(event, user, staged_by_slug, document_type):
    """Alt-Einstiegspunkt fuer den Event-Pfad — delegiert owner-generisch.

    M24/AP2 (Refs #1738): Die Implementierung ist nach
    :func:`core.services.attachments.crud.finalize_staged_files` umgezogen
    (owner-generisch: Ereignis, Person, Fall). Dieser duenne Alias haelt den
    Bestands-Importpfad (``core.services.events``) und die Event-Views
    unveraendert gueltig.
    """
    return attachments_crud.finalize_staged_files(event, user, staged_by_slug, document_type)


def apply_attachment_changes(event, user, request_post, request_files, file_fields, document_type, staged_by_key=None):
    """Alt-Einstiegspunkt fuer den Event-Pfad — delegiert owner-generisch.

    M24/AP2 (Refs #1738): Implementierung in
    :func:`core.services.attachments.crud.apply_attachment_changes`.
    Refs #1956: ``staged_by_key`` (Scan/Verschluesselung vor der Transaktion)
    wird durchgereicht.
    """
    return attachments_crud.apply_attachment_changes(
        event, user, request_post, request_files, file_fields, document_type, staged_by_key
    )


#: The acting person belongs to another facility than the event, or to none.
#: Same message as the case link services use for an event.
_EVENT_OTHER_FACILITY_MESSAGE = _("Ereignis gehört zu einer anderen Einrichtung.")


def _assert_actor_in_facility(user, facility_id):
    """Refuse an acting person outside the event's facility — before any row lock.

    The facility of an event never changes, so the check needs no fresh read
    and locks nothing across the tenant boundary. A person without a facility,
    or no person at all, is refused as well (fail-closed).
    """
    if getattr(user, "facility_id", None) != facility_id:
        raise ValidationError(_EVENT_OTHER_FACILITY_MESSAGE)


def _validate_case_assignment(facility, case, client, is_anonymous):
    """Refs #1160: Fall-Zuordnung pruefen (Facility-Scope, Person-Match,
    Anonymitaets-Ausschluss). Wirkungs-identisch zum frueheren Inline-Block."""
    if case is None:
        return
    if case.facility_id != facility.pk:
        raise ValidationError(_("Fall gehört nicht zur selben Einrichtung wie das Ereignis."))
    if case.client_id is not None and client is not None and case.client_id != client.pk:
        raise ValidationError(_("Person des Ereignisses passt nicht zur Person des Falls."))
    if case.client_id is not None and (client is None or is_anonymous):
        raise ValidationError(_("Anonyme Ereignisse dürfen nicht an Fälle mit zugeordneter Person gehängt werden."))


def _validate_contact_stage(document_type, client, is_anonymous):
    """Refs #1160: Mindest-Kontaktstufen-Regeln des DocumentType pruefen.

    Wirkungs-identisch zum frueheren Inline-Block — die Reihenfolge der
    Checks (anonym -> fehlende Person -> Stufe zu niedrig) bleibt erhalten.

    A ban type needs a person even when its own minimum stage is missing
    (a type that predates the stage rule); only the stage comparison depends
    on the stage.
    """
    if not document_type.requires_person:
        return
    if is_anonymous:
        raise ValidationError(
            _(
                "Anonyme Kontakte sind bei diesem Dokumentationstyp nicht erlaubt, "
                "da eine Mindest-Kontaktstufe vorausgesetzt wird."
            )
        )
    if client is None:
        raise ValidationError(
            _(
                "Für diesen Dokumentationstyp muss eine Person ausgewählt werden, "
                "da eine Mindest-Kontaktstufe vorausgesetzt wird."
            )
        )
    if not document_type.min_contact_stage:
        return
    required = stage_index(document_type.min_contact_stage)
    actual = stage_index(client.contact_stage)
    if actual < required:
        raise ValidationError(
            _(
                "Person muss mindestens die Kontaktstufe "
                "'%(required_stage)s' "
                "haben, aktuelle Stufe ist "
                "'%(actual_stage)s'. "
                "Die Kontaktstufe lässt sich in den Personen-Stammdaten anheben."
            )
            % {
                # Refs #1805: beide Seiten als Anzeige-Label. Vorher stand
                # hier der Rohwert ("... Kontaktstufe 'qualified' ...") neben dem
                # deutschen Label der Ist-Stufe — englischer Enum-Wert und
                # deutsches Label in einem Satz.
                "required_stage": Client.ContactStage(document_type.min_contact_stage).label,
                "actual_stage": client.get_contact_stage_display(),
                # Refs #2345: der Rohtext nennt seit hier auch den Weg zur
                # Abhilfe (wo die Kontaktstufe geaendert wird) — bisher
                # nannte die Meldung nur den Grund der Ablehnung.
            }
        )


def _billable_override(facility_id, value):
    """Consider contact-level choices under the shared facility configuration gate."""
    if value is None or "time_budget" not in active_modules(Settings.objects.filter(facility_id=facility_id).first()):
        return None
    return Event._meta.get_field("is_billable").clean(value, None)


def _new_contact_billable(facility_id, document_type, value):
    """Without the time budget module a new contact carries no billable flag, whatever the type default says."""
    if "time_budget" not in active_modules(Settings.objects.filter(facility_id=facility_id).first()):
        return False
    if value is None:
        return document_type.default_billable
    return Event._meta.get_field("is_billable").clean(value, None)


@transaction.atomic
def create_event(
    facility,
    user,
    document_type,
    occurred_at,
    data_json,
    client=None,
    is_anonymous=False,
    case=None,
    idempotency_key=None,
    idempotency_payload_hash=None,
    created_via=Event.CreatedVia.STANDARD,
    *,
    preserve_person_link=False,
    preserve_case_link=False,
    is_billable=None,
    submitted=(),
):
    """Create an event + EventHistory(CREATE).

    Art.-18-Gate (Refs #2045): Ein neues Ereignis an einer eingeschraenkten
    Person ist neue inhaltliche Verarbeitung — Art. 18 Abs. 2 erlaubt nur noch
    die Speicherung des Bestands. Der Guard sitzt HIER und nicht (nur) im
    Formular, weil ``create_event`` auch der CSV-Import und der
    Offline-Replay durchlaufen; das Formular-Gate
    (``resolve_writable_client``) ist die freundliche Vorabmeldung, dieses die
    Grenze.

    ``idempotency_key`` und ``idempotency_payload_hash`` (Review R5/R6, #1909):
    Der normalisierte Schlüssel und der SHA-256-Fingerprint des Requests werden
    als persistenter DB-Backstop mitgeschrieben. Constraint und Hash fangen
    Duplikate sowie Payload-Kollisionen auch bei Cache-Ausfall ab.

    ``submitted`` lists the filled inputs of a device transfer; one without a
    field refuses the creation (:func:`refuse_lost_values`, Refs #3352).
    """
    from core.services.client.restriction import assert_processing_allowed

    # The facility of the acting person comes first — before the person row
    # lock of the gate below and before any target is compared with the facility.
    _assert_actor_in_facility(user, facility.pk)
    lock_dynamic_protection(facility.pk)
    # Fresh, under the configuration gate: HTML, offline replay and services
    # may all have prepared a submission while people were still enabled.
    # A replay that names a person or a case is refused instead of losing the
    # link (``preserve_person_link``/``preserve_case_link``, Refs #2793, #2796).
    if client is not None or case is not None or preserve_person_link or preserve_case_link:
        modes = Settings.objects.for_facility(facility).values_list("feature_clients", "feature_cases").first()
        if modes is not None:
            if not modes[0]:
                if preserve_person_link or preserve_case_link:
                    raise ValidationError(
                        _("Das Modul „Personen“ ist ausgeschaltet. Die Zuordnung konnte nicht gespeichert werden.")
                    )
                client, case, is_anonymous = None, None, True
            elif not modes[1]:
                if preserve_case_link:
                    raise ValidationError(
                        _("Das Modul „Fälle“ ist ausgeschaltet. Die Zuordnung konnte nicht gespeichert werden.")
                    )
                case = None
    assert_processing_allowed(client, lock=True)
    # Refs #1058 (Review-Haertung, Defense-in-Depth): analog zum Guard in
    # ``create_client``/``create_case`` (core.services.client.main /
    # core.services.case.cases). Alle heutigen Aufrufer (Views/Offline-Replay)
    # filtern bereits auf entity_type=event; dieser Guard schuetzt kuenftige
    # Direkt-Aufrufer, die den View-Filter umgehen wuerden.
    document_type = check_document_type(
        facility,
        document_type,
        entity_type=DocumentType.EntityType.EVENT,
        entity_type_error=_("Der Dokumentationstyp ist nicht für Ereignisse vorgesehen."),
        facility_error=ValueError("DocumentType gehört nicht zur Facility"),
    )
    if client and client.facility_id != facility.pk:
        raise ValueError("Client gehört nicht zur Facility")
    _validate_case_assignment(facility, case, client, is_anonymous)
    if case is not None:
        # The case instance stems from a read before this transaction. Lock it
        # person -> case (the gate above already holds the person row) and
        # re-check it under the lock: trash, anonymisation and a revoked person
        # end with the message of the case write contract. The event's person
        # stands in the lock condition, so a case that meanwhile belongs to
        # another person is refused instead of locking that person's row
        # outside the canonical order. Facility and person in the condition
        # also mean the assignment rules checked above hold for the locked row;
        # the event is attached to that row.
        from core.services.case.state_contract import (
            CASE_WRITE_GONE_MESSAGE,
            CASE_WRITE_REDACTED_MESSAGE,
            _locked_case,
        )

        case = _locked_case(
            case.pk,
            client.pk,
            facility.pk,
            redacted_message=CASE_WRITE_REDACTED_MESSAGE,
            gone_message=CASE_WRITE_GONE_MESSAGE,
            check_hold=False,
            # A closed case is refused below with the field-bound message of the
            # assignment rules (Refs #3202), so the form shows it at the case field.
            allow_closed=True,
        )
        # Refs #2533: recheck role/type visibility and OPEN on the locked row,
        # using the same whitelist as the form, picker and redisplay. Refs
        # #3202: access here, the closed case after the legal hold below.
        from core.services.events.case_assignment import CaseAssignmentError, accessible_cases

        if not accessible_cases(facility, user).filter(pk=case.pk).exists():
            raise CaseAssignmentError({"case": _("Der Fall ist nicht mehr verfügbar oder nicht zugänglich.")})
    if user is not None and not user_can_see_document_type(user, document_type):
        raise PermissionDenied(_("Diese Dokumentation darf von Ihrer Rolle nicht erstellt werden."))

    # A new standalone contact leaves the held person's record intact.
    if case is not None:
        from core.retention.legal_holds import assert_record_unheld

        assert_record_unheld(case)
        if case.status != Case.Status.OPEN:
            raise CaseAssignmentError({"case": _("Der Fall ist nicht mehr verfügbar oder nicht zugänglich.")})

    # The person rule comes from the stored type row. A type instance loaded
    # before this transaction can carry an old system type or stage; the
    # facility gate above keeps the stored values stable until commit
    # (configuration writes take the exclusive gate).
    document_type.refresh_from_db(fields=["system_type", "min_contact_stage", "default_billable"])
    billable = _new_contact_billable(facility.pk, document_type, is_billable)

    if client is None and not is_anonymous and not document_type.requires_person:
        is_anonymous = True

    _validate_contact_stage(document_type, client, is_anonymous)

    refuse_lost_values(submitted, document_type, user)
    data_json = _validate_data_json(document_type, data_json)

    event = Event(
        facility=facility,
        client=client,
        document_type=document_type,
        occurred_at=occurred_at,
        is_billable=billable,
        data_json=data_json,
        search_text=compute_event_search_text(data_json, document_type),
        is_anonymous=is_anonymous,
        created_by=user,
        case=case,
        idempotency_key=idempotency_key,
        idempotency_payload_hash=idempotency_payload_hash,
        created_via=created_via,
    )
    try:
        event.save()
    except IntegrityError as exc:
        # The database refuses a personless ban the checks above let through
        # (the type became a ban past the facility gate). Report it like the
        # service check so the form shows the message instead of an error page.
        if is_ban_person_violation(exc):
            raise ValidationError(
                _(
                    "Für diesen Dokumentationstyp muss eine Person ausgewählt werden, "
                    "da eine Mindest-Kontaktstufe vorausgesetzt wird."
                )
            ) from exc
        raise
    EventHistory.objects.create(
        event=event,
        changed_by=user,
        action=EventHistory.Action.CREATE,
        data_after={**data_json, BILLABLE_HISTORY_KEY: True} if event.is_billable else data_json,
        field_metadata=_snapshot_field_metadata(document_type),
    )
    # Refs #1917: Hausverbots-Revision in DERSELBEN Transaktion bumpen —
    # funktionslokaler Import (Zyklus: services.system importiert breit).
    from core.services.system.ban_revision import bump_ban_revision_for_event_change

    bump_ban_revision_for_event_change(facility, document_type, {}, data_json)
    log_activity(
        facility=facility,
        actor=user,
        verb=Activity.Verb.CREATED,
        target=event,
        action=Activity.Action.EVENT_CREATED,
    )
    audit_event(
        AuditLog.Action.EVENT_CREATE,
        user=user,
        facility=facility,
        target_obj=event,
        detail={"document_type": document_type.name, "is_anonymous": is_anonymous},
    )
    return event


# Inhalts- und Zustandsspalten, gegen die ein Bearbeiten-Formular seinen
# Stand festhaelt (Refs #2359) — ``attname``-Form, damit Instanz und
# ``values()`` dieselben Werte liefern. ``case_id`` steht bewusst NICHT darin:
# Zuordnen und Loesen (:func:`~core.services.case.cases.assign_event_to_case`,
# :func:`~core.services.case.cases.remove_event_from_case`) aendern nur diese
# Spalte, und das Formular zeigt sie nicht. Jede andere Aenderung, die
# ``updated_at`` anhebt (Bearbeitung, Papierkorb, Tilgung beim Anonymisieren),
# aendert eine der hier gelisteten Spalten und bleibt ein Konflikt.
EVENT_FORM_STATE_FIELDS = (
    "data_json",
    "search_text",
    "document_type_id",
    "client_id",
    "occurred_at",
    "is_billable",
    "is_anonymous",
    "is_deleted",
)


def _event_form_state_token_from_values(pk, values):
    payload = json.dumps(
        {field: values.get(field) for field in EVENT_FORM_STATE_FIELDS},
        sort_keys=True,
        default=str,
    )
    return salted_hmac("core.event.form_state", f"{pk}|{payload}", algorithm="sha256").hexdigest()


def event_form_state_token(event):
    """Fingerabdruck des Ereignisstands zum Renderzeitpunkt (Refs #2359).

    Muster ``workitem_form_state_token``: ein HMAC statt der Klartextwerte,
    damit das Formular keinen zweiten, manipulierbaren Satz Feldwerte
    mitschickt und der Wert nichts ueber den Inhalt verraet. Wer ihn
    faelscht, erreicht hoechstens, was ein Neuladen mit anschliessendem
    Speichern ohnehin erlaubt. Zu berechnen auf der unveraenderten, aus der
    Datenbank gelesenen Instanz.
    """
    values = {field: getattr(event, field) for field in EVENT_FORM_STATE_FIELDS}
    return _event_form_state_token_from_values(event.pk, values)


def _event_form_state_unchanged(event, expected_form_state):
    """``True``, wenn seit dem Rendern nur ``case``/``updated_at`` wechselten.

    Liest die Zeile unter Row-Lock (``check_version_conflict`` haelt ihn in
    derselben Transaktion bereits; ``select_for_update`` ist dann ein No-op).
    """
    if not expected_form_state or not isinstance(expected_form_state, str):
        return False
    current = Event._base_manager.select_for_update().filter(pk=event.pk).values(*EVENT_FORM_STATE_FIELDS).first()
    if current is None:
        return False
    return constant_time_compare(_event_form_state_token_from_values(event.pk, current), expected_form_state)


#: Deleted events have no restore path: deletion already wipes their content.
EVENT_EDIT_DELETED_MESSAGE = _("Dieses Ereignis wurde gelöscht — es kann nicht mehr bearbeitet werden.")


def lock_event_for_edit(event):
    """Person -> Ereignis sperren und den FRISCHEN Zustand beider pruefen (Refs #2359, #2378).

    Die Instanz stammt aus einem Lesevorgang vor der Sperre. Zwei Zustaende
    aendern sich dazwischen, ohne dass Versions-Token oder Fingerabdruck sie
    zuverlaessig anzeigen: der Widerruf der Person (Papierkorb hebt am
    Ereignis nichts an; die Tilgung leert ``data_json`` und generalisiert
    ``occurred_at`` — an einem bereits leeren, auf den Monatsersten datierten
    Ereignis aendert sie keine Spalte des Fingerabdrucks, hebt aber
    ``updated_at``) und — ohne Versions-Token — der Papierkorb des Ereignisses
    selbst. Deshalb wird beides VOR der Versionspruefung und unabhaengig vom
    Token geprueft.

    **Sperrfolge** ``core_client -> core_event`` (ADR-050 D5.5): die
    Personenzeile ueber das Art.-18-Gate (Meldung und Reihenfolge der
    uebrigen Schreibpfade), danach ihr Widerrufszustand auf der gesperrten
    Zeile (derselbe Helfer wie im Zustandsvertrag der Fallakte), zuletzt die
    Ereigniszeile mit der Person in der Bedingung. Den Fall sperrt die
    Bearbeitung nicht — sie liest und schreibt ihn nicht, und die
    Fallzuordnung darf sich parallel aendern (``EVENT_FORM_STATE_FIELDS``).
    Hat ein paralleles Zusammenfuehren das Ereignis inzwischen an eine andere
    Person gehaengt, deren Zeile wir nicht gesperrt haben: Abbruch statt
    Nachsperren (Muster ``lock_event_for_case_link``).

    **First lock of the operation** (Refs #2359): a caller that locks further
    rows of this event before the edit (the attachment pre-lock in
    ``update_event_with_attachments``) calls this helper FIRST. The pre-lock
    derives the person from ``event.client_id``; after a merge the instance
    still carries the old person there. If the pre-lock ran first, the
    operation would already hold the event when this helper locks the freshly
    read person — an edge event -> person against a concurrent case
    assignment (person -> case -> event). The helper therefore aligns the
    instance's binding with the locked person: every later lock finds person
    and event already held. A second call in the same transaction
    (``update_event``) reads the same binding and locks nothing new.
    """
    from core.retention.legal_holds import assert_record_unheld
    from core.services.case.state_contract import EVENT_WRITE_GONE_MESSAGE, _raise_if_clients_revoked
    from core.services.client.restriction import assert_processing_allowed

    lock_dynamic_protection(event.facility_id)
    binding = Event._base_manager.filter(pk=event.pk, facility_id=event.facility_id).values_list("client_id").first()
    if binding is None:
        raise ValidationError(EVENT_WRITE_GONE_MESSAGE)
    client_id = binding[0]
    assert_processing_allowed(client_id, lock=True)
    _raise_if_clients_revoked([client_id] if client_id is not None else [], event.facility_id)
    locked = (
        Event._base_manager.filter(pk=event.pk, facility_id=event.facility_id, client_id=client_id)
        .select_for_update()
        .only("is_deleted", "client", "case", "facility")
        .first()
    )
    if locked is None:
        raise ValidationError(EVENT_WRITE_GONE_MESSAGE)
    if locked.is_deleted:
        raise ValidationError(EVENT_EDIT_DELETED_MESSAGE)
    assert_record_unheld(locked)
    if event.client_id != client_id:
        event.client_id = client_id


@transaction.atomic
def update_event(
    event,
    user,
    data_json,
    expected_updated_at=None,
    require_version_token=False,
    expected_form_state=None,
    *,
    idempotency=None,
    is_billable=None,
    submitted=(),
    **kwargs,
):
    """Update an event + EventHistory(UPDATE).

    Refs #734: nutzt zentrale ``check_version_conflict`` statt eigenem
    ``str(updated_at)``-Vergleich.

    ``require_version_token`` (Refs #1338): wird 1:1 an
    ``check_version_conflict`` durchgereicht. ``EventUpdateView`` setzt es
    auf das Ergebnis von ``_wants_json_response`` — JSON-/Offline-Replay-
    Clients müssen dadurch einen Token mitschicken, während der klassische
    HTML-Formular-Pfad beim Default ``False`` bleibt (kein Verhaltensbruch).

    ``expected_form_state`` (Refs #2359): Fingerabdruck des Ereignisstands zum
    Renderzeitpunkt (:func:`event_form_state_token`). Weicht nur
    ``updated_at`` ab, weil parallel ausschliesslich die Fallzuordnung
    gesetzt oder geloest wurde, ist das kein Konflikt mit dem Formular: die
    Eingabe wird gespeichert, die parallele Zuordnung bleibt. Jede andere
    parallele Aenderung bleibt ein Konflikt; ein fehlender oder ungueltiger
    Versions-Token wird nie gerettet. Ohne Fingerabdruck (Default,
    JSON-/Offline-Replay) gilt der Versionsvertrag unveraendert.

    ``submitted`` (Refs #3352) lists the filled inputs of a device transfer. One
    without a field refuses the update, after the version check: the merge view
    needs the current server state first.

    Allowlist (Refs #1789): ``**kwargs`` stays in the signature, but the set
    of allowed fields is **empty**. ``update_event`` was the last of the four
    update services without a mass-assignment check (leftover from #1786):
    every passed field landed blindly in ``setattr``. No current caller passes
    kwargs — ``update_event_with_attachments`` passes only ``data_json``. A
    future update field must therefore be added to ``allowed`` deliberately
    instead of slipping through.
    """
    from core.services.security import check_version_conflict

    # The facility of the acting person comes first — before the first row
    # lock taken by ``lock_event_for_edit`` below.
    _assert_actor_in_facility(user, event.facility_id)
    # Art.-18-Gate (Refs #2045): Das Bearbeiten eines bestehenden Ereignisses
    # ist inhaltliche Aenderung. Der Guard liegt im Service und nicht nur in
    # ``EventUpdateView.dispatch``, weil derselbe Weg den Offline-Replay und
    # die Anhang-Aenderungen traegt. VOR dem Versions-Guard: die Rechtslage
    # gilt unabhaengig davon, ob das Formular aktuell war. Seit Refs #2359
    # zusammen mit dem Widerruf der Person und dem Papierkorb des Ereignisses,
    # beide frisch unter Sperre gelesen — die Fingerabdruck-Rettung unten gilt
    # damit nur fuer ein lebendes Ereignis einer lebenden Person.
    lock_event_for_edit(event)
    try:
        check_version_conflict(event, expected_updated_at, require_token=require_version_token)
    except ValidationError as exc:
        # Nur der echte Versions-Mismatch darf per Fingerabdruck aufgeloest
        # werden — fehlender oder ungueltiger Token bleiben Fehler.
        if exc.code != "version_conflict" or not _event_form_state_unchanged(event, expected_form_state):
            raise
    # Läuft ZUERST (Muster ``update_case``/``update_workitem``): die
    # Mass-Assignment-Prüfung darf weder vom Diff noch von der
    # ``data_json``-Validierung abhängen — ein abgewiesener Kwarg darf
    # keinen Teil-Write hinterlassen.
    if kwargs:
        key = next(iter(kwargs))
        raise ValueError(f"Feld '{key}' darf nicht aktualisiert werden.")

    previous_data, previous_billable = (
        Event.objects.for_facility(event.facility_id).values_list("data_json", "is_billable").get(pk=event.pk)
    )
    refuse_lost_values(submitted, event.document_type, user, stored_record=event)
    # A field restricted since the form was checked keeps its value (Refs #3386).
    data_json = keep_hidden_stored_values(event.document_type, user, data_json, previous_data)
    # An event never changes its type, so values of removed assignments stay (Refs #3029).
    data_json = _validate_data_json(event.document_type, data_json, old_data=previous_data, keep_unassigned=True)
    if not module_enabled(event.facility, "file_vault"):
        data_json.update({slug: marker for slug, marker in (previous_data or {}).items() if is_file_marker(marker)})
    # Refs #1958: Der Slug-Diff MUSS vor dem ``save()`` unten stehen — danach
    # traegt die DB-Zeile bereits den neuen Stand, und ``changed_fields`` bliebe
    # fuer immer leer (Threat-Model-Befund „Bearbeitung ohne Audit-Spur").
    # Gelesen wird der DB-Stand unter ``select_for_update`` (Default
    # ``lock=True``), nicht ``event.data_json``: zwischen Diff und Save passt
    # damit kein fremder Schreibvorgang, und Nicht-Formular-Aufrufer
    # (Offline-Replay) koennen die Instanz bereits mit der neuen Payload
    # anliefern.
    changed_slugs = changed_data_json_slugs(event, data_json)
    data_before = event.data_json.copy() if event.data_json else {}
    event.data_json = data_json
    event.search_text = compute_event_search_text(data_json, event.document_type)
    billable = _billable_override(event.facility_id, is_billable)
    update_fields = ["data_json", "search_text", "updated_at"]
    history_before, history_after = data_before, data_json
    if billable is not None and billable != previous_billable:
        event.is_billable = billable
        update_fields.append("is_billable")
        changed_slugs = sorted({*changed_slugs, "is_billable"})
        history_before = {**data_before, BILLABLE_HISTORY_KEY: previous_billable}
        history_after = {**data_json, BILLABLE_HISTORY_KEY: billable}
    # Refs #2359: nur die Spalten dieser Bearbeitung schreiben. Die Instanz
    # stammt aus einem Lesevorgang VOR der Sperre; ein voller ``save()`` setzte
    # eine dazwischen committete Fallzuordnung (oder ihr Loesen) still auf den
    # alten Stand zurueck. ``search_text`` muss in der Liste stehen, sonst
    # persistiert Django den neu berechneten Suchindex nicht (Muster
    # ``soft_delete_event``).
    event.save(update_fields=update_fields)
    EventHistory.objects.create(
        event=event,
        changed_by=user,
        action=EventHistory.Action.UPDATE,
        data_before=history_before,
        data_after=history_after,
        field_metadata=_snapshot_field_metadata(event.document_type),
        idempotency_key=idempotency.key if idempotency else None,
        idempotency_payload_hash=idempotency.payload_hashes[0] if idempotency else None,
    )
    # Refs #1917: Banner-relevantes Delta (aktiv/bis → Stratum 0, Grund →
    # Doc-Type-Stratum) in derselben Transaktion signalisieren.
    from core.services.system.ban_revision import bump_ban_revision_for_event_change

    bump_ban_revision_for_event_change(event.facility, event.document_type, data_before, data_json)
    # Refs #1958: Audit nur bei echtem Delta (Muster ``update_client`` /
    # ``update_case``) — ein Formular-Submit ohne Aenderung ist kein
    # rechenschaftspflichtiger Vorgang und wuerde das append-only Log mit
    # Leerzeilen fluten. Die ``EventHistory``-Zeile oben faellt dagegen
    # UNBEDINGT an: sie ist der fachliche Bearbeitungsverlauf (wer hat wann
    # gespeichert) und traegt mit ``data_before``/``data_after`` ohnehin den
    # vollstaendigen Stand; das AuditLog ist der minimierte
    # Rechenschaftsnachweis und fuehrt bewusst nur Feldnamen.
    #
    # Bewusst als LETZTER Schritt von ``update_event``: ``AuditLog.save()`` nimmt
    # den per-Einrichtung-Advisory-Lock der Hashkette, der erst beim Commit der
    # umgebenden Transaktion faellt (Refs #1345/#1956) — im View-Pfad also erst
    # nach ``apply_attachment_changes``, das im selben ``atomic`` folgt. Je
    # spaeter er genommen wird, desto kuerzer serialisiert er die uebrigen
    # audit-schreibenden Vorgaenge derselben Einrichtung. Der Virenscan der
    # Anhaenge liegt seit Refs #1956 als Staging VOR der Transaktion und damit
    # ausserhalb dieses Fensters.
    if changed_slugs:
        audit_event(
            AuditLog.Action.EVENT_UPDATE,
            user=user,
            facility=event.facility,
            target_obj=event,
            # Nur Slugs, nie Werte oder Freitexte (Datenminimierung im
            # append-only Log, Refs #1944).
            detail={"document_type": event.document_type.name, "changed_fields": changed_slugs},
        )
    return event


def decrypt_event_text_data(event):
    """Refs #1160: Klartext-``data_json`` eines Events fuer Form-Vorbelegung.

    Liefert ein ``{slug: wert}``-Dict, in dem File-Marker (legacy ``__file__``
    und Stufe-B ``__files__``) uebersprungen und alle uebrigen Werte via
    :func:`safe_decrypt` (Default ``""``) entschluesselt sind. Aus
    ``EventUpdateView.get``/``post`` herausgezogen — beide Stellen bauten
    bisher dieselbe Schleife (Duplikat, Refs #1160 R1b).
    """
    from core.services.file_vault import safe_decrypt

    result = {}
    for key, value in (event.data_json or {}).items():
        if isinstance(value, dict) and (value.get("__file__") or value.get("__files__")):
            continue
        result[key] = safe_decrypt(value, default="")
    return result


def merge_update_payload(event, merged, restricted_keys, document_type):
    """Refs #1160: Update-Payload um Felder ergaenzen, die das Formular nicht traegt.

    Aus ``EventUpdateView.post`` herausgezogen (R1b). Mutiert ``merged`` in-place
    und liefert es zurueck:

    - **Restricted-Felder** (vom User nicht sichtbar, vorher per
      ``remove_restricted_fields`` aus dem Form entfernt) werden mit ihrem
      Original-Wert aus ``event.data_json`` wieder eingesetzt — sonst wuerde der
      Update sie loeschen.
    - **FILE-Felder** behalten ihren bestehenden Marker (beide Formate), damit
      ``apply_attachment_changes`` ihn anschliessend anpassen kann.
    """
    from core.services.dynamic_data import preserve_inactive_values

    event_data = event.data_json or {}
    retained = preserve_inactive_values(document_type, merged, event_data)
    merged.clear()
    merged.update(retained)

    # Re-insert restricted fields with original values
    for key in restricted_keys:
        if key in event_data:
            merged[key] = event_data[key]

    # Für FILE-Felder: bestehenden Marker (beide Formate) erstmal beibehalten —
    # apply_attachment_changes passt ihn anschliessend an.
    field_templates = build_field_template_lookup(document_type)
    for slug, ft in field_templates.items():
        if ft.field_type == FieldTemplate.FieldType.FILE:
            existing_marker = event_data.get(slug)
            if isinstance(existing_marker, dict) and (
                existing_marker.get("__file__") or existing_marker.get("__files__")
            ):
                merged[slug] = existing_marker
    return merged


#: Meldung des Legal-Hold-Gates am manuellen Loeschpfad (ADR-050 M-9).
LEGAL_HOLD_BLOCKS_DELETE_MESSAGE = _(
    "Für dieses Ereignis besteht eine Aufbewahrungssperre (Legal Hold) — "
    "es kann nicht gelöscht werden, solange die Sperre gilt."
)


def _lock_client_row(client_id):
    """Sperrt die Personenzeile — erste Stufe der kanonischen Ordnung (ADR-050 D2).

    Zuvor entstand diese Sperre nur als **Nebenwirkung** von
    ``assert_processing_allowed(lock=True)``. Der gepruefte Vier-Augen-Weg
    laeuft aber im benannten Loeschworkflow-Kontext, in dem das Art.-18-Gate
    sofort zurueckkehrt — Art. 17 gilt waehrend einer Art.-18-Einschraenkung
    weiter. Mit dem Gate entfiel dort auch die Sperre, und der
    Koordinationspunkt gegen einen parallelen Personen-Hold fehlte
    ausgerechnet im gepruefen Loeschweg.

    Sie wird deshalb hier eigenstaendig genommen: der Loeschpfad braucht sie als
    Koordinationspunkt, unabhaengig davon, ob das Art.-18-Gate greift. Doppeltes
    Sperren derselben Zeile in derselben Transaktion ist folgenlos.

    ``client_id`` ist ``None`` bei personenlosen (anonymen) Ereignissen — dort
    gibt es keine Personenzeile und nichts zu koordinieren.
    """
    if client_id is None:
        return
    Client.objects.filter(pk=client_id).select_for_update().only("pk").first()


def _lock_event_row(event, facility_id=None):
    """Sperrt die Ereigniszeile — der Koordinationspunkt aus ADR-050 D2.

    Muss VOR der Hold-Lesung stehen (Cross-Review Finding 3). Ohne sie war die
    M-9-Pruefung gegenueber einer konkurrierenden Hold-Anlage TOCTOU-anfaellig:
    ``assert_processing_allowed(lock=True)`` sperrt nur die **Client**-Zeile,
    und die Sperre auf der Ereigniszeile entstand erst beim spaeteren
    ``event.save()``. Dazwischen konnte eine Hold-Transaktion dieselbe Zeile
    sperren, ihren Hold committen — und vom Loeschvorgang ueberholt werden, der
    den Hold nie gesehen hat. ``transaction.atomic()`` allein schliesst dieses
    Rennen nicht, weil ``READ COMMITTED`` jede Anweisung neu liest.

    Es ist dieselbe Zeile, die ``create_hold_for_target`` und der
    EventHistory-Sweep sperren; damit ist das Rennen in beide Richtungen
    definiert entschieden. Kanonische Ordnung: ``core_client`` (Art.-18-Gate)
    -> ``core_event`` -> Hold-Lesung.
    """
    facility_id = event.facility_id if facility_id is None else facility_id
    return (
        Event.objects.for_facility(facility_id)
        .select_for_update()
        .filter(pk=event.pk)
        .values_list("pk", "client_id")
        .first()
    )


#: Meldung, wenn ein paralleler Merge das Ereignis waehrend der Sperrwartezeit
#: an eine andere Person gehaengt hat (ADR-050 D2).
CLIENT_BINDING_CHANGED_MESSAGE = _(
    "Die Personenzuordnung dieses Ereignisses wurde zwischenzeitlich geändert — "
    "bitte erneut öffnen und die Löschung wiederholen."
)


def _assert_current_client_binding(event):
    """Revalidiert den Event->Client-Bezug NACH der Ereignissperre — und liefert
    die unter der Sperre gelesene Bindung ``(client_id, case_id)`` zurueck.

    Der Aufrufer haelt das Ereignis womoeglich seit Minuten im Speicher (der
    gepruefte Vier-Augen-Weg laedt es ungesperrt), und die Client-Sperre oben
    galt genau diesem — moeglicherweise veralteten — Bezug. Gewinnt parallel
    ein Merge und haengt das Ereignis an eine andere Person
    (``services/client/merge.py``), dann haette der Loeschvorgang die Zeile der
    NEUEN Person nie gesperrt und ihren Hold nie gesehen.

    Bewusst **Abbruch statt Nachsperren**: die neue Personenzeile jetzt noch zu
    sperren, waere eine Sperr-Inversion (``Client`` steht in der kanonischen
    Ordnung vor ``Event``, und das Ereignis ist bereits gesperrt) — genau der
    ABBA-Zyklus, den ADR-050 D5.5 ausschliesst. Der Vorgang bricht deshalb
    sauber ab und ist wiederholbar; beim naechsten Versuch liest der Aufrufer
    den neuen Bezug und sperrt in der richtigen Reihenfolge.

    Die **Fall**-Zuordnung kommt aus derselben Lesung (Refs #2197):
    sie wird nicht revalidiert, sondern schlicht
    zurueckgegeben — der Hold-Check braucht den Stand der gesperrten Zeile,
    nicht den der Instanz. Anders als beim Personenbezug ist ein Wechsel hier
    **kein** Abbruchgrund: der Fall haengt an derselben Person, deren Zeile
    bereits gesperrt ist, und genau diese Zeile nimmt auch die Fall-Hold-Anlage
    als erste Stufe (``legal_holds._lock_case_and_check_history``). Es fehlt
    also keine Sperre — nur der aktuelle Wert. EINE Lesung statt zweier: der
    Personenbezug muss ohnehin frisch geprueft werden.

    Ist die Zeile verschwunden (theoretisch — Ereignisse werden nie hart
    geloescht), verhaelt sich die Pruefung wie bisher: ``client_id`` gilt als
    ``None`` und ein gesetzter Bezug bricht ab.
    """
    # Refs #918
    # Share the post-lock state read with the review cleanup path
    # so deleting an unmarked event retains the existing query budget.
    binding = Event.objects.filter(pk=event.pk).values_list("client_id", "case_id", "is_deleted").first()
    if binding is not None and binding[2]:
        raise ValidationError(_("Dieses Ereignis liegt bereits im Papierkorb."), code="event_already_deleted")
    current_client_id = binding[0] if binding is not None else None
    if current_client_id != event.client_id:
        raise ValidationError(CLIENT_BINDING_CHANGED_MESSAGE)
    return binding[:2] if binding is not None else (None, None)


def _assert_no_active_hold(event, *, client_id, case_id):
    """M-9 (ADR-050 D2): Der manuelle Loeschpfad prueft den Hold — bisher gar nicht.

    ``soft_delete_event`` leerte Payload und Anhaenge unmittelbar; **nur** die
    Retention-Query schloss gehaltene Ereignisse aus. Ein Hold sichert
    Beweismittel; ein Loeschweg, der ihn nicht kennt, ist die Hintertuer um
    genau diese Sicherung (Spoliation, Muster Refs #1066).

    Fail-loud statt stillem Ueberspringen: der manuelle Pfad hat eine
    handelnde Person und eine Meldungs-Flaeche — sie muss erfahren, warum
    nichts passiert ist.

    Der Hold auf die **Person** zaehlt mit (Refs #1376, I10): er schuetzt
    deren Ereignisse schon im Retention-Pfad, und ein manueller Klick darf
    nicht mehr duerfen als der Cron.

    Der Hold auf den **Fall** ebenso (Refs #2197): seit Refs #2122 haelt ihn
    ``retention/enforcement.py::_lock_event_and_recheck_hold`` unter der
    Sperre an, und dessen Kommentar benannte diese Funktion bereits als die
    Schwester, der der Zweig fehlte. Solange er fehlte, war derselbe Satz von
    oben gebrochen: der Cron stellte das Ereignis eines gehaltenen Falls
    zurueck, der Klick leerte es — inklusive der **physischen** Loeschung
    seiner Anhaenge (``delete_attachments_for``), die kein Papierkorb
    zurueckholt. Der Rahmen waere stehen geblieben, sein Inhalt nicht.

    Die drei Zweige sind bewusst getrennte Abfragen und keine
    ODER-Verkettung: sie lesen drei verschiedene Ziel-Typen, und jede von
    ihnen faellt fuer sich aus (ein falloses oder personenloses Ereignis
    ueberspringt ihre Zeile).

    ``client_id`` und ``case_id`` sind **Pflichtargumente** und kommen aus der
    unter der Sperre gelesenen Zeile (``_assert_current_client_binding``), nicht
    aus ``event``. Die uebergebene Instanz
    stammt womoeglich aus einem aelteren Lesevorgang: wurde das Ereignis
    inzwischen einem gehaltenen Fall DERSELBEN Person zugeordnet
    (``services/case/cases.py::assign_event_to_case`` — regulaerer Service, kein
    Bypass), traegt sie noch die alte, fallslose Zuordnung. Der Guard haette den
    Fall-Hold nie gesehen und die Nutzdaten samt Anhaengen unwiederbringlich
    geleert — waehrend ``update_fields`` die Fallzuordnung nicht einmal
    zurueckschreibt, das geleerte Ereignis also am gehaltenen Fall haengen
    bliebe. Ein Pflichtargument statt eines Defaults, damit ein kuenftiger
    Aufrufer die Lesung nicht stillschweigend ueberspringen kann. Dieselbe
    Disziplin haelt der Sweep seit Refs #2197 (``retention/eventhistory.py``).
    """
    from core.retention.legal_holds import event_has_active_hold

    if event_has_active_hold(event, client_id=client_id, case_id=case_id):
        raise ValidationError(LEGAL_HOLD_BLOCKS_DELETE_MESSAGE)


@transaction.atomic
def soft_delete_event(event, user, *, source=None, rows_locked=False):
    """Soft-Delete + EventHistory(DELETE) + AuditLog.

    Art.-18-Gate (Refs #2045) — jetzt IM Service statt ungesperrt
    in der View davor: der Service ist direkt aufrufbar, und ein View-Check vor
    einem atomaren Service ist ein TOCTOU-Fenster. Die Sperre auf der
    Client-Zeile haelt hier bis zum Commit.

    Der GEPRUEFTE Vier-Augen-Weg (``approve_event_deletion``) ruft denselben
    Service und oeffnet dafuer den benannten Loeschworkflow-Kontext — Art. 17
    gilt waehrend der Einschraenkung weiter. Blockiert bleibt die
    Einzelentscheidung ohne zweite Person. Der Strichlisten-Undo passiert das
    Gate ohne Kontext, weil seine Ereignisse anonym sind (``client`` ist
    ``None``) und damit nie einen Personenbezug tragen.

    ``rows_locked`` is only for the four-eyes approval: it has already locked
    the person row of ``event.client_id`` and the event row in this
    transaction (with the same two helpers, before the request row), so they
    are not locked a second time here. Every other caller leaves it unset and
    gets both locks as before.
    """
    from core.services.client.restriction import assert_processing_allowed

    # Refuse a plainly foreign event before taking either row lock. The
    # facility value is already present on the supplied instance, so this is
    # an in-memory guard rather than an additional read.
    _assert_actor_in_facility(user, event.facility_id)
    # The processing gate is mandatory for every caller. The approved
    # four-eyes workflow bypasses it through its private context, not through
    # the rows_locked flag.
    assert_processing_allowed(event.client_id, lock=True)
    # Order matters (ADR-050 D2): lock the person row, then the event row,
    # THEN read the hold — otherwise a window stays open between the read and
    # its effect.
    if not rows_locked:
        original_client_id = event.client_id
        _lock_client_row(original_client_id)
        locked_binding = _lock_event_row(event)
        if locked_binding is None:
            raise ValidationError(_EVENT_OTHER_FACILITY_MESSAGE)
        if locked_binding[1] != original_client_id:
            raise ValidationError(CLIENT_BINDING_CHANGED_MESSAGE)
    else:
        # The approval path already locked and freshly read this row in its
        # facility-scoped workflow; comparing the instance is sufficient and
        # avoids acquiring a second lock or issuing another query here.
        if event.facility_id != user.facility_id:
            raise ValidationError(_EVENT_OTHER_FACILITY_MESSAGE)
    # Refs #2197: die Bindung kommt aus der gesperrten
    # Zeile, nicht aus der womoeglich veralteten Instanz — sonst prueft der
    # Hold-Guard eine Fallzuordnung von vorhin.
    current_client_id, current_case_id = _assert_current_client_binding(event)
    _assert_no_active_hold(event, client_id=current_client_id, case_id=current_case_id)
    history_payload = build_redacted_delete_history(event)
    # Refs #1917: VOR dem Wipe bumpen — nur ein aktiver Ban erzeugt ein
    # Existenz-Delta; das Löschen eines schlafenden Hausverbots bleibt für
    # alle Rollen unbeobachtbar (Seitenkanal-Auflage).
    from core.services.system.ban_revision import bump_ban_revision_for_event_change

    bump_ban_revision_for_event_change(event.facility, event.document_type, event.data_json, {})
    event.is_deleted = True
    # Refs #2157: Zeitpunkt UND Ausloeser des Papierkorb-Eintrags. ``user`` ist
    # hier immer die Person, die die Loeschentscheidung traegt — beim gepruef-
    # ten Vier-Augen-Weg der Reviewer (``approve_deletion``), beim Strichlisten-
    # Undo die zuruecknehmende Person, sonst die loeschende Fachkraft. Der
    # Systempfad (Aufbewahrungslauf) laeuft hier bewusst vorbei und stempelt
    # ``deleted_by=None`` (``retention/enforcement.py``).
    event.deleted_at = timezone.now()
    event.deleted_by = user
    event.data_json = {}
    # ``update_fields`` statt eines vollen ``save()``: die Instanz stammt
    # womoeglich aus einem aelteren Lesevorgang, und ein Voll-Save schriebe
    # jedes Feld daraus zurueck — inklusive eines ``client_id``, den ein
    # paralleler Merge inzwischen geaendert hat. ``search_text`` MUSS in der
    # Liste stehen, sonst persistiert Django den vom ``pre_save``-Signal
    # berechneten Leerwert nicht und der Klartext-PII bliebe im Suchindex
    # stehen (Refs #1092) — dieselbe Liste wie im Retention-Loeschpfad.
    event.save(update_fields=["is_deleted", "deleted_at", "deleted_by", "data_json", "search_text", "updated_at"])
    # Update anonymous monthly counts before the irreversible file cleanup.
    from core.services.dashboard.snapshot import carry_deleted_event

    # Refs #2925: a tally undo corrects a miscount rather than erasing a real contact.
    carry_deleted_event(event.facility, event, preserve_contribution=source != "tally_undo")
    # Refs #3029: a later step or the commit can still fail and bring the rows back.
    delete_attachments_for(event, defer_file_unlink=True)
    EventHistory.objects.create(
        event=event,
        changed_by=user,
        action=EventHistory.Action.DELETE,
        data_before=history_payload,
        field_metadata=_snapshot_field_metadata(event.document_type),
    )
    audit_detail = {
        "document_type": event.document_type.name,
        # L13 (Refs #1375): neutrale client_id statt Klartext-Pseudonym —
        # Data-Min-Residuum, konsistent zum gehärteten Client-Löschpfad
        # (Refs #1093). Das append-only-AuditLog konserviert das Pseudonym
        # sonst dauerhaft, obwohl der Löschzweck es nicht braucht.
        "client_id": (str(event.client_id) if event.client_id else None),
        "occurred_at": str(event.occurred_at),
    }
    if source is not None:
        audit_detail["source"] = source
    audit_event(
        AuditLog.Action.DELETE,
        user=user,
        facility=event.facility,
        target_obj=event,
        detail=audit_detail,
    )
    log_activity(
        facility=event.facility,
        actor=user,
        verb=Activity.Verb.DELETED,
        target=event,
        action=Activity.Action.EVENT_DELETED,
    )
