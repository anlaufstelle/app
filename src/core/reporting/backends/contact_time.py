"""Documented contact time with shared suppression and guarded subtotals.

The report publishes two breakdowns of the same contacts (Refs #2806): time by
contact type and time by case link (without case, case without goal, open goal,
achieved goal). The second breakdown is published only while the first one
publishes its event total, so both partition the same published margin; their
event counts then share one residual guard. The minutes of the second breakdown
are published only as a whole and only while the totals they add up to are
published themselves.

A goal counts as achieved when it was achieved by the last day of the period
(``achieved_at <= date_to``), so a later achievement cannot shift contacts of a
past period between two requests. Undoing the mark clears the date and moves the
goal's contacts to the open goals in every period, past ones included; marking it
again sets today's date. A category is a bucket of people (K0-b): each row
carries its distinct persons, contacts without a person counting as one each,
and falls below the threshold on either count. Its minutes also need k persons
among the contacts with a duration. The subtotal columns of both
breakdowns fall when one of their intersections has fewer than k contacts or
k persons.
"""

from collections import Counter, defaultdict
from dataclasses import replace
from fractions import Fraction

from django.utils.translation import gettext_lazy as _

from core.models import DocumentType, Event, FieldTemplate
from core.reporting.base import (
    Anforderung,
    BindungsEintrag,
    CompletenessIssue,
    DatasetBackend,
    DatasetResult,
    FeldBindung,
    FieldSpec,
    doppelbindungs_issues,
    project_records,
    stamp_threshold,
)
from core.reporting.data_source import PERSONS_KEY, TYPED_EVENTS
from core.reporting.external_report import (
    ORDER_INPUT,
    _Breakdown,
    _get_threshold,
    _suppress_small,
    apply_residual_guard,
    build_shared_document_type_counts,
)
from core.reporting.field_values import DURATION_REPORT_KEY, json_number
from core.reporting.registry import register_backend
from core.services.case.time_budget import contact_duration

_DURATION_FIELD = FeldBindung(
    (BindungsEintrag(DURATION_REPORT_KEY, _("Minuten"), slugs=("dauer",)),),
    bindet="report_key",
    field_type=FieldTemplate.FieldType.NUMBER,
)
_MISSING_CODE = "missing_field_values"
_MISSING_MESSAGE = _("Ereignisse ohne verwertbare Dauer sind in den Minutensummen nicht enthalten")
_MINUTE_KEYS = ("minutes", "billable_minutes", "case_minutes")
_SUM_KEYS = ("events", *_MINUTE_KEYS)
_CASE_LINKS_SUPPRESSED = CompletenessIssue(
    "case_links_suppressed", _("Angaben nach Fallbezug unterdrückt (k-Anonymität)."), severity="info"
)
_BY_TYPE = _("Zeit nach Kontaktart")
_BY_CASE_LINK = _("Zeit nach Fallbezug")
# Fixed, value-independent order of the second breakdown (ORDER_INPUT).
_CASE_LINKS = (
    ("no_case", _("Ohne Fall")),
    ("case_without_goal", _("Mit Fall, ohne Wirkungsziel")),
    ("open_goal", _("An offenem Wirkungsziel")),
    ("achieved_goal", _("An erreichtem Wirkungsziel")),
)


def _case_link(case_id, goal_id, goal_achieved, achieved_at, date_to) -> str:
    """Goal state on the last day of the period; achieved without a date counts as open."""
    if case_id is None:
        return "no_case"
    if goal_id is None:
        return "case_without_goal"
    if goal_achieved and achieved_at is not None and achieved_at <= date_to:
        return "achieved_goal"
    return "open_goal"


class _People:
    """Distinct persons of a bucket; a contact without a person is one person of its own."""

    __slots__ = ("anonymous", "clients")

    def __init__(self):
        self.clients: set = set()
        self.anonymous = 0

    def add(self, client_id) -> None:
        if client_id is None:
            self.anonymous += 1
        else:
            self.clients.add(client_id)

    def __len__(self) -> int:
        return len(self.clients) + self.anonymous


def _small_part(contributors: Counter, people: dict, threshold: int) -> bool:
    """An intersection with fewer than k contacts or k persons would be isolated by a subtotal."""
    return any(count < threshold or len(people[part]) < threshold for part, count in contributors.items())


