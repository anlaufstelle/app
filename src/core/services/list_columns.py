"""Fixed column catalogues and page-batched, role-checked list output."""

from collections import defaultdict
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.db.models.functions import JSONObject
from django.http import Http404
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from core.models import Attachment, AuditLog, Client, DocumentTypeField, FieldTemplate, PersonalListColumns
from core.modules import LIST_KIND_MODULES
from core.packages.catalog import translate_standard_field_label
from core.services.account_labels import account_label
from core.services.audit import log_audit_after_read
from core.services.case import cases_with_live_client
from core.services.compliance import user_can_see_document_type, user_can_see_field
from core.services.dynamic_data import _display_entry
from core.services.events.feed import events_for_feed_read, last_contact_time
from core.services.extended_list_tables import EXTENDED_LISTS, list_facility, table_layout
from core.services.json_keys import ObjectKey

LIST_ROUTES = {
    "clients": "client_list",
    "events": "event_list",
    "cases": "case_list",
    "field_templates": "config_fieldtemplate_list",
    "knowledge": "knowledge_editorial",
    "attachments": "attachment_list",
    "imports": "import_list",
    "clients_trash": "client_trash",
    "cases_trash": "case_trash",
}
ENTITY = {
    "clients": "client",
    "events": "event",
    "cases": "case",
    "field_templates": "field_template",
    "knowledge": "knowledge",
}
IDENTIFIER_COLUMN = "own:base:id"
RECORD_LINK_LISTS = frozenset(ENTITY) - {"knowledge"}
CREATOR_COLUMN = "own:base:created_by"
EDITORIAL_TITLE_COLUMN = "own:base:title"
CREATOR_LABEL = gettext_lazy("Erstellt von")
CASE_BUDGET_COLUMNS = {
    "own:budget:planned": gettext_lazy("Soll"),
    "own:budget:used": gettext_lazy("Ist"),
    "own:budget:remaining": gettext_lazy("Rest"),
}
LEGACY_CREATOR_LISTS = frozenset(LIST_ROUTES).difference(ENTITY)
CREATOR_ONLY_LISTS = LEGACY_CREATOR_LISTS.difference(EXTENDED_LISTS)
LIST_ROUTES.update({kind: spec.route for kind, spec in EXTENDED_LISTS.items()})
BASE_FIELDS = {
    "client": [
        ("pseudonym", gettext_lazy("Pseudonym")),
        ("stage", gettext_lazy("Stufe")),
        ("age", gettext_lazy("Alter")),
        ("document_type", gettext_lazy("Dokumentationstyp")),
        ("last_contact", gettext_lazy("Letzter sichtbarer Kontakt")),
        ("created_at", gettext_lazy("Erstellt")),
        ("created_by", CREATOR_LABEL),
    ],
    "event": [
        ("occurred_at", gettext_lazy("Zeitpunkt")),
        ("document_type", gettext_lazy("Dokumentationstyp")),
        ("is_anonymous", gettext_lazy("Anonym")),
        ("created_by", gettext_lazy("Erfasst von")),
    ],
    "case": [
        ("title", gettext_lazy("Titel")),
        ("status", gettext_lazy("Status")),
        ("document_type", gettext_lazy("Dokumentationstyp")),
        ("lead_user", gettext_lazy("Fallverantwortlich")),
        ("created_at", gettext_lazy("Erstellt")),
        ("created_by", CREATOR_LABEL),
    ],
    "knowledge": [
        ("title", gettext_lazy("Titel")),
        ("document_type", gettext_lazy("Dokumentationstyp")),
        ("category", gettext_lazy("Kategorie")),
        ("status", gettext_lazy("Status")),
        ("updated_at", gettext_lazy("Zuletzt geändert am")),
        ("created_by", CREATOR_LABEL),
    ],
    "field_template": [
        ("name", gettext_lazy("Name")),
        ("slug", gettext_lazy("Slug")),
        ("field_type", gettext_lazy("Typ")),
        ("sensitivity", gettext_lazy("Stufe")),
        ("usage", gettext_lazy("Verwendung")),
        ("used_in", gettext_lazy("Verwendet in")),
        ("is_active", gettext_lazy("Status")),
        ("show_in_read_views", gettext_lazy("In Leseansichten")),
        ("is_searchable", gettext_lazy("In der Suche")),
        ("is_filterable", gettext_lazy("Filterbar")),
    ],
}
# Columns of an event row that have a counterpart in the shared feed row (#3318).
EVENT_FEED_COLUMNS = {
    "own:base:occurred_at": "time",
    "own:base:document_type": "type",
    "client:base:pseudonym": "person",
    "own:base:created_by": "by",
}
DEFAULT_KEYS = {
    "clients": ["own:base:pseudonym", "own:base:stage", "own:base:age", "own:base:last_contact"],
    "events": [
        "own:base:occurred_at",
        "own:base:document_type",
        "client:base:pseudonym",
        "case:base:title",
        "own:base:created_by",
    ],
    "cases": [
        "own:base:title",
        "client:base:pseudonym",
        "own:base:status",
        "own:base:lead_user",
        "own:base:created_at",
    ],
    "field_templates": [
        "own:base:name",
        "own:base:slug",
        "own:base:field_type",
        "own:base:sensitivity",
        "own:base:usage",
        "own:base:is_active",
    ],
    "attachments": [],
    "knowledge": [EDITORIAL_TITLE_COLUMN, "own:base:category", "own:base:status", "own:base:updated_at"],
    "imports": [CREATOR_COLUMN],
    "clients_trash": [],
    "cases_trash": [],
}


