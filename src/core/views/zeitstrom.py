"""Views for the Zeitstrom (unified activity stream) start page."""

import json
from datetime import date as date_cls
from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.decorators import method_decorator
from django.utils.http import parse_etags
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.decorators.http import require_http_methods
from django.views.generic import TemplateView

from core import nav
from core.constants import RATELIMIT_MUTATION
from core.models import DocumentType, Facility, TimeFilter
from core.retention.legal_holds import page_hold_context
from core.services.account_labels import account_text
from core.services.case import build_handover_summary
from core.services.case.handover_note import (
    HandoverNoteConflictError,
    Shift,
    assert_shift_date_supported,
    build_handover_note_context,
    decrypt_note,
    note_revision,
    save_note,
)
from core.services.dashboard import build_focus_box
from core.services.dashboard.focus_box import dashboard_my_tasks
from core.services.dashboard.layout import dashboard_layout_state
from core.services.dashboard.main import facility_admin_dashboard_context
from core.services.dashboard.widgets import dashboard_widget_context
from core.services.day_window import link_names_missing_shift
from core.services.events import (
    build_feed_items,
    build_tally_summary,
    enrich_events_with_preview,
    get_time_range,
)
from core.services.list_periods import period_date
from core.services.system import can_filter_active_bans, get_active_bans
from core.services.system.ban_details import (
    ban_list_fingerprint,
    hide_ban_details,
    resolve_ban_details,
    show_ban_details,
)
from core.services.system.ban_revision import ban_revision_projection
from core.services.zeitstrom_display import format_shift_window
from core.services.zeitstrom_filters import (
    ZEITSTROM_FILTER_KEYS,
    is_retired_timeline_query,
    resolve_zeitstrom_state,
)
from core.services.zeitstrom_kpis import build_zeitstrom_kpis
from core.services.zeitstrom_watch import (
    WATCH_COMPONENTS,
    build_zeitstrom_component_validator,
    build_zeitstrom_page_scope,
    build_zeitstrom_tally_topology_validator,
    build_zeitstrom_watch_snapshot,
    zeitstrom_page_scope_matches,
)
from core.utils.ratelimit import ratelimit
from core.views.mixins import (
    AssistantOrAboveRequiredMixin,
    FeatureRequiredMixin,
    StaffRequiredMixin,
    WorkItemsRequiredMixin,
    feature_required,
)
from core.views.utils import consistent_read, safe_redirect_path

ZEITSTROM_FILTER_TRANSITION_HEADER = "X-Zeitstrom-Filter-Transition"
ZEITSTROM_VALIDATORS_HEADER = "X-Zeitstrom-Validators"
ZEITSTROM_PREVIOUS_STATE_HEADER = "X-Zeitstrom-Previous-State"

#: Eine Meldung fuer jede Art unbrauchbarer Schichtkoordinaten — sie nennt
#: bewusst keinen Feldnamen und keinen eingegebenen Wert (Refs #2042, E-06).
_SHIFT_UNRESOLVED = _("Die Schicht konnte nicht bestimmt werden. Bitte die Seite neu laden.")


def _kpi_context(facility, user, state, *, tally_summary, active_bans, today=None):
    """KPI row of the feed mode; the handover shows its full summary instead."""
    if state.is_handover:
        return {"kpis": None}
    kpis = build_zeitstrom_kpis(facility, user, state, tally_summary=tally_summary, today=today)
    kpis["bans_count"] = len(active_bans)
    kpis["contacts_url"] = reverse(nav.CONTACTS.url_name) if nav.is_visible(nav.CONTACTS, user) else None
    return {"kpis": kpis}


def _ban_details_context(facility, user, state, active_bans):
    """Stored hide choice for the ban details; ``None`` where the details are always shown.

    The handover has no figure to show them again, but it still sees the list: a
    change it observes ends an earlier choice like anywhere else. The choice sits on
    the user row, so resolving it costs no query unless an outdated choice has to be
    dropped.
    """
    resolved = resolve_ban_details(user, facility, active_bans)
    return {
        "ban_details": None if state.is_handover else resolved,
        "can_filter_active_bans": can_filter_active_bans(facility, user),
    }


#: Feed type pills (design: als-screens.jsx filter pills).
_FEED_FILTER_OPTIONS = (
    ("", _("Alle")),
    ("events", _("Kontakte")),
    ("activities", _("Aktivitäten")),
    ("workitems", _("Aufgaben")),
    ("bans", _("Hausverbote")),
)


class HandoverSummaries:
    """Request-scoped reuse of ``build_handover_summary`` (Refs #1997).

    Each distinct handover shift is built once; the key carries every shift
    attribute the summary reads, so two different shifts never share a result.
    One instance lives for one request only.
    """

    def __init__(self, facility, user, time_filters):
        self._facility = facility
        self._user = user
        self._time_filters = time_filters
        self._built = {}

    @staticmethod
    def _shift_key(time_filter):
        if time_filter is None:
            return None
        return (time_filter.pk, time_filter.label, time_filter.start_time, time_filter.end_time)

    def __call__(self, target_date, time_filter):
        key = (target_date, self._shift_key(time_filter))
        if key not in self._built:
            self._built[key] = build_handover_summary(
                self._facility, target_date, time_filter, self._user, time_filters=self._time_filters
            )
        return self._built[key]


def shown_record_holds(facility, context):
    """Effective legal holds of every record the page shows (Refs #3169).

    Feed rows, start page widgets and the focus box share one set per kind,
    so the page pays one read per kind whatever the number of rows. House ban
    cards are events and follow the event rule.
    """
    feed = context.get("feed_items") or ()
    focus = context.get("focus_box") or {}

    def feed_objects(kind):
        return [item["object"] for item in feed if item["type"] == kind]

    return page_hold_context(
        facility,
        events=[*feed_objects("event"), *feed_objects("ban"), *(context.get("critical_events") or ())],
        activities=feed_objects("activity"),
        workitems=[
            *feed_objects("workitem"),
            *(context.get("my_tasks") or ()),
            *(context.get("my_reminders") or ()),
            *(item for group in focus.get("groups", ()) for item in group["items"]),
        ],
    )


