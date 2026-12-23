"""Template tags and filters for Anlaufstelle Core."""

import json
from datetime import time

from django import template
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.translation import gettext as _

from core.services.account_labels import ACCOUNT_STATE_TEXT, account_label, facility_audit_detail

register = template.Library()


@register.filter
def client_export_value(value):
    from core.services.client.export import ATTACHMENT_FIELD_PLACEHOLDER

    return _(ATTACHMENT_FIELD_PLACEHOLDER) if value == ATTACHMENT_FIELD_PLACEHOLDER else value


@register.filter
def exact_times(change):
    """Both times of a change with their seconds if one of them has any, else the change as it is (Refs #3353)."""
    times = [value for value in change if isinstance(value, time)]
    if any(value.microsecond for value in times):
        timespec = "microseconds"
    elif any(value.second for value in times):
        timespec = "seconds"
    else:
        return change
    return tuple(value.isoformat(timespec) if isinstance(value, time) else value for value in change)


@register.filter
def exact_time_range(window):
    """Start and end of a time window, with their seconds if one of them has any (Refs #3353)."""
    shown = exact_times((window.start_time, window.end_time))
    return "–".join(value.isoformat("minutes") if isinstance(value, time) else value for value in shown)


@register.filter
def budget_duration(minutes):
    """Minutes as hours and minutes for the case time budget, negative with a sign (Refs #2800)."""
    from django.utils.formats import number_format

    value = round(minutes, 2)
    sign = "-" if value < 0 else ""
    hours, rest = divmod(abs(value), 60)
    rest = round(rest, 2)
    rest_text = number_format(int(rest) if rest == int(rest) else rest)
    if not hours:
        return sign + _("%(minutes)s Min.") % {"minutes": rest_text}
    return sign + _("%(hours)s Std. %(minutes)s Min.") % {"hours": int(hours), "minutes": rest_text}


@register.simple_tag
def stopwatch_attrs():
    """Stopwatch marker and labels for the shared input of the offline form (Refs #2783)."""
    from core.forms.events import stopwatch_attributes

    return format_html_join(" ", '{}="{}"', stopwatch_attributes().items())


@register.simple_tag
def record_user(user, facility_id, *, plain=False):
    """Name the account behind a record by the shared list rule (Refs #2997).

    Use plain text in accessible names and other HTML attributes.
    """
    state, name = account_label(user, facility_id)
    if state == "value":
        return name
    if plain:
        return ACCOUNT_STATE_TEXT[state]
    return format_html('<span class="text-ink-muted">{}</span>', ACCOUNT_STATE_TEXT[state])


@register.simple_tag
def aria_field(field):
    """Refs #809 (C-42): rendert ein Form-Feld mit ARIA-Fehler-Annotation.

    Setzt ``aria-invalid="true"`` falls Validierungsfehler vorliegen und
    verknuepft via ``aria-describedby`` mit den Help-/Error-Spans, deren
    IDs ``<field-id>-help`` und ``<field-id>-error`` sind. Bei
    Pflichtfeldern setzt das Tag zusaetzlich ``aria-required="true"`` —
    das `*`-Sternchen im Label bleibt visuell, ist aber nicht der
    einzige Indikator (WCAG 1.3.1).
    """
    attrs: dict[str, str] = {}
    described_by: list[str] = []
    if getattr(field.field, "help_text", ""):
        described_by.append(f"{field.id_for_label}-help")
    if field.errors:
        described_by.append(f"{field.id_for_label}-error")
        attrs["aria-invalid"] = "true"
    if described_by:
        attrs["aria-describedby"] = " ".join(described_by)
    if field.field.required:
        attrs["aria-required"] = "true"
    return field.as_widget(attrs=attrs)


@register.filter
def legal_hold_enabled(facility, target_type):
    """Release of new legal holds for ``target_type`` in ``facility`` (Refs #3169).

    ``{% if request.current_facility|legal_hold_enabled:"Event" %}`` — the
    template side of :func:`core.retention.legal_holds.legal_hold_enabled`, so
    templates do not read the settings fields themselves. Without a facility no
    hold may be set.
    """
    # Imported lazily like the other filters here; a module-level import cycles
    # back into ``core.retention.legal_holds`` while it is still loading.
    from core.retention.legal_holds import legal_hold_enabled as release_of_new_holds

    if facility is None:
        return False
    return release_of_new_holds(facility, target_type)


@register.filter
def get_item(container, key):
    """Dict-Lookup via Key im Template (z.B. ``existing_attachments|get_item:slug``).

    Gibt ``None`` zurück, wenn Key fehlt oder Container kein Dict ist.
    """
    if container is None:
        return None
    try:
        return container.get(key)
    except AttributeError:
        return None


@register.filter
def ban_reason_excerpt(value):
    """The shortened ban reason of the Zeitstrom; the fingerprint of the list uses the same text."""
    from core.services.system.ban_details import ban_reason_excerpt as excerpt

    return excerpt(value)


