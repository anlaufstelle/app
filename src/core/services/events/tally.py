"""Strichlisten-/Tally-Aggregation für anonyme Massenkontakte (Refs #1349, Stufe 2).

Zählt anonyme Kontakte (``Event.is_anonymous=True``) je Dokumentationstyp im
aktuellen Zeitfenster — bewusst OHNE eigenes Zähler-Model, als reine
Aggregation über die bestehenden Events (Vorbild: die Dienst-Übersicht der
laufenden Schicht, ``ZeitstromView._build_current_shift_summary``). Das
Zeitfenster ist die gerade laufende Schicht (falls ein ``TimeFilter`` den
aktuellen Zeitpunkt abdeckt), sonst der komplette heutige Tag.
"""

import uuid
from copy import copy
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from django.db.models import Case, Count, Exists, IntegerField, OuterRef, Prefetch, Q, When
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import DocumentType, DocumentTypeField, Event, FieldCondition, FieldTemplate, TimeFilter, User
from core.packages.catalog import translate_standard_field_label
from core.services.compliance import allowed_sensitivities_for_user, user_can_see_document_type, user_can_see_field
from core.services.compliance.sensitivity import ROLE_MAX_SENSITIVITY
from core.services.events.feed import get_time_range, shift_window_covers, window_lookups
from core.services.events.idempotency import normalize_idempotency_key

TALLY_IDEMPOTENCY_SCOPE = "tally_increment"
TALLY_FIELD_PREFIX = "value"
TALLY_FIELD_TYPES = frozenset(
    (FieldTemplate.FieldType.NUMBER, FieldTemplate.FieldType.SELECT, FieldTemplate.FieldType.BOOLEAN)
)


class TallyMode(StrEnum):
    """Erfassungsmodus eines geeigneten Strichlisten-Typs."""

    DIRECT = "direct"
    NUMBER = "number"
    FORM = "form"


class TallyIneligibilityReason(StrEnum):
    """Stabile, maschinenlesbare Codes für abgelehnte Tally-Typen."""

    OPT_IN_DISABLED = "opt_in_disabled"
    INACTIVE = "inactive"
    UNSUPPORTED_ENTITY_TYPE = "unsupported_entity_type"
    REQUIRES_CONTACT = "requires_contact"
    RESTRICTED_DOCUMENT_TYPE = "restricted_document_type"
    CONDITIONAL_REQUIRED_FIELD = "conditional_required_field"
    UNSUPPORTED_REQUIRED_FIELD = "unsupported_required_field"
    EMPTY_REQUIRED_CHOICE = "empty_required_choice"
    RESTRICTED_REQUIRED_FIELD = "restricted_required_field"


_REASON_MESSAGES = {
    TallyIneligibilityReason.OPT_IN_DISABLED: _("Dieser Dokumentationstyp ist nicht für die Strichliste freigegeben."),
    TallyIneligibilityReason.INACTIVE: _("Der Dokumentationstyp ist deaktiviert."),
    TallyIneligibilityReason.UNSUPPORTED_ENTITY_TYPE: _(
        "Die Strichliste unterstützt nur Dokumentationstypen für Ereignisse."
    ),
    TallyIneligibilityReason.REQUIRES_CONTACT: _("Der Dokumentationstyp erfordert eine zugeordnete Person."),
    TallyIneligibilityReason.RESTRICTED_DOCUMENT_TYPE: _("Der Dokumentationstyp ist für diese Rolle nicht sichtbar."),
    TallyIneligibilityReason.CONDITIONAL_REQUIRED_FIELD: _(
        "Ein bedingtes Pflichtfeld kann im kompakten Strichlisten-Formular nicht sicher abgebildet werden."
    ),
    TallyIneligibilityReason.UNSUPPORTED_REQUIRED_FIELD: _(
        "Nicht unterstütztes Pflichtfeld: Die Strichliste unterstützt Zahlen, Einfachauswahl und Ja/Nein."
    ),
    TallyIneligibilityReason.EMPTY_REQUIRED_CHOICE: _("Ein Auswahl-Pflichtfeld hat keine aktiven Optionen."),
    TallyIneligibilityReason.RESTRICTED_REQUIRED_FIELD: _(
        "Mindestens ein Pflichtfeld ist für diese Rolle nicht sichtbar."
    ),
}