def _feed_context(facility, user, state, *, limit=None):
    """Feed cards with previews for the resolved date, shift and filters."""
    feed_items = build_feed_items(
        facility,
        state.target_date,
        state.feed_type,
        time_filter=state.time_filter,
        time_filters=state.time_filters,
        user=user,
        # The document-type filter (from Timeline) runs in the query, before
        # the feed cap.
        document_type_id=state.doc_type_id or None,
    )
    if limit is not None:
        feed_items = feed_items[:limit]
    enrich_events_with_preview(feed_items, user)
    return {"feed_items": feed_items}


def _handover_page_url(params):
    return reverse("core:handover", query={key: params[key] for key in ("date", "time_filter") if key in params})


def _selection_url(state, day, *, shift=None, keep_shift=True):
    """Navigate to the same view on the selected day and shift."""
    params = {"date": day.isoformat()}
    if not state.is_handover:
        if state.feed_type:
            params["type"] = state.feed_type
        if state.doc_type_id:
            params["doc_type"] = state.doc_type_id
    if shift is not None:
        params["time_filter"] = shift
    elif keep_shift:
        params["time_filter"] = state.time_filter_id
    return _handover_page_url(params) if state.is_handover else "?" + urlencode(params)


def _selection_context(state, *, today):
    """Header facts shared by the full page and the feed refresh.

    The header is the only place that names the selected date and shift. When
    the selection is not the running shift, a hint line says so and links back.
    """
    live_filter = state.live_context.time_filter
    in_feed = not state.is_handover
    selection_is_live = in_feed and state.is_live_tally_context
    hint = None
    if in_feed and not selection_is_live:
        hint = {
            "shift_label": state.time_filter.label if state.time_filter is not None else "",
            "has_live_shift": live_filter is not None,
        }
    prev_day = state.target_date - timedelta(days=1)
    next_day = state.target_date + timedelta(days=1)
    activity_list_url = ""
    if in_feed and state.feed_type == "activities":
        day = state.target_date.isoformat()
        query = {"date_from": day, "date_to": day}
        # "Whole day" is the list's default; only a chosen shift travels along.
        if state.time_filter is not None:
            query["time_filter"] = str(state.time_filter.pk)
        activity_list_url = reverse("core:activity_list", query=query)
    return {
        "activity_list_url": activity_list_url,
        # The first selectable day has no day before it.
        "prev_url": _selection_url(state, prev_day) if period_date(prev_day.isoformat()) else None,
        "next_url": _selection_url(state, next_day) if next_day <= today else None,
        "today_url": reverse("core:handover" if state.is_handover else "core:zeitstrom"),
        "shift_urls": {
            "all": _selection_url(state, state.target_date, shift="all"),
            **{item.pk: _selection_url(state, state.target_date, shift=str(item.pk)) for item in state.time_filters},
        },
        "live_time_filter": live_filter,
        "live_shift_date": state.live_context.shift_date,
        "selection_is_live": selection_is_live,
        "selection_hint": hint,
    }


def _filter_context(facility, user, state, *, today):
    """Date navigation, shift and type filters, and the document-type choices."""
    from core.services.compliance import allowed_sensitivities_for_user

    document_types = (
        DocumentType.objects.for_facility(facility)
        .filter(
            is_active=True,
            # M2 (Refs #1058): event types only; client and case types do not
            # belong in the event filter dropdown (decision E21).
            entity_type=DocumentType.EntityType.EVENT,
            sensitivity__in=allowed_sensitivities_for_user(user),
        )
        .order_by("name")
    )
    return {
        **_selection_context(state, today=today),
        "time_filters": state.time_filters,
        # The times on the clock that day; a clock change can move them (Refs #3351).
        "shift_ranges": {
            item.pk: format_shift_window(*get_time_range(state.target_date, item, time_filters=state.time_filters))
            for item in state.time_filters
        },
        "selected_filter": state.time_filter,
        "selected_filter_id": state.time_filter_id,
        "target_date": state.target_date,
        "prev_date": state.target_date - timedelta(days=1),
        "next_date": state.target_date + timedelta(days=1),
        "today": today,
        "selected_type": state.feed_type,
        "filter_options": [
            (key, label)
            for key, label in _FEED_FILTER_OPTIONS
            if key != "workitems" or "workitems" in user.facility_features
        ],
        "document_types": document_types,
        "selected_doc_type": state.doc_type_id or "",
        "events_partial_url": "core:zeitstrom_feed_partial",
        "zeitstrom_filter_state": state.params,
    }


def _sidebar_context(facility, user):
    """Team focus box and active house bans."""
    return {
        # Team focus box (Refs #1128): open and running tasks grouped by
        # urgency instead of a flat top-5 list.
        "focus_box": build_focus_box(facility) if "workitems" in user.facility_features else None,
        "active_bans": get_active_bans(facility, user=user),
    }