class ColumnsConflictError(Exception):
    """A newer preference must not be overwritten by an old editor."""


def _access(facility, user, kind):
    if kind in LIST_KIND_MODULES and LIST_KIND_MODULES[kind] not in user.facility_features:
        raise Http404
    if kind in EXTENDED_LISTS:
        EXTENDED_LISTS[kind].check_access(facility, user)
        return
    if kind not in LIST_ROUTES or not facility or user.facility_id != facility.pk:
        raise Http404
    if (
        not user.is_assistant_or_above
        or kind == "cases"
        and not user.is_staff_or_above
        or kind in ("field_templates", "imports", "clients_trash", "cases_trash")
        and not user.is_facility_admin
        or kind == "knowledge"
        and not user.is_lead_or_admin
    ):
        raise PermissionDenied


def _sources(kind, user):
    sources = {"own": ENTITY[kind]}
    if kind in ("events", "cases") and "clients" in user.facility_features:
        sources["client"] = "client"
    if kind == "events" and user.is_staff_or_above and "cases" in user.facility_features:
        sources["case"] = "case"
    return sources


def _source_label(source):
    return {"own": _("Eigene Angaben"), "client": _("Person · aktuell"), "case": _("Fall · aktuell")}[source]


def hidden_budget_columns(kind, user):
    if kind == "cases" and "time_budget" not in user.facility_features:
        return CASE_BUDGET_COLUMNS.keys()
    return ()


def preserve_hidden_budget_columns(columns, previous, hidden):
    if not hidden:
        return columns
    columns = list(columns)
    for index, key in enumerate(previous):
        if key in hidden and key not in columns:
            columns.insert(index, key)
    return columns