@dataclass(frozen=True)
class TallyEligibility:
    """Vollständige Eignungsentscheidung für einen Dokumentationstyp."""

    document_type: DocumentType
    eligible: bool
    mode: TallyMode | None
    required_fields: tuple[DocumentTypeField, ...]
    reasons: tuple[TallyIneligibilityReason, ...]

    @property
    def reason_messages(self) -> tuple[object, ...]:
        return tuple(_REASON_MESSAGES[reason] for reason in self.reasons)

    @property
    def conceal_from_request(self) -> bool:
        """Ob ein Request wie bei einem nicht vorhandenen Typ antworten muss."""
        return bool(
            {
                TallyIneligibilityReason.INACTIVE,
                TallyIneligibilityReason.UNSUPPORTED_ENTITY_TYPE,
            }.intersection(self.reasons)
        )

    @property
    def permission_denied(self) -> bool:
        """Ob die Ablehnung aus einer Rollen-/Sensitivitätsgrenze folgt."""
        return bool(
            {
                TallyIneligibilityReason.RESTRICTED_DOCUMENT_TYPE,
                TallyIneligibilityReason.RESTRICTED_REQUIRED_FIELD,
            }.intersection(self.reasons)
        )

    @property
    def form_supported(self) -> bool:
        """Ob die Feldstruktur sicher als kompaktes Formular darstellbar ist."""
        return not {
            TallyIneligibilityReason.CONDITIONAL_REQUIRED_FIELD,
            TallyIneligibilityReason.UNSUPPORTED_REQUIRED_FIELD,
            TallyIneligibilityReason.EMPTY_REQUIRED_CHOICE,
        }.intersection(self.reasons)

    @property
    def field_prefix(self) -> str | None:
        # Existing number-only forms and queued writes use unprefixed field names.
        if any(field.field_template.field_type != FieldTemplate.FieldType.NUMBER for field in self.required_fields):
            return TALLY_FIELD_PREFIX
        return None

    @property
    def direct_choice(self) -> dict | None:
        if not self.eligible or len(self.required_fields) != 1:
            return None
        field = self.required_fields[0].field_template
        choices = tally_field_choices(field)
        if 1 <= len(choices) <= 3:
            return {
                "name": translate_standard_field_label(field.name),
                "input_name": f"{TALLY_FIELD_PREFIX}-{field.slug}",
                "choices": choices,
            }
        return None


def tally_field_choices(field: FieldTemplate) -> list[tuple[str, str]]:
    if field.field_type == FieldTemplate.FieldType.BOOLEAN:
        return [("true", str(_("Ja"))), ("false", str(_("Nein")))]
    if field.field_type == FieldTemplate.FieldType.SELECT:
        return field.choices
    return []


@dataclass(frozen=True)
class TallyLiveContext:
    """Autoritativer Live-Zeitraum der Strichliste."""

    time_filter: TimeFilter | None
    shift_date: date
    window_start: datetime
    window_end: datetime


def _tally_assignment_queryset():
    """Feldzuordnungen samt Bedingungsflag in kanonischer Block-Reihenfolge."""
    conditions = FieldCondition.objects.filter(target_field=OuterRef("pk"))
    return (
        DocumentTypeField.objects.select_related("field_template", "field_group")
        .annotate(
            block_pos=Coalesce("field_group__sort_order", "sort_order"),
            block_is_free=Case(
                When(field_group__isnull=True, then=1),
                default=0,
                output_field=IntegerField(),
            ),
            has_tally_condition=Exists(conditions),
        )
        .order_by("document_type_id", "block_pos", "block_is_free", "sort_order", "pk")
    )


def _assignments_for_policy(document_type):
    prefetched = getattr(document_type, "_tally_policy_assignments", None)
    if prefetched is not None:
        return tuple(prefetched)
    return tuple(_tally_assignment_queryset().filter(document_type=document_type))