def _handover_context(facility, user, state, summaries, *, now):
    """Handover mode only: the shift summary and the notes (Refs #1124).

    The feed builds no summary; its figures come from the KPI row.
    """
    selected_filter = state.time_filter
    context = {}
    if not state.is_handover:
        return context
    # Refs #2042: the manual shift note sits at the top of the handover, for
    # the displayed (latest completed) shift and the running one; ``None``
    # for roles without read access. The form carries the displayed
    # coordinates as hidden fields so the HTMX swap after saving shows the
    # same handover as the previous GET (#2042).
    displayed_shift = Shift(state.target_date, selected_filter)
    context.update(
        {
            "uebergabe_mode": True,
            "uebergabe_summary": summaries(state.target_date, selected_filter),
            "handover_notes": build_handover_note_context(
                facility, user, displayed_shift, now=now, time_filters=state.time_filters
            ),
            "handover_note_display": displayed_shift,
        }
    )
    return context


def _tally_context(facility, user, state):
    """Live tally panel; the costly summary is built only when the panel is shown."""
    show_tally_panel = state.is_live_tally_context
    tally_summary = build_tally_summary(facility, user, context=state.live_context) if show_tally_panel else None
    if tally_summary is not None:
        tally_summary["window_text"] = format_shift_window(tally_summary["window_start"], tally_summary["window_end"])
    return {"show_tally_panel": show_tally_panel, "tally_summary": tally_summary}


class ZeitstromView(AssistantOrAboveRequiredMixin, TemplateView):
    """Unified activity stream combining Dashboard + Aktivitätslog + Timeline."""

    template_name = "core/zeitstrom/index.html"
    handover_page = False

    def test_func(self):
        # Runs after the login check and before the role is judged: the old form is gone for every account (Refs #3232).
        if not self.handover_page and is_retired_timeline_query(self.request.GET):
            raise Http404
        return super().test_func()

    def get_login_url(self):
        """Use the public scenario selection as the demo entry point."""
        if getattr(settings, "DEMO_MODE", False):
            return reverse("demo_scenario_select")
        return super().get_login_url()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        facility = self.request.current_facility
        user = self.request.user
        # One instant and one resolved state for every context part.
        today = timezone.localdate()
        now = timezone.localtime()
        params = self.request.GET
        if self.handover_page:
            params = {key: params[key] for key in ("date", "time_filter") if key in params}
            params["view"] = "uebergabe"
        state = resolve_zeitstrom_state(
            params,
            facility,
            today=today,
            now=now,
        )
        shift_missing = not state.is_handover and link_names_missing_shift(params, state.time_filter_id)
        if shift_missing:
            # The notice promises the whole day; without this, today would show the running shift instead.
            state = resolve_zeitstrom_state(
                {**params.dict(), "time_filter": "all"},
                facility,
                today=today,
                now=now,
                live_context=state.live_context,
                time_filters=state.time_filters,
            )
        context["shift_missing"] = shift_missing
        summaries = HandoverSummaries(facility, user, state.time_filters)

        context.update(_feed_context(facility, user, state))
        context.update(_filter_context(facility, user, state, today=today))
        context.update(_sidebar_context(facility, user))
        context.update(_ban_details_context(facility, user, state, context["active_bans"]))
        context.update(_handover_context(facility, user, state, summaries, now=now))
        context.update(_tally_context(facility, user, state))
        context.update(
            _kpi_context(
                facility,
                user,
                state,
                tally_summary=context["tally_summary"],
                active_bans=context["active_bans"],
                today=today,
            )
        )

        # URLs and watch validators stay at the HTTP boundary.
        context["tally_next"] = f"{self.request.path}?{urlencode(state.params)}"
        context["tally_filter_state"] = state.params
        if context["tally_summary"] is not None:
            self._add_tally_action_urls(context["tally_summary"], state.params, context["tally_next"])
        context["zeitstrom_page_scope"] = build_zeitstrom_page_scope(user, facility)
        context["zeitstrom_tally_topology"] = build_zeitstrom_tally_topology_validator(
            user,
            facility,
            state,
            tally_summary=context["tally_summary"],
        )
        context.update(shown_record_holds(facility, context))
        return context

    @staticmethod
    def _add_tally_action_urls(tally_summary, filter_state, tally_next):
        tally_context = {
            "tally_window_start": tally_summary["window_start"].isoformat(),
            "tally_window_end": tally_summary["window_end"].isoformat(),
        }
        for row in tally_summary["rows"]:
            row["tally_increment_url"] = "{}?{}".format(
                reverse("core:tally_increment"),
                urlencode(
                    {
                        "document_type": row["document_type"].pk,
                        "idempotency_key": row["idempotency_key"],
                        **filter_state,
                        **tally_context,
                        "next": tally_next,
                    }
                ),
            )


@method_decorator(feature_required("handover"), name="get")
class HandoverView(ZeitstromView):
    """The shift handover reuses the shared date, shift, and live-watch state."""

    handover_page = True


