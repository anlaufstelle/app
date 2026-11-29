# ADR-054: Modulschalter je Einrichtung

- **Status:** Accepted
- **Date:** 2026-11-29
- **Deciders:** Tobias Nix für den Beschluss in #2788
- **Refs:** #2788, #2789, #2791

## Context

Einrichtungen sollen Funktionen entsprechend ihrem Arbeitsablauf ein- und ausblenden können. Die Übergabe im Zeitstrom und auf der Startseite erprobt die gemeinsame Umsetzung.

## Decision

Die Registry `core.modules` ordnet jedem Modul ein Feld in den Einrichtungseinstellungen und optional ein Elternmodul zu. Ein Kind ist wirksam, sobald es selbst und alle Vorfahren eingeschaltet sind. Ohne Einstellungsdatensatz gelten die Vorgaben. Die erste Vorgabe ist „Übergabe an“.

Navigation und Berichte verlangen weiterhin die Berechtigungen der Rolle und bei Bedarf ein aktives Modul. Modulgebundene Adressen bleiben registriert und liefern bei ausgeschaltetem Modul 404. Der Übergabe-Modus des Zeitstroms leitet auf die normale Ansicht zurück. Der Facility-Offline-Datensatz enthält die wirksamen Module und sein ETag ändert sich beim Umschalten.

## Consequences

Die Einstellung blendet Arbeitsbereiche aus. Vorhandene Daten werden weiter gesichert und unterliegen den bestehenden Aufbewahrungs-, Anonymisierungs- und Exportregeln. Das Audit-Protokoll hält den vorherigen und neuen Schalterwert fest.