def column_catalogue(facility, user, kind, *, include_hidden_budget=False):
    _access(facility, user, kind)
    if kind in EXTENDED_LISTS:
        spec = EXTENDED_LISTS[kind]
        linkable = spec.linkable_columns
        return {
            f"own:base:{key}": {
                "key": f"own:base:{key}",
                "kind": "base",
                "base": key,
                "label": column.label,
                "group": _source_label("own"),
                "order_by": column.order_by,
                "linkable": key in linkable,
            }
            for key, column in spec.columns.items()
        }
    if kind in CREATOR_ONLY_LISTS:
        return {
            CREATOR_COLUMN: {
                "key": CREATOR_COLUMN,
                "source": "own",
                "kind": "base",
                "base": "created_by",
                "label": CREATOR_LABEL,
                "group": _source_label("own"),
            }
        }
    sources = _sources(kind, user)
    labels = {source: _source_label(source) for source in sources}
    catalogue = {}
    for source, entity in sources.items():
        fields = [*BASE_FIELDS[entity], ("id", _("ID"))] if source == "own" else BASE_FIELDS[entity]
        for key, label in fields:
            if source != "own" and key in ("lead_user", "last_contact", "created_by"):
                continue
            token = f"{source}:base:{key}"
            title = label if source == "own" else f"{labels[source]} · {label}"
            catalogue[token] = {
                "key": token,
                "source": source,
                "entity": entity,
                "kind": "base",
                "base": key,
                "label": title,
                "group": labels[source],
                "current": source != "own",
                "linkable": True,
            }
    if kind == "cases" and (include_hidden_budget or not hidden_budget_columns(kind, user)):
        catalogue.update(
            {
                key: {
                    "key": key,
                    "source": "own",
                    "entity": "case",
                    "kind": "budget",
                    "base": key.rsplit(":", 1)[-1],
                    "label": label,
                    "group": _("Zeitbudget"),
                    "linkable": False,
                }
                for key, label in CASE_BUDGET_COLUMNS.items()
            }
        )
    if kind == "field_templates":
        return catalogue
    assignments = (
        DocumentTypeField.objects.filter(
            document_type__facility=facility,
            field_template__facility=facility,
            document_type__entity_type__in=set(sources.values()),
            field_template__show_in_read_views=True,
        )
        .select_related("document_type", "field_template", "field_group")
        .order_by("document_type__name", "sort_order")
    )
    for assignment in assignments:
        doc, field = assignment.document_type, assignment.field_template
        if kind == "knowledge":
            from core.services.knowledge_schema import FIELD_TYPES, article_field_supported

            if field.slug in FIELD_TYPES or not field.is_active or not article_field_supported(field):
                continue
        if not user_can_see_document_type(user, doc) or not user_can_see_field(
            user, doc.sensitivity, field.sensitivity
        ):
            continue
        for source, entity in sources.items():
            if entity != doc.entity_type:
                continue
            label = translate_standard_field_label(field.name)
            for bound in (False, True):
                token = f"{source}:field:{field.pk}" + (f":{doc.pk}" if bound else "")
                title = f"{labels[source]} · " + (f"{doc.name} · " if bound else "") + str(label)
                group_label = doc.name if bound else _("Alle passenden Typen")
                group = f"{labels[source]} · {group_label}"
                if bound and assignment.field_group:
                    group += f" · {assignment.field_group.name}"
                catalogue[token] = {
                    "key": token,
                    "source": source,
                    "entity": entity,
                    "kind": "field",
                    "field": field,
                    "type_id": doc.pk if bound else None,
                    "label": title,
                    "group": group,
                    "current": source != "own",
                    "linkable": field.field_type != FieldTemplate.FieldType.FILE,
                }
    return catalogue


def _preference(facility, user, kind):
    _access(facility, user, kind)
    return PersonalListColumns.objects.for_facility(facility).filter(owner=user, list_kind=kind)


def editorial_linked_columns(columns, selected=None):
    if not isinstance(selected, list):
        selected = [EDITORIAL_TITLE_COLUMN]
    return [key for key in columns if key in selected]


def save_columns(
    facility, user, kind, columns, *, preference_id, revision, reset=False, linked_columns=None, layout=None
):
    preferences = _preference(facility, user, kind)
    catalogue = column_catalogue(facility, user, kind)
    if (
        not isinstance(columns, list)
        or any(not isinstance(key, str) for key in columns)
        or len(set(columns)) != len(columns)
    ):
        raise ValidationError(_("Ungültige Spaltenauswahl."))
    try:
        with transaction.atomic():
            current = preferences.select_for_update().first()
            if (current.pk if current else None, current.revision if current else 0) != (preference_id, revision):
                raise ColumnsConflictError
            allowed = set(catalogue) | set(current.columns if current else [])
            if any(key not in allowed for key in columns):
                raise ValidationError(_("Eine gewählte Angabe ist nicht verfügbar."))
            if reset:
                if current:
                    current.delete()
                return None
            if current is None:
                current = PersonalListColumns(facility=facility, owner=user, list_kind=kind)
            else:
                current.revision += 1
            current.columns = preserve_hidden_budget_columns(
                columns, current.columns, hidden_budget_columns(kind, user)
            )
            if kind == "knowledge" and linked_columns is not None:
                current.linked_columns = editorial_linked_columns(
                    [key for key in columns if key in catalogue], linked_columns
                )
            if layout is not None and kind in EXTENDED_LISTS:
                current.layout = table_layout(kind, layout)
            if layout is not None and kind in RECORD_LINK_LISTS:
                current.layout = record_link_layout(layout)
            current.save()
            return current
    except IntegrityError as exc:
        raise ColumnsConflictError from exc


def record_link_layout(layout=None):
    keys = layout.get("linked_columns") if isinstance(layout, dict) else None
    if not isinstance(keys, list):
        keys = [IDENTIFIER_COLUMN]
    valid = dict.fromkeys(key for key in keys if isinstance(key, str) and len(key) <= 300)
    return {"linked_columns": list(valid)[:100]}


