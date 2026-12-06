"""Angemeldete In-App-Hilfe mit fest verdrahteter Slug-Whitelist."""

from dataclasses import dataclass, replace

from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from core import nav


@dataclass(frozen=True)
class HelpSection:
    """A deep-linkable section of a help page; ``anchor`` becomes the element id."""

    anchor: str
    heading: str | Promise
    paragraphs: tuple[str | Promise, ...]
    items: tuple[str | Promise, ...] = ()


@dataclass(frozen=True)
class HelpPage:
    slug: str
    nav_key: str
    intro: str | Promise
    topics: tuple[str | Promise, ...]
    sections: tuple[HelpSection, ...] = ()


HELP_PAGES = {
    page.slug: page
    for page in (
        HelpPage(
            slug="home",
            nav_key="start",
            intro=_("Die Startseite bündelt die Arbeitsbausteine Ihrer Rolle auf einer Seite."),
            topics=(
                _(
                    "Über „Startseite anpassen“ blenden Sie Bausteine ein oder aus und ändern ihre Reihenfolge; "
                    "die Auswahl gilt nur für Ihr Konto."
                ),
                _("Die Bausteine sind Einstiege in die jeweilige Seite und zeigen nur, was Ihre Rolle dort sieht."),
            ),
        ),
        HelpPage(
            slug="work-center",
            nav_key="dashboard",
            intro=_("Die Arbeitszentrale bündelt die wichtigsten offenen Punkte für die Leitung."),
            topics=(
                _(
                    "Die Karten führen zu Löschanträgen, Löschvorschlägen und Statistik; "
                    "die Zeile „Speicher“ zur Seite „Dateien“."
                ),
                _("Die Zahlen sind Einstiege in die jeweilige Arbeitsliste, keine eigene Ablage."),
            ),
        ),
        HelpPage(
            slug="timeline",
            nav_key="zeitstrom",
            intro=_("Der Zeitstrom zeigt dokumentierte Kontakte in zeitlicher Reihenfolge."),
            topics=(
                _("Filter grenzen Zeitraum, Dokumentationstyp und Darstellungsform ein."),
                _("Neue Kontakte werden über „Neu“ angelegt und erscheinen danach im Zeitstrom."),
            ),
            sections=(
                HelpSection(
                    anchor="events-list",
                    heading=_("Ereignisliste"),
                    paragraphs=(
                        _(
                            "„Ereignisse“ steht im Arbeitsbereich der Seitenleiste, mobil unter "
                            "„Mehr → Ereignisse“. Die Kontaktzahl in der Kennzahlenzeile übernimmt Tag, "
                            "Dokumentationstyp und Schicht und öffnet die Liste ohne Strichlisten-Einträge."
                        ),
                        _(
                            "Die Liste filtert Kontakte über mehrere Tage, auch Erfassungen anderer Mitarbeitender. "
                            "Ab Assistenz gelten dieselben Sichtbarkeitsgrenzen wie im Zeitstrom; "
                            "Fallfilter und Fallanzeige gibt es erst ab Fachkraft. "
                            "Die Filter bleiben in der Adresse, beim Seitenwechsel und über Zurück/Vorwärts erhalten."
                        ),
                    ),
                    items=(
                        _(
                            "Die Suche umfasst nur Pseudonym und Ereignis-Suchtext ab zwei Zeichen, keine "
                            "verschlüsselten oder wirksam erhöht/hoch eingestuften Feldwerte, "
                            "Falltitel oder Dateiinhalte."
                        ),
                        _(
                            "Person und Fall werden ausgewählt; "
                            "es gibt keine Autocomplete-Suche und keine Suchvorschläge."
                        ),
                        _(
                            "Zeilen lassen sich für rollenberechtigte Feldwerte aufklappen; die ID über der Zeile "
                            "öffnet die Detailansicht. Die Liste bietet keinen Export und keine Massenaktionen."
                        ),
                        _("Listen- und Filteraufrufe erzeugen keinen Audit-Eintrag."),
                    ),
                ),
                HelpSection(
                    anchor="stopwatch",
                    heading=_("Dauer mit der Stoppuhr messen"),
                    paragraphs=(
                        _(
                            "Hat die Einrichtung am Feld „Dauer“ die Stoppuhr eingeschaltet, stehen beim Anlegen "
                            "eines Kontakts unter dem Feld „Start“, „Pause“, „Stopp“ und „Zurücksetzen“. "
                            "„Stopp“ trägt die Dauer in ganzen Minuten ein; die Zahl lässt sich danach ändern."
                        ),
                    ),
                    items=(
                        _(
                            "Speichern stoppt eine laufende Messung und trägt ihre Minuten ein. "
                            "Eine Zahl, die Sie während der Messung selbst eintippen, bleibt stehen."
                        ),
                        _(
                            "Die Messung läuft weiter, wenn Sie die Seite wechseln oder neu laden, "
                            "das Gerät sperren oder offline sind. „Zurücksetzen“ verwirft sie."
                        ),
                        _("Abmelden und „Schnell verlassen“ löschen die Messung."),
                        _("Beim Bearbeiten eines Kontakts und in der Strichliste gibt es keine Stoppuhr."),
                    ),
                ),
            ),
        ),
        HelpPage(
            slug="workitems",
            nav_key="workitems",
            intro=_("Aufgaben halten nächste Schritte, Zuständigkeiten und Fristen fest."),
            topics=(
                _("Die Inbox trennt offene, laufende und erledigte Aufgaben."),
                _("Überfällige Aufgaben werden in der Navigation zusätzlich hervorgehoben."),
            ),
        ),
        HelpPage(
            slug="clients",
            nav_key="clients",
            intro=_("Personenakten verbinden Pseudonym, Kontakte, Fälle, Aufgaben und Dateien."),
            topics=(
                _("Die Kontaktstufe zeigt, ob nur ein Pseudonym oder zusätzliche Angaben gespeichert sind."),
                _("Ausgewählte Personen können verschlüsselt für die befristete Offline-Arbeit mitgenommen werden."),
            ),
        ),
        HelpPage(
            slug="cases",
            nav_key="cases",
            intro=_("Fälle bündeln länger laufende Begleitungen und die zugehörigen Kontakte."),
            topics=(
                _("Ein Fall kann geschlossen und bei Bedarf wieder geöffnet werden."),
                _("Bei aktivem Zeitbudget zeigt die Fallliste Soll, Ist, Rest und den Budgetstand."),
            ),
        ),
        HelpPage(
            slug="attachments",
            nav_key="attachments",
            intro=_("Die Dateiübersicht führt Anhänge aus Kontakten, Personenakten und Fällen zusammen."),
            topics=(
                _("Filter helfen, Dateien nach ihrem fachlichen Bezug zu finden."),
                _("Downloads und Löschungen bleiben an die Rechte des jeweiligen Bezugsobjekts gebunden."),
            ),
        ),
        HelpPage(
            slug="statistics",
            nav_key="statistics",
            intro=_("Die Statistik verdichtet dokumentierte Arbeit für Auswertung und Berichte."),
            topics=(
                _(
                    "„Übersicht“ ist der interne Blick: Kennzahlen, Diagramme und Tabellen, "
                    "ohne Kleinstfall-Unterdrückung, mit Pseudonymen bei den Top-Personen."
                ),
                _(
                    "„Datensatz-Berichte“ bietet Auswertungen wie „Allgemeine Kennzahlen“ und "
                    "„Summe von Zahlenfeldern“ mit Vorschau und CSV-, JSON-, XML- oder PDF-Download; "
                    "Kleinstfallzahlen werden unterdrückt, Personen-Pseudonyme fehlen."
                ),
                _(
                    "Beim Bericht „Beispiel: Ereignisse je Dokumentationstyp“ kann die Einrichtung ein "
                    "Balkendiagramm anzeigen. Eine Lücke mit Gedankenstrich kennzeichnet unterdrückte Werte. "
                    "„Daten als Tabelle“ zeigt dieselben Werte. Downloads bleiben Tabellen."
                ),
                _(
                    "Die Ereignisliste (intern) in der Übersicht enthält Einzelereignisse mit "
                    "Pseudonymen; diese bleiben personenbezogen. Unterdrückte Berichtszahlen "
                    "allein garantieren ebenfalls keine Anonymität."
                ),
                _(
                    "„Freigaben“ listet markierte Datei-Herausgaben mit Berichtszeitraum und warnt "
                    "bei nicht identischen, überlappenden Zeiträumen desselben Berichts; "
                    "Vorschauen und Weitergaben außerhalb der Anwendung fehlen dort."
                ),
                _(
                    "Der gewählte Zeitraum gilt beim Wechsel zwischen den Statistik-Reitern weiter; "
                    "Freigaben zeigt Herausgaben unabhängig davon."
                ),
                _(
                    "Zahlen können wegen Unterdrückung, Grundgesamtheit und Datenquelle abweichen. "
                    "Beachten Sie die Angaben je Bericht und Format: Der Beispiel-Sachbericht "
                    "liest nur im PDF aus Monats-Aggregaten mit Live-Fallback, sonst live."
                ),
            ),
        ),
        HelpPage(
            slug="privacy",
            nav_key="datenschutz",
            intro=_("Der Datenschutzbereich bündelt Betroffenenrechte, Löschfristen und Nachweise."),
            topics=(
                _("Lösch- und Berichtigungsanträge werden nachvollziehbar geprüft."),
                _("Löschvorschläge, Audit-Log und DSGVO-Paket unterstützen die regelmäßige Kontrolle."),
            ),
            sections=(
                HelpSection(
                    anchor="four-eyes-principle",
                    heading=_("Vier-Augen-Prinzip bei Löschungen"),
                    paragraphs=(
                        _(
                            "Beim Vier-Augen-Prinzip führt ein Löschwunsch zunächst zu einem Antrag. "
                            "Gelöscht wird erst, nachdem eine zweite berechtigte Person den Antrag "
                            "geprüft und genehmigt hat."
                        ),
                    ),
                    items=(
                        _("Wer den Antrag gestellt hat, kann ihn nicht selbst genehmigen."),
                        _("Die prüfende Person braucht das Recht „Löschbestätigung“."),
                        _(
                            "Auch die Herabstufung von „Mit Zusatzangaben“ auf „Nur Pseudonym“ braucht bei "
                            "vorhandenen Ereignissen Antrag und Freigabe."
                        ),
                        _("Wer den Antrag gestellt hat, kann ihn zurückziehen, solange er aussteht."),
                        _("Ein zurückgezogener oder abgelehnter Antrag löscht nichts; die Daten bleiben unverändert."),
                    ),
                ),
                HelpSection(
                    anchor="retention-periods",
                    heading=_("Löschfristen und Löschvorschläge"),
                    paragraphs=(
                        _(
                            "Ereignisse haben eine Aufbewahrungsfrist. Sie ergibt sich aus der Kontaktstufe "
                            "und einer Höchstfrist (verkürzt nur) am Dokumentationstyp; der früheste Stichtag gewinnt."
                        ),
                        _(
                            "Der Standardlauf erzeugt für „Mit Zusatzangaben“ einen Löschvorschlag. Anonym und „Nur "
                            "Pseudonym“ werden automatisch gelöscht; Legal Hold und Art. 18 stellen den Lauf zurück. "
                            "Den Vorschlag legt der Lauf an. Die manuelle Freigabe braucht zwei verschiedene aktive "
                            "Personen der eigenen Einrichtung, jeweils mit Rolle Leitung oder Anwendungsbetreuung und "
                            "dem Recht „Löschbestätigung“. Die erste Freigabe lässt den Vorschlag ausstehend "
                            "(PENDING, „1 von 2 Freigaben“); erst die zweite andere Person gibt ihn endgültig frei "
                            "(APPROVED). Mit nur einem berechtigten Konto bleibt es bei „1 von 2“; die erste Freigabe "
                            "allein erlaubt keine Löschung. Zurückstellen, Legal Hold (auch aus der Personen-, Fall- "
                            "oder Ereignisakte) und Ablehnung verwerfen die erste Freigabe mit Audit; bei einem "
                            "erneuten manuellen Freigabeweg sind wieder zwei Freigaben nötig. Die Einrichtung benennt "
                            "mindestens zwei berechtigte Konten. Die Compliance-Karte „Genehmiger für den "
                            "Aufbewahrungslauf“ prüft Rolle und Anzahl (0 = kritisch, 1 = Warnung, mindestens 2 = "
                            "ok). Die Karte „Genehmiger für Löschanträge“ zählt weiterhin aktive "
                            "Löschantragsberechtigte unabhängig von ihrer Rolle. Ausnahme: Die Einrichtung kann die "
                            "Auto-Freigabe nach mehrfacher Zurückstellung ausdrücklich einschalten (Opt-in, "
                            "standardmäßig aus); nach der konfigurierten maximalen Zahl von Zurückstellungen und "
                            "Ablauf der Wiedervorlage genehmigt der Lauf ohne zweite Person. Hold und Art. 18 "
                            "schützen auch diesen Weg."
                        ),
                    ),
                    items=(
                        _(
                            "Ohne Fall beginnt die Frist am Ereignisdatum, im offenen Fall bei der letzten fachlichen "
                            "Fallaktivität (ersatzweise Anlage), im geschlossenen Fall beim Abschluss."
                        ),
                        _(
                            "Zurückstellen schützt bis zum Datum; Ablehnen erlaubt eine neue Vorlage erst nach "
                            "der Wiedervorlagefrist."
                        ),
                        _(
                            "Legal Hold setzen und aufheben: direkt in Personen-, Fall- und Ereignisakte, mit "
                            "Grund und optionalem Ablaufdatum."
                        ),
                    ),
                ),
            ),
        ),
        HelpPage(
            slug="administration",
            nav_key="verwaltung",
            intro=_("Die Verwaltung passt die Anwendung an die Abläufe der Einrichtung an."),
            topics=(
                _("Hier werden Zugänge, Einstellungen, Dokumentationstypen und Feldvorlagen gepflegt."),
                _("Bedingungen können Felder abhängig von bereits erfassten Angaben ein- oder ausblenden."),
                _(
                    "Unter „Berichte“ sieht die Anwendungsbetreuung, welche Typen und Felder einen Bericht speisen. "
                    "Hier lassen sich Berichtskarten ausblenden und sortieren sowie Spalten und erlaubte "
                    "Darstellungen wählen."
                ),
            ),
            sections=(
                HelpSection(
                    anchor="field-conditions",
                    heading=_("Feldbedingungen (bedingte Sichtbarkeit)"),
                    paragraphs=(
                        _(
                            "Feldbedingungen steuern, wann ein Feld im Formular sichtbar ist. Das Zielfeld erscheint "
                            "nur, wenn ein anderes Feld desselben Dokumentationstyps, das Quellfeld, "
                            "die Bedingung erfüllt."
                        ),
                        _(
                            "Beispiel: Das Feld „Notiz zur Weitervermittlung“ soll nur erscheinen, wenn im Feld "
                            "„Weitervermittlung“ der Wert „Ja“ ausgewählt wurde."
                        ),
                    ),
                    items=(
                        _("Bedingungsgruppe: Die Bedingungen eines Zielfelds sind in Gruppen geordnet."),
                        _(
                            "UND innerhalb einer Gruppe: Mehrere Bedingungen in derselben Gruppe müssen "
                            "gemeinsam erfüllt sein."
                        ),
                        _(
                            "ODER über Gruppen hinweg: Mehrere Gruppen sind alternative Wege. "
                            "Es reicht, wenn eine Gruppe erfüllt ist."
                        ),
                        _(
                            "Operatoren: ist gleich, ist ungleich, enthält, ist größer als, ist kleiner als, "
                            "ist leer und ist nicht leer. Welche zur Wahl stehen, hängt vom Feldtyp des Quellfelds ab; "
                            "„ist leer“ und „ist nicht leer“ brauchen keinen Vergleichswert."
                        ),
                        _(
                            "Ausgeblendete Felder erscheinen im Formular nicht. "
                            "Ist das Quellfeld selbst ausgeblendet, gilt es als leer."
                        ),
                        _(
                            "Pflichtfeld: Ein ausgeblendetes Pflichtfeld muss nicht ausgefüllt werden. "
                            "Sobald es sichtbar ist, gilt die Pflicht wieder."
                        ),
                        _(
                            "Ausprobieren: Öffnen Sie nach dem Speichern der Bedingung das Erfassungsformular "
                            "dieses Dokumentationstyps und ändern Sie den Wert im Quellfeld — "
                            "das Zielfeld muss erscheinen und wieder verschwinden."
                        ),
                    ),
                ),
                HelpSection(
                    anchor="stopwatch-number-fields",
                    heading=_("Stoppuhr an Zahlenfeldern"),
                    paragraphs=(
                        _(
                            "„Stoppuhr anbieten“ an einer Feldvorlage vom Typ Zahl zeigt beim Anlegen eines Kontakts "
                            "eine Stoppuhr am Feld, online und offline. Gespeichert wird weiter nur die Zahl in "
                            "ganzen Minuten; Berichte und Exporte ändern sich nicht."
                        ),
                    ),
                    items=(
                        _("Minimalwert, Maximalwert und Vorbelegung des Felds gelten unverändert."),
                        _("Start und Pausen der Messung liegen nur im Browser des Geräts, nicht auf dem Server."),
                    ),
                ),
            ),
        ),
        HelpPage(
            slug="system",
            nav_key="system",
            intro=_("Der Systembereich zeigt installationsweite Betriebs- und Compliance-Informationen."),
            topics=(
                _("Er ist ausschließlich für die Systemadministration bestimmt."),
                _("Einrichtungen, Wartungszustand und technische Nachweise werden hier übergreifend geprüft."),
            ),
        ),
    )
}


