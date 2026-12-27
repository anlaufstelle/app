# Fachkonzept Anlaufstelle

**Open-Source-Fachsystem für niedrigschwellige soziale Arbeit**

Autor: Barbara Nix, Tobias Nix
Stand: November 2026
Version: 1.11

---

### Änderungshistorie

| Version | Datum | Änderungen |
|---|---|---|
| 1.0 | Dezember 2025 | Erstfassung |
| 1.1 | Februar 2026 | Schichtkonzept durch benannte Zeitfilter ersetzt. Übergabe-Konzept aufgelöst — abgedeckt durch Arbeitsinfos (Hinweise, Aufgaben). Organisationshierarchie als offene Entscheidung markiert. |
| 1.2 | März 2026 | Alle offenen Entscheidungen geschlossen: Organisationshierarchie (Option 2: Klein + vorbereitet), JSONB (bedingt entschieden für Phase 1–3), Lizenz (AGPL v3). Phasenplan: die erste Phase gesplittet in 1a (zeigbarer Kern) und 1b (Fundament komplett). |
| 1.3 | April 2026 | Feld-Level-Sensitivität: Verschlüsselung und Sichtbarkeit entkoppelt (`FieldTemplate.sensitivity`). |
| 1.4 | April 2026 (2026-04-19) | Mobile-/Offline-Strategie (§ 16) auf Funktionsumfang aktualisiert; Sicherheitskonzept um 2FA, File Vault, RLS erweitert. |
| 1.5 | Mai 2026 (2026-05-10) | 5-Rollen-Modell mit `super_admin` als oberster, facility-übergreifender Rolle (Persona Jonas). Bisherige `admin`-Rolle in `facility_admin` umbenannt (UI-Label „Anwendungsbetreuung"). § 5 (Persona Jonas), § 6 (Berechtigungsmodell), § 9 (Role + Organization), § 14 (Glossar), § 18 (DSGVO-Tabelle), § 25 (Monitoring/Backup) entsprechend aktualisiert. Organisation explizit als reine Branding-Hülse formuliert (Variante b1, [ADR-018](adr/018-rollenmodell-superadmin.md)). DSGVO-Rechenschaftspflicht: jeder Cross-Facility-Lese-Zugriff erzeugt `SYSTEM_VIEW`-AuditLog. Refs #867, löst #866. |
| 1.6 | Juni 2026 (2026-06-20) | Doku-Audit-Nachzug (#1071 Block A): § 16 Offline-Krypto code-treu (non-extractable `CryptoKey` in IndexedDB statt „nur in-memory"; Offline-Edit-Einstieg als deferred #1111 statt „implementiert"; Idle-Key-Wipe + Bundle-Caps, [ADR-022](adr/022-offline-snapshot-keys.md)). § 19 Datenschutzfunktionen (Retention-Automatisierung [ADR-021](adr/021-retention-modell.md), K-Anonymisierung [ADR-023](adr/023-k-anonymization-statistik.md), 4-Augen-Löschung, DSGVO-Vorlagen als umgesetzt; Portabilität/Berichtigung weiter offen). § 14 Querverweis auf das Datenschutz-Glossar (`docs/glossar.md`). |
| 1.7 | Juli 2026 (2026-07-07) | Doku-Drift-Korrektur (#1417): § 16 Stufe 3 auf ADR-022-Re-Evaluationsstand (2026-06-29) gehoben — Offline-Edit-Einstieg ist verdrahtet und produktiv (#1111), inkl. Dead-Letter-Ansicht (`/offline/conflicts/`, auch offline erreichbar, #1396) und Fallaufgaben-Editieren (#1398). |
| 1.8 | September 2026 (2026-09-07) | Einsatzzwecke & Domänen-Pakete (#2140): § 1 Positionierung um die Öffnung über die Ursprungsdomäne ergänzt; § 3 als Arbeitsmodus neu gefasst (offene Sozial-/Lebensberatung und niedrigschwellige Beratungsstellen zuerst, Fit-/Anti-Fit-Tabellen, kuratierte Domänen Awareness/Frauenhaus/Jugendarbeit + generische Beratungsstelle); § 8 Roadmap-Zeile „Domänenbibliotheken" als umgesetzt markiert; § 11 verweist auf die YAML-Paket-Mechanik (`docs/packages.md`) und die vier mitgelieferten Pakete; § 14 Glossar um „Domänen-Paket", „Betreiber-Empfehlung" und „Quick-Exit" ergänzt. |
| 1.9 | September 2026 (2026-09-10) | § 5 um die Persona der Beratungsstellen-Domäne ergänzt (#2190). |
| 1.10 | Oktober 2026 (2026-10-07) | Softwarestand v0.99.6: Personenlose Kontakte und die Personen-Kontaktstufen „Nur Pseudonym“ und „Mit Zusatzangaben“ beschreiben die Pseudonymisierung als vorgesehenen Ablauf ohne Pflichtfeld für Klarnamen und unterscheiden Ereignisse ohne Person von inhaltlich anonymen Daten (#2430). |
| 1.11 | November 2026 (2026-11-12) | Softwarestand v0.99.10: Die Roadmap in § 8 führt Zielbilder ohne Prioritätsspalte, ohne Zusage und ohne Termin; neu aufgenommen sind die Konfigurationsthemen (Berichte, Module, Einrichtung im Browser, Konfigurationspakete, Rechtstexte und E-Mail-Vorlagen). § 7 und § 22 beschreiben den KDS-Export als nicht implementiert und nicht in der Roadmap (§ 8); § 22 erhält den Kerndatensatz als fachlichen Kontext und nennt IFT und EUDA statt DBDD/EBDD; BASiS bleibt fachlicher Prüfbedarf ohne implementierte Schnittstelle und ohne Roadmap-Eintrag. § 25 beschreibt die Anmeldung mit TOTP und Passkeys sowie die Kontenanlage per Einladung, bei der Ersteinrichtung und im technischen Notfall und verweist nicht mehr auf Roadmap-Schritte, die es nicht gibt (#2718). |

---

## Inhaltsverzeichnis

**Teil I: Fachlich-Strategisch**

1. [Produktvision & Positionierung](#1-produktvision--positionierung)
2. [Ausgangslage & Problemanalyse](#2-ausgangslage--problemanalyse)
3. [Zielgruppen](#3-zielgruppen)
4. [Produktprinzipien](#4-produktprinzipien)
5. [Nutzungsperspektive & Praxisszenarien](#5-nutzungsperspektive--praxisszenarien)
6. [Fachliche Kernkonzepte](#6-fachliche-kernkonzepte)
7. [Modulstruktur](#7-modulstruktur)
8. [Aktueller Stand und Roadmap](#8-aktueller-stand-und-roadmap)

**Teil II: Architektur & Domäne**

9. [Domänenmodell](#9-domänenmodell)
10. [Architekturentscheidungen](#10-architekturentscheidungen)
11. [Fachliche Domänenbibliothek](#11-fachliche-domänenbibliothek)
12. [Open-Source-Strategie](#12-open-source-strategie)
13. [Bewusste Abgrenzungen](#13-bewusste-abgrenzungen)
14. [Glossar](#14-glossar)

**Teil III: Ergänzungen**

15. [Technologie-Referenzarchitektur](#15-technologie-referenzarchitektur)
16. [Mobile- und Offline-Strategie](#16-mobile--und-offline-strategie)
17. [Nicht-funktionale Anforderungen](#17-nicht-funktionale-anforderungen)
18. [JSONB-Performance-Monitoring](#18-jsonb-performance-monitoring)
19. [Datenschutz: Implementierte Funktionen](#19-datenschutz-implementierte-funktionen)
20. [Barrierefreiheit](#20-barrierefreiheit)
21. [Internationalisierung und Sprache](#21-internationalisierung-und-sprache)
22. [Regulatorische Landschaft](#22-regulatorische-landschaft)
23. [Nachhaltigkeitsstrategie](#23-nachhaltigkeitsstrategie)
24. [Validierung des 30-Sekunden-Ziels](#24-validierung-des-30-sekunden-ziels)
25. [Administration und Betrieb](#25-administration-und-betrieb)
26. [Entscheidungsübersicht](#26-entscheidungsübersicht)

---

# Teil I: Fachlich-Strategisch

---

## 1. Produktvision & Positionierung

Anlaufstelle ist ein Open-Source-Fachsystem für die Dokumentation, operative Steuerung und Wirkungsmessung in niedrigschwelligen sozialen Einrichtungen. Es richtet sich an Kontaktläden, Notschlafstellen, Streetwork-Teams und vergleichbare Angebote der Sucht- und Wohnungslosenhilfe, die heute mit Papier, Excel und Kladden arbeiten — weil keine bezahlbare, passende Software existiert.

### Strategischer Schwenk

Das Projekt entstand 2009 als Konzept für ein Dokumentationssystem speziell für Kontaktläden (Diplomarbeit „Möglichkeiten und Grenzen von Management Software in sozialen Einrichtungen", FH Düsseldorf). Ein erster Prototyp wurde 2026 auf Basis der damaligen Ideen als Webanwendung realisiert. Aus der Arbeit am Prototyp und der Auseinandersetzung mit dem Feld hat sich eine größere Ambition entwickelt: Anlaufstelle soll nicht nur ein Dokumentationswerkzeug sein, sondern ein fachlich fundiertes, konzeptionell durchdachtes Produkt — ein Open-Source-Fachsystem, das die Arbeitsrealität niedrigschwelliger Einrichtungen ernst nimmt und auf Augenhöhe mit kommerzieller Fachsoftware steht, ohne deren Kosten und Komplexität mitzubringen.

### Positionierung

Anlaufstelle ist das Fachsystem, das die Lücke zwischen teurer Großträger-Software und selbstgebastelten Excel-Tabellen schließt — indem es Pseudonymisierung, Kontaktstufen und die Arbeitsrealität niedrigschwelliger Einrichtungen als Kernkonzepte behandelt, nicht als optionale Erweiterungen. Über die Ursprungsdomäne der Sucht- und Wohnungslosenhilfe hinaus richtet es sich an alle Einrichtungen, deren Arbeitsrealität demselben Muster folgt: offene Sprechstunden, anonyme Kontakte, Dokumentation statt Akte — von der Sozial-/Lebensberatung über Awareness-Teams bis zur Frauenhaus- und Jugendarbeit (siehe § 3).

### Abgrenzung zu bestehender Fachsoftware

Der Markt für Fachsoftware im Sozialbereich bedient drei Segmente: umfassende Enterprise-Suiten für Großträger und Komplexträger, spezialisierte Fallbearbeitungssysteme für Kommunen und Jugendämter sowie mittelständische Branchenlösungen für freie Träger in der Jugendhilfe. Für niedrigschwellige Einrichtungen bleibt eine systematische Lücke:

- **Zu teuer.** Preise sind häufig nicht einmal öffentlich einsehbar. Wo sie es sind, beginnen sie bei Bereichen, die für spendenfinanzierte Einrichtungen mit 5–30 Mitarbeitenden nicht tragbar sind.
- **Zu komplex.** Wochenlange Einführungsprojekte, Consulting-Verträge und umfangreiche Schulungen setzen Ressourcen voraus, die in der Zielgruppe schlicht nicht vorhanden sind.
- **Falsche Zielgruppe.** Kein gesichtetes System — kommerziell oder Open Source — bietet Pseudonymisierung als Kernkonzept oder dreistufige Kontaktmodelle. Alle setzen eine identifizierte Person als Ausgangspunkt voraus. Das passt nicht zu einer Realität, in der die Mehrzahl der Kontakte anonym bleibt.
- **Kein Open Source.** Kein einziges der etablierten Fachsysteme im deutschen Sozialsektor ist Open Source. Das erschwert Vertrauen im Umgang mit hochsensiblen Daten vulnerabler Zielgruppen und verhindert gemeinschaftliche Weiterentwicklung.

---

## 2. Ausgangslage & Problemanalyse

### Dokumentationsrealität in niedrigschwelligen Einrichtungen

Niedrigschwellige Einrichtungen der Sucht- und Wohnungslosenhilfe — Kontaktcafés, Notschlafstellen, Streetwork-Projekte, Tagesaufenthalte — dokumentieren ihre Arbeit überwiegend analog oder mit selbstgebauten Behelfslösungen:

- **Handschriftliche Besucherlisten** an der Tür, die am Dienstende in Excel übertragen werden.
- **A4-Kladden** als Informationsbuch zwischen Diensten, in denen wichtige Informationen über Klientel, aktive Hausverbote und offene Aufgaben festgehalten werden. Diese Kladden sind nicht durchsuchbar, nicht auswertbar und nur vor Ort einsehbar.
- **Excel-Tabellen** für die Kontaktstatistik, die händisch aus den Listen und Kladden zusammengetragen werden. Der Halbjahresbericht an den öffentlichen Fördermittelgeber — die zentrale Nachweispflicht — kostet die Einrichtungsleitung regelmäßig zwei bis drei Wochen Arbeit.
- **Selbstgebaute Access-Datenbanken**, erstellt von Sozialarbeiter:innen mit VHS-Kurs-Niveau-Wissen in Datenbankentwicklung, ohne Datenschutzkonzept, ohne Backup, ohne Wartung.

Diese Dokumentationsrealität ist kein Versagen der Einrichtungen. Sie ist eine rationale Antwort auf das Fehlen passender Werkzeuge.

### Warum bestehende Systeme nicht passen

Die Ursache liegt nicht in mangelnder Digitalisierungsbereitschaft, sondern in einer strukturellen Nicht-Passung zwischen dem Angebot an Fachsoftware und den Anforderungen niedrigschwelliger Arbeit:

**Kosten:** Kommerzielle Fachsysteme kalkulieren für Organisationen mit mehreren Hundert Mitarbeitenden. Niedrigschwellige Einrichtungen haben typischerweise 5–30 Mitarbeitende, eine Mischfinanzierung aus öffentlichen Mitteln und Spenden, und kein separates IT-Budget.

**Komplexität:** Etablierte Großträger- und Fallbearbeitungssysteme erfordern aufwendige Einführungsprojekte mit externer Beratung. In einer Einrichtung, in der die Leitung Nachtdienste übernimmt und der IT-Support im Trägerverband ein Halbtagsadministrator ist, fehlen dafür schlicht die Kapazitäten.

**Falsche Grundannahmen:** Jedes gesichtete System setzt als Ausgangspunkt eine identifizierte Person voraus — mit Name, Geburtsdatum, Adresse. In niedrigschwelligen Einrichtungen ist der typische Kontakt anonym. Die Klientel haben das Recht, ihren Namen nicht zu nennen. Viele Kontakte bestehen aus der Ausgabe von sterilem Spritzbesteck, einem kurzen Gespräch, einer Tasse Kaffee. Ein System, das als erstes nach einem Namen fragt, hat die Arbeitsrealität nicht verstanden.

### Spezifische Anforderungen der Zielgruppe

Aus der Arbeitsrealität ergeben sich Anforderungen, die in keinem gängigen System abgebildet sind:

**Pseudonymisierung als Grundprinzip.** Klientel werden unter einem Pseudonym geführt, das das Team vergibt. Die Zuordnung Pseudonym → reale Person existiert ausschließlich im Kopf der Mitarbeitenden. Das System kennt keinen Klarnamen. Dies ist kein Workaround, sondern fachlich gewollt und datenschutzrechtlich geboten.

**Flexible Arbeitszeitmodelle.** Niedrigschwellige Einrichtungen arbeiten in unterschiedlichen Zeitstrukturen: Nachtcafés im Schichtbetrieb (21:30–09:00), Beratungsangebote in Bürozeiten (09:00–17:00), Streetwork in flexiblen Einsatzzeiten. Das System muss alle Modelle unterstützen, ohne eines davon vorauszusetzen. Die Frage „Was ist zuletzt passiert?" bezieht sich auf einen Arbeitszeitraum — ob das eine Nachtschicht oder ein Bürotag ist, bestimmt die Einrichtung.

**Niedrige IT-Ausstattung.** Ein gemeinsam genutzter Desktop-PC im Büro, vielleicht ein Laptop in der Küche, private Smartphones der Mitarbeitenden. Kein Server vor Ort, kein Netzwerkadministrator, kein stabiles WLAN in jedem Raum.

**Extreme Einfachheit.** Das System konkurriert mit einer Kladde und einem Kugelschreiber. Wenn die digitale Erfassung eines Kontakts länger dauert als der handschriftliche Eintrag, wird das System nicht genutzt. Erlernbar in zwei bis drei Stunden ist die Anforderung.

### Die Diplomarbeit als empirische Grundlage

Die Diplomarbeit „Möglichkeiten und Grenzen von Management Software in sozialen Einrichtungen" (FH Düsseldorf, 2009) untersuchte die Dokumentationspraxis am Beispiel der Einrichtung „Knackpunkt" in Düsseldorf — einem Kontaktladen für drogengebrauchende Menschen. Die Arbeit umfasste Interviews mit der Einrichtungsleitung, hauptamtlichen Mitarbeitenden und einem Datenbankentwickler, eine Analyse bestehender Dokumentationssysteme sowie den Entwurf eines Datenmodells und UI-Konzepts.

Die zentralen Erkenntnisse von 2009 haben sich als erstaunlich stabil erwiesen:

- Das Informationsbuch (Kladde) ist das wichtigste Arbeitsinstrument — aber es ist nicht durchsuchbar, nicht auswertbar und nur vor Ort verfügbar.
- Die Klientel ist formal anonym. Ein System muss ohne Klarnamen funktionieren.
- Frei konfigurierbare Dokumentationstypen sind notwendig, weil jede Einrichtung eigene Leistungen und Kategorien hat.
- Einrichtungsübergreifender Datenaustausch innerhalb eines Trägers fehlt, selbst wenn die Einrichtungen zum selben Verband gehören.
- Die IT-Kompetenzlücke ist real: „Man sollte einen IT-Spezialisten beauftragen. Sozialarbeiter sollen Sozialarbeit machen."

Was 2009 fehlte und heute essenziell ist: DSGVO-Konformität, mobile Nutzung (Streetwork), Berechtigungsmodell, Mandantenfähigkeit, Verschlüsselung und API-Schnittstellen.

---

## 3. Zielgruppen

### Primäre Zielgruppe: Ein Arbeitsmodus, nicht eine Einrichtungsart

Anlaufstelle richtet sich an alle Einrichtungen, deren Arbeitsrealität einem gemeinsamen Muster folgt: Menschen kommen **ohne Termin** und **ohne Klarnamen**; die Mehrzahl der Kontakte bleibt **anonym oder pseudonym**. Der Arbeitsablauf ist *Kontakt → kurze Dokumentation → (optional) Fallarbeit → Statistik*; Kommunikation und Terminierung laufen außerhalb des Systems. Anlaufstelle dokumentiert die Arbeit, nicht die Akte.

An erster Stelle stehen **offene Sozial- und Lebensberatung sowie niedrigschwellige Beratungsstellen** — Anlaufstellen, die ohne Termin und ohne Voraussetzung aufgesucht werden können. Gleichrangig dazu gehören die Bestandsbeispiele der Ursprungsdomäne:

- **Kontaktläden und Kontaktcafés** — Einrichtungen der niedrigschwelligen Suchthilfe, in denen drogengebrauchende Menschen steriles Besteck erhalten, einen Ort zum Verweilen finden und bei Bedarf Beratung in Anspruch nehmen.
- **Notschlafstellen** — Einrichtungen der Wohnungslosenhilfe, die eine Übernachtungsmöglichkeit, Grundversorgung und erste Anlaufpunkte für weiterführende Hilfen bieten.
- **Aufsuchende Arbeit / Streetwork** — Mobile soziale Arbeit im öffentlichen Raum, bei der Kontakte häufig spontan, flüchtig und anonym sind.
- **Tagesaufenthalte** — Einrichtungen, die tagsüber einen geschützten Raum bieten — mit Verpflegung, Postadresse, Beratungsangeboten.
- **Drogen- und Suchthilfe** — Konsumräume, Substitutionsambulanzen (dokumentarischer Anteil), niedrigschwellige Beratungsstellen.

Gemeinsames Merkmal: Die Mehrzahl der Kontakte ist anonym oder pseudonym. Die Dokumentation dient der operativen Informationsweitergabe im Team, der Nachweispflicht gegenüber Fördermittelgebern und — bei qualifizierten Kontakten — der fachlichen Prozesssteuerung.

### Weitere Einsatzzwecke

Ein Einsatzzweck passt zu Anlaufstelle, wenn seine Arbeitsrealität *Kontakt → kurze Dokumentation → (optional) Fallarbeit → Statistik* ist, wenn Anonymität und Pseudonymität fachlich gewollt sind und wenn Kommunikation und Terminierung in anderen Systemen oder außerhalb stattfinden dürfen. Er passt schlecht, wenn Klarnamens-Akten, Korrespondenz mit Behörden oder Live-Kommunikationskanäle der Kern der Arbeit sind.

Für die folgenden Domänen liefert Anlaufstelle kuratierte **Domänen-Pakete** (siehe [docs/packages.md](packages.md) und die jeweilige Paket-Doku):

- **Awareness-Teams** (Paket `awareness`, [docs/packages-awareness.md](packages-awareness.md)) — Festivals, Klubs und Großveranstaltungen. Kontakte sind überwiegend anonym, die Dokumentation geschieht unter Zeitdruck neben dem Betrieb, oft ohne Netz — genau das Offline- und Strichlisten-Profil von Anlaufstelle. Hohe Sensitivität (sexualisierte Gewalt, Diskriminierung) wird durch Sensitivitätsstufen und erzwungene Verschlüsselung getragen; Platzverweise lassen sich über den Systemtyp `ban` abbilden.
- **Frauenhaus und Gewalt-Fachberatung** (Paket `frauenhaus`, [docs/packages-frauenhaus.md](packages-frauenhaus.md)) — Pseudonyme Klientel, hohe Art.-9-Dichte, Fallarbeit mit Zielen („sichere Wohnsituation") und Fördermittel-Statistik. Vorbedingung ist der **Quick-Exit** (Schnell-verlassen-Aktion mit optionalem Sichtschutz, siehe Glossar): Dokumentation geschieht oft in Gegenwart gefährdender Situationen am Empfangsplatz.
- **Mobile und offene Jugendarbeit** (Paket `jugendarbeit`, [docs/packages-jugendarbeit.md](packages-jugendarbeit.md)) — Jugendzentren, Fanprojekte, aufsuchende Arbeit. Streetwork-Profil mit Offline, allgegenwärtige Anonym-Strichlisten, U18-Schwerpunkt und Träger-Reporting.
- **Sozial-/Lebensberatungsstelle mit offener Sprechstunde** (Paket `beratungsstelle`, [docs/packages-beratungsstelle.md](packages-beratungsstelle.md)) — die generische Domäne aus der Positionierung: offene Sprechstunden, anonyme Kurzberatung, Formularhilfe und Vermittlung, ohne die Sucht-/Medizin-Typen des Standardkatalogs.

Mittlere Fits, die Anlaufstelle als Randsystem nutzen können, ohne Kernprodukt zu sein: **Telefonseelsorge** (nur als Schichtstatistik-/Dokumentations-Randsystem, da Kanal-Integration fehlt), **Opfer- und Antidiskriminierungsberatung** sowie **Schwangerschaftsberatung** (jeweils mit dem Vorbehalt, dass Klarnamen-Korrespondenz außerhalb bleibt).

#### Fit-Übersicht

| Einsatzzweck | Fit | Paket/Verweis |
|---|---|---|
| Sozial-/Lebensberatungsstelle mit offener Sprechstunde | sehr hoch | Paket `beratungsstelle` (#2145) |
| Awareness-Teams (Festivals, Klubs, Großveranstaltungen) | sehr hoch | Paket `awareness` |
| Frauenhaus / Gewalt-Fachberatung | sehr hoch | Paket `frauenhaus` (Vorbedingung Quick-Exit) |
| Mobile / offene Jugendarbeit | hoch | Paket `jugendarbeit` |
| Telefonseelsorge | mittel | nur als Schichtstatistik-Randsystem |
| Opfer- / Antidiskriminierungsberatung | mittel | ohne Paket |
| Schwangerschaftsberatung | mittel | ohne Paket |

#### Anti-Fits — wofür Anlaufstelle bewusst nicht gebaut ist

| Einsatzzweck | Begründung |
|---|---|
| Klarnamen-Behördenkorrespondenz / Aktenführung | Das Datenmodell ist pseudonym; die Dokumentation ist keine Akte im Rechtssinne. Wer Klarnamen-Akten und Behördenkorrespondenz als Kern braucht, ist mit einem Aktensystem besser bedient. |
| Kanal-zentrierte Dienste (Krisenchat, Telefonie) | Kommunikationskanäle sind bewusst ausgegrenzt (Prinzip 8, § 13 „Klientelportal"); die Dokumentation geschieht hinterher, nicht im Kontakt. |
| Terminplanung / Dienstplanung | Anlaufstelle ersetzt nicht die Dienstplanung (Prinzip 8); Zeitfenster sind Sichten, keine Schicht-Container (§ 13 „Zeitfenster als Datenmodell"). |
| Klientelportal / Self-Service | Klientel-Login, Selbstregistrierung und Self-Service sind verworfen, auch für Berichtigung ([ADR-013](adr/013-dsgvo-art16-no-selfservice.md), [ADR-041](adr/041-berichtigungsworkflow-intern.md)). |
| Hinweisgebersystem (HinSchG) | Braucht einen anonymen Inbound-Kanal für Fremde und einen Rückfrage-Kanal — strukturell ein anderer Anwendungstyp. |

### Sekundäre Zielgruppe: Kleine und mittlere Träger

- **Träger mit mehreren niedrigschwelligen Standorten**, die eine einheitliche Dokumentation und standortübergreifende Auswertung benötigen.
- **Ambulante Hilfen** in kleinem Umfang — Betreuungsvereine, Nachbarschaftshilfen, aufsuchende Arbeit.
- **Projektförmige soziale Arbeit** — Modellprojekte, befristete Angebote, die eine einfache, schnell einrichtbare Dokumentation brauchen und keinen langfristigen Softwarevertrag eingehen wollen.

### Technische Zielgruppe

- **Selbst-Hoster** — Träger, die das System auf eigener Infrastruktur betreiben. Hardwarebedarf: [Admin-Handbuch § 1 — Voraussetzungen](admin-guide.md#hardware). Anlaufstelle muss mit `docker compose up` installierbar sein.
- **Open-Source-Contributors** — Entwickler:innen, die sich für soziale Software interessieren und ein Projekt suchen, das fachlich fundiert, technisch sauber und gesellschaftlich relevant ist.
- **Dienstleister im Sozialsektor** — IT-Unternehmen und Beratungsfirmen, die Einrichtungen bei der Digitalisierung begleiten und ein anpassbares, lizenzkostenfreies System als Grundlage nutzen wollen.

---

## 4. Produktprinzipien

Anlaufstelle folgt acht Leitprinzipien, die als Entscheidungsregeln bei Zielkonflikten dienen. Sie sind das Ergebnis der Auseinandersetzung mit der Domäne und stehen bewusst in einer Rangfolge.

### Prinzip 1: Chronik als primäre Sicht

Die primäre Organisationseinheit der Dokumentation ist die Chronik einer Person — der zeitliche Verlauf aller Kontakte, Leistungen und Ereignisse, zugeordnet über das Pseudonym. Zeitliche Gruppierungen (benannte Zeitfilter wie „Nachtdienst" oder „Vormittag") sind Sichten auf diese Chronik, nicht deren Container.

*Das bedeutet konkret:* Jedes dokumentierte Ereignis gehört zu einer Person (oder ist anonym). Der Zeitstrom ist eine eigene Seite. Er zeigt die Ereignisse für den gewählten Tag und bei Bedarf für eine Schicht. Die Startseite bietet eine kurze Feed-Vorschau und einen Einstieg zum Zeitstrom. Zeitfilter sind gespeicherte Konfiguration; Ereignisse bleiben zeitgestempelte Einzelobjekte. Schichtnotizen sind an ein Schichtdatum und optional an einen Zeitfilter gebunden; ihre Fenstergrenzen werden bei der Anlage eingefroren.

### Prinzip 2: Einrichtung als Ausgangspunkt

Anlaufstelle denkt von der Einrichtung her: ein konkreter Standort mit eigenem Team, eigenen Dokumentationstypen und eigenen Berechtigungen. Eine Installation unterstützt mehrere Einrichtungen unter einer Organisation.

*Das bedeutet konkret:* Personen, Ereignisse und Dokumentationstypen gehören jeweils zu einer Einrichtung. Mitarbeitende sind an ihre Einrichtung gebunden. Weitere Einrichtungen werden über den Django-Admin oder `setup_facility` angelegt. Der Organisationsname erscheint in der Navigation; `/system/organization/` zeigt der Systemadministration Organisation und Einrichtungen. Client hat ausschließlich den Einrichtungsbezug, keinen zusätzlichen Organisations-Fremdschlüssel.

### Prinzip 3: Semantik vor freiem Feldchaos

Dokumentationsfelder haben eine Bedeutung. Sie sind nicht einfach benannte Textfelder, sondern tragen Metadaten: Datentyp, Zuordnung zu einem Dokumentationstyp, Sensitivitätsstufe und Berichtsschlüssel. Aufbewahrungsfristen werden am Dokumentationstyp und in den Einrichtungseinstellungen konfiguriert, nicht am einzelnen Feld. Diese Semantik ermöglicht automatische Auswertung, Datenschutzsteuerung und typenübergreifende Suche.

*Das bedeutet konkret:* Wenn eine Einrichtung ein Feld „Dauer" definiert und ihm den Berichtsschlüssel `dauer_minuten` gibt, weiß das System, dass dessen Werte in die Minutensummen des Beratungsberichts gehören — unabhängig davon, wie die Einrichtung das Feld nennt. Es ist nicht einfach Spalte 7 in einer Excel-Tabelle.

### Prinzip 4: Arbeitsinfo neben Dokumentation

Nicht alles, was Mitarbeitende festhalten, ist Dokumentation. Hinweise wie „Bitte bei Frau M. nachhaken, ob der Termin beim Sozialamt stattgefunden hat" oder „Herr K. hat seine Jacke hier vergessen" sind operative Informationen mit eigenem Lebenszyklus: offen, in Bearbeitung, erledigt, verworfen. Sie gehören nicht in die Chronik der Person, sondern in ein eigenes operatives System.

*Das bedeutet konkret:* Arbeitsinfos (Hinweise und Aufgaben) sind ein eigener Bereich mit eigenem Status und eigener Sichtbarkeit. Sie können mit Personen verknüpft sein, sind aber keine Dokumentation im fachlichen Sinn. Eine eigene automatische Löschfrist für WorkItems ist nicht implementiert; personenbezogene Inhalte werden bei der Anonymisierung der Person redigiert. Für die Informationsweitergabe zwischen Diensten gibt es außerdem die Übergabe unter `/handover/` mit Kennzahlen, dringenden Aufgaben und verschlüsselter Schichtnotiz. Die Schichtnotiz hat eine eigene konfigurierbare Aufbewahrungsfrist (Vorgabe: 90 Tage).

### Prinzip 5: Fälle vor losem Eintragshaufen

Zusammenhängende Arbeit an oder mit einer Person — ein Beratungsprozess, eine Begleitung durch eine Krise, eine Vermittlung in Wohnraum — bildet einen Fall. Der Fall ist eine Klammer um Ereignisse, die inhaltlich zusammengehören. Er ist nicht von Anfang an nötig, aber als Strukturoption verfügbar.

*Das bedeutet konkret:* Im Alltag eines Kontaktladens sind die meisten Einträge einzelne Kontakte ohne Fallbezug. Aber wenn aus einem Kurzbesuch ein Beratungsprozess wird, kann ein Fall eröffnet werden, der alle zugehörigen Ereignisse zusammenfasst und die Grundlage für Wirkungsmessung bildet.

### Prinzip 6: Wirkung vor reiner Aktivitätszählung

„347 Kontakte im letzten Halbjahr" beantwortet die Frage, was getan wurde — nicht, was bewirkt wurde. Anlaufstelle macht neben Aktivitätszählungen auch Wirkung dokumentierbar: Ziele formulieren, Meilensteine festhalten, Veränderungen sichtbar machen.

*Das bedeutet konkret:* Neben der quantitativen Statistik (Kontakte, Leistungen, Alterscluster) gibt es die Möglichkeit, Outcomes zu erfassen: „Frau M. hat eine Wohnung gefunden", „Herr K. hat den Substitutionsplatz angetreten". Das ist keine Pflicht, aber eine Option für Einrichtungen, die über Aktivitätszählung hinausgehen wollen.

### Prinzip 7: Kontextbezogener Zugriff vor statischen Rollen

Wer welche Daten sehen darf, hängt nicht nur von der Rolle ab, sondern vom Kontext: der Sensitivität von Dokumentationstyp und Feld und der Zugehörigkeit zur Einrichtung. Ein Fünf-Rollen-Modell ist der Ausgangspunkt, aber die Steuerung erfolgt kontextbezogen. Die Kontaktstufe der Person steuert die Sichtbarkeit nicht; sie bestimmt, welche Dokumentationstypen zugeordnet werden können, ob eine Löschung eine zweite Person braucht, ob das Öffnen der Person protokolliert wird und welche Fristen gelten.

*Das bedeutet konkret:* Eine nebenamtliche Mitarbeiterin (Rolle „Assistenz") sieht die Kontaktliste und kann Kurzbesuche dokumentieren. Sie sieht alle Einträge und Felder der Sensitivität „Normal" — auch bei Personen der Stufe „Mit Zusatzangaben", etwa einen Kontakt samt Notiz —, aber keine Einträge oder Felder der Stufen „Erhöht" und „Hoch", etwa ein Krisengespräch. Eine Fachkraft sieht bis „Erhöht"; Inhalte der Stufe „Hoch" (etwa medizinische Versorgung oder die Inhalte eines Beratungsgesprächs) sehen nur Leitung und Anwendungsbetreuung.

### Prinzip 8: Offene Architektur vor Einzwecklösung

Anlaufstelle ist kein geschlossenes System. Es bietet CSV-, PDF- und JSON-Exporte sowie konfigurierbare Dokumentationstypen und Domänen-Pakete. Eine externe REST-API zur Integration mit Trägersystemen ist ein Zielbild (§ 8); die vorhandenen JSON-Endpunkte dienen der sitzungsgebundenen internen Oberfläche und dem Offline-Modus. Das Ziel ist nicht, alles selbst zu können, sondern sich gut in ein Ökosystem einzufügen.

*Das bedeutet konkret:* Anlaufstelle ersetzt nicht die Personalverwaltung, nicht die Buchhaltung und nicht die Dienstplanung. Aber es exportiert Statistiken in Formaten, die der Fördermittelgeber versteht. Eine externe API, über die ein Trägersystem Daten abfragen könnte, bleibt ein Zielbild.

---

Einrichtungen übertragen Dokumentationstypen, Feldvorlagen, Zeitfenster
und Schnellvorlagen als Konfigurationspaket. Die Anwendungsbetreuung
prüft die vorgeschlagenen Änderungen, sichert die Ausgangskonfiguration
und entscheidet über vorhandene Definitionen. Kopien erlauben Varianten
mit eigenen Slugs. Die fachlichen Daten bleiben bei ihrer Einrichtung.

## 5. Nutzungsperspektive & Praxisszenarien

### Personas

#### Selin — Sozialarbeiterin im Nachtdienst

Selin ist 32, hauptamtliche Sozialarbeiterin in einem Kontaktcafé für wohnungslose Frauen. Sie arbeitet nachts (21:30–09:00), zu zweit. Ihre IT-Kenntnisse sind grundlegend: Smartphone, E-Mail, gelegentlich Excel. Während des Dienstes dokumentiert sie Kontakte, verteilt steriles Spritzbesteck, führt Krisengespräche, macht medizinische Erstversorgung. Zwischen Tür und Angel muss sie wissen: Wer war zuletzt da? Gibt es aktive Hausverbote? Hat jemand eine Nachricht hinterlassen?

**Was sie braucht:** Einen Kontakt in 30 Sekunden dokumentieren. Offene Hinweise und Aufgaben der Kolleg:innen sehen. Wissen, was ansteht. Kein Formular, das fünf Pflichtfelder hat, bevor sie „Kurzbesuch" eintragen kann.

#### Deniz — Streetworker

Deniz ist 26, Streetworker in einem Team, das im Bahnhofsviertel unterwegs ist. Er arbeitet draußen, bei jedem Wetter, mit dem Smartphone in der Jackentasche. Die meisten Kontakte sind kurz: ein Gespräch, eine Vermittlung an die Notschlafstelle, manchmal eine Krisenintervention auf der Parkbank. Er kennt viele Menschen beim Spitznamen, manche gar nicht.

**Was er braucht:** Vom Handy aus dokumentieren, auch bei schlechtem Netz. Nachschlagen, ob jemand schon bekannt ist. Eine Notiz hinterlassen, die die Kollegin in der Einrichtung am nächsten Tag sieht.

#### Heike — Einrichtungsleitung

Heike ist 48, leitet eine niedrigschwellige Einrichtung eines freien Trägers. Ihr Team umfasst 11 Personen (Haupt- und Nebenamt). Sie koordiniert die Wochenplanung, führt die Teamsitzung, vergibt Pseudonyme und erstellt halbjährlich den Bericht an den Fördermittelgeber. Der Bericht ist ihre größte Zeitfresser-Aufgabe: Daten aus Kladden, Zählblättern und Excel-Tabellen zusammentragen, anonymisieren, aggregieren. Das dauert zwei bis drei Wochen.

**Was sie braucht:** Auf Knopfdruck wissen, wie viele Kontakte es im letzten Halbjahr gab, aufgeschlüsselt nach Leistungsart und Alterscluster. Einen druckfertigen Bericht für den Fördermittelgeber. Überblick über den Verlauf einzelner Klientel. DSGVO-Sicherheit.

#### Amira — Beraterin in der offenen Sprechstunde

Amira ist 35, Beraterin in der offenen Sprechstunde einer Sozial-/Lebensberatungsstelle. Menschen kommen ohne Termin und oft ohne Klarnamen; die Kurzberatung bleibt anonym dokumentierbar, ab einem stabilen Pseudonym beginnt ein Beratungsgespräch. Am Vormittag führt sie die offene Sprechstunde, am Nachmittag die zweite Sprechstunde, am frühen Abend Termine und Formularhilfe. Viele Kontakte sind kurz: eine Auskunft, eine Vermittlung an eine Fachstelle, ein ausgefülltes Formular. Sie behält im Blick, wer zuletzt da war und ob eine Vermittlung oder ein Folgetermin noch offen ist.

**Was sie braucht:** Einen anonymen Kurzkontakt in wenigen Sekunden dokumentieren. Eine Vermittlung an eine Fachstelle oder Behörde anlegen und im Team sichtbar machen. Formularhilfe und Folgetermine zuordnen können. Ein schlankes Formular für die Kurzberatung, ohne Pflichtfelder, die bei einem anonymen Kontakt gar nicht zu befüllen wären.

#### Jonas — Systemadministration (`super_admin`)

Jonas ist 41, zuständig für die IT bei einem Trägerverband, der fünf niedrigschwellige Einrichtungen betreibt. Er hostet die Anlaufstelle-Installation auf einem eigenen Server. Er ist kein Softwareentwickler, aber er kann Linux-Server administrieren, Docker-Container starten und Backups einrichten. Er hat kein Budget für externe IT-Dienstleister. Jede neue Software bedeutet für ihn: Installation, Datensicherung, Benutzerverwaltung, DSGVO-Dokumentation.

**Rolle im System:** Jonas trägt die Rolle `super_admin` — die einzige Rolle, die facility-übergreifend arbeitet. Er sieht den `/system/`-Bereich (alle Einrichtungen, Pre-Auth-AuditLogs, Bootstrap-Tools), interagiert aber im Tagesgeschäft nicht mit der fachlichen Dokumentation. Mitarbeitende einer Einrichtung kommen mit ihm nur indirekt in Berührung — über das Anlegen neuer Anwendungsbetreuungs-Konten (`facility_admin`) oder bei Recovery-Fällen.

**Was er braucht:** Ein System, das mit `docker compose up` läuft. Automatische Backups. Eine Bootstrap-Routine, die ohne Default-Passwörter den ersten Super-Admin-Account anlegt (`manage.py create_super_admin`). DSGVO-Vorlagen, die er nur noch ausfüllen muss.

> **Hinweis:** Jonas repräsentiert die Systemadministrations-Rolle. Während Selin, Deniz, Heike und Amira facility-gebunden arbeiten, wirkt Jonas oberhalb der Einrichtungsgrenze. Auch in einer Single-Tenant-Installation existiert mindestens ein `super_admin` — er legt die erste Einrichtung und den ersten `facility_admin` an. Die Erstinstallation läuft nicht über Seed-Daten, sondern über den interaktiven Befehl `manage.py create_super_admin`.

### Typische Workflows

#### Kontakt dokumentieren (30 Sekunden)

Selin sitzt am PC im Büro. Eine Besucherin kommt herein, nimmt einen Kaffee und setzt sich in den Aufenthaltsraum.

1. Selin öffnet die Startseite. Sie sieht unter anderem die Vorschau der jüngsten Einträge und die Schnellaktionen.
2. Sie öffnet „Neu erstellen“ → „Kontakt dokumentieren“.
3. Sie sucht im Personenfeld das vorhandene Pseudonym „Maus“ und wählt den Treffer.
4. Sie wählt den Dokumentationstyp „Kontakt“ — der Standardkatalog bietet unter anderem „Dauer“ (Zahl in Minuten) und „Leistungen“ (Mehrfachauswahl, etwa Essen, Kleidung, Duschen oder Beratung).
5. Sie trägt beispielsweise 10 Minuten ein, wählt „Essen“ und klickt „Speichern“.
6. Der Eintrag erscheint im Zeitstrom.

Für einen anonymen Kontakt bleibt die Personenzuordnung leer; die Dokumentation wird als anonymes Ereignis gespeichert.

#### Informationen an das Team weitergeben

Selin möchte ihrer Kollegin im nächsten Dienst etwas mitteilen. Sie erstellt eine Arbeitsinfo:

- Typ: Hinweis
- Priorität: Wichtig
- Text: „Herr S. war heute sehr aufgelöst. Bitte ansprechen, ob er morgen zum Termin beim Sozialamt geht."
- Verknüpft mit: „Herr S." (Pseudonym)
- Status: Offen

Die Kollegin sieht den Hinweis beim nächsten Login in ihrer Inbox — zusammen mit aktiven Hausverboten und allen weiteren offenen Hinweisen und Aufgaben. Ob zwischen „Schichten", Diensten oder Arbeitstagen: Das System zeigt immer alle offenen Punkte.

#### Arbeitsinfo hinterlegen

Heike hat in der Teamsitzung besprochen: „Bitte bei Frau M. nachhaken, ob der Termin stattgefunden hat." Sie erstellt eine Arbeitsinfo:

- Typ: Aufgabe
- Verknüpft mit: „Frau M." (Pseudonym)
- Text: „Nachhaken: Termin Sozialamt am 12.03. — hat er stattgefunden?"
- Status: Offen

Selin sieht die Aufgabe in ihrer Inbox, wenn Frau M. kommt. Nach dem Gespräch markiert sie die Aufgabe als „Erledigt" und ergänzt: „Termin hat stattgefunden. Frau M. hat Bescheid bekommen."

#### Person in der Chronik suchen

Selin möchte nachschauen, wann „Maus" zuletzt da war und was dokumentiert wurde. Sie gibt das Pseudonym in die Suche ein. Die Chronik zeigt:

- 14.03.2026: Kontakt (Aufenthalt, Verpflegung, Spritzentausch)
- 12.03.2026: Kontakt (Aufenthalt, Krisengespräch — 45 Min.)
- 08.03.2026: Kontakt (Aufenthalt)
- ...

Ein Klick auf einen Eintrag zeigt die Details. Felder mit höherer Sensitivität (z. B. Gesprächsinhalte) sieht nur, wessen Rolle diese Stufe abdeckt; ob ein Feld verschlüsselt gespeichert wird, ist davon unabhängig.

#### Monatsstatistik für den Fördermittelgeber

Heike öffnet den Statistikbereich und wählt den Zeitraum „Januar–Juni 2026". Das System zeigt:

- Gesamtkontakte: 2.847 (davon 1.203 anonym, 1.412 identifiziert, 232 qualifiziert)
- Nach Leistungsart: Aufenthalt (2.341), Verpflegung (1.998), Spritzentausch (876), Krisengespräch (134), Begleitung (67), Vermittlung (43)
- Nach Alterscluster: U18 (28), 18–26 (412), 27+ (2.175), unbekannt (232)

Ein Klick auf „PDF-Export" erzeugt einen anonymisierten, aggregierten Bericht — als anpassbare Vorlage (Beispiel-Sachbericht) für die Weitergabe an externe Stellen wie Fördermittelgeber oder Behörden. Die Vorlage ist ein anpassbares Beispiel, kein verbindlicher oder aktueller Behördennachweis.

### Einstiegshürde: Erlernbar in 2–3 Stunden

Das Versprechen „Erlernbar in 2–3 Stunden" ist bewusst ambitioniert. Es bezieht sich auf die Grundfunktionen: Kontakt dokumentieren, offene Hinweise und Aufgaben lesen, Person suchen. Erweiterte Funktionen wie Statistik-Export, Typ-Konfiguration und Benutzerverwaltung richten sich an die Einrichtungsleitung und die Anwendungsbetreuung (`facility_admin`) und erfordern zusätzliche Einarbeitung.

Die Einstiegshürde wird niedrig gehalten durch:

- **Startseite nach Rolle** — Fachkräfte und Assistenz sehen unter anderem Schnellaktionen, eine Feed-Vorschau, offene Aufgaben und die Übergabe. Die Leitung öffnet ihre Arbeitszentrale mit Einstiegen zu Löschanträgen, Löschvorschlägen und Statistik. Mitarbeitende können die Bausteine für ihr Konto und ihre Einrichtung anpassen.
- **Ein-Formular-Erfassung** — der häufigste Vorgang (Kontakt dokumentieren) braucht maximal drei Klicks und zwei Eingabefelder.
- **Kontexthilfe** — an ausgewählten Stellen (Kontaktstufe, Feldbedingungen, 4-Augen-Löschung, Löschfristen und Offline-Modus) mit Erläuterung und gegebenenfalls Link zur In-App-Hilfe; die Hilfe-Übersicht verlinkt das Benutzerhandbuch.
- **Domänenbibliothek** — vorkonfigurierte Dokumentationstypen für typische Einrichtungstypen. Keine leere Datenbank, sondern ein sinnvoller Startzustand.

---

## 6. Fachliche Kernkonzepte

### Ereigniszentrierte Dokumentation

Alles in Anlaufstelle ist ein Ereignis in einer Chronik. Ein Kurzbesuch, ein Krisengespräch, ein Spritzentausch, eine Begleitung zum Sozialamt — jedes dieser Vorkommnisse wird als zeitgestempeltes Ereignis festgehalten, zugeordnet zu einer Person (oder anonym) und einem Dokumentationstyp.

Es gibt kein Formulararchiv, das man durchblättert. Die Dokumentation ist ein Zeitstrom: Was ist wann passiert? Die Zeitstrom-Seite zeigt die Ereignisse des gewählten Tages und bei Bedarf einer Schicht. Die Personenansicht zeigt die Chronik einer Person. Die Statistik aggregiert über Ereignisse. Alles bezieht sich auf denselben Grundbaustein: das Ereignis.

Jedes Ereignis gehört zu einem Dokumentationstyp, der festlegt, welche Felder es hat, welche Sensitivitätsstufe gilt und wie lange es aufbewahrt wird. Die Dokumentationstypen sind konfigurierbar — eine Einrichtung kann eigene Typen definieren, ohne den Code zu ändern.

### Benannte Zeitfilter

Einrichtungen arbeiten in unterschiedlichen Zeitstrukturen. Ein Nachtcafé hat einen Nachtdienst von 21:30 bis 09:00. Ein Tagesaufenthalt hat einen Vormittags- und einen Nachmittagsdienst. Ein Streetwork-Team hat flexible Einsatzzeiten ohne feste Zeitfenster.

Anlaufstelle bildet diese Vielfalt durch benannte Zeitfilter ab. Ein Zeitfilter ist ein gespeicherter Zeitraum mit einem Label — nicht mehr und nicht weniger:

| Filtername | Startzeit | Endzeit |
|---|---|---|
| Nachtdienst | 21:30 | 09:00 |
| Frühdienst | 08:00 | 14:00 |
| Nachmittag | 13:00 | 17:00 |

Zeitfilter sind optional. Eine Einrichtung kann beliebig viele definieren oder gar keine — dann zeigt der Zeitstrom den gewählten Tag ohne Schichtfilter. Zeitfilter werden in Zeitstrom, Übergabe, Strichliste und unter „Tag und Schicht“ auf der Startseite sowie in der Ereignis- und der Aktivitätenliste verwendet, nicht in der Statistik. Sie ändern keine Ereigniszeitpunkte. Schichtnotizen referenzieren ihren Zeitfilter mit Löschschutz (`PROTECT`); die bei der Anlage gespeicherten Schicht- und Bearbeitungsgrenzen bleiben bei späteren Filteränderungen unverändert.

### Kontaktstufen und Pseudonymisierung

Anlaufstelle unterscheidet personenlose Ereignisse und zwei Kontaktstufen für Personen:

**Personenloser Kontakt.** Es gibt keinen zugeordneten Personendatensatz und kein Pseudonym. Das Ereignis steht ohne Personenbezug im Datenmodell (ein Kontakt, eine Leistung, ein Alterscluster). Sein Inhalt ist damit nicht automatisch anonym: Je nach Dokumentationstyp enthält ein solches Ereignis Freitext, Ortsangaben oder Anhänge — etwa die personenlose Vorfallserfassung des Awareness-Pakets —, über die eine Person erkennbar sein kann. Ob personenbezogene Daten verarbeitet werden, hängt deshalb auch vom Inhalt ab.

**Nur Pseudonym (`identified`).** Die Person hat ein Pseudonym — vergeben vom Team, festgehalten im System. Unter diesem Pseudonym werden Kontakte dokumentiert. Es gibt eine Chronik, eine Kontakthistorie, zugeordnete Leistungen. Vorgesehen ist, dass die Zuordnung Pseudonym → reale Person im Wissen der Mitarbeitenden bleibt; es gibt kein Pflichtfeld für Klarnamen. Technisch verhindert die Software Klarnamen nicht: Pseudonym, Notizen, Freitextfelder und Anhänge enthalten, was das Team einträgt.

**Mit Zusatzangaben (`qualified`).** Zusätzlich zum Pseudonym werden persönliche Angaben in dynamischen Feldern dokumentiert. Ihre Verschlüsselung und rollenabhängige Sichtbarkeit sind getrennte Regeln.

Bearbeiten und Hochstufen sind ab Fachkraft möglich; das System protokolliert den Stufenwechsel. Ohne vorhandene Ereignisse dürfen Leitung und Anwendungsbetreuung direkt von „Mit Zusatzangaben“ auf „Nur Pseudonym“ herabstufen. Bei vorhandenen Ereignissen ist die direkte Herabstufung gesperrt: Leitung oder Anwendungsbetreuung stellen einen Herabstufungsantrag. Die Freigabe erfordert eine andere aktive Person derselben Einrichtung mit dem Recht „Löschbestätigung“; dies kann auch Assistenz oder Fachkraft sein. Die Kontaktstufe bestimmt zulässige Dokumentationstypen, Löschverfahren, Protokollierung beim Öffnen der Person und Aufbewahrungsfristen. Assistenz kann Personendetails beider Stufen öffnen. Zusatzfelder sind sichtbar, soweit die höhere Sensibilität aus Dokumentationstyp und Feld für die Rolle erlaubt ist: Assistenz sieht „Normal“, Fachkraft bis „Erhöht“, Leitung und Anwendungsbetreuung alle Stufen. Das mitgelieferte Standardfeld für Personennotizen ist erhöht und damit ab Fachkraft sichtbar, solange diese Sensibilitätskonfiguration gilt. Verschlüsselung allein begrenzt die Sichtbarkeit nicht.

Ein Personenbezug ist keine Pflicht. Eine Einrichtung, die nur Kurzbesuche zählt, nutzt fast ausschließlich personenlose Kontakte. Ein Beratungsprojekt dokumentiert vor allem Personen mit Zusatzangaben. Anlaufstelle unterstützt das gesamte Spektrum.

### Offene Arbeitsinfos

Neben der fachlichen Dokumentation gibt es eine operative Ebene: Hinweise und Aufgaben, die nicht den Kontaktverlauf einer Person beschreiben, sondern die tägliche Arbeit steuern.

- **Hinweise:** „Für Maus liegt Post in der Schublade." — eine Information, die beim nächsten Kontakt relevant ist. Oder: „Herr S. war heute sehr aufgelöst — bitte ansprechen." — eine Information für die Kolleg:innen, die als nächstes Dienst haben. Hinweise mit hoher Priorität werden in der Inbox hervorgehoben.
- **Aufgaben:** „Nachhaken bei Frau M.: Termin Sozialamt." — eine konkrete Handlungsaufforderung mit Zuständigkeit.

Hinweise und Aufgaben funktionieren unabhängig von festen Dienstzeiten. Für die Schichtübergabe gibt es eine eigene Seite unter `/handover/` mit Kennzahlen, Krisen, Hausverboten, dringenden Aufgaben und einer verschlüsselten Schichtnotiz. Die Notiz gehört zum Schichtdatum und optional zum Zeitfilter; ohne Zeitfilter gilt der Kalendertag. Ihre eigene Frist ist in Tagen konfigurierbar (Vorgabe: 90 Tage).

Arbeitsinfos haben einen eigenen Lebenszyklus: Sie werden erstellt (offen), bearbeitet (in Arbeit), abgeschlossen (erledigt) oder verworfen. Sie können mit einer Person verknüpft sein, müssen es aber nicht. Eine eigene automatische Löschfrist für WorkItems ist nicht implementiert. Personenbezogene Inhalte werden bei der Anonymisierung der verknüpften Person redigiert.

Der entscheidende Unterschied: Dokumentation beschreibt, was war. Arbeitsinfos beschreiben, was zu tun ist. Beides ist notwendig, aber es sind verschiedene Dinge mit verschiedenen Regeln.

### Fallführung und Episoden

Nicht jeder Kontakt ist Teil eines Falles. In vielen Einrichtungen sind die meisten Kontakte einmalig oder punktuell: Ein Kurzbesuch, ein Spritzentausch, ein kurzes Gespräch. Diese Kontakte stehen für sich und brauchen keine übergeordnete Struktur.

Aber wenn die Arbeit mit einer Person zusammenhängend wird — ein Beratungsprozess beginnt, eine Krisenbegleitung erstreckt sich über Wochen, eine Vermittlung in Wohnraum zieht sich über Monate — dann entsteht ein Fall. Der Fall ist eine Klammer, die zusammengehörige Ereignisse verbindet und den Blick von der einzelnen Leistung auf den Verlauf lenkt.

Innerhalb eines Falles gibt es Episoden: abgrenzbare Phasen der Zusammenarbeit. Eine Klientel, die dreimal im Jahr eine Krisenphase durchläuft, hat drei Episoden im selben Fall. Jede Episode hat einen Anfang und ein Ende sowie typgebundene Zusatzfelder für ihre Beschreibung; Wirkungsziele und die fallführende Zuständigkeit gehören zum Fall.

Das Modul **Zeitbudget** verbindet die Planung in Stunden und Minuten
mit den dokumentierten Kontaktzeiten. Ein Kontakt kann einer Episode,
einem Wirkungsziel und dessen Meilenstein zugeordnet werden. Die
Fallakte zeigt die Summe sichtbarer Kontakte und den verbleibenden
Zeitumfang. Episoden zeigen die Summe der ihnen zugeordneten Kontakte.

Fallführung ist kein Pflichtkonzept in Anlaufstelle. Eine Einrichtung, die nur Kurzbesuche dokumentiert, braucht keine Fälle. Aber das System legt von Anfang an die technische Grundlage, damit Fälle nachträglich eröffnet und bestehende Ereignisse zugeordnet werden können.

### Wirkungsmessung

Die klassische Nachweispflicht fragt nach Aktivitäten: Wie viele Kontakte? Welche Leistungen? Welche Zielgruppen? Das beantwortet die Frage, was getan wurde — nicht, was sich dadurch verändert hat.

Anlaufstelle unterstützt Wirkungsmessung über Fälle und Wirkungsziele:

- **Ziele** definieren: „Frau M. soll eine stabile Wohnsituation erreichen."
- **Meilensteine** festhalten: „Erstgespräch Wohnhilfe stattgefunden", „Antrag gestellt", „Wohnung gefunden".
- **Outcomes** dokumentieren: Was hat sich tatsächlich verändert? Wie hat sich die Situation der Klientel entwickelt?

Ein Ziel kann ein eigenes Zeitbudget haben. Sein Ist umfasst die direkt
zugeordneten Kontakte und die Kontakte an seinen Meilensteinen. Ein
Meilenstein kann ebenfalls ein Zeitbudget erhalten. Die Fallakte weist
auf Teilbudgets hin, deren Summe das übergeordnete Budget überschreitet.

Wirkungsmessung ist kein Pflichtmodul. Sie richtet sich an Einrichtungen, die über quantitative Statistik hinausgehen wollen oder müssen — sei es aus eigenem fachlichen Anspruch, sei es weil Fördermittelgeber zunehmend wirkungsorientierte Berichte verlangen.

### Datenschutz als Grundprinzip

Datenschutz ist kein nachträgliches Feature, sondern strukturgebendes Element des Systems. Die Arbeitsrealität niedrigschwelliger Einrichtungen macht dies zwingend: Die Klientel ist hochvulnerabel — drogengebrauchende Menschen, wohnungslose Frauen, Minderjährige in Krisensituationen. Ein Datenleck ist hier nicht nur ein Compliance-Problem, sondern eine existenzielle Gefährdung für reale Menschen.

**Rechtsgrundlage:** Anlaufstelle verarbeitet Sozialdaten im Sinne von § 67 SGB X. Es gelten die DSGVO (insbesondere Art. 9 für besondere Kategorien wie Gesundheitsdaten), die Sozialdatenschutzbestimmungen des SGB X (§§ 67–85a), die Bestimmungen des SGB VIII (§§ 61–65 bei Jugendhilfe) und die Schweigepflicht nach § 203 StGB.

**Umsetzung im System:**

- **Pseudonymisierung by Design.** Kein Klarname-Feld im System. Das Pseudonym ist der primäre Identifikator.
- **Sensitivität und Rolle als Zugriffssteuerung.** Wer welche Daten sehen darf, hängt von der Sensitivität ab — der höheren Stufe aus Dokumentationstyp und Feld — und von der Rolle: Assistenz sieht „Normal", Fachkraft bis „Erhöht", Leitung und Anwendungsbetreuung alle Stufen. Die Kontaktstufe der Person wirkt auf zulässige Dokumentationstypen, Vier-Augen-Löschung, Protokollierung und Fristen, nicht auf die Sichtbarkeit.
- **Audit-Trail.** Jede Änderung an Person, Fall, Ereignis und Aufgabe wird protokolliert — wer hat wann was geändert oder gelöscht; dazu gehören auch das Bearbeiten von Episoden und Wirkungszielen, das Zuordnen eines Ereignisses zu einem Fall sowie Upload und Löschung von Anhängen (Anlegen und Abschließen der Unterobjekte weiterhin nicht). Von Lesezugriffen protokolliert sind das Öffnen der Detailseite oder der Personenseite unter Betroffenenrechte einer Person der Stufe „Mit Zusatzangaben" (`VIEW_QUALIFIED`, einmal je Seitenaufruf), Auskunft und Export, Datei-Downloads, die Offline-Mitnahme und einrichtungsübergreifende Lesezugriffe der Systemadministration im Umfang von § 9 „Role — Die Rolle“; Personenliste, Bearbeiten-Formular, Freitext-Prüfliste, Ereignis, Fall und Suchtreffer erzeugen keinen `VIEW_QUALIFIED`-Eintrag; weitere gewöhnliche Listen-, Detail- und Suchaufrufe erzeugen bewusst keinen Eintrag ([ADR-043](adr/043-suchraum-volltextsuche.md)).
- **Löschfristen.** Die konfigurierbaren Vorgabewerte betragen 90 Tage für anonyme Ereignisse, 365 Tage für „Nur Pseudonym“ und 3650 Tage für „Mit Zusatzangaben“. Für ereignislose Personen „Nur Pseudonym“ ohne offene Fälle zählt die jüngste Personen-, Fallaktivitäts-, Aufgaben- oder Anhangsänderung; „Mit Zusatzangaben“ ohne Ereignis ist vom automatischen Anonymisierungszweig ausgenommen, da ein Personen-Vorschlagsweg fehlt. Für die ersten beiden Ereignisstufen zählt `occurred_at`; bei „Mit Zusatzangaben“ zählt ohne Fall ebenfalls das Ereignisdatum, bei geschlossenem Fall `closed_at`, bei offenem Fall die letzte fachliche Fallaktivität (ersatzweise die Fallanlage; auch bei fehlendem Abschlusszeitpunkt). Der tägliche Lauf löscht anonyme und „Nur Pseudonym“-Ereignisse automatisch; für „Mit Zusatzangaben“ erzeugt er Löschvorschläge. Die manuelle Freigabe erfordert zwei verschiedene aktive Personen der eigenen Einrichtung, jeweils mit Rolle Leitung oder Anwendungsbetreuung und dem Recht „Löschbestätigung“; die vorschlagende Person darf nicht freigeben. Nach der ersten Freigabe bleibt der Vorschlag ausstehend („1 von 2 Freigaben“), erst die zweite andere Person gibt endgültig frei; mit nur einem berechtigten Konto wird nicht manuell freigegeben. Zurückstellen, Ablehnung und Legal Hold auch aus den Akten verwerfen die erste Freigabe mit Audit; erst ein nachfolgender Lauf löscht. Zurückstellen schützt bis zur Wiedervorlage, Ablehnen verhindert die Löschung über diesen Vorschlag; ein neuer Vorschlag ist frühestens nach der konfigurierten Sperrfrist möglich (Vorgabe 365 Tage). Ausnahme: Auto-Freigabe nach mehrfacher Zurückstellung ist ausdrücklich zuschaltbar und standardmäßig aus; sie setzt die maximale Zurückstellungszahl und den Ablauf der Wiedervorlage voraus. Die Compliance-Karte „Genehmiger für den Aufbewahrungslauf“ prüft Rolle und Anzahl (0 kritisch, 1 Warnung, mindestens 2 ok); „Genehmiger für Löschanträge“ bleibt unverändert. Auch die Herabstufung von „Mit Zusatzangaben“ auf „Nur Pseudonym“ bei vorhandenen Ereignissen erfordert einen Antrag und die Freigabe einer anderen Person mit „Löschbestätigung“. Aktive Legal Holds auf Ereignis, Person oder Fall schützen betroffene Daten; ein Art.-18-Sperrvermerk schützt die Ereignisse der Person, ihre Anonymisierung und die Historien-Redaktion. Leitung und Anwendungsbetreuung setzen und lösen Holds in den drei Akten mit Grund und optionalem Ablaufdatum, unabhängig von Vorschlägen; die Systemadministration kann sie unter `/system/legal-holds/` aufheben. Beide Wege hinterlassen eine Audit-Spur. Bei tatsächlicher Ereignislöschung werden Inhalte und Anhänge entfernt; die Zählwerte gehen bei automatischer wie manueller Löschung in derselben Transaktion in das Monatsaggregat über. Die Strichlisten-Rücknahme korrigiert dagegen eine Fehlzählung und geht nicht in den Übertrag ein. Monatsaggregate bleiben unbefristet bestehen.
- **Verschlüsselung.** Besonders sensible Felder (Gesundheitsdaten, Beratungsinhalte) werden verschlüsselt gespeichert. Der Schlüssel liegt nicht in der Datenbank.
- **Berechtigungsmodell.** Fünf Rollen (Systemadministration, Anwendungsbetreuung, Leitung, Fachkraft, Assistenz) mit kontextabhängigen Zugriffsrechten. Nur die Systemadministration arbeitet facility-übergreifend; alle anderen Rollen bleiben strikt auf ihre Einrichtung beschränkt. Löschung qualifizierter Daten nur mit 4-Augen-Prinzip.
- **DSGVO-Konformität.** Betroffenenrechte (Auskunft, Berichtigung, Löschung, Portabilität) sind als Funktionen im System umgesetzt. DSGVO-Dokumentation (Verarbeitungsverzeichnis, Datenschutz-Folgenabschätzung, AV-Vertrag-Vorlage, TOMs) wird mitgeliefert.

---

## 7. Modulstruktur

Anlaufstelle ist in vier Ebenen gegliedert, die aufeinander aufbauen. Die Reihenfolge ist zugleich eine Priorisierung: Ohne den Kern funktioniert nichts. Die oberen Ebenen erweitern den Kern um Fähigkeiten, die schrittweise hinzukommen.

```
┌──────────────────────────────────────────────────────────┐
│                     Ecosystem                             │
│  API · Export/Import · Behördenreports · Dokumenten-      │
│  bibliotheken · optionale Module                          │
├──────────────────────────────────────────────────────────┤
│                  Case & Outcomes                          │
│  Fälle/Episoden · Zuständigkeiten · Ziele ·               │
│  Meilensteine · Wirkungsberichte                          │
├──────────────────────────────────────────────────────────┤
│                    Operations                             │
│  Hinweise · Aufgaben · Inbox ·                            │
│  Arbeitsübersicht · mobile-first Erfassung                │
├──────────────────────────────────────────────────────────┤
│                       Core                                │
│  Einrichtung · Nutzer · Rollen · Person · Ereignis ·      │
│  Dokumenttypen · Semantische Felder · Zeitfilter ·        │
│  Suche · Audit · Basisstatistik                           │
└──────────────────────────────────────────────────────────┘
```

### Core — Das Fundament

Der Kern enthält alles, was für die grundlegende Dokumentation notwendig ist:

- **Einrichtungsstruktur:** Facility als primärer Scope, Organization als übergeordnete Verwaltungsentität. Personen, Ereignisse, Dokumentationstypen und Arbeitsinfos tragen einen Facility-FK; Episoden und Wirkungsziele sind über den Fall, Meilensteine über das Ziel gescopet. Middleware setzt den aktuellen Einrichtungs-Kontext.
- **Nutzer und Rollen:** Authentifizierung, Autorisierung, Rollenzuweisung.
- **Person (Client):** Das Klientel-Register mit Pseudonym, Kontaktstufe und Alterscluster. FK auf Facility, kein direkter Organization-FK.
- **Ereignis:** Der zentrale Baustein — ein dokumentiertes Vorkommnis, zugeordnet zu einer Person und einem Dokumentationstyp. Feldwerte als JSONB.
- **Dokumentationstypen und Felder:** Das konfigurierbare Typ-Feld-System mit Semantik (Datentyp, Sensitivität, Statistik-Zuordnung). Die Löschfrist liegt am Dokumentationstyp, nicht am Feld.
- **Benannte Zeitfilter:** Konfigurierbare Arbeitszeiträume als gespeicherte Sichten.
- **Suche:** Volltextsuche über Pseudonyme und Ereignisse.
- **Audit:** Unveränderliches Protokoll ausgewählter sicherheitsrelevanter Aktionen und Änderungen; der Umfang der protokollierten Lesezugriffe ist in § 6 beschrieben.
- **Basisstatistik:** Zählung nach Kontaktstufe, Dokumentationstyp, Alterscluster, Zeitraum.

### Operations — Der Arbeitsalltag

Die operative Ebene macht Anlaufstelle von einer Dokumentationsdatenbank zu einem Arbeitswerkzeug:

- **Hinweise und Aufgaben:** Operative Informationen mit Lebenszyklus (offen, in Bearbeitung, erledigt, verworfen), verknüpfbar mit Personen. Eine zusätzliche Übergabe-Ansicht bündelt Schichtinformationen und eine verschlüsselte Schichtnotiz mit eigener Frist.
- **Inbox:** Sammlung aller offenen Hinweise und fälligen Aufgaben für die angemeldete Mitarbeitende.
- **Arbeitsübersicht:** Was steht an, was ist offen, was ist überfällig?
- **Mobile-first-Erfassung:** Schnellerfassung optimiert für Smartphone — minimale Felder, große Touch-Targets, Autocomplete.

### Case & Outcomes — Fachliche Tiefe

Die Fallebene strukturiert zusammenhängende Arbeit und ermöglicht Wirkungsmessung:

- **Fälle und Episoden:** Zusammenfassung von Ereignissen zu inhaltlichen Einheiten. Öffnen, Schließen, Zuordnen.
- **Zuständigkeiten:** Wer ist fallführend? Wer ist beteiligt?
- **Ziele und Meilensteine:** Was soll erreicht werden? Was wurde erreicht?
- **Wirkungsberichte:** Aggregierte Darstellung von Outcomes — für interne Reflexion und externe Berichterstattung.

### Ecosystem — Vernetzung und Erweiterung

Die Ökosystem-Ebene öffnet Anlaufstelle nach außen:

- **API (Zielbild):** Externe REST-Schnittstelle für programmatischen Zugriff und Trägersysteme. Die implementierten JSON-Endpunkte sind intern und sitzungsgebunden.
- **Export/Import:** CSV, PDF, JSON — für die Weiterverarbeitung in Excel, für Berichte, für Datenmigration.
- **Behördenreports:** Formatierte Berichte für Jugendämter und Fördermittelgeber, auf Knopfdruck.
- **Dokumentenbibliotheken:** Vorkonfigurierte Dokumentationstypen für verschiedene Einrichtungstypen (siehe Kapitel 11).
- **Optionale Module (Zielbild):** Mögliche Erweiterungen außerhalb des Kerns: Kalender, Wiki und Schnittstellen zu Drittsystemen.
- **KDS-Export:** Ein Export für die Deutsche Suchthilfestatistik ist nicht implementiert und nicht in der Roadmap (§ 8).

---

## 8. Aktueller Stand und Roadmap

> **Zur Begrifflichkeit „v1.0":** „v1.0" bezeichnet projektweit ausschließlich die Produktiv-/Demo-Freigabe-Marke (siehe [README](../README.md), Roadmap #1435) — der Vorbehalt „noch nicht für den Produktiveinsatz freigegeben" fällt erst mit den Kriterien aus #1428. Der bereits umgesetzte Funktionsumfang wird in diesem Dokument unabhängig davon als „aktueller Stand" bezeichnet.

### Umgesetzt (aktueller Stand)

Der aktuelle Stand von Anlaufstelle umfasst:

- Einrichtungsstruktur mit Facility-Scoping und Organisationshierarchie
- 5-stufiges Rollenmodell (Systemadministration, Anwendungsbetreuung, Leitung, Fachkraft, Assistenz)
- Pseudonymisierte Klientelverwaltung mit Kontaktstufen
- Konfigurierbare Dokumentationstypen mit JSONB-Feldsystem
- Zeitstrombasierte Dokumentation mit benannten Zeitfiltern
- Hinweise und Aufgaben (WorkItems) mit Inbox
- CSV-Import-Assistent für Personen und Ereignisse
- Volltextsuche, Statistik-Dashboard, CSV/PDF-Export
- Feldverschlüsselung (Fernet/AES) mit Key-Rotation
- Audit-Trail, Löschfristen, 4-Augen-Löschprinzip
- Interne Auskunfts-, Berichtigungs-, Lösch- und Portabilitätsfunktionen sowie Einschränkung der Verarbeitung
- PWA, Mobile-first, Docker-Deployment
- Falllogik: Fälle eröffnen/schließen, Episoden, Zuständigkeiten
- Wirkungsmessung: Ziele, Meilensteine und Outcomes pro Fall
- DSGVO-Dokumentationspaket: Verarbeitungsverzeichnis, DSFA, AV-Vertrag, TOMs, Informationspflichten, Beschäftigten-Information und Löschkonzept als Vorlagen ([`src/core/dsgvo_templates/`](../src/core/dsgvo_templates/))
- Domänen-Pakete: mitgelieferter Katalog für Beratungsstelle, Awareness, Frauenhaus und Jugendarbeit (siehe [docs/packages.md](packages.md))
- Module je Einrichtung (Personen, Fälle, Episoden, Wirkungsziele, Zeitbudget, Aufgaben, Dateien, Übergabe)
- Berichtsdarstellung je Einrichtung (Sichtbarkeit, Reihenfolge, Spalten, Tabelle oder Balkendiagramm)
- Konfigurationspakete mit Dokumentationstypen, Feldvorlagen, Zeitfenstern und Schnellvorlagen

Für den vollständigen Implementierungsstand siehe [CHANGELOG](../CHANGELOG.md).

### Roadmap

Die folgenden Themen sind Zielbilder ohne Zusage und ohne Termin, keine implementierten Funktionen. Klientel-Self-Service (einschließlich Selbstregistrierung und eigener Portale für Auskunft, Berichtigung oder Löschung) ist verworfen, nicht geplant ([ADR-013](adr/013-dsgvo-art16-no-selfservice.md), [ADR-041](adr/041-berichtigungsworkflow-intern.md)). Betroffenenrechte werden intern durch berechtigte Mitarbeitende bearbeitet (§ 19).

| Thema | Beschreibung |
|-------|-------------|
| Externe API für Trägersysteme | Zielbild: authentifizierte Schnittstelle mit Einrichtungs-Scoping; die vorhandenen JSON-Endpunkte sind intern und sitzungsgebunden |
| Standardzeitraum je Bericht | Zielbild: Standardzeitraum ausgelieferter Berichte je Einrichtung festlegen |
| Einrichtung und erste Schritte im Browser | Zielbild: Erststart-Einrichtung, zustandsbasierte erste Schritte und fachlicher Einrichtungsassistent im Browser; Ausgestaltung vor Umsetzung im Konzept zu klären |
| Einrichtungs-Einstellungen im Konfigurationspaket | Zielbild: Paketinhalt um Einrichtungs-Einstellungen erweitern |
| Rechtstexte und E-Mail-Vorlagen in der Oberfläche pflegen | Zielbild: Impressum, Datenschutzerklärung und E-Mail-Vorlagen durch die Systemadministration in der Oberfläche pflegen |

---

# Teil II: Architektur & Domäne

---

## 9. Domänenmodell

Das Domänenmodell beschreibt die zentralen Entitäten, ihre Beziehungen und die Scope-Regeln, die bestimmen, wer welche Daten sehen und bearbeiten darf. Es ist konzeptionell gehalten — es beschreibt Verantwortlichkeiten und Zusammenhänge, keine Datenbankschemas.

### Organisationshierarchie

Eine Installation unterstützt mehrere Einrichtungen. Die Hierarchie lautet **Organization → Facility**; eine zusätzliche Ebene „Unit“ ist nicht implementiert. Jede Einrichtung hat eigene Mitarbeitende, Personen, Dokumentationstypen und Zeitfilter. Weitere Einrichtungen lassen sich über den Django-Admin oder `setup_facility` anlegen.

Der Organisationsname steht in der Navigation. Die Systemadministration sieht Organisation und Einrichtungen unter `/system/organization/`; Mitarbeitende arbeiten innerhalb ihrer zugeordneten Einrichtung.

### Kernentitäten

#### Organization — Der Träger (Hintergrund-Entität)

Die Organisation repräsentiert den Träger einer oder mehrerer Einrichtungen. Das Modell speichert neben der ID den Namen und das Anlagedatum; ein Logo oder gesondertes Träger-Branding in Berichten ist nicht implementiert. Der Name ist in der Navigation und der Systemübersicht sichtbar.

#### Facility — Die Einrichtung

Eine Einrichtung ist ein konkreter Standort: das Kontaktcafé in der Musterstraße, die Notschlafstelle am Bahnhof, das Streetwork-Büro. Jede Einrichtung hat eigene Dokumentationstypen, eigene benannte Zeitfilter und eigene Klientel. Die Einrichtung ist die primäre Scope-Grenze für Mitarbeitende — wer einer Einrichtung zugeordnet ist, sieht deren Daten.

#### User — Die Mitarbeitende

Ein User ist eine Person, die mit dem System arbeitet. User haben eine Identität (Benutzername, Anzeigename), Zugangsdaten und eine Rollenzuweisung in der Einrichtung.

#### Role — Die Rolle

> **Zielgruppe dieses Abschnitts:** das **fachlich-konzeptionelle** Warum des Rollenmodells (Zweckbindung, Trennung System/Anwendung). Praxisnahe „Was darf wer?"-Tabellen stehen im [User-Guide § 9](user-guide.md#9-rollen-und-berechtigungen), die technische Umsetzung (DB-Werte, Properties, RLS-Scoping) in der [FAQ § C](faq.md#die-fünf-rollen), die Bootstrap-/Verwaltungssicht im [Admin-Guide § 2.4](admin-guide.md#rollenbeschreibung).

Rollen definieren, welche Aktionen ein User ausführen darf. Anlaufstelle kennt fünf Rollen — vier davon sind strikt facility-gebunden, die fünfte (Systemadministration) wirkt facility-übergreifend:

- **Super-Admin (`super_admin`, „Systemadministration"):** Facility-übergreifend. Hostet und betreibt die Installation. Sieht den `/system/`-Bereich (alle Einrichtungen, Bootstrap-Tools, Pre-Auth-AuditLogs ohne Facility-Bezug) und liest über die Verwaltungsoberfläche (`/admin-mgmt/`, nur mit Sudo) Personen, Fälle, Ereignisse, Aufgaben und Anhänge aller Einrichtungen; die Datenbank-Policies (RLS) lassen diese Sitzungen über `app.is_super_admin` einrichtungsübergreifend zu. Der Bootstrap-Befehl `manage.py create_super_admin` legt das erste Systemkonto ohne Einrichtung an. SYSTEM_VIEW protokolliert die Aufrufe im Systembereich und die Listen- und Detailansichten für alle registrierten Verwaltungsmodelle einschließlich Löschanträgen, Benutzern, Einstellungen, Audit-Log, Snapshots, Vorlagen, Organisation und Einrichtung; schlägt die Protokollierung fehl, wird die Ausgabe mit HTTP 403 gesperrt. Ereignisse und Ereignis-Historie zeigen im Admin nur Metadaten, keine Feldinhalte. Das System-UI zeigt einen permanenten Banner über die facility-übergreifende Sicht.
- **Facility-Admin (`facility_admin`, „Anwendungsbetreuung"):** Pro Einrichtung. Volle administrative Kontrolle über genau eine Facility — Benutzerverwaltung in der Einrichtung, Typ- und Feld-Konfiguration einschließlich Sensitivitätsstufen, Audit-Log und DSGVO-Paket der eigenen Einrichtung. Kann **nicht** in andere Einrichtungen schauen, kein Bootstrap-Recht.
- **Lead (`lead`, „Leitung"):** Fachliche Leitung — alles, was Fachkräfte können, plus Pseudonym-Verwaltung, Kontaktstufen-Änderung, Statistiken, Export, Genehmigung von Löschanträgen. Facility-gebunden.
- **Staff (`staff`, „Fachkraft"):** Kontakterfassung, Hinweise und Aufgaben, Suche. Sieht Einträge und Felder bis zur Sensitivität „Erhöht", Inhalte der Stufe „Hoch" nicht; darf jedes für sie sichtbare Ereignis bearbeiten, löschen nur eigene. Facility-gebunden.
- **Assistant (`assistant`, „Assistenz"):** Wie Staff, aber nur Sensitivität „Normal" — unabhängig von der Kontaktstufe, also auch bei Personen der Stufe „Mit Zusatzangaben" —, keine Bearbeitung fremder Einträge und kein Löschen von Ereignissen. Facility-gebunden.

> **Trennung Systemadministration ↔ Anwendungsbetreuung:** Die Systemadministration kümmert sich um Hosting, Updates und Bootstrap; die Anwendungsbetreuung kümmert sich um Konfiguration und Nutzerverwaltung **innerhalb** einer Einrichtung. Diese Trennung stützt das DSGVO-Zweckbindungsprinzip organisatorisch. SYSTEM_VIEW protokolliert die Aufrufe im Systembereich und die Listen- und Detailansichten für alle registrierten Verwaltungsmodelle einschließlich Löschanträgen, Benutzern, Einstellungen, Audit-Log, Snapshots, Vorlagen, Organisation und Einrichtung; schlägt die Protokollierung fehl, wird die Ausgabe mit HTTP 403 gesperrt. Ereignisse und Ereignis-Historie zeigen im Admin nur Metadaten, keine Feldinhalte.

#### Client — Die Person / Klientel

Der Client repräsentiert eine Person im System. Der primäre Identifikator ist das Pseudonym — ein vom Team vergebener Name. Der Client hat eine der beiden Kontaktstufen „Nur Pseudonym“ (`identified`) oder „Mit Zusatzangaben“ (`qualified`). Personenlose Ereignisse haben keinen Client.

Ein Client gehört zu genau einer Facility; dort wird dokumentiert und dort gelten die Scope-Regeln. Das Modell hat keinen direkten Fremdschlüssel auf Organization. Die gemeinsame Organisation erzeugt keine einrichtungsübergreifende Personenakte.

Anonyme Kontakte haben keinen Client-Eintrag — sie werden als Ereignisse ohne Personenbezug gezählt. Ein Client entsteht erst, wenn eine Person identifiziert wird und ein Pseudonym erhält.

#### Event — Das Ereignis

Das Ereignis ist der zentrale Baustein der Dokumentation. Es ist ein zeitgestempelter Eintrag, der etwas festhält: einen Kontakt, ein Gespräch, eine Leistung, einen Vorfall. Jedes Ereignis gehört zu einem Dokumentationstyp und optional zu einer Person.

Die Daten eines Ereignisses sind strukturiert nach den Feldern seines Dokumentationstyps. Ein Ereignis vom Typ „Kontakt" hat andere Felder als eines vom Typ „Krisengespräch". Die Feldwerte werden zusammen mit dem Ereignis gespeichert.

#### Kontakte-Liste — Ereignisse über mehrere Tage

Die Arbeitsliste `/events/` ergänzt den Tages-Zeitstrom um kombinierbare Filter für Zeitraum, Dokumentationstyp, Person, Erfassungsperson, eigene Erfassungen, Schicht und Anonymität; Fallfilter und Fallanzeige sind erst ab Fachkraft verfügbar. Ab Assistenz gelten Einrichtungsscope und Sensibilitätsgrenze des Zeitstroms, ohne Beschränkung auf eigene Erfassungen. Gelöschte Kontakte und Kontakte im Papierkorb sind ausgeschlossen. Die Liste zeigt Vorschauangaben und lässt sich zeilenweise für rollenberechtigte Feldwerte aufklappen, neueste Ereignisse zuerst, mit Seitenaufteilung und mobilen Karten. Filter sind über die Adresse teilbar und bleiben über Zurück/Vorwärts erhalten.

Der Eintrag **Ereignisse** steht im Arbeitsbereich der Seitenleiste und mobil im Mehr-Menü. Nur die Listenroute aktiviert ihn; Ereignis-Unterseiten bleiben dem Zeitstrom zugeordnet. Die Kontaktzahl in der Kennzahlenzeile des Zeitstroms öffnet die Liste ohne Strichlisten-Einträge und übernimmt Tag, Dokumentationstyp und Schicht.

Freitext bleibt auf Pseudonym und `Event.search_text` begrenzt: nur unverschlüsselte Felder mit wirksamer Sensibilität Normal, keine Suche in Falltiteln oder Dateiinhalten, keine Autocomplete-Suche. Die Suchbegriffsabfrage schließt Kontakte von Personen im Papierkorb aus. Kontakt-Feldfilter allein erzeugen keinen Zugriffs-Audit; gewählte dynamische Personen-/Fallspalten haben einen eigenen Ausgabe-Audit. Die Liste bietet keinen Export, aber die berechtigten Sammelaktionen nach [Handbuch](user-guide.md#mehrere-einträge-bearbeiten). Grundlage: [ADR-043](adr/043-suchraum-volltextsuche.md) und [ADR-016](adr/016-search-postgres-only.md), Umsetzung #2521. Bedienung und Rollenmatrix: [User-Guide „Kontakte-Liste“](user-guide.md#kontakte-liste) und [§ 9](user-guide.md#9-rollen-und-berechtigungen).

Strukturierte Feldfilter auf `data_json` ergänzen die Freitextsuche in Kontakte-, Personen- und Fallliste: Nach Wahl eines sichtbaren aktiven Typs sind aktive, zugeordnete, unverschlüsselte Felder mit `is_filterable=True` der Arten Ja/Nein, Auswahl, Mehrfachauswahl, Zahl und Datum bis zur Rollenstufe filterbar. Felder gelten per UND, Werte innerhalb eines Felds per ODER. Anders als der Suchindex können sie damit auch erhöhte oder hohe Werte innerhalb der jeweiligen Rollenberechtigung gezielt abfragen. Eignung und Wertbedingungen werden im selben SQL-Statement geprüft; Bereiche prüfen den JSON-Werttyp vor dem Vergleich. Ungültige und unzulässige Bedingungen werden still verworfen. Die Hausverbots-Schnellfilter folgen der Bannerregel, nicht allein dem Aktiv-Feld. Kontaktfilter und Zeitstrom-Link verlangen Sicht auf alle aktiven Hausverbots-Typen; Personenfilter und Zeilenmarker zeigen bei einem aktiven Hausverbots-Typ den Sicherheitsstatus auch ohne Typ-Leserecht. Inhalt und Grund bleiben geschützt.

Personen- und Fallliste kombinieren eigene Felder mit einem optionalen Block für einen passenden Kontakt (`Exists`): Alle Kontaktbedingungen müssen denselben sichtbaren, nicht gelöschten, direkt zugeordneten Kontakt treffen. Personen-/Fall-Feldbedingungen oder ein verwendeter Kontaktblock erzeugen `LIST_FIELD_FILTER` je normalisiertem Sitzungszustand mit Liste, Typ, Feldern und Trefferzahl, ohne Werte oder Datensatz-IDs; reine Typwahl, Seitenwechsel und Wiederholungen nicht. Kontakt-Feldfilter allein erzeugen diesen Audit nicht. Parameter: `doc_type`, `f.<slug>`, für Zahlen `.min`/`.max`, für Datum `.from`/`.to`, leer `-`; beim Kontaktblock `e.doc_type`, `e.f.<slug>` und optional `e.date_from`/`e.date_to`. Bedingungen werden nicht automatisch im Browser gespeichert. Entscheidung und Grenzen: [ADR-052](adr/052-strukturierte-feldfilter.md).

Persönliche Filter speichern verschlüsselte Namen und vollständig neu zu validierende Definitionen je Konto, Einrichtung und Liste; ohne Freitext-`q`, automatische Anwendung oder Browser-/Offline-Speicherung. Persönliche Spalten speichern getrennt davon Quellen, stabile Feld-/optionale Typkennungen und Reihenfolge. Erlaubt sind eigene Angaben und feste direkte Personen-/Fallbezüge, keine Kontakt→Fall→Person-Rekonstruktion; aktuelle Leserechte und `show_in_read_views` gelten bei jeder Ausgabe. Tatsächlich ausgegebene dynamische Personen-/Fallwerte erzeugen einmal je Ausgabe `LIST_COLUMN_READ` mit Quellen, Spaltenkennungen und Anzahl, ohne Werte oder Personen-/Fallkennungen. Anzeige, Suchindex und Filterbarkeit sind unabhängige Feldschalter; die gepflegten Suchindizes aller drei Entitäten aktivieren keine neue Suchabfrage. Die Suchprotokollierung aus #2865 bleibt offen.

#### DocumentType — Der Dokumentationstyp

Ein Dokumentationstyp definiert eine Kategorie von Ereignissen: „Kontakt", „Krisengespräch", „Spritzentausch", „Begleitung". Jeder Typ hat einen Namen, eine Beschreibung, eine optionale Mindestkontaktstufe (ab welcher Stufe dieser Typ zugeordnet werden kann), eine Aufbewahrungsfrist und eine Sensitivitätsstufe.

Dokumentationstypen sind konfigurierbar. Eine Einrichtung kann eigene Typen definieren und bestehende Typen deaktivieren. Anlaufstelle liefert vorkonfigurierte Typen als Domänenbibliothek mit (siehe Kapitel 11).

#### FieldTemplate — Die Feldvorlage

Ein FieldTemplate definiert ein Feld innerhalb eines Dokumentationstyps: Name, Datentyp (Text, Zahl, Datum, Auswahl, Mehrfachauswahl, Boolean, ...), ob es ein Pflichtfeld ist, welche Optionen zur Auswahl stehen, ob es verschlüsselt gespeichert wird (`is_encrypted`), welche Sichtbarkeitsstufe es hat (`sensitivity`), welchen Berichtsschlüssel es trägt (`report_key`).

FieldTemplates sind die Bausteine des semantischen Feldsystems. Sie tragen Bedeutung: Das System weiß, dass das Feld „Dauer" ein Zahlenfeld mit dem Berichtsschlüssel `dauer_minuten` ist und als nicht-sensibel eingestuft gilt — der Bericht liest es deshalb, auch wenn die Einrichtung es „Gesprächsdauer" nennt.

#### DocumentTypeField — Die Zuordnung

DocumentTypeField verbindet FieldTemplates mit DocumentTypes und legt die Reihenfolge fest, in der Felder im Formular erscheinen. Es ermöglicht, dasselbe FieldTemplate in verschiedenen Dokumentationstypen wiederzuverwenden.

#### TimeFilter — Der benannte Zeitfilter

Ein TimeFilter ist ein gespeicherter Arbeitszeitraum mit einem Label. Er gehört zu einer Einrichtung und wird für Zeitstrom, Übergabe und Strichliste verwendet, nicht für die Statistik. Ereignisse referenzieren ihn nicht; Schichtnotizen dagegen haben einen optionalen, löschgeschützten Fremdschlüssel auf den Zeitfilter.

#### WorkItem — Die Arbeitsinfo

Ein WorkItem ist ein operativer Eintrag: ein Hinweis oder eine Aufgabe. WorkItems haben einen eigenen Lebenszyklus (offen → in Arbeit → erledigt → verworfen), eine optionale Priorität, können mit einer Person verknüpft sein und gehören nicht zur fachlichen Dokumentation, sondern zur operativen Steuerung.

#### Case — Der Fall

Ein Fall ist eine Klammer um zusammenhängende Arbeit mit einer Person. Er hat einen Anfang und (optional) ein Ende, eine zuständige Person und einen Status.

Ein geschlossener Fall ist schreibgeschützt, auch ohne Aufbewahrungssperre: Falldaten, Zuständigkeit, Wirkungsziele, Meilensteine, Episoden, Zeitbudget und Kontaktzuordnungen ändern sich erst nach dem Wiedereröffnen durch Leitung oder Anwendungsbetreuung. Löschen, Legal Hold und Aufbewahrungsfristen gelten weiter; die Kontakte selbst bleiben bearbeitbar, weil sie die Person dokumentieren ([ADR-056](adr/056-schreibschutz-von-akten.md)).

#### Episode — Die Episode

Eine Episode ist eine Phase innerhalb eines Falls. Sie bildet einen abgrenzbaren Abschnitt der Zusammenarbeit ab — z.B. eine Krisenphase, einen Vermittlungsprozess, eine stationäre Aufnahme.

#### OutcomeGoal — Das Wirkungsziel

Ein OutcomeGoal definiert, was durch die Arbeit erreicht werden soll: „Stabile Wohnsituation", „Substitutionsplatz", „Anbindung an Schuldnerberatung".

#### Milestone — Der Meilenstein

Ein Milestone ist ein konkreter Schritt auf dem Weg zum Wirkungsziel: „Erstgespräch Wohnhilfe stattgefunden", „Antrag gestellt", „Wohnung gefunden".

#### AuditLog — Das Auditprotokoll

Das AuditLog protokolliert alle sicherheitsrelevanten Aktionen: das Öffnen der Detailseite oder der Personenseite unter Betroffenenrechte einer Person mit Zusatzangaben (`VIEW_QUALIFIED`, einmal je Seitenaufruf), Änderungen, Löschungen, Login-Versuche, Export-Aktionen sowie strukturierte Personen-/Fallfilter (`LIST_FIELD_FILTER`, je normalisiertem Filterzustand mit Feldern und Trefferzahl, ohne Werte oder Datensatz-IDs) und die Ausgabe dynamischer Personen-/Fallspalten (`LIST_COLUMN_READ`, je Ausgabe, ohne Werte oder Personen-/Fallkennungen). Es ist unveränderlich (Append-Only) und getrennt von der fachlichen Dokumentation. Bei Ereignis-Bearbeitungen bestehen bewusst zwei Spuren mit verschiedenen Zwecken: `EventHistory` hält die Vorher-/Nachher-Stände für die Änderungshistorie am Ereignis, während `AuditLog.EVENT_UPDATE` einrichtungsweit nur Dokumentationstyp und geänderte Feldbezeichner nachweisbar macht — keine Feldwerte.

### Beziehungsdiagramm

```mermaid
erDiagram
    Organization ||--o{ Facility : "betreibt"
    Facility ||--o{ TimeFilter : "hat"
    Facility ||--o{ DocumentType : "konfiguriert"
    Facility ||--o{ Client : "betreut"

    User }o--|| Facility : "gehört zu"
    User }o--|| Role : "hat Rolle"

    Client ||--o{ Event : "hat Chronik"
    Client ||--o{ WorkItem : "verknüpft mit"
    Client ||--o{ Case : "hat"

    Event }o--|| DocumentType : "vom Typ"
    Event }o--o| User : "erstellt von"
    Event }o--|| Facility : "gehört zu"

    DocumentType ||--o{ DocumentTypeField : "hat Felder"
    DocumentTypeField }o--|| FieldTemplate : "nutzt"

    Case ||--o{ Episode : "enthält"
    Case ||--o{ Event : "umfasst"
    Episode ||--o{ Event : "enthält"

    Case ||--o{ OutcomeGoal : "verfolgt"
    OutcomeGoal ||--o{ Milestone : "hat"

    WorkItem }o--o| User : "erstellt von"
    WorkItem }o--o| User : "zugewiesen an"

    User ||--o{ AuditLog : "erzeugt"
```

### Scope-Regeln

Scope-Regeln bestimmen, welche Daten für wen sichtbar sind:

**Einrichtungsebene:** Eine Installation kann mehrere Einrichtungen tragen. Mitarbeitende arbeiten im Kontext ihrer zugeordneten Einrichtung. Direkt gescopte Modelle tragen einen Facility-FK; Episoden, Wirkungsziele und Meilensteine erhalten den Scope über ihre Beziehungen zum Fall beziehungsweise Ziel.

**Organisationsebene:** Die Organisation speichert Trägername und Anlagedatum und verbindet die Einrichtungen. Logo und gesondertes Träger-Branding in Berichten sind ein Zielbild, kein implementierter Funktionsumfang. Es gibt **keinen** Org-Admin und **keine** Cross-Facility-Sichtbarkeit über die Organisation — die einzige facility-übergreifende Rolle ist die Systemadministration (`super_admin`), und auch sie arbeitet nicht im normalen Fach-UI, sondern liest über den `/system/`-Bereich und die Verwaltungsoberfläche (`/admin-mgmt/`); protokolliert (`SYSTEM_VIEW`) wird das im Umfang, den die Rollenbeschreibung unter „Role — Die Rolle“ nennt. Diese Architektur-Entscheidung ist bewusst gewählt (Variante b1: Org als Branding-Hülse) und in [ADR-018](adr/018-rollenmodell-superadmin.md) festgehalten.

**Sensitivität:** Innerhalb einer Einrichtung steuert die Sensitivität die Sichtbarkeit. Maßgeblich ist die höhere Stufe aus Dokumentationstyp und Feld (`FieldTemplate.sensitivity` kann den Typ-Level nur anheben), verglichen mit der Rolle: Assistant sieht „Normal", Staff bis „Erhöht", Lead und Facility-Admin alle Stufen. Ereignislisten (Zeitstrom, Personen- und Fallchronik) filtern nach der Sensitivität des Dokumentationstyps, die Anzeige eines Ereignisses zusätzlich feldweise.

**Kontaktstufe:** Sie wirkt nicht auf die Sichtbarkeit, sondern auf die zulässigen Dokumentationstypen (Mindeststufe eines Typs), die Vier-Augen-Löschung, das Protokoll beim Öffnen der Detailseite oder der Personenseite unter Betroffenenrechte einer Person der Stufe „Mit Zusatzangaben" (`VIEW_QUALIFIED`, einmal je Seitenaufruf) und die Aufbewahrungsfristen. Die Personen-Detailseite ist ab der Rolle Assistant erreichbar, auch bei „Mit Zusatzangaben".

**Systemadministration:** Die Zuordnung einer Einrichtung ist optional. Anmeldungen, Abmeldungen und Warnungen bei Fehlversuchen gehören in beiden Fällen ins Systemprotokoll. Die Systemadministration liest einrichtungsübergreifend über `/system/` und die Verwaltungsoberfläche (`/admin-mgmt/`). SYSTEM_VIEW protokolliert die Aufrufe im Systembereich und die Listen- und Detailansichten für alle registrierten Verwaltungsmodelle einschließlich Löschanträgen, Benutzern, Einstellungen, Audit-Log, Snapshots, Vorlagen, Organisation und Einrichtung; schlägt die Protokollierung fehl, wird die Ausgabe mit HTTP 403 gesperrt. Ereignisse und Ereignis-Historie zeigen im Admin nur Metadaten, keine Feldinhalte.

Unabhängig von Sensitivität und Kontaktstufe steuert `is_encrypted`, ob Feldwerte verschlüsselt gespeichert werden.

---

## 10. Architekturentscheidungen

Jede Architekturentscheidung wird als strukturierter Block dokumentiert. Offene Entscheidungen werden ehrlich als offen gekennzeichnet.

### Entscheidung 1: Zeitstrom statt Zeitfenster-Modell

**Kontext:** Die Diplomarbeit und der Prototyp organisieren die Dokumentation primär nach Zeitfenstern (Schichten): „Was ist in dieser Schicht passiert?" Das ist intuitiv für Einrichtungen im Schichtbetrieb, aber es macht das Zeitfenster zum Datencontainer — und damit zum Problem, wenn Arbeitszeiten sich ändern, Ereignisse zeitfensterübergreifend sind oder eine Einrichtung gar nicht im Schichtbetrieb arbeitet.

**Entscheidung:** Das Ereignis ist die Grundeinheit. Jedes Ereignis hat einen Zeitstempel (`occurred_at`). Zeitliche Gruppierungen werden durch benannte Zeitfilter realisiert — gespeicherte Abfragen mit einem Label (z.B. „Nachtdienst 21:30–09:00"), die in Zeitstrom, Übergabe und Strichliste verwendet werden. Zeitfilter sind gespeicherte Konfiguration, keine Container für Ereignisse; Schichtnotizen referenzieren sie jedoch mit `PROTECT`.

**Begründung:** Wenn die Arbeitszeiten geändert werden (z.B. von 22:00–09:00 auf 21:30–08:30), wird der Zeitfilter angepasst — die Ereignisse bleiben unverändert. Wenn eine Einrichtung kein festes Zeitschema hat (z.B. ein Beratungsangebot mit flexiblen Terminen), definiert sie keine Zeitfilter und arbeitet mit dem Standardzeitraum „Heute". Die Chronik einer Person ist zeitfilterunabhängig. Alle Einrichtungstypen — ob Nachtcafé, Streetwork oder Beratungsstelle — verwenden dasselbe Datenmodell.

**Alternativen:** Zeitfenster (Schicht) als Primärcontainer (wie im Prototyp). Verworfen, weil es die Flexibilität einschränkt, Nicht-Schicht-Einrichtungen ausschließt und eine nachträgliche Umstellung aufwendig wäre. Ein Schichtcontainer für Ereignisse ist verworfen. Die gesonderte Schichtnotiz bindet sich an einen Zeitfilter, ohne die Ereignisse selbst zu einem Schichtobjekt zu machen.

**Offene Punkte:** Keine — die Entscheidung ist final.

### Entscheidung 2: Einrichtungen als primärer Scope

**Kontext:** Eine Installation soll sowohl einen einzelnen Standort als auch mehrere Einrichtungen eines Trägers bedienen.

**Entscheidung:** Die Hierarchie ist Organization → Facility. Client, Event, DocumentType und WorkItem tragen einen Pflicht-Fremdschlüssel auf Facility. Client besitzt keinen direkten Organization-FK. Episode und OutcomeGoal gehören zum Fall, Milestone zum Wirkungsziel; ihr Scope folgt diesen Beziehungen.

Weitere Einrichtungen werden über Django-Admin oder `setup_facility` angelegt. Der Organisationsname ist in der Navigation sichtbar; `/system/organization/` bietet der Systemadministration die Übersicht. Mitarbeitende bleiben an ihre Einrichtung gebunden. Eine Unit-Ebene, ein Organisations-Admin und eine gemeinsame Personenakte über Einrichtungen sind nicht implementiert.

**Begründung:** Der Einrichtungsbezug trennt die fachlichen Daten und Zuständigkeiten. Eine gemeinsame Organisation hebt diese Grenze nicht auf; das Organisationsmodell speichert nur Name und Anlagedatum neben seiner ID.

**Alternativen:** Eine feinere Organisationshierarchie und gemeinsame Personenakten sind mögliche Zielbilder, die vor einer Umsetzung eigene Scope- und Datenschutzentscheidungen benötigen.

**Offene Punkte:** Kein weitergehender Trägerausbau ist in der Roadmap zugesagt.

### Entscheidung 3: Semantische Feldschicht — JSONB (Hybrid)

**Status: Implementiert.** Feldwerte liegen in JSONB. Statistik und Berichts-Backends sind ausgeliefert; eine weitere Evaluierung der Performance mit realen Betriebsdaten ist ein Zielbild (§ 18).

**Kontext:** Anlaufstelle braucht konfigurierbare Dokumentationstypen mit eigenen Feldern. Die Frage ist, wie die Feldwerte gespeichert werden. Zwei grundsätzliche Ansätze standen zur Wahl: JSONB (Hybrid) und volles EAV (Entity-Attribute-Value).

**Entscheidung:** Feldwerte werden als JSONB-Objekt zusammen mit dem Ereignis gespeichert. Die Feldstruktur (Name, Typ, Optionen, Validierung, Verschlüsselung) ist in einer separaten Metadaten-Tabelle definiert. Die Schlüssel im JSON sind stabile Slugs (`FieldTemplate.slug`), nicht Anzeigenamen — das entkoppelt Anzeige von Speicherung.

**Begründung:** Der Prototyp hat den JSONB-Ansatz implementiert und validiert — inklusive Verschlüsselung einzelner Felder innerhalb des JSON. Für die häufigsten Operationen ist JSONB die performantere und einfachere Lösung:

- **Kontakt erfassen:** Ein INSERT mit einem JSON-Feld. Kein Batch-INSERT in eine Wertetabelle.
- **Chronik laden:** Ein Query liefert 20 Ereignisse mit allen Feldwerten. Keine Pivot-Logik, keine JOINs.
- **Typ-Statistik:** Aggregation auf Ereignis-Ebene, kein Zugriff auf Feldwerte nötig. Identisch bei beiden Ansätzen.
- **Verschlüsselung:** Felder mit `is_encrypted=True` werden vor dem Speichern per Fernet (AES) verschlüsselt. Die Sonderlogik ist im Prototyp implementiert und funktioniert.
- **Schema-Flexibilität:** Neue Felder werden als FieldTemplate angelegt. Bestehende Ereignisse haben das Feld nicht im JSON — `data_json.get('neues-feld')` gibt `None`. Kein Migrationsbedarf.

**Strukturierte Listenfilter:** Kontakte-, Personen- und Fallliste fragen Feldwerte direkt in JSONB ab; Berechtigungen und Filtersemantik beschreibt [ADR-052](adr/052-strukturierte-feldfilter.md).

**Wo EAV besser wäre:** Feldbezogene Abfragen (z.B. „alle Vermittlungen an die Wohnhilfe") sind mit JSONB möglich (`data_json->>'ziel' = 'Wohnhilfe'`), aber langsamer als ein B-Tree-Lookup in einer EAV-Wertetabelle. Feldbezogene Auswertung ist in den Berichts-Backends implementiert; deren Bindungen lösen Berichtsschlüssel auf Feld-Slugs auf.

**Zielbild für weitere Performance-Evaluierung:** Wenn feldbezogene Statistik-Abfragen bei realen Datenmengen (50.000+ Ereignisse) unter 5 Sekunden bleiben, bleibt JSONB. Falls nicht, können zusätzliche denormalisierte Feldwert-Projektionen evaluiert werden; bevor ein vollständiger EAV-Umbau in Betracht gezogen wird.

**Migrationsgarantie:** Die Metadaten-Struktur (DocumentType, FieldTemplate) ist in beiden Ansätzen identisch. Eine spätere Migration auf EAV betrifft nur die Speicherschicht der Feldwerte, nicht die Konfigurationsebene.

| Kriterium | JSONB (gewählt) | EAV (Alternative) |
|---|---|---|
| Kontakt erfassen | Einfacher (1 INSERT) | Mehr INSERTs |
| Chronik laden | Deutlich einfacher (1 Query) | Pivot-Logik nötig |
| Feldbezogene Abfragen | Möglich, langsamer | Natürlich, schnell |
| Verschlüsselung pro Feld | Funktioniert (Sonderlogik, im Prototyp validiert) | Trivial |
| Implementierungskomplexität | Niedriger | Höher |
| Prototyp-Status | Implementiert und lauffähig | Nicht implementiert |

**Offene Punkte (Zielbild):** Weitere Messung feldbezogener Abfragen mit realen Betriebsdaten (§ 18), ohne eine bereits umgesetzte Statistik als Zukunftsfunktion darzustellen.

### Entscheidung 4: WorkItems als eigenes Modul statt als DocumentType

**Kontext:** Arbeitsinfos (Hinweise, Aufgaben) könnten als spezielle Dokumentationstypen im bestehenden Typ-Feld-System abgebildet werden. Dann wären sie technisch identisch mit Ereignissen, nur mit anderen Feldern.

**Entscheidung:** WorkItems sind eine eigene Entität mit eigenem Lebenszyklus, getrennt von Events.

**Begründung:** WorkItems haben fundamental andere Eigenschaften als dokumentarische Ereignisse:

- Eigener Lebenszyklus: offen → in Arbeit → erledigt → verworfen. Ereignisse haben keinen Status.
- Eigene Sichtbarkeit: Eine offene Aufgabe erscheint in der Inbox. Ein dokumentiertes Ereignis nicht.
- Keine eigene automatische Löschfrist: Personenbezogene Inhalte der Arbeitsinfos werden bei der Anonymisierung der verknüpften Person redigiert.
- Eigene Zuordnung: WorkItems können einem User zugewiesen sein. Ereignisse gehören zu einer Person.
- Priorität: Hinweise können als „wichtig" markiert werden, um die Informationsweitergabe zwischen Diensten zu unterstützen — das ersetzt die analoge Übergabe.

Würde man WorkItems als DocumentType abbilden, müsste man Status, Zuweisung und Inbox-Logik in das generische Typ-System einbauen — das würde die Einfachheit des Systems untergraben und die Semantik verwässern.

**Alternativen:** WorkItems als spezielle DocumentTypes. Verworfen aus den genannten Gründen.

**Offene Punkte:** Keine — die Entscheidung ist final.

### Entscheidung 5: Optionaler Case-Fremdschlüssel auf Event

**Kontext:** Nicht jedes Ereignis gehört zu einem Fall. Zusammenhängende Arbeit soll sich aber einem Fall und gegebenenfalls einer Episode zuordnen lassen.

**Entscheidung:** Events haben optionale Verweise auf Case und Episode. Fallführung und die Zuordnung von Ereignissen sind implementiert; anonyme oder einzelne Kontakte können ohne Fallbezug dokumentiert werden.

**Begründung:** Der optionale Bezug verbindet Dokumentation und Fallarbeit, ohne alle Kontakte in eine Fallstruktur zu zwingen.

**Alternativen:** Ein verpflichtender Fallbezug würde die niedrigschwellige Einzelkontakterfassung erschweren. Eine Zwischentabelle ist für die Zuordnung eines Ereignisses zu einem Fall nicht erforderlich.

**Offene Punkte:** Keine.

### Entscheidung 6: Datenschutz-Basisarchitektur von Anfang an

**Kontext:** Datenschutz könnte als eigene Phase spät im Projekt umgesetzt werden — wenn die Kernfunktionalität steht. Das ist der übliche Ansatz, bei dem Sicherheit und Datenschutz nachgerüstet werden.

**Entscheidung:** Audit-Trail, Feldverschlüsselung, rollenbasierter Zugriff, kontaktstufenabhängige Sichtbarkeit, automatisierte Löschfristen, interne Betroffenenrechts-Workflows und DSGVO-Vorlagen sind implementiert. § 19 beschreibt die Funktionen; die organisatorische Prüfung und Anpassung der Vorlagen bleibt Aufgabe der Einrichtung.

**Begründung:** Bei einem System, das hochsensible Sozialdaten verarbeitet, ist Datenschutz kein Feature, sondern eine Grundvoraussetzung. Wenn eine Einrichtung produktiv arbeitet, müssen die Daten von Anfang an geschützt sein. Nachträgliches Einbauen von Audit-Trail und Verschlüsselung erfordert Datenmigration und birgt das Risiko, dass in der Übergangszeit ungeschützte Daten in der Datenbank liegen.

Darüber hinaus: Datenschutz by Design (Art. 25 DSGVO) ist keine Empfehlung, sondern eine rechtliche Pflicht. Sie von Anfang an zu erfüllen ist einfacher, als sie nachträglich herzustellen.

**Alternativen:** Datenschutz als eigene, spätere Phase. Verworfen wegen rechtlicher und ethischer Bedenken.

**Offene Punkte:** Die Einrichtung muss Rechtsgrundlagen, Fristen, Berechtigungen und Vorlagen für ihren Einsatz prüfen. Klientel-Self-Service ist verworfen ([ADR-013](adr/013-dsgvo-art16-no-selfservice.md), [ADR-041](adr/041-berichtigungsworkflow-intern.md)).

---

## 11. Fachliche Domänenbibliothek

### Konzept

Eine leere Datenbank ist für eine Einrichtung, die Anlaufstelle zum ersten Mal startet, ein Hindernis. Bevor überhaupt dokumentiert werden kann, müssen Dokumentationstypen definiert, Felder konfiguriert und Optionen festgelegt werden. Das überfordert die Zielgruppe und widerspricht dem Ziel der einfachen Einführung.

Die Domänenbibliothek löst dieses Problem: Sie liefert vorkonfigurierte Dokumentationstypen als versionierbare, erweiterbare Startbibliothek. Eine Einrichtung wählt beim Setup eine passende Bibliothek (z.B. „Niedrigschwellige Suchthilfe / Kontaktladen") und erhält sofort einen sinnvollen Satz an Dokumentationstypen mit passenden Feldern. Danach kann sie Typen anpassen, deaktivieren oder eigene hinzufügen.

Domänenbibliotheken sind keine fest eingebauten Typen. Sie sind Seed-Daten — Startvorschläge, die bei der Ersteinrichtung eingespielt werden. Einrichtungen können alles verändern. Technisch sind sie als **Domänen-Pakete** realisiert: versionierbare YAML-Kataloge, die über `setup_facility --package <name>` bzw. `manage.py load_package` eingespielt werden (Mechanik: [docs/packages.md](packages.md)). Mitgeliefert werden neben dem Standardkatalog die Pakete `beratungsstelle`, `awareness`, `frauenhaus` und `jugendarbeit` (siehe § 3 „Weitere Einsatzzwecke"). Weitere Bibliotheken können von der Community beigesteuert werden, z.B. für Wohnungslosenhilfe, Streetwork oder weitere Domänen.

### Standardkatalog — niedrigschwellige Hilfe

Der mitgelieferte Katalog (`default`) definiert folgende Ereignistypen. „Keine“ Mindestkontaktstufe erlaubt auch anonyme Ereignisse ohne Personenzuordnung. Keiner dieser Typen setzt eine eigene `retention_days`-Frist; es gelten die konfigurierbaren Einrichtungseinstellungen.

| Dokumentationstyp | Mindestkontaktstufe | Sensitivität | Berichtsschlüssel (`report_key`) |
|---|---|---|---|
| **Kontakt** | Keine | Normal | `contact` |
| **Krisengespräch** | Keine | Erhöht | `crisis` |
| **Medizinische Versorgung** | Keine | Hoch | `medical` |
| **Spritzentausch** | Keine | Normal | `needle_exchange` |
| **Begleitung** | Keine | Normal | `accompaniment` |
| **Beratungsgespräch** | Qualifiziert | Erhöht | `counseling` |
| **Vermittlung** | Keine | Normal | `referral` |
| **Notiz** | Keine | Normal | `excluded` |
| **Hausverbot** | Keine | Erhöht | `excluded` |

### Erläuterung der Zuordnungen

Eine Kategorie-Spalte am Dokumentationstyp gibt es nicht. Die Berichtszuordnung trägt `report_key`; besondere Fachlogik für Hausverbote und Krisengespräche wird über `system_type` gesteuert.

**Mindestkontaktstufe** bestimmt, ab welcher Stufe der Typ zugeordnet werden kann. Ein Spritzentausch kann anonym dokumentiert werden (nur Zählung). Ein Beratungsgespräch erfordert einen qualifizierten Kontakt mit Pseudonym und Beratungshistorie.

**Sensitivität** steuert, welche Rollen die Feldwerte des Typs sehen dürfen. Verschlüsselung (`is_encrypted`) ist unabhängig davon konfigurierbar. Im Standardkatalog sind beispielsweise „Notiz (Medizin)“, „Thema“ und „Vereinbarungen“ als verschlüsselte Felder markiert. Das bedeutet nicht, dass jedes Feld eines sensiblen Typs verschlüsselt ist.

**Statistik-Zuordnung** definiert, unter welcher Kategorie der Typ in Statistiken und Behördenberichten erscheint. Das ermöglicht automatische Aggregation ohne manuelle Zuordnung.

**Aufbewahrung** wird in Tagen konfiguriert (Vorgaben 90/365/3650, Fristbeginn und Freigabe siehe „Löschfristen“). Die zusätzliche Ereignistyp-Einstellung „Höchstfrist (verkürzt nur)“ zählt ab `occurred_at`; die zuerst ablaufende Frist gewinnt, auch sie umgeht die Freigabe für „Mit Zusatzangaben“ nicht. Die Fristen sind keine Feld-Metadaten. Personen ohne offenen Fall werden anonymisiert, nachdem der Löschlauf alle ihre Ereignisse gelöscht hat; von Hand gelöschte Ereignisse zählen dabei nicht. Ein offener Fall schützt die Person, bis kein Fall mehr offen ist. Ohne Ereignisse gilt die Inaktivitätsfrist (Vorgabe 365 Tage) nur für „Nur Pseudonym“ ohne offene Fälle. Maßgeblich ist der jüngste Zeitpunkt aus Personenänderung (`updated_at`), fachlicher Fallaktivität (`last_activity_at`), Aufgabenänderung und Anhangsänderung an Person oder Fall (Anlage, Ersetzung oder Entfernung). Personen „Mit Zusatzangaben“ ohne Ereignis sind von der automatischen Anonymisierung ausgenommen: Der bestehende Vorschlags-/Freigabeweg unterstützt nur Ereignisse, für diese Personen fehlt eine automatische Fristvollstreckung. Aktive Holds und der Art.-18-Sperrvermerk schützen beide Anonymisierungswege. Audit-Einträge werden ab ihrem Zeitstempel nach konfigurierbaren 24 Monaten bereinigt, Einträge ohne Einrichtung nach einer eigenen installationsweiten Frist (ebenfalls Vorgabe 24 Monate); 0 schaltet die jeweilige Bereinigung aus. Audit-Ausnahmeaktionen und einrichtungsbezogene Einträge zu Zielen unter aktivem Hold bleiben erhalten. Abgeschlossene Lösch-, Zusammenführungs- und Herabstufungsanträge werden nach konfigurierbaren 1095 Tagen ab `reviewed_at` gelöscht; offene Anträge und solche ohne Abschlussstempel bleiben erhalten, ihre Audit-Spur wird unabhängig bereinigt. Für Berichtigungsanträge gibt es keine technische Aufbewahrungsfrist.

### Abgrenzung: Bibliothek ≠ fest eingebaute Typen

Die Domänenbibliothek ist ein Startvorschlag, kein Korsett:

- Einrichtungen können jeden Typ umbenennen, anpassen oder deaktivieren.
- Einrichtungen können eigene Typen definieren, die in keiner Bibliothek vorkommen.
- Referenzierte Typen bleiben durch Löschschutz erhalten und können deaktiviert werden. Unreferenzierte Typen lassen sich in der Konfiguration endgültig löschen.
- Verschiedene Bibliotheken können parallel existieren. Eine Notschlafstelle braucht einen Typ „Übernachtung", den ein Streetwork-Projekt nicht hat.
- Die Community kann neue Bibliotheken beitragen: „Wohnungslosenhilfe", „Frauenhaus", „Jugendnotdienst" — jeweils mit domänenspezifischen Typen und Feldern. Die mitgelieferten Domänen-Pakete (Beratungsstelle, Awareness, Frauenhaus, Jugendarbeit) sind in [docs/packages.md](packages.md) und den Paket-Dokus `docs/packages-<domain>.md` dokumentiert.

---

## 12. Open-Source-Strategie

### Warum Open Source

Die Entscheidung für Open Source ist nicht primär technisch, sondern strategisch und ethisch motiviert:

**Vertrauen.** Anlaufstelle verarbeitet hochsensible Daten vulnerabler Menschen. Einrichtungen und ihre Datenschutzbeauftragten müssen nachvollziehen können, was mit den Daten passiert. Open-Source-Code ist auditierbar. Proprietäre Software verlangt Vertrauen in einen Anbieter, den die Einrichtung nicht kennt und nicht kontrolliert.

**Selbsthosting.** Die Zielgruppe hat wenig Budget und hohe Datenschutzanforderungen. Selbsthosting gibt Einrichtungen die Kontrolle über ihre Infrastruktur und Daten; die Betriebsanforderungen stehen im [Admin-Handbuch](admin-guide.md#voraussetzungen). Open Source ist die Voraussetzung dafür, dass Selbsthosting nicht von einem einzelnen Anbieter abhängt.

**Erweiterbarkeit.** Jede Einrichtung hat eigene Anforderungen. Ein Frauenhaus dokumentiert anders als ein Kontaktladen. Open Source ermöglicht es Einrichtungen (oder ihren IT-Dienstleistern), das System an ihre Bedürfnisse anzupassen — ohne auf den Goodwill eines Anbieters angewiesen zu sein.

**Nachhaltigkeit.** Wenn das Projekt von einer einzelnen Person oder Firma abhängt, stirbt es mit deren Engagement. Open Source ermöglicht Community-getriebene Weiterentwicklung. Wenn der ursprüngliche Entwickler aufhört, kann die Community das Projekt weiterführen. Für Einrichtungen, die auf das System setzen, ist das existenziell wichtig.

**Gemeinwohlorientierung.** Software für die soziale Arbeit sollte der Gemeinschaft gehören, nicht einem Unternehmen. Die Logik ist dieselbe wie bei Open-Source-Software für den öffentlichen Sektor: Was mit öffentlichen Mitteln oder für öffentliche Zwecke entsteht, sollte öffentlich verfügbar sein.

### Lizenzoptionen

Die Wahl der Open-Source-Lizenz ist eine strategische Entscheidung mit langfristigen Konsequenzen. Zwei Varianten werden hier ergebnisoffen dargestellt.

#### Variante A: AGPL für den gesamten Kern

Die GNU Affero General Public License (Version 3) ist eine starke Copyleft-Lizenz, die auch die „SaaS-Lücke" der GPL schließt: Wer das System als Netzwerk-Service anbietet, muss den Quellcode inklusive aller Änderungen veröffentlichen.

**Vorteile:**
- SaaS-Schutz: Verhindert, dass ein kommerzieller Anbieter das Projekt nimmt, proprietäre Features einbaut und als geschlossene SaaS verkauft.
- Starkes Gemeinwohl-Signal: Die AGPL ist der Branchenstandard für soziale Open-Source-Projekte (CiviCRM, OSCaR, Nextcloud, NocoDB).
- Einfach: Eine Lizenz für alles. Kein Nachdenken über Lizenzgrenzen.
- Kompatibel mit den gängigen permissiven Open-Source-Lizenzen (BSD, MIT etc.), unter denen typische Webframework- und Datenbankabhängigkeiten stehen.

**Nachteile:**
- Manche IT-Dienstleister scheuen AGPL, weil sie befürchten, eigenen Code offenlegen zu müssen. In der Praxis betrifft das nur Änderungen am Kern, nicht eigenständige Zusatzmodule — aber die Wahrnehmung kann ein Hindernis sein.
- Weniger attraktiv für Unternehmen, die proprietäre Erweiterungen bauen und verkaufen wollen.
- Keine Möglichkeit für Dual-Licensing (AGPL + kommerzielle Lizenz), es sei denn, alle Contributors treten ihre Rechte ab (Contributor License Agreement).

#### Variante B: AGPL-Kern + separate Zusatzmodule unter permissiver Lizenz

Der Kern (Core, Operations) steht unter AGPL. Zusatzmodule, Domänenbibliotheken und API-Adapter stehen unter einer permissiveren Lizenz (MIT oder Apache 2.0).

**Vorteile:**
- Kern bleibt geschützt — SaaS-Lücke ist geschlossen.
- Dienstleister können proprietäre Erweiterungen bauen, ohne den Kern offenlegen zu müssen, solange sie diesen nicht verändern.
- Ermöglicht ein „Open Core"-Geschäftsmodell: Kern ist frei, Premium-Module sind kommerziell.
- Flexibleres Ökosystem: Mehr Anreiz für externe Entwickler, Module beizutragen.

**Nachteile:**
- Komplexer: Zwei Lizenzen, Grenzziehung zwischen Kern und Modul muss definiert und kommuniziert werden.
- Risiko der Fragmentierung: Wenn die wertvollsten Features in proprietären Modulen landen, leidet das Community-Projekt.
- Die AGPL-Grenze kann umgangen werden, indem man Kernfunktionalität als „Modul" deklariert.

#### Empfehlung und Entscheidung

**Entscheidung: AGPL v3 für den gesamten Kern.** Die AGPL ist die einfachere und sicherere Wahl für den Start. Sie sendet ein klares Gemeinwohl-Signal, vermeidet Lizenzkomplexität und schützt das Projekt. Sie ist außerdem der Branchenstandard für soziale Open-Source-Projekte (CiviCRM, OSCaR, Nextcloud, NocoDB) und die erwartete Lizenz bei Förderprogrammen wie dem Prototype Fund.

Wenn sich in einer späteren Phase ein Ökosystem aus Dienstleistern entwickelt, die proprietäre Erweiterungen bauen wollen, kann die Lizenzstrategie angepasst werden — dann mit konkreter Erfahrung, welche Module betroffen sind.

### Projektarchitektur: Mehr als Code

Anlaufstelle ist nicht nur ein Softwareprojekt, sondern ein Produkt mit mehreren Dimensionen:

**Code:** Das Repository mit Anwendung, Tests, Docker-Setup, CI/CD.

**Fachliche Positionierung:** Dieses Fachkonzept, die Domänenbibliotheken, die Konzeptdokumente — sie machen Anlaufstelle von einer Webanwendung zu einem Fachsystem mit dokumentierter Domäne.

**Dokumentierte Domäne:** Das Wissen über niedrigschwellige soziale Arbeit, Kontaktstufen und Pseudonymisierung, das in der Software und ihrer Dokumentation steckt, ist ein eigenständiger Wert. Es ermöglicht neuen Contributors, die Domäne zu verstehen, und neuen Einrichtungen, das System fachlich einzuordnen.

**Installationsbasis:** Jede Einrichtung, die Anlaufstelle nutzt, validiert das Konzept und erweitert die Erfahrungsbasis. Praxisberichte und Feedback fließen in die Weiterentwicklung ein.

### Geschäftsmodell-Optionen

Open Source schließt wirtschaftliche Tragfähigkeit nicht aus. Folgende Modelle sind denkbar und miteinander kombinierbar:

**Hosting:** Anlaufstelle als gehosteter Dienst auf deutschen Servern, DSGVO-konform, mit automatischen Backups und Updates. Zielpreis: 20–50€/Monat pro Einrichtung — ein Bruchteil kommerzieller Fachsoftware, aber genug für den Betrieb.

**Support:** Wartungsverträge mit garantierter Reaktionszeit, Hilfe bei Updates, Konfiguration und Troubleshooting.

**Customizing:** Anpassung an einrichtungsspezifische Anforderungen — eigene Dokumentationstypen, eigene Berichte, Integration in bestehende Systeme.

**Schulung:** Die „2–3 Stunden Einführung" als professionelles Schulungspaket, remote oder vor Ort.

**Domänenbibliotheken:** Spezialisierte Typbibliotheken für bestimmte Einrichtungstypen, die über die mitgelieferte Basisbibliothek hinausgehen.

---

## 13. Bewusste Abgrenzungen

### Was Anlaufstelle nicht ist

**Kein Behörden- oder Großträger-System.** Anlaufstelle richtet sich an niedrigschwellige Einrichtungen mit 5–30 Mitarbeitenden, nicht an Verwaltungen mit Hunderten von Mitarbeitenden und komplexen Verwaltungsprozessen. Wer Hilfeplanung nach § 36 SGB VIII, Kostenträger-Abrechnung und Clearing-Prozesse braucht, ist mit etablierten Enterprise-Systemen für Großträger und Behörden besser bedient.

**Kein allgemeines CRM.** Anlaufstelle verwaltet keine Kontaktdaten im klassischen Sinn — keine E-Mail-Adressen, keine Telefonnummern als Pflichtfelder, keine Kampagnen oder Fundraising-Funktionen. Es ist ein Fachsystem für die Dokumentation sozialer Arbeit, kein Customer-Relationship-Management-Tool.

**Keine SaaS-Plattform.** Anlaufstelle ist primär für Self-Hosting konzipiert. Eine gehostete Variante ist denkbar (siehe Geschäftsmodell), aber das System ist so gebaut, dass jede Einrichtung es auf eigener Infrastruktur betreiben kann. Cloud-Lock-in ist ein Anti-Pattern.

**Kein Ersatz für klinische Dokumentation.** Anlaufstelle dokumentiert niedrigschwellige soziale Arbeit, nicht medizinische Behandlung. Für Substitutionsambulanzen, Therapieeinrichtungen oder psychiatrische Dienste gibt es spezialisierte Systeme mit eigenen regulatorischen Anforderungen (z.B. § 630f BGB für Patientendokumentation).

**Kein starres Formular-Framework.** Das Typ-Feld-System ist konfigurierbar, aber es ist kein allgemeiner Formular-Builder wie Google Forms oder Typeform. Die Felder haben Semantik — Sensitivität und Statistik-Zuordnung —, die über reine Formularerfassung hinausgeht. Anlaufstelle baut auf fachlichen Konzepten auf, nicht auf generischer Datensammlung.

### Was bewusst nicht im Kern ist

**Zeitfenster als Datenmodell.** Arbeitszeiträume (Schichten, Dienste) sind benannte Zeitfilter — gespeicherte Sichten auf den Zeitstrom, keine Datencontainer (siehe Entscheidung 1). Es gibt kein Zeitfenster-Objekt, dem Mitarbeitende zugeordnet werden. Wer Dienstplanung braucht, nutzt ein separates Werkzeug.

**Abrechnungs- und Finanzlogik.** Das Zeitbudget plant Kontaktzeiten
in Stunden und Minuten. Kontakte können als abrechenbar gekennzeichnet
werden. Die Zeitauswertung summiert diese Zeiten nach Kontaktart und
Fallbezug. Stundensätze, Beträge, Kostenbewilligungen und Rechnungen
gehören in ein Abrechnungssystem.

**Personalverwaltung.** Arbeitszeiterfassung, Urlaubsplanung und
Gehaltsabrechnung gehören in HR-Software. Anlaufstelle verwaltet
Benutzer und Rollen. Die Zeitauswertung gruppiert dokumentierte Zeiten
nach Kontaktart und nach Fallbezug, nicht nach Mitarbeitenden. Eine Leistungs- oder
Verhaltenskontrolle einzelner Mitarbeitender ist organisatorisch untersagt; die
Anwendung verhindert sie technisch nicht.

**Einrichtungsübergreifender Datenaustausch (Zielbild).** Gemeinsame Personenakten zwischen Einrichtungen sind nicht implementiert. Ein solches Zielbild erfordert eine eigene fachliche und datenschutzrechtliche Entscheidung; eine gemeinsame Organisation hebt die Einrichtungsgrenze nicht auf.

**KI-gestützte Auswertung.** Textanalyse, Mustererkennung, prädiktive Modelle — das sind interessante Möglichkeiten, aber kein klarer Nutzen für die Zielgruppe im aktuellen Stadium. Die Qualität der Daten in niedrigschwelligen Einrichtungen (viele anonyme Kontakte, kurze Texte, unstrukturierte Notizen) macht KI-Anwendungen zum jetzigen Zeitpunkt nicht sinnvoll.

**Klientelportal.** Ein Self-Service-Zugang für Klientel (eigene Daten einsehen, Termine buchen) und Selbstregistrierung sind verworfen ([ADR-013](adr/013-dsgvo-art16-no-selfservice.md), [ADR-041](adr/041-berichtigungsworkflow-intern.md)). Viele Klientel haben kein Smartphone, keine stabile Adresse, keinen Internetzugang. Das System ist für die Mitarbeitenden gebaut, nicht für die Klientel.

---

## 14. Glossar

> Ergänzend zu diesem Domänen-Glossar vertieft [`docs/glossar.md`](glossar.md) die **Datenschutz-Begriffe** (K-Anonymität, Retention, Pseudonymisierung, Offline-Snapshot-Keys …); die bilinguale (DE↔EN) Fassung steht in [`en/glossary.md`](en/glossary.md).

| Begriff | Bedeutung im Kontext von Anlaufstelle |
|---|---|
| **Altersgruppe** | Grobe Altersgruppe einer Person (Unter 18, 18–26, 27+ oder Unbekannt). Der Katalog ist systemweit fest und nicht pro Einrichtung konfigurierbar ([ADR-047](adr/047-altersgruppen-systemweit-fix.md)). Dient der Statistik, ohne ein genaues Geburtsdatum zu erfordern. |
| **Anlaufstelle** | Name des Fachsystems. Auch umgangssprachlich für die Einrichtung selbst — der Ort, an dem Menschen vorbeikommen. |
| **Arbeitsinfo** | Sammelbegriff für Hinweise und Aufgaben — operative Einträge, die nicht zur fachlichen Dokumentation gehören. Siehe: WorkItem. |
| **Audit-Trail** | Unveränderliches Protokoll aller sicherheitsrelevanten Aktionen im System: Zugriffe, Änderungen, Löschungen, Login-Versuche. Dient der DSGVO-Compliance und der Nachvollziehbarkeit. Siehe: AuditLog. |
| **AuditLog** | Technischer Begriff für den Audit-Trail. Eine eigene Entität, getrennt von der fachlichen Dokumentation gespeichert. Unveränderlich (Append-Only). |
| **Benannter Zeitfilter** | Ein gespeicherter Arbeitszeitraum mit Label (z.B. „Nachtdienst 21:30–09:00"). Wird für Zeitstrom, Übergabe und Strichliste verwendet; Schichtnotizen referenzieren ihn mit Löschschutz. Kein Container für Ereignisse. Siehe: TimeFilter. |
| **Betreiber-Empfehlung** | Empfehlung für den Betrieb einer Einrichtung, die nicht paketfähig ist (z.B. Aufbewahrungsfristen, k-Schwelle, Zeitfenster, QuickTemplates, Rollen). Steht in der jeweiligen Paket-Doku (`docs/packages-<domain>.md`) statt im Paket selbst. |
| **Case** | Fall — eine Klammer um zusammenhängende Arbeit mit einer Person. Enthält Episoden, Zuständigkeiten und optional Wirkungsziele. |
| **Chronik** | Der zeitliche Verlauf aller Ereignisse, die zu einer Person dokumentiert wurden. Die Chronik ist die primäre Sicht auf eine Person in Anlaufstelle. |
| **Client** | Person/Klientel im System. Wird unter einem Pseudonym geführt. Hat eine Kontaktstufe, die den Lebenszyklus im System bestimmt. |
| **DocumentType** | Dokumentationstyp — eine konfigurierbare Kategorie von Ereignissen (z.B. „Kontakt", „Krisengespräch", „Spritzentausch"). Definiert Felder, Sensitivität und Löschfrist. |
| **DocumentTypeField** | Zuordnung einer Feldvorlage (FieldTemplate) zu einem Dokumentationstyp (DocumentType). Legt die Reihenfolge der Felder im Formular fest und ermöglicht die Wiederverwendung von Feldvorlagen in mehreren Typen. |
| **Domänen-Paket** | Die technische Realisierung der Domänenbibliothek: ein versionierbarer YAML-Katalog vorkonfigurierter Dokumentationstypen und Felder für einen bestimmten Einrichtungstyp, eingespielt über `setup_facility --package <name>` bzw. `manage.py load_package`. Siehe: Domänenbibliothek, [docs/packages.md](packages.md). |
| **Domänenbibliothek** | Vorkonfigurierter Satz von Dokumentationstypen für einen bestimmten Einrichtungstyp (z.B. „Niedrigschwellige Suchthilfe"). Seed-Daten, die bei der Ersteinrichtung eingespielt werden. Technisch realisiert als Domänen-Paket. |
| **DSGVO** | Datenschutz-Grundverordnung — die europäische Verordnung zum Schutz personenbezogener Daten. Zusammen mit dem Sozialdatenschutz (SGB X) der zentrale rechtliche Rahmen für Anlaufstelle. |
| **Episode** | Eine abgrenzbare Phase innerhalb eines Falls: z.B. eine Krisenphase, ein Vermittlungsprozess. |
| **Ereignis** | Der zentrale Baustein der Dokumentation. Ein zeitgestempelter Eintrag, der ein Vorkommnis festhält. Gehört zu einem Dokumentationstyp und optional zu einer Person. Siehe: Event. |
| **Event** | Technischer Begriff für ein Ereignis. Siehe: Ereignis. |
| **Facility** | Einrichtung — ein konkreter Standort. Die primäre Scope-Grenze für Mitarbeitende. Direkter Scope für Personen, Ereignisse und weitere Modelle; Episoden, Ziele und Meilensteine erhalten ihn über ihre Beziehungen. |
| **FieldTemplate** | Feldvorlage — definiert ein Feld innerhalb eines Dokumentationstyps: Name, Datentyp, Pflichtfeld, Optionen, Verschlüsselung, Statistik-Zuordnung. |
| **Hausverbot** | Betretungsverbot für eine Person in einer Einrichtung, mit Begründung, Gültigkeitszeitraum und Erteilender. In Anlaufstelle als Dokumentationstyp mit `system_type=ban` abgebildet. |
| **Inbox** | Persönliche Übersicht aller offenen Hinweise und fälligen Aufgaben für die angemeldete Mitarbeitende. Teil der Operations-Ebene. |
| **JSONB** | PostgreSQL-Datentyp für binäres JSON. Wird in Anlaufstelle verwendet, um die Feldwerte eines Ereignisses zusammen mit dem Ereignis zu speichern. Indexierbar (GIN-Index), abfragbar, performant. |
| **Kontaktstufe** | Zwei Stufen für Personen: „Nur Pseudonym“ (`identified`) und „Mit Zusatzangaben“ (`qualified`). Personenlose Kontakte sind Ereignisse ohne zugeordneten Personendatensatz. Bestimmt zulässige Dokumentationstypen, Vier-Augen-Löschung, Protokollierung beim Öffnen der Person und Löschfristen — nicht die Sichtbarkeit, die über die Sensitivität geregelt ist. |
| **Milestone** | Meilenstein — ein konkreter Schritt auf dem Weg zu einem Wirkungsziel. |
| **Organization** | Träger — Verwaltungsentität mit Name und Anlagedatum; Logo und gesondertes Berichts-Branding sind nicht implementiert. Keine Cross-Facility-Sichtbarkeit über die Organisation. Facility-übergreifender Zugriff ausschließlich über die Rolle `super_admin` (`/system/`-Bereich und Verwaltungsoberfläche `/admin-mgmt/`, protokolliert im Umfang von § 9 „Role — Die Rolle“). Architektur-Entscheidung: [ADR-018](adr/018-rollenmodell-superadmin.md), Variante b1 („Branding-Hülse"). |
| **Outcome** | Wirkung — das Ergebnis der Arbeit mit einer Person. Nicht die Aktivität („347 Kontakte"), sondern die Veränderung („stabile Wohnsituation erreicht"). |
| **OutcomeGoal** | Wirkungsziel — was durch die Arbeit erreicht werden soll. Zugeordnet zu einem Fall. |
| **Pseudonym** | Vom Team vergebener Name für eine Person im System. Primärer Identifikator in Anlaufstelle. Die Zuordnung zum realen Namen existiert nur im Wissen der Mitarbeitenden, nicht im System. |
| **Quick-Exit** | Schnell-verlassen-Aktion auf angemeldeten Anwendungsseiten einschließlich `/admin-mgmt/` (Knopf + Tastenkürzel `Strg+Umschalt+X` / `Umschalt+Esc`): verdeckt den Inhalt sofort, fordert mit Serververbindung die Abmeldung an und öffnet eine neutrale, von der Einrichtung konfigurierte Seite. Die Antwort auf die Abmeldung wird nicht abgewartet; die Hinweisseite `/offline/` meldet nie am Server ab. Die Einrichtung kann den Mitschauen-Schutz abschalten (Vorgabe an), jede Person den Knopf für sich ausblenden. Davon getrennt: der optionale Sichtschutz (Facility-Einstellung) — verbirgt den Inhalt bei Fenster- oder Tab-Wechsel hinter einer neutralen Fläche, bis eine Taste oder ein Klick sie freigibt. Kein Tarnmodus, keine Umbenennung der Oberfläche. Datenschutz-Begriff, siehe [docs/datenschutz.md](datenschutz.md). |
| **Role** | Rolle — bestimmt, welche Aktionen ein User ausführen darf. Fünf Rollen: `super_admin` (Systemadministration, facility-übergreifend, `/system/`-Bereich und Verwaltungsoberfläche `/admin-mgmt/`), `facility_admin` (Anwendungsbetreuung, Vollkontrolle einer Einrichtung), `lead` (fachliche Leitung), `staff` (Fachkraft), `assistant` (Assistenz). Nur `super_admin` arbeitet facility-übergreifend; alle anderen sind strikt facility-gebunden. Details: [ADR-018](adr/018-rollenmodell-superadmin.md). |
| **Scope** | Sichtbarkeitsbereich. Bestimmt, welche Daten für einen User zugänglich sind — abhängig von Einrichtung, Rolle und Sensitivität (höhere Stufe aus Dokumentationstyp und Feld). |
| **Sensitivität** | Einstufung eines Dokumentationstyps oder Feldes hinsichtlich des Schutzbedarfs. Steuert, welche Rollen auf Feldwerte zugreifen dürfen. Konfigurierbar pro Dokumentationstyp und pro Feld (`FieldTemplate.sensitivity`). Unabhängig von der Feldverschlüsselung (`is_encrypted`). |
| **TimeFilter** | Technischer Begriff für einen benannten Zeitfilter. Gehört zu einer Einrichtung und definiert ein Zeitfenster (Startzeit, Endzeit) mit einem Label. |
| **User** | Mitarbeitende — eine Person, die mit dem System arbeitet. Hat Zugangsdaten und eine Rollenzuweisung in einer Einrichtung. |
| **WorkItem** | Arbeitsinfo — ein operativer Eintrag (Hinweis oder Aufgabe) mit eigenem Lebenszyklus und optionaler Priorität. Getrennt von der fachlichen Dokumentation. |
| **Zeitstrom** | Der chronologische Fluss aller Ereignisse, ungefiltert oder gefiltert nach Zeitraum, Person oder Dokumentationstyp. Die Grundmetapher der Dokumentation in Anlaufstelle. |

---

# Teil III: Ergänzungen

*Ehemals eigenständiges Addendum — integriert in das Fachkonzept am 23. März 2026.*

---

## 15. Technologie-Referenzarchitektur

### Technologie-Stack

Das Fachkonzept beschreibt Domäne und Architektur konzeptionell, nennt aber den technischen Stack nicht explizit. Für Transparenz gegenüber Selbst-Hostern, Contributors und IT-Dienstleistern:

**Backend:** Django 6.1 (Python), gewählt wegen ausgereiftem ORM, eingebauter Admin-Oberfläche, starkem Sicherheitsmodell und breiter Python-Kompetenz in der Open-Source-Community.

**Frontend-Interaktion:** HTMX für serverseitige Interaktivität ohne Full-Stack-JavaScript-Framework. Reduziert die Frontend-Komplexität erheblich — ein bewusster Trade-off zugunsten der Wartbarkeit durch einen Einzelentwickler und Community-Contributors.

**Datenbank:** PostgreSQL (≥ 15), vorausgesetzt wegen JSONB-Unterstützung (siehe Entscheidung 3), robuster Volltextsuche, Row-Level Security und ausgereifter Verschlüsselungs-Erweiterungen (pgcrypto).

**Deployment:** Docker Compose als primärer Deployment-Pfad. Das Versprechen `docker compose up` ist eine harte Anforderung an die Containerisierung: Ein einzelnes Compose-File muss Anwendung, Datenbank und Reverse-Proxy starten.

**Suchindex:** PostgreSQL-Volltextsuche im aktuellen Stand. Ein dedizierter Suchindex (z.B. Meilisearch) ist ein optionaler Ausbauschritt, wenn sich die eingebaute Suche bei großen Datenmengen als unzureichend erweist.

### Deployment-Architektur

Der mitgelieferte Produktions-Stack umfasst Caddy (HTTPS), die Django-Anwendung mit Gunicorn und WhiteNoise, PostgreSQL, Redis, ClamAV, einen Cron-Dienst für Hintergrundaufgaben und einen Maintenance-Dienst für Betriebsarbeiten. ClamAV ist für Uploads in Produktion verpflichtend. Redis ist als Cache-Dienst enthalten; die Einstellungen unterstützen einen Datenbank-Cache als Fallback bei bewusst leerer Redis-Konfiguration.

Hardwarebedarf: [Admin-Handbuch § 1 — Voraussetzungen](admin-guide.md#hardware). Installationsvoraussetzungen: [Admin-Handbuch § 1 — Voraussetzungen](admin-guide.md#voraussetzungen).

### Backup-Strategie

Jonas (Systemadministration, `super_admin`) bzw. die Einrichtungsleitung braucht ein funktionierendes Backup ohne Datenbankexpertise:

- **Automatisches tägliches Backup:** Ein mitgeliefertes Skript (`backup.sh`) erstellt einen PostgreSQL-Dump, verschlüsselt ihn mit einem konfigurierbaren Schlüssel und speichert ihn lokal. Rotation: 7 tägliche, 4 wöchentliche, 3 monatliche Backups.
- **Externes Backup (optional):** Dokumentierte Integration mit rclone für die Ablage auf einem S3-kompatiblen Speicher oder einem zweiten Server.
- **Restore-Test:** Das Backup-Skript enthält eine Verify-Funktion, die den Dump testweise in eine temporäre Datenbank wiederherstellt.
- **Disaster Recovery:** Dokumentiertes Vorgehen für Komplettwiederherstellung aus einem Backup — Schritt für Schritt, für Nicht-Entwickler geschrieben.

---

## 16. Mobile- und Offline-Strategie

### Warum das mehr als ein Satz verdient

Deniz (Streetworker) arbeitet draußen, bei schlechtem Netz, mit dem Smartphone. Für ihn ist Mobile-Erfassung keine Komfortfunktion, sondern die einzige Möglichkeit, überhaupt digital zu dokumentieren. Im Fachkonzept steht „Mobile-first-Erfassung optimiert für Smartphone" als Kernlieferung. Das reicht nicht als Spezifikation.

### Technischer Ansatz: Progressive Web App (PWA)

Anlaufstelle ist als PWA umgesetzt, nicht als native App. Die Begründung:

- **Kein App-Store notwendig.** Einrichtungen müssten sonst MDM-Policies für App-Installation durchsetzen — unrealistisch bei privaten Smartphones.
- **Ein Codebase.** Django + HTMX liefern responsive HTML, das auf Desktop und Mobil funktioniert. Ein separates React-Native- oder Flutter-Projekt würde die Wartungslast verdoppeln — als Einzelentwickler mit AI nicht tragbar.
- **Installierbar.** PWAs lassen sich auf dem Homescreen installieren und verhalten sich wie native Apps (Vollbild, eigenes Icon).

### Offline-Fähigkeit: Abgestuft (Streetwork-Modus M6A)

Volle Offline-Synchronisation (wie bei CouchDB-basierten Systemen) ist mit Django + HTMX nicht realistisch und für die Zielgruppe überdimensioniert. Stattdessen ein abgestufter Ansatz, der als Streetwork-Modus M6A zur Verfügung steht; die produktive Nutzung ist als Pre-Release noch nicht freigegeben (vgl. [README](../README.md)) — die einzigen laufenden Instanzen sind dev und demo:

**Stufe 1 — Write-Queue für offline erfasste Ereignisse (implementiert).**
- Schnellerfassung und Ereigniserfassung schreiben bei Netzausfall in eine lokale Write-Queue im Browser (IndexedDB, verschlüsselt).
- Der Sync-Orchestrator im geöffneten Dokument koordiniert den Abgleich beim Wiederverbinden mit dem Server. Der Service Worker synchronisiert die Queue nicht im Hintergrund; Background Sync ist verworfen ([ADR-030](adr/030-offline-sync-orchestration-replay-contract.md)). Der Nutzer sieht den Synchronisationsindikator.
- Scope: Erfassung neuer Kontakte und Ereignisse. Suche und Chronik erfordern in dieser Stufe Netz.

**Stufe 2 — Read-Cache mitgenommener Klientel (implementiert).**
- Vor dem Außeneinsatz kann eine Auswahl relevanter Klient:innen (inkl. aktive Hausverbote, Arbeitsinfos, letzte Ereignisse) explizit für die Offline-Nutzung vorgeladen werden.
- Die PWA hält den Read-Cache verschlüsselt in IndexedDB vor. Deniz kann unterwegs nachschlagen, ob jemand ein aktives Hausverbot hat oder welche Vermittlung zuletzt lief — auch ohne Netz.
- Schreibzugriff auf gecachte Datensätze ist in dieser Stufe nicht möglich; er ist Stufe 3 vorbehalten.

**Stufe 3 — Offline-Edit mit Side-by-Side-Konfliktauflösung (verdrahtet und produktiv).**
- Für die in Stufe 2 gecachten Datensätze ist die Konfliktauflösungs-Maschinerie serverseitig vorhanden und gehärtet: Konflikt-Token, Replay- und Resolver-Schicht. Beim Wiederverbinden vergleicht das System den serverseitigen Stand mit der lokalen Änderung; im Konfliktfall entscheidet die Fachkraft feldweise (Last-Write-Wins mit Konflikt-Markierung). Optimistic Locking (§ Sicherheit) schützt vor stillem Überschreiben.
- **Offline-Bearbeitung** ([ADR-022](adr/022-offline-snapshot-keys.md)): Der Bearbeiten-**Einstieg** im Offline-Viewer ist **verdrahtet**. Das Bundle trägt pro Ereignis die editierbaren Feld-Definitionen (sensitivity-gefiltert wie die Werte) plus ein `can_edit`-Flag; offline entstandene Edits sind damit produktiver Funktionsumfang, ebenso Fallaufgaben (WorkItems, #1398). Dauerhaft nicht übertragbare Einträge landen — statt endlos zu retryen — in einer Dead-Letter-Ansicht (`/offline/conflicts/`, mit Grund, Retry/Verwerfen/Export), die auch offline erreichbar ist.
- Datei-Anhänge sind offline nicht möglich und bleiben an eine bestehende Netzverbindung gebunden.

### Kryptografie des lokalen Speichers

Alle offline gehaltenen Nutzdaten — Write-Queue, Read-Cache und Offline-Edits — werden im Browser mit **AES-GCM-256** verschlüsselt abgelegt (`offline-store.js`). Der Schlüssel wird beim Login aus dem Nutzerpasswort via **PBKDF2 mit 600 000 Iterationen (SHA-256)** zu einem AES-GCM-256-Key abgeleitet (`crypto.js`). Dieser Key ist als WebCrypto-`CryptoKey` **non-extractable** markiert (`extractable=false`) und liegt in einer **eigenen, vom Daten-Store getrennten IndexedDB** (`anlaufstelle-crypto`, Tabelle `meta`). „Non-extractable" heißt: die App kann mit dem Key ver- und entschlüsseln, aber die rohen Schlüssel-Bytes nicht auslesen oder exportieren. Es heißt **nicht**, dass die Daten im Browser unlesbar wären: Solange der Key in der IndexedDB liegt, kann jede Seite der Anwendung auf diesem Gerät ihn benutzen — wer innerhalb des Leerlauffensters das entsperrte Gerät samt Browserprofil in der Hand hat, kann die Offline-Inhalte über die App oder die Entwicklerwerkzeuge lesen. Die Persistenz (statt reiner In-Memory-Haltung) ist nötig, damit Reload, Tab-, Browser- und Geräteneustart die Offline-Daten nicht unbrauchbar machen; den Schutz übernimmt stattdessen eine **Leerlaufprüfung**. Verschlüsselt sind die Inhalte (`data`); Ordnungsmerkmale wie Datensatz- und Personen-IDs (`pk`, `clientPk`), Bearbeitungsstatus (`localStatus`), Zeitstempel und die Ziel-Adressen der Write-Queue liegen unverschlüsselt daneben.

**Idle-Key-Wipe und Bundle-Grenzen** ([ADR-022](adr/022-offline-snapshot-keys.md), Refs #1065/#1100):
- Die Schlüssel-Lebensdauer ist an das Server-Session-Alter gekoppelt (Default 30 Min, facility-konfigurierbar). Die Leerlaufprüfung läuft nur, solange oder sobald eine Seite der App ausgeführt wird (beim Laden, alle 60 s, bei Rückkehr in den Tab). Ist die Leerlaufzeit überschritten und liegt ungesendete Arbeit vor, verwirft sie nur den Schlüssel (Sperre): der verschlüsselte Bestand bleibt erhalten und wird nach erneutem Login nur wieder lesbar, wenn Passwort und Offline-Salt des Kontos unverändert sind. Den Salt erneuert der Server bei Rollenwechsel und bei Deaktivierung (auch nach Reaktivierung bleibt er neu; `revoke_credentials`); eine Passwortänderung (auch das Zurücksetzen) ändert die Schlüsselableitung ohnehin. Danach lässt sich der alte Bestand nicht mehr entschlüsseln: Cache-Zeilen werden verworfen, ungesendete Einträge als nicht zustellbar markiert (`_discardOrTombstone` in `offline-db.js`). Ohne ungesendete Arbeit verwirft sie Schlüssel und Offline-Store. Bewusst **kein** Wipe bei `pagehide`/Tab-Schließen, Browser- oder Geräteneustart (Streetwork-Realität); ein Gerät, das nicht wieder geöffnet wird, behält Schlüssel und Chiffrat.
- Logout löscht Schlüssel und Offline-Store (zusätzlich `Clear-Site-Data`), ebenso ein Passwortwechsel; bei ungesendeter Arbeit fragt die App vor dem Passwortwechsel nach.
- Server-seitig vorgefilterte Snapshot-Bundles wenden die Sichtbarkeit **vor** der Serialisierung an (`visible_to(user)`, Feld-Sensitivität) und sind hart gedeckelt: max. **50 Ereignisse** je Bundle, **90 Tage** Rückblick, **TTL 48 h** mit Server-Revalidierung. Datei- und PDF-Inhalte gehen nie offline (nur „vorhanden"-Marker; Abgrenzung zu [ADR-010](adr/010-sync-pdf-generation.md)).

Akzeptierte Restrisiken (F-01 kein Offline-spezifisches Auto-Lock, F-02 Passwortstärke als Single-Point bei Geräte-Diebstahl): siehe [ADR-022](adr/022-offline-snapshot-keys.md).

### Grenzen und Risiken

- **Datei-Anhänge offline nicht möglich.** Binärinhalte (Fotos, Scans, Dokumente) werden bewusst nicht in den Offline-Cache übernommen — aus Gründen von Speicherbudget, Malware-Scanning (siehe § Sicherheit, File Vault) und DSGVO-Minimierung.
- **Key-Verlust bei Passwort-Vergessen.** Da der Offline-Schlüssel aus dem Passwort abgeleitet wird, sind offline gespeicherte Daten nach einem Passwort-Reset unwiederbringlich verloren; es existiert bewusst **kein Admin-Reset** für den lokalen Schlüssel. Nicht synchronisierte Write-Queue-Einträge gehen in diesem Fall verloren. Fachkräfte werden hierauf im Onboarding hingewiesen.
- **Keine vollständige bidirektionale Dauer-Synchronisation.** Der Offline-Modus ist auf den Streetwork-Einsatzzyklus (vorladen → draußen arbeiten → synchronisieren) ausgelegt, nicht auf dauerhaft getrennte Replikate.

### Auto-Save

Die Ereigniserfassung (`/events/new/`) speichert ihren Entwurf alle 5 Sekunden verschlüsselt in IndexedDB und bietet beim erneuten Öffnen die Wiederherstellung an. Auto-Save setzt einen verfügbaren Sitzungsschlüssel und den Offline-Store voraus; ohne diese Voraussetzungen bleibt es deaktiviert. Andere Formulare haben kein allgemeines Auto-Save. Datei-Inhalte werden nicht als Entwurf gespeichert.

---

## 17. Nicht-funktionale Anforderungen

Das Fachkonzept definiert funktionale Anforderungen detailliert, aber keine nicht-funktionalen. Für ein System, das in Einrichtungen mit 5–30 Nutzern produktiv eingesetzt wird, sind folgende Minimalanforderungen sinnvoll:

### Performance

| Vorgang | Ziel | Messverfahren |
|---|---|---|
| Seitenaufbau (Startseite) | < 1 Sekunde | Time to First Meaningful Paint bei 3G-Verbindung |
| Kontakt speichern | < 500 ms | Serverantwortzeit bei POST |
| Personensuche (Autocomplete) | < 300 ms | Serverantwortzeit bei Keystroke |
| Statistik-Abfrage (6 Monate) | < 5 Sekunden | Serverantwortzeit bei 50.000 Ereignissen |
| PDF-Export (Halbjahresbericht) | < 30 Sekunden | Generierungsdauer serverseitig |

### Skalierung

Anlaufstelle ist für Einrichtungen mit 5–30 gleichzeitigen Nutzern konzipiert. Das ist eine bewusste Designentscheidung, kein Mangel. Konkret bedeutet das:

- **Zieldatenmenge pro Einrichtung:** Bis zu 50.000 Ereignisse/Jahr (≈ 140/Tag bei einer mittelgroßen Einrichtung). Bei 5 Jahren Betrieb: 250.000 Ereignisse.
- **Skalierung über 30 Nutzer:** Für Träger mit mehreren Standorten oder höherem Volumen sind Anpassungen möglich: zusätzliches PostgreSQL-Tuning und dedizierte Instanzen pro Standort. Redis-Caching ist implementiert; eine weitergehende Zeitstrom-Pagination ist ein Zielbild. Bei Interesse an einer skalierten Lösung: [kontakt@anlaufstelle.app](mailto:kontakt@anlaufstelle.app).

### Verfügbarkeit

- **Ziel:** 99 % Verfügbarkeit (≈ 3,6 Tage Ausfall/Jahr). Für die Zielgruppe akzeptabel — die Alternative (Kladde) ist immer verfügbar, also ist das System ein Upgrade, nicht eine kritische Infrastruktur.
- **Geplante Wartungsfenster:** Nachts, angekündigt, maximal 30 Minuten.
- **Ungeplante Ausfälle:** Health-Check-Endpoint (`/health/`) für Monitoring. Docker-Restart-Policy `unless-stopped`.

### Sicherheit

Ergänzend zur Datenschutz-Architektur im Hauptdokument:

- **HTTPS ausschließlich.** Kein HTTP-Fallback. Caddy mit automatischem TLS ist Teil des Docker-Setups.
- **OWASP Top 10.** Django bietet eingebauten Schutz gegen CSRF, XSS, SQL-Injection. Die Konfiguration muss gehärtet werden: `SECURE_HSTS_SECONDS`, `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`.
- **Abhängigkeiten.** Automatische Schwachstellen-Prüfung mit `pip-audit` und `npm audit` in der CI-Pipeline.
- **Rate-Limiting.** Login-Versuche sind auf 5 pro Minute je IP und 10 pro Stunde je Benutzername begrenzt. Angemeldete Aktionen haben Limits je View und Nutzer, u. a.: Mutationen 60 pro Stunde, häufige Aktionen und Offline-Bundle-Abrufe jeweils 120 pro Stunde, Offline-Widerrufsabfragen 600 pro Stunde. Ein globales API-Nutzerlimit ist nicht implementiert; die externe API ist ein Zielbild (siehe § 7 und [ADR-026](adr/026-rate-limiting.md)).
- **Zwei-Faktor-Authentifizierung (TOTP).** Nutzer:innen können einen zweiten Faktor auf Basis zeitbasierter Einmalpasswörter (TOTP, RFC 6238) einrichten. 2FA lässt sich wahlweise pro Nutzer:in aktivieren oder facility-weit erzwingen; im letzteren Fall wird der Login ohne eingerichteten zweiten Faktor zur Einrichtung zwangsweise umgeleitet. Recovery erfolgt über Einmal-Wiederherstellungscodes.
- **Encrypted File Vault.** Hochgeladene Datei-Anhänge werden serverseitig mit Fernet (AES-128) verschlüsselt abgelegt; Uploads oberhalb von 2,5 MiB puffert Django vor dem Scan und der Verschlüsselung als Klartext-Tempdatei. Die mitgelieferten Compose-Dateien legen diesen Puffer mit `FILE_UPLOAD_TEMP_DIR=/tmp` auf tmpfs (RAM). Ohne explizites Temp-Verzeichnis verwendet Django `tempfile.gettempdir()`; dessen Speicherort ist vom Betrieb abhängig. Siehe [Ops-Runbook § 5.7a](ops-runbook.md#57a-upload-temp-verzeichnis-klartext-zwischenpuffer-refs-1661). Jeder Upload durchläuft ein **ClamAV-Malware-Scanning fail-closed**: Solange der Scanner keine saubere Rückmeldung liefert, wird die Datei nicht freigegeben; Scanner-Ausfälle führen zur Ablehnung, nicht zur Annahme.
- **Row Level Security (RLS).** Als Defense-in-Depth ergänzend zum applikationsseitigen Facility-Scoping sind die facility-gescopten Tabellen mit PostgreSQL-RLS-Policies abgesichert. Welche Tabellen das sind, leitet `EXPECTED_TABLES` in `src/tests/test_rls.py` aus dem Modellbestand ab; ein Test erzwingt für jede davon eine Policy. Die Policies werten die Session-Variable `app.current_facility_id` aus, die pro Request auf die Facility der authentifizierten Nutzer:in gesetzt wird. Vergisst der Applikationscode auf einer dieser Tabellen den Facility-Filter, liefert die Datenbank trotzdem keine Zeilen fremder Einrichtungen. Nicht abgedeckt sind die Tabellen außerhalb von RLS (`core_user`, `core_facility`, `core_organization`), Sitzungen der Systemadministration (`app.is_super_admin` lässt die Policies passieren), Wartungs- und Migrationsläufe unter der Admin-Rolle mit `BYPASSRLS` sowie ein falsch gesetzter Facility-Kontext.
- **Optimistic Locking.** Zentrale Fachentitäten (Client, Case, WorkItem, Settings, Event) tragen eine Versions- bzw. Zeitstempelspalte. Beim Speichern wird geprüft, ob der geladene Stand noch aktuell ist; bei gleichzeitiger Bearbeitung entsteht ein sichtbarer Konflikt statt eines stillen Überschreibens. Diese Integritätsmaßnahme ist auch die Grundlage der Side-by-Side-Konfliktauflösung im Streetwork-Offline-Modus (§ 16).

---

## 18. JSONB-Performance-Monitoring

Feldwerte liegen in JSONB; Statistik und Berichts-Backends sind implementiert. **Zielbild:** Weitere Messungen mit realen Betriebsdaten sollen prüfen, ob zusätzliche Feldwert-Projektionen sinnvoll sind. Die folgenden Kriterien und Alternativen sind Evaluierungsziele, keine Funktionszusagen.

### Hintergrund

JSONB ist für die häufigsten Operationen (Erfassung, Chronik, Suche) die performantere und einfachere Lösung. Der potenzielle Engpass liegt bei feldbezogenen Abfragen: „Zeig mir alle Vermittlungen an die Wohnhilfe im letzten Halbjahr." Diese Abfragen erfordern, dass PostgreSQL das JSON jedes Datensatzes parst (`data_json->>'ziel' = 'Wohnhilfe'`), was langsamer ist als ein B-Tree-Lookup in einer normalisierten Tabelle.

### Evaluierungsszenario

Der Test wird mit realen Daten durchgeführt — nicht mit synthetischen. Zum Zeitpunkt der Evaluierung sollte mindestens eine Einrichtung seit 6+ Monaten produktiv arbeiten.

| Abfrage | Ziel-Antwortzeit | Akzeptabel? |
|---|---|---|
| Alle Ereignisse eines Typs mit bestimmtem Feldwert (50.000 Events) | < 5 Sekunden | Ja → JSONB bleibt |
| Aggregation über ein Feld (Gruppierung nach Feldwert, 50.000 Events) | < 10 Sekunden | Ja → JSONB bleibt |
| Kombinierte Abfrage (Typ + Feldwert + Zeitraum) | < 3 Sekunden | Ja → JSONB bleibt |

Falls die Zielzeiten überschritten werden:

**Mögliche Zwischenlösung (Zielbild):** Zusätzliche denormalisierte Feldwert-Tabelle. Ein PostgreSQL-Trigger oder Cronjob spiegelt die Feldwerte aus `data_json` in eine flache `field_value`-Tabelle, die für Statistik-Abfragen optimiert ist. Der Schreibpfad (Erfassung) bleibt JSONB. Der Lesepfad (Statistik) nutzt die denormalisierte Tabelle.

**Mögliche Alternative (Zielbild):** EAV-Speicherung. Die Metadaten-Struktur (DocumentType, FieldTemplate) ist identisch — nur die Speicherschicht der Feldwerte ändert sich.

### Zeitpunkt

**Zielbild:** Die weitere Evaluierung soll anhand realer Betriebsdaten erfolgen. Sie ist keine Voraussetzung für den bereits implementierten Statistik- und Berichtsumfang; ein Termin ist nicht zugesagt.

---

## 19. Datenschutz: Implementierte Funktionen

Betroffenenrechte werden durch berechtigte Mitarbeitende bearbeitet. Ein Klientel-Login, Selbstregistrierung und Self-Service-Portale sind verworfen ([ADR-013](adr/013-dsgvo-art16-no-selfservice.md), [ADR-041](adr/041-berichtigungsworkflow-intern.md)). Die technischen Funktionen ersetzen nicht die organisatorische Bearbeitung eines Verlangens durch die Einrichtung.

| Maßnahme / Recht | Implementierte Funktion |
|---|---|
| Rollen und Kontaktstufen | Kontextbezogene Berechtigungen innerhalb der Einrichtung (§ 9) |
| Audit-Trail | Append-Only-Protokoll ausgewählter Aktionen; eigene Aufbewahrungsfrist `auditlog_retention_months` je Einrichtung (§ 6), mit dauerhaften Ausnahmen; für Einträge ohne Einrichtung (Systemadministration, Anmeldeversuche unter unbekanntem Benutzernamen, installationsweite Lauf-Marker) gilt die installationsweite Frist `AUDITLOG_SYSTEM_RETENTION_MONTHS` (Vorgabe 24 Monate, `0` schaltet die Bereinigung ab) mit denselben Ausnahmen |
| Verschlüsselung | Feldverschlüsselung mit Schlüsselrotation |
| Pseudonymisierung | Pseudonym als Personenidentifikator |
| Löschfristen | Durchsetzung über `enforce_retention`, Ereignis-Soft-Delete, Vorschlagsprüfung über `RetentionProposal` und Legal Holds |
| K-Anonymisierung | Unterdrückung kleiner Gruppen im externen Bericht und optionaler Anonymisierungspfad für Personen |
| Auskunft (Art. 15) | Personenbezogener PDF-Export durch Leitung oder Anwendungsbetreuung nach erneuter Authentifizierung |
| Berichtigung (Art. 16) | Interner Antrag und Prüfung über `RectificationRequest`; Antrag durch Fachkraft, Entscheidung durch Leitung oder Anwendungsbetreuung |
| Löschung (Art. 17) | Interner Löschantrag über `DeletionRequest` mit 4-Augen-Entscheidung; von fristbedingten `RetentionProposal`-Vorschlägen getrennt |
| Einschränkung (Art. 18) | Verarbeitungseinschränkung an der Person setzen und aufheben; betroffene Schreibpfade prüfen die Sperre |
| Portabilität (Art. 20) | Personenbezogener JSON-Export durch Leitung oder Anwendungsbetreuung nach erneuter Authentifizierung |
| DSGVO-Dokumentation | Sieben Vorlagen: VVT, DSFA, AV-Vertrag, TOMs, Betroffeneninformation, Beschäftigteninformation und Löschkonzept ([Vorlagen](../src/core/dsgvo_templates/)) |

Eine DSFA-Vorlage ist keine durchgeführte Datenschutz-Folgenabschätzung. Die Einrichtung prüft und vervollständigt die Vorlagen und ihre organisatorischen Abläufe für den konkreten Einsatz.

### Statistik-Unterdrückung und Backup-Aufbewahrung

Die konfigurierbare k-Anonymitäts-Schwelle ist die Mindestgruppengröße für statistische Veröffentlichung (Vorgabe: `k=5`). Sie steuert die Unterdrückung kleiner Gruppen, nicht die Zahl aufbewahrter Backups. Backup-Rotation verwendet eigene Zeitfristen; siehe [Admin-Handbuch § 3 — Backup und Wiederherstellung](admin-guide.md#3-backup-und-wiederherstellung).

Im Bericht „Beratungsstunden“ sind Felddefinition, Datenvollständigkeit und Unterdrückung zu unterscheiden: Für Minutenbeiträge ist ein passendes Dauerfeld nötig; auch bei vorhandener Definition können gespeicherte Werte fehlen oder unbrauchbar sein. Das Vorhandensein eines Minutenfeldes garantiert deshalb keinen veröffentlichten Minutenwert. Minuten einer Zeile werden unterdrückt, wenn ihre Ereigniszahl unterdrückt ist oder weniger als k Ereignisse verwertbare Dauerwerte beitragen. Auch größere Ereigniszellen können durch Sekundärunterdrückung entfallen, damit kleine Gruppen nicht aus Summen zurückgerechnet werden können. Sobald ein Zeilen-Minutenwert nicht veröffentlicht wird, entfällt auch die Minuten-Gesamtsumme.

**Beispiel:** Zwei Kontakte mit je 30 Minuten und vollständig definierten Dauerfeldern ergeben intern 60 Minuten. Bei `k=5` werden die Ereigniszahl und die Minutenwerte in der Veröffentlichung unterdrückt; die Minuten-Gesamtsumme wird ebenfalls nicht veröffentlicht.

Die „Zeitauswertung“ (Modul Zeitbudget) folgt denselben Regeln und hat zwei Aufschlüsselungen derselben Kontakte: nach Kontaktart sowie nach Fallbezug (ohne Fall, mit Fall ohne Wirkungsziel, an offenem und an erreichtem Wirkungsziel). Beide teilen die Ereignis-Gesamtzahl; der Rückrechnungsschutz prüft sie deshalb gemeinsam. Lässt die erste Aufschlüsselung eine Kontaktart weg oder verbirgt sie mit abweichender Zahl, fehlt diese gemeinsame Gesamtzahl; die zweite Aufschlüsselung entfällt dann ganz, weil ihre Summe sonst die verborgene Kontaktart als Differenz zeigte. Eine Kategorie nach Fallbezug ist eine Gruppe von Personen: Jede Zeile führt die Zahl verschiedener Personen mit, Kontakte ohne Person zählen je als eigene Person, und die Zeile fällt, sobald Ereignis- oder Personenzahl unter k liegt (K0-b). Eine Person mit einem erreichten Ziel und fünf Kontakten erscheint also nicht als eigene Zeile. Die Minuten nach Fallbezug erscheinen nur, wenn die Kontakte mit Dauer jeder Zeile von mindestens k Personen stammen; sonst entfallen die Minuten der ganzen Aufschlüsselung. Ein Ziel gilt als erreicht, wenn es spätestens am letzten Tag des Berichtszeitraums als erreicht markiert wurde; ein erreichtes Ziel ohne Datum zählt als offen. So verschiebt ein späterer Klick auf „erreicht“ keine Kontakte eines abgeschlossenen Zeitraums, und zwei Abrufe desselben Zeitraums vor und nach dem Klick zeigen keine Differenz. **Restrisiko:** Für einen Zeitraum, der den heutigen Tag enthält, verschiebt das Markieren eines Ziels seine Kontakte weiterhin; dasselbe gilt für jeden Zeitraum, wenn eine Markierung zurückgenommen wird, weil die Rücknahme das Datum löscht. Wiederholte Abrufe desselben Zeitraums macht die Freigabe-Übersicht sichtbar (K4a). Die Teilspalten „davon abrechenbar“ und „davon mit Fallbezug“ beider Aufschlüsselungen entfallen, wenn eine ihrer Schnittmengen weniger als k Kontakte oder k Personen hat, etwa in einer Einrichtung mit nur einem Fall. Die Minuten nach Fallbezug ergeben zusammen die Minuten-Gesamtsumme, und „ohne Fall“ ist die Gesamtsumme abzüglich der Minuten mit Fallbezug. Sie erscheinen deshalb nur vollständig und nur, solange diese Summen selbst veröffentlicht sind. Zeilen je Fall, Person oder Fachkraft gibt es nicht (#2806).

---

## 20. Barrierefreiheit

Das Hauptdokument erwähnt Barrierefreiheit nicht. Für ein öffentlich gefördertes Open-Source-System im Sozialsektor ist das eine relevante Lücke — sowohl ethisch (die Domäne arbeitet mit Menschen mit Einschränkungen) als auch regulatorisch (BFSG ab Juni 2025, Barrierefreiheitsstärkungsgesetz).

### Anforderungsniveau

Anlaufstelle richtet sich an Mitarbeitende, nicht an Klientel. Die primäre Barrierefreiheits-Anforderung betrifft daher den Arbeitsplatz: Mitarbeitende mit Sehbehinderung, motorischen Einschränkungen oder kognitiven Beeinträchtigungen müssen das System nutzen können.

**Ziel:** WCAG 2.1 Level AA als Minimalstandard für alle Core- und Operations-Oberflächen.

### Konkrete Maßnahmen

- **Tastaturnavigation.** Alle Funktionen der Schnellerfassung und der Startseite müssen ohne Maus bedienbar sein. Tab-Reihenfolge folgt der visuellen Reihenfolge.
- **Screenreader-Kompatibilität.** Semantisches HTML (keine div-Suppen), ARIA-Labels für interaktive Elemente, Formularfelder mit zugehörigen Labels.
- **Kontraste.** Mindestens 4,5:1 für Normtext, 3:1 für große Schrift (WCAG AA).
- **Fokusindikatoren.** Sichtbarer Fokusring auf allen interaktiven Elementen.
- **Schriftgröße.** System muss bei 200 % Zoom ohne horizontales Scrollen nutzbar sein.

### Zeitplan

Barrierefreiheit wird nicht als eigenes Roadmap-Thema behandelt, sondern als Querschnittsanforderung von Anfang an. Die Kosten für nachträgliche Barrierefreiheit sind erfahrungsgemäß 3–5x höher als bei Integration von Beginn an — dieselbe Logik wie beim Datenschutz.

---

## 21. Internationalisierung und Sprache

### Aktueller Stand: Deutsch + Englisch

Anlaufstelle ist ein System für den deutschen Sozialsektor. Die Primärsprache der Oberfläche, Dokumentation, Domänenbibliothek und DSGVO-Vorlagen ist Deutsch — die Fachsprache der Zielgruppe und der regulatorische Kontext sind deutsch. Das ist richtig und kein Mangel.

Die Anwendung verwendet Djangos Internationalisierung:

- **Internationalisierung über Djangos `gettext`-System.** Models, Views, Forms, Services und Templates nutzen übersetzbare Texte (`gettext_lazy`, `{% trans %}` und `{% blocktrans %}`). Eine vollständige Abdeckung aller Texte ist ein Prüfziel, keine aus einer Dateizahl ableitbare Zusage.
- **Zwei Sprachen aktiv:** Deutsch (primär) und Englisch. Locale-Verzeichnisse (`src/locale/de/`, `src/locale/en/`) sind vorhanden.
- **Language-Switcher in der Oberfläche.** Benutzer können die Sprache im laufenden Betrieb umschalten.
- **Datums- und Zahlenformate über `django.utils.formats`.** Nicht manuell formatiert.
- **Domänenbibliotheken ohne Sprachkennung.** Das Paket-Schema kennt keinen `language`-Schlüssel. Mehrsprachige Paketbezeichnungen sind ein Zielbild; eine Spracheinstellung je Paket ist nicht implementiert.

### Erweiterbarkeit

Die i18n-Infrastruktur ermöglicht eine Erweiterung auf den deutschsprachigen Raum (Österreich, Schweiz) oder darüber hinaus ohne Refactoring. Neue Sprachen erfordern lediglich das Erstellen zusätzlicher Locale-Dateien (`makemessages` / `compilemessages`).

---

## 22. Regulatorische Landschaft

Das Hauptdokument nennt DSGVO und Sozialdatenschutz (SGB X) als rechtlichen Rahmen. Für den praktischen Betrieb in deutschen Einrichtungen gibt es weitere regulatorische Berührungspunkte:

### Relevante Standards und Berichtspflichten

| Standard / Pflicht | Relevanz für Anlaufstelle | Einordnung |
|---|---|---|
| **DSGVO** (Art. 9, 25, 30, 35) | Kernrelevant. Bereits adressiert. | Technische Funktionen und Vorlagen implementiert (§ 19); organisatorische Prüfung erforderlich |
| **SGB X** (§§ 67–85a) | Sozialdatenschutz. Pseudonymisierung und Löschfristen adressieren die Kernanforderungen. | Pseudonymisierung und Fristfunktionen implementiert; Einsatzprüfung durch Einrichtung |
| **SGB VIII** (§§ 61–65) | Relevant bei Jugendhilfe-Einrichtungen. Besondere Schweigepflicht. | Einsatzprüfung durch Einrichtung; Datenschutzfunktionen siehe § 19 |
| **§ 203 StGB** | Schweigepflicht. Betrifft die organisatorische Ebene, nicht direkt das System. | Dokumentation |
| **KDS (Kerndatensatz Suchthilfe)** | Einheitlicher Kerndatensatz der Deutschen Suchthilfestatistik. Relevant für Einrichtungen, die sich an der Deutschen Suchthilfestatistik beteiligen; ausgewertet wird sie vom IFT Institut für Therapieforschung, München. | KDS-Export nicht implementiert und nicht in der Roadmap (§ 8) |
| **BASiS (Bundesarbeitsgemeinschaft)** | Standardisierte Leistungsdokumentation in der Suchthilfe. Überlappung mit der Statistik-Zuordnung in der Domänenbibliothek. | Fachlicher Prüfbedarf; keine Schnittstelle implementiert und nicht in der Roadmap (§ 8) |
| **BFSG** (Barrierefreiheitsstärkungsgesetz) | Ab Juni 2025 relevant für digitale Produkte. Siehe Kapitel 20. | Querschnitt |
| **NIS2-Umsetzungsgesetz** | Potenziell relevant für Träger im Gesundheits-/Sozialsektor ab bestimmter Größe. Betrifft IT-Sicherheitsmaßnahmen. | Monitoring |

### Empfehlung

Die europäische Ebene, früher EBDD, heißt seit dem 2. Juli 2024 Drogenagentur der Europäischen Union (EUDA).

**Stand:** Der KDS-Export ist nicht implementiert und nicht in der Roadmap (§ 8). BASiS-Kompatibilität ist ein fachlicher Prüfbedarf, keine zugesagte implementierte Schnittstelle. Einrichtungen müssen prüfen, welche Nachweise ihre konkreten Förder- und Berichtsverhältnisse verlangen.

---

## 23. Nachhaltigkeitsstrategie

### Das Burnout-Risiko

Open-Source-Projekte im Sozialsektor haben eine hohe Sterblichkeitsrate. Die typische Ursache ist nicht fehlende Qualität, sondern fehlende Tragfähigkeit: Ein Einzelentwickler baut ein exzellentes System, betreibt es zwei Jahre lang nebenberuflich und hört dann auf — aus Erschöpfung, Jobwechsel oder Lebensphasen-Verschiebung. Die Einrichtungen, die auf das System gesetzt haben, stehen dann ohne Wartung, Updates und Sicherheitspatches da.

### Maßnahmen gegen das Risiko

**1. Bus-Faktor erhöhen.** Das Fachkonzept selbst ist bereits ein Beitrag dazu: Es dokumentiert die Domäne so, dass ein neuer Entwickler einsteigen kann. Ergänzend braucht es dokumentierte Architekturentscheidungen im Code (ADRs), eine saubere README mit Setup-Anleitung und eine Contributor-Dokumentation.

**2. Minimale institutionelle Verankerung.** Mindestens eine der folgenden Strukturen sollte innerhalb des ersten Betriebsjahres etabliert sein:
- Ein gemeinnütziger Verein als Rechtsträger des Projekts.
- Eine Kooperation mit einer Hochschule (z.B. im Rahmen eines Forschungsprojekts oder Lehrauftrags).
- Eine Förderzusage, die mindestens 12 Monate Entwicklung finanziert (z.B. Prototype Fund, BMBF Civic Tech, Stiftung Mercator, Software AG Stiftung).

**3. Early Adopters als Stakeholder.** 2–3 Einrichtungen, die Anlaufstelle produktiv nutzen, sind die beste Versicherung gegen Projekt-Tod. Sie liefern Feedback, melden Bugs, erzeugen Dringlichkeit — und können bei Bedarf einen Dienstleister beauftragen, der die Wartung übernimmt.

**4. Code-Qualität als Nachhaltigkeitsstrategie.** Tests, CI/CD, saubere Dokumentation und eine klare Modulstruktur senken die Einstiegshürde für neue Contributors. Wenn das Projekt technisch zugänglich ist, steigt die Wahrscheinlichkeit, dass jemand einsteigt.

---

## 24. Validierung des 30-Sekunden-Ziels

### Das Versprechen

„Einen Kontakt in 30 Sekunden dokumentieren" ist das zentrale UX-Versprechen von Anlaufstelle. Es definiert den Maßstab, an dem sich die Schnellerfassung messen lassen muss.

### Annahmen hinter dem Ziel

Das 30-Sekunden-Ziel setzt voraus:
1. Die Mitarbeitende ist eingeloggt und sieht die Startseite.
2. Das Pseudonym der Person ist bereits im System (Autocomplete).
3. Der Dokumentationstyp ist „Kontakt" (Standardtyp, wenige Felder).
4. Es werden maximal 3 Felder ausgefüllt: Pseudonym, Dauer, Leistungen.

Für einen unbekannten Kontakt (anonym, kein Pseudonym): Das Ziel reduziert sich auf < 15 Sekunden, weil nur Leistungen und Alterscluster gewählt werden.

### Validierungsmethode

Bevor das 30-Sekunden-Ziel zur harten Anforderung wird, sollte es empirisch geprüft werden:

**Testaufbau:** 3 Mitarbeitende aus verschiedenen Einrichtungen (idealerweise Early Adopters) führen jeweils 10 Kontakterfassungen durch — 5 mit bekanntem Pseudonym, 5 anonym. Gemessen wird die Zeit vom Klick auf „Kontakt dokumentieren“ bis zum Klick auf „Speichern".

**Erfolgskriterium:** Median ≤ 30 Sekunden für bekannte Kontakte, Median ≤ 15 Sekunden für anonyme Kontakte. Die Zeit wird ohne Schulung gemessen (nach einmaliger Erklärung der Oberfläche, ≤ 5 Minuten).

**Zeitpunkt:** Sobald die Schnellerfassung implementiert ist (bereits umgesetzt).

---

## 25. Administration und Betrieb

### Authentifizierung

Der aktuelle Stand setzt auf Django-eigene Authentifizierung: Benutzername und Passwort (Passwort-Hashing mit PBKDF2-SHA256 als Django-Standard), ergänzt durch einen zweiten Faktor per TOTP. Zusätzlich lassen sich Passkeys als weiterer zweiter Faktor hinterlegen; das setzt ein eingerichtetes TOTP-Gerät voraus und ersetzt das Passwort nicht. Im Regelweg legt die Anwendungsbetreuung neue Konten in der Fachoberfläche an und lädt die Person per E-Mail ein. In diesem Einladungsweg wird kein Anfangspasswort vergeben.

Bei der Ersteinrichtung werden Passwörter direkt gesetzt: für die Systemadministration mit `create_super_admin`, für das erste Konto der Anwendungsbetreuung einer Einrichtung mit `setup_facility`. Als technischer Notfallweg vergibt der Django-Admin beim Anlegen eines Kontos ohne E-Mail-Adresse ein einmalig angezeigtes Initialpasswort.

Die folgenden Optionen sind nicht implementiert und stehen auch nicht in der Roadmap (§ 8):

- **SAML 2.0 / OIDC:** Nicht implementiert; eine Option für Träger, die einen Identity Provider betreiben (selten in der Zielgruppe, aber bei größeren Verbänden möglich). Käme erst in Betracht, wenn die Organisationshierarchie auf Träger-Ebene ausgebaut wird.
- **CSV-Import von Benutzerlisten:** Nicht implementiert; der vorhandene Import-Assistent übernimmt Personen und Ereignisse, keine Benutzerkonten.
- **LDAP:** Nicht im Scope. Die Zielgruppe betreibt kein Active Directory.

### Scope-Filter als Middleware

Die Middleware setzt `request.current_facility` und den Einrichtungs-Kontext für direkt gescopte Modelle. FacilityScopedManager begrenzt deren Abfragen; Episoden, Wirkungsziele und Meilensteine werden über Fall beziehungsweise Ziel gescopet. Eine Installation unterstützt mehrere Einrichtungen, die fachlichen Nutzer bleiben ihrer Einrichtung zugeordnet.

### Module je Einrichtung

Die Anwendungsbetreuung schaltet Personen, Fälle, Episoden, Wirkungsziele, Aufgaben, Dateien und Übergabe in den Einrichtungseinstellungen. Fälle setzen Personen voraus. Episoden und Wirkungsziele setzen Fälle voraus. Im Anonymbetrieb wird die Kontaktarbeit über anonyme Einträge geführt. Die Leitung bearbeitet Betroffenenrechte am Bestand im Datenschutz-Bereich. Gespeicherte Einstellungen der Untermodule greifen beim Wiedereinschalten erneut. Die Offline-Ansicht übernimmt die Einrichtungseinstellungen bei der nächsten Synchronisierung.

### Monitoring und Betrieb

Für die Einrichtungsleitung, die Anwendungsbetreuung (`facility_admin`) oder die Systemadministration (`super_admin`) sollte das System folgende Betriebsinformationen liefern:

- **Health-Endpoint** (`/health/`): Gibt Status von Datenbank, Festplattenspeicher und letztem Backup zurück. Integrierbar in Uptime-Monitoring (z.B. Uptime Kuma).
- **System-Status-Seite** (nur für `super_admin` über `/system/` sichtbar): Anzahl Nutzer, Datenbank-Größe, letztes Backup-Datum, letzte Audit-Log-Einträge — alle Aufrufe erzeugen einen `SYSTEM_VIEW`-AuditLog-Eintrag.
- **Audit-Log einer Einrichtung** (für `facility_admin` unter `/audit/`): rein auf die eigene Facility gefiltert.
- **E-Mail-Benachrichtigung** bei fehlgeschlagenem Backup oder vollem Speicher (konfigurierbar).

---

## 26. Entscheidungsübersicht

Die Architektur- und Strategieentscheidungen dieses Fachkonzepts:

| # | Entscheidung | Status | Ergebnis |
|---|---|---|---|
| 1 | Zeitstrom statt Zeitfenster-Modell | **Final** | Ereignis als Grundeinheit, benannte Zeitfilter als UI-Konfiguration |
| 2 | Organisationshierarchie | **Final** | Organization → mehrere Facilities; Facility als Primärscope, Organisationsname in Navigation und Systemübersicht |
| 2a | Client-Scope | **Final** | Client gehört zur Facility; kein direkter Organization-FK |
| 3 | Semantische Feldschicht | **Implementiert** | JSONB und Statistik implementiert; weitere Performance-Evaluierung als Zielbild (§ 18) |
| 4 | WorkItems als eigenes Modul | **Final** | Eigene Entität, getrennt von Events |
| 5 | Optionaler Case-FK auf Event | **Implementiert** | Ereignisse können Fall und Episode zugeordnet werden |
| 6 | Datenschutz-Basisarchitektur von Anfang an | **Final** | Audit-Trail, Verschlüsselung, rollenbasierter Zugriff ab Tag 1 |
| 7 | Lizenz | **Final** | AGPL v3 |
| 8 | Roadmap | **Final** | Phasenplan durch Roadmap ersetzt (siehe Kapitel 8) |

### Einziger offener Monitoring-Punkt

**Zielbild — weitere JSONB-Performance-Evaluierung:** Feldbezogene Statistik-Abfragen sollen mit realen Betriebsdaten gemessen werden. Zusätzliche Feldwert-Projektionen sind eine zu prüfende Option. Siehe Kapitel 18.

---

*„Dokumentation darf nicht zum Selbstzweck geraten. Gerade in der Sozialen Arbeit muss die Beziehungsarbeit im Vordergrund stehen."*
— Schlussbetrachtung der Diplomarbeit, 2009