def column_configuration(request, kind, *, editor=False):
    facility, user = list_facility(request, kind), request.user
    preference = _preference(facility, user, kind).first()
    from core.services.saved_list_filters import read_saved_filter, view_column_configuration

    overlay = view_column_configuration(request, kind) if kind not in CREATOR_ONLY_LISTS else None
    active = (
        read_saved_filter(facility, user, kind, request.GET.get("saved") or request.GET.get("adjust_saved"))
        if overlay is not None
        else None
    )
    catalogue = (
        column_catalogue(facility, user, kind) if preference or editor or active or kind in EXTENDED_LISTS else {}
    )
    keys = (
        overlay["columns"]
        if active
        else preference.columns
        if preference
        else [key for key in default_column_keys(kind) if key in catalogue]
    )
    if kind in RECORD_LINK_LISTS:
        stored_layout = overlay.get("layout") if active else preference.layout if preference else None
        if not stored_layout and IDENTIFIER_COLUMN not in keys and IDENTIFIER_COLUMN in catalogue:
            keys = [IDENTIFIER_COLUMN, *keys]
    if kind in EXTENDED_LISTS:
        defaults = default_column_keys(kind)
        # Keep creator-only preferences made before these lists exposed their full catalogue.
        if kind in LEGACY_CREATOR_LISTS and preference and not active and "linked_columns" not in preference.layout:
            keys = [key for key in defaults if key != CREATOR_COLUMN or key in keys] + [
                key for key in keys if key not in defaults
            ]
        if not editor:
            keys = [key for key in keys if key in catalogue] or defaults
    if kind == "events" and not editor:
        enabled = user.facility_features
        disabled_sources = tuple(
            f"{name}:" for name, module in (("client", "clients"), ("case", "cases")) if module not in enabled
        )
        keys = [key for key in keys if not key.startswith(disabled_sources)]
        if catalogue and not keys:
            keys = [key for key in default_column_keys(kind) if key in catalogue]
    visible_keys = keys
    if hidden := hidden_budget_columns(kind, user):
        visible_keys = [key for key in keys if key not in hidden]
        if keys and not visible_keys:
            visible_keys = [key for key in default_column_keys(kind) if key in catalogue]
    columns = [
        catalogue.get(key, {"key": key, "kind": "unavailable", "label": _("Nicht verfügbar")}) for key in visible_keys
    ]
    linked_columns = []
    layout = None
    if kind == "knowledge":
        stored_links = overlay.get("linked_columns") if active else preference.linked_columns if preference else None
        linked_columns = editorial_linked_columns([key for key in keys if key in catalogue], stored_links)
    elif kind in EXTENDED_LISTS:
        layout = table_layout(kind, preference.layout if preference else None)
        if overlay:
            layout = {**overlay.get("layout", table_layout(kind)), "pinned_filters": layout["pinned_filters"]}
    elif kind in RECORD_LINK_LISTS:
        layout = (
            (overlay.get("layout") or record_link_layout())
            if overlay
            else record_link_layout(preference.layout if preference else None)
        )
    return {
        "customized": preference is not None or active is not None,
        "active_view": active,
        "columns": columns,
        "column_keys": keys,
        "linked_columns": linked_columns,
        "layout": layout,
        "catalogue": catalogue,
        "preference": preference,
        "revision": active.revision if active else preference.revision if preference else 0,
    }


def default_column_keys(kind):
    if kind in EXTENDED_LISTS:
        return [f"own:base:{key}" for key, column in EXTENDED_LISTS[kind].columns.items() if column.visible]
    if kind == "cases":
        return [*DEFAULT_KEYS[kind], *CASE_BUDGET_COLUMNS]
    return DEFAULT_KEYS[kind]


def creator_column_context(request, kind):
    columns = column_configuration(request, kind, editor=True)["columns"]
    return {
        "show_creator": any(column["key"] == CREATOR_COLUMN for column in columns),
        "creator_columns_url": reverse(
            "core:list_columns", kwargs={"list_kind": kind}, query={"back": request.get_full_path()}
        ),
    }