def help_slug_for(url_name: str, user=None) -> str | None:
    """Return the help page of the route *url_name*, preferring one *user* can see.

    ``/`` (and ``/start/``) belongs to the start page and to the lead work centre; the
    navigation item visible to the role decides which text opens.
    """
    pages = [page for page in HELP_PAGES.values() if url_name in nav.item(page.nav_key).family]
    visible = [page for page in pages if user is not None and nav.is_visible(nav.item(page.nav_key), user)]
    return next((page.slug for page in (*visible, *pages)), None)


class HelpPageView(LoginRequiredMixin, TemplateView):
    """Render overview or one whitelisted help page without dynamic templates."""

    def get_template_names(self):
        if "slug" in self.kwargs:
            return ["core/help/page.html"]
        return ["core/help/overview.html"]

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slug = self.kwargs.get("slug")
        if slug is None:
            context["visible_help_pages"] = [
                {"page": page, "nav_item": nav.item(page.nav_key)}
                for page in HELP_PAGES.values()
                if nav.is_visible(nav.item(page.nav_key), self.request.user)
            ]
            return context

        page = HELP_PAGES.get(slug)
        if page is None:
            raise Http404
        # Detailtexte bleiben bewusst fuer alle angemeldeten Rollen direkt
        # erreichbar. Deshalb duerfen sie keine rolleninternen Informationen
        # enthalten; nur der Sprung in einen Bereich folgt dessen Nav-Gate.
        nav_item = nav.item(page.nav_key)
        if page.slug == "cases":
            features = self.request.user.facility_features
            topics = page.topics
            if "episodes" in features:
                topics += (
                    _("Episoden gliedern die Fallarbeit in Phasen."),
                    _("Kontakte lassen sich einer Episode zuordnen."),
                )
            if "goals" in features:
                topics += (
                    _("Wirkungsziele und Meilensteine halten die angestrebten Ergebnisse fest."),
                    _("Kontakte lassen sich einem Wirkungsziel oder Meilenstein zuordnen."),
                )
            page = replace(page, topics=topics)
        context.update(
            {
                "help_page": page,
                "nav_item": nav_item,
                "show_area_link": nav.is_visible(nav_item, self.request.user),
            }
        )
        return context