def evaluate_tally_eligibility(document_type, user=None) -> TallyEligibility:
    """Bewerte einen Typ zentral für Liste, Schreibpfad, Formular und Config.

    ``user=None`` liefert die rollenunabhängige Strukturentscheidung für die
    Konfigurationsansicht. Die Oberfläche weist dann ausdrücklich darauf hin,
    dass die tatsächliche Anzeige zusätzlich von Rollen-/Sensitivitätsrechten
    abhängt. Laufzeitpfade übergeben immer den handelnden User.
    """
    assignments = _assignments_for_policy(document_type)
    required = tuple(
        assignment
        for assignment in assignments
        if assignment.field_template.is_active and assignment.field_template.is_required
    )
    supported_fields = tuple(
        assignment for assignment in required if assignment.field_template.field_type in TALLY_FIELD_TYPES
    )

    reasons: list[TallyIneligibilityReason] = []
    if not document_type.tally_enabled:
        reasons.append(TallyIneligibilityReason.OPT_IN_DISABLED)
    if not document_type.is_active:
        reasons.append(TallyIneligibilityReason.INACTIVE)
    if document_type.entity_type != DocumentType.EntityType.EVENT:
        reasons.append(TallyIneligibilityReason.UNSUPPORTED_ENTITY_TYPE)
    # A ban always names a person, so it is never a tally type, with or without a stage.
    if document_type.requires_person:
        reasons.append(TallyIneligibilityReason.REQUIRES_CONTACT)
    if user is not None and not user_can_see_document_type(user, document_type):
        reasons.append(TallyIneligibilityReason.RESTRICTED_DOCUMENT_TYPE)
    if any(assignment.has_tally_condition for assignment in required):
        reasons.append(TallyIneligibilityReason.CONDITIONAL_REQUIRED_FIELD)
    if len(supported_fields) != len(required):
        reasons.append(TallyIneligibilityReason.UNSUPPORTED_REQUIRED_FIELD)
    if any(
        assignment.field_template.field_type == FieldTemplate.FieldType.SELECT and not assignment.field_template.choices
        for assignment in supported_fields
    ):
        reasons.append(TallyIneligibilityReason.EMPTY_REQUIRED_CHOICE)
    if user is not None and any(
        not user_can_see_field(
            user,
            document_type.sensitivity,
            assignment.field_template.sensitivity,
        )
        for assignment in required
    ):
        reasons.append(TallyIneligibilityReason.RESTRICTED_REQUIRED_FIELD)

    reason_tuple = tuple(reasons)
    if reason_tuple:
        mode = None
    elif any(field.field_template.field_type != FieldTemplate.FieldType.NUMBER for field in supported_fields):
        mode = TallyMode.FORM
    elif supported_fields:
        mode = TallyMode.NUMBER
    else:
        mode = TallyMode.DIRECT
    return TallyEligibility(
        document_type=document_type,
        eligible=not reason_tuple,
        mode=mode,
        required_fields=supported_fields,
        reasons=reason_tuple,
    )


def tally_configuration_preview(document_type):
    """Describe field and role eligibility independently of the form's live toggles."""
    draft = copy(document_type)
    draft.entity_type = DocumentType.EntityType.EVENT
    draft.tally_enabled = True
    draft.is_active = True
    draft.min_contact_stage = ""
    draft.system_type = None
    draft._tally_policy_assignments = () if draft._state.adding else _assignments_for_policy(document_type)
    reasons = [str(message) for message in evaluate_tally_eligibility(draft).reason_messages]
    if reasons:
        return {"reasons": reasons, "roles": {}}

    users = [User(role=role) for role in User.Role if role in ROLE_MAX_SENSITIVITY]
    roles = {}
    for sensitivity in DocumentType.Sensitivity.values:
        draft.sensitivity = sensitivity
        roles[sensitivity] = [
            str(User.Role(user.role).label) for user in users if evaluate_tally_eligibility(draft, user).eligible
        ]
    return {"reasons": reasons, "roles": roles}