def _load_source(facility, user, entity, ids, columns):
    if entity == "event":
        queryset = events_for_feed_read(facility, user)
        related = ["document_type", "created_by"]
    elif entity == "case":
        queryset = cases_with_live_client().for_facility(facility)
        related = ["document_type", "lead_user"]
    elif entity == "client":
        queryset = Client.objects.for_facility(facility).filter(is_deleted=False, is_active=True)
        related = ["document_type"]
    elif entity == "knowledge":
        from core.services.knowledge import annotate_editorial_values
        from core.services.knowledge_holds import articles_without_hold

        queryset = annotate_editorial_values(articles_without_hold(facility).filter(deleted_at__isnull=True))
        related = ["document_type", "draft_revision", "published_revision", "created_by"]
    else:
        queryset = FieldTemplate.objects.for_facility(facility).annotate(
            _attachment_count=Count("attachments", filter=Q(attachments__facility=facility), distinct=True)
        )
        related = []
    if entity in ("case", "client") and any(column.get("base") == "created_by" for column in columns):
        related.append("created_by")
    queryset = queryset.filter(pk__in=ids)
    if related:
        queryset = queryset.select_related(*related)
    if entity != "field_template":
        if entity != "knowledge":
            queryset = queryset.defer("data_json")
        fields = {
            column["field"].slug: ObjectKey(column["field"].slug, "data_json")
            for column in columns
            if column["kind"] == "field"
        }
        if fields:
            queryset = queryset.annotate(_column_values=JSONObject(**fields))
    if entity == "client" and any(column.get("base") == "last_contact" for column in columns):
        queryset = queryset.annotate(last_contact=last_contact_time(facility, user))
    return {item.pk: item for item in queryset}


def _empty(state):
    return {
        "state": state,
        "value": {
            "missing": _("Nicht angegeben"),
            "not_applicable": _("Nicht zutreffend"),
            "unavailable": _("Nicht verfügbar"),
            "restricted": _("Eingeschränkt"),
        }[state],
    }


def _base_cell(target, column, user, usage, *, categories=None):
    key = column["base"]
    if categories is not None and key in ("title", "category", "status", "updated_at"):
        from core.services.knowledge import EDITORIAL_STATUSES

        revision = target.latest_revision
        if key == "title":
            value = revision.title
        elif key == "category":
            value = categories.get(revision.category, revision.category)
        elif key == "status":
            value = EDITORIAL_STATUSES[target.editorial_status]
        else:
            value = formats.date_format(timezone.localtime(target.archived_at or revision.created_at), "DATE_FORMAT")
    elif key == "document_type":
        if target.document_type is None:
            return _empty("missing")
        if not user_can_see_document_type(user, target.document_type):
            return _empty("unavailable")
        value = target.document_type.name
    elif key in ("stage", "age", "status", "field_type"):
        method = {
            "stage": "get_contact_stage_display",
            "age": "get_age_cluster_display",
            "status": "get_status_display",
            "field_type": "get_field_type_display",
        }[key]
        value = getattr(target, method)()
    elif key in ("created_at", "occurred_at", "last_contact"):
        value = getattr(target, key, None)
        if value is not None:
            value = formats.date_format(timezone.localtime(value), "DATETIME_FORMAT")
    elif key in ("created_by", "lead_user"):
        state, value = account_label(getattr(target, key), target.facility_id)
        if state != "value":
            return _empty(state)
    elif key in ("is_anonymous", "show_in_read_views", "is_searchable", "is_filterable"):
        value = _("Ja") if getattr(target, key) else _("Nein")
    elif key == "is_active":
        value = _("Aktiv") if target.is_active else _("Inaktiv")
    elif key == "sensitivity":
        value = target.get_sensitivity_display() if target.sensitivity else _("wie Typ")
    elif key in ("used_in", "usage"):
        names = usage.get(target.pk, [])
        value = (
            ", ".join(names[:5])
            if key == "used_in"
            else (
                ngettext("%(count)s Typ", "%(count)s Typen", len(names)) % {"count": len(names)}
                + " · "
                + ngettext("%(count)s Anhang", "%(count)s Anhänge", target._attachment_count)
                % {"count": target._attachment_count}
            )
        )
        if key == "used_in" and len(names) > 5:
            value += _(" · weitere %(count)s") % {"count": len(names) - 5}
    else:
        value = getattr(target, key)
    if value is None or value == "" or value == []:
        return _empty("missing")
    return {"state": "value", "value": value}