class OperationalDashboardView(AssistantOrAboveRequiredMixin, TemplateView):
    template_name = "core/dashboard/operational.html"
    refresh_template = "core/dashboard/partials/refresh.html"
    bans_template = "core/dashboard/partials/ban_updates.html"

    def get(self, request, *args, **kwargs):
        if request.headers.get("HX-Request"):
            if request.GET.get("partial") == "bans":
                return self._ban_updates()
            if request.GET.get("partial") == "feed":
                self.template_name = self.refresh_template
        return super().get(request, *args, **kwargs)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request, *args, **kwargs):
        choice = request.POST.get("ban_details", "")
        if choice != "show" and not choice.startswith("hide:"):
            return HttpResponse(status=400)
        response = self._ban_updates(choice)
        if request.headers.get("HX-Request"):
            return response
        return redirect("core:home")

    def _ban_updates(self, choice=None):
        request = self.request
        widgets, layout_revision = dashboard_layout_state(request.user, request.current_facility)
        expected_layout = request.headers.get("X-Dashboard-Layout-Revision")
        if expected_layout and expected_layout != layout_revision:
            return HttpResponse(status=200, headers={"HX-Refresh": "true"})
        revision = self._ban_revision(layout_revision)
        if choice is None and request.headers.get("X-Dashboard-Bans-Revision") == revision:
            return HttpResponse(status=204)
        return render(request, self.bans_template, self._ban_context(widgets, layout_revision, revision, choice))

    def _ban_revision(self, layout_revision):
        request = self.request
        projection = ban_revision_projection(request.current_facility, request.user)
        return salted_hmac("dashboard-bans", f"{layout_revision}:{projection}", algorithm="sha256").hexdigest()

    def _ban_context(self, widgets, layout_revision, revision, posted_choice=None):
        request = self.request
        facility, user = request.current_facility, request.user
        active_bans = get_active_bans(facility, user=user)
        fingerprint = ban_list_fingerprint(user, facility, active_bans)
        widget_enabled = "bans" in widgets
        scope = [user.pk, str(facility.pk), user.role, widget_enabled, "metrics" in widgets]
        stored_scope, choice = request.session.get("dashboard_ban_details", (None, None))
        if stored_scope != scope:
            choice = None
        if fingerprint and posted_choice in ("show", f"hide:{fingerprint}"):
            choice = "show" if posted_choice == "show" else fingerprint
            request.session["dashboard_ban_details"] = [scope, choice]
        elif choice and choice != fingerprint:
            if not fingerprint:
                request.session.pop("dashboard_ban_details", None)
                choice = None
            elif choice != "show":
                # A later return to this exact list must still surface the warning.
                choice = "show"
                request.session["dashboard_ban_details"] = [scope, choice]
        return {
            "active_bans": active_bans,
            "can_filter_active_bans": can_filter_active_bans(facility, user),
            "dashboard_bans_open": bool(fingerprint)
            and choice != fingerprint
            and (choice is not None or widget_enabled),
            "dashboard_bans_fingerprint": fingerprint,
            "dashboard_bans_revision": revision,
            "dashboard_layout_revision": layout_revision,
            "dashboard_layout": widgets,
        }

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        facility = self.request.current_facility
        user = self.request.user
        widgets, layout_revision = dashboard_layout_state(user, facility)
        refresh = self.template_name == self.refresh_template
        now = timezone.localtime()
        today = now.date()
        state = resolve_zeitstrom_state({}, facility, today=today, now=now)
        context.update(dashboard_layout=widgets, dashboard_compact=True, kpi_oob=refresh)
        if "metrics" in widgets or ("tally" in widgets and not refresh):
            context.update(_tally_context(facility, user, state))
        if "metrics" in widgets:
            context.update(
                _kpi_context(facility, user, state, tally_summary=context["tally_summary"], active_bans=(), today=today)
            )
        if "feed" in widgets:
            context.update(_feed_context(facility, user, state, limit=5))
        if refresh:
            context.update(shown_record_holds(facility, context))
            return context

        if "tally" in widgets and context["tally_summary"] is not None:
            tally_next = reverse("core:home")
            context["tally_next"] = tally_next
            context["tally_filter_state"] = state.params
            ZeitstromView._add_tally_action_urls(context["tally_summary"], state.params, tally_next)
        context.update(dashboard_widget_context(widgets, self.request, time_filters=state.time_filters))
        if "my_tasks" in widgets:
            context["my_tasks"] = dashboard_my_tasks(facility, user)
        if "tasks" in widgets:
            context["focus_box"] = build_focus_box(facility, limit=3)
        if "administration" in widgets and facility is not None:
            context.update(facility_admin_dashboard_context(user, facility))
        if "handover" in widgets:
            handover = resolve_zeitstrom_state(
                {"view": "uebergabe"},
                facility,
                today=today,
                now=now,
                live_context=state.live_context,
                time_filters=state.time_filters,
            )
            handover_notes = build_handover_note_context(
                facility,
                user,
                Shift(handover.target_date, handover.time_filter),
                now=now,
                time_filters=state.time_filters,
            )
            note = handover_notes["blocks"][0] if handover_notes else None
            context.update(
                handover_shift=handover.time_filter,
                handover_date=note.shift.shift_date if note else handover.target_date,
                has_handover_note=bool(note.text) if note else None,
            )
        context.update(
            target_date=state.target_date,
            selected_filter=state.time_filter,
        )
        context.update(self._ban_context(widgets, layout_revision, self._ban_revision(layout_revision)))
        context.update(shown_record_holds(facility, context))
        return context


