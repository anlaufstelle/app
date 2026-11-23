Diese Seite zeigt, wie Markdown in der Wissensbasis aussieht. Die Codeblöcke enthalten die Vorlagen zum Kopieren.

## Interne Links

- [Wissensbasis][wissen]
- [Start][start]
- [Personen][personen]
- [Fälle][faelle]
- [Ereignisse][ereignisse]
- [Aufgaben][aufgaben]
- [{related_title}][beispielartikel]
- [Zum Abschnitt „Tabellen“][tabellen]

```markdown
[Wissensbasis]({knowledge_index})
[Start]({dashboard})
[Personen]({client_list})
[Fälle]({case_list})
[Ereignisse]({event_list})
[Aufgaben][aufgaben]
[{related_title}]({related_url})
[Zum Abschnitt „Tabellen“]({tables_anchor})

[aufgaben]: {workitem_inbox}
```

Kopiere für einen Artikel-Direktlink den Pfad aus seiner Leseansicht. Die ID in `{knowledge_index}…/` bleibt beim Umbenennen erhalten.

Spitze Klammern machen eine vollständige URL oder eine E-Mail-Adresse zum Autolink.

<markdown@example.org>

```markdown
<markdown@example.org>
```

[wissen]: {knowledge_index}
[start]: {dashboard}
[personen]: {client_list}
[faelle]: {case_list}
[ereignisse]: {event_list}
[aufgaben]: {workitem_inbox}
[beispielartikel]: {related_url}
[tabellen]: {tables_anchor}

## Schrift und Absätze

*Kursiv*, **fett**, ***fett und kursiv*** sowie `Inline-Code`. Unterstriche sind eine zweite Schreibweise für _kursiv_ und __fett__.

Ein Backslash zeigt Markdown-Zeichen wörtlich an, etwa \* und \[. Eine HTML-Zeichenreferenz wie `&copy;` ergibt &copy;.

Eine Leerzeile beginnt einen neuen Absatz.

Ein Backslash am Zeilenende erzwingt einen Umbruch.\
Diese Zeile bleibt im selben Absatz. Zwei Leerzeichen am Zeilenende wirken ebenso.

```markdown
*Kursiv*, **fett**, ***fett und kursiv*** sowie `Inline-Code`.
_kursiv_ und __fett__.
\* und \[.
&copy;

Ein neuer Absatz.

Umbruch nach dieser Zeile.\
Weiter im selben Absatz.
```

## Listen

- Themen sammeln
  - Beispiel ergänzen
  - Links prüfen
- Artikel lesen

1. Titel wählen.
2. Inhalt ergänzen.
   1. Vorschau lesen.
   2. Links prüfen.
3. Artikel veröffentlichen.

```markdown
- Themen sammeln
  - Beispiel ergänzen
  - Links prüfen
- Artikel lesen

1. Titel wählen.
2. Inhalt ergänzen.
   1. Vorschau lesen.
   2. Links prüfen.
3. Artikel veröffentlichen.
```

Für Aufzählungen funktionieren auch `*` und `+`. Nummerierte Listen akzeptieren neben `1.` auch `1)`.

## Zitate und Trennlinien

> Lies die Seite nach dem Speichern in der Leseansicht.
>
> > Prüfe dabei auch die Links.

---

```markdown
> Lies die Seite nach dem Speichern in der Leseansicht.
>
> > Prüfe dabei auch die Links.

---
```

Für eine Trennlinie gehen auch `***` und `___`. Leerzeilen davor und danach machen die Trennlinie im Quelltext eindeutig.

## Code

Inline-Code wie `{knowledge_index}` steht in einfachen Backticks. Für einen Block eignen sich Zeilen mit drei Backticks oder drei Tilden. Hinter dem öffnenden Zaun kann eine Sprache stehen.

```text
Titel: Beispielartikel
Kategorie: Internes
```

    Einrückung mit vier Leerzeichen ergibt ebenfalls einen Codeblock.

````markdown
Inline-Code wie `{knowledge_index}`.

```text
Titel: Beispielartikel
Kategorie: Internes
```

    Einrückung mit vier Leerzeichen ergibt ebenfalls einen Codeblock.
````

## Tabellen

| Thema | Status | Anzahl |
| :--- | :---: | ---: |
| Artikel | **Offen** | 2 |
| Links | Geprüft | 6 |
| A \| B | Beispiel | 1 |

```markdown
| Thema | Status | Anzahl |
| :--- | :---: | ---: |
| Artikel | **Offen** | 2 |
| Links | Geprüft | 6 |
| A \| B | Beispiel | 1 |
```

Die Doppelpunkte in der Trennzeile bestimmen die Ausrichtung der Spalten. Mit `\|` bleibt ein senkrechter Strich in seiner Zelle.

## Überschriften und Sprungmarken

Das Inhaltsverzeichnis entsteht aus den Überschriften. Verwende für Hauptabschnitte `##`. Der Artikeltitel ist die einzige Überschrift erster Ebene auf der Seite. Ein `#` im Artikeltext wird als zweite Ebene angezeigt.

### Ebene 3

#### Ebene 4

##### Ebene 5

###### Ebene 6

Überschrift mit Unterstreichung
------------------------------

```markdown
# Im Artikel als Ebene 2 dargestellt
## Hauptabschnitt
### Ebene 3
#### Ebene 4
##### Ebene 5
###### Ebene 6

Überschrift mit Unterstreichung
------------------------------
```

Eine Zeile mit `=` unter der Überschrift entspricht `#`. Eine mit `-` entspricht `##`.

Ein Link kann zur Überschrift auf derselben Seite führen. Das Ziel für „Tabellen“ lautet `{tables_anchor}`. Dieselbe Sprungmarke lässt sich auch an die URL dieses Artikels anhängen.

## Syntax ohne Sonderdarstellung

Diese Schreibweisen bleiben Text oder werden als einfacher Markdown-Inhalt angezeigt.

```markdown
![Bild](bild.png)               Bild
<strong>Text</strong>           HTML
- [ ] Link prüfen               Checkbox
~~Durchgestrichen~~             Durchstreichen
Text mit Fußnote[^1]            Fußnote
[^1]: Beispiel
[[Anderer Artikel]]             Wiki-Link
```