@register_backend("contact-time")
class ContactTimeBackend(DatasetBackend):
    name = _("Zeitauswertung")
    description = _("Summiert dokumentierte Minuten nach Kontaktart, Abrechenbarkeit und Fallbezug.")
    population = TYPED_EVENTS
    required_module = "time_budget"
    value_columns = frozenset(_SUM_KEYS)
    fixed_columns = frozenset({"table"})
    disclosure_dimensions = frozenset({"event_counts"})
    feld_bindungen = (_DURATION_FIELD,)
    verfuegbarkeit = (Anforderung(feld_bindungen=(_DURATION_FIELD,), entity_type=DocumentType.EntityType.EVENT),)
    _EXPORT_BREAKDOWN = _Breakdown("records", "events_total", ORDER_INPUT, count_key="events")
    # Same margin: the guard also sees what one table reveals about the other.
    # A category is a bucket of people: a pinned value is a finding even at >= k contacts (K0-b).
    _CASE_LINK_BREAKDOWN = _Breakdown(
        "case_link_records", "events_total", ORDER_INPUT, count_key="events", reveals_person_gap=True
    )

    def contributions_for_type(self, document_type, facility, **kwargs):
        if not document_type.is_active:
            return ()
        return super().contributions_for_type(document_type, facility, **kwargs)

    def get_field_specs(self) -> list[FieldSpec]:
        return [
            FieldSpec("table", _("Aufschlüsselung")),
            FieldSpec("document_type", _("Kategorie")),
            FieldSpec("events", _("Ereignisse")),
            FieldSpec("minutes", _("Minuten gesamt")),
            FieldSpec("billable_minutes", _("Davon abrechenbar")),
            FieldSpec("case_minutes", _("Davon mit Fallbezug")),
        ]

    def build_dataset(self, facility, date_from, date_to) -> DatasetResult:
        binding = _DURATION_FIELD.leseschluessel(facility, entity_type=DocumentType.EntityType.EVENT)
        type_ids = set(binding.je_typ).union(binding.doppelt)
        kinds = (
            DocumentType.objects.for_facility(facility).filter(pk__in=type_ids, is_active=True).order_by("name", "pk")
        )
        rows = {
            kind.pk: {
                "document_type": kind.name,
                "events": 0,
                "minutes": Fraction(),
                "billable_minutes": Fraction(),
                "case_minutes": Fraction(),
                "contributors_by_part": Counter(),
                "people_by_part": defaultdict(_People),
            }
            for kind in kinds
        }
        links = {
            code: {
                "case_link": code,
                "events": 0,
                "minutes": Fraction(),
                "billable_minutes": Fraction(),
                "contributors_by_part": Counter(),
                "people_by_part": defaultdict(_People),
                "people": _People(),
            }
            for code, _label in _CASE_LINKS
        }
        events = (
            Event.objects.for_facility(facility)
            .filter(document_type_id__in=rows, is_deleted=False, occurred_at__date__range=(date_from, date_to))
            .values_list(
                "document_type_id",
                "data_json",
                "is_billable",
                "case_id",
                "client_id",
                "goal_id",
                "goal__is_achieved",
                "goal__achieved_at",
            )
        )
        missing = 0
        for type_id, data, billable, case_id, client_id, goal_id, achieved, achieved_at in events.iterator(
            chunk_size=2000
        ):
            row = rows[type_id]
            link = links[_case_link(case_id, goal_id, achieved, achieved_at, date_to)]
            row["events"] += 1
            link["events"] += 1
            link["people"].add(client_id)
            duration = contact_duration(data, binding.je_typ.get(type_id)) if isinstance(data, dict) else None
            if duration is None:
                missing += 1
                continue
            minutes = Fraction(str(duration))
            with_case = case_id is not None
            row["contributors_by_part"][billable, with_case] += 1
            row["people_by_part"][billable, with_case].add(client_id)
            link["contributors_by_part"][billable] += 1
            link["people_by_part"][billable].add(client_id)
            row["minutes"] += minutes
            link["minutes"] += minutes
            if billable:
                row["billable_minutes"] += minutes
                link["billable_minutes"] += minutes
            if with_case:
                row["case_minutes"] += minutes

        return DatasetResult(
            mode="rows",
            records=[row for row in rows.values() if row["events"]],
            summary={
                "published_counts": build_shared_document_type_counts(facility, date_from, date_to),
                # Only non-empty categories, like a GROUP BY: the guard counts each row as >= 1 event.
                "case_link_records": [link for link in links.values() if link["events"]],
            },
            completeness=[
                CompletenessIssue(_MISSING_CODE, _MISSING_MESSAGE, "warning", count=missing or None),
                *doppelbindungs_issues(replace(binding, doppelt=tuple(pk for pk in binding.doppelt if pk in rows))),
            ],
        )

    def prepare_export(self, facility, result: DatasetResult) -> DatasetResult:
        threshold = _get_threshold(facility)
        counts = result.summary["published_counts"]
        visible = []
        for raw in result.records:
            name = raw["document_type"]
            if name not in counts:
                continue
            row = dict(raw)
            if counts[name] != row["events"]:
                row.update(dict.fromkeys(_SUM_KEYS))
            else:
                contributors = sum(row["contributors_by_part"].values())
                if (
                    contributors < threshold
                    or 0 < row["events"] - contributors < threshold
                    or _people_count(row["people_by_part"].values()) < threshold
                ):
                    row.update(dict.fromkeys(_MINUTE_KEYS))
                elif _small_part(row["contributors_by_part"], row["people_by_part"], threshold):
                    # A published subtotal and its complements can isolate an intersection.
                    row["billable_minutes"] = row["case_minutes"] = None
            visible.append(row)

        sums = {
            key: sum(row[key] for row in visible)
            if visible and len(visible) == len(result.records) and all(row[key] is not None for row in visible)
            else None
            for key in _SUM_KEYS
        }
        # Both breakdowns must partition the same published event total, the
        # model of the residual guard (by_document_type and by_contact_stage
        # share total_contacts). A type the first breakdown omits or hides with
        # a count that differs from the shared counts leaves no such total; the
        # second breakdown would then re-add it as a difference (K3), so it is
        # withheld as a whole.
        links = (
            [_guard_minutes(dict(link), threshold) for link in result.summary.get("case_link_records", [])]
            if sums["events"] is not None
            else []
        )
        notes = [_CASE_LINKS_SUPPRESSED] if sums["events"] is None and result.summary.get("case_link_records") else []
        view = {
            "records": _suppress_small(
                visible, threshold, count_key="events", margin=sums["events"], order=ORDER_INPUT
            ),
            "case_link_records": _suppress_small(
                links, threshold, count_key="events", margin=sums["events"], order=ORDER_INPUT
            ),
            "events_total": sums["events"],
        }
        apply_residual_guard(view, threshold, (self._EXPORT_BREAKDOWN, self._CASE_LINK_BREAKDOWN))
        visible = view.get("records", [])
        links = view.get("case_link_records", [])
        sums["events"] = view["events_total"]
        for row in visible:
            if row["suppressed"]:
                row.update(dict.fromkeys(_MINUTE_KEYS))
        if sums["events"] is None or any(row["suppressed"] for row in visible):
            sums.update(dict.fromkeys(_MINUTE_KEYS))

        if any(value is not None for value in sums.values()):
            visible.append({"document_type": _("Gesamt"), **sums})
        for row in visible:
            row["table"] = _BY_TYPE
        visible.extend(_case_link_rows(links, sums))
        for row in visible:
            for key in _MINUTE_KEYS:
                if row[key] is not None:
                    row[key] = json_number(row[key])
        summary = stamp_threshold(
            {
                f"{key}_total": json_number(value) if isinstance(value, Fraction) else value
                for key, value in sums.items()
            },
            threshold,
        )
        return replace(
            result,
            records=project_records(visible, self.get_field_specs()),
            summary=summary,
            completeness=[*(replace(issue, count=None) for issue in result.completeness), *notes],
        )


