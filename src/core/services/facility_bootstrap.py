"""Grundausstattung einer Einrichtung im Produktionspfad (Refs #1883, #1970).

Eine frisch angelegte Einrichtung hat **null Dokumentationstypen**. Ohne
mindestens einen Typ mit ``entity_type: event`` bleibt die Typ-Auswahl in
``EventCreateView`` leer — es laesst sich kein einziger Kontakt dokumentieren.
Dieses Modul ist der eine Einstieg, der das behebt; ``setup_facility`` und der
Laufzeit-Anlagepfad im Django-Admin (``core/admin/organization.py``) rufen
beide :func:`ensure_facility_baseline` auf, statt einen zweiten Weg mit
abweichendem Ergebnis zu bauen (genau die Falle aus Refs #1884). Ein
Architektur-Guard (``test_architecture_guards_models.py``) pinnt das.

**Drei Bestaende, zwei Mechanismen (Refs #1970, #2134).**
Dokumentationstypen und Feldvorlagen kommen aus einem mitgelieferten Paket
unter ``core/packages/<name>.yaml`` — das ist der einzige Bestand, dessen
Fehlen die Einrichtung **blockiert**.
Schichtfenster und Schnellvorlagen werden aus derselben YAML-Quelle gelesen.
Der Bootstrap prüft je Liste, ob die Einrichtung schon Einträge hat, bevor er
den Startbestand anlegt. Schnellvorlagen hängen am stabilen Typ-Slug.

**Nur beim Anlegen.** Der Django-Admin zieht den Einstieg ausschliesslich bei
``change=False`` (``FacilityAdmin.save_model``). Die Leer-Pruefungen unten
arbeiten je Gruppe und koennen „noch nie ausgestattet" nicht von „bewusst leer
gehalten" unterscheiden — an einer bestehenden Einrichtung waere jedes
Speichern deshalb ein stilles Nachziehen: eine per ``--no-default-package``
katalogfrei angelegte Einrichtung bekaeme beim Umbenennen den Katalog,
geloeschte Standardschichten kaemen zurueck. ``setup_facility`` ruft den
Einstieg dagegen bei jedem Lauf — ein Wiederholungslauf ist eine ausdrueckliche
Operator-Handlung mit einer Ausgabe je Bestand.

**Ausstatten, nicht nachziehen.** Der Einstieg heisst
:func:`ensure_catalog_package` und nicht ``apply_…``, weil er genau eine Frage
beantwortet: „hat diese Einrichtung schon einen Katalog?" — wenn ja, fasst er
sie nicht an. Der Loader ist deklarativ und schreibt bei jedem Lauf die
Paket-Werte auf Bestandszeilen zurueck (``name``, ``sort_order``, ``color``,
``icon``, ``sensitivity``, ``min_contact_stage``; unveraenderlich sind nur
``slug``/``entity_type``/``system_type``, siehe ``core/packages/loader.py``).
Fuer ``manage.py load_package`` ist das die dokumentierte Ruecksync-Semantik,
die der Betreiber bewusst ausloest und mit ``--dry-run`` vorher sehen kann.
Ein Bootstrap-Aufrufer loest sie **nicht** bewusst aus: ``setup_facility``
laesst sich wiederholen (alle Anlagen sind ``get_or_create``), und ein
Wiederholungslauf wuerde sonst im Admin gepflegte Katalog-Eigenschaften still
auf den Auslieferungsstand zuruecksetzen. Wer den Auslieferungsstand
tatsaechlich nachziehen will, nimmt ``manage.py load_package --default``.

**Rollen-Voraussetzung.** Der Loader schreibt in fuenf FORCE-RLS-Tabellen
(``core_documenttype``, ``core_fieldtemplate``, ``core_documenttypefield``,
``core_fieldgroup``, ``core_fieldcondition``), der Rest der Grundausstattung in
zwei weitere (``core_quicktemplate``, ``core_timefilter``). Aus einem
HTTP-Request heraus setzt die ``FacilityScopeMiddleware`` den noetigen
Kontext; ein CLI-Aufrufer hat ihn nicht und braucht die BYPASSRLS-Admin-Rolle.
Die Fail-Loud-Pruefung (:func:`core.services.system.has_rls_bypass_context`)
liegt bewusst beim CLI-Aufrufer und nicht hier — im Request-Pfad waere sie
falsch. Der Admin-Pfad schreibt in eine **andere** Einrichtung als die des
Requests; gedeckt ist das ueber ``app.is_super_admin`` (Bypass-Zweig aller
``facility_isolation``-Policies seit Migration 0085/0091), und ``FacilityAdmin``
ist super_admin-only (Refs #1375).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from django.db import transaction

from core.models.document_type import DocumentType
from core.models.field_template import FieldTemplate
from core.models.organization import Facility
from core.models.quick_template import QuickTemplate
from core.models.time_filter import TimeFilter
from core.packages.catalog import parse_catalog_package
from core.packages.loader import PackageReport, load_package
from core.packages.schema import Package, QuickTemplateDef, TimeFilterDef
from core.services.dashboard.quick_templates import CORE_VALUES_KEY, filter_template_data


@dataclass(frozen=True)
class FacilityBaseline:
    """Was :func:`ensure_facility_baseline` tatsaechlich angelegt hat.

    ``package`` nennt die Auswahl (oder ``None`` beim Opt-out),
    ``package_report`` ist ``None``, wenn ein bestehender Katalog deshalb
    **unangetastet** blieb. Dasselbe ``None``-Signal nutzen die beiden
    Komfortlisten fuer bereits gepflegten Bestand.
    """

    package: str | None
    package_report: PackageReport | None
    quick_templates: list[QuickTemplate] | None
    time_filters: list[TimeFilter] | None


def _catalog_objects(facility: Facility):
    from core.services.knowledge_schema import without_knowledge_core_templates

    document_types = DocumentType.objects.for_facility(facility).exclude(entity_type=DocumentType.EntityType.KNOWLEDGE)
    field_templates = without_knowledge_core_templates(FieldTemplate.objects.for_facility(facility))
    return document_types, field_templates


def has_catalog_objects(facility: Facility) -> bool:
    """Traegt die Einrichtung schon Katalog-Objekte?

    Geprueft werden die beiden **Wurzel**-Objekte des Paketformats:
    Dokumentationstypen und Feldvorlagen. Alles Weitere (Feldgruppen,
    Feldzuordnungen, Bedingungen) haengt an ihnen und kann ohne sie nicht
    existieren. Beide tragen im Admin gepflegte Eigenschaften, die ein
    erneuter Paket-Lauf zuruecksetzen wuerde — deshalb genuegt schon eines von
    beiden, um die Einrichtung als ausgestattet zu behandeln.
    """
    # Hausform ``for_facility`` statt ``objects.filter(facility=…)`` (Refs #1834,
    # gepinnt in ``test_architecture_guards_models.py``). Soft-geloeschte Zeilen
    # zaehlen bewusst mit: der Loader wuerde sie ueber den Slug wiederfinden und
    # ueberschreiben, sie sind also genauso schuetzenswerter Bestand.
    document_types, field_templates = _catalog_objects(facility)
    return document_types.exists() or field_templates.exists()


def foreign_catalog_slugs(facility: Facility, package: Package) -> set[str]:
    """Vorhandene Typ-/Feld-Slugs, die ``package`` nicht deklariert."""
    package_slugs = {item.slug for item in package.document_types} | {item.slug for item in package.field_templates}
    document_types, field_templates = _catalog_objects(facility)
    existing_slugs = set(document_types.values_list("slug", flat=True))
    existing_slugs.update(field_templates.values_list("slug", flat=True))
    return existing_slugs - package_slugs


def ensure_catalog_package(facility: Facility, name: str) -> PackageReport | None:
    """Stattet eine katalogfreie Einrichtung einmalig mit ``name`` aus."""
    package = parse_catalog_package(name)
    with transaction.atomic():
        if has_catalog_objects(facility):
            return None
        return load_package(facility, replace(package, time_filters=(), quick_templates=()))


def ensure_time_filters(facility: Facility, definitions: tuple[TimeFilterDef, ...]) -> list[TimeFilter] | None:
    """Legt deklarierte Zeitfenster an, sofern noch keine gepflegt sind."""
    if TimeFilter.objects.for_facility(facility).exists():
        return None
    return [
        TimeFilter.objects.create(
            facility=facility,
            label=item.label,
            start_time=item.start_time,
            end_time=item.end_time,
            sort_order=item.sort_order if isinstance(item.sort_order, int) else index,
            is_active=item.is_active is not False,
        )
        for index, item in enumerate(definitions)
    ]


def ensure_quick_templates(facility: Facility, definitions: tuple[QuickTemplateDef, ...]) -> list[QuickTemplate] | None:
    """Legt deklarierte Schnellvorlagen nur an vorhandenen Typ-Slugs an."""
    if QuickTemplate.objects.for_facility(facility).exists():
        return None
    doc_types = {
        doc_type.slug: doc_type
        for doc_type in DocumentType.objects.for_facility(facility).filter(
            slug__in={item.document_type for item in definitions}
        )
    }
    created: list[QuickTemplate] = []
    for item in definitions:
        doc_type = doc_types.get(item.document_type)
        if doc_type is None:
            continue
        created.append(
            QuickTemplate.objects.create(
                facility=facility,
                document_type=doc_type,
                name=item.name,
                prefilled_data=filter_template_data(
                    doc_type,
                    {
                        **(item.prefilled_data if isinstance(item.prefilled_data, dict) else {}),
                        CORE_VALUES_KEY: item.core_values if isinstance(item.core_values, dict) else {},
                    },
                ),
                sort_order=item.sort_order if isinstance(item.sort_order, int) else len(created),
                is_active=item.is_active is not False,
            )
        )
    return created


def ensure_facility_baseline(facility: Facility, *, package: str | None = "default") -> FacilityBaseline:
    """Der EINE Einstieg fuer die Grundausstattung einer Einrichtung (Refs #1970).

    Beide Laufzeit-Anlagepfade rufen ihn auf — der Django-Admin
    (``core/admin/organization.py``, einziger Anlagepfad an der Oberflaeche;
    dort nur beim Anlegen, siehe Modul-Docstring) und ``manage.py
    setup_facility``. Ein zweiter Weg mit abweichendem Ergebnis war genau die
    Falle aus Refs #1884; ein Architektur-Guard
    (``test_architecture_guards_models.py``) pinnt deshalb, dass jede
    Facility-Anlage hier vorbeikommt.

    ``package=None`` ist das Opt-out von ``setup_facility``
    (``--no-default-package``) und laesst **nur** den Dokumentationstyp-Katalog
    weg. Die Schichtfenster haengen an keinem Katalog und entstehen trotzdem;
    Schnellvorlagen haengen an Katalog-Slugs und bleiben ohne Katalog
    zwangslaeufig leer.

    Fehler werden nicht geschluckt (siehe :func:`ensure_catalog_package`): die
    Transaktionsklammer nimmt bei einem kaputten Katalog auch Schichtfenster und
    Schnellvorlagen wieder mit, statt eine halb ausgestattete Einrichtung
    zurueckzulassen.
    """
    # Reihenfolge ist bedeutsam: der Katalog zuerst, weil die Schnellvorlagen an
    # seinen Slugs haengen — und weil ein Katalog-Fehler dann abbricht, bevor
    # ueberhaupt etwas anderes entstanden ist.
    comfort = parse_catalog_package(package or "default")

    with transaction.atomic():
        package_report = ensure_catalog_package(facility, package) if package is not None else None
        quick_templates = ensure_quick_templates(facility, comfort.quick_templates if package is not None else ())
        time_filters = ensure_time_filters(facility, comfort.time_filters)
    return FacilityBaseline(
        package=package,
        package_report=package_report,
        quick_templates=quick_templates,
        time_filters=time_filters,
    )
