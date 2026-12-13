"""Service layer for OutcomeGoal and Milestone CRUD."""

import logging
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from core.models import Activity, AuditLog, Event, Settings
from core.models.outcome import Milestone, OutcomeGoal
from core.modules import active_modules, ensure_module_enabled
from core.services.audit import audit_event
from core.services.audit.diff import changed_fields_vs_db
from core.services.case.state_contract import (
    CASE_CLOSED_MESSAGE,
    TIME_BUDGET_CLOSED_MESSAGE,
    lock_case_for_write,
    lock_goal_for_status_change,
    lock_goal_for_write,
    lock_milestone_for_status_change,
    lock_milestone_for_write,
)
from core.services.dashboard import log_activity
from core.services.form_state import require_form_state, sign_form_state

logger = logging.getLogger(__name__)


def goal_contact_context(case, user, *, show_time_budget=False) -> dict:
    """Build the case's goal and contact lists using only visible records."""
    from core.services.case.time_budget import contact_duration, summarize_contact_time, visible_duration_slugs
    from core.services.events.case_assignment import assignable_cases

    goals = list(case.goals.prefetch_related("milestones"))
    if not goals:
        return {"goals": goals}
    contacts = list(
        Event.objects.visible_to(user)
        .filter(facility_id=case.facility_id, case=case, is_deleted=False)
        .select_related("document_type")
        .order_by("-occurred_at", "pk")
    )
    slugs = visible_duration_slugs(case.facility_id, user)
    has_duration_field = any(slugs.values())
    by_goal = defaultdict(list)
    by_milestone = defaultdict(list)
    for contact in contacts:
        contact.duration_minutes = contact_duration(contact.data_json, slugs.get(contact.document_type_id))
        if contact.milestone_id is not None:
            by_milestone[contact.milestone_id].append(contact)
        elif contact.goal_id is not None:
            by_goal[contact.goal_id].append(contact)
    for goal in goals:
        goal.contacts = by_goal[goal.pk]
        milestones = goal.milestones.all()
        for milestone in milestones:
            milestone.contacts = by_milestone[milestone.pk]
            milestone.form_state = milestone_form_state_token(milestone, facility_id=case.facility_id)
            if show_time_budget:
                milestone.time_budget = summarize_contact_time(
                    milestone.time_budget_minutes,
                    ((contact.duration_minutes, contact.is_billable) for contact in milestone.contacts),
                    has_duration_field=has_duration_field,
                )
        if show_time_budget:
            goal_contacts = goal.contacts + [contact for milestone in milestones for contact in milestone.contacts]
            goal.time_budget = summarize_contact_time(
                goal.time_budget_minutes,
                ((contact.duration_minutes, contact.is_billable) for contact in goal_contacts),
                has_duration_field=has_duration_field,
            )
            goal.milestone_budgets_exceed_plan = (
                goal.time_budget_minutes is not None
                and sum(milestone.time_budget_minutes or 0 for milestone in milestones) > goal.time_budget_minutes
            )
    can_change = bool(contacts) and assignable_cases(case.facility, user).filter(pk=case.pk).exists()
    context = {
        "goals": goals,
        "goal_candidate_contacts": contacts,
        "can_change_goal_contacts": can_change,
    }
    if show_time_budget:
        context["goal_budgets_exceed_case_plan"] = (
            case.time_budget_minutes is not None
            and sum(goal.time_budget_minutes or 0 for goal in goals) > case.time_budget_minutes
        )
    return context


_BUDGET_UNSET = object()
_MILESTONE_FORM_FIELDS = frozenset({"title", "time_budget_minutes"})
_MILESTONE_FORM_SALT = "core.milestone.form_state"


def _budget_change(model, facility_id, value):
    if value is _BUDGET_UNSET:
        return {}
    settings_row = Settings.objects.filter(facility_id=facility_id).select_for_update(no_key=True).first()
    if not {"time_budget", "goals"} <= active_modules(settings_row):
        return {}
    return {"time_budget_minutes": model._meta.get_field("time_budget_minutes").clean(value, None)}