@register.filter
def split(value, sep=","):
    """Split a string into a list for true membership tests in templates.

    Django's ``{% if x in 'a,b,c' %}`` tests substring containment on a string,
    not list membership — so ``'dashboard'`` matches ``'system_dashboard'``.
    Piping through ``|split:','`` yields a real list, making ``in`` an exact-
    element check (Nav-Aktivmarkierung, vermeidet Substring-Kollisionen).

    Die einzigen Konsumenten waren die Nav-Templates; seit #1813 kommen die
    Aktiv-Familien als Python-Mengen aus ``core.nav``, wo die Element-Semantik
    strukturell gilt statt per Filter hergestellt zu werden. Der Filter bleibt
    als allgemeines Werkzeug — und als Merkposten für die Fehlerklasse.
    """
    if value is None:
        return []
    return str(value).split(sep)


@register.filter
def decrypt(value):
    """Decrypt a field value, or return [encrypted] as fallback."""
    from core.services.file_vault import is_encrypted_value, safe_decrypt

    if is_encrypted_value(value):
        return safe_decrypt(value, default="[verschlüsselt]")
    return value


@register.filter
def display_dynamic_value(value):
    """Rendert einen dynamischen Feldwert für die Detailanzeige (Refs #2243, #2244).

    Gemeinsame Stelle für ``core/events/detail.html`` und
    ``core/partials/dynamic_data_display.html`` — beide Templates rufen
    diesen Filter statt ``field.value`` roh oder nur mit
    ``default_if_none:""`` auszugeben.

    - Leerwert (``None``/``""``/``[]``): visuell weiterhin leer (kein
      sichtbarer Platzhalter — Refs #2220/#2224), aber ein ``sr-only``-Text
      „Nicht angegeben" für Screenreader (Maintainer-Entscheid 2026-09-18,
      #2244). Exporte/PDF und die Änderungshistorie rufen diesen Filter
      NICHT auf und bleiben unverändert.
    - ``list`` (Refs #2243: ``multi_select`` ohne ``options_json`` liefert die
      rohen Slugs statt gelabelter Strings — ``format_dynamic_display_value``
      reicht sie unverändert durch): kommagetrennte, escapte Aufzählung statt
      der Python-``repr()``-Darstellung (``['a']``).
    - alles andere (bereits formatierte Strings, z. B. Select-Labels oder
      „[Eingeschränkt]"): unverändert — Django escaped beim Rendern
      automatisch.
    """
    if value is None or value == "" or value == []:
        return format_html('<span class="sr-only">{}</span>', _("Nicht angegeben"))
    if isinstance(value, list):
        return format_html_join(", ", "{}", ((item,) for item in value))
    return value


@register.filter
def account_shown(user, facility_id):
    """Whether a view of ``facility_id`` may name ``user`` (shared rule, Refs #3316)."""
    return account_label(user, facility_id)[0] == "value"


@register.filter
def audit_detail_for_facility(entry):
    """Audit detail without names the entry's facility may not see (Refs #3316)."""
    return facility_audit_detail(entry)


@register.filter
def pretty_json(value):
    """Render a dict/list as indented JSON wrapped in <pre><code>.

    Uses format_html so that any HTML metacharacters in keys or string values
    (e.g. user-controlled data in AuditLog.detail like failed-login usernames
    or client pseudonyms) are escaped before reaching the DOM. Prevents stored
    XSS in the audit detail view.
    """
    if not value:
        return "–"
    try:
        formatted = json.dumps(value, indent=2, ensure_ascii=False)
        return format_html(
            '<pre class="text-sm bg-gray-50 rounded p-3 overflow-x-auto"><code>{}</code></pre>',
            formatted,
        )
    except (TypeError, ValueError):
        return str(value)


@register.filter
def json_summary(value):
    """One-line summary of a JSON detail dict for table display."""
    if not value:
        return "–"
    if isinstance(value, dict):
        parts = [f"{k}: {v}" for k, v in value.items()]
        return ", ".join(parts)
    return str(value)


# --- Badge color classes (Tailwind-safe: full strings for purge scanning) ---
_BADGE_COLOR_MAP = {
    "indigo": "bg-indigo-100 text-indigo-800",
    "amber": "bg-amber-100 text-amber-800",
    "red": "bg-red-100 text-red-800",
    "green": "bg-green-100 text-green-800",
    "blue": "bg-blue-100 text-blue-800",
    "purple": "bg-purple-100 text-purple-800",
    "teal": "bg-teal-100 text-teal-800",
    "rose": "bg-rose-100 text-rose-800",
    "gray": "bg-gray-100 text-gray-800",
}
_DEFAULT_BADGE_CLASSES = "bg-indigo-100 text-indigo-800"


@register.filter
def doctype_badge_classes(color):
    """Return Tailwind badge classes for a DocumentType color string."""
    if not color:
        return _DEFAULT_BADGE_CLASSES
    return _BADGE_COLOR_MAP.get(color, _DEFAULT_BADGE_CLASSES)