class HandoverNoteUpdateView(StaffRequiredMixin, FeatureRequiredMixin, View):
    """HTMX-Endpunkt der manuellen Schichtnotiz (Refs #2042).

    Bewusst eine eigene, kleine POST-Route statt eines Zweigs in
    ``ZeitstromView``: die Uebergabe selbst ist eine GET-Ansicht mit
    Watch-/ETag-Vertrag, in den ein Schreibpfad nicht gehoert. Die Rolle wird
    doppelt geprueft — hier ueber ``StaffRequiredMixin`` (die Uebergabe selbst
    steht der Assistenz offen) und noch einmal im Service, damit kein zweiter
    Aufrufer am Guard vorbeikommt.

    **Two pairs of shift coordinates** (Refs #2042, finding E-04): the form
    identifies the note to write with ``shift_date``/``time_filter`` and the
    handover on screen with ``display_date``/``display_time_filter``. Previously
    both were the same: saving the current note narrowed the replacement to
    that block and hid the outgoing shift's note until reload. Missing or
    invalid display coordinates trigger automatic handover resolution using
    the same source as GET.
    """

    http_method_names = ["get", "post"]
    template_name = "core/handover/partials/_note.html"
    required_feature = "handover"

    def get(self, request):
        """Return the existing note partial as a validated Watch follow-up."""

        if request.headers.get("X-Zeitstrom-Watch") != "1":
            return HttpResponseNotAllowed(["POST"])
        if not _scope_matches_request(request):
            return _reload_required(json_response=False)
        with consistent_read():
            now = timezone.localtime()
            state = resolve_zeitstrom_state(
                request.GET,
                request.current_facility,
                today=timezone.localdate(now),
                now=now,
            )
            if not state.is_handover:
                return _reload_required(json_response=False)
            displayed_shift = Shift(state.target_date, state.time_filter)
            context = {
                "handover_notes": build_handover_note_context(
                    request.current_facility,
                    request.user,
                    displayed_shift,
                    now=now,
                    time_filters=state.time_filters,
                ),
                "handover_note_display": displayed_shift,
            }
            response = render(request, self.template_name, context)
            validator = build_zeitstrom_component_validator(
                request.user,
                request.current_facility,
                state,
                "handover_note",
            )
            response["ETag"] = validator
            if validator not in parse_etags(request.headers.get("If-Match", "")):
                response = HttpResponse(status=412)
                response["ETag"] = validator
            return _watch_cache_headers(response)

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        facility = request.current_facility
        if facility is None:
            # Einrichtungslose Konten (super_admin traegt die Bindung per Design
            # nicht) haben keine Schicht, in die sie schreiben koennten — 403 wie
            # jede andere facility-gebundene Schreibroute, nicht 400 (Refs #2042,
            # AuthZ-Guard ``test_authz_facility_less``).
            raise PermissionDenied
        schicht = self._parse_shift(request, facility, "shift_date", "time_filter", today=timezone.localdate())
        fehler: list[str] = []
        gespeicherte_schicht = None
        konflikt = rejected = None
        if schicht is None:
            # Malformte Koordinaten sind ein **Client**-Fehler: so etwas kann
            # die eigene Oberflaeche nicht erzeugen (Refs #2042, E-06).
            return self._render(
                request,
                facility,
                fehler=[str(_SHIFT_UNRESOLVED)],
                gespeicherte_schicht=None,
                konflikt=None,
                rejected=self._rejected_text(request, None),
                status=400,
            )
        if request.POST.get("discard") == "1":
            # „Verwerfen" nach einem Anlagekonflikt: nichts schreiben, nur den
            # gespeicherten Stand neu zeigen (Refs #2042, R-E-23).
            return self._render(
                request,
                facility,
                fehler=[],
                gespeicherte_schicht=None,
                konflikt=None,
            )
        try:
            save_note(
                facility,
                schicht,
                request.user,
                request.POST.get("note", ""),
                # Nur der Abgleich schickt dieses Feld mit. Fehlt es, ist der
                # POST eine gewoehnliche Bearbeitung und laeuft wie bisher
                # (Refs #2042, R-E-25: der Bestandsvergleich gilt dem
                # Konflikt-Abgleich, nicht jeder Bearbeitung).
                base_revision=request.POST.get("base_revision"),
            )
            gespeicherte_schicht = schicht
        except HandoverNoteConflictError as exc:
            fehler = list(exc.messages)
            traeger = (exc.bestand.updated_by or exc.bestand.author) if exc.bestand is not None else None
            konflikt = {
                "shift": schicht,
                "vorhanden": exc.bestand is not None,
                "bestand": decrypt_note(exc.bestand),
                "eingabe": exc.eingabe,
                "autor": account_text(traeger, facility.pk) if traeger else None,
                "zeit": exc.bestand.updated_at if exc.bestand is not None else None,
                # Frische Revision: der naechste Abgleich gilt genau DER
                # Fassung, die diese Antwort zeigt.
                "base_revision": note_revision(exc.bestand),
            }
        except ValidationError as exc:
            # Fachliche Ausgaenge (Fenster zu, Schicht-Identitaet) sind ein
            # ERGEBNIS, kein Protokollfehler (s. ``_render``).
            fehler = list(exc.messages)
            rejected = self._rejected_text(request, schicht)

        return self._render(
            request,
            facility,
            fehler=fehler,
            gespeicherte_schicht=gespeicherte_schicht,
            konflikt=konflikt,
            rejected=rejected,
        )

    @staticmethod
    def _rejected_text(request, shift):
        """The input that was not stored, with the shift it was written for if that one still exists."""
        text = request.POST.get("note", "")
        return {"shift": shift, "text": text} if text.strip() else None

    @staticmethod
    def _parse_shift(request, facility, date_key, filter_key, *, today, time_filters=()):
        """Schichtkoordinaten aus dem POST — ``None``, wenn sie nicht taugen.

        Datum und UUID werden geprueft, **bevor** irgendein Fenster gerechnet
        wird (Refs #2042, E-06): ein syntaktisch gueltiges ``9999-12-31`` lief
        sonst beim Folgetag in einen ``OverflowError``, eine kaputte UUID in
        eine ungefangene ``ValidationError`` — beides HTTP 500.

        Pass the shifts an answer has loaded as *time_filters*; only a shift that
        is missing there, because it is no longer active, is read again.
        """
        raw_date = request.POST.get(date_key)
        if raw_date is None:
            return None
        try:
            shift_date = date_cls.fromisoformat(raw_date)
        except (TypeError, ValueError):
            return None
        raw_filter = request.POST.get(filter_key, "")
        if not raw_filter:
            shift = Shift(shift_date, None)
        else:
            try:
                canonical = UUID(raw_filter)
            except (TypeError, ValueError, AttributeError):
                return None
            time_filter = next((item for item in time_filters if item.pk == canonical), None)
            if time_filter is None:
                time_filter = TimeFilter.objects.for_facility(facility).filter(pk=canonical).first()
            if time_filter is None:
                return None
            shift = Shift(shift_date, time_filter)
        try:
            assert_shift_date_supported(shift, today=today)
        except ValidationError:
            return None
        return shift

    def _render(self, request, facility, *, fehler, gespeicherte_schicht, konflikt, rejected=None, status=200):
        """Rendert den kanonischen Anzeigekontext.

        **Zum Statuscode** (Refs #2042, E-06): ``400`` gibt es ausschliesslich
        fuer unbrauchbare Schichtkoordinaten. Fachliche Ausgaenge (Fenster
        geschlossen, Schicht-Identitaet, Anlagekonflikt) bleiben bei ``200``:
        they are results, not request errors, and htmx would report a 4xx as
        an error. Both are swapped in, since ``responseHandling`` in
        ``base.html`` covers 4xx answers as well (Refs #2232).
        """
        with consistent_read():
            # Saving may have waited for a lock, so the answer goes by the clock and the shifts
            # of this moment, each read once for both blocks (Refs #3355).
            now = timezone.localtime()
            today = timezone.localdate(now)
            notes = angezeigt = None
            # A facility can be deleted during that wait. Then there is nothing left to write
            # for, but the reason and the text still go back.
            if not fehler or Facility.objects.filter(pk=request.current_facility.pk).exists():
                state = resolve_zeitstrom_state({"view": "uebergabe"}, facility, today=today, now=now)
                # The handover on screen, never the shift that was written; without
                # usable coordinates the one a GET would choose.
                angezeigt = self._parse_shift(
                    request,
                    facility,
                    "display_date",
                    "display_time_filter",
                    today=today,
                    time_filters=state.time_filters,
                ) or Shift(state.target_date, state.time_filter)
                notes = build_handover_note_context(
                    facility, request.user, angezeigt, now=now, time_filters=state.time_filters
                )
        context = {
            "handover_notes": notes,
            "handover_note_display": angezeigt,
            "handover_note_errors": fehler,
            # A refused text must not get lost (Refs #3344). A conflict shows it next to the stored version.
            "handover_note_rejected": rejected,
            "handover_note_saved": gespeicherte_schicht is not None,
            # Refs #2042: NUR der gerade gespeicherte Block bekommt den Fokus
            # zurueck. Ein ``autofocus`` an jedem Block schickte ihn nach dem
            # Speichern in das erste Textfeld der Seite — also in eine fremde
            # Schicht (WCAG 2.4.3: der Fokus gehoert an das Ausgangselement).
            "handover_note_saved_shift": gespeicherte_schicht,
            # Refs #2042 (R-E-23): beide Fassungen des Anlagekonflikts.
            "handover_note_conflict": konflikt,
        }
        if angezeigt is not None and request.headers.get("HX-Request") != "true":
            context["handover_return_url"] = _handover_page_url(
                # "all" keeps the whole-day selection; an empty value would
                # reopen the last completed shift instead.
                {"date": angezeigt.shift_date.isoformat(), "time_filter": angezeigt.time_filter_id or "all"}
            )
        return render(request, self.template_name, context, status=status)