def _closed_message(model, pk, budget):
    """The refusal on a closed case; a refused budget change keeps its own message (Refs #2799, #3202).

    Runs under the case lock: every budget write takes that lock first, so the
    stored budget read here is the one the refused write would have changed.
    """

    def message(_locked_case):
        if "time_budget_minutes" not in budget:
            return CASE_CLOSED_MESSAGE
        stored = model.objects.filter(pk=pk).values_list("time_budget_minutes", flat=True).first() if pk else None
        return TIME_BUDGET_CLOSED_MESSAGE if budget["time_budget_minutes"] != stored else CASE_CLOSED_MESSAGE

    return message


def milestone_form_state_token(milestone, *, facility_id=None):
    return sign_form_state(
        milestone,
        fields=_MILESTONE_FORM_FIELDS,
        salt=_MILESTONE_FORM_SALT,
        facility_id=facility_id if facility_id is not None else milestone.goal.case.facility_id,
    )


def _validated_title(title):
    """Validate the stripped title before writing a varchar(200)."""
    title = title.strip()
    if not title:
        raise ValidationError(_("Der Titel darf nicht leer sein."))
    if len(title) > 200:
        raise ValidationError(_("Der Titel darf höchstens 200 Zeichen enthalten."))
    return title


@transaction.atomic
def create_goal(case, user, title, description="", *, time_budget_minutes=_BUDGET_UNSET):
    """Create a new OutcomeGoal for a case.

    Art.-18-Gate (Refs #2045): Wirkungsziele und Meilensteine sind Inhalt der
    Fallakte — ihre Bearbeitung ist fachliche Nutzung, nicht Speicherung.

    Refs #2329: Das Gate allein liess ein neues Ziel an einer Akte im
    Papierkorb oder an einer bereits getilgten Akte zu. Angelegt wird jetzt
    nur an der FRISCH unter Sperre gelesenen und geprueften Fallzeile
    (Zustandsvertrag, :mod:`core.services.case.state_contract`) — dieselbe
    Personensperre wie zuvor, danach der Fall.

    Davor die Einrichtungsgrenze der handelnden Person
    (:func:`_assert_actor_facility`, vor jeder Sperre, fail-closed).
    """
    _assert_actor_facility(user, case.facility_id)
    ensure_module_enabled(case.facility_id, "goals")
    budget = _budget_change(OutcomeGoal, case.facility_id, time_budget_minutes)
    locked_case = lock_case_for_write(case, closed_message=_closed_message(OutcomeGoal, None, budget))
    title = _validated_title(title)
    goal = OutcomeGoal(
        case=locked_case,
        title=title,
        description=description,
        created_by=user,
        **budget,
    )
    goal.save()
    return goal


@transaction.atomic
def update_goal(goal, user, title=None, description=None, *, time_budget_minutes=_BUDGET_UNSET):
    """Update mutable fields on a goal (title, description) + AuditLog.

    Refs #1959: ``user`` ist neu und Pflicht — ohne Akteur kann
    ``audit_event`` keine verwertbare Zeile schreiben, und eine Bearbeitung
    des Wirkungsziels aendert Falldaten wie jede andere. Positionell wie in
    ``update_case``/``update_event``, damit der Service-Layer ein Muster
    behaelt.

    ``fields`` entsteht aus den nicht-``None``-Argumenten; ein Aufruf ohne
    Feldargumente ist ein No-Op. Der Diff laeuft ueber
    :func:`changed_fields_vs_db` gegen den DB-Stand — die View reicht
    Formularwerte durch, die Instanz kann bereits mutiert sein (Threat-Model
    TB6, dieselbe Falle wie bei der Episode). Audit nur bei echtem Diff.

    ``OutcomeGoal`` fuehrt kein ``updated_at``; es gibt hier folgerichtig
    keinen Versionskonflikt-Check.

    Refs #2329: Vor jedem Schreiben laeuft der Zustandsvertrag
    (Person -> Fall -> Ziel, frisch und gesperrt). Ohne ihn schrieb die
    Bearbeitung Freitext in ein Ziel, dessen Text die Tilgung
    (``redact_case_goals``) gerade ersetzt hatte. Der Vertrag laeuft auch vor
    dem No-Op — wie zuvor das Art.-18-Gate.

    Davor die Einrichtungsgrenze der handelnden Person
    (:func:`_assert_actor_facility`, vor jeder Sperre, fail-closed); die
    Einrichtung der Akte kommt aus einer ungesperrten Wertelesung (Muster
    :func:`create_milestone`).
    """
    facility_id = OutcomeGoal.objects.filter(pk=goal.pk).values_list("case__facility_id", flat=True).first()
    _assert_actor_facility(user, facility_id)
    fields = _budget_change(OutcomeGoal, facility_id, time_budget_minutes)
    lock_goal_for_write(goal, closed_message=_closed_message(OutcomeGoal, goal.pk, fields))
    if title is not None:
        fields["title"] = _validated_title(title)
    if description is not None:
        fields["description"] = description
    if not fields:
        return goal

    changed_fields = changed_fields_vs_db(goal, fields)
    for key, value in fields.items():
        setattr(goal, key, value)
    # Nur die uebergebenen Spalten schreiben (Refs #1789-Folge) — sonst
    # ueberschreibt ein Vollsave die parallel laufende Redaktions-Kaskade.
    goal.save(update_fields=list(fields.keys()))

    if changed_fields:
        audit_event(
            AuditLog.Action.GOAL_UPDATE,
            user=user,
            facility=goal.case.facility,
            target_obj=goal,
            # Refs #1751 (Punkt 5): kein Titel, keine Beschreibung — beides ist
            # klientenbezogener Freitext (dieselbe Einordnung wie beim
            # Meilenstein-Titel in ``delete_milestone``).
            detail={"case_id": str(goal.case_id), "changed_fields": changed_fields},
        )
    return goal


