"""Episode writes with signed baselines, state guards and attributed audits."""

import logging
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext

from core.models import AuditLog, DocumentType, Episode
from core.modules import ensure_module_enabled
from core.services.audit import audit_event
from core.services.case.state_contract import CASE_WRITE_GONE_MESSAGE, lock_case_for_write
from core.services.config import prefetch_block_ordered_fields
from core.services.dynamic_data import (
    clean_dynamic_data,
    keep_hidden_stored_values,
    prefetch_orphan_field_templates,
    resolve_entity_document_type,
)
from core.services.dynamic_protection import lock_dynamic_protection
from core.services.entity_details import refuse_hidden_source_values, require_confirmed_type_loss
from core.services.form_state import require_form_state, sign_form_state
from core.services.submitted_values import refuse_lost_values

logger = logging.getLogger(__name__)


def episode_cards_context(case, user, events, selected_contact_id=None, *, include_candidates=False):
    """Use the case file's visible contacts with their already resolved duration_minutes."""
    episodes = list(
        case.episodes.filter(is_deleted=False)
        .select_related("document_type")
        .prefetch_related(prefetch_block_ordered_fields())
        .order_by("-started_at", "pk")
    )
    if not episodes:
        return {"episodes": episodes, "episodes_running": 0}
    # Each card shows the removed fields of its type, too; read their templates once (Refs #3367).
    prefetch_orphan_field_templates(episodes)

    contacts = list(events)
    show_total = "time_budget" in user.facility_features
    by_episode = defaultdict(list)
    for contact in contacts:
        if contact.episode_id is not None:
            by_episode[contact.episode_id].append(contact)
    for episode in episodes:
        episode.contacts = by_episode[episode.pk]
        count = len(episode.contacts)
        episode.contact_count = ngettext("%(count)s Kontakt", "%(count)s Kontakte", count) % {"count": count}
        if show_total:
            episode.contact_minutes = sum(contact.duration_minutes or 0 for contact in episode.contacts)
        episode.candidate_contacts = (
            [contact for contact in contacts if contact.episode_id != episode.pk] if include_candidates else []
        )

    selected_contact = next((contact for contact in contacts if str(contact.pk) == selected_contact_id), None)
    suggested_episode_id = None
    if selected_contact is not None:
        contact_date = timezone.localdate(selected_contact.occurred_at)
        matching = next(
            (
                episode
                for episode in episodes
                if episode.started_at <= contact_date and (episode.ended_at is None or episode.ended_at >= contact_date)
            ),
            None,
        )
        if matching is not None:
            suggested_episode_id = matching.pk
    return {
        "episodes": episodes,
        "episodes_running": sum(episode.ended_at is None for episode in episodes),
        "episode_selected_contact": selected_contact,
        "suggested_episode_id": suggested_episode_id,
    }


@transaction.atomic
def set_event_episode(case, contact, user, *, episode=None):
    """Replace the contact's episode link using the shared case-contact lock."""
    from core.services.case.cases import lock_case_contact_for_link

    locked, current_case = lock_case_contact_for_link(case, contact, user, feature="episodes")
    episode_id = episode.pk if episode is not None else None
    if (
        episode_id is not None
        and not Episode.objects.filter(pk=episode_id, case=current_case, is_deleted=False).exists()
    ):
        raise ValidationError(_("Die Episode gehört nicht zu diesem Fall."))
    if locked.episode_id == episode_id:
        return locked

    detail_episode_id = episode_id if episode_id is not None else locked.episode_id
    locked.episode_id = episode_id
    locked.save(update_fields=["episode", "updated_at"])
    audit_event(
        AuditLog.Action.EVENT_EPISODE_ASSIGNED if episode_id is not None else AuditLog.Action.EVENT_EPISODE_REMOVED,
        user=user,
        facility=current_case.facility,
        target_obj=locked,
        detail={"case_id": str(current_case.pk), "episode_id": str(detail_episode_id)},
    )
    return locked


# Wortlaut wie die Vorpruefung der View und die Statuspruefung am Modell.
EPISODE_CASE_NOT_OPEN_MESSAGE = _("Episoden können nur für offene Fälle erstellt werden.")

#: Allowlist (Muster ``update_case``, Refs #734/#1786): verhindert
#: Mass-Assignment durch versehentlich durchgereichte Felder — insbesondere
#: ``case`` (ein Umhaengen der Episode in einen fremden Fall) und die
#: Soft-Delete-Marker.
_UPDATABLE_FIELDS = frozenset({"title", "started_at", "ended_at", "document_type", "data_json"})
_EPISODE_STATE_FIELDS = (_UPDATABLE_FIELDS - {"document_type"}) | {"document_type_id"}
_EPISODE_DOCUMENT_TYPE_ERROR = _("Der Dokumentationstyp muss für Episoden gelten.")