# --- Semantic status badge ---
# Maps a semantic status (open/closed/pending/...) to a color in _BADGE_COLOR_MAP.
# Single source of truth for status colors across the app.
_STATUS_COLOR_MAP = {
    "open": "green",
    "active": "green",
    "success": "green",
    "done": "green",
    "completed": "green",
    "closed": "gray",
    "discarded": "gray",
    "neutral": "gray",
    "draft": "gray",
    "deferred": "gray",
    "pending": "amber",
    "warning": "amber",
    "important": "amber",
    "yellow": "amber",
    "danger": "red",
    "error": "red",
    "urgent": "red",
    "rejected": "red",
    "info": "blue",
    # Retention: RetentionProposal.Status.HELD ("Legal Hold") / APPROVED
    # ("Freigegeben"). Routet die Löschvorschlag-Badges über die zentrale Karte
    # statt hartkodierter Labels/Shades (Refs #1478, COD-03).
    "held": "blue",
    "approved": "green",
    "qualified": "purple",
}


@register.simple_tag
def status_badge(status, label):
    """Render a semantic status badge.

    Usage::

        {% status_badge case.status case.get_status_display %}
        {% status_badge "urgent" "Dringend" %}

    The ``status`` value is mapped through ``_STATUS_COLOR_MAP`` to one of the
    palette colors in ``_BADGE_COLOR_MAP``. Unknown statuses fall back to gray.
    Gerendert über ``components/_badge.html`` (Single Source, Refs #1016 C5).
    """
    color = _STATUS_COLOR_MAP.get(str(status).lower(), "gray")
    return render_to_string("components/_badge.html", {"text": label, "color": color})


@register.filter
def target_type_label(activity):
    """Return the localized label for an Activity's target content type."""
    from core.services.dashboard.activity import TARGET_TYPE_LABELS

    model_name = activity.target_type.model if activity.target_type else None
    if model_name and model_name in TARGET_TYPE_LABELS:
        return str(TARGET_TYPE_LABELS[model_name])
    if model_name:
        return model_name.capitalize()
    return ""


@register.filter
def activity_summary(activity):
    """Render an Activity through the shared PII-free display-time renderer."""
    from core.services.dashboard import render_activity_summary

    return render_activity_summary(activity)


# --- Activity target URL ---
_MODEL_URL_MAP = {
    "client": "core:client_detail",
    "event": "core:event_detail",
    "workitem": "core:workitem_detail",
    "case": "core:case_detail",
}


@register.simple_tag
def activity_target_url(activity, prefetched=False, target_loaded=False):
    """Resolve a detail URL for an Activity's GenericFK target.

    Zwei Sperren, nicht eine: ``verb == "deleted"`` faengt die Zeile ab, die
    die Loeschung SELBST protokolliert — aber nicht die aelteren
    ``created``/``updated``-Zeilen desselben Objekts. Fuer Faelle ist das seit
    dem Loeschpfad (Refs #1818, ADR-044) ein echter Verweis ins Leere: der Fall
    im Papierkorb faellt aus ``cases_with_live_client()``, ``case_detail``
    antwortet 404, und ein Kartenlink dorthin sieht nach kaputter Anwendung
    aus. Der Zeitstrom filtert diese Karten bereits weg
    (:func:`core.services.events.feed.build_feed_items`); diese Sperre ist die
    zweite Verteidigungslinie fuer jede kuenftige Flaeche, die
    ``_activity_card.html`` einbindet, ohne durch den Feed zu laufen.

    ``target_loaded`` (Refs #3367): the caller loaded the targets in the same
    request (``activity_target_prefetch``); the case check then reads the loaded
    case instead of asking the database once per card. Same rule either way.
    """
    if activity.verb == "deleted":
        return ""
    model_name = activity.target_type.model if activity.target_type else None
    url_name = _MODEL_URL_MAP.get(model_name)
    if not url_name:
        return ""
    if prefetched:
        target = activity.target
        if target is None or target.facility_id != activity.facility_id or getattr(target, "is_deleted", False):
            return ""
    elif model_name == "case" and target_loaded:
        target = activity.target
        if target is None or target.is_deleted:
            return ""
    elif model_name == "case":
        from core.models import Case

        if not Case.objects.filter(pk=activity.target_id, is_deleted=False).exists():
            return ""
    try:
        return reverse(url_name, args=[activity.target_id])
    except Exception:
        return ""


@register.inclusion_tag("core/partials/dynamic_data_display.html")
def entity_dynamic_details(record, user):
    """Render role-filtered dynamic values in entity rows and details."""
    from core.services.dynamic_data import build_dynamic_data_context

    return build_dynamic_data_context(record.document_type, record.data_json, user)


@register.filter
def measure_number(value):
    """A figure of the measure view (sum, average, count): whole, else one decimal, grouped; none as a dash."""
    from core.services.field_measures import format_measure_value

    return format_measure_value(value)