def _people_count(groups) -> int:
    """Distinct persons of disjoint contact groups; a contact without a person stays one person."""
    groups = list(groups)
    return len(set().union(*(group.clients for group in groups))) + sum(group.anonymous for group in groups)


def _guard_minutes(link: dict, threshold: int) -> dict:
    """Row rule of the first breakdown, plus the person counts that gate the row and its minutes (K0-b)."""
    parts = link.pop("contributors_by_part")
    people = link.pop("people_by_part")
    link[PERSONS_KEY] = len(link.pop("people"))
    contributors = sum(parts.values())
    if (
        contributors < threshold
        or 0 < link["events"] - contributors < threshold
        # The row's persons include contacts without a duration; its minutes may still be one person's time.
        or _people_count(people.values()) < threshold
    ):
        link["minutes"] = link["billable_minutes"] = None
    elif _small_part(parts, people, threshold):
        link["billable_minutes"] = None
    return link


def _case_link_rows(links: list[dict], sums: dict) -> list[dict]:
    """Publish the minutes of the second breakdown all or nothing.

    The categories add up to the published total minutes, and "without case" is
    the total minus the case minutes. One hidden cell, or a hidden total of the
    first breakdown, would otherwise be the difference of published numbers.
    """
    show_minutes = (
        sums["minutes"] is not None
        and sums["case_minutes"] is not None
        and all(not link["suppressed"] and link["minutes"] is not None for link in links)
    )
    show_billable = (
        show_minutes
        and sums["billable_minutes"] is not None
        and all(link["billable_minutes"] is not None for link in links)
    )
    labels = dict(_CASE_LINKS)
    rows = []
    for link in links:
        minutes = link["minutes"] if show_minutes else None
        case_minutes = None
        if minutes is not None:
            case_minutes = Fraction() if link["case_link"] == "no_case" else minutes
        rows.append(
            {
                "table": _BY_CASE_LINK,
                "document_type": labels[link["case_link"]],
                "events": link["events"],
                "minutes": minutes,
                "billable_minutes": link["billable_minutes"] if show_billable else None,
                "case_minutes": case_minutes,
            }
        )
    return rows