def validate_episode_dates(started_at, ended_at):
    """Reject reversed dates without imposing a limit on future dates."""
    if started_at is not None and ended_at is not None and ended_at < started_at:
        raise ValidationError({"ended_at": _("Das Ende darf nicht vor dem Beginn liegen.")})


_EPISODE_STATE_SALT = "core.episode.form_state"


def episode_basis_token(episode):
    """Sign all editable episode fields, bound to episode and facility."""
    return sign_form_state(
        episode, fields=_EPISODE_STATE_FIELDS, facility_id=episode.case.facility_id, salt=_EPISODE_STATE_SALT
    )


def _episode_facility_id(episode):
    """Einrichtung der Akte einer Episode — ungesperrt gelesen.

    Die Einrichtung einer Akte ist unveraenderlich; der Vergleich mit der
    Einrichtung der handelnden Person braucht also keinen frischen Stand und
    sperrt nichts ueber die Mandantengrenze hinweg.

    Fehlt die Episodenzeile, endet der Aufruf HIER — vor jeder Sperre und
    fuer jede handelnde Person. Ohne Zeile gibt es keine Einrichtung zum
    Vergleichen; liefe der Aufruf weiter, naehme auch eine Fachkraft aus
    einer anderen Einrichtung erst die Personen- und Fallsperre der Akte,
    bevor der Zustandsvertrag die fehlende Episode bemerkt (Muster
    :func:`~core.services.case.state_contract.lock_goal_for_write`). Eine
    Episode im Papierkorb bleibt Sache der gesperrten Neulesung — der Marker
    kann sich bis dahin noch aendern.
    """
    facility_id = Episode.objects.filter(pk=episode.pk).values_list("case__facility_id", flat=True).first()
    if facility_id is None:
        raise ValidationError(CASE_WRITE_GONE_MESSAGE)
    return facility_id


def _lock_episode_for_write(episode) -> Episode:
    """Die Episode fuer einen Schreibvorgang — Person -> Fall -> Episode, frisch und gesperrt.

    Person und Fall laufen durch den Zustandsvertrag
    (:func:`~core.services.case.state_contract.lock_case_for_write`): darin
    das Art.-18-Gate, der Widerruf der Person und Papierkorb/Tilgung des
    Falls. Danach die Episodenzeile, der Fallbezug steht IN der Bedingung.
    Fehlt sie oder liegt sie im Papierkorb, ist sie nicht mehr die Episode,
    auf die sich der Aufruf bezieht — Absage wie bei einer verschwundenen
    Fallzeile.
    """
    lock_case_for_write(episode.case)
    locked = Episode.objects.filter(pk=episode.pk, case_id=episode.case_id).select_for_update().first()
    if locked is None or locked.is_deleted:
        raise ValidationError(CASE_WRITE_GONE_MESSAGE)
    return locked


@transaction.atomic
def update_episode(episode, user, *, basis_token=None, confirm_data_loss=False, submitted=(), **fields):
    """Apply reviewed fields to the fresh locked row after the state contract."""
    for key in fields:
        if key not in _UPDATABLE_FIELDS:
            raise ValueError(f"Field '{key}' cannot be updated.")
    from core.services.case.goals import _assert_actor_facility

    facility_id = _episode_facility_id(episode)
    _assert_actor_facility(user, facility_id)
    lock_dynamic_protection(facility_id)
    locked = _lock_episode_for_write(episode)
    require_form_state(
        basis_token,
        locked,
        fields=_EPISODE_STATE_FIELDS,
        facility_id=locked.case.facility_id,
        salt=_EPISODE_STATE_SALT,
    )
    validate_episode_dates(fields.get("started_at", locked.started_at), fields.get("ended_at", locked.ended_at))
    effective_type = resolve_entity_document_type(
        locked.facility,
        fields.get("document_type", locked.document_type),
        entity_type=DocumentType.EntityType.EPISODE,
        use_default="document_type" not in fields,
    )
    refuse_lost_values(submitted, effective_type, user, stored_record=locked)
    if effective_type != locked.document_type:
        fields["document_type"] = effective_type
    if "document_type" in fields or "data_json" in fields:
        raw_data = fields.get("data_json", locked.data_json)
        if effective_type == locked.document_type:
            # A field restricted since the form was checked keeps its value (Refs #3386).
            raw_data = keep_hidden_stored_values(effective_type, user, raw_data, locked.data_json)
        else:
            # Like the form, refuse a type change that would drop a value the person may not read.
            refuse_hidden_source_values(locked, effective_type, user)
        fields["data_json"] = clean_dynamic_data(
            locked.facility,
            effective_type,
            raw_data,
            entity_type=DocumentType.EntityType.EPISODE,
            entity_type_error=_EPISODE_DOCUMENT_TYPE_ERROR,
            old_data=locked.data_json,
            keep_unassigned=effective_type == locked.document_type,
        )
    discarded_count = require_confirmed_type_loss(locked, effective_type, confirmed=confirm_data_loss)
    changed_fields = [key for key, value in fields.items() if getattr(locked, key) != value]
    if "document_type" in changed_fields and "data_json" not in changed_fields:
        changed_fields.append("data_json")
    if not changed_fields:
        return locked
    for key in changed_fields:
        setattr(locked, key, fields[key])
    locked.save(update_fields=changed_fields)
    audit_event(
        AuditLog.Action.EPISODE_UPDATE,
        user=user,
        facility=locked.case.facility,
        target_obj=locked,
        # Episode plaintext must not survive redaction in the append-only audit.
        detail=(
            {"case_id": str(locked.case_id), "changed_fields": changed_fields, "discarded_field_count": discarded_count}
            if discarded_count
            else {"case_id": str(locked.case_id), "changed_fields": changed_fields}
        ),
    )
    return locked