@transaction.atomic
def achieve_goal(goal, user):
    """Mark a goal as achieved. Idempotent — returns early if already achieved.

    ``user`` ist die handelnde Person: ihre Einrichtung wird vor jeder Sperre
    gegen die der Akte geprueft (:func:`_assert_actor_facility`, fail-closed;
    die Einrichtung kommt aus einer ungesperrten Wertelesung, Muster
    :func:`update_goal`). Fehlt das Ziel schon dort, weist der Zustandsvertrag
    es beim Vorlesen ab — ebenfalls vor jeder Sperre.

    Refs #2295: Entschieden wird auf der FRISCH unter Sperre gelesenen Zeile,
    geschrieben werden nur die beiden Statusspalten. Die uebergebene Instanz
    stammt aus einem Lesevorgang von vor dem Klick; ein voller ``save()`` auf
    ihr holte die von ``redact_case_goals`` bereits getilgten Freitexte
    zurueck. Auch die Idempotenz haengt daran: ``goal.is_achieved`` der alten
    Instanz beantwortet nicht, ob das Ziel INZWISCHEN erreicht ist.

    Das Art.-18-Gate und die Zustandspruefung liegen im Zustandsvertrag
    (:mod:`core.services.case.state_contract`), der dafuer dieselbe
    Personensperre nimmt wie zuvor.
    """
    _assert_actor_facility(
        user, OutcomeGoal.objects.filter(pk=goal.pk).values_list("case__facility_id", flat=True).first()
    )
    locked = lock_goal_for_status_change(goal)
    if not locked.is_achieved:
        locked.is_achieved = True
        locked.achieved_at = timezone.localdate()
        locked.save(update_fields=["is_achieved", "achieved_at"])
    goal.refresh_from_db()
    return goal


@transaction.atomic
def unachieve_goal(goal, user):
    """Mark a goal as not achieved.

    Spiegel von :func:`achieve_goal` — einschliesslich Einrichtungsgrenze der
    handelnden Person, Zustandsvertrag und spaltengenauem Schreiben (Refs
    #2295). Bewusst ohne Idempotenz-Ausstieg: die Ruecknahme eines nicht
    erreichten Ziels ist ein No-op auf denselben zwei Spalten.
    """
    _assert_actor_facility(
        user, OutcomeGoal.objects.filter(pk=goal.pk).values_list("case__facility_id", flat=True).first()
    )
    locked = lock_goal_for_status_change(goal)
    locked.is_achieved = False
    locked.achieved_at = None
    locked.save(update_fields=["is_achieved", "achieved_at"])
    goal.refresh_from_db()
    return goal