def _tally_static_candidate_queryset(facility, user):
    """Grenze den häufigen Listenpfad auf statisch mögliche Typen ein.

    Das ist bewusst nur ein konservativer DB-Performance-Filter: Die totale
    Einzeltyp-Policy :func:`evaluate_tally_eligibility` bleibt autoritativ und
    prüft dieselben Basisregeln erneut. Feldtypen, Bedingungen und
    Feld-Sensitivitäten brauchen den Assignment-Prefetch und werden deshalb
    erst dort entschieden.
    """
    allowed_sensitivities = allowed_sensitivities_for_user(user)
    return (
        DocumentType.objects.for_facility(facility)
        .exclude(system_type=DocumentType.SystemType.BAN)
        .filter(
            Q(min_contact_stage__isnull=True) | Q(min_contact_stage=""),
            tally_enabled=True,
            is_active=True,
            entity_type=DocumentType.EntityType.EVENT,
            sensitivity__in=allowed_sensitivities,
        )
    )


def tally_eligibilities(facility, user) -> list[TallyEligibility]:
    """Bewerte statisch mögliche Tally-Typen ohne typabhängige Zusatzqueries."""
    document_types = (
        _tally_static_candidate_queryset(facility, user)
        .prefetch_related(
            Prefetch(
                "fields",
                queryset=_tally_assignment_queryset(),
                to_attr="_tally_policy_assignments",
            )
        )
        .order_by("sort_order", "name", "pk")
    )
    return [evaluate_tally_eligibility(document_type, user) for document_type in document_types]


def current_tally_context(facility, *, time_filters=None, now=None) -> TallyLiveContext:
    """Liefere Schicht, Schichtdatum und Fenster der Live-Erfassung.

    Deckt ein aktiver ``TimeFilter`` den jetzigen Zeitpunkt ab, wird dessen
    Schicht-Fenster verwendet (inklusive Mitternachts-Überlappung: in den
    frühen Morgenstunden gehört der Zeitpunkt zum Nachtdienst des Vortags).
    Läuft gerade keine Schicht, ist das Fenster der komplette heutige Tag.
    """
    now = now or timezone.localtime()
    if time_filters is None:
        time_filters = TimeFilter.objects.for_facility(facility).filter(is_active=True).order_by("sort_order", "pk")
    # Refs #2057: Die laufende Schicht wird ueber die Instants des Fensters
    # bestimmt, das ``get_time_range`` liefert — nicht ueber
    # ``TimeFilter.covers_time``, das ``now`` auf ``dt.time()`` reduziert.
    # Ein reiner Wanduhr-Vergleich verlaesst die Fold-Semantik wieder: in der
    # ERSTEN 02:xx-Stunde des Rueckfalltags gilt eine Nachtschicht 20:00-02:45
    # ab 02:45 Wanduhrzeit als beendet, obwohl ihr Fenster bis 02:45 der
    # zweiten Okkurrenz laeuft. Geprueft werden das heutige und das gestrige
    # Fenster — bei Mitternachtsueberlauf gehoert der Zeitpunkt zum Vortag.
    today = timezone.localdate(now)
    for tf in time_filters:
        for shift_date in (today, today - timedelta(days=1)):
            window_start, window_end = get_time_range(shift_date, tf, time_filters=time_filters)
            if shift_window_covers(window_start, window_end, now):
                return TallyLiveContext(tf, shift_date, window_start, window_end)
    shift_date = today
    window_start, window_end = get_time_range(shift_date, None)
    return TallyLiveContext(None, shift_date, window_start, window_end)