@transaction.atomic
def create_episode(
    case, user, *, title, started_at=None, ended_at=None, document_type=None, data_json=None, submitted=()
):
    """Episode anlegen — Service-Naht ueber ``Case.create_episode`` (Refs #2045).

    Das Anlegen lag bisher als reine Modell-Methode vor und wurde von der View
    direkt gerufen; damit gab es keinen Ort fuer das Art.-18-Gate ausser der
    View selbst — und ein View-Check ist genau das, was die Pruefung an den
    Loeschpfaden beanstandet hat. Diese duenne Naht gibt dem Gate den Platz im
    Service, ohne die Modell-Methode (fremdes Modul) anzufassen: Status-Guard und
    Feldsemantik bleiben unveraendert dort.

    Zuerst die Einrichtungsgrenze der handelnden Person (vor jeder Sperre,
    fail-closed), dann der Zustandsvertrag (Person -> Fall, frisch und
    gesperrt; :func:`~core.services.case.state_contract.lock_case_for_write`)
    — darin das Art.-18-Gate, der Widerruf der Person und Papierkorb/Tilgung
    des Falls. Die Instanz des Aufrufers stammt aus einem Lesevorgang vor der
    Sperre; angelegt wird deshalb an der FRISCH gesperrten Fallzeile.

    Ist der Fall dort nicht (mehr) offen, lehnt der Zustandsvertrag mit
    :data:`EPISODE_CASE_NOT_OPEN_MESSAGE` als ``ValidationError`` ab — am
    gesperrten Stand, vor der Modell-Methode. Die Absage traegt ihre Ursache
    so selbst: der Aufrufer muss sie nicht nachtraeglich aus einem erneuten,
    ungesperrten Blick auf den Fall erraten (der Fall kann inzwischen wieder
    offen sein), und die ``ValueError`` der Modell-Methode bleibt ein
    Programmfehler.
    """
    from core.services.case.goals import _assert_actor_facility

    _assert_actor_facility(user, case.facility_id)
    lock_dynamic_protection(case.facility_id)
    ensure_module_enabled(case.facility_id, "episodes")
    locked_case = lock_case_for_write(case, closed_message=EPISODE_CASE_NOT_OPEN_MESSAGE)
    started_at = started_at or timezone.localdate()
    validate_episode_dates(started_at, ended_at)
    document_type = resolve_entity_document_type(
        locked_case.facility, document_type, entity_type=DocumentType.EntityType.EPISODE, use_default=True
    )
    refuse_lost_values(submitted, document_type, user)
    cleaned = clean_dynamic_data(
        locked_case.facility,
        document_type,
        data_json,
        entity_type=DocumentType.EntityType.EPISODE,
        entity_type_error=_EPISODE_DOCUMENT_TYPE_ERROR,
    )
    return locked_case.create_episode(
        user=user,
        title=title,
        started_at=started_at,
        ended_at=ended_at,
        document_type=document_type,
        data_json=cleaned,
    )


@transaction.atomic
def close_episode(episode, user):
    """Episode abschliessen — Service-Naht ueber ``Episode.close`` (Refs #2045).

    Spiegel von :func:`create_episode`. ``user`` wird durchgereicht, obwohl die
    Modell-Methode ihn nicht braucht: der Aufrufer soll den Vorgang wie jede
    andere Mutation als Service-Aufruf mit Akteur schreiben, nicht als
    stillen ORM-Zugriff.

    Einrichtungsgrenze und Zustandsvertrag wie bei :func:`update_episode`.
    Abgeschlossen wird die FRISCH gesperrte Zeile: die uebergebene Instanz
    stammt aus einem Lesevorgang vor der Sperre, ihr ``ended_at`` sagt nicht,
    ob die Episode INZWISCHEN abgeschlossen ist — ein parallel gesetztes Ende
    bliebe sonst nicht stehen. Die Instanz des Aufrufers bekommt am Ende den
    neuen Stand und bleibt das zurueckgegebene Objekt (Muster ``close_case``).
    """
    from core.services.case.goals import _assert_actor_facility

    _assert_actor_facility(user, _episode_facility_id(episode))
    _lock_episode_for_write(episode).close()
    episode.refresh_from_db()
    return episode
