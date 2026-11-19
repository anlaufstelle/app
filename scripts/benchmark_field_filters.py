#!/usr/bin/env python3
"""Measure field filters and ordering ONLY in the isolated field_filter_perf database.

Run with development/test settings and the usual POSTGRES_* variables. The
script migrates, runs seed large, adds deterministic fixtures, then prints JSON
with EXPLAIN ANALYZE BUFFERS and warm Django-request timings. It never drops data.
Use --measure-only with application credentials to reuse the prepared database
without migrations, seeding, or ANALYZE maintenance.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
from contextlib import redirect_stdout
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from uuid import UUID

EVENT_TYPE_ID = UUID("6c39e61a-a3d4-4e22-85a6-055354d9968c")
CASE_TYPE_ID = UUID("abf54844-f3f9-4e9c-95f0-c827de0f9a43")
PERSON_TYPE_ID = UUID("69fbe714-65e5-41ef-aa5c-fb9ffbb2e8df")
BAN_TYPE_ID = UUID("6249bb35-cdef-44e5-a86e-4a70d4de74d4")


def allowed_database(name: str, *, seed_allowed: bool) -> bool:
    return seed_allowed and name == "field_filter_perf"


def _field_data(index, today):
    data = {
        "perf-bool": index % 2 == 0,
        "perf-auswahl": ["a", "b", "c"][index % 3],
        "perf-mehrfach": ["a"] if index % 2 else ["b", "c"],
        "perf-zahl": index % 100 + 0.5,
        "perf-datum": (today - timedelta(days=index % 90)).isoformat(),
    }
    if index % 10 == 0:
        for slug in ("perf-auswahl", "perf-mehrfach", "perf-zahl", "perf-datum"):
            if (index // 10) % 4 == 3:
                data.pop(slug)
            else:
                data[slug] = [None, "", []][(index // 10) % 4]
    return data


def _prepare():
    from django.core.management import call_command
    from django.utils import timezone

    from core.models import Case, Client, DocumentType, DocumentTypeField, Event, FieldTemplate, User
    from core.services.events import stage_index

    call_command("migrate", interactive=False, stdout=sys.stderr)
    call_command("seed", scale="large", stdout=sys.stderr)
    user = User.objects.select_related("facility").get(username="miriam")
    facility = user.facility
    clients = list(Client.objects.for_facility(facility).filter(is_active=True, is_deleted=False))
    now, today = timezone.now(), timezone.localdate()
    event_type, _ = DocumentType.objects.get_or_create(
        pk=EVENT_TYPE_ID,
        defaults={"facility": facility, "name": "Feldfilter Lastkontakt", "entity_type": "event"},
    )
    case_type, _ = DocumentType.objects.get_or_create(
        pk=CASE_TYPE_ID,
        defaults={"facility": facility, "name": "Feldfilter Lastfall", "entity_type": "case"},
    )
    person_type, _ = DocumentType.objects.get_or_create(
        pk=PERSON_TYPE_ID,
        defaults={"facility": facility, "name": "Feldfilter Lastperson", "entity_type": "client"},
    )
    options = [{"slug": slug, "label": slug.upper()} for slug in ("a", "b", "c")]
    for order, (slug, kind) in enumerate(
        [
            ("perf-bool", "boolean"),
            ("perf-auswahl", "select"),
            ("perf-mehrfach", "multi_select"),
            ("perf-zahl", "number"),
            ("perf-datum", "date"),
        ]
    ):
        field, _ = FieldTemplate.objects.get_or_create(
            facility=facility,
            slug=slug,
            defaults={
                "name": slug,
                "field_type": kind,
                "is_encrypted": False,
                "options_json": options if kind in {"select", "multi_select"} else [],
            },
        )
        for document_type in (event_type, case_type, person_type):
            DocumentTypeField.objects.get_or_create(
                document_type=document_type, field_template=field, defaults={"sort_order": order}
            )
    existing = Case.objects.for_facility(facility).filter(document_type=case_type).count()
    Case.objects.bulk_create(
        [
            Case(
                facility=facility,
                document_type=case_type,
                created_by=user,
                client=clients[index % len(clients)],
                title=f"Perf Fall {index:04}",
                data_json=_field_data(index, today),
            )
            for index in range(existing, 500)
        ],
        batch_size=1000,
    )
    cases = list(Case.objects.for_facility(facility).filter(document_type=case_type).order_by("title"))
    existing = Event.objects.for_facility(facility).filter(document_type=event_type).count()
    for start in range(existing, 50_000, 1000):
        Event.objects.bulk_create(
            [
                Event(
                    facility=facility,
                    document_type=event_type,
                    created_by=user,
                    client=cases[index % len(cases)].client,
                    case=cases[index % len(cases)],
                    occurred_at=now - timedelta(days=index % 90),
                    data_json=_field_data(index, today),
                )
                for index in range(start, min(start + 1000, 50_000))
            ],
            batch_size=1000,
        )
    original_ban_type = DocumentType.objects.for_facility(facility).filter(system_type="ban", is_active=True).first()
    if original_ban_type is None:
        raise RuntimeError("The large seed must contain an active ban type")
    ban_type, _ = DocumentType.objects.get_or_create(
        pk=BAN_TYPE_ID,
        defaults={
            "facility": facility,
            "name": "Feldfilter Last-Hausverbot",
            "system_type": "ban",
            "sensitivity": original_ban_type.sensitivity,
            "min_contact_stage": original_ban_type.min_contact_stage,
        },
    )
    for assignment in original_ban_type.fields.select_related("field_template"):
        DocumentTypeField.objects.get_or_create(
            document_type=ban_type,
            field_template=assignment.field_template,
            defaults={"sort_order": assignment.sort_order},
        )
    existing = Event.objects.for_facility(facility).filter(document_type=ban_type).count()
    if existing < 400:
        ban_clients = [
            client for client in clients if stage_index(client.contact_stage) >= stage_index(ban_type.min_contact_stage)
        ]
        if not ban_clients:
            raise RuntimeError("The large seed must contain people eligible for the ban type")
        Event.objects.bulk_create(
            [
                Event(
                    facility=facility,
                    document_type=ban_type,
                    created_by=user,
                    client=ban_clients[index % len(ban_clients)],
                    occurred_at=now,
                    data_json={
                        "aktiv": index % 3 != 0,
                        "bis": (today + timedelta(days=30 if index % 2 else -30)).isoformat(),
                    },
                )
                for index in range(400 - existing)
            ],
            batch_size=1000,
        )
    existing = Client.objects.for_facility(facility).filter(document_type=person_type).count()
    Client.objects.bulk_create(
        [
            Client(
                facility=facility,
                document_type=person_type,
                created_by=user,
                contact_stage="qualified",
                pseudonym=f"Perf Person {index:04}",
                data_json=_field_data(index, today),
            )
            for index in range(existing, 500)
        ],
        batch_size=1000,
    )
    people = list(Client.objects.for_facility(facility).filter(document_type=person_type).order_by("pseudonym"))
    existing = (
        Event.objects.for_facility(facility).filter(document_type=event_type, client__document_type=person_type).count()
    )
    for start in range(existing, 10_000, 1000):
        Event.objects.bulk_create(
            [
                Event(
                    facility=facility,
                    document_type=event_type,
                    created_by=user,
                    client=people[index % len(people)],
                    occurred_at=now - timedelta(days=index % 90),
                    data_json=_field_data(index, today),
                )
                for index in range(start, min(start + 1000, 10_000))
            ],
            batch_size=1000,
        )
    return user, today


def _queryset(path, params, user):
    from django.db.models import Max, Q

    from core.models import Client, DocumentType, Event
    from core.services.case import cases_with_live_client
    from core.services.entity_list_filters import apply_entity_list_filters, resolve_entity_list_filters
    from core.services.events.list_filters import event_list_queryset, resolve_event_list_filters
    from core.services.list_ordering import apply_list_ordering

    facility = user.facility
    request = SimpleNamespace(GET=params, current_facility=facility, user=user)
    if path == "/events/":
        filters = resolve_event_list_filters(params, facility, user)
        queryset = event_list_queryset(facility, user, filters).select_related(None).only("id")
        return apply_list_ordering(queryset, request, "events")
    if path == "/clients/":
        context = resolve_entity_list_filters(params, facility, user, DocumentType.EntityType.CLIENT)
        queryset = apply_entity_list_filters(
            Client.objects.for_facility(facility).filter(is_active=True, is_deleted=False), facility, user, context
        )
        queryset = queryset.annotate(
            last_contact=Max(
                "events__occurred_at",
                filter=Q(events__in=Event.objects.for_facility(facility).visible_to(user).filter(is_deleted=False)),
            )
        ).order_by("pseudonym")
        return apply_list_ordering(queryset, request, "clients")
    context = resolve_entity_list_filters(params, facility, user, DocumentType.EntityType.CASE)
    queryset = (
        apply_entity_list_filters(cases_with_live_client().for_facility(facility), facility, user, context)
        .select_related("client", "lead_user")
        .order_by("-created_at")
    )
    return apply_list_ordering(queryset, request, "cases")


def _explain(queryset):
    from django.db import connection

    sql, params = queryset.order_by().values("pk").query.sql_with_params()
    with connection.cursor() as cursor:
        # SQL is generated by Django; all field values remain bound parameters.
        cursor.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT COUNT(*) FROM (" + sql + ") matches", params)  # noqa: S608
        count_plan = cursor.fetchone()[0][0]
    page_plan = json.loads(queryset[:25].explain(analyze=True, buffers=True, format="json"))[0]
    return count_plan, page_plan


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure-only", action="store_true", help="Reuse prepared fixtures without setup or ANALYZE")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "anlaufstelle.settings.test")
    import django

    django.setup()
    from django.conf import settings
    from django.db import connection
    from django.test import Client, override_settings
    from django.utils import timezone

    from core.models import Case, Event, FieldTemplate, User
    from core.models import Client as Person
    from core.services.system.bans import active_ban_event_ids
    from core.signals.audit import _set_session_vars

    if not allowed_database(connection.settings_dict["NAME"], seed_allowed=getattr(settings, "SEED_ALLOWED", False)):
        raise SystemExit("Refusing to write: requires SEED_ALLOWED and POSTGRES_DB=field_filter_perf")
    if args.measure_only:
        user = User.objects.select_related("facility").get(username="miriam")
        today = timezone.localdate()
    else:
        with redirect_stdout(sys.stderr):
            user, today = _prepare()
        with connection.cursor() as cursor:
            cursor.execute("ANALYZE core_event")
            cursor.execute("ANALYZE core_case")
            cursor.execute("ANALYZE core_client")
    _set_session_vars(user.facility, is_super_admin=False)
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
        role_name, role_superuser, role_bypassrls = cursor.fetchone()
    event_params = {"doc_type": str(EVENT_TYPE_ID)}
    case_params = {"doc_type": str(CASE_TYPE_ID)}
    person_params = {"doc_type": str(PERSON_TYPE_ID)}
    field_ids = dict(
        FieldTemplate.objects.for_facility(user.facility)
        .filter(slug__in=["perf-zahl", "perf-datum"])
        .values_list("slug", "pk")
    )
    number_sort = f"own:field:{field_ids['perf-zahl']}"
    date_sort = f"own:field:{field_ids['perf-datum']}"
    person_number_sort = f"client:field:{field_ids['perf-zahl']}"
    since = (today - timedelta(days=30)).isoformat()
    scenarios = [
        ("contacts_boolean", "/events/", {**event_params, "f.perf-bool": "1"}),
        ("contacts_select", "/events/", {**event_params, "f.perf-auswahl": ["a", "b"]}),
        ("contacts_multiselect", "/events/", {**event_params, "f.perf-mehrfach": ["a"]}),
        ("contacts_number", "/events/", {**event_params, "f.perf-zahl.min": "40", "f.perf-zahl.max": "60"}),
        ("contacts_date", "/events/", {**event_params, "f.perf-datum.from": since}),
        ("contacts_exclude_option", "/events/", {**event_params, "f.perf-mehrfach.not": ["a"]}),
        ("contacts_exclude_type", "/events/", {"doc_type.not": [str(EVENT_TYPE_ID)]}),
        ("contacts_empty", "/events/", {**event_params, "f.perf-datum": ["-"]}),
        ("contacts_period", "/events/", {**event_params, "f.perf-bool": "1", "date_from": since}),
        ("contacts_active_bans", "/events/", {"active_bans": "1"}),
        ("persons_equality", "/clients/", {**person_params, "f.perf-bool": "1"}),
        ("persons_range", "/clients/", {**person_params, "f.perf-zahl.min": "40"}),
        ("persons_contact", "/clients/", {"e.doc_type": str(EVENT_TYPE_ID), "e.f.perf-bool": "1"}),
        (
            "persons_contact_period",
            "/clients/",
            {
                "e.doc_type": str(EVENT_TYPE_ID),
                "e.f.perf-bool": "1",
                "e.date_from": since,
            },
        ),
        ("persons_active_bans", "/clients/", {"active_bans": "1"}),
        ("persons_without_contact", "/clients/", {"e.not": "1", "e.date_from": since}),
        ("cases_equality", "/cases/", {**case_params, "f.perf-bool": "1"}),
        ("cases_range", "/cases/", {**case_params, "f.perf-zahl.min": "40"}),
        ("cases_without_contact", "/cases/", {"e.not": "1", "e.date_from": since}),
        ("cases_contact", "/cases/", {"e.doc_type": str(EVENT_TYPE_ID), "e.f.perf-bool": "1"}),
        (
            "cases_contact_period",
            "/cases/",
            {
                "e.doc_type": str(EVENT_TYPE_ID),
                "e.f.perf-bool": "1",
                "e.date_from": since,
            },
        ),
        ("contacts_order_time", "/events/", {**event_params, "sort": "own:base:occurred_at"}),
        ("contacts_order_number", "/events/", {**event_params, "sort": number_sort}),
        ("contacts_order_date", "/events/", {**event_params, "sort": date_sort}),
        ("contacts_order_person_number", "/events/", {**event_params, "sort": person_number_sort}),
        ("persons_order_number", "/clients/", {**person_params, "sort": number_sort}),
        ("cases_order_number", "/cases/", {**case_params, "sort": number_sort}),
    ]
    start = perf_counter()
    active_bans = active_ban_event_ids(user.facility)
    ban_python_ms = (perf_counter() - start) * 1000
    client = Client()
    client.force_login(user)
    rows = []
    with override_settings(ALLOWED_HOSTS=["testserver"]):
        for name, path, params in scenarios:
            # The preceding HTTP request clears the middleware's connection scope.
            _set_session_vars(user.facility, is_super_admin=False)
            start = perf_counter()
            queryset = _queryset(path, params, user)
            prepare_ms = (perf_counter() - start) * 1000
            count_plan, page_plan = _explain(queryset)
            response = client.get(path, params)
            if response.status_code != 200:
                raise RuntimeError(f"{name}: HTTP {response.status_code}")
            timings = []
            for _ in range(20):
                start = perf_counter()
                response = client.get(path, params)
                if response.status_code != 200:
                    raise RuntimeError(f"{name}: HTTP {response.status_code}")
                timings.append((perf_counter() - start) * 1000)
            rows.append(
                {
                    "scenario": name,
                    "request_p95_ms": statistics.quantiles(timings, n=100, method="inclusive")[94],
                    "request_median_ms": statistics.median(timings),
                    "prepare_ms": prepare_ms,
                    "count_execution_ms": count_plan["Execution Time"],
                    "page_execution_ms": page_plan["Execution Time"],
                    "count_plan": count_plan,
                    "page_plan": page_plan,
                }
            )
            print(f"{name}: p95={rows[-1]['request_p95_ms']:.1f} ms", file=sys.stderr)
    _set_session_vars(user.facility, is_super_admin=False)
    print(
        json.dumps(
            {
                "database": connection.settings_dict["NAME"],
                "measured_on": today.isoformat(),
                "python": platform.python_version(),
                "platform": platform.platform(),
                "cpu_count": os.cpu_count(),
                "postgres": connection.pg_version,
                "rls_role": {"name": role_name, "superuser": role_superuser, "bypassrls": role_bypassrls},
                "runs": 20,
                "events": Event.objects.count(),
                "benchmark_events": Event.objects.filter(document_type_id=EVENT_TYPE_ID).count(),
                "cases": Case.objects.for_facility(user.facility).count(),
                "persons": Person.objects.for_facility(user.facility).count(),
                "benchmark_persons": Person.objects.filter(document_type_id=PERSON_TYPE_ID).count(),
                "active_bans": len(active_bans),
                "ban_python_ms": ban_python_ms,
                "measurements": rows,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