def _reload_required(*, json_response):
    if json_response:
        return _watch_cache_headers(JsonResponse({"detail": "reload_required"}, status=409))
    return _watch_cache_headers(HttpResponse(status=409))


def _scope_matches_request(request):
    facility = request.current_facility
    return (
        facility is not None
        and zeitstrom_page_scope_matches(
            request.headers.get("X-Zeitstrom-Page-Scope", ""),
            request.user,
            facility,
        )
        and (request.GET.get("view") != "uebergabe" or "handover" in request.user.facility_features)
    )


def _parse_filter_state_header(raw):
    if not raw or len(raw) > 2048:
        return None
    try:
        state = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(state, dict) or set(state) != set(ZEITSTROM_FILTER_KEYS):
        return None
    if any(not isinstance(state[key], str) or len(state[key]) > 256 for key in ZEITSTROM_FILTER_KEYS):
        return None
    return {key: state[key] for key in ZEITSTROM_FILTER_KEYS}


def _parse_transition_topology(raw):
    if not raw or len(raw) > 1024:
        return None
    try:
        validators = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(validators, dict) or set(validators) != {"tally_topology"}:
        return None
    topology = validators["tally_topology"]
    if not isinstance(topology, str) or len(topology) > 256:
        return None
    return topology


def _requested_filter_state(request):
    if any(key not in request.GET for key in ZEITSTROM_FILTER_KEYS):
        return None
    return {key: request.GET.get(key, "") for key in ZEITSTROM_FILTER_KEYS}


def _transition_baseline_matches(request, state, *, today, now):
    requested = _requested_filter_state(request)
    previous = _parse_filter_state_header(request.headers.get(ZEITSTROM_PREVIOUS_STATE_HEADER, ""))
    previous_topology = _parse_transition_topology(request.headers.get(ZEITSTROM_VALIDATORS_HEADER, ""))
    if requested is None or previous is None or previous_topology is None:
        return False
    if state.params != requested:
        return False
    if any(previous[key] != requested[key] for key in ZEITSTROM_FILTER_KEYS if key != "time_filter"):
        return False

    previous_state = resolve_zeitstrom_state(
        previous,
        request.current_facility,
        today=today,
        now=now,
    )
    if previous_state.params != previous:
        return False
    current_topology = build_zeitstrom_tally_topology_validator(
        request.user,
        request.current_facility,
        previous_state,
    )
    return constant_time_compare(previous_topology, current_topology)


