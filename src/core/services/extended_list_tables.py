"""Allowlisted fields and presentation preferences for fixed-schema CRM lists."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from uuid import UUID

from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _

from core.models import (
    Activity,
    AuditLog,
    Client,
    DeletionRequest,
    DocumentType,
    Facility,
    FieldTemplate,
    ImportJob,
    User,
    WorkItem,
)
from core.services.activity_list import active_time_filters, activity_object_types
from core.services.case.workitems import DONE_PERIOD_CHOICES, DUE_FILTER_CHOICES, STATUS_FILTER_CHOICES
from core.services.compliance.sensitivity import allowed_sensitivities_for_user
from core.services.list_periods import period_date
from core.services.user_access import manageable_users


@dataclass(frozen=True)
class TableColumn:
    label: str | Promise
    order_by: str | None = None
    link: bool = False
    visible: bool = True
    linkable: bool = True
    value_optional: bool = False


@dataclass(frozen=True)
class TableFilter:
    label: str | Promise
    choices: Iterable[tuple[object, str | Promise]] | Callable = ()
    date: bool = False
    validator: Callable | None = None
    default: str = ""

    def options(self, facility, user):
        if callable(self.choices):
            return self.choices(facility, user)
        return self.choices

    def normalize(self, value, facility, user):
        if not isinstance(value, str) or not value or len(value) > 255:
            return ""
        if self.validator:
            return self.validator(value, facility, user)
        if self.date:
            parsed = period_date(value)
            return str(parsed) if parsed else ""
        return value if any(value == str(key) for key, _ in self.options(facility, user)) else ""

    def value_label(self, value, facility, user):
        return next((label for key, label in self.options(facility, user) if str(key) == value), value)


@dataclass(frozen=True)
class TableSpec:
    route: str
    role: str
    columns: dict[str, TableColumn]
    filters: dict[str, TableFilter] = field(default_factory=dict)
    context_filters: dict[str, TableFilter] = field(default_factory=dict)
    quick_filters: tuple[str, ...] = ()
    record_links: bool = False

    @property
    def linkable_columns(self):
        if not self.record_links and not any(column.link for column in self.columns.values()):
            return set()
        return {key for key, column in self.columns.items() if column.linkable}

    @property
    def saved_filters(self):
        return {**self.filters, **self.context_filters}

    @property
    def is_system(self):
        return self.role == "is_super_admin"

    def check_access(self, facility, user):
        if not getattr(user, self.role, False):
            raise PermissionDenied
        if self.is_system:
            if facility is not None:
                raise Http404
        elif facility is None or user.facility_id != facility.pk:
            raise Http404


def _users(facility, user):
    if facility is None:
        if not user.is_super_admin:
            raise PermissionDenied
        users = User.objects.all()
    else:
        if user.facility_id != facility.pk:
            raise PermissionDenied
        users = manageable_users(facility)
    return [(item.pk, item.get_full_name() or item.get_username()) for item in users.order_by("username")]


def _facilities(facility, user):
    if facility is not None or not user.is_super_admin:
        raise PermissionDenied
    return Facility.objects.order_by("name").values_list("pk", "name")


def _audit_facilities(facility, user):
    return [("__null__", _("System")), *_facilities(facility, user)]


# The types the file overview can be narrowed to. Compared is the type the
# browser reported at upload, not the detected content.
ATTACHMENT_MIME_TYPES = (
    ("application/pdf", "PDF"),
    ("image/jpeg", "JPEG"),
    ("image/png", "PNG"),
    ("image/gif", "GIF"),
    ("image/webp", "WebP"),
    ("image/tiff", "TIFF"),
    ("image/bmp", "BMP"),
    ("image/svg+xml", "SVG"),
    ("image/heic", "HEIC"),
    ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "DOCX"),
    ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "XLSX"),
    ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "PPTX"),
    ("application/vnd.oasis.opendocument.text", "ODT"),
    ("application/vnd.oasis.opendocument.spreadsheet", "ODS"),
    ("application/vnd.oasis.opendocument.presentation", "ODP"),
    ("application/msword", "DOC"),
    ("application/vnd.ms-excel", "XLS"),
    ("text/plain", "TXT"),
    ("text/csv", "CSV"),
    ("application/zip", "ZIP"),
)
# Second names of a listed type. A file is stored under the name the browser
# reported; the upload check accepts each of these for the matching extension.
ATTACHMENT_MIME_ALIASES = {
    "image/jpeg": ("image/jpg",),
    "image/bmp": ("image/x-ms-bmp",),
    "application/zip": ("application/x-zip-compressed",),
}


def _document_types(facility, user):
    choices = (
        DocumentType.objects.for_facility(facility)
        .filter(
            is_active=True,
            sensitivity__in=allowed_sensitivities_for_user(user),
            fields__field_template__field_type=FieldTemplate.FieldType.FILE,
        )
        .distinct()
    )
    if not user.is_staff_or_above or "cases" not in user.facility_features:
        choices = choices.exclude(entity_type=DocumentType.EntityType.CASE)
    return choices.order_by("name").values_list("pk", "name")


def _attachment_context_filter(model):
    def normalize(value, facility, user):
        try:
            identifier = UUID(value)
        except ValueError:
            return ""
        if model == "client":
            queryset = Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True)
        elif model == "case" and user.is_staff_or_above and "cases" in user.facility_features:
            from core.services.case import cases_with_live_client

            queryset = cases_with_live_client().for_facility(facility)
        elif model == "event":
            from core.services.events.feed import events_for_feed_read

            queryset = events_for_feed_read(facility, user)
        else:
            return ""
        return str(identifier) if queryset.filter(pk=identifier).exists() else ""

    return normalize


def _removed_attachments(value, facility, user):
    return "1" if value == "1" and user.is_lead_or_admin else ""


def _activity_objects(facility, user):
    return activity_object_types(user).items()


def _activity_shifts(facility, user):
    return active_time_filters(facility).values_list("pk", "label")


def _workitem_assignees(facility, user):
    return [("all", _("Alle")), ("me", _("Mir zugewiesen")), *_users(facility, user)]


ASSISTANT = "is_assistant_or_above"
LEAD = "is_lead_or_admin"
ADMIN = "is_facility_admin"
SYSTEM = "is_super_admin"
ACTIVE = (("true", _("Aktiv")), ("false", _("Inaktiv")))
HOLD_STATUS = (("all", _("Alle")), ("active", _("Aktiv")), ("expired", _("Abgelaufen")), ("dismissed", _("Aufgehoben")))
ID = TableColumn(_("ID"), "pk")
LINKED_ID = TableColumn(_("ID"), "pk", link=True)
ENTITY_TYPE = TableFilter(_("Entität"), DocumentType.EntityType.choices)
AUDIT_COLUMNS = {
    "id": LINKED_ID,
    "timestamp": TableColumn(_("Zeitstempel"), "timestamp", link=True),
    "user": TableColumn(_("Benutzer"), "user__username", value_optional=True),
    "action": TableColumn(_("Aktion"), "action"),
    "target_type": TableColumn(_("Zieltyp"), "target_type", value_optional=True),
    "target_id": TableColumn(_("Ziel-ID"), "target_id", value_optional=True),
    "detail": TableColumn(_("Details"), value_optional=True),
    "ip_address": TableColumn(_("IP"), "ip_address", value_optional=True),
}
AUDIT_FILTERS = {
    "action": TableFilter(_("Aktion"), AuditLog.Action.choices),
    "user": TableFilter(_("Benutzer"), _users),
    "date_from": TableFilter(_("Von"), date=True),
    "date_to": TableFilter(_("Bis"), date=True),
}
TRASH_COLUMNS = {
    "deleted_at": TableColumn(_("Gelöscht am"), "deleted_at"),
    "deleted_by": TableColumn(_("Gelöscht von"), "deleted_by__username"),
}
CREATOR = TableColumn(_("Erstellt von"), "created_by__username", value_optional=True)
EXTENDED_LISTS = {
    "doctype": TableSpec(
        "config_doctype_list",
        ADMIN,
        {
            "id": LINKED_ID,
            "name": TableColumn(_("Name"), "name", link=True),
            "slug": TableColumn(_("Slug"), "slug"),
            "entity_type": TableColumn(_("Entität"), "entity_type"),
            "system_type": TableColumn(_("Systemtyp"), "system_type", value_optional=True),
            "event_count": TableColumn(_("Ereignisse"), "event_count"),
            "is_active": TableColumn(_("Status"), "is_active"),
        },
        {"entity_type": ENTITY_TYPE, "is_active": TableFilter(_("Status"), ACTIVE)},
    ),
    "quick_templates": TableSpec(
        "config_quick_template_list",
        ADMIN,
        {
            "name": TableColumn(_("Name"), "name"),
            "id": LINKED_ID,
            "entity_type": TableColumn(_("Bereich"), "document_type__entity_type"),
            "document_type": TableColumn(_("Dokumentationstyp"), "document_type__name"),
            "prefilled_count": TableColumn(_("Vorbelegte Felder")),
            "is_active": TableColumn(_("Status"), "is_active"),
        },
        {"entity_type": ENTITY_TYPE, "is_active": TableFilter(_("Status"), ACTIVE)},
        context_filters={"document_type": TableFilter(_("Dokumentationstyp"), _document_types)},
    ),
    "audit": TableSpec("audit_log", ADMIN, AUDIT_COLUMNS, AUDIT_FILTERS),
    "system_audit": TableSpec(
        "system_audit_list",
        SYSTEM,
        {
            **{key: AUDIT_COLUMNS[key] for key in ("id", "timestamp", "user", "action")},
            "facility": TableColumn(_("Einrichtung"), "facility__name"),
            **{key: AUDIT_COLUMNS[key] for key in ("target_type", "ip_address")},
        },
        {
            **AUDIT_FILTERS,
            "facility": TableFilter(_("Einrichtung"), _audit_facilities),
            "critical": TableFilter(
                _("Kritische Aktionen"), (("system", _("System")), ("compliance", _("Datenschutz")))
            ),
            "hours": TableFilter(_("Zeitraum"), (("24", _("Letzte 24 Stunden")),)),
        },
    ),
    "attachments": TableSpec(
        "attachment_list",
        ASSISTANT,
        {
            "id": LINKED_ID,
            "filename": TableColumn(_("Dateiname"), link=True),
            "file_size": TableColumn(_("Größe"), "file_size", value_optional=True),
            "mime_type": TableColumn(_("Typ"), "mime_type", value_optional=True),
            "document_type": TableColumn(_("Dokumentationstyp"), value_optional=True),
            "owner": TableColumn(_("Zugeordnet zu"), linkable=False),
            "client": TableColumn(_("Person"), value_optional=True),
            "created_at": TableColumn(_("Datum"), "created_at"),
            "created_by": TableColumn(_("Erstellt von"), "created_by__username", visible=False, value_optional=True),
        },
        {
            "document_type": TableFilter(_("Dokumentationstyp"), _document_types),
            "mime_type": TableFilter(_("Dateityp"), ATTACHMENT_MIME_TYPES),
        },
        context_filters={
            "client": TableFilter(_("Person"), validator=_attachment_context_filter("client")),
            "case": TableFilter(_("Fall"), validator=_attachment_context_filter("case")),
            "event": TableFilter(_("Kontakt"), validator=_attachment_context_filter("event")),
            "removed": TableFilter(_("Entfernte Dateien"), (("1", _("Ja")),), validator=_removed_attachments),
        },
    ),
    "imports": TableSpec(
        "import_list",
        ADMIN,
        {
            "id": LINKED_ID,
            "created_at": TableColumn(_("Angelegt"), "created_at", link=True),
            "target_type": TableColumn(_("Zieltyp"), "target_type"),
            "status": TableColumn(_("Status"), "status"),
            "created_by": CREATOR,
        },
        {
            "target_type": TableFilter(_("Zieltyp"), ImportJob.TargetType.choices),
            "status": TableFilter(_("Status"), ImportJob.Status.choices),
        },
    ),
    "activities": TableSpec(
        "activity_list",
        ASSISTANT,
        {
            "id": TableColumn(_("ID"), "pk", link=True, visible=False),
            "occurred_at": TableColumn(_("Zeitpunkt"), "occurred_at", link=True),
            "verb": TableColumn(_("Aktion"), "verb"),
            "person": TableColumn(_("Person")),
            "description": TableColumn(_("Beschreibung"), linkable=False),
            "created_by": TableColumn(_("Ausgeführt von"), "actor__username"),
        },
        {
            "verb": TableFilter(_("Aktion"), Activity.Verb.choices),
            "object_type": TableFilter(_("Objekttyp"), _activity_objects),
            "date_from": TableFilter(_("Von"), date=True),
            "date_to": TableFilter(_("Bis"), date=True),
            "time_filter": TableFilter(_("Schicht"), _activity_shifts),
        },
        context_filters={"day_window": TableFilter(_("Tag und Schicht"), (("1", _("An")),))},
        quick_filters=("verb", "object_type"),
    ),
    "workitems": TableSpec(
        "workitem_inbox",
        ASSISTANT,
        {
            "title": TableColumn(_("Titel"), link=True),
            "due_date": TableColumn(_("Fälligkeit")),
            "remind_at": TableColumn(_("Wiedervorlage")),
            "recurrence": TableColumn(_("Wiederholung")),
            "priority": TableColumn(_("Priorität")),
            "item_type": TableColumn(_("Typ")),
            "client": TableColumn(_("Person"), linkable=False),
            "assigned_to": TableColumn(_("Zugewiesen an")),
        },
        context_filters={
            "item_type": TableFilter(_("Typ"), WorkItem.ItemType.choices),
            "priority": TableFilter(_("Priorität"), WorkItem.Priority.choices),
            "assigned_to": TableFilter(_("Zugewiesen an"), _workitem_assignees),
            "due": TableFilter(_("Fälligkeit"), DUE_FILTER_CHOICES),
            "status": TableFilter(_("Status"), STATUS_FILTER_CHOICES),
            "done_period": TableFilter(_("Zeitraum (Erledigt)"), DONE_PERIOD_CHOICES),
        },
    ),
    "clients_trash": TableSpec(
        "client_trash",
        ADMIN,
        {
            "id": ID,
            "pseudonym": TableColumn(_("Pseudonym"), "pseudonym"),
            "created_by": TableColumn(_("Erstellt von"), "created_by__username", visible=False),
            **TRASH_COLUMNS,
        },
    ),
    "cases_trash": TableSpec(
        "case_trash",
        ADMIN,
        {
            "id": ID,
            "title": TableColumn(_("Titel"), "title"),
            "client": TableColumn(_("Person"), "client__pseudonym"),
            "created_by": TableColumn(_("Erstellt von"), "created_by__username", visible=False),
            **TRASH_COLUMNS,
        },
    ),
    "knowledge_trash": TableSpec(
        "knowledge_trash",
        ADMIN,
        {
            "title": TableColumn(_("Titel")),
            "status": TableColumn(_("Vorheriger Status")),
            **TRASH_COLUMNS,
            "deadline": TableColumn(_("Fristablauf")),
        },
    ),
    "deletion_requests": TableSpec(
        "deletion_request_list",
        "can_access_deletion_requests",
        {
            "reason": TableColumn(_("Begründung")),
            "requested_by": TableColumn(_("Beantragt von"), "requested_by__username"),
            "created_at": TableColumn(_("Erstellt am"), "created_at"),
            "reviewed_by": TableColumn(_("Geprüft von"), "reviewed_by__username"),
            "reviewed_at": TableColumn(_("Geprüft am"), "reviewed_at"),
        },
        {
            "status": TableFilter(_("Status"), DeletionRequest.Status.choices, default=DeletionRequest.Status.PENDING),
            "target_type": TableFilter(_("Zieltyp"), DeletionRequest.TargetType.choices),
        },
    ),
    "knowledge_holds": TableSpec(
        "knowledge_hold_list",
        ADMIN,
        {
            "target_id": TableColumn(_("Artikel-ID"), "target_id"),
            "created_at": TableColumn(_("Gesetzt am"), "created_at"),
            "review_on": TableColumn(_("Wiedervorlage"), "review_on", value_optional=True),
        },
        record_links=True,
    ),
    "facility_holds": TableSpec(
        "facility_legal_hold_list",
        ADMIN,
        {
            "target_type": TableColumn(_("Zieltyp"), "target_type"),
            "target_id": TableColumn(_("Datensatz"), "target_id", link=True),
            "status": TableColumn(_("Status")),
            "review_on": TableColumn(_("Wiedervorlage oder Ablauf"), "review_on", value_optional=True),
            "created_by": TableColumn(_("Gesetzt von"), "created_by__username", value_optional=True),
            "created_at": TableColumn(_("Gesetzt am"), "created_at"),
        },
        {
            "target_type": TableFilter(
                _("Zieltyp"),
                (
                    ("Client", _("Person")),
                    ("Case", _("Fall")),
                    ("Event", _("Kontakt")),
                    ("Activity", _("Aktivität")),
                    ("KnowledgeArticle", _("Artikel")),
                ),
            ),
            "status": TableFilter(_("Status"), HOLD_STATUS),
        },
    ),
    "system_holds": TableSpec(
        "system_legal_hold_list",
        SYSTEM,
        {
            "id": ID,
            "facility": TableColumn(_("Einrichtung"), "facility__name"),
            "target_type": TableColumn(_("Zieltyp"), "target_type"),
            "target_id": TableColumn(_("Ziel-ID"), "target_id"),
            "created_by": TableColumn(_("Gesetzt von"), "created_by__username"),
            "reason": TableColumn(_("Begründung")),
            "created_at": TableColumn(_("Erstellt am"), "created_at"),
            "status": TableColumn(_("Status")),
            "expires_at": TableColumn(_("Ablauf"), "expires_at"),
        },
        {
            "facility": TableFilter(_("Einrichtung"), _facilities),
            "status": TableFilter(
                _("Status"), tuple(choice for choice in HOLD_STATUS if choice[0] in ("active", "dismissed"))
            ),
        },
    ),
    "report_releases": TableSpec(
        "statistics_report_releases",
        LEAD,
        {
            "timestamp": TableColumn(_("Herausgegeben am"), "timestamp"),
            "artifact": TableColumn(_("Artefakt")),
            "period": TableColumn(_("Berichtszeitraum")),
            "recipient": TableColumn(_("Empfänger")),
            "purpose": TableColumn(_("Zweck")),
        },
    ),
    "user_access": TableSpec(
        "user_access_list",
        ADMIN,
        {
            "id": TableColumn(_("ID"), "user.pk", link=True),
            "user": TableColumn(_("Person"), "user.username", link=True),
            "role": TableColumn(_("Rolle"), "user.role"),
            "status": TableColumn(_("Status"), "user.is_active"),
            "security": TableColumn(_("Sicherheit")),
        },
        {
            "role": TableFilter(
                _("Rolle"),
                tuple((value, label) for value, label in User.Role.choices if value != User.Role.SUPER_ADMIN),
            ),
            "is_active": TableFilter(_("Status"), ACTIVE),
        },
    ),
    "system_lockouts": TableSpec(
        "system_lockout_list",
        SYSTEM,
        {
            "id": TableColumn(_("ID"), "user.pk"),
            "user": TableColumn(_("Benutzer"), "user.username"),
            "facility": TableColumn(_("Einrichtung"), "user.facility.name"),
            "fail_count": TableColumn(_("Fehlversuche"), "fail_count"),
            "last_attempt": TableColumn(_("Letzter Versuch"), "last_attempt"),
            "last_ip": TableColumn(_("IP"), "last_ip"),
        },
    ),
    "system_organization": TableSpec(
        "system_organization",
        SYSTEM,
        {
            "id": ID,
            "name": TableColumn(_("Name"), "name"),
            "description": TableColumn(_("Beschreibung"), "description"),
            "is_active": TableColumn(_("Aktiv"), "is_active"),
            "created_at": TableColumn(_("Erstellt am"), "created_at"),
        },
        {"is_active": TableFilter(_("Aktiv"), ACTIVE)},
    ),
    "system_retention": TableSpec(
        "system_retention",
        SYSTEM,
        {
            "id": TableColumn(_("ID"), "facility.pk"),
            "facility": TableColumn(_("Einrichtung"), "facility.name"),
            "count_pending": TableColumn(_("Ausstehend"), "count_pending"),
            "count_approved": TableColumn(_("Freigegeben"), "count_approved"),
            "count_held": TableColumn(_("Legal Hold"), "count_held"),
            "count_deferred": TableColumn(_("Zurückgestellt"), "count_deferred"),
            "count_rejected": TableColumn(_("Abgelehnt"), "count_rejected"),
            "next_due_date": TableColumn(_("Nächste Frist"), "next_due_date"),
            "overdue_count": TableColumn(_("Überfällig"), "overdue_count"),
        },
    ),
}


def list_facility(request, kind):
    """Return the facility a list's settings and filters are scoped to.

    A system list belongs to the role, not to a facility: its settings are
    stored without one, whichever facility the system account is assigned to.
    Every other list stays with the facility of the request.
    """
    spec = EXTENDED_LISTS.get(kind)
    return None if spec and spec.is_system else request.current_facility


def table_layout(kind, layout=None):
    spec = EXTENDED_LISTS[kind]
    layout = layout if isinstance(layout, dict) else {}
    linkable = {f"own:base:{key}" for key in spec.linkable_columns}
    default_links = [f"own:base:{key}" for key, column in spec.columns.items() if column.link][:1]
    return {
        "quick_filters": _ordered_subset(layout.get("quick_filters", list(spec.quick_filters)), spec.filters),
        "linked_columns": _ordered_subset(layout.get("linked_columns", default_links), linkable),
        "pinned_filters": _ordered_subset(layout.get("pinned_filters", []), limit=25),
    }


def _ordered_subset(values, allowed=None, *, limit=100):
    if not isinstance(values, list):
        return []
    return list(
        dict.fromkeys(
            value
            for value in values
            if isinstance(value, str) and len(value) <= 300 and (allowed is None or value in allowed)
        )
    )[:limit]
