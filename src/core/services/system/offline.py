"""Serialization of client data for the offline-read-cache (Refs #574, #572).

The bundle is a *derivative* of the server-side state: it is built by running
the same ``visible_to(user)`` and ``user_can_see_field`` gates that the online
views apply, so an offline cache can never leak data the user would not see
online. Field-level sensitivity is respected by dropping restricted keys from
the ``data_fields`` dict before the payload leaves the server. Cases are
gated the same way (Refs #1355, #1735): non-staff receive no cases and no case
reference on events, because online the case list, the case detail, the
person record and the event views show cases to staff and above only.

The bundle is intentionally small — metadata + visible field values — so that
the Dexie-encrypted payload in the browser stays below a few hundred kB per
client even for heavy users.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db.models import Max, Q
from django.http import Http404
from django.utils import timezone

from core import nav
from core.models import Client, DocumentType, Event, FieldTemplate, LegalHold, SavedListFilter, User, WorkItem
from core.modules import facility_features, module_enabled
from core.packages.catalog import translate_standard_field_label
from core.retention.legal_holds import active_hold_case_ids, active_hold_client_ids, active_legal_holds
from core.services.account_labels import account_label
from core.services.compliance import allowed_sensitivities_for_user, user_can_see_document_type, user_can_see_field
from core.services.config import iter_fields_in_block_order
from core.services.dynamic_data import is_file_marker, orphan_gating_sensitivity, resolve_orphan_field_templates
from core.services.file_vault import safe_decrypt
from core.services.targets import TARGET_CASE, TARGET_EVENT, target_q
from core.services.workitem_visibility import workitems_for_read
from core.utils.formatting import isoformat_or_none, minute_time_or_none

# Include at most this many events per client, or all events within the
# lookback window — whichever is smaller. Caps the offline bundle size.
MAX_EVENTS_PER_BUNDLE = 50
LOOKBACK_DAYS = 90

# Time the client may render the offline bundle before forcing a re-sync.
BUNDLE_TTL_SECONDS = 48 * 3600

# Schema version embedded in the bundle. Increment whenever the bundle layout
# changes in a non-backwards-compatible way so the client can purge stale
# caches after an app upgrade. Keep this in sync with offline-db.js.
# Version 4 invalidates older bundles that included case details for assistants.
BUNDLE_SCHEMA_VERSION = 5

# Refs #1518 (#1499): eigene Schema-Version fuer das personenlose Facility-Meta-
# Bundle. Bewusst UNABHAENGIG von ``BUNDLE_SCHEMA_VERSION`` — Klient- und
# Facility-Bundle evolvieren getrennt, ein Layout-Wechsel im einen darf den
# Cache des anderen nicht invalidieren.
# v1->v2 (#1912): enger, policy-abgeleiteter Tally-Snapshot samt bestaetigtem
# Serverstand und autoritativem Live-Fenster. Alt-v1 wird im Offline-Store
# fail-closed verworfen.
FACILITY_BUNDLE_SCHEMA_VERSION = 2


def _serialize_field_template(field_template) -> dict[str, Any]:
    return {
        "slug": field_template.slug,
        "name": field_template.name,
        "field_type": field_template.field_type,
        "sensitivity": field_template.sensitivity or "",
        "is_encrypted": field_template.is_encrypted,
        "show_in_read_views": field_template.show_in_read_views,
        # Refs #1111: Render-Metadaten, damit der Offline-Viewer ein
        # Edit-Formular OHNE Serverkontakt aufbauen kann — Pflichtfeld-Marker,
        # Hilfetext und (für SELECT/MULTI_SELECT) die auswählbaren Optionen als
        # ``value``/``label``-Paare. Es verlässt nur Schema (keine PII): die
        # Werte selbst bleiben in ``_visible_data_fields`` sensitivity-gefiltert.
        "is_required": field_template.is_required,
        "min_value": field_template.min_value,
        "max_value": field_template.max_value,
        "stopwatch_enabled": field_template.stopwatch_enabled,
        "help_text": field_template.help_text or "",
        "options": [{"value": value, "label": label} for value, label in field_template.choices],
    }


def _serialize_document_type(user, doc_type) -> dict[str, Any]:
    file_vault_enabled = "file_vault" in getattr(user, "facility_features", ("file_vault",))
    return {
        "pk": str(doc_type.pk),
        "name": doc_type.name,
        # Refs #1397: Der Offline-Create-Dropdown bietet nur AKTIVE Typen an
        # (wie EventMetaForm); inaktiv-referenzierte Typen bleiben im Bundle
        # nur zum Rendern bestehender Events.
        "is_active": doc_type.is_active,
        "default_billable": doc_type.default_billable,
        "sensitivity": doc_type.sensitivity,
        # Refs #1518 (#1499): Mindest-Kontaktstufe (leer = keine) fuer den
        # weichen Picker-Vorfilter der Offline-Create-Shell — Typen mit einer
        # Mindeststufe sind „ohne Person" (anonym) nicht waehlbar. Der harte
        # Server-Validator bleibt beim Replay die letzte Instanz. ``None`` wird
        # wie icon/color zu "" normalisiert (JSON-clean, JS-falsy).
        "min_contact_stage": doc_type.min_contact_stage or "",
        "icon": doc_type.icon or "",
        "color": doc_type.color or "",
        # Refs #1111: Nur Felder serialisieren, deren Wert der Nutzer per
        # Sensitivity sehen/bearbeiten darf — dieselbe Grenze wie die
        # Wert-Filterung in ``_visible_data_fields``. So verlässt kein
        # zusätzliches Schema (Optionen/Hilfetext) für gesperrte Felder den
        # Server und der Offline-Editor rendert nur editierbare Felder.
        # #1713: Reihenfolge = globale Block-Sequenz (gruppierte Felder innerhalb
        # ihres Gruppenblocks, freie Felder an ihrer Blockposition), damit der
        # Offline-Viewer dieselbe Feldordnung zeigt wie das Online-Formular
        # (``grouped_fields`` flach ausgerollt) — ein flaches ``order_by(
        # "sort_order")`` würde gruppierte Felder unter neuer Semantik scrambeln.
        "fields": [
            _serialize_field_template(dtf.field_template)
            for dtf in iter_fields_in_block_order(doc_type)
            if dtf.field_template.is_active
            and (file_vault_enabled or dtf.field_template.field_type != FieldTemplate.FieldType.FILE)
            and user_can_see_field(user, doc_type.sensitivity, dtf.field_template.sensitivity or "")
        ],
    }


def _field_gate_sensitivity(field_templates, orphan_templates, slug) -> str:
    """Effektive Gate-Sensitivity eines Slugs (Refs #1891, Extraktion).

    SICHERHEITSBEFUND (Refs #1725): verwaiste Slugs (Wert in ``data_json``,
    aber nicht mehr am Typ) werden facility-weit aufgelöst und bei fehlendem
    Template konservativ HIGH gegatet — sonst fiele ihre Sensitivity auf
    ``""`` (=NORMAL) und ein einst als elevated/high eingestufter Wert
    landete lesbar in IndexedDB.
    """
    ft = field_templates.get(slug)
    if ft is not None:
        return ft.sensitivity or ""
    return orphan_gating_sensitivity(orphan_templates.get(slug))


def _offline_field_value(value: Any) -> Any:
    """Die drei sich ausschließenden Wert-Transformationen (Refs #1891).

    Läuft NUR für Werte, die das Sensitivity-Gate bereits passiert haben —
    insbesondere wird ``safe_decrypt`` nie für gestrippte Felder aufgerufen
    (gepinnt in ``TestVisibleDataFieldsGateMatrix``).

    - Attachment markers are metadata (filename, content-type) — keep them
      so the offline UI can indicate "Datei vorhanden", but never ship the
      file bytes offline. Refs #786 (C-18): Stage-B-Multifile (``__files__``)
      wird genauso minimiert wie Stage-A — nur "Datei vorhanden" + Anzahl,
      KEINE internen Attachment-IDs oder Sortier-Indizes.
    - Encrypted fields (AES at rest on the server) are unusable offline
      without the Fernet key. Decrypt here so the browser bundle is
      readable — the bundle itself is re-encrypted client-side via
      crypto_session before being written to IndexedDB.
    """
    if not isinstance(value, dict):
        return value
    if value.get("__file__"):
        return {"__file__": True, "name": value.get("name", "")}
    if value.get("__files__"):
        return {"__files__": True, "count": _multifile_entry_count(value.get("entries") or [])}
    if value.get("__encrypted__"):
        return safe_decrypt(value)
    return value


def _multifile_entry_count(entries) -> int:
    """Zählt nur valide Einträge (dict mit ``id``) eines Multifile-Markers."""
    return sum(1 for e in entries if isinstance(e, dict) and e.get("id"))


class _BundleFields:
    """Field descriptions of one bundle, read once instead of per record (Refs #3367).

    Type assignments are read once per documentation type. The facility's
    templates for every stored slug of the bundle's records come in one query,
    limited to the bundle's facility. :meth:`templates` answers only for that
    facility and those slugs; any other request returns ``None`` and the caller
    reads the database as before.
    """

    def __init__(self, facility, records):
        self.facility_id = facility.pk
        self._slugs = frozenset(slug for record in records for slug in (record.data_json or {}))
        self._templates = (
            list(FieldTemplate.objects.for_facility(facility).filter(slug__in=self._slugs)) if self._slugs else []
        )
        self._assigned: dict[Any, dict[str, FieldTemplate]] = {}

    def assigned(self, doc_type) -> dict[str, FieldTemplate]:
        if doc_type.pk not in self._assigned:
            self._assigned[doc_type.pk] = _assigned_field_templates(doc_type)
        return self._assigned[doc_type.pk]

    def templates(self, facility_id, slugs) -> dict[str, FieldTemplate] | None:
        wanted = set(slugs)
        if facility_id != self.facility_id or not wanted <= self._slugs:
            return None
        return {field.slug: field for field in self._templates if field.slug in wanted}


def _assigned_field_templates(doc_type) -> dict[str, FieldTemplate]:
    return {dtf.field_template.slug: dtf.field_template for dtf in doc_type.fields.select_related("field_template")}


def _visible_data_fields(user, event, fields: _BundleFields | None = None) -> dict[str, Any]:
    """Return the event's data_json restricted to fields the user may see.

    Refs #1891: Gate-Prädikat (``_field_gate_sensitivity`` +
    ``user_can_see_field``) und Wert-Transformation (``_offline_field_value``)
    sind getrennt — das Gate entscheidet VOR jeder Transformation, ob ein
    Wert das Bundle überhaupt verlassen darf (Leak-Grenze der Offline-Bundles).
    """
    if not event.data_json or event.document_type is None or not user_can_see_document_type(user, event.document_type):
        return {}
    doc_type = event.document_type
    # Map slug → FieldTemplate so we can look up per-field sensitivity.
    field_templates = fields.assigned(doc_type) if fields is not None else _assigned_field_templates(doc_type)
    # Refs #1725: Auflösung der verwaisten Slugs — gleiche Auflösung wie
    # ``build_event_detail_context`` und der Konflikt-Diff (Details am
    # Gate-Helfer ``_field_gate_sensitivity``).
    orphan_slugs = [slug for slug in event.data_json if slug not in field_templates]
    orphan_templates = fields.templates(doc_type.facility_id, orphan_slugs) if fields is not None else None
    if orphan_templates is None:
        orphan_templates = resolve_orphan_field_templates(doc_type, orphan_slugs)
    result: dict[str, Any] = {}
    file_vault_enabled = "file_vault" in getattr(user, "facility_features", ("file_vault",))
    for slug, value in event.data_json.items():
        if not file_vault_enabled and is_file_marker(value):
            continue
        field_sensitivity = _field_gate_sensitivity(field_templates, orphan_templates, slug)
        if not user_can_see_field(user, doc_type.sensitivity, field_sensitivity):
            continue
        result[slug] = _offline_field_value(value)
    return result


def _hidden_read_slugs(user, owner, fields: _BundleFields | None = None) -> list[str]:
    """Keep hidden and orphaned values editable without a read-view fallback."""
    if not owner.data_json or owner.document_type is None or not user_can_see_document_type(user, owner.document_type):
        return []
    templates = fields.templates(owner.facility_id, owner.data_json) if fields is not None else None
    candidates = (
        FieldTemplate.objects.for_facility(owner.facility_id).filter(
            slug__in=owner.data_json or {}, show_in_read_views=False
        )
        if templates is None
        else [field for field in templates.values() if not field.show_in_read_views]
    )
    return [
        field.slug
        for field in candidates
        if user_can_see_field(user, owner.document_type.sensitivity, field.sensitivity)
    ]


def _serialize_event(user, event, *, held=False, features=None, fields: _BundleFields | None = None) -> dict[str, Any]:
    if features is None:
        features = facility_features(event.facility)
    # Online only staff and above see an event's case (event detail and event
    # list); an episode is a phase of a case and follows the same rule.
    can_view_case_links = getattr(user, "is_staff_or_above", False)
    can_view_goals = getattr(user, "is_staff_or_above", False) and "goals" in features
    return {
        "pk": str(event.pk),
        "occurred_at": event.occurred_at.isoformat(),
        # Recording time: breaks ties between contacts that share a minute, so
        # the offline view lists them in the order they were entered.
        "created_at": event.created_at.isoformat(),
        # Optimistic-Lock-Token (Refs #1109, F-07): Der Offline-Replay schickt
        # diesen Wert als ``expected_updated_at`` zurück, damit der
        # serverseitige Konflikt-Check (``check_version_conflict``) auch für
        # offline entstandene Edits greift. Ohne ihn bliebe der Token leer und
        # der Check würde übersprungen → stilles Last-Write-Wins.
        "updated_at": isoformat_or_none(event.updated_at),
        "document_type_pk": str(event.document_type_id),
        "document_type_name": event.document_type.name,
        "created_by_display": account_label(event.created_by, event.facility_id)[1] or "",
        "case_pk": str(event.case_id) if event.case_id and can_view_case_links and "cases" in features else None,
        "episode_pk": (
            str(event.episode_id) if event.episode_id and can_view_case_links and "episodes" in features else None
        ),
        "goal_pk": str(event.goal_id) if event.goal_id and can_view_goals else None,
        "milestone_pk": str(event.milestone_id) if event.milestone_id and can_view_goals else None,
        "is_anonymous": event.is_anonymous,
        "data_fields": _visible_data_fields(user, event, fields),
        "hidden_read_slugs": _hidden_read_slugs(user, event, fields),
        # Refs #1111: Spiegelt die Edit-Berechtigung aus ``EventUpdateView``
        # (Staff+ darf alles, Assistant nur eigene Events) in den Snapshot, damit
        # der Offline-Viewer die Edit-Affordanz nur dort zeigt, wo der Replay
        # auch durchginge — sonst stranden Assistant-Edits in einem 403.
        "active_legal_hold": held,
        "can_edit": bool(
            not held
            and (
                getattr(user, "is_staff_or_above", False)
                or (event.created_by_id is not None and event.created_by_id == getattr(user, "pk", None))
            )
        ),
    }


def _serialize_case(user, case, *, held, fields: _BundleFields | None = None) -> dict[str, Any]:
    is_staff_or_above = getattr(user, "is_staff_or_above", False)
    return {
        "pk": str(case.pk),
        "title": case.title,
        "hidden_read_slugs": _hidden_read_slugs(user, case, fields) if is_staff_or_above else [],
        "data_fields": _visible_data_fields(user, case, fields) if is_staff_or_above else {},
        "status": case.status,
        "active_legal_hold": held,
        "status_display": case.get_status_display(),
        "created_at": case.created_at.isoformat(),
        "closed_at": isoformat_or_none(case.closed_at),
        "lead_user_display": account_label(case.lead_user, case.facility_id)[1] or "",
    }


def _serialize_workitem(user, workitem, *, held) -> dict[str, Any]:
    # Refs #1398: ``can_edit`` spiegelt die Online-Mutations-Policy — der
    # Edit-View ist ``StaffRequired`` UND ``can_user_mutate_workitem``
    # (Lead/Admin, Ersteller:in, Zugewiesene:r oder unzugewiesene Teamaufgabe).
    # Assistenz kann WorkItems nicht mutieren. Funktions-lokaler Import
    # vermeidet einen Service→View-Import-Zirkel.
    from core.views.workitems import can_user_mutate_workitem

    # A legal hold on the person blocks status changes as well as edits.
    can_change_status = bool(not held and can_user_mutate_workitem(user, workitem))
    return {
        "pk": str(workitem.pk),
        "title": workitem.title,
        "status": workitem.status,
        "priority": workitem.priority,
        "item_type": workitem.item_type,
        "due_date": isoformat_or_none(workitem.due_date),
        "due_time": minute_time_or_none(workitem.due_time),
        "completed_at": isoformat_or_none(workitem.completed_at),
        "created_at": workitem.created_at.isoformat(),
        # Refs #1398: Offline-Edit-Metadaten — Konflikt-Token (updated_at, wie
        # Events F-07) + die restlichen editierbaren WorkItemForm-Felder.
        "updated_at": isoformat_or_none(workitem.updated_at),
        "remind_at": isoformat_or_none(workitem.remind_at),
        "recurrence": workitem.recurrence,
        "assigned_to_pk": str(workitem.assigned_to_id) if workitem.assigned_to_id else None,
        # The offline filter by account finds only assignees the facility may name (Refs #3316).
        "assigned_to_visible": account_label(workitem.assigned_to, workitem.facility_id)[0] == "value",
        "can_edit": bool(getattr(user, "is_staff_or_above", False) and can_change_status),
        "can_change_status": can_change_status,
        "active_legal_hold": held,
    }


def _serialize_assignable_users(facility) -> list[dict[str, Any]]:
    # Refs #1398: dieselbe Menge wie das ``WorkItemForm.assigned_to``-Queryset —
    # aktive Facility-Nutzer:innen der zuweisbaren Rollen. Nur pk + Anzeigename
    # (Staff-Roster, KEINE Klientel-PII; ADR-022-Notiz). Wird nur fuer Staff+ ins
    # Bundle gelegt (nur sie koennen WorkItems anlegen/zuweisen).
    # Refs #1526: gegen ``WorkItemForm.assigned_to`` (forms/workitems.py)
    # verifiziert — beide filtern auf FACILITY_ADMIN/LEAD/STAFF/ASSISTANT,
    # kein Drift. ASSISTANT ist bewusst enthalten (Refs #1125: Assistenz ist
    # als Zuweisungsziel zulaessig). Ein Regressionstest
    # (``test_assignable_users_role_set_matches_workitem_form_no_drift``)
    # vergleicht beide Rollenmengen direkt gegen das echte Formular-Queryset,
    # damit ein kuenftiger Drift in einer der beiden Stellen auffliegt.
    users = User.objects.filter(
        facility=facility,
        is_active=True,
        role__in=[User.Role.FACILITY_ADMIN, User.Role.LEAD, User.Role.STAFF, User.Role.ASSISTANT],
    ).order_by("username")
    return [{"pk": str(u.pk), "name": u.get_full_name() or u.username} for u in users]


def _bundle_document_types(user, facility, events) -> list[DocumentType]:
    """DocType-Katalog des Client-Bundles, fertig sortiert (Refs #1891, Extraktion).

    Ship the full ACTIVE document-type catalogue so offline-create offers the
    same choices as online (EventMetaForm: ``for_facility`` + ``is_active``),
    PLUS any type referenced by the cached events even if since deactivated —
    so existing event values still render offline (union). Refs #1397.

    Refs #1525 (Review MEDIUM, wie #1518/Facility-Bundle): denselben DocType-
    EBENEN-Sensitivity-Filter anwenden, den das Online-``EventMetaForm``
    fuehrt (forms/events.py: ``sensitivity__in=allowed_sensitivities_for_user``).
    Ohne ihn wuerde NAME/Metadaten eines HIGH/ELEVATED-DocType offline an
    niedrigere Rollen leaken — Verstoss gegen die Bundle-ist-Derivat-
    Invariante. Die per-Event referenzierten Typen bleiben ungefiltert:
    ``events`` lief bereits durch ``Event.objects.visible_to(user)``
    (dieselbe ``allowed_sensitivities_for_user``-Grenze), sodass die Union
    keinen zusaetzlichen Leak oeffnen kann.

    M2 (Refs #1058, F-1): zusaetzlich ``entity_type=EVENT`` —
    ohne den Filter koennte ein client-/case-Typ im Offline-Create-Picker
    auftauchen; ein darauf basierender Replay-POST auf ``event_create``
    wuerde vom (bereits entity_type-gefilterten) ``EventMetaForm`` als
    ungueltige Wahl verworfen (422/Dead-Letter) — dieselbe Bundle-ist-
    Derivat-Verletzung wie ein fehlender Sensitivity-Filter, nur als
    Correctness- statt Leak-Vektor. Die Event-Union bleibt bewusst
    ungefiltert: Events tragen ohnehin nur event-Typen (P1-Invariante).

    Refs #1498: das Union-Dict haengt referenzierte (ggf. inaktive) Typen
    NACHTRAEGLICH ans Ende — deshalb explizit nach (sort_order, name)
    sortieren, analog ``DocumentType.Meta.ordering`` und ``EventMetaForm``,
    damit ein per Event nachgezogener Typ korrekt einsortiert wird.
    """
    doc_types = {
        dt.pk: dt
        for dt in DocumentType.objects.for_facility(facility)
        .filter(is_active=True, entity_type=DocumentType.EntityType.EVENT)
        .filter(sensitivity__in=allowed_sensitivities_for_user(user))
        .order_by("sort_order", "name")
    }
    for ev in events:
        if ev.document_type_id not in doc_types:
            doc_types[ev.document_type_id] = ev.document_type
    return sorted(doc_types.values(), key=lambda dt: (dt.sort_order, dt.name))


def build_client_offline_bundle(user, facility, client) -> dict[str, Any]:
    """Assemble a server-filtered snapshot of a single client.

    All role-based and field-level visibility gates are applied here so the
    resulting dict is safe to hand to the caller (it will be re-encrypted in
    the browser before hitting IndexedDB, but the server-side filter is the
    authoritative boundary, not the client-side crypto).
    """

    # Refs #2579: recheck persisted owner state even for stale service arguments.
    client = (
        Client.objects.for_facility(facility)
        .filter(pk=client.pk, is_deleted=False, is_active=True)
        .select_related("document_type")
        .first()
    )
    if client is None:
        raise Http404("Person not found")

    cutoff = timezone.now() - timedelta(days=LOOKBACK_DAYS)
    events_qs = (
        Event.objects.for_facility(facility)
        .visible_to(user)
        .filter(client=client, is_deleted=False, occurred_at__gte=cutoff)
        .select_related("document_type", "created_by", "case", "episode")
        .order_by("-occurred_at", "-pk")[:MAX_EVENTS_PER_BUNDLE]
    )
    events = list(events_qs)

    doc_types = _bundle_document_types(user, facility, events)

    # Notes are a HIGH-sensitivity free-text field, and cases are
    # STAFF_PLUS-only online too (case list and detail, the person record's
    # case section, Refs #1735) — one flag gates both so the offline bundle can
    # never show more than the user would see online (ADR-022, Refs #1355).
    is_staff_or_above = user.is_staff_or_above if hasattr(user, "is_staff_or_above") else False

    # Lokaler Import: ``core.services.case`` zieht ueber den Loesch-Service
    # ``core.services.dashboard`` nach und schliesst auf Modulebene einen
    # Import-Zyklus ueber ``core.services.events``.
    from core.services.case import cases_with_live_client

    # Refs #1818: ueber ``cases_with_live_client()`` statt ueber
    # ``CaseModel.objects`` — das Bundle ist ein Derivat der Online-Sicht, und
    # der Helfer ist deren Choke-Point. Ein Fall im Papierkorb ist online in
    # Liste, Akte, Episoden und Zielen weg; ohne denselben Filter verliesse
    # sein Freitext (Titel, Beschreibung) das System auf ein Endgeraet und
    # bliebe dort bis zum naechsten Sync bzw. bis zum TTL-Ablauf lesbar —
    # genau das Gegenteil des Loeschversprechens. Die Personen-Haelfte des
    # Helfers ist hier Defense-in-Depth (der Bundle-Endpoint laesst eine
    # widerrufene Person schon nicht durch), die Fall-Haelfte ist wirksam.
    cases = (
        cases_with_live_client()
        .for_facility(facility)
        .filter(client=client)
        .select_related("lead_user", "document_type")
        .order_by("-created_at", "-pk")
    )
    features = facility_features(facility)
    if "cases" not in features or not is_staff_or_above:
        cases = cases.none()
    workitems = (
        workitems_for_read(facility)
        .filter(client=client)
        .filter(status__in=[WorkItem.Status.OPEN, WorkItem.Status.IN_PROGRESS])
        .select_related("assigned_to", "created_by")
        .order_by("-created_at", "-pk")
    )

    # Contact metadata follows role visibility without the bundle's lookback limit.
    last_contact = (
        Event.objects.for_facility(facility)
        .visible_to(user)
        .filter(client=client, is_deleted=False)
        .aggregate(last_contact=Max("occurred_at"))["last_contact"]
    )

    cases = list(cases)
    fields = _BundleFields(facility, [client, *events, *cases])
    held_case_ids = active_hold_case_ids(facility, cases) if cases else set()
    holds = set(
        active_legal_holds(
            LegalHold.objects.for_facility(facility).filter(
                Q(target_type="Client", target_id=client.pk)
                | target_q(TARGET_EVENT, (event.pk for event in events))
                | target_q(TARGET_CASE, {event.case_id for event in events if event.case_id})
            )
        ).values_list("target_type", "target_id")
    )
    person_held = ("Client", client.pk) in holds
    generated_at = timezone.now()

    return {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "generated_at": generated_at.isoformat(),
        "ttl": BUNDLE_TTL_SECONDS,
        "expires_at": (generated_at + timedelta(seconds=BUNDLE_TTL_SECONDS)).isoformat(),
        "client": {
            "pk": str(client.pk),
            "pseudonym": client.pseudonym,
            "contact_stage": client.contact_stage,
            "contact_stage_display": client.get_contact_stage_display(),
            "age_cluster": client.age_cluster,
            "age_cluster_display": client.get_age_cluster_display(),
            "data_fields": _visible_data_fields(user, client, fields),
            "hidden_read_slugs": _hidden_read_slugs(user, client, fields),
            "field_metadata": [
                {**field, "name": translate_standard_field_label(field["name"])}
                for field in (
                    _serialize_document_type(user, client.document_type)["fields"]
                    if client.document_type is not None and user_can_see_document_type(user, client.document_type)
                    else []
                )
            ],
            "is_active": client.is_active,
            # Related holds protect the person record. Task hold status stays
            # separate from the role and module required to create a task.
            "active_legal_hold": client.pk in active_hold_client_ids(facility, [client]),
            "workitems_held": person_held,
            "can_create_workitem": is_staff_or_above and "workitems" in features and not person_held,
            "can_view_cases": is_staff_or_above and "cases" in features,
            "last_contact": isoformat_or_none(last_contact),
        },
        "cases": [_serialize_case(user, c, held=c.pk in held_case_ids, fields=fields) for c in cases],
        "workitems": [_serialize_workitem(user, w, held=person_held) for w in workitems],
        # Refs #1398: zuweisbare Nutzer:innen nur fuer Staff+ (nur sie legen
        # WorkItems an/weisen zu) — begrenzt die Roster-Exposition im Offline-Cache.
        "assignable_users": (
            _serialize_assignable_users(facility) if is_staff_or_above and module_enabled(facility, "workitems") else []
        ),
        "events": [
            _serialize_event(
                user,
                event,
                held=person_held or ("Case", event.case_id) in holds or ("Event", event.pk) in holds,
                features=features,
                fields=fields,
            )
            for event in events
        ],
        # ``doc_types`` kommt fertig sortiert aus ``_bundle_document_types``
        # (Union + Sortier-Begruendung dort, Refs #1498).
        "document_types": [_serialize_document_type(user, dt) for dt in doc_types],
    }


def build_facility_offline_bundle(user, facility) -> dict[str, Any]:
    """Assemble a *person-less* snapshot of a facility's offline-create metadata.

    Refs #1518 (#1499). The facility bundle mirrors the client bundle but
    carries NO client roster and NO per-person data (events/cases/work items).
    It ships exactly what an offline "+"-create shell needs to author an event
    or work item cold-offline — before any specific client has been taken
    offline: the ACTIVE document-type catalogue (with field schema) plus the
    assignable-user roster for work items.

    The same field-level sensitivity boundary applies as in the client bundle:
    ``_serialize_document_type`` runs each field through ``user_can_see_field``,
    so a restricted field's schema (options/help text) never leaves the server
    (Bundle-ist-Derivat-Invariante). ``assignable_users`` is a staff roster (no
    client PII) and — mirroring the client builder — is only shipped to Staff+
    (only they can create/assign work items); Assistants receive an empty list,
    which the offline WorkItem shell uses as its create-gate.
    """

    # Personenlos: nur der aktive Offline-Create-Katalog (wie EventMetaForm),
    # ohne Event-Vereinigung (kein Klient ⇒ keine referenzierten Alt-Typen).
    # Refs #1518 (Review MEDIUM): denselben DocType-EBENEN-Sensitivity-Filter
    # anwenden, den das Online-``EventMetaForm`` fuehrt (forms/events.py:
    # ``sensitivity__in=allowed_sensitivities_for_user(user)``). Ohne ihn wuerde
    # NAME/Metadaten eines HIGH/ELEVATED-DocType offline an niedrigere Rollen
    # leaken und in SI-4s Create-Picker auftauchen — Verstoss gegen die
    # Bundle-ist-Derivat-Invariante. So traegt das Bundle nur die *erstellbaren*
    # Typen (echtes Derivat des Online-Create-Formulars). Der bestehende
    # ``user_can_see_field``-Filter in ``_serialize_document_type`` bleibt die
    # zweite (Feld-EBENEN-)Grenze.
    # M2 (Refs #1058, F-1): zusaetzlich ``entity_type=EVENT`` —
    # exakt dieselbe Begruendung wie im Client-Bundle oben (build_client_
    # offline_bundle): ohne den Filter koennte ein client-/case-Typ im
    # personenlosen Offline-Create-Picker landen und einen Replay-POST auf
    # ``event_create`` in die 422/Dead-Letter-Falle laufen lassen.
    doc_types = (
        DocumentType.objects.for_facility(facility)
        .filter(is_active=True, entity_type=DocumentType.EntityType.EVENT)
        .filter(sensitivity__in=allowed_sensitivities_for_user(user))
        .order_by("sort_order", "name")
    )

    features = facility_features(facility)
    if "clients" not in features:
        doc_types = doc_types.filter(Q(min_contact_stage__isnull=True) | Q(min_contact_stage="")).exclude(
            system_type=DocumentType.SystemType.BAN
        )
    is_staff_or_above = getattr(user, "is_staff_or_above", False)
    workitems_available = is_staff_or_above and module_enabled(facility, "workitems")
    active_task_types = (
        DocumentType.objects.for_facility(facility).filter(is_active=True, entity_type=DocumentType.EntityType.WORKITEM)
        if workitems_available
        else DocumentType.objects.none()
    )
    task_types = active_task_types.filter(sensitivity__in=allowed_sensitivities_for_user(user)).order_by(
        "sort_order", "name"
    )

    # #1912: Der Offline-Tally-Vertrag wird NICHT aus dem breiten Create-
    # Katalog oben abgeleitet. ``build_tally_summary`` ist derselbe zentrale
    # Policy-/Zaehlerpfad wie das Online-Panel und liefert ausschliesslich fuer
    # diese Rolle geeignete Typen. Die an den DocumentType-Objekten
    # vorgeprefetchten Policy-Zuordnungen reichen fuer die schmale
    # Feldserialisierung aus; optionale/versteckte/sensitive Felder,
    # Bedingungen und Ablehnungsgruende verlassen den Server nicht.
    from core.services.events import build_tally_summary, evaluate_tally_eligibility
    from core.services.events.tally import tally_field_choices

    tally_summary = build_tally_summary(facility, user)
    generated_at = timezone.now()
    tally_rows = []
    for row in tally_summary["rows"]:
        eligibility = evaluate_tally_eligibility(row["document_type"], user)
        # Defense-in-depth gegen einen kuenftigen Drift zwischen Summary und
        # Einzeltyp-Policy: ein nicht mehr geeigneter Typ wird nie serialisiert.
        if not eligibility.eligible or eligibility.mode is None:
            continue
        fields = []
        prefix = eligibility.field_prefix
        for assignment in eligibility.required_fields:
            field = assignment.field_template
            metadata: dict[str, Any] = {
                "slug": field.slug,
                "name": translate_standard_field_label(field.name),
                "min_value": field.min_value,
                "max_value": field.max_value,
            }
            if prefix:
                metadata.update(input_name=f"{prefix}-{field.slug}", choices=tally_field_choices(field))
            fields.append(metadata)
        tally_row = {
            "document_type_id": str(row["document_type"].pk),
            "document_type_name": row["document_type"].name,
            "mode": eligibility.mode.value,
            "fields": fields,
            "confirmed_count": row["count"],
        }
        if row["direct_choice"]:
            tally_row["direct_choice"] = row["direct_choice"]
        tally_rows.append(tally_row)

    time_filter = tally_summary["time_filter"]
    return {
        "schema_version": FACILITY_BUNDLE_SCHEMA_VERSION,
        "features": sorted(features),
        "navigation": {
            "links": sorted({item.key for item in nav.visible_items(nav.SIDEBAR, user) if not item.external}),
            "create": [item.key for item, _description in nav.QUICK_CREATE if nav.is_visible(item, user)],
            "case_modules": True,
            "client_modules": True,
            "has_default_client_view": "clients" in features
            and SavedListFilter.objects.for_facility(facility)
            .filter(owner_id=user.pk, list_kind="clients", is_default=True)
            .exists(),
        },
        "user_pk": str(user.pk),
        # Refs #3361: an offline page states with a transfer where its entry was written.
        "facility_pk": str(facility.pk),
        # Refs #2983: the precached shell names no facility; offline-shell.js
        # fills the second line of the sidebar head from this snapshot.
        "facility_name": facility.name,
        "generated_at": generated_at.isoformat(),
        "ttl": BUNDLE_TTL_SECONDS,
        "expires_at": (generated_at + timedelta(seconds=BUNDLE_TTL_SECONDS)).isoformat(),
        "document_types": [_serialize_document_type(user, dt) for dt in doc_types],
        "workitem_document_types": [_serialize_document_type(user, dt) for dt in task_types],
        # Refs #3350: as in ``configure_entity_document_type`` a task needs a type
        # as soon as the facility has an active one, also when the role may use
        # none. The device learns the fact, never the name of a locked type.
        "workitem_document_type_required": active_task_types.exists(),
        # Refs #1398/#1518: zuweisbare Nutzer:innen nur fuer Staff+ (nur sie
        # legen WorkItems an/weisen zu) — begrenzt die Roster-Exposition und
        # speist den Staff+-Gate der Offline-WorkItem-Shell.
        "assignable_users": (_serialize_assignable_users(facility) if workitems_available else []),
        "tally": {
            "snapshot_at": generated_at.isoformat(),
            "shift_date": tally_summary["shift_date"].isoformat(),
            "time_filter": (
                {"id": str(time_filter.pk), "label": time_filter.label} if time_filter is not None else None
            ),
            "window_start": tally_summary["window_start"].isoformat(),
            "window_end": tally_summary["window_end"].isoformat(),
            "rows": tally_rows,
        },
    }