def _assert_actor_facility(user, facility_id) -> None:
    """Die Einrichtung des Akteurs muss die der Akte sein (Refs #2358, Muster Refs #2364).

    Die Views scopen den Fall bereits, in Produktion traegt RLS mit — der
    Service ist aber die Single Source of Truth und zieht die Grenze selbst.
    Fail-closed: ein Akteur ohne Einrichtung wird abgewiesen. Geprueft wird
    VOR jeder Sperre: die Einrichtung einer Akte ist unveraenderlich, die
    Pruefung braucht also keinen frischen Stand und sperrt nichts ueber die
    Mandantengrenze hinweg. ``facility_id is None`` (Zeile nicht mehr
    vorhanden) ueberlaesst die Absage dem Zustandsvertrag.
    """
    if facility_id is not None and getattr(user, "facility_id", None) != facility_id:
        raise ValidationError(_("Fall gehört zu einer anderen Einrichtung."))


@transaction.atomic
def set_event_goal(case, event, user, *, goal=None, milestone=None):
    """Replace a contact's single goal link under the case-link write contract."""
    from core.services.case.cases import lock_case_contact_for_link

    locked, current_case = lock_case_contact_for_link(case, event, user, feature="goals")

    goal_id = goal.pk if goal is not None else None
    milestone_id = milestone.pk if milestone is not None else None
    # The locked case serializes goal and milestone writes.
    if goal_id is not None and not OutcomeGoal.objects.filter(pk=goal_id, case=current_case).exists():
        raise ValidationError(_("Das Wirkungsziel gehört nicht zu diesem Fall."))
    if milestone_id is not None and not Milestone.objects.filter(pk=milestone_id, goal_id=goal_id).exists():
        raise ValidationError(_("Der Meilenstein gehört nicht zu diesem Wirkungsziel."))
    if (locked.goal_id, locked.milestone_id) == (goal_id, milestone_id):
        return locked

    detail_goal_id = goal_id if goal_id is not None else locked.goal_id
    detail_milestone_id = milestone_id if goal_id is not None else locked.milestone_id
    locked.goal_id = goal_id
    locked.milestone_id = milestone_id
    locked.save(update_fields=["goal", "milestone", "updated_at"])
    audit_event(
        AuditLog.Action.EVENT_GOAL_ASSIGNED if goal_id is not None else AuditLog.Action.EVENT_GOAL_REMOVED,
        user=user,
        facility=current_case.facility,
        target_obj=locked,
        detail={
            "case_id": str(current_case.pk),
            "goal_id": str(detail_goal_id),
            "milestone_id": str(detail_milestone_id) if detail_milestone_id is not None else None,
        },
    )
    return locked


@transaction.atomic
def create_milestone(goal, user, title, sort_order=0, *, time_budget_minutes=_BUDGET_UNSET):
    """Create a new Milestone for a goal.

    ``user`` ist der Akteur (Refs #2358): seine Einrichtung wird vor jeder
    Sperre gegen die der Akte geprueft (:func:`_assert_actor_facility`).

    Refs #2358: Vor dem Schreiben laeuft der Zustandsvertrag (Person -> Fall
    -> Ziel, frisch und gesperrt; :func:`lock_goal_for_write`) — wie bei der
    Anlage eines Ziels. Das Art.-18-Gate ist darin enthalten (erste Stufe,
    dieselbe Personensperre); zusaetzlich lehnt der Vertrag eine Akte im
    Papierkorb, eine getilgte Akte und die Akte einer Person im Papierkorb ab.
    Ohne ihn liess sich dort noch Meilenstein-Freitext anlegen.
    """
    facility_id = OutcomeGoal.objects.filter(pk=goal.pk).values_list("case__facility_id", flat=True).first()
    _assert_actor_facility(user, facility_id)
    ensure_module_enabled(facility_id, "goals")
    budget = _budget_change(Milestone, facility_id, time_budget_minutes)
    locked_goal = lock_goal_for_write(goal, closed_message=_closed_message(Milestone, None, budget))
    title = _validated_title(title)
    milestone = Milestone(
        goal=locked_goal,
        title=title,
        sort_order=sort_order,
        **budget,
    )
    milestone.save()
    return milestone


