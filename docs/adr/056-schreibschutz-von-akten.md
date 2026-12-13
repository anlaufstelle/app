# ADR-056: Schreibschutz von Akten

- **Status:** Accepted
- **Date:** 2026-12-10
- **Deciders:** Tobias Nix für die Entscheide in #3200 (04.12.2026) und #3232 (09.12.2026)
- **Refs:** #3202, #3200, #3123, #3232

## Context

Zwei Zustände machen eine Akte schreibgeschützt, ohne sie zu löschen:

1. **Legal Hold.** [ADR-021](021-retention-modell.md) beschreibt den Hold als Sperre für Löschung und Anonymisierung. Seit #3123 sperrt er auch das Bearbeiten: Das betrifft geschützte Personen, Fälle, Kontakte (Ereignisse) und Dateien sowie Aufgaben von Personen mit einem direkten Hold. Eine Begründung dafür stand in keiner ADR.
2. **Geschlossener Fall.** Bis einschließlich 0.99.13 sperrte ein geschlossener Fall nur einzelne Vorgänge: Kontakte zuordnen und lösen, neue Episoden und das Zeitbudget. Titel, Fallverantwortung, Zusatzfelder, Wirkungsziele, Meilensteine und Episoden blieben änderbar. Die Oberfläche bot diese Aktionen an, obwohl der Fall fachlich abgeschlossen war. Der Entwurf der neuen Fallakte (#3200) kennt nur einen schreibgeschützten Zustand.

Beide Sperren müssen an jedem Schreibweg greifen: an der Fallakte, an Sammelaktionen der Listen, am Offline-Replay und an künftigen Aufrufern.

## Decision

1. **Legal Hold macht die gehaltene Akte schreibgeschützt.** Ein aktiver Hold auf Person, Fall oder Kontakt sperrt das Bearbeiten der betroffenen Datensätze: Person, Fall samt Wirkungszielen, Meilensteinen und Episoden, Kontakte und Dateien. Aufgaben sind bei einem direkten Hold auf die Person gesperrt, der sie zugeordnet sind. Ein Hold auf die Person oder auf einen Kontakt des Falls wirkt auf den Fall; ein Hold auf Person oder Fall wirkt auf deren Kontakte. Durchgesetzt wird das im Dienst auf der frisch unter Sperre gelesenen Zeile (`assert_record_unheld` in [`legal_holds.py`](../../src/core/retention/legal_holds.py), im Zustandsvertrag [`state_contract.py`](../../src/core/services/case/state_contract.py) über `_locked_case`). Die Meldung nennt den Hold, nie seinen Grund.
2. **Ein geschlossener Fall ist schreibgeschützt, auch ohne Legal Hold.** Der Zustandsvertrag lehnt jeden Schreibvorgang an der Fallakte ab: Falldaten und Fallverantwortung, Wirkungsziele samt Erreicht-Status, Meilensteine samt Haken, Episoden, Zuordnungen von Kontakten und das Zeitbudget. Die Meldung lautet „Der Fall ist geschlossen. Änderungen sind erst nach dem Wiedereröffnen möglich.“, auch beim Zuordnen und Lösen von Kontakten; die älteren, genaueren Meldungen zu neuen Episoden und zum Zeitbudget bleiben. Wer den Fall mit seiner Rolle nicht erreicht, erhält weiter „Der Fall ist nicht mehr verfügbar oder nicht zugänglich.“
3. **Eine feste Reihenfolge an jedem Weg.** Im Zustandsvertrag stehen beide Prüfungen in `_locked_case` hintereinander. Die Absagen folgen dieser Reihenfolge: Person nach Art. 18 eingeschränkt oder widerrufen, Fall gelöscht oder anonymisiert, Legal Hold, Fall geschlossen. Wege, die den Fall auf anderem Weg sperren, halten dieselbe Reihenfolge ein: die Kontaktzuordnungen und `create_event` prüfen zuerst den Zugang der Rolle (Rolle, Sensitivität; eine Rolle ohne Zugang erfährt weder Hold noch Status), dann den Hold, dann den geschlossenen Fall (`assert_case_open`); ebenso die Sammelaktion „Fallverantwortliche Fachkraft ändern“, das Formular für neue Episoden, die Personen-Zusammenführung und die Dateidienste. Unter einem Hold gewinnt die Hold-Meldung, denn auch das Wiedereröffnen scheitert dann.
4. **Ausnahmen sind benannt.** Den geschlossenen Fall lassen nur der Statuswechsel selbst (`lock_case_for_status_change`: Schließen, Wiedereröffnen, auch als Sammelaktion) und `create_event` durch; `create_event` meldet die Absage weiter am Feld „Fall“. Der Lebenszyklus bleibt möglich: Löschen und Löschantrag, Wiederherstellen, Legal Hold setzen und aufheben, Tilgung, Anonymisierung, Aufbewahrungsfristen und die Vernichtung von Dateien durch Leitung und Administration. Kontakte eines geschlossenen Falls bleiben bearbeitbar und löschbar, denn sie dokumentieren die Person; Aufgaben hängen an der Person und bleiben ebenfalls möglich.
5. **Wege außerhalb der Fallakte.** Die Personen-Zusammenführung, ihre Genehmigung und ihr Aufheben lehnen als Ganzes ab, wenn dabei ein geschlossener Fall die Person wechseln würde; Fälle, die nicht wandern, und Fälle im Papierkorb (sie folgen dem Lebenszyklus ihrer Person) halten sie nicht auf. Die Dateidienste lehnen Hinzufügen, Ersetzen und Entfernen von Dateien am geschlossenen Fall ab; die Vernichtung bleibt getrennt davon möglich. Der Wartungsbefehl `purge_orphan_field_data` lässt die Zusatzfelder geschlossener Fälle und ihrer Episoden unverändert und zählt sie gesondert. Der Seed legt Inhalte an, bevor er Fälle schließt.
6. **Die Oberfläche blendet aus, der Dienst lehnt ab.** Die Fallakte zeigt am schreibgeschützten Fall keine Aktion, die der Dienst ablehnen würde (eine Kontextvariable `case_read_only` für Hold oder geschlossenen Fall). Formulare lehnen beim Öffnen mit der Meldung ab; abgeschickte Fall- und Episodenformulare zeigen am geschlossenen Fall den Grund und behalten die Eingabe; HTMX-Aktionen und per HTMX abgeschickte Formulare antworten mit 409 ohne Austausch. Knöpfe ohne Eingabe (etwa „Abschließen“ einer Episode) führen mit der Meldung zur Fallakte zurück. Die Ablehnung im Dienst bleibt maßgeblich und getestet.

## Consequences

- **+** Ein abgeschlossener Fall bleibt so, wie er abgeschlossen wurde. Wer ihn ändern will, eröffnet ihn wieder; das hinterlässt eine Audit-Spur und ist auf Leitung und Administration beschränkt.
- **+** Beide Sperren gelten für jeden Aufrufer des Dienstes. Statische Wächter (`test_legal_hold_write_path_guard.py`, `test_closed_case_write_path_guard.py`) melden neue Schreibwege, die die Prüfung nicht erreichen, und neue Stellen, die einen geschlossenen Fall durchlassen.
- **+** Die Fallakte braucht für Hold und geschlossenen Fall nur einen schreibgeschützten Zustand.
- **−** Nachträge am geschlossenen Fall kosten zwei Schritte mehr (wiedereröffnen, ändern, schließen). Die Sammelaktion „Fallverantwortliche Fachkraft ändern“ weist geschlossene Fälle als nicht änderbar aus.
- **−** Die Rettung einer Formulareingabe nach parallelem Statuswechsel (#2359) greift nur noch nach parallelem Wiedereröffnen; nach parallelem Schließen wird die Eingabe abgelehnt und bleibt im Formular stehen.
- Bestehende geschlossene Fälle behalten ihren Inhalt; es gibt keinen Datenumzug.

## Alternatives considered

- **Nur die Oberfläche an die bisherigen Dienstregeln anpassen** (Ziele und Meilensteine am geschlossenen Fall änderbar lassen): verworfen; „geschlossen“ hätte weiter zwei Bedeutungen, und der Entwurf zeigt nur einen schreibgeschützten Zustand.
- **Prüfung in den Views:** verworfen; Sammelaktionen, Offline-Replay und künftige Aufrufer gingen daran vorbei. Der Dienst ist die einzige Stelle, die auf dem gesperrten Stand entscheidet.
- **Eigene Prüfung je Dienstfunktion:** verworfen; jede neue Funktion müsste sie selbst nachziehen. Die Prüfung im Zustandsvertrag erreicht jeder Schreibweg, der die Akte sperrt.
- **Kontakte eines geschlossenen Falls mitsperren:** verworfen; Kontakte dokumentieren die Person, nicht nur den Fall. Unter einem Legal Hold sind sie gesperrt.

## References

- [`src/core/services/case/state_contract.py`](../../src/core/services/case/state_contract.py) — `_locked_case`, `CASE_CLOSED_MESSAGE`
- [`src/core/retention/legal_holds.py`](../../src/core/retention/legal_holds.py) — `assert_record_unheld`, `ActiveLegalHoldError`
- [`src/core/services/list_bulk_actions.py`](../../src/core/services/list_bulk_actions.py) — Sammelaktionen der Fallliste
- [ADR-021](021-retention-modell.md) — Retention-Modell und Legal Hold
- [ADR-044](044-fall-loeschpfad.md) — Fall-Löschpfad und Fall-Papierkorb
- [ADR-050](050-eventhistory-retention.md) — Sperrreihenfolge Person, Fall, Ziel, Meilenstein