def tally_request_matches_live_context(facility, params, *, context: TallyLiveContext | None = None, now=None) -> bool:
    """Akzeptiere Kontextparameter nur, wenn sie die Live-Erfassung meinen.

    Nur parameterlose Requests sind immer live: ``occurred_at`` wird
    serverseitig auf ``timezone.now()`` gesetzt. Ein expliziter Schichtfilter
    braucht exakt dessen Live-Schichtdatum; ``all``/kein Filter mit Datum
    braucht das lokale heutige Datum. Abweichende Parameter werden abgewiesen
    statt als Nacherfassung zu wirken.

    Pass the *now* that *context* was built for: a check that reads the clock
    again can already be in the next day.
    """
    marker_names = ("tally_window_start", "tally_window_end")
    has_window_marker = any(name in params for name in marker_names)
    if has_window_marker:
        marker_start = params.get(marker_names[0])
        marker_end = params.get(marker_names[1])
        if not marker_start or not marker_end:
            return False
        try:
            parsed_start = datetime.fromisoformat(marker_start)
            parsed_end = datetime.fromisoformat(marker_end)
            if parsed_start.utcoffset() is None or parsed_end.utcoffset() is None:
                return False
            # OverflowError: a valid time in year 1 or 9999 can lie outside the calendar in UTC (#3354).
            parsed_window = (parsed_start.astimezone(UTC), parsed_end.astimezone(UTC))
        except (TypeError, ValueError, OverflowError):
            return False
        context = context or current_tally_context(facility)
        # ISO serialisiert den Offset, aber nicht ZoneInfo/fold. Ein direkter
        # Vergleich mit dem Berliner Kontext ist an DST-Uebergaengen deshalb
        # trotz identischem Zeitpunkt falsch. Die Bindung gilt dem Instant.
        context_window = (context.window_start.astimezone(UTC), context.window_end.astimezone(UTC))
        if parsed_window != context_window:
            return False

    if not params.get("date") and not params.get("time_filter"):
        return True

    context = context or current_tally_context(facility)
    requested_date = params.get("date")
    parsed_date = None
    if requested_date:
        try:
            parsed_date = date.fromisoformat(requested_date)
        except ValueError:
            return False

    requested_filter = params.get("time_filter")
    if requested_filter and requested_filter != "all":
        if context.time_filter is None or requested_filter != str(context.time_filter.pk):
            return False
        return parsed_date == context.shift_date
    return parsed_date is None or parsed_date == timezone.localdate(now)


def new_tally_idempotency_key() -> str:
    """Erzeuge einen serverseitigen, zentral normalisierten Aktionsschlüssel."""
    key = normalize_idempotency_key(uuid.uuid4().hex)
    if key is None:  # UUID-hex erfüllt den zentralen Vertrag per Definition
        raise RuntimeError("Servergenerierter Tally-Idempotenzschlüssel ist ungültig")
    return key


def build_tally_summary(facility, user, *, context: TallyLiveContext | None = None):
    """Return live-window tile counts and the tally-origin total in one query.

    Tiles count all visible, undeleted anonymous events of eligible types.
    ``tally_total`` counts visible, undeleted tally-origin entries of every
    type, including types no longer offered by the panel.
    Refs #2655.
    Existing row and window fields retain their shape.
    """
    context = context or current_tally_context(facility)
    eligibilities = [result for result in tally_eligibilities(facility, user) if result.eligible]

    grouped_counts = (
        Event.objects.visible_to(user)
        .filter(
            Q(is_anonymous=True) | Q(created_via=Event.CreatedVia.TALLY),
            facility=facility,
            is_deleted=False,
            **window_lookups(context.window_start, context.window_end, time_filter=context.time_filter),
        )
        .values_list("document_type_id", "created_via", "is_anonymous")
        .annotate(n=Count("id"))
    )
    counts: dict[uuid.UUID, int] = {}
    tally_total = 0
    for document_type_id, created_via, is_anonymous, count in grouped_counts:
        if is_anonymous:
            counts[document_type_id] = counts.get(document_type_id, 0) + count
        if created_via == Event.CreatedVia.TALLY:
            tally_total += count

    rows = [
        {
            "document_type": eligibility.document_type,
            "count": counts.get(eligibility.document_type.pk, 0),
            "requires_form_input": eligibility.mode is not TallyMode.DIRECT,
            "direct_choice": eligibility.direct_choice,
            "idempotency_key": new_tally_idempotency_key(),
        }
        for eligibility in eligibilities
    ]
    return {
        "time_filter": context.time_filter,
        "shift_date": context.shift_date,
        "window_start": context.window_start,
        "window_end": context.window_end,
        "tally_total": tally_total,
        "rows": rows,
    }