@transaction.atomic
def update_milestone(milestone, user, *, title, basis_token, time_budget_minutes=_BUDGET_UNSET):
    facility_id = Milestone.objects.filter(pk=milestone.pk).values_list("goal__case__facility_id", flat=True).first()
    _assert_actor_facility(user, facility_id)
    budget = _budget_change(Milestone, facility_id, time_budget_minutes)
    locked = lock_milestone_for_write(milestone, closed_message=_closed_message(Milestone, milestone.pk, budget))
    require_form_state(
        basis_token,
        locked,
        fields=_MILESTONE_FORM_FIELDS,
        salt=_MILESTONE_FORM_SALT,
        facility_id=facility_id,
    )
    fields = {"title": _validated_title(title), **budget}
    changed = [field for field, value in fields.items() if getattr(locked, field) != value]
    if changed:
        for field in changed:
            setattr(locked, field, fields[field])
        locked.save(update_fields=changed)
        audit_event(
            AuditLog.Action.MILESTONE_UPDATE,
            user=user,
            facility=locked.goal.case.facility,
            target_obj=locked,
            detail={"case_id": str(locked.goal.case_id), "changed_fields": changed},
        )
    return locked


@transaction.atomic
def toggle_milestone(milestone, user):
    """Toggle milestone completion. Sets/clears completed_at accordingly.

    Refs #2295: Umgeschaltet wird der FRISCH unter Sperre gelesene Stand —
    eine Umschaltung, die den Stand der alten Instanz fortschreibt, kehrt bei
    zwei gleichzeitigen Klicks zweimal dieselbe Richtung um. Geschrieben
    werden nur die beiden Statusspalten; der Meilenstein-Titel ist
    klientenbezogener Freitext, den die Tilgung ersetzt (``redact_case_goals``).

    Davor, ohne Sperre, die Einrichtung der handelnden Person
    (:func:`_assert_actor_facility`, Muster :func:`delete_milestone`); ein
    schon beim Vorlesen fehlender Meilenstein endet im Zustandsvertrag, bevor
    eine Zeile gesperrt wird.
    """
    _assert_actor_facility(
        user, Milestone.objects.filter(pk=milestone.pk).values_list("goal__case__facility_id", flat=True).first()
    )
    locked = lock_milestone_for_status_change(milestone)
    if locked.is_completed:
        locked.is_completed = False
        locked.completed_at = None
    else:
        locked.is_completed = True
        locked.completed_at = timezone.localdate()
    locked.save(update_fields=["is_completed", "completed_at"])
    milestone.refresh_from_db()
    return milestone


@transaction.atomic
def delete_milestone(milestone, user):
    """Delete a milestone + AuditLog + Activity.

    Milestones are lightweight, but the deletion is still a state-changing
    operation that must be auditable.

    Refs #2358: Geloescht wird die FRISCH unter dem Zustandsvertrag gesperrte
    Zeile (Person -> Fall -> Ziel -> Meilenstein,
    :func:`lock_milestone_for_write`) — nicht die Instanz von vor dem Klick.
    Das Art.-18-Gate ist die erste Stufe des Vertrags; zusaetzlich lehnt er
    eine Akte im Papierkorb, eine getilgte Akte, die Akte einer Person im
    Papierkorb und einen inzwischen verschwundenen Meilenstein ab — ohne
    Audit- und Zeitstrom-Zeile. Davor, ohne Sperre, die Einrichtung des
    Akteurs (:func:`_assert_actor_facility`).
    """
    _assert_actor_facility(
        user, Milestone.objects.filter(pk=milestone.pk).values_list("goal__case__facility_id", flat=True).first()
    )
    locked = lock_milestone_for_write(milestone)
    case = locked.goal.case
    facility = case.facility
    from core.retention.legal_holds import assert_record_unheld

    for contact in locked.linked_events.for_facility(facility).select_for_update().order_by("pk"):
        assert_record_unheld(contact)
    milestone_pk = str(locked.pk)
    audit_event(
        AuditLog.Action.MILESTONE_DELETE,
        user=user,
        facility=facility,
        target_type="Milestone",
        target_id=milestone_pk,
        # Refs #1751 (Punkt 5): kein Titel ins detail. Meilenstein-Titel sind
        # klientenbezogener Freitext (die Anonymisierung tilgt sie an
        # ``Milestone.title``); im append-only AuditLog ueberlebten sie sie.
        # Zuordnung bleibt vollstaendig ueber target_id + case_id.
        detail={"case_id": str(case.pk)},
    )
    log_activity(
        facility=facility,
        actor=user,
        verb=Activity.Verb.DELETED,
        target=locked,
        action=Activity.Action.MILESTONE_DELETED,
    )
    locked.delete()