class ZeitstromWatchFollowupMixin:
    """Bind Watch-triggered HTML to page scope and the advertised snapshot."""

    watch_component: str

    def dispatch(self, request, *args, **kwargs):
        if request.headers.get("X-Zeitstrom-Watch") == "1" and not _scope_matches_request(request):
            return _reload_required(json_response=False)
        return super().dispatch(request, *args, **kwargs)

    def render_watch_followup(
        self,
        request,
        template_name,
        context,
        state,
        *,
        tally_summary=None,
        status=200,
    ):
        response = render(request, template_name, context, status=status) if status != 204 else HttpResponse(status=204)
        validator = build_zeitstrom_component_validator(
            request.user,
            request.current_facility,
            state,
            self.watch_component,
            tally_summary=tally_summary,
        )
        response["ETag"] = validator
        if request.headers.get("X-Zeitstrom-Watch") == "1":
            candidates = parse_etags(request.headers.get("If-Match", ""))
            if validator not in candidates:
                response = HttpResponse(status=412)
                response["ETag"] = validator
        return _watch_cache_headers(response)


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ZeitstromFeedPartialView(AssistantOrAboveRequiredMixin, ZeitstromWatchFollowupMixin, TemplateView):
    """HTMX partial: feed list for the Zeitstrom."""

    template_name = "core/zeitstrom/partials/feed_list.html"
    watch_component = "feed"

    @staticmethod
    def _is_time_filter_transition(request):
        return (
            request.headers.get("HX-Request") == "true"
            and request.headers.get(ZEITSTROM_FILTER_TRANSITION_HEADER) == "time_filter"
            and request.GET.get("feed_only") != "1"
        )

    def get(self, request, *args, **kwargs):
        if request.headers.get("X-Zeitstrom-Watch") == "1":
            with consistent_read():
                self._watch_state = resolve_zeitstrom_state(request.GET, request.current_facility)
                context = self.get_context_data(**kwargs)
                return self.render_watch_followup(request, self.template_name, context, self._watch_state)
        if not self._is_time_filter_transition(request):
            return super().get(request, *args, **kwargs)
        if not _scope_matches_request(request):
            return _reload_required(json_response=False)
        with consistent_read():
            today = timezone.localdate()
            now = timezone.localtime()
            self._watch_state = resolve_zeitstrom_state(
                request.GET,
                request.current_facility,
                today=today,
                now=now,
            )
            if not _transition_baseline_matches(
                request,
                self._watch_state,
                today=today,
                now=now,
            ):
                return _reload_required(json_response=False)
            context = self.get_context_data(**kwargs)
            response = render(request, self.template_name, context)
            validators = {
                "feed": build_zeitstrom_component_validator(
                    request.user,
                    request.current_facility,
                    self._watch_state,
                    "feed",
                ),
                "tally_topology": build_zeitstrom_tally_topology_validator(
                    request.user,
                    request.current_facility,
                    self._watch_state,
                    tally_summary=context["tally_summary"],
                ),
            }
            response["ETag"] = validators["feed"]
            response[ZEITSTROM_VALIDATORS_HEADER] = json.dumps(validators, separators=(",", ":"))
            return _watch_cache_headers(response)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        facility = self.request.current_facility
        state = getattr(self, "_watch_state", None) or resolve_zeitstrom_state(self.request.GET, facility)

        context.update(_feed_context(facility, self.request.user, state))
        context.update(_tally_context(facility, self.request.user, state))
        filter_state = state.params
        tally_next = f"{reverse('core:zeitstrom')}?{urlencode(filter_state)}"
        if context["tally_summary"] is not None:
            ZeitstromView._add_tally_action_urls(context["tally_summary"], filter_state, tally_next)
        context["tally_filter_state"] = filter_state
        context["tally_next"] = tally_next
        # Beim durch eine Tally-Aktion ausgelösten Feed-Refresh darf #1910
        # nicht das komplette Panel OOB ersetzen: dort können andere Zeilen
        # gerade ein offenes Formular enthalten. Normale Filterwechsel
        # behalten den OOB-Mechanismus.
        context["tally_panel_oob"] = self.request.GET.get("feed_only") != "1"
        context["zeitstrom_filter_state"] = filter_state
        context.update(_selection_context(state, today=timezone.localdate()))
        context["selection_hint_oob"] = True
        # The live watch refreshes the KPI row as its own component; every
        # other feed request (shift change, filter change, own tally action)
        # carries the row out-of-band so it never lags behind the feed.
        if self.request.headers.get("X-Zeitstrom-Watch") != "1":
            active_bans = get_active_bans(facility, user=self.request.user)
            context.update(
                _kpi_context(
                    facility,
                    self.request.user,
                    state,
                    tally_summary=context["tally_summary"],
                    active_bans=active_bans,
                )
            )
            context.update(_ban_details_context(facility, self.request.user, state, active_bans))
            context["kpi_oob"] = context["kpis"] is not None
        context.update(shown_record_holds(facility, context))
        return context