def list_column_context(request, kind, page_rows, *, configuration=None):
    from core.services.list_ordering import ordering_context
    from core.services.saved_list_filters import list_url

    config = configuration if configuration is not None else column_configuration(request, kind)
    params = dict(getattr(request, "list_ordering_params", {}))
    if "page" in request.GET and hasattr(page_rows, "number"):
        params["page"] = page_rows.number
    editor_params = {"back": list_url(kind, params)}
    if active := config["active_view"]:
        editor_params["adjust_saved" if request.GET.get("adjust_saved") else "saved"] = str(active.pk)
        editor_params["saved_revision"] = active.revision
    configure_url = reverse("core:list_columns", kwargs={"list_kind": kind}) + "?" + urlencode(editor_params)
    result = {"list_columns": {"customized": config["customized"], "configure_url": configure_url}}
    if kind in EXTENDED_LISTS:
        linked = set(config["layout"]["linked_columns"])
        columns = [{**column, "linked": column["key"] in linked} for column in config["columns"]]
        result["list_columns"].update(columns=columns, layout=config["layout"])
        result.update(ordering_context(request, kind, columns, page_rows=page_rows))
        return result
    if not config["customized"]:
        result.update(ordering_context(request, kind, page_rows=page_rows))
        return result
    facility, user = list_facility(request, kind), request.user
    _access(facility, user, kind)
    originals = list(page_rows)
    fresh = column_catalogue(facility, user, kind)
    columns = [
        fresh.get(column["key"], {"key": column["key"], "kind": "unavailable", "label": _("Nicht verfügbar")})
        for column in config["columns"]
        if kind != "knowledge" or column["key"] != IDENTIFIER_COLUMN
    ]
    linked = set(config["layout"]["linked_columns"]) if kind in RECORD_LINK_LISTS else set()
    sources = _sources(kind, user)
    own = _load_source(
        facility, user, ENTITY[kind], [item.pk for item in originals], [c for c in columns if c.get("source") == "own"]
    )
    loaded = {"own": own}
    for source in ("client", "case"):
        selected = [column for column in columns if column.get("source") == source]
        if source not in sources or not selected:
            continue
        ids = {
            getattr(item, source + "_id")
            for item in own.values()
            if not (kind == "events" and source == "client" and item.is_anonymous)
        } - {None}
        loaded[source] = _load_source(facility, user, sources[source], ids, selected)
    field_ids = {column["field"].pk for column in columns if column["kind"] == "field"}
    assignments = {
        (item.document_type_id, item.field_template_id): item.field_template
        for item in DocumentTypeField.objects.filter(
            document_type__facility=facility, field_template__facility=facility, field_template_id__in=field_ids
        ).select_related("field_template")
    }
    file_fields = {
        column["field"].pk for column in columns if column["kind"] == "field" and column["field"].field_type == "file"
    }
    attachment_indexes = defaultdict(dict)
    if file_fields:
        condition = Q(pk__in=[])
        for source, targets in loaded.items():
            condition |= Q(**{sources[source] + "_id__in": targets})
        for attachment in Attachment.objects.for_facility(facility).filter(
            condition, field_template_id__in=file_fields
        ):
            attachment_indexes[(attachment.owner_type, attachment.owner_id, attachment.field_template_id)][
                attachment.pk
            ] = attachment
    usage = defaultdict(list)
    categories = None
    if kind == "knowledge":
        from core.services.knowledge import category_choices

        categories = category_choices(facility)
    if kind == "field_templates":
        for assignment in DocumentTypeField.objects.filter(
            document_type__facility=facility, field_template_id__in=own
        ).select_related("document_type"):
            if user_can_see_document_type(user, assignment.document_type):
                usage[assignment.field_template_id].append(assignment.document_type.name)
    rows, audited_columns, audited_sources, audited_records = [], set(), set(), set()
    for original in originals:
        item = own.get(original.pk)
        if item is None:
            continue
        cells = []
        for column in columns:
            if column["kind"] == "unavailable":
                cells.append({**_empty("unavailable"), "label": column["label"]})
                continue
            source = column["source"]
            target_id = item.pk if source == "own" else getattr(item, source + "_id", None)
            if kind == "events" and source == "client" and item.is_anonymous:
                target_id = None
            target = loaded.get(source, {}).get(target_id)
            if target_id is None:
                cell = _empty("not_applicable")
            elif (
                target is None
                or source != "own"
                and target.document_type
                and not user_can_see_document_type(user, target.document_type)
            ):
                cell = _empty("unavailable")
            elif column["kind"] == "base":
                cell = _base_cell(target, column, user, usage, categories=categories)
            elif column["kind"] == "budget":
                budget = getattr(original, "list_time_budget", None)
                key = column["base"]
                value = getattr(budget, key) if budget and (key == "planned" or budget.has_duration_field) else None
                cell = {"state": "value" if value is not None else "missing", "value": value, "is_case_budget": True}
            else:
                cell = _field_cell(target, column, user, assignments, attachment_indexes)
                if cell["state"] == "value" and column["field"].show_as_badge:
                    cell["show_as_badge"] = True
                if column["entity"] in ("client", "case") and cell["state"] == "value":
                    audited_columns.add(column["key"])
                    audited_sources.add(source + ":" + column["entity"])
                    audited_records.add((column["entity"], target.pk))
            cell["label"] = column["label"]
            if kind == "events":
                cell["feed_column"] = EVENT_FEED_COLUMNS.get(column["key"])
            if kind == "knowledge":
                cell["article_link"] = column["key"] in config["linked_columns"] and cell["state"] == "value"
            elif kind in RECORD_LINK_LISTS:
                cell["is_id"] = column["key"] == IDENTIFIER_COLUMN
                cell["linked"] = cell["state"] == "value" and column["key"] in linked and column.get("linkable", False)
            cells.append(cell)
        rows.append(
            {
                "object": item,
                "pk": item.pk,
                "field_search_match": getattr(original, "field_search_match", False),
                "cells": cells,
                "show_open_action": kind == "knowledge" and not any(cell.get("article_link") for cell in cells),
                "show_open": not any(cell.get("linked") for cell in cells),
                "navigation_label": (
                    item.pseudonym
                    if kind == "clients"
                    else item.title
                    if kind == "cases"
                    else item.latest_revision.title
                    if kind == "knowledge"
                    else item.name
                    if kind == "field_templates"
                    else _("Ereignis vom %(time)s")
                    % {"time": formats.date_format(timezone.localtime(item.occurred_at), "DATETIME_FORMAT")}
                ),
                "url": reverse(
                    "core:"
                    + {
                        "clients": "client_detail",
                        "events": "event_detail",
                        "cases": "case_detail",
                        "field_templates": "config_fieldtemplate_update",
                        "knowledge": "knowledge_detail" if getattr(item, "archived_at", None) else "knowledge_edit",
                    }[kind],
                    args=[item.pk],
                ),
            }
        )
    if audited_columns and request.method != "HEAD":
        log_audit_after_read(
            request,
            AuditLog.Action.LIST_COLUMN_READ,
            detail={
                "list": kind,
                "columns": sorted(audited_columns),
                "column_sources": sorted(audited_sources),
                "count": len(audited_records),
            },
        )
    result["list_columns"].update(
        kind=kind,
        columns=columns,
        show_controls=kind != "events" or any(row["show_open"] for row in rows),
        rows=rows,
        title={
            "clients": _("Personen"),
            "events": _("Ereignisse"),
            "cases": _("Fälle"),
            "field_templates": _("Feldvorlagen"),
            "knowledge": _("Redaktion"),
        }[kind],
    )
    result.update(ordering_context(request, kind, columns, page_rows=page_rows))
    return result


def _field_cell(target, column, user, assignments, attachments):
    doc = target.document_type
    if doc is None or column["type_id"] and column["type_id"] != doc.pk:
        return _empty("not_applicable")
    if not user_can_see_document_type(user, doc):
        return _empty("unavailable")
    field = assignments.get((doc.pk, column["field"].pk))
    if field is None:
        return _empty("not_applicable")
    if not field.show_in_read_views:
        return _empty("unavailable")
    if not user_can_see_field(user, doc.sensitivity, field.sensitivity):
        return _empty("restricted")
    value = getattr(target, "_column_values", {}).get(field.slug)
    if value is None or value == "" or value == []:
        return _empty("missing")
    index = attachments[(column["entity"], target.pk, field.pk)]
    entry = _display_entry(
        column["label"],
        value,
        field_sensitivity=field.sensitivity,
        is_encrypted=field.is_encrypted,
        ft=field,
        user=user,
        doc_sensitivity=doc.sensitivity,
        attachments_by_pk=index,
        predecessor_index={att.superseded_by_id: att for att in index.values() if att.superseded_by_id},
    )
    if entry is None:
        return _empty("unavailable")
    return {**entry, "state": "restricted" if entry.get("restricted") else "value"}