def _watch_cache_headers(response):
    response["Cache-Control"] = "no-store, private"
    patch_vary_headers(response, ("Cookie",))
    return response


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ZeitstromWatchView(View):
    """PII-free conditional JSON endpoint for multi-user Zeitstrom updates."""

    http_method_names = ["get"]

    def dispatch(self, request, *args, **kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return _watch_cache_headers(
                JsonResponse(
                    {"detail": "authentication_required", "login_url": settings.LOGIN_URL},
                    status=401,
                )
            )
        if not user.is_assistant_or_above or request.current_facility is None:
            return _watch_cache_headers(JsonResponse({"detail": "forbidden"}, status=403))
        if not _scope_matches_request(request):
            return _reload_required(json_response=True)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        state = resolve_zeitstrom_state(request.GET, request.current_facility)
        previous = {}
        raw_validators = request.headers.get("X-Zeitstrom-Validators", "")
        if raw_validators and len(raw_validators) <= 4096:
            try:
                parsed_validators = json.loads(raw_validators)
            except (TypeError, ValueError):
                parsed_validators = {}
            if isinstance(parsed_validators, dict):
                previous = {
                    component: value
                    for component, value in parsed_validators.items()
                    if component in WATCH_COMPONENTS and isinstance(value, str) and len(value) <= 256
                }
        snapshot = build_zeitstrom_watch_snapshot(
            request.user,
            request.current_facility,
            state,
            previous_validators=previous,
        )
        if_none_match = request.headers.get("If-None-Match")
        if if_none_match:
            candidates = parse_etags(if_none_match)
            if "*" in candidates or snapshot.etag in candidates:
                response = HttpResponse(status=304)
                response["ETag"] = snapshot.etag
                return _watch_cache_headers(response)

        response = JsonResponse(
            {
                "components": list(snapshot.changed_components),
                "validators": snapshot.changed_validators,
            }
        )
        response["ETag"] = snapshot.etag
        return _watch_cache_headers(response)


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ZeitstromTallyCountsPartialView(AssistantOrAboveRequiredMixin, ZeitstromWatchFollowupMixin, View):
    """Authoritative live counts only; never rows, actions, or forms."""

    http_method_names = ["get"]
    watch_component = "tally_counts"

    def get(self, request):
        with consistent_read():
            state = resolve_zeitstrom_state(request.GET, request.current_facility)
            if not state.is_live_tally_context:
                return self.render_watch_followup(request, "", {}, state, status=204)
            summary = build_tally_summary(request.current_facility, request.user, context=state.live_context)
            return self.render_watch_followup(
                request,
                "core/zeitstrom/partials/tally_counts.html",
                {"rows": summary["rows"]},
                state,
                tally_summary=summary,
            )


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ZeitstromKpiPartialView(AssistantOrAboveRequiredMixin, ZeitstromWatchFollowupMixin, View):
    """Authoritative KPI row as a Watch follow-up (feed mode only)."""

    template_name = "core/zeitstrom/partials/kpi_slot.html"
    watch_component = "kpi"

    def get(self, request):
        with consistent_read():
            facility = request.current_facility
            state = resolve_zeitstrom_state(request.GET, facility)
            if state.is_handover:
                return self.render_watch_followup(request, "", {}, state, status=204)
            tally_summary = (
                build_tally_summary(facility, request.user, context=state.live_context)
                if state.is_live_tally_context
                else None
            )
            active_bans = get_active_bans(facility, user=request.user)
            context = _kpi_context(
                facility,
                request.user,
                state,
                tally_summary=tally_summary,
                active_bans=active_bans,
            )
            context.update(_ban_details_context(facility, request.user, state, active_bans))
            return self.render_watch_followup(request, self.template_name, context, state, tally_summary=tally_summary)


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ZeitstromFocusBoxPartialView(
    AssistantOrAboveRequiredMixin, WorkItemsRequiredMixin, ZeitstromWatchFollowupMixin, View
):
    template_name = "core/zeitstrom/partials/focus_box_slot.html"
    watch_component = "focus_box"

    def get(self, request):
        with consistent_read():
            state = resolve_zeitstrom_state(request.GET, request.current_facility)
            context = {"focus_box": build_focus_box(request.current_facility)}
            context.update(shown_record_holds(request.current_facility, context))
            return self.render_watch_followup(request, self.template_name, context, state)


@method_decorator(require_http_methods(["GET", "HEAD", "OPTIONS"]), name="dispatch")
class ZeitstromBansPartialView(AssistantOrAboveRequiredMixin, ZeitstromWatchFollowupMixin, View):
    """Autoritatives Hausverbots-Banner als Watch-Follow-up (Refs #1917).

    Nur HIER wird die Hausverbots-Historie geladen und entschlüsselt — exakt
    wie beim Voll-Seiten-Render (``get_active_bans`` inkl. rollenbasierter
    Grund-Redaktion, ungekürzt). Der Poll selbst liest ausschließlich die
    opake ``BanRevision``-Zeile. REPEATABLE READ bindet Body und ETag an
    denselben DB-Snapshot.
    """

    template_name = "core/zeitstrom/partials/bans_slot.html"
    watch_component = "bans"

    def get(self, request):
        with consistent_read():
            facility = request.current_facility
            state = resolve_zeitstrom_state(request.GET, facility)
            active_bans = get_active_bans(facility, user=request.user)
            context = {"active_bans": active_bans}
            context.update(_ban_details_context(facility, request.user, state, active_bans))
            return self.render_watch_followup(request, self.template_name, context, state)


@method_decorator(require_http_methods(["POST"]), name="dispatch")
class ZeitstromBanDetailsView(AssistantOrAboveRequiredMixin, View):
    """Hide or show the ban details for the signed-in user (per facility).

    ``ban_details`` is ``hide:<fingerprint>`` (the fingerprint of the list the
    person was looking at) or ``show``. A fingerprint that no longer matches the
    list changes nothing. Scripted calls get JSON, a plain form post is redirected
    back to the Zeitstrom.
    """

    @method_decorator(ratelimit(key="user", rate=RATELIMIT_MUTATION, method="POST", block=True))
    def post(self, request):
        facility = request.current_facility
        if facility is None:
            raise PermissionDenied
        active_bans = get_active_bans(facility, user=request.user)
        choice = request.POST.get("ban_details", "")
        if choice.startswith("hide:"):
            state = hide_ban_details(request.user, facility, active_bans, choice[len("hide:") :])
        elif choice == "show":
            state = show_ban_details(request.user, facility, active_bans)
        else:
            state = resolve_ban_details(request.user, facility, active_bans)
        if "application/json" in request.headers.get("Accept", ""):
            return JsonResponse({"hidden": state.hidden, "fingerprint": state.fingerprint})
        target = safe_redirect_path(request.POST.get("next"))
        return redirect(target if target != "/" else reverse("core:zeitstrom"))
